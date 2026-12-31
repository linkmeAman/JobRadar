"""Offline model boundary and suggestions, using invented owner facts."""

import json
import logging
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest

from job_radar import auto_apply
from job_radar import form_answers as forms
from job_radar import question_matcher as matcher

JOB = {"country": "India", "company": "Example Labs", "city": "Pune"}


@pytest.fixture(autouse=True)
def clean_cache(monkeypatch):
    monkeypatch.setattr(matcher, "_cache", {})
    monkeypatch.setattr(matcher, "_retry_after", 0.0)
    monkeypatch.setattr(matcher, "_logged", False)


@pytest.fixture
def command(tmp_path, monkeypatch):
    script = tmp_path / "predict.py"
    model = tmp_path / "model"
    model.mkdir()
    monkeypatch.setattr(matcher, "_ROOT", tmp_path)
    monkeypatch.setattr(matcher, "_PYTHON", Path(sys.executable))
    monkeypatch.setattr(matcher, "_PREDICT", script)
    monkeypatch.setattr(matcher, "_MODEL", model)

    def write(body):
        script.write_text(
            "import json, os, sys, time\n"
            "from pathlib import Path\n"
            "with Path('starts').open('a') as handle: handle.write('start\\n')\n"
            "labels = json.load(sys.stdin)\n" + body,
            encoding="utf-8",
        )

    write("print(json.dumps([[['none', 1.0]] for label in labels]))")
    return write


def test_batch_cache_isolated_environment_priority_and_root(command, tmp_path, monkeypatch):
    monkeypatch.setenv("QUESTION_MATCHER_TEST_SECRET", "never-in-child")
    monkeypatch.setenv("PYTHONPATH", "never-in-child")
    monkeypatch.setenv("LANG", "C")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    run = matcher.subprocess.run

    def isolated_run(args, **kwargs):
        assert args[:3] == ["/usr/bin/nice", "-n", "10"]
        assert set(kwargs["env"]) <= {"PATH", "HOME", "LANG"}
        assert kwargs["timeout"] == 20
        assert kwargs["stderr"] == matcher.subprocess.DEVNULL
        return run(args, **kwargs)

    monkeypatch.setattr(matcher.subprocess, "run", isolated_run)
    command(
        "assert sys.flags.isolated == 1\n"
        "assert set(os.environ) <= "
        "{'PATH', 'HOME', 'LANG', 'LC_CTYPE', '__CF_USER_TEXT_ENCODING'}\n"
        "assert Path(sys.argv[1]) == Path.cwd() / 'model'\n"
        "assert labels == ['Question one', 'Question two']\n"
        "print(json.dumps([[['current_salary', .8], ['expected_salary', .2]], []]))"
    )
    assert matcher.kinds(["Question one", "Question two", "Question one"]) == {
        "Question one": ("current_salary", "expected_salary"), "Question two": (),
    }
    assert matcher.kinds(["Question two", "Question one"]) == {
        "Question one": ("current_salary", "expected_salary"), "Question two": (),
    }
    assert (tmp_path / "starts").read_text().splitlines() == ["start"]
    command("print(json.dumps([[['notice_period', 1]] for label in labels]))")
    assert matcher.kinds(["Question one", "Question three"])["Question three"] == (
        "notice_period",
    )
    assert len((tmp_path / "starts").read_text().splitlines()) == 2


def test_two_requests_share_one_process_and_cache_is_small(command, tmp_path, monkeypatch):
    command("time.sleep(.1)\nprint(json.dumps([[['none', 1]] for label in labels]))")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(matcher.kinds, [["Same question"]] * 2))
    assert results == [{"Same question": ("none",)}] * 2
    assert len((tmp_path / "starts").read_text().splitlines()) == 1
    monkeypatch.setattr(matcher, "_CACHE_SIZE", 2)
    assert len(matcher.kinds(["One", "Two", "Three"])) == 3
    assert len(matcher._cache) == 2


@pytest.mark.parametrize("body", [
    "sys.exit(3)", "print('not json')", "print('{}')", "print('[]')",
    "print('[null]')", "print('[[[\"unknown-type\", 1]]]')",
    "print('[[[\"none\"]]]')", "print('[[[null, 1]]]')",
    "print('[[[\"none\", true]]]')", "print('[[[\"none\", 2]]]')",
    "print('[[[\"none\", NaN]]]')", "print('[[[\"none\", Infinity]]]')",
    "print(json.dumps([[['none', 10 ** 400]]]))",
    "print('[' * 2000 + ']' * 2000)",
    "print(json.dumps([[['none', .5]] * 4]))",
    "time.sleep(5)",
])
def test_failure_is_quiet_logged_once_and_cooled_down(
    command, tmp_path, monkeypatch, caplog, body,
):
    command(body)
    if body == "time.sleep(5)":
        monkeypatch.setattr(matcher, "_TIMEOUT", .5)
    run = Mock(wraps=matcher.subprocess.run)
    monkeypatch.setattr(matcher.subprocess, "run", run)
    clock = [1.0]
    monkeypatch.setattr(matcher, "monotonic", lambda: clock[0])
    with caplog.at_level(logging.INFO, logger=matcher.__name__):
        assert matcher.kinds(["Unknown"]) == {}
        clock[0] = 600.0
        assert matcher.kinds(["Unknown"]) == {}
        assert run.call_count == 1
        clock[0] = 601.0
        assert matcher.kinds(["Unknown"]) == {}
    assert run.call_count == 2
    assert [record.message for record in caplog.records] == [
        "Question suggestions unavailable",
    ]


def test_uninstalled_is_not_started_or_retried(command, monkeypatch, tmp_path):
    matcher._PREDICT.unlink()
    run = Mock(side_effect=AssertionError("Must not start"))
    monkeypatch.setattr(matcher.subprocess, "run", run)
    assert not matcher.installed()
    assert matcher.kinds(["Unknown"]) == {}
    command("print(json.dumps([[['none', 1]]]))")
    assert matcher.installed()
    assert matcher.kinds(["Unknown"]) == {}
    run.assert_not_called()


@pytest.fixture
def answers():
    return forms.Answers({
        "current_ctc": 1200000, "expected_ctc": 2400000,
        "share_current_ctc": True, "skill_years": {"Python": 3, "Rust": 0},
        "citizenship": "India", "notice_period_days": 30,
        "work_authorized_countries": ("India",), "past_employers": ("Example Labs",),
    }, {})


def question(label="An unfamiliar wording", kind="text", options=()):
    return forms.Question("q", label, kind, True, options)


def propose(q, kind, answers, *, saved=None, job=JOB, others=()):
    return matcher.suggest(q, {q.label: (kind, *others)}, answers, job, saved or {})


@pytest.mark.parametrize("kind,key,value", [
    ("current_salary", "current_ctc", "1200000"),
    ("expected_salary", "expected_ctc", "2400000"),
])
def test_salary_keeps_current_and_expected_separate(answers, kind, key, value):
    q = question("What is your remuneration? " + kind)
    assert propose(q, kind, answers) == {"type": matcher._TYPES[kind]["name"],
                                         "value": value}
    other = "expected_salary" if kind == "current_salary" else "current_salary"
    assert propose(q, kind, replace(answers, values={key: None}), others=(other,)) is None
    if kind == "current_salary":
        assert propose(q, kind, replace(answers, values={
            **answers.values, "share_current_ctc": False,
        })) is None


@pytest.mark.parametrize("kind", [k for k, d in matcher._TYPES.items() if d["ask"]])
def test_every_standard_wording_uses_existing_answer_rule(answers, monkeypatch, kind):
    q = question("Your Python background, please")
    expected = matcher._TYPES[kind]["ask"].replace("{country}", "India").replace(
        "{skill}", "python"
    )
    resolve = Mock(return_value=forms.Answer("exact value", "test"))
    monkeypatch.setattr(forms, "answer", resolve)
    assert propose(q, kind, answers)["value"] == "exact value"
    resolve.assert_called_once_with(replace(q, label=expected), answers, JOB)


@pytest.mark.parametrize("kind", ["has_skill", "skill_years"])
@pytest.mark.parametrize("label,expected", [
    ("Python expertise?", "3"), ("Rust expertise?", "0"),
    ("Go expertise?", None), ("Python and Rust expertise?", None),
    ("Your expertise?", None),
])
def test_skill_requires_one_known_term_and_positive_years_for_yes(
    answers, kind, label, expected,
):
    value = propose(question(label), kind, answers)
    if kind == "has_skill":
        expected = "Yes" if expected == "3" else None
    assert (value["value"] if value else None) == expected


@pytest.mark.parametrize("kind,options,expected", [
    ("checkbox", (), True), ("text", (), "Yes"),
    ("select", ("YES", "NO"), "YES"),
    ("multiselect", ("YES", "NO"), ("YES",)),
    ("select", ("Experienced", "Beginner"), None),
])
def test_skill_yes_uses_rule_boolean_format(answers, kind, options, expected):
    proposed = propose(question("Python expertise?", kind, options), "has_skill", answers)
    assert (proposed["value"] if proposed else None) == expected


@pytest.mark.parametrize("kind", [
    "demographic", "non_compete", "background_check", "privacy_notice",
    "work_without_sponsorship", "none",
])
def test_unsupported_type_never_uses_second_prediction(answers, kind):
    assert propose(question(), kind, answers, others=("notice_period",)) is None


@pytest.mark.parametrize("kind", [
    "citizenship", "english_level", "languages", "work_hours", "travel",
])
@pytest.mark.parametrize("field,value,options", [
    ("text", "Owner's answer", ()), ("checkbox", False, ()),
    ("select", "Choice", ("Choice", "Other")),
    ("multiselect", ("Choice", "Other"), ("Choice", "Other")),
])
def test_reuses_only_unambiguous_saved_answer_of_same_type_and_kind(
    answers, kind, field, value, options,
):
    answers = replace(answers, values={})
    q = question(kind=field, options=options)
    types = {q.label: (kind,), "Earlier": (kind,), "Different": ("none",)}
    record = {"label": "Earlier", "kind": field, "options": list(options), "value": value}
    saved = {"one": record, "two": dict(record)}
    result = matcher.suggest(q, types, answers, JOB, saved)
    assert result == {"type": matcher._TYPES[kind]["name"], "value": value}
    assert forms._valid_value(q, result["value"])
    other = True if field == "checkbox" else "A different answer"
    saved["two"] = {**record, "value": other}
    assert matcher.suggest(q, types, answers, JOB, saved) is None
    saved["two"] = {**record, "label": "Different"}
    assert matcher.suggest(q, types, answers, JOB, saved) == result
    saved["one"] = {**record, "kind": "textarea" if field == "text" else "text"}
    assert matcher.suggest(q, types, answers, JOB, saved) is None


def test_citizenship_prefers_profile_and_saved_choices_must_exist(answers):
    q = question(kind="select", options=("India", "Canada"))
    saved = {"one": {"label": "Earlier", "kind": "select", "value": "Canada"}}
    types = {q.label: ("citizenship",), "Earlier": ("citizenship",)}
    assert matcher.suggest(q, types, answers, JOB, saved)["value"] == "India"
    assert matcher.suggest(replace(q, options=("France",)), types, answers, JOB, saved) is None
    types = {q.label: ("english_level",), "Earlier": ("english_level",)}
    saved["one"]["value"] = "Fluent"
    assert matcher.suggest(q, types, answers, JOB, saved) is None


def test_blocked_invalid_and_missing_information_give_no_suggestion(answers, monkeypatch):
    for q in (question("Passport number"), question(kind="unknown")):
        assert propose(q, "notice_period", answers) is None
    assert propose(question(), "work_permission", answers, job={}) is None
    assert matcher.suggest(question(), {}, answers, JOB, {}) is None
    assert propose(question(), "not-a-type", answers) is None
    monkeypatch.setattr(forms, "answer", lambda *_: forms.Answer("wrong option", "test"))
    assert propose(question(kind="select", options=("Yes", "No")),
                   "notice_period", answers) is None


@pytest.mark.parametrize("body", ["time.sleep(5)", "print('broken')"])
def test_hanging_or_broken_model_does_not_break_overview(
    command, monkeypatch, answers, body,
):
    command(body)
    monkeypatch.setattr(matcher, "_TIMEOUT", .5)
    monkeypatch.setattr(auto_apply, "_problems", lambda _: [])
    monkeypatch.setattr(auto_apply, "_load_answers", lambda _: answers)
    monkeypatch.setattr(auto_apply, "_with_history", lambda values, _: values)
    monkeypatch.setattr(auto_apply, "_asked", lambda *_: ())
    monkeypatch.setattr(auto_apply, "_on", lambda: False)
    monkeypatch.setattr(auto_apply, "_read_runs", lambda *_: [{
        **JOB, "job_id": "synthetic", "title": "Role", "status": "skipped",
        "reason": "Unknown", "job_url": "https://example.com/1",
        "created_at": "2026-12-30T00:00:00Z", "updated_at": "2026-12-30T00:00:00Z",
        "sent_at": None, "in_age": True, "questions": json.dumps([{
            "key": "q", "label": "Unfamiliar?", "kind": "text", "required": True,
        }]),
    }])
    shown = auto_apply.overview({"auto_apply": {"evidence_path": "/nonexistent"}})
    assert shown["questions"][0]["suggestion"] is None


@pytest.mark.parametrize(("label", "expected"), [
    ("Can you legally work in the country of this role?", "Yes"),
    ("Can you legally work in India, where the job is?", "Yes"),
    ("Can you legally work in Mexico?", None),
    ("Can you legally work in the United States?", None),
    ("Do you hold US work authorization?", None),
])
def test_work_permission_is_not_suggested_for_another_country(label, expected):
    answers = forms.Answers({"work_authorized_countries": ("India",)}, {})
    question = forms.Question("q", label, "select", True, ("Yes", "No"))
    found = matcher.suggest(question, {label: ("work_permission",)}, answers, JOB, {})
    assert (found and found["value"]) == expected


@pytest.mark.parametrize(("kind", "label", "expected"), [
    ("work_permission", "Are you legally authorized to work in India or Canada?", None),
    ("work_permission", "Do you hold Canada work authorization?", None),
    ("work_permission", "Do you have U.K. work authorization?", None),
    ("work_permission", "Are you legally authorized to work in usa?", None),
    ("needs_sponsorship", "Do you require visa sponsorship for Canada?", None),
    ("needs_sponsorship", "Do you require us to sponsor you?", "No"),
])
def test_work_country_check_catches_other_countries_without_preposition(
    kind, label, expected,
):
    answers = forms.Answers({"work_authorized_countries": ("India",)}, {})
    q = question(label, kind="select", options=("Yes", "No"))
    found = matcher.suggest(q, {label: (kind,)}, answers, JOB, {})
    assert (found and found["value"]) == expected


@pytest.mark.parametrize(("kind", "label", "share_current"), [
    ("expected_salary", "What is your expected compensation in USD?", True),
    ("expected_salary", "What is your expected monthly salary?", True),
    ("current_salary", "What is your current monthly compensation?", True),
    ("expected_salary", "What is your last drawn remuneration?", False),
])
def test_salary_suggestion_rejects_mismatched_unit_or_private_current_pay(
    answers, kind, label, share_current,
):
    values = {
        **answers.values, "expected_usd": 120000, "share_current_ctc": share_current,
    }
    assert propose(question(label), kind, replace(answers, values=values)) is None


@pytest.mark.parametrize(("kind", "label", "expected"), [
    ("expected_salary", "Which package in lakhs are you hoping for?", "24"),
    ("current_salary", "Your present package in LPA, please", "12"),
    ("expected_salary", "Which package are you hoping for?", "2400000"),
])
def test_salary_suggestion_keeps_the_asked_unit(kind, label, expected):
    answers = forms.Answers(
        {"current_ctc": 1200000, "expected_ctc": 2400000, "share_current_ctc": True}, {}
    )
    assert propose(question(label), kind, answers)["value"] == expected


@pytest.mark.parametrize(("kind", "label"), [
    ("notice_period", "What is your notice period in months?"),
    ("notice_period", "How many weeks is your notice period?"),
    ("total_years", "Total experience in months?"),
    ("relevant_years", "How many months of relevant experience do you have?"),
    ("skill_years", "How many months of Python experience do you have?"),
])
def test_duration_and_experience_suggestions_reject_wrong_units(answers, kind, label):
    values = {**answers.values, "total_years": 3, "relevant_years": 2}
    assert propose(question(label), kind, replace(answers, values=values)) is None


def test_an_unsure_model_suggests_nothing(command):
    command("print(json.dumps([[['notice_period', .59]], [['notice_period', .6]]]))")
    assert matcher.kinds(["Unsure", "Sure"]) == {
        "Unsure": (), "Sure": ("notice_period",),
    }


@pytest.mark.parametrize(("kind", "label"), [
    ("needs_sponsorship", "Do you NOT require visa sponsorship in India?"),
    ("work_permission", "Are you NOT legally authorized to work in India?"),
    ("relocate", "Are you NOT willing to relocate?"),
    ("worked_here_before", "Please confirm you have never worked here before"),
    ("has_skill", "Do you have no experience with Python?"),
])
def test_negated_boolean_questions_suggest_nothing(answers, kind, label):
    values = {
        **answers.values, "relocate": True, "accepted_cities": ("Pune",),
        "past_employers": (),
    }
    q = question(label, kind="select", options=("Yes", "No"))
    assert propose(q, kind, replace(answers, values=values)) is None


@pytest.mark.parametrize(("kind", "label"), [
    ("work_permission", "Are you legally authorized to work in India or Mexico?"),
    ("work_permission", "Are you legally authorized to work in India, or Mexico?"),
    ("work_permission", "Are you legally authorized to work in India and Mexico?"),
    ("work_permission", "Are you legally authorized to work in India/Mexico?"),
    ("needs_sponsorship", "Do you require visa sponsorship in India or Brazil?"),
])
def test_multi_country_work_questions_suggest_nothing(answers, kind, label):
    q = question(label, kind="select", options=("Yes", "No"))
    assert propose(q, kind, answers) is None


@pytest.mark.parametrize("label", [
    "What is your expected annual salary in AED?",
    "What is your expected annual salary in NZD?",
    "What is your expected annual salary in CHF?",
    "What is your expected annual salary in crores?",
    "What is your expected salary in LPM?",
    "What is your expected salary (p.m.)?",
    "What is your expected salary (in millions)?",
])
def test_salary_suggestion_rejects_other_currencies_and_units(answers, label):
    assert propose(question(label), "expected_salary", answers) is None


@pytest.mark.parametrize(("kind", "label"), [
    ("total_years", "Total years of experience (in months)"),
    ("relevant_years", "Relevant years of experience (enter in months)"),
    ("skill_years", "Years of Python experience (in months)"),
    ("relevant_years", "Relevant work experience (years/months)"),
])
def test_experience_suggestions_reject_months_even_when_years_named(
    answers, kind, label,
):
    values = {**answers.values, "total_years": 3, "relevant_years": 2}
    assert propose(question(label), kind, replace(answers, values=values)) is None


@pytest.mark.parametrize(("kind", "label"), [
    ("office_days", "How many days per week can you work from the office?"),
    ("relocate", "Which cities would you relocate to?"),
    ("notice_period", "Notice period (in mos)"),
    ("notice_period", "Notice period in wks"),
])
def test_yes_or_days_does_not_answer_another_kind_of_question(answers, kind, label):
    values = {**answers.values, "relocate": True, "accepted_cities": ("Pune",)}
    assert propose(question(label), kind, replace(answers, values=values)) is None
