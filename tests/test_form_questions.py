"""Offline form research with invented jobs, questions, and answer values."""

from __future__ import annotations

import json
import re
from http import HTTPStatus
from unittest.mock import Mock

import pytest
import requests

from job_radar import form_questions
from job_radar.form_answers import Answers
from tools import form_questions as tool


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("Tests must not use the network")

    monkeypatch.setattr(requests.Session, "request", refuse)


def question(label, required=False, kind="input_text", name="question", options=()):
    return {
        "label": label, "required": required,
        "fields": [{"name": name, "type": kind,
                    "values": [{"label": option, "value": index}
                               for index, option in enumerate(options)]}],
    }


def test_summary_counts_forms_once_and_hidden_fields_never():
    upload = question("Resume", True, "input_file", "resume")
    upload["fields"].append(
        {"name": "resume_text", "type": "textarea", "values": []}
    )
    rows = [{"questions": [
        question("First Name", True), question("Last Name", True), upload,
        question("Tell us about a project", True, "textarea"),
    ], "location_questions": [
        question("Latitude", True, "input_hidden"), question("City", True),
    ]}]
    totals = tool.summarise(rows, Answers({}, {}))
    assert totals["name and contact"]["forms"] == 1
    assert totals["name and contact"]["required questions"] == 2
    assert totals["location and relocation"]["questions"] == 1
    assert totals["attachments"]["questions"] == 1
    assert totals["attachments"]["answered"] == 0
    assert totals["free text"]["questions"] == 1
    assert totals["other"]["questions"] == 0


def test_compliance_and_demographics_keep_required_flags_and_options():
    rows = [{
        "questions": [],
        "compliance": [{"type": "eeoc", "questions": [question(
            "Gender", kind="multi_value_single_select",
            options=("Decline to self-identify",),
        )]}],
        "demographic_questions": {"questions": [{
            "id": 12, "label": "Ethnicity", "required": True,
            "type": "multi_value_multi_select",
            "answer_options": [{"id": 3, "label": "Decline to self-identify"}],
        }]},
    }]
    result = tool.summarise(rows, Answers({"demographic": "decline"}, {}))
    assert result["voluntary questions"]["questions"] == 2
    assert result["voluntary questions"]["required forms"] == 1
    assert result["voluntary questions"]["answered"] == 2


def test_rule_coverage_needs_a_known_job_country():
    row = {"questions": [question(
        "Are you authorized to work in this country?", True,
        "multi_value_single_select", options=("Yes", "No"),
    )]}
    answers = Answers({"work_authorized_countries": ("Canada",)}, {})
    assert tool.summarise([row], answers)["work permission"]["answered"] == 0
    row["country"] = "Canada"
    assert tool.summarise([row], answers)["work permission"]["answered"] == 1


@pytest.mark.parametrize(("label", "expected", "excluded"), [
    ("Current company name", "free text", "name and contact"),
    ("Are you at least 18 years old?", "free text", "experience with a skill"),
    ("Experience with Python", "experience with a skill", "general experience"),
    ("Total professional experience", "general experience", "experience with a skill"),
    ("Privacy policy: https://privacy.example.com", "consent", "links"),
    ("Email Address", "name and contact", "location and relocation"),
    ("Privacy notice", "consent", "notice period"),
    ("Why do you want to join", "free text", "notice period"),
    ("Notice period", "notice period", "free text"),
    ("Are you serving notice?", "notice period", "free text"),
    ("Notice buyout option available", "notice period", "free text"),
    ("When can you join?", "notice period", "free text"),
    ("Joining date", "notice period", "free text"),
    ("Postal Address", "location and relocation", "free text"),
])
def test_grouping_does_not_confuse_age_company_names_or_policy_urls(
    label, expected, excluded,
):
    sections = list(tool.questions({"questions": [question(label)]}))
    matched = tool.groups(*sections[0])
    assert expected in matched
    assert excluded not in matched


def test_company_context_uses_the_saved_snapshot_field():
    rows = [{"company_name": "Example", "questions": [question(
        "How did you hear about Example?", kind="multi_value_single_select",
        options=("Company website", "Referral"),
    )]}]
    totals = tool.summarise(rows, Answers({"heard_from": "Company website"}, {}))
    assert totals["how did you hear"]["key:heard_from"] == 1


def test_sensitive_questions_remain_blocked_and_salary_stays_private():
    rows = [{"questions": [question("Passport number", True), question(
        "I completed this application manually", True,
    ), question("Current annual salary in INR", True)]}]
    totals = tool.summarise(rows, Answers({"current_ctc": 1000000}, {}))
    assert sum(group["blocked questions"] for group in totals.values()) >= 2
    assert totals["salary"]["answered"] == 0


def test_offline_command_prints_keys_but_never_values(tmp_path, monkeypatch, capsys):
    source = tmp_path / "forms.json"
    source.write_text(json.dumps([{"questions": [question("Email", True)]}]))
    answers = tmp_path / "answers.yaml"
    answers.write_text("email: private-marker@example.com\n")
    monkeypatch.setattr(tool, "collect", lambda *args: pytest.fail("offline read"))
    output = tmp_path / "copy.json"
    assert tool.main([
        "--input", str(source), "--answers", str(answers), "--output", str(output),
    ]) == 0
    printed = capsys.readouterr().out
    assert "name and contact | 1 (100.0%) | 1 | 1 | 1 | email" in printed
    assert "private-marker" not in printed + output.read_text()
    assert json.loads(output.read_text()) == json.loads(source.read_text())


@pytest.mark.parametrize("data", [
    {}, [{}], [{"questions": "bad"}],
    [{"questions": [{"label": "Email", "required": "yes", "fields": []}]}],
    [{"questions": [question("Email", kind="input_text", options=(12,))]}],
    [{"questions": [], "compliance": "bad"}],
])
def test_invalid_input_fails_without_echoing_data(tmp_path, data, capsys):
    source = tmp_path / "forms.json"
    source.write_text(json.dumps(data))
    with pytest.raises(SystemExit) as exc:
        tool.main(["--input", str(source)])
    assert exc.value.code == 1
    assert "Cannot read valid forms" in capsys.readouterr().err


def test_invalid_answers_never_echo_values(tmp_path, capsys):
    source = tmp_path / "forms.json"
    source.write_text("[]")
    answers = tmp_path / "answers.yaml"
    answers.write_text("phone: PRIVATE_INVALID_ANSWER")
    with pytest.raises(SystemExit) as exc:
        tool.main(["--input", str(source), "--answers", str(answers)])
    assert exc.value.code == 1
    assert "PRIVATE_INVALID_ANSWER" not in capsys.readouterr().err


@pytest.mark.parametrize("arguments", [[], ["--limit", "0"], ["--place", "["]])
def test_bad_arguments_make_no_requests(tmp_path, arguments):
    with pytest.raises(SystemExit) as exc:
        tool.main(["--output", str(tmp_path / "out.json"), *arguments]
                  if arguments else [])
    assert exc.value.code == 2


def test_existing_output_is_preserved_before_network(tmp_path):
    output = tmp_path / "out.json"
    output.write_text("keep this")
    with pytest.raises(SystemExit) as exc:
        tool.main(["--output", str(output)])
    assert exc.value.code == 2
    assert output.read_text() == "keep this"


def test_missing_output_folder_is_rejected_before_collection(tmp_path, monkeypatch):
    monkeypatch.setattr(tool, "collect", lambda *args: pytest.fail("collection started"))
    with pytest.raises(SystemExit) as exc:
        tool.main(["--output", str(tmp_path / "missing" / "out.json")])
    assert exc.value.code == 2


def response(data, status=200):
    result = Mock(status_code=status, headers={}, reason=HTTPStatus(status).phrase)
    result.content = json.dumps(data).encode()
    result.json.return_value = data
    if status >= 400:
        result.raise_for_status.side_effect = requests.HTTPError(response=result)
    return result


@pytest.mark.parametrize("url", [
    "https://job-boards.greenhouse.io/example/jobs/123",
    "https://boards.greenhouse.io/example/jobs/123/",
    "https://boards.eu.greenhouse.io/embed/job_app?for=example&token=123",
])
def test_required_questions_fetches_only_the_trusted_board(url, monkeypatch):
    get = Mock(return_value=response({"questions": [question("Notice period", True)]}))
    monkeypatch.setattr(requests.Session, "get", get)
    found = form_questions.required_questions(url)
    assert found is not None and [item.label for item in found] == ["Notice period"]
    get.assert_called_once_with(
        "https://boards-api.greenhouse.io/v1/boards/example/jobs/123",
        params={"questions": "true"}, timeout=10, allow_redirects=False,
    )


def test_required_questions_ignores_ambiguous_and_nonrequired_fields(monkeypatch):
    upload = question("Resume", True, "input_file")
    upload["fields"].append({"name": "resume_text", "type": "textarea"})
    two_text = question("Either description", True)
    two_text["fields"].append({"name": "other_text", "type": "input_text"})
    data = {
        "questions": [
            question("First Name", True), question("Phone", name="phone"),
            question("Country", True, name="country"),
            question("Location (City)", True),
            question("Optional detail"), question("Hidden", True, "input_hidden"),
            question("Attachment", True, "input_file"),
            question("Unknown widget", True, "novel_widget"), upload, two_text,
        ],
        "location_questions": [question("State", True)],
        "compliance": [{"questions": [question("Voluntary detail", True)]}],
        "demographic_questions": {"questions": [question("Another detail", True)]},
    }
    monkeypatch.setattr(requests.Session, "get", Mock(return_value=response(data)))
    found = form_questions.required_questions(
        "https://job-boards.greenhouse.io/example/jobs/123"
    )
    assert found is not None and [item.label for item in found] == ["First Name"]


def test_required_questions_match_the_browser_form(monkeypatch):
    """Lookups are text boxes there, and option labels have single spaces."""
    shift = question("Shift?", True, "multi_value_single_select")
    shift["fields"][0]["values"] = [{"label": " Day  shift\n", "value": 1}]
    data = {"questions": [
        shift, *(question("Study", True, "multi_value_single_select", name=name)
                 for name in ("school--0", "degree--1", "discipline--0")),
    ]}
    monkeypatch.setattr(requests.Session, "get", Mock(return_value=response(data)))
    found = form_questions.required_questions(
        "https://job-boards.greenhouse.io/example/jobs/123"
    )
    assert found is not None and [item.options for item in found] == [("Day shift",)]


def test_country_without_phone_is_a_normal_required_question(monkeypatch):
    data = {"questions": [question("Country", True, name="country")]}
    monkeypatch.setattr(requests.Session, "get", Mock(return_value=response(data)))
    found = form_questions.required_questions(
        "https://job-boards.greenhouse.io/example/jobs/123"
    )
    assert found is not None and [item.key for item in found] == ["country"]


@pytest.mark.parametrize("kind", [
    "multi_value_single_select", "multi_value_multi_select",
])
def test_required_questions_ignores_select_without_options(monkeypatch, kind):
    item = question("Current country", True, kind=kind, options=())
    data = {"questions": [question("First Name", True), item]}
    monkeypatch.setattr(requests.Session, "get", Mock(return_value=response(data)))
    found = form_questions.required_questions(
        "https://job-boards.greenhouse.io/example/jobs/123"
    )
    assert found is not None and [field.label for field in found] == ["First Name"]


@pytest.mark.parametrize("url", [
    "https://foreign.example/example/jobs/123",
    "https://job-boards.greenhouse.io.foreign.example/example/jobs/123",
    "http://job-boards.greenhouse.io/example/jobs/123",
    "https://owner@job-boards.greenhouse.io/example/jobs/123",
    "https://job-boards.greenhouse.io:444/example/jobs/123",
    "https://job-boards.greenhouse.io/bad%2Fboard/jobs/123",
    "https://job-boards.greenhouse.io/example/jobs/not-a-number",
    "https://job-boards.greenhouse.io/embed/job_app?for=example&token=123&token=456",
    "https://job-boards.greenhouse.io/embed/job_app?for=example&token=abc",
])
def test_required_questions_rejects_unsafe_urls_without_requests(monkeypatch, url):
    get = Mock(side_effect=AssertionError("No request expected"))
    monkeypatch.setattr(requests.Session, "get", get)
    assert form_questions.required_questions(url) is None
    get.assert_not_called()


@pytest.mark.parametrize("reply", [
    response({"questions": []}, 404),
    response({"questions": []}, 302),
    response({"questions": []}, 204),
    response({"questions": "bad"}),
    response({"questions": [question("Notice period", True)], "compliance": "bad"}),
    response({"questions": [question("Notice period", True)], "compliance": {}}),
    response({"questions": [question("Notice period", True)],
              "demographic_questions": []}),
    response({"questions": [{"label": "Notice period", "required": True}]}),
    response({"questions": [{"label": "Notice period", "required": True,
                             "fields": [{"name": "q", "type": "input_text",
                                         "values": {}}]}]}),
])
def test_required_questions_falls_back_on_bad_status_or_shape(monkeypatch, reply):
    reply.headers["Location"] = "https://foreign.example/form"
    get = Mock(return_value=reply)
    monkeypatch.setattr(requests.Session, "get", get)
    assert form_questions.required_questions(
        "https://job-boards.greenhouse.io/example/jobs/123"
    ) is None
    assert get.call_count == 1


@pytest.mark.parametrize("name", [None, [], {}, "", " ", 123])
def test_required_questions_falls_back_on_invalid_field_name(monkeypatch, name):
    data = {"questions": [question("Required detail", True, name=name)]}
    monkeypatch.setattr(requests.Session, "get", Mock(return_value=response(data)))
    assert form_questions.required_questions(
        "https://job-boards.greenhouse.io/example/jobs/123"
    ) is None


def test_required_questions_falls_back_on_oversized_json(monkeypatch):
    reply = response({"questions": [question("Notice period", True)]})
    reply.content = b" " * (5 * 1024 * 1024 + 1)
    monkeypatch.setattr(requests.Session, "get", Mock(return_value=reply))
    assert form_questions.required_questions(
        "https://job-boards.greenhouse.io/example/jobs/123"
    ) is None


@pytest.mark.parametrize("failure", [requests.Timeout, ValueError])
def test_required_questions_falls_back_on_fetch_or_json_error(monkeypatch, failure):
    if failure is requests.Timeout:
        get = Mock(side_effect=failure)
    else:
        reply = response({})
        reply.json.side_effect = failure
        get = Mock(return_value=reply)
    monkeypatch.setattr(requests.Session, "get", get)
    assert form_questions.required_questions(
        "https://job-boards.greenhouse.io/example/jobs/123"
    ) is None


def install_boards(tmp_path, monkeypatch, boards):
    path = tmp_path / "boards.json"
    path.write_text(json.dumps(boards))
    monkeypatch.setattr(tool, "BOARDS_PATH", path)


def test_collection_reuses_ats_filters_limits_and_paces(tmp_path, monkeypatch):
    install_boards(tmp_path, monkeypatch, [
        ["lever", "skip", "Skip"], ["greenhouse", "example", None],
        ["greenhouse", "unused", "Unused"],
    ])
    jobs = [
        {"id": 1, "title": "Designer", "location": {"name": "Canada"}},
        {"id": 2, "title": "Backend Engineer", "location": {"name": "Canada"}},
        {"id": 3, "title": "Backend Engineer", "location": {"name": "Canada"}},
    ]
    replies = iter([response({"jobs": jobs}), response({"questions": [
        question("Email", True),
    ]})])
    calls = []

    def get(session, url, **kwargs):
        calls.append((url, kwargs, session.headers["User-Agent"]))
        return next(replies)

    monkeypatch.setattr(requests.Session, "get", get)
    monkeypatch.setattr(tool.time, "monotonic", lambda: 0)
    sleeps = []
    monkeypatch.setattr(tool.time, "sleep", sleeps.append)
    rows, counts = tool.collect(re.compile("canada", re.I), re.compile("Backend"), 1)
    assert len(rows) == 1
    assert counts == {"boards tried": 1}
    assert calls[0][0].endswith("/example/jobs")
    assert calls[1][0].endswith("/example/jobs/2")
    assert calls[1][1]["params"] == {"questions": "true"}
    assert all(call[1]["timeout"] == 10 for call in calls)
    assert all(call[1]["allow_redirects"] is False for call in calls)
    assert all("FormQuestions" in call[2] for call in calls)
    assert sleeps == [1]
    assert "collected_on" in rows[0]


@pytest.mark.parametrize("status", [401, 403, 429])
@pytest.mark.parametrize("retry_after", [None, "120"])
@pytest.mark.parametrize("at_detail", [False, True])
def test_refusals_stop_print_reason_and_save_previous_forms(
    tmp_path, monkeypatch, capsys, at_detail, status, retry_after,
):
    install_boards(tmp_path, monkeypatch, [
        ["greenhouse", "first", "First"],
        ["greenhouse", "example", None],
        ["greenhouse", "later", "Later"],
    ])
    board = {"jobs": [{
        "id": 1, "title": "Engineer", "location": {"name": "Canada"},
    }]}
    form = {"questions": [question("Email")]}
    refusal = response({}, status)
    if retry_after is not None:
        refusal.headers["Retry-After"] = retry_after
    replies = [response(board), response(form)]
    if at_detail:
        replies.append(response(board))
    replies.append(refusal)
    get = Mock(side_effect=replies)
    monkeypatch.setattr(requests.Session, "get", get)
    monkeypatch.setattr(tool.time, "sleep", lambda _: None)
    output = tmp_path / "forms.json"
    assert tool.main(["--output", str(output)]) == 1
    rows = json.loads(output.read_text())
    assert len(rows) == 1
    assert rows[0]["questions"] == form["questions"]
    printed = capsys.readouterr().out
    assert f"HTTP {status}" in printed
    assert HTTPStatus(status).phrase in printed
    assert "boards tried: 2" in printed
    assert f"stopped on {status}: 1" in printed
    if retry_after is None:
        assert "Retry-After" not in printed
    else:
        assert f"Retry-After: {retry_after}" in printed
    assert get.call_count == len(replies)


@pytest.mark.parametrize("at_detail", [False, True])
def test_missing_boards_are_not_failures_but_missing_forms_are(
    tmp_path, monkeypatch, capsys, at_detail,
):
    install_boards(tmp_path, monkeypatch, [
        ["greenhouse", "gone", "Gone"], ["greenhouse", "example", "Example"],
    ])
    board = {"jobs": [{
        "id": 1, "title": "Engineer", "location": {"name": "Canada"},
    }]}
    replies = [response({}, 404), response(board), response({"questions": []})]
    if at_detail:
        replies.insert(0, response(board))
    get = Mock(side_effect=replies)
    monkeypatch.setattr(requests.Session, "get", get)
    monkeypatch.setattr(tool.time, "sleep", lambda _: None)
    output = tmp_path / "forms.json"
    assert tool.main(["--output", str(output)]) == int(at_detail)
    assert len(json.loads(output.read_text())) == 1
    printed = capsys.readouterr().out
    if at_detail:
        assert "failed boards or forms: 1" in printed
        assert "boards not found" not in printed
    else:
        assert "boards not found: 1" in printed
        assert "failed boards or forms" not in printed
    assert get.call_count == len(replies)


@pytest.mark.parametrize("shape", ["null values", "null options", "missing options"])
def test_null_options_keep_the_form_and_summarise(tmp_path, monkeypatch, shape):
    item = question("First Name", True)
    if shape == "null values":
        item["fields"][0]["values"] = None
    else:
        del item["fields"]
        item.update(id=1, type="input_text")
        if shape == "null options":
            item["answer_options"] = None
    install_boards(tmp_path, monkeypatch, [["greenhouse", "example", "Example"]])
    get = Mock(side_effect=[
        response({"jobs": [{
            "id": 1, "title": "Engineer", "location": {"name": "Canada"},
        }]}),
        response({"questions": [item]}),
    ])
    monkeypatch.setattr(requests.Session, "get", get)
    monkeypatch.setattr(tool.time, "sleep", lambda _: None)
    rows, counts = tool.collect(re.compile("."), re.compile("."), 1)
    assert len(rows) == 1
    assert counts == {"boards tried": 1}
    assert tool.summarise(rows, Answers({}, {}))["name and contact"]["questions"] == 1
    assert list(tool.questions(rows[0]))[0][1][0].options == ()


def test_collector_keeps_successes_after_bad_boards_and_deduplicates_employers(
    tmp_path, monkeypatch,
):
    install_boards(tmp_path, monkeypatch, [
        ["greenhouse", "bad/slug", "Bad"],
        ["greenhouse", "example", None],
        ["greenhouse", "duplicate", "EXAMPLE"],
        ["greenhouse", "failing", "Failing"],
    ])
    replies = iter([
        response({"jobs": [{"id": 1, "title": "Engineer", "location": {}}]}),
        response({"questions": []}), response({}, 500),
    ])
    monkeypatch.setattr(requests.Session, "get", lambda *a, **k: next(replies))
    monkeypatch.setattr(tool.time, "sleep", lambda _: None)
    rows, counts = tool.collect(re.compile(".*"), re.compile("."), 10)
    assert len(rows) == 1
    assert counts["boards tried"] == 3
    assert counts["failed boards or forms"] == 2


@pytest.mark.parametrize("status", [401, 403, 429])
def test_session_refuses_redirects_and_further_requests_after_stop(monkeypatch, status):
    get = Mock(side_effect=[response({}, 302), response({}, status)])
    monkeypatch.setattr(requests.Session, "get", get)
    monkeypatch.setattr(tool.time, "sleep", lambda _: None)
    with tool.PoliteSession() as session:
        with pytest.raises(ValueError, match="Redirect refused"):
            session.get("https://example.com")
        with pytest.raises(requests.HTTPError):
            session.get("https://example.com")
        with pytest.raises(RuntimeError, match=str(status)):
            session.get("https://example.com")
    assert get.call_count == 2
