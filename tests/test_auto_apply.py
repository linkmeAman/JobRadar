"""Offline checks for the durable Greenhouse application runner."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest
import requests

import job_radar
from job_radar import auto_apply, dedupe, form_questions, question_matcher, scrape_state
from job_radar import form_answers as real_answers
from job_radar.form_answers import Answer, Answers, Question
from job_radar.form_questions import required_questions
from job_radar.greenhouse_form import Skip, _fits, _job_id, form_url

NOW = datetime(2026, 12, 29, 8, tzinfo=timezone.utc)


@pytest.fixture
def lane(tmp_path, monkeypatch):
    from job_radar.sources import ats_apis

    monkeypatch.setattr(dedupe, "DATABASE_PATH", tmp_path / "jobs.db")
    monkeypatch.setattr(scrape_state, "DATABASE_PATH", tmp_path / "jobs.db")
    boards = tmp_path / "boards.json"
    boards.write_text("[]")
    monkeypatch.setattr(ats_apis, "BOARDS_PATH", boards)
    monkeypatch.setattr(auto_apply, "_now", lambda: NOW)
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"synthetic resume for Asha Example")
    answers = ModuleType("job_radar.form_answers")
    answers.Question = Question
    answers.AnswersError = type("AnswersError", (ValueError,), {})
    answers.load = Mock(
        return_value=Answers({"resume_path": str(resume)}, {})
    )
    answers.problems = Mock(return_value=[])
    answers.blocked = Mock(return_value=None)
    answers.employer_bound = Mock(return_value=False)
    answers.about = real_answers.about
    # A model installed on this computer must not decide a test.
    monkeypatch.setattr(question_matcher, "certain", Mock(return_value=None))
    answers.answer = Mock(return_value=None)
    answers.cover_letter = Mock(return_value="Asha Example's cover letter")
    answers.question_id = (
        lambda question, country="", company="", job_id="": question.label.casefold()
    )
    answers._country = real_answers._country
    answers._country_bound = real_answers._country_bound
    answers.remember = Mock()
    answers._named_country = real_answers._named_country
    answers.INDIAN_STATES = real_answers.INDIAN_STATES
    form = ModuleType("job_radar.greenhouse_form")
    form.Skip = Skip
    form.BrowserUnavailable = type("BrowserUnavailable", (RuntimeError,), {})
    form._job_id = _job_id
    form._fits = _fits
    form.form_url = Mock(
        side_effect=lambda url, board: (
            url
            if "greenhouse.io/" in url
            else f"https://boards.greenhouse.io/{board}/jobs/1"
            if board
            else None
        )
    )
    form.apply = Mock()
    monkeypatch.setitem(sys.modules, answers.__name__, answers)
    monkeypatch.setitem(sys.modules, form.__name__, form)
    monkeypatch.setattr(job_radar, "form_answers", answers)
    monkeypatch.setattr(job_radar, "greenhouse_form", form, raising=False)
    monkeypatch.setattr(form_questions, "required_questions", Mock(return_value=None))
    monkeypatch.setattr(
        requests.Session, "request", Mock(side_effect=AssertionError("No network"))
    )
    notify = Mock()
    monkeypatch.setattr(auto_apply.notifier, "send_text", notify)
    monkeypatch.setattr(auto_apply, "_child", None)
    monkeypatch.setattr(auto_apply, "_paused_until", None, raising=False)
    monkeypatch.delenv("JOB_RADAR_APPLICATION_RESUME_PATH", raising=False)
    config = {
        "auto_apply": {
            "answers_path": str(tmp_path / "answers.yaml"),
            "saved_answers_path": str(tmp_path / "saved.json"),
            "evidence_path": str(tmp_path / "evidence"),
            "profile_path": str(tmp_path / "chrome"),
        },
        "notifications": {"timezone": "Asia/Kolkata"},
    }
    return SimpleNamespace(
        config=config,
        answers=answers,
        form=form,
        notify=notify,
        tmp=tmp_path,
        resume=resume,
    )


def query(sql, values=()):
    with auto_apply._connect() as connection:
        result = connection.execute(sql, values).fetchall()
    connection.close()
    return result


def job(identity="aaaaaa", **changes):
    values = dict(
        job_id=identity,
        title="Backend Engineer",
        company="Example Labs",
        site="ats:greenhouse",
        job_url=f"https://boards.greenhouse.io/ex/jobs/{identity}",
        description="Build APIs with Python",
        country="India",
        city="Pune",
        first_seen_at=NOW.isoformat(),
        last_seen_at=NOW.isoformat(),
        matched=1,
        country_eligible=1,
        description_complete=1,
        action_priority=70,
    )
    values.update(changes)
    query(
        f"INSERT INTO market_jobs({','.join(values)}) "
        f"VALUES({','.join('?' * len(values))})",
        tuple(values.values()),
    )
    query(
        "INSERT INTO seen_jobs(job_id,title,company,site) VALUES(?,?,?,?)",
        (identity, values["title"], values["company"], values["site"]),
    )
    return identity


def form_run(identity, status, *, attempts=1, questions=(), at=NOW):
    query(
        """INSERT INTO form_runs(job_id,system,form_url,status,questions,attempts,
                                  created_at,updated_at,sent_at)
             VALUES(?,'greenhouse','https://boards.greenhouse.io/ex/jobs/1',?,?,?,?,?,?)""",
        (
            identity,
            status,
            json.dumps([asdict(q) for q in questions]),
            attempts,
            at.isoformat(),
            at.isoformat(),
            at.isoformat() if status in {"sending", "unsure", "confirmed"} else None,
        ),
    )


def result(status="confirmed", *, unanswered=(), sent=()):
    return SimpleNamespace(
        status=status, reason="Synthetic reason", unanswered=unanswered, sent=sent
    )


def test_switch_defaults_off_and_only_valid_answers_enable(lane):
    assert auto_apply.overview(lane.config)["on"] is False
    lane.answers.problems.return_value = ["Email is required"]
    with pytest.raises(ValueError, match="Email is required"):
        auto_apply.turn(lane.config, True)
    assert not auto_apply._on()
    lane.answers.load.side_effect = lane.answers.AnswersError("Answers file is missing")
    assert auto_apply.overview(lane.config)["problems"] == ["Answers file is missing"]
    auto_apply.turn(lane.config, False)
    lane.answers.load.side_effect = None
    lane.answers.problems.return_value = []
    auto_apply.turn(lane.config, True)
    assert auto_apply._on()
    with pytest.raises(ValueError):
        auto_apply.turn(lane.config, "yes")


@pytest.mark.parametrize(
    "changes",
    [
        {"matched": 0},
        {"country_eligible": 0},
        {"site": "linkedin"},
        {"action_priority": 49},
        {"description_complete": 0},
        {"description": ""},
        {"first_seen_at": (NOW - timedelta(days=4)).isoformat()},
        {"job_url": "https://careers.example.com/job/1"},
        {"company": ""},
        {"first_seen_at": (NOW + timedelta(days=1)).isoformat()},
    ],
)
def test_due_excludes_ineligible_jobs(lane, changes):
    job(**changes)
    assert auto_apply.due(lane.config, NOW) == []


@pytest.mark.parametrize(
    "decision", ["reject", "ineligible", "save", "network_first", "apply"]
)
def test_due_respects_inbox_decisions(lane, decision):
    job()
    query(
        "INSERT INTO job_triage(job_id,decision,decided_at,updated_at) VALUES(?,?,?,?)",
        ("aaaaaa", decision, NOW.isoformat(), NOW.isoformat()),
    )
    assert not auto_apply.due(lane.config)


@pytest.mark.parametrize(
    "hide", ["inactive", "irrelevant", "application", "never_apply"]
)
def test_due_respects_other_owner_exclusions(lane, hide):
    job()
    if hide == "inactive":
        query("UPDATE seen_jobs SET is_active=0")
    elif hide == "irrelevant":
        query(
            "INSERT INTO job_feedback VALUES('aaaaaa','irrelevant',?)",
            (NOW.isoformat(),),
        )
    elif hide == "application":
        auto_apply.application_tracker.mark_applied("aaaaaa")
    else:
        lane.answers.load.return_value = Answers(
            {"never_apply": ["Example Labs"]}, {}
        )
    assert auto_apply.due(lane.config) == []


def test_priority_local_day_limit_and_recent_opening(lane):
    job("older", company="Elsewhere", action_priority=80)
    form_run("older", "confirmed", at=NOW - timedelta(hours=9))
    job("low", company="Low", action_priority=50)
    job("high", company="High", action_priority=99)
    lane.config["auto_apply"]["max_per_day"] = 1
    # 23:00 UTC is already today in the owner's timezone.
    assert auto_apply.due(lane.config) == []
    query("UPDATE form_runs SET sent_at=?", ((NOW - timedelta(hours=14)).isoformat(),))
    assert [row["job_id"] for row in auto_apply.due(lane.config)] == ["high"]
    lane.config["auto_apply"]["max_per_day"] = 10
    job("duplicate", company="Elsewhere", title="Backend Engineer")
    assert [row["job_id"] for row in auto_apply.due(lane.config)] == ["high", "low"]


@pytest.mark.parametrize(
    "status,attempts,expected",
    [
        ("retry", 1, True),
        ("retry", 2, False),
        ("filling", 1, False),
        ("sending", 1, False),
        ("confirmed", 1, False),
        ("unsure", 1, False),
        ("skipped", 1, False),
    ],
)
def test_due_retry_policy(lane, status, attempts, expected):
    job()
    form_run("aaaaaa", status, attempts=attempts)
    assert bool(auto_apply.due(lane.config)) is expected


def test_question_overview_save_and_reconsider(lane):
    job()
    question = Question("different-key", "Notice period", "text", True)
    form_run("aaaaaa", "skipped", questions=(question,))
    assert not auto_apply.due(lane.config)
    overview = auto_apply.overview(lane.config)
    assert overview["questions"] == [
        {
            "question_id": "notice period",
            "label": "Notice period",
            "kind": "text",
            "options": [],
            "jobs": 1,
            "suggestion": None,
            "about": "",
        }
    ]
    auto_apply.save_answer(lane.config, "notice period", "30 days")
    lane.answers.remember.assert_called_once_with(
        Path(lane.config["auto_apply"]["saved_answers_path"]),
        question,
        "30 days",
        country="India",
        company="Example Labs",
        job_id="aaaaaa",
    )
    lane.answers.remember.side_effect = ValueError("Wrong value")
    with pytest.raises(ValueError, match="Wrong value"):
        auto_apply.save_answer(lane.config, "notice period", False)
    with pytest.raises(ValueError, match="unknown question"):
        auto_apply.save_answer(lane.config, "missing", "hello")
    lane.answers.answer.return_value = Answer("30 days", "saved")
    assert len(auto_apply.due(lane.config)) == 1
    assert not auto_apply.overview(lane.config)["questions"]
    lane.answers.blocked.return_value = "Assessment required"
    assert not auto_apply.due(lane.config)
    with pytest.raises(Skip, match="Assessment required"):
        auto_apply._resolve(question, lane.answers.load.return_value, {})


def test_dashboard_work_permission_answers_are_country_bound(lane):
    Path(lane.config["auto_apply"]["answers_path"]).write_text("{}")
    lane.answers.load.side_effect = real_answers.load
    lane.answers.answer = real_answers.answer
    lane.answers.question_id = real_answers.question_id
    lane.answers.remember = real_answers.remember
    question = Question(
        "authorization",
        "Are you legally authorized to work in the country where this job is located?",
        "select",
        True,
        ("Yes", "No"),
    )
    ordinary = Question("name", "Name pronunciation", "text", True)
    for identity, country, city in (
        ("india", "India", "Pune"),
        ("inferred", None, "Hyderabad, India"),
        ("canada", "Canada", "Toronto"),
        ("unknown", None, "Remote - Global"),
    ):
        job(identity, country=country, city=city)
        form_run(identity, "skipped", questions=(question, ordinary))
    india_id = real_answers.question_id(question, "India")
    canada_id = real_answers.question_id(question, "Canada")
    unknown_id = real_answers.question_id(question, job_id="unknown")
    ordinary_id = real_answers.question_id(ordinary)
    questions = auto_apply.overview(lane.config)["questions"]
    assert {item["question_id"]: item["jobs"] for item in questions} == {
        india_id: 2,
        canada_id: 1,
        unknown_id: 1,
        ordinary_id: 4,
    }
    auto_apply.save_answer(lane.config, india_id, "Yes")
    auto_apply.save_answer(lane.config, ordinary_id, "AH-sha")
    assert {
        item["question_id"] for item in auto_apply.overview(lane.config)["questions"]
    } == {
        canada_id,
        unknown_id,
    }
    auto_apply.save_answer(lane.config, unknown_id, "No")
    assert [
        item["question_id"] for item in auto_apply.overview(lane.config)["questions"]
    ] == [canada_id]


def test_named_work_country_save_overview_edit_reuse_and_worker(lane, monkeypatch):
    Path(lane.config["auto_apply"]["answers_path"]).write_text(json.dumps({
        "resume_path": str(lane.resume),
    }))
    lane.answers.load.side_effect = real_answers.load
    for name in ("answer", "question_id", "remember"):
        setattr(lane.answers, name, getattr(real_answers, name))
    question = Question(
        "authorization",
        "Example Labs currently does not sponsor or transfer visas. Are you legally "
        "authorized to work in the United States without company support?",
        "text",
        True,
    )

    def apply(*_, resolve, before_submit, **__):
        found = resolve(question)
        if found is None:
            return result("skipped", unanswered=(question,))
        before_submit()
        return result(sent=((question.label, found.value),))

    lane.form.apply.side_effect = apply
    notify = Mock(wraps=auto_apply._notify)
    monkeypatch.setattr(auto_apply, "_notify", notify)
    auto_apply.turn(lane.config, True)
    job("aaaaaa", country=None, city="Remote")
    assert auto_apply.run(lane.config) == 1
    assert notify.call_args.args[3] == 1
    assert auto_apply._asked(lane.config, "aaaaaa") == (question,)
    shown, = auto_apply.overview(lane.config)["questions"]
    identity = real_answers.question_id(question, "United States")
    assert shown["question_id"] == identity
    assert auto_apply.due(lane.config) == []
    waiting, = auto_apply._due(lane.config, waiting_for_answers=True)
    assert waiting["open_questions"] == {identity}

    # A second unanswered form shares the dashboard ID and is not a new question.
    job("bbbbbb", country=None, city="Remote", company="Later Example Labs")
    assert auto_apply.run(lane.config) == 1
    assert notify.call_args.args[3] == 0
    assert auto_apply.overview(lane.config)["questions"][0]["jobs"] == 2
    auto_apply.save_answer(lane.config, identity, "Yes")
    shown = auto_apply.overview(lane.config)
    assert shown["questions"] == []
    assert [(item["question_id"], item["value"]) for item in shown["answers"]] == [
        (identity, "Yes"),
    ]
    auto_apply.save_answer(lane.config, identity, "No")
    assert auto_apply.overview(lane.config)["answers"][0]["value"] == "No"

    job("cccccc", country=None, city="Remote", company="Next Example Labs")
    form_run("cccccc", "skipped", questions=(replace(question, key="another-key"),))
    job("dddddd", country="Canada", company="Elsewhere Example Labs")
    form_run("dddddd", "skipped", questions=(question,))
    assert {row["job_id"] for row in auto_apply.due(lane.config)} == {
        "aaaaaa", "bbbbbb", "cccccc",
    }
    remaining, = auto_apply.overview(lane.config)["questions"]
    assert remaining["question_id"] == real_answers.question_id(question, "Canada")
    assert auto_apply.run(lane.config) == 3
    assert {row[0] for row in query("SELECT job_id FROM applications")} == {
        "aaaaaa", "bbbbbb", "cccccc",
    }
    # Successful runs clear missing questions; editing still works via _asked.
    assert query("SELECT questions FROM form_runs WHERE job_id='aaaaaa'") == [("[]",)]
    auto_apply.save_answer(lane.config, identity, "Yes")
    assert auto_apply.overview(lane.config)["answers"][0]["value"] == "Yes"
    saved = json.loads(
        Path(lane.config["auto_apply"]["saved_answers_path"]).read_text()
    )
    assert set(saved) == {identity}
    assert saved[identity]["country"] == "united states"


@pytest.mark.parametrize("label", [
    "Are you legally authorized to work in the United States or Canada?",
    "Please tell us about your work authorization.",
    "Are you authorized to work in the United States or in the country "
    "where this role is based?",
    "Work permission details",
    "Do you require sponsorship now or will you require sponsorship in the future?",
])
def test_permission_without_a_country_is_saved_for_that_job_only(lane, label):
    Path(lane.config["auto_apply"]["answers_path"]).write_text("{}")
    lane.answers.load.side_effect = real_answers.load
    for name in ("answer", "question_id", "remember"):
        setattr(lane.answers, name, getattr(real_answers, name))
    Path(lane.config["auto_apply"]["answers_path"]).write_text(json.dumps({
        "resume_path": str(lane.resume),
    }))
    question = Question("authorization", label, "text", True)
    # The same employer and wording, but other jobs, one of them in a known country.
    for identity, title, country in (
        ("aaaaaa", "Backend Engineer", None),
        ("bbbbbb", "Platform Engineer", None),
        ("cccccc", "Data Engineer", "India"),
    ):
        job(identity, title=title, country=country, city="Remote",
            company="Example Labs")
        form_run(identity, "skipped", questions=(question,))
    shown = {
        item.get("company"): item["question_id"]
        for item in auto_apply.overview(lane.config)["questions"]
    }
    assert set(shown) == {
        "Example Labs, Backend Engineer", "Example Labs, Platform Engineer", None,
    }
    for value in ("Yes", "No"):
        auto_apply.save_answer(
            lane.config, shown["Example Labs, Backend Engineer"], value
        )
        left = auto_apply.overview(lane.config)["questions"]
        assert {item.get("company") for item in left} == {
            "Example Labs, Platform Engineer", None,
        }
        assert [row["job_id"] for row in auto_apply.due(lane.config)] == ["aaaaaa"]
    record, = json.loads(
        Path(lane.config["auto_apply"]["saved_answers_path"]).read_text()
    ).values()
    assert record["job_id"] == "aaaaaa" and record["value"] == "No"
    assert "country" not in record


def test_board_lookup_uses_source_company_names(tmp_path, monkeypatch):
    from job_radar.sources import ats_apis

    path = tmp_path / "boards.json"
    path.write_text(
        json.dumps(
            [
                ["greenhouse", "made-up", "Asha Example Labs"],
                ["greenhouse", "another", "Asha Example Labs"],
                ["greenhouse", "plain-board", None],
                ["lever", "other", "Other Example"],
            ]
        )
    )
    monkeypatch.setattr(ats_apis, "BOARDS_PATH", path)
    monkeypatch.setattr(scrape_state, "DATABASE_PATH", tmp_path / "jobs.db")
    boards = auto_apply._boards()
    assert boards[dedupe.normalize_company("Asha Example Labs")] == {
        "made-up",
        "another",
    }
    assert boards[dedupe.normalize_company("Plain-board")] == {"plain-board"}
    assert dedupe.normalize_company("Other Example") not in boards


@pytest.mark.parametrize("source", ["configured", "discovered"])
def test_new_board_reaches_own_domain_only_when_unambiguous(lane, source):
    lane.form.form_url.side_effect = form_url
    job(job_url="https://careers.example.com/job?gh_jid=123")
    company = {"provider": "greenhouse", "slug": "example", "name": "Example Labs"}

    def add(entry):
        if source == "configured":
            lane.config.setdefault("ats_companies", []).append(entry)
        else:
            scrape_state.save_discovered_company(
                entry["provider"], entry["slug"], entry["name"]
            )

    assert not auto_apply.due(lane.config)
    add(company)
    add(company)
    assert [item["form_url"] for item in auto_apply.due(lane.config)] == [
        "https://job-boards.greenhouse.io/embed/job_app?for=example&token=123"
    ]
    add(company | {"provider": "ashby", "slug": "ashby-example"})
    assert len(auto_apply.due(lane.config)) == 1
    add(company | {"slug": "another"})
    assert not auto_apply.due(lane.config)


def test_new_board_does_not_drop_a_job_with_its_own_greenhouse_address(lane):
    lane.form.form_url.side_effect = form_url
    url = "https://boards.greenhouse.io/example/jobs/123"
    job(job_url=url)
    scrape_state.save_discovered_company("greenhouse", "example-india", "Example Labs")
    assert [item["form_url"] for item in auto_apply.due(lane.config)] == [url]


def test_board_ambiguity_includes_shipped_configured_and_discovered(lane):
    from job_radar.sources import ats_apis

    ats_apis.BOARDS_PATH.write_text(
        json.dumps([["greenhouse", "shipped", "Example Labs"]])
    )
    lane.config["ats_companies"] = [
        {"provider": "greenhouse", "slug": "configured", "name": "Example Labs"}
    ]
    scrape_state.save_discovered_company("greenhouse", "discovered", "Example Labs")
    assert auto_apply._boards(lane.config)["example labs"] == {
        "shipped", "configured", "discovered"
    }
    lane.form.form_url.side_effect = form_url
    job(job_url="https://careers.example.com/job?gh_jid=123")
    assert not auto_apply.due(lane.config)


@pytest.mark.parametrize("source", ["shipped", "configured", "discovered"])
def test_board_lookup_normalizes_slugs_before_detecting_ambiguity(lane, source):
    from job_radar.sources import ats_apis

    lane.form.form_url.side_effect = form_url
    job(job_url="https://careers.example.com/job?gh_jid=123")
    if source == "shipped":
        ats_apis.BOARDS_PATH.write_text(
            json.dumps([["greenhouse", " Example ", "Example Labs"]])
        )
    elif source == "configured":
        lane.config["ats_companies"] = [
            {"provider": "greenhouse", "slug": " Example ", "name": "Example Labs"}
        ]
    else:
        query(
            "INSERT INTO discovered_companies(provider,slug,company_name,discovered_at) "
            "VALUES('greenhouse',?,?,?)",
            (" Example ", "Example Labs", NOW.isoformat()),
        )
    scrape_state.save_discovered_company("greenhouse", "example", "Example Labs")
    assert auto_apply._boards(lane.config)["example labs"] == {"example"}
    assert [item["form_url"] for item in auto_apply.due(lane.config)] == [
        "https://job-boards.greenhouse.io/embed/job_app?for=example&token=123"
    ]


def test_new_boards_preserve_other_due_selection(lane):
    lane.form.form_url.side_effect = form_url
    job("direct", company="Direct Employer", action_priority=90,
        job_url="https://boards.greenhouse.io/direct/jobs/456")
    job("own", job_url="https://careers.example.com/job?gh_jid=123")
    for identity, changes in [
        ("linkedin", {"site": "linkedin"}),
        ("ashby", {"site": "ats:ashby"}),
        ("lever", {"site": "ats:lever"}),
        ("low", {"action_priority": 49}),
        ("old", {"first_seen_at": (NOW - timedelta(days=4)).isoformat()}),
        ("country", {"country_eligible": 0}),
        ("unmatched", {"matched": 0}),
        ("incomplete", {"description_complete": 0}),
    ]:
        job(identity, job_url="https://careers.example.com/job?gh_jid=789", **changes)
    before = auto_apply.due(lane.config)
    scrape_state.save_discovered_company("greenhouse", "example", "Example Labs")
    after = auto_apply.due(lane.config)
    assert [item["job_id"] for item in before] == ["direct"]
    assert [item["job_id"] for item in after] == ["direct", "own"]
    assert [item for item in after if item["job_id"] != "own"] == before


def test_confirmed_gate_tracking_evidence_and_notification(lane):
    job()
    auto_apply.turn(lane.config, True)

    def apply(url, **kwargs):
        assert query("SELECT status FROM form_runs") == [("filling",)]
        assert kwargs["resume"] == lane.resume
        kwargs["before_submit"]()
        assert query("SELECT status,sent_at FROM form_runs") == [
            ("sending", NOW.isoformat())
        ]
        return result(sent=(("Email", "asha@example.com"),))

    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == 1
    assert query("SELECT status,channel FROM applications") == [
        ("submitted", "greenhouse")
    ]
    assert query("SELECT status FROM form_runs") == [("confirmed",)]
    auto_apply._write_private(
        auto_apply._asked_path(lane.config, "aaaaaa"),
        [
            asdict(Question(label.lower(), label, "text", False))
            for label in ("Email", "Website")
        ],
    )
    shown = auto_apply.overview(lane.config)["runs"][0]
    assert shown["sent"] == [{"label": "Email", "value": "asha@example.com"}]
    assert shown["left_empty"] == ["Website"]
    assert shown["sent_at"] == NOW.isoformat()
    assert shown["job_url"].startswith("https://boards.greenhouse.io/")
    assert (
        auto_apply._evidence_path(lane.config, "aaaaaa").stat().st_mode & 0o777 == 0o600
    )
    assert "asha@example.com" not in repr(query("SELECT * FROM form_runs"))
    assert "asha@example.com" not in lane.notify.call_args.args[0]
    assert lane.notify.call_args.args[0].startswith("Applied:")
    assert auto_apply.run(lane.config) == 0
    lane.notify.assert_called_once()


@pytest.mark.parametrize("after_gate,status", [(True, "unsure"), (False, "skipped")])
def test_errors_are_conservative_and_private(lane, after_gate, status, caplog):
    job()
    auto_apply.turn(lane.config, True)

    def apply(url, **kwargs):
        if after_gate:
            kwargs["before_submit"]()
        raise RuntimeError("asha@example.com")

    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == 1
    assert query("SELECT status FROM form_runs") == [(status,)]
    assert query("SELECT * FROM applications") == []
    assert "asha@example.com" not in caplog.text
    assert "asha@example.com" not in repr(lane.notify.call_args)


def test_gate_rechecks_switch_and_owner_choice(lane):
    job()
    auto_apply.turn(lane.config, True)

    def apply(url, **kwargs):
        auto_apply.turn(lane.config, False)
        kwargs["before_submit"]()
        pytest.fail("Gate must raise before any click")

    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == 1
    assert query("SELECT status,sent_at FROM form_runs") == [("skipped", None)]


def test_crash_recovery_never_sends_twice(lane):
    job()
    auto_apply.turn(lane.config, True)

    def crash(url, **kwargs):
        kwargs["before_submit"]()
        raise KeyboardInterrupt

    lane.form.apply.side_effect = crash
    with pytest.raises(KeyboardInterrupt):
        auto_apply.run(lane.config)
    assert query("SELECT status FROM form_runs") == [("sending",)]
    assert auto_apply.run(lane.config) == 0
    assert query("SELECT status FROM form_runs") == [("unsure",)]
    assert query("SELECT * FROM applications") == []
    lane.form.apply.assert_called_once()
    auto_apply.application_tracker.mark_applied("aaaaaa", channel="greenhouse")
    auto_apply.run(lane.config)
    assert query("SELECT status FROM form_runs") == [("confirmed",)]


def test_filling_recovery_retries_only_once(lane):
    job()
    form_run("aaaaaa", "filling")
    auto_apply.turn(lane.config, True)
    lane.form.apply.return_value = result("retry")
    assert auto_apply.run(lane.config) == 1
    assert query("SELECT status,attempts FROM form_runs") == [("skipped", 2)]
    assert auto_apply.run(lane.config) == 0


def test_two_uncertain_results_turn_off(lane, monkeypatch):
    job("aaaaaa")
    job("bbbbbb", company="Another Example")
    job("cccccc", company="Third Example")
    auto_apply.turn(lane.config, True)
    monkeypatch.setattr(auto_apply, "_now", lambda: NOW + timedelta(seconds=1))

    def apply(url, **kwargs):
        kwargs["before_submit"]()
        return result("unsure")

    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == 2
    assert not auto_apply._on()
    assert "switched off" in lane.notify.call_args.args[0]
    assert lane.notify.call_count == 2


def test_notifications_cannot_change_confirmed_result(lane):
    job()
    auto_apply.turn(lane.config, True)
    lane.notify.side_effect = RuntimeError("transport failed")

    def apply(url, **kwargs):
        kwargs["before_submit"]()
        return result()

    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == 1
    assert query("SELECT status FROM form_runs") == [("confirmed",)]
    assert len(query("SELECT * FROM applications")) == 1


def test_unconfirmed_result_without_gate_cannot_record_application(lane):
    job()
    auto_apply.turn(lane.config, True)
    lane.form.apply.return_value = result("confirmed")
    auto_apply.run(lane.config)
    assert query("SELECT status FROM form_runs") == [("skipped",)]
    assert not query("SELECT * FROM applications")


def test_resume_fallback_and_single_instance(lane, monkeypatch):
    job()
    auto_apply.turn(lane.config, True)
    lane.answers.load.return_value = Answers({}, {})
    paths = Mock(return_value=[str(lane.resume)])
    monkeypatch.setattr(auto_apply.document_library, "resume_paths", paths)
    lane.form.apply.return_value = result("skipped")
    with auto_apply.run_lock.single_instance(
        dedupe.DATABASE_PATH.with_suffix(".autoapply.lock")
    ):
        assert auto_apply.run(lane.config) == 0
    assert auto_apply.run(lane.config) == 1
    paths.assert_called_once_with({})
    assert lane.form.apply.call_args.kwargs["resume"] == lane.resume


def test_child_start_checks_run_off_telegram_thread(lane, monkeypatch):
    thread = Mock()
    monkeypatch.setattr(auto_apply.threading, "Thread", thread)
    popen = Mock()
    popen.return_value.poll.return_value = None
    monkeypatch.setattr(auto_apply.subprocess, "Popen", popen)
    job()
    auto_apply.turn(lane.config, True)
    auto_apply.maybe_start(lane.config)
    popen.assert_not_called()
    thread.call_args.kwargs["target"]()
    assert popen.call_args.args[0] == [sys.executable, "-m", "job_radar.auto_apply"]
    assert popen.call_args.kwargs.get("stderr") is None
    auto_apply.maybe_start(lane.config)
    thread.call_args.kwargs["target"]()
    popen.assert_called_once()


def test_autoapply_commands_are_short_and_help_lists_them(lane, monkeypatch):
    from job_radar import application_tracker
    from job_radar import main as entrypoint

    monkeypatch.setattr(entrypoint, "load_config", lambda: lane.config)
    reply = application_tracker._command_reply("/autoapply")
    assert "off" in reply and len(reply.splitlines()) <= 3
    assert "on" in application_tracker._command_reply("/autoapply on")
    assert "off" in application_tracker._command_reply("/autoapply off")
    assert "Usage:" in application_tracker._command_reply("/autoapply yes")
    assert "Usage:" in application_tracker._command_reply("/autoapply on extra")
    assert "/autoapply" in application_tracker._command_reply("/help")
    lane.answers.problems.return_value = ["Email is required"]
    assert "Email is required" in application_tracker._command_reply("/autoapply on")
    assert not auto_apply._on()


@pytest.mark.parametrize("status", ["filling", "sending", "unsure"])
def test_only_child_recovers_without_new_due_jobs(lane, monkeypatch, status):
    job()
    form_run("aaaaaa", status, attempts=2)
    if status == "unsure":
        auto_apply.application_tracker.mark_applied("aaaaaa")
    auto_apply.turn(lane.config, True)
    thread = Mock()
    monkeypatch.setattr(auto_apply.threading, "Thread", thread)
    popen = Mock()
    monkeypatch.setattr(auto_apply.subprocess, "Popen", popen)
    auto_apply.maybe_start(lane.config)
    thread.call_args.kwargs["target"]()
    assert query("SELECT status FROM form_runs") == [(status,)]
    lane.notify.assert_not_called()
    popen.assert_called_once()
    auto_apply.run(lane.config)
    expected = {"filling": "skipped", "sending": "unsure", "unsure": "confirmed"}
    assert query("SELECT status FROM form_runs") == [(expected[status],)]


def test_send_gate_cannot_be_used_twice(lane):
    job()
    auto_apply.turn(lane.config, True)

    def apply(url, **kwargs):
        kwargs["before_submit"]()
        kwargs["before_submit"]()
        pytest.fail("Second gate must raise")

    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == 1
    assert query("SELECT status FROM form_runs") == [("unsure",)]
    assert not query("SELECT * FROM applications")


def test_skipped_job_does_not_hold_up_next_job(lane):
    job("aaaaaa", action_priority=99)
    job("bbbbbb", company="Second Example", action_priority=70)
    lane.config["auto_apply"]["max_per_day"] = 1
    auto_apply.turn(lane.config, True)
    lane.form.apply.return_value = result("retry")
    assert auto_apply.run(lane.config) == 2
    assert lane.form.apply.call_count == 2


def api_question(label="Why this role?", *, required=True, kind="textarea", key="q"):
    return {"label": label, "required": required,
            "fields": [{"name": key, "type": kind}]}


def public_questions(monkeypatch, data, *, status=200):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(data).encode()
    get = Mock(return_value=response)
    monkeypatch.setattr(requests.Session, "get", get)
    monkeypatch.setattr(form_questions, "required_questions", required_questions)
    return get


def test_public_unanswered_saves_alerts_and_retries_after_answer(lane, monkeypatch):
    job(job_url="https://boards.greenhouse.io/example/jobs/123")
    public_questions(monkeypatch, {"questions": [api_question()]})
    notify = Mock(wraps=auto_apply._notify)
    monkeypatch.setattr(auto_apply, "_notify", notify)
    auto_apply.turn(lane.config, True)
    assert auto_apply.run(lane.config) == 1
    lane.form.apply.assert_not_called()
    assert query("SELECT status,reason,sent_at FROM form_runs") == [
        ("skipped", "required questions have no answer", None)
    ]
    stored = json.loads(auto_apply._asked_path(lane.config, "aaaaaa").read_text())
    assert stored == [asdict(Question("q", "Why this role?", "textarea", True))
                      | {"options": []}]
    assert "Why this role?" in lane.notify.call_args.args[0]
    assert notify.call_args.args[3] == 1
    lane.answers.answer.return_value = Answer("I build invented systems.", "saved")

    def apply(*_, before_submit, **__):
        before_submit()
        return result()

    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == 1
    lane.form.apply.assert_called_once()
    assert query("SELECT status FROM form_runs") == [("confirmed",)]


def test_early_check_keeps_questions_an_earlier_form_showed(lane, monkeypatch):
    waiting = job(job_url="https://boards.greenhouse.io/example/jobs/123")
    shown = Question("optional", "Anything else?", "textarea", False)
    stale = Question("q", "Older wording", "textarea", True)
    auto_apply._write_private(
        auto_apply._asked_path(lane.config, waiting), [asdict(shown), asdict(stale)]
    )
    public_questions(monkeypatch, {"questions": [api_question()]})
    auto_apply.turn(lane.config, True)
    assert auto_apply.run(lane.config) == 1
    lane.form.apply.assert_not_called()
    assert [item.label for item in auto_apply._asked(lane.config, waiting)] == [
        "Why this role?", "Anything else?",
    ]


def test_public_question_already_known_is_not_counted_new(lane, monkeypatch):
    old = job("old", title="Different role")
    question = Question("previous", "Why this role?", "textarea", True)
    form_run(old, "skipped", questions=(question,))
    job(job_url="https://boards.greenhouse.io/example/jobs/123")
    public_questions(monkeypatch, {"questions": [api_question()]})
    notify = Mock(wraps=auto_apply._notify)
    monkeypatch.setattr(auto_apply, "_notify", notify)
    auto_apply.turn(lane.config, True)
    assert auto_apply.run(lane.config) == 1
    assert notify.call_args.args[3] == 0
    lane.form.apply.assert_not_called()


def test_public_blocked_question_skips_chrome(lane, monkeypatch):
    job(job_url="https://boards.greenhouse.io/example/jobs/123")
    public_questions(monkeypatch, {"questions": [api_question("Passport number")]})
    lane.answers.blocked.side_effect = real_answers.blocked
    auto_apply.turn(lane.config, True)
    assert auto_apply.run(lane.config) == 1
    lane.form.apply.assert_not_called()
    assert query("SELECT status,reason FROM form_runs") == [
        ("skipped", "The form requests sensitive identity or financial details.")
    ]
    assert auto_apply._asked_path(lane.config, "aaaaaa").exists()
    assert "sensitive identity" in lane.notify.call_args.args[0]


@pytest.mark.parametrize("failure", [
    "answered", "error", "404", "bad json", "odd json", "foreign host",
    "redirect", "optional", "voluntary", "two fields", "resolution error",
])
def test_public_check_falls_through_to_chrome(lane, monkeypatch, failure):
    url = "https://boards.greenhouse.io/example/jobs/123"
    if failure == "foreign host":
        url = "https://foreign.example/example/jobs/123"
    job(job_url=url)
    # Test the fetch boundary even though the old lane fixture accepts any form URL.
    lane.form.form_url.side_effect = lambda *_: url
    item = api_question()
    row = {"questions": [item]}
    if failure == "optional":
        item["required"] = False
    elif failure == "voluntary":
        row = {"questions": [], "compliance": [{"questions": [item]}]}
    elif failure == "two fields":
        item["fields"].append({"name": "other", "type": "input_text"})
    elif failure == "odd json":
        row = {"questions": [item, {"required": "yes"}]}
    get = public_questions(monkeypatch, row, status=404 if failure == "404" else 200)
    if failure == "error":
        get.side_effect = requests.Timeout("invented timeout")
    elif failure == "bad json":
        get.return_value._content = b"not JSON"
    elif failure == "redirect":
        get.return_value.status_code = 302
        get.return_value.headers["Location"] = "https://foreign.example/form"
    elif failure == "answered":
        lane.answers.answer.return_value = Answer("Invented reason.", "saved")
    elif failure == "resolution error":
        lane.answers.answer.side_effect = ValueError("Invented resolution error")
    lane.form.apply.return_value = result("skipped")
    auto_apply.turn(lane.config, True)
    assert auto_apply.run(lane.config) == 1
    lane.form.apply.assert_called_once()
    if failure == "foreign host":
        get.assert_not_called()


@pytest.mark.parametrize("kept,boards,expected", [
    ("specific", {"first", "second"}, "specific"),
    ("bad/board", {"first", "second"}, None),
    (123, {"first", "second"}, None),
    (None, {"first", "second"}, None),
    (None, {"first"}, "first"),
    ("bad/board", {"first"}, "first"),
])
def test_due_prefers_kept_board_then_old_company_rule(
    lane, monkeypatch, kept, boards, expected,
):
    job(job_url="https://careers.example.com/job?gh_jid=123",
        raw_payload=json.dumps({"greenhouse_board": kept}))
    monkeypatch.setattr(auto_apply, "_boards", lambda _: {"example labs": boards})
    lane.form.form_url.side_effect = form_url
    found = auto_apply.due(lane.config)
    assert bool(found) is bool(expected)
    if expected:
        assert found[0]["form_url"] == (
            "https://job-boards.greenhouse.io/embed/job_app?"
            f"for={expected}&token=123"
        )


@pytest.mark.parametrize("history,days,limit,expected", [
    ("applications", 0, 2, False),
    ("forms", 0, 2, False),
    ("unsure", 0, 2, False),
    ("planned", 0, 2, True),
    ("applications", 31, 2, True),
    ("forms", 31, 2, True),
    ("applications", 30, 2, False),
    ("both", 0, 3, True),
    ("applications", 0, 0, True),
])
def test_company_cap_counts_distinct_recent_sent_jobs(
    lane, history, days, limit, expected,
):
    job()
    lane.config["auto_apply"]["max_per_company_30d"] = limit
    at = NOW - timedelta(days=days)
    for identity in ("bbbbbb", "cccccc"):
        job(identity, title=f"Other {identity}", company="Example Labs Inc.")
        if history in {"applications", "both", "planned"}:
            auto_apply.application_tracker.mark_applied(identity, now=at)
            if history == "planned":
                query("UPDATE applications SET status='planned' WHERE job_id=?",
                      (identity,))
        if history in {"forms", "both", "unsure"}:
            form_run(identity, "unsure" if history == "unsure" else "confirmed", at=at)
            if history == "unsure":
                query("UPDATE form_runs SET sent_at=NULL WHERE job_id=?", (identity,))
        query("UPDATE form_runs SET form_url=? WHERE job_id=?",
              (f"https://boards.greenhouse.io/example/jobs/{identity}", identity))
    assert bool(auto_apply.due(lane.config)) is expected
    if not expected:
        reasons = [group["reason"] for step in auto_apply.flow(lane.config)["steps"]
                   for group in step["stopped"]]
        assert f"Already applied to {limit} jobs at this company in the last 30 days" in reasons


def test_company_cap_default_and_submit_recheck(lane):
    job()
    first = job("bbbbbb", title="Different prior job")
    auto_apply.application_tracker.mark_applied(first, now=NOW)
    auto_apply.turn(lane.config, True)
    clicked = []

    def apply(*_, before_submit, **__):
        second = job("cccccc", title="Different arriving job")
        auto_apply.application_tracker.mark_applied(second, now=NOW)
        before_submit()
        clicked.append(True)
        return result()

    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == 1
    assert not clicked
    assert query("SELECT status,sent_at FROM form_runs WHERE job_id='aaaaaa'") == [
        ("skipped", None)
    ]


def test_company_cap_ignores_job_being_filled(lane):
    job()
    form_run("aaaaaa", "filling")
    lane.config["auto_apply"]["max_per_company_30d"] = 1
    assert auto_apply._due(lane.config, filling_job="aaaaaa")


def test_limit_is_rechecked_between_confirmed_sends(lane):
    job("aaaaaa", action_priority=99)
    job("bbbbbb", company="Second Example", action_priority=70)
    lane.config["auto_apply"]["max_per_day"] = 1
    auto_apply.turn(lane.config, True)

    def apply(url, **kwargs):
        kwargs["before_submit"]()
        return result()

    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == 1
    lane.form.apply.assert_called_once()


def test_new_unknown_questions_are_reported_and_stored(lane):
    job()
    auto_apply.turn(lane.config, True)
    question = Question("field1", "Notice period", "text", True)
    lane.form.apply.return_value = result("skipped", unanswered=(question,))
    assert auto_apply.run(lane.config) == 1
    lane.notify.assert_called_once()
    text = lane.notify.call_args.args[0]
    assert text.startswith("Answer needed: Example Labs - Backend Engineer\n")
    assert text.endswith("\n1. Notice period")
    assert "http://127.0.0.1:8765" in text
    assert "Last day to answer: 12 January." in text
    assert auto_apply.overview(lane.config)["questions"][0]["label"] == "Notice period"
    assert auto_apply.run(lane.config) == 0


def test_answer_alert_lists_all_current_questions_without_owner_values(
    lane, monkeypatch
):
    # This UTC time is already the next day in the owner's timezone.
    first_try = NOW.replace(hour=23)
    monkeypatch.setattr(auto_apply, "_now", lambda: first_try)
    lane.config["notifications"].update(
        timezone="Asia/Kolkata", ui_url="http://localhost:9876"
    )
    lane.config["auto_apply"]["answer_wait_days"] = 9
    known = Question("known", "Work schedule", "select", True,
                     ("Day", "Night", "Flexible", "Weekdays", "Weekends", "Any"))
    long = Question("long", "More detail " * 20, "textarea", True)
    many = Question("many", "Preferred team", "select", True,
                    tuple(f"Team {n}" for n in range(7)))
    answered = Question("answered", "Start date", "text", True)
    job("other", company="Other Example")
    form_run("other", "skipped", questions=(known,))
    job()
    auto_apply.turn(lane.config, True)
    owner_value = "synthetic-private-answer"
    # Saved during the browser attempt: only a fresh lookup can see it.
    def apply(*args, **kwargs):
        lane.answers.answer.side_effect = lambda q, *_: (
            Answer(owner_value, "saved") if q == answered else None
        )
        return result("skipped", unanswered=(known, long, many, answered, known))

    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == 1
    lane.notify.assert_called_once()
    text = lane.notify.call_args.args[0]
    assert text.startswith("Answer needed: Example Labs - Backend Engineer\n")
    assert text.splitlines()[-3:] == [
        "1. Work schedule [Day, Night, Flexible, Weekdays, Weekends, Any]",
        "2. " + " ".join(long.label.split())[:149] + "…",
        "3. Preferred team",
    ]
    assert "Team 0" not in text and "Start date" not in text
    assert owner_value not in text and "cover letter" not in text
    assert "Applications > Auto-apply > Questions to answer" in text
    assert "http://localhost:9876" in text
    assert "fill in this same form by itself" in text
    assert "Last day to answer: 08 January." in text
    assert (
        "Or apply by hand and mark it as applied: "
        "https://boards.greenhouse.io/ex/jobs/aaaaaa"
    ) in text
    assert scrape_state.get_runtime_value(
        auto_apply._ANSWER_REMINDER_DATE
    ) == "2026-12-30"


def test_blocked_question_keeps_skipped_alert(lane):
    job()
    auto_apply.turn(lane.config, True)
    blocked = Question("blocked", "Forbidden question", "text", True)
    open_question = Question("notice", "Notice period", "text", True)
    lane.answers.blocked.side_effect = lambda q: "Blocked" if q == blocked else None
    lane.form.apply.return_value = result(
        "skipped", unanswered=(open_question, blocked)
    )
    assert auto_apply.run(lane.config) == 1
    lane.notify.assert_called_once_with(
        "Skipped: Example Labs - Backend Engineer (Synthetic reason). "
        "2 new questions on the dashboard."
    )
    assert scrape_state.get_runtime_value(auto_apply._ANSWER_REMINDER_DATE) is None


@pytest.mark.parametrize(
    "days,wait_days,closed,expected",
    [(10, None, False, True), (14, None, False, True),
     (15, None, False, False), (10, 7, False, False),
     (10, 21, False, True), (10, None, True, False)],
)
def test_late_answer_window_and_submit_gate(
    lane, monkeypatch, days, wait_days, closed, expected
):
    job(first_seen_at=(NOW - timedelta(days=2)).isoformat())
    needed = Question("notice", "Notice period", "text", True)
    form_run("aaaaaa", "skipped", questions=(needed,))
    original_url = query("SELECT form_url FROM form_runs")[0][0]
    # Discovery may have a different link later; retry the saved form.
    query("UPDATE market_jobs SET job_url='https://careers.example.com/changed'")
    if wait_days is not None:
        lane.config["auto_apply"]["answer_wait_days"] = wait_days
    monkeypatch.setattr(auto_apply, "_now", lambda: NOW + timedelta(days=days))
    assert bool(auto_apply.overview(lane.config)["questions"]) is (
        days <= (wait_days if wait_days is not None else 14)
    )
    flow = auto_apply.flow(lane.config)
    assert flow["answer_wait_days"] == (wait_days if wait_days is not None else 14)
    assert bool(flow["steps"][0]["count"]) is (
        days <= (wait_days if wait_days is not None else 14)
    )
    lane.answers.answer.return_value = Answer("synthetic-answer", "saved")
    if closed:
        query("UPDATE seen_jobs SET is_active=0")
    assert bool(auto_apply.due(lane.config)) is expected
    auto_apply.turn(lane.config, True)
    submitted = Mock()

    def apply(url, **kwargs):
        assert url == original_url
        kwargs["before_submit"]()
        submitted()
        return result()

    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == int(expected)
    assert submitted.call_count == int(expected)
    assert query("SELECT created_at FROM form_runs") == [(NOW.isoformat(),)]
    if expected:
        assert query("SELECT status,sent_at FROM form_runs") == [
            ("confirmed", (NOW + timedelta(days=days)).isoformat())
        ]


def test_wait_window_expiring_during_filling_refuses_submit(lane, monkeypatch):
    job()
    needed = Question("notice", "Notice period", "text", True)
    form_run("aaaaaa", "skipped", questions=(needed,))
    lane.answers.answer.return_value = Answer("synthetic-answer", "saved")
    monkeypatch.setattr(auto_apply, "_now", lambda: NOW + timedelta(days=10))
    auto_apply.turn(lane.config, True)

    def apply(url, **kwargs):
        monkeypatch.setattr(auto_apply, "_now", lambda: NOW + timedelta(days=15))
        kwargs["before_submit"]()
        pytest.fail("An expired answer window must refuse Submit")

    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == 1
    assert query("SELECT status,sent_at FROM form_runs") == [("skipped", None)]
    assert not query("SELECT job_id FROM applications")


@pytest.fixture
def worker_tick(lane, monkeypatch):
    thread = Mock()
    monkeypatch.setattr(auto_apply.threading, "Thread", thread)
    popen = Mock()
    monkeypatch.setattr(auto_apply.subprocess, "Popen", popen)

    def tick():
        auto_apply.maybe_start(lane.config)
        thread.call_args.kwargs["target"]()

    return tick


def test_answer_reminder_once_per_local_day_after_first_alert(
    lane, monkeypatch, worker_tick
):
    job()
    auto_apply.turn(lane.config, True)
    needed = Question("notice", "Notice period", "text", True)
    lane.form.apply.return_value = result("skipped", unanswered=(needed,))
    assert auto_apply.run(lane.config) == 1
    first = lane.notify.call_args.args[0]
    worker_tick()
    assert lane.notify.call_count == 1
    assert first.startswith("Answer needed:")
    # Midnight in Kolkata, while UTC is still on the first alert's day.
    midnight = NOW.replace(hour=18, minute=30)
    morning = midnight + timedelta(hours=9)
    monkeypatch.setattr(auto_apply, "_now", lambda: midnight)
    worker_tick()
    assert lane.notify.call_count == 1
    monkeypatch.setattr(auto_apply, "_now", lambda: morning)
    job("other", company="Other Example")
    second = Question("schedule", "Work schedule", "text", True)
    answered = Question("answered", "Start date", "text", True)
    form_run("other", "skipped", questions=(needed, second, second, answered))
    lane.answers.answer.side_effect = lambda q, *_: (
        Answer("synthetic-private-answer", "saved") if q == answered else None
    )
    worker_tick()
    text = lane.notify.call_args.args[0]
    assert text.startswith("Answers needed: 2 applications waiting.\n")
    assert (
        "Example Labs - Backend Engineer: 1 open question; last day 12 January."
    ) in text
    assert (
        "Other Example - Backend Engineer: 2 open questions; last day 12 January."
    ) in text
    assert "http://127.0.0.1:8765" in text
    assert "Applications > Auto-apply > Questions to answer" in text
    assert "synthetic-private-answer" not in text
    assert scrape_state.get_runtime_value(
        auto_apply._ANSWER_REMINDER_DATE
    ) == "2026-12-30"
    worker_tick()
    assert lane.notify.call_count == 2
    monkeypatch.setattr(auto_apply, "_now", lambda: morning + timedelta(days=1))
    worker_tick()
    assert lane.notify.call_count == 3


@pytest.mark.parametrize(
    "stop", ["off", "empty", "answered", "blocked", "expired", "closed",
             "applied", "sent", "duplicate"]
)
def test_answer_reminder_only_for_waiting_jobs(lane, monkeypatch, worker_tick, stop):
    job()
    auto_apply.turn(lane.config, stop != "off")
    needed = Question("notice", "Notice period", "text", True)
    if stop != "empty":
        form_run("aaaaaa", "skipped", questions=(needed,))
    if stop == "answered":
        lane.answers.answer.return_value = Answer("synthetic-answer", "saved")
    elif stop == "blocked":
        lane.answers.blocked.return_value = "Blocked"
    elif stop == "expired":
        monkeypatch.setattr(auto_apply, "_now", lambda: NOW + timedelta(days=15))
    elif stop == "closed":
        query("UPDATE seen_jobs SET is_active=0")
    elif stop == "applied":
        auto_apply.application_tracker.mark_applied("aaaaaa", now=NOW)
    elif stop == "sent":
        query("UPDATE form_runs SET sent_at=?", (NOW.isoformat(),))
    elif stop == "duplicate":
        job("bbbbbb")
        auto_apply.application_tracker.mark_applied("bbbbbb", now=NOW)
    worker_tick()
    lane.notify.assert_not_called()
    assert scrape_state.get_runtime_value(auto_apply._ANSWER_REMINDER_DATE) is None


def test_broken_reminder_does_not_hold_up_applying(lane, monkeypatch, worker_tick):
    job()
    auto_apply.turn(lane.config, True)
    popen = Mock()
    monkeypatch.setattr(auto_apply.subprocess, "Popen", popen)
    monkeypatch.setattr(auto_apply, "_child", None)
    monkeypatch.setattr(auto_apply, "_paused_until", None)
    monkeypatch.setattr(auto_apply, "_remind_answers", Mock(side_effect=ValueError))
    worker_tick()
    popen.assert_called_once()
    assert auto_apply._paused_until is None


def test_better_job_does_not_push_out_the_one_being_filled(lane):
    job()
    lane.config["auto_apply"]["max_per_day"] = 1
    form_run("aaaaaa", "filling")
    job("bbbbbb", company="Second Example", action_priority=99)
    found = auto_apply._due(lane.config, filling_job="aaaaaa")
    assert [item["job_id"] for item in found] == ["aaaaaa"]


def test_no_waiting_time_still_lets_a_new_job_through(lane):
    job()
    lane.config["auto_apply"]["answer_wait_days"] = 0
    form_run("aaaaaa", "filling")
    assert auto_apply._due(lane.config, filling_job="aaaaaa")


def test_failed_answer_reminder_is_retried(lane, worker_tick):
    job()
    auto_apply.turn(lane.config, True)
    needed = Question("notice", "Notice period", "text", True)
    form_run("aaaaaa", "skipped", questions=(needed,))
    lane.notify.side_effect = [RuntimeError("synthetic-send-failure"), None]
    worker_tick()
    assert scrape_state.get_runtime_value(auto_apply._ANSWER_REMINDER_DATE) is None
    worker_tick()
    assert lane.notify.call_count == 2
    assert scrape_state.get_runtime_value(
        auto_apply._ANSWER_REMINDER_DATE
    ) == "2026-12-29"
    worker_tick()
    assert lane.notify.call_count == 2


def test_own_site_requires_one_board_slug(lane, monkeypatch):
    job(job_url="https://careers.example.com/jobs/1")
    for slugs, expected in [
        (set(), False),
        ({"example"}, True),
        ({"example", "another"}, False),
    ]:
        monkeypatch.setattr(
            auto_apply,
            "_boards",
            lambda config=None: {
                dedupe.normalize_company("Example Labs"): slugs,
            },
        )
        assert bool(auto_apply.due(lane.config)) is expected


def test_failed_tracking_is_recovered_without_resending(lane, monkeypatch):
    job()
    form_run("aaaaaa", "confirmed")
    auto_apply.run(lane.config)
    assert query("SELECT status,channel FROM applications") == [
        ("submitted", "greenhouse")
    ]
    lane.form.apply.assert_not_called()


def test_gate_rechecks_owner_hidden_job(lane):
    job()
    auto_apply.turn(lane.config, True)

    def apply(url, **kwargs):
        query("UPDATE seen_jobs SET is_active=0")
        kwargs["before_submit"]()
        pytest.fail("Gate must reject a hidden job")

    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == 1
    assert query("SELECT status,sent_at FROM form_runs") == [("skipped", None)]


def test_confirmation_can_track_a_market_job_without_alert_history(lane):
    job()
    query("DELETE FROM seen_jobs")
    auto_apply.turn(lane.config, True)

    def apply(url, **kwargs):
        kwargs["before_submit"]()
        return result()

    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == 1
    assert query("SELECT status FROM applications") == [("submitted",)]
    assert query("SELECT description_snapshot FROM applications") == [
        ("Build APIs with Python",)
    ]


def test_sent_values_are_redacted_from_reason(lane):
    job()
    auto_apply.turn(lane.config, True)
    reply = result("skipped", sent=(("Email", "asha@example.com"),))
    reply.reason = "Invalid email: asha@example.com"
    lane.form.apply.return_value = reply
    auto_apply.run(lane.config)
    assert "asha@example.com" not in repr(query("SELECT * FROM form_runs"))
    assert "asha@example.com" not in repr(lane.notify.call_args)


def test_question_resolver_receives_strings_for_missing_job_fields(lane):
    job(country=None, city=None)
    question = Question("location", "Location", "text", True)
    form_run("aaaaaa", "skipped", questions=(question,))
    lane.answers.answer.return_value = Answer("Pune", "saved")
    assert auto_apply.due(lane.config)
    passed_job = lane.answers.answer.call_args.args[2]
    assert passed_job["country"] == passed_job["city"] == ""
    auto_apply.overview(lane.config)
    passed_job = lane.answers.answer.call_args.args[2]
    assert passed_job["country"] == passed_job["city"] == ""


@pytest.mark.parametrize("days,expected", [(29, False), (31, True)])
def test_recent_application_matches_normalized_opening(lane, days, expected):
    job("aaaaaa")
    job(
        "bbbbbb",
        company="Example Labs Inc.",
        first_seen_at=(NOW - timedelta(days=days)).isoformat(),
    )
    auto_apply.application_tracker.mark_applied(
        "bbbbbb", now=NOW - timedelta(days=days)
    )
    query("UPDATE job_feedback SET updated_at=?",
          ((NOW - timedelta(days=days)).isoformat(),))
    assert bool(auto_apply.due(lane.config)) is expected


@pytest.mark.parametrize(
    "url",
    [
        "https://boards.greenhouse.io/ex/jobs/123",
        "https://job-boards.greenhouse.io/ex/jobs/123",
        "https://boards.greenhouse.io/embed/job_app?for=ex&token=123",
        "https://careers.example.com/jobs?gh_jid=123",
    ],
)
@pytest.mark.parametrize(
    "history,blocked",
    [("sent", True), ("unsure", True), ("application", True),
     ("snapshot", True), ("planned", False), ("unsent", False)],
)
def test_posting_number_prevents_resend_forever(
    lane, monkeypatch, url, history, blocked
):
    monkeypatch.setattr(auto_apply, "_boards", lambda config=None: {"example labs": {"ex"}})
    lane.form.form_url.side_effect = form_url
    job(job_url=url)
    at = NOW - timedelta(days=60)
    job("bbbbbb", title="Different title", first_seen_at=at.isoformat(),
        job_url="https://job-boards.greenhouse.io/ex/jobs/123")
    if history in {"sent", "unsure", "unsent"}:
        form_run("bbbbbb", "unsure" if history == "unsure" else "skipped", at=at)
        query("UPDATE form_runs SET form_url=?,sent_at=? WHERE job_id='bbbbbb'",
              ("https://boards.greenhouse.io/embed/job_app?token=123",
               at.isoformat() if history == "sent" else None))
        query("DELETE FROM market_jobs WHERE job_id='bbbbbb'")
    else:
        auto_apply.application_tracker.mark_applied("bbbbbb", now=at)
        query("UPDATE job_feedback SET updated_at=?", (at.isoformat(),))
        if history == "planned":
            query("UPDATE applications SET status='planned'")
        elif history == "snapshot":
            query("UPDATE seen_jobs SET notification_payload=? WHERE job_id='bbbbbb'",
                  (json.dumps({"job_url": "https://example.com/?gh_jid=123"}),))
            query("DELETE FROM market_jobs WHERE job_id='bbbbbb'")
    assert bool(auto_apply.due(lane.config)) is not blocked


@pytest.mark.parametrize("already_applied", [False, True])
def test_submit_eligibility_check_holds_write_lock(lane, monkeypatch, already_applied):
    job()
    auto_apply.turn(lane.config, True)
    due = auto_apply._due
    competing_writes = []
    clicked = []

    def check(*args, **kwargs):
        rows = due(*args, **kwargs)
        if kwargs.get("filling_job"):
            with sqlite3.connect(dedupe.DATABASE_PATH, timeout=0) as writer:
                try:
                    writer.execute("UPDATE runtime_state SET value=value")
                except sqlite3.OperationalError:
                    competing_writes.append("locked")
                else:
                    competing_writes.append("wrote")
        return rows

    def apply(url, **kwargs):
        if already_applied:
            auto_apply.application_tracker.mark_applied("aaaaaa", now=NOW)
        kwargs["before_submit"]()
        clicked.append(True)
        return result()

    monkeypatch.setattr(auto_apply, "_due", check)
    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == 1
    assert competing_writes == ["locked"]
    assert bool(clicked) is not already_applied
    assert query("SELECT status,sent_at FROM form_runs") == [
        ("skipped", None) if already_applied else ("confirmed", NOW.isoformat())
    ]


def test_reenable_ignores_old_unsure_results(lane, monkeypatch):
    job("old-one", company="First Example")
    job("old-two", company="Second Example")
    form_run("old-one", "unsure", at=NOW - timedelta(seconds=2))
    form_run("old-two", "unsure", at=NOW - timedelta(seconds=1))
    job()
    auto_apply.turn(lane.config, True)
    assert query(
        "SELECT value FROM runtime_state WHERE key=?", (auto_apply._SWITCH,)
    ) == [(NOW.isoformat(),)]
    monkeypatch.setattr(auto_apply, "_now", lambda: NOW + timedelta(seconds=1))

    def apply(url, **kwargs):
        kwargs["before_submit"]()
        return result()

    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == 1
    assert auto_apply._on()
    auto_apply.turn(lane.config, False)
    assert query(
        "SELECT value FROM runtime_state WHERE key=?", (auto_apply._SWITCH,)
    ) == [("",)]


def test_results_at_switch_time_are_not_new_unsure_results(lane):
    job("old-one", company="First Example")
    job("old-two", company="Second Example")
    form_run("old-one", "unsure")
    form_run("old-two", "unsure")
    auto_apply.turn(lane.config, True)
    assert not auto_apply._stop_if_unsure(lane.config)
    assert auto_apply._on()


def test_legacy_off_value_does_not_enable_applications(lane):
    query("INSERT INTO runtime_state VALUES(?, '0')", (auto_apply._SWITCH,))
    assert not auto_apply._on()


def test_submit_gate_respects_legacy_off_value(lane):
    job()
    auto_apply.turn(lane.config, True)

    def apply(url, **kwargs):
        query("UPDATE runtime_state SET value='0' WHERE key=?", (auto_apply._SWITCH,))
        kwargs["before_submit"]()
        pytest.fail("Gate must reject the old off value")

    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == 1
    assert query("SELECT status,sent_at FROM form_runs") == [("skipped", None)]


@pytest.mark.parametrize("on", [False, True])
def test_worker_reads_without_migration_or_write_lock(lane, monkeypatch, on):
    job()
    auto_apply.turn(lane.config, on)
    thread = Mock()
    monkeypatch.setattr(auto_apply.threading, "Thread", thread)
    popen = Mock()
    monkeypatch.setattr(auto_apply.subprocess, "Popen", popen)
    connect = auto_apply.storage.connect
    statements = []
    connections = []

    def read_only(path, *, read_only=False):
        assert read_only, "Worker must open the database read-only"
        connection = connect(path, read_only=True)
        connection.set_trace_callback(statements.append)
        connections.append(connection)
        return connection

    with sqlite3.connect(dedupe.DATABASE_PATH) as writer:
        writer.execute("BEGIN IMMEDIATE")
        monkeypatch.setattr(auto_apply.storage, "connect", read_only)
        auto_apply.maybe_start(lane.config)
        thread.call_args.kwargs["target"]()
    assert not any(sql.startswith(("INSERT", "UPDATE", "BEGIN")) for sql in statements)
    assert popen.call_count == int(on)
    if not on:
        assert len(connections) == len(statements) == 1
        lane.answers.load.assert_not_called()


@pytest.mark.parametrize(
    "place,country",
    [
        ("Hyderabad, India", "India"),
        ("India - Pune", "India"),
        ("Gurugram", "India"),
        ("Chennai, Tamil Nadu; Pune, Maharashtra, India", "India"),
        ("Bengaluru / Hyderabad (Hybrid)", "India"),
        ("Pune or Delhi", "India"),
        ("Remote - India", "India"),
        ("IN - Bangalore, India", "India"),
        ("Bloomington, IN", ""),
        ("IND, IN", ""),
        ("Remote - IN", ""),
        ("Remote - Global", ""),
        ("Pune, India; Remote - Global", ""),
        ("India / APAC", ""),
        ("India / Singapore", ""),
        ("India / Australia", ""),
        ("Pune / London", ""),
        ("Hyderabad, India; Toronto, Canada", ""),
        ("Indiana", ""),
        ("Unknown", ""),
        ("", ""),
    ],
)
def test_answer_job_country_is_shared_and_conservative(lane, place, country):
    job(country=None, city=place)
    question = Question("authorization", "Work authorization", "text", True)
    form_run("aaaaaa", "skipped", questions=(question,))
    auto_apply.overview(lane.config)
    assert lane.answers.answer.call_args.args[2]["country"] == country
    lane.answers.answer.return_value = Answer("Yes", "saved")
    assert auto_apply.due(lane.config)[0]["country"] == country
    auto_apply.turn(lane.config, True)

    def apply(url, **kwargs):
        kwargs["resolve"](question)
        assert lane.answers.answer.call_args.args[2]["country"] == country
        return result("skipped")

    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == 1
    assert lane.answers.cover_letter.call_args.args[1]["country"] == country
    assert query("SELECT country FROM market_jobs") == [(None,)]


@pytest.mark.parametrize(
    "status,expected", [("skipped", "skipped"), ("retry", "unsure")]
)
def test_definite_refusal_after_submit_is_counted_without_resending(
    lane, status, expected
):
    job()
    job("second", company="Second Example", action_priority=50)
    auto_apply.turn(lane.config, True)
    lane.config["auto_apply"]["max_per_day"] = 1
    question = Question("notice", "Notice period", "text", True)

    def apply(url, **kwargs):
        kwargs["before_submit"]()
        return result(status, unanswered=(question,))

    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == 1
    assert query("SELECT status,sent_at FROM form_runs") == [
        (expected, NOW.isoformat())
    ]
    assert not query("SELECT * FROM applications")
    assert not auto_apply.due(lane.config)
    lane.config["auto_apply"]["max_per_day"] = 10
    lane.answers.answer.return_value = Answer("30 days", "saved")
    assert [row["job_id"] for row in auto_apply.due(lane.config)] == ["second"]


def test_question_counts_waiting_jobs_without_expired_jobs_or_duplicate_fields(lane):
    question = Question("notice", "Notice period", "text", True)
    for identity, days in [("new-one", 0), ("new-two", 14), ("old", 15)]:
        job(identity, first_seen_at=(NOW - timedelta(days=days)).isoformat())
        form_run(identity, "skipped", questions=(question, question),
                 at=NOW - timedelta(days=days))
    old_question = Question("expired", "Old question", "text", True)
    query(
        "UPDATE form_runs SET questions=? WHERE job_id='old'",
        (json.dumps([asdict(old_question)]),),
    )
    questions = auto_apply.overview(lane.config)["questions"]
    assert len(questions) == 1
    assert questions[0]["jobs"] == 2
    assert type(questions[0]["jobs"]) is int


def test_short_sent_values_do_not_destroy_reason(lane):
    job()
    auto_apply.turn(lane.config, True)
    reply = result("skipped", sent=(("Eligible", "Yes"), ("Count", "1")))
    reply.reason = "Yes, choose 1 option before submitting"
    lane.form.apply.return_value = reply
    auto_apply.run(lane.config)
    assert query("SELECT reason FROM form_runs") == [(reply.reason,)]
    assert reply.reason in lane.notify.call_args.args[0]


@pytest.mark.parametrize("broken", [True, False])
def test_bad_answers_alert_once_a_day_without_poll_log(
    lane, monkeypatch, caplog, broken
):
    from job_radar import main as entrypoint

    job()
    auto_apply.turn(lane.config, True)
    if broken:
        lane.answers.load.side_effect = lane.answers.AnswersError(
            "Private answer value"
        )
    else:
        lane.answers.problems.return_value = ["Private answer value"]
    thread = Mock()
    monkeypatch.setattr(auto_apply.threading, "Thread", thread)
    popen = Mock()
    monkeypatch.setattr(auto_apply.subprocess, "Popen", popen)
    monkeypatch.setattr(
        entrypoint, "_alert_marker", lambda key: lane.tmp / f"alert-{key}"
    )
    monkeypatch.setattr(entrypoint, "_alerted", {})
    send = Mock()
    monkeypatch.setattr(entrypoint.notifier, "send_health_alert", send)
    monkeypatch.setattr(entrypoint.emailer, "send_text", Mock(return_value=False))
    alert = Mock(wraps=entrypoint._alert_once)
    monkeypatch.setattr(entrypoint, "_alert_once", alert)
    for _ in range(2):
        auto_apply.maybe_start(lane.config)
        thread.call_args.kwargs["target"]()
    assert auto_apply.run(lane.config) == 0
    assert alert.called
    send.assert_called_once()
    assert "Private answer value" not in send.call_args.args[0]
    assert caplog.text == ""
    popen.assert_not_called()


@pytest.mark.parametrize(
    "failure,code", [(RuntimeError, 1), (sqlite3.OperationalError, 75)]
)
def test_child_entrypoint_logs_error_type_without_answers(
    lane, monkeypatch, caplog, failure, code
):
    from job_radar import environment
    from job_radar import main as entrypoint

    monkeypatch.setattr(environment, "load_env_file", Mock())
    monkeypatch.setattr(entrypoint, "load_config", lambda: lane.config)
    monkeypatch.setattr(
        auto_apply, "run", Mock(side_effect=failure("asha@example.com"))
    )
    with pytest.raises(SystemExit) as error:
        auto_apply.main()
    assert error.value.code == code
    assert failure.__name__ in caplog.text
    assert "asha@example.com" not in caplog.text


def packet(identity, at=NOW):
    query(
        "INSERT INTO application_packets "
        "(packet_id,job_id,status,extractor_version,created_at,updated_at) "
        "VALUES(?,?,'draft',1,?,?)",
        (identity, identity, at.isoformat(), at.isoformat()),
    )


def test_due_leaves_prepared_packets_to_owner(lane):
    packet(job())
    assert not auto_apply.due(lane.config)


@pytest.mark.parametrize(
    "decision",
    ["apply", "network_first", "save", "reject", "ineligible",
     "irrelevant", "applied", "inactive", "packet"],
)
@pytest.mark.parametrize("days", [29, 31])
def test_owner_decision_covers_same_opening_from_other_source(lane, decision, days):
    job()
    at = NOW - timedelta(days=days)
    other = job(
        "other", site="linkedin", company="Example Labs Inc.",
        first_seen_at=at.isoformat(),
    )
    if decision == "packet":
        packet(other, at)
    elif decision == "inactive":
        query("UPDATE seen_jobs SET is_active=0,expired_at=? WHERE job_id=?",
              (at.isoformat(), other))
    elif decision in {"irrelevant", "applied"}:
        query("INSERT INTO job_feedback VALUES(?,?,?)",
              (other, decision, at.isoformat()))
    else:
        query("INSERT INTO job_triage(job_id,decision,decided_at,updated_at) "
              "VALUES(?,?,?,?)", (other, decision, at.isoformat(), at.isoformat()))
    assert bool(auto_apply.due(lane.config)) is (days > 30)


@pytest.mark.parametrize("noisy", ["aaaaaa", "other"])
def test_due_compares_clean_titles(lane, noisy):
    job(title="Backend Engineer (Remote)" if noisy == "aaaaaa" else
        "Backend Engineer")
    job("bbbbbb", site="linkedin", title="Backend Engineer (Remote)" if
        noisy == "other" else "Backend Engineer")
    auto_apply.application_tracker.mark_applied("bbbbbb", now=NOW)
    assert not auto_apply.due(lane.config)


@pytest.mark.parametrize(
    "matching,expected",
    [
        ({"company_blacklist": ["Example Labs Inc."]}, False),
        ({"company_allowlist": ["Other Example"]}, False),
        ({"company_allowlist": ["Example Labs Inc."]}, True),
        ({"company_allowlist": []}, True),
        ({"company_blacklist": ["Example Labs"],
          "company_allowlist": ["Example Labs"]}, False),
    ],
)
def test_due_rechecks_current_company_rules(lane, matching, expected):
    job()
    lane.config["matching"] = matching
    assert bool(auto_apply.due(lane.config)) is expected


@pytest.mark.parametrize(
    "posted,seen_days,expected",
    [(4, 0, False), (3, 0, True), (None, 4, False), (None, 0, True),
     (0, 4, False), (0, 3, True), ("invalid", 4, False),
     ("invalid", 0, True)],
)
def test_age_uses_earlier_posted_or_discovery_date(lane, posted, seen_days, expected):
    job(date_posted=(NOW - timedelta(days=posted)).isoformat()
        if isinstance(posted, int) else posted,
        first_seen_at=(NOW - timedelta(days=seen_days)).isoformat())
    assert bool(auto_apply.due(lane.config)) is expected


@pytest.mark.parametrize("place", ["IND, OR", "Delhi, OR", "Delhi, or", "Delhi OR"])
def test_oregon_is_not_an_indian_location(lane, place):
    assert auto_apply._answer_job(
        {"city": place, "site": "ats:greenhouse"}
    )["country"] == ""


@pytest.mark.parametrize("stage", ["result", "tracking", "stop"])
def test_final_writes_retry_database_lock_without_losing_result(
    lane, monkeypatch, stage
):
    job()
    auto_apply.turn(lane.config, True)
    connect = auto_apply._connect
    mark = auto_apply._mark_applied
    stop = auto_apply._stop_if_unsure
    calls = 0

    def sometimes_locked(action, *args, **kwargs):
        nonlocal calls
        calls += 1
        if calls <= 2:
            raise sqlite3.OperationalError("database is locked")
        return action(*args, **kwargs)

    def apply(url, **kwargs):
        kwargs["before_submit"]()
        if stage == "result":
            monkeypatch.setattr(
                auto_apply, "_connect",
                lambda **kw: sometimes_locked(connect, **kw),
            )
        elif stage == "tracking":
            monkeypatch.setattr(
                auto_apply, "_mark_applied", lambda j: sometimes_locked(mark, j)
            )
        else:
            monkeypatch.setattr(
                auto_apply, "_stop_if_unsure",
                lambda c: sometimes_locked(stop, c),
            )
        return result()

    lane.form.apply.side_effect = apply
    monkeypatch.setattr(auto_apply, "sleep", Mock(), raising=False)
    assert auto_apply.run(lane.config) == 1
    assert calls >= 3
    assert query("SELECT status FROM form_runs") == [("confirmed",)]
    assert query("SELECT status FROM applications") == [("submitted",)]
    lane.notify.assert_called_once()


def test_final_write_retry_stops_after_two_minutes(lane, monkeypatch):
    clock = Mock(side_effect=[0, 119, 120])
    pause = Mock()
    action = Mock(side_effect=sqlite3.OperationalError("locked"))
    monkeypatch.setattr(auto_apply, "monotonic", clock)
    monkeypatch.setattr(auto_apply, "sleep", pause)
    with pytest.raises(sqlite3.OperationalError):
        auto_apply._retry_write(action)
    assert action.call_count == 2
    pause.assert_called_once_with(1)


@pytest.mark.parametrize("where", ["connect", "commit"])
def test_lock_in_gate_is_a_safe_retry(lane, monkeypatch, where):
    job()
    auto_apply.turn(lane.config, True)
    connect = auto_apply._connect

    def fail_write(**kwargs):
        if kwargs.get("read_only"):
            return connect(**kwargs)
        if where == "connect":
            raise sqlite3.OperationalError("database is locked")
        connection = connect(**kwargs)

        class LockedCommit:
            def __enter__(self):
                return connection.__enter__()

            def __exit__(self, *args):
                connection.rollback()
                raise sqlite3.OperationalError("database is locked")

            def close(self):
                connection.close()

        return LockedCommit()

    def apply(url, **kwargs):
        with monkeypatch.context() as patch:
            patch.setattr(auto_apply, "_connect", fail_write)
            kwargs["before_submit"]()
        pytest.fail("Submit must not be clicked")

    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == 1
    assert query("SELECT status,sent_at FROM form_runs") == [("retry", None)]
    lane.notify.assert_not_called()


def test_promoted_recovery_does_not_send_uncertain_message(lane):
    job()
    form_run("aaaaaa", "sending")
    auto_apply.application_tracker.mark_applied("aaaaaa", now=NOW)
    auto_apply._recover(lane.config)
    assert query("SELECT status FROM form_runs") == [("confirmed",)]
    lane.notify.assert_not_called()


@pytest.mark.parametrize("status", ["retry", "filling"])
def test_exhausted_retries_are_skipped_and_reported_once(lane, status):
    job()
    form_run("aaaaaa", status, attempts=2)
    auto_apply._recover(lane.config)
    auto_apply._recover(lane.config)
    assert query("SELECT status,reason FROM form_runs") == [
        ("skipped", "could not be completed twice")
    ]
    lane.notify.assert_called_once_with(
        "Skipped: Example Labs - Backend Engineer (could not be completed twice)."
    )


def test_second_live_retry_is_skipped_and_first_is_silent(lane):
    job()
    auto_apply.turn(lane.config, True)
    lane.form.apply.return_value = result("retry")
    assert auto_apply.run(lane.config) == 1
    lane.notify.assert_not_called()
    assert auto_apply.run(lane.config) == 1
    assert query("SELECT status,attempts,reason FROM form_runs") == [
        ("skipped", 2, "could not be completed twice")
    ]
    lane.notify.assert_called_once()


@pytest.mark.parametrize("status", ["confirmed", "retry"])
def test_worker_starts_recovery_for_untracked_or_exhausted_result(
    lane, monkeypatch, status
):
    job()
    form_run("aaaaaa", status, attempts=2)
    auto_apply.turn(lane.config, True)
    thread = Mock()
    monkeypatch.setattr(auto_apply.threading, "Thread", thread)
    popen = Mock()
    monkeypatch.setattr(auto_apply.subprocess, "Popen", popen)
    auto_apply.maybe_start(lane.config)
    thread.call_args.kwargs["target"]()
    popen.assert_called_once()
    assert auto_apply.run(lane.config) == 0
    assert bool(query("SELECT 1 FROM applications")) is (status == "confirmed")
    lane.form.apply.assert_not_called()


def test_chrome_start_failure_keeps_attempt_and_stops_run(lane, monkeypatch):
    from job_radar import main as entrypoint

    job()
    job("second", company="Second Example")
    auto_apply.turn(lane.config, True)
    alert = Mock()
    monkeypatch.setattr(entrypoint, "_alert_once", alert)
    lane.form.apply.side_effect = lane.form.BrowserUnavailable("private details")
    with pytest.raises(lane.form.BrowserUnavailable):
        auto_apply.run(lane.config)
    assert query("SELECT status,attempts FROM form_runs") == [("retry", 0)]
    lane.form.apply.assert_called_once()
    lane.notify.assert_not_called()
    assert "Automatic applying cannot start Chrome" in alert.call_args.args[1]
    assert "private details" not in repr(alert.call_args)


def test_missing_playwright_alerts_without_starting_a_job(lane, monkeypatch):
    from job_radar import main as entrypoint

    job()
    auto_apply.turn(lane.config, True)
    monkeypatch.delattr(job_radar, "greenhouse_form")
    monkeypatch.setitem(sys.modules, "job_radar.greenhouse_form", None)
    alert = Mock()
    monkeypatch.setattr(entrypoint, "_alert_once", alert)
    with pytest.raises(ImportError):
        auto_apply.run(lane.config)
    assert not query("SELECT * FROM form_runs")
    assert "Automatic applying cannot start Chrome" in alert.call_args.args[1]


def test_missing_playwright_in_worker_alerts_and_pauses(lane, monkeypatch):
    from job_radar import main as entrypoint

    job()
    auto_apply.turn(lane.config, True)
    monkeypatch.delattr(job_radar, "greenhouse_form")
    monkeypatch.setitem(sys.modules, "job_radar.greenhouse_form", None)
    alert = Mock()
    monkeypatch.setattr(entrypoint, "_alert_once", alert)
    thread = Mock()
    monkeypatch.setattr(auto_apply.threading, "Thread", thread)
    popen = Mock()
    monkeypatch.setattr(auto_apply.subprocess, "Popen", popen)
    for _ in range(2):
        auto_apply.maybe_start(lane.config)
        thread.call_args.kwargs["target"]()
    assert auto_apply._paused_until == NOW + timedelta(minutes=30)
    alert.assert_called_once()
    popen.assert_not_called()


def test_child_error_pauses_start_for_thirty_minutes(lane, monkeypatch):
    job()
    auto_apply.turn(lane.config, True)
    monkeypatch.setattr(auto_apply, "_child", Mock(poll=Mock(return_value=1)))
    thread = Mock()
    monkeypatch.setattr(auto_apply.threading, "Thread", thread)
    popen = Mock()
    monkeypatch.setattr(auto_apply.subprocess, "Popen", popen)
    for minutes in [0, 29, 30]:
        monkeypatch.setattr(
            auto_apply, "_now", lambda: NOW + timedelta(minutes=minutes)
        )
        auto_apply.maybe_start(lane.config)
        thread.call_args.kwargs["target"]()
        assert popen.call_count == int(minutes == 30)


@pytest.mark.parametrize("where", ["poll", "child"])
def test_database_lock_retries_at_next_worker_check(lane, monkeypatch, where, caplog):
    job()
    auto_apply.turn(lane.config, True)
    if where == "child":
        monkeypatch.setattr(auto_apply, "_child", Mock(poll=Mock(return_value=75)))
    else:
        on = auto_apply._on
        monkeypatch.setattr(auto_apply, "_on", Mock(side_effect=[
            sqlite3.OperationalError("asha@example.com"), on(),
        ]))
    thread = Mock()
    monkeypatch.setattr(auto_apply.threading, "Thread", thread)
    popen = Mock()
    popen.return_value.poll.return_value = None
    monkeypatch.setattr(auto_apply.subprocess, "Popen", popen)
    for seconds in [0, 30]:
        monkeypatch.setattr(auto_apply, "_now", lambda: NOW + timedelta(seconds=seconds))
        auto_apply.maybe_start(lane.config)
        thread.call_args.kwargs["target"]()
        assert auto_apply._paused_until is None
    popen.assert_called_once()
    assert "asha@example.com" not in caplog.text
    if where == "poll":
        assert "OperationalError" in caplog.text


@pytest.mark.parametrize("missing", [False, True])
def test_dashboard_and_answer_lookup_only_read_even_before_migration(
    lane, monkeypatch, missing
):
    job()
    question = Question("notice", "Notice period", "text", True)
    form_run("aaaaaa", "skipped", questions=(question,))
    if missing:
        query("DROP TABLE form_runs")
    connect = auto_apply.storage.connect

    def read_only(path, *, read_only=False):
        assert read_only, "Dashboard and lookup must not migrate or write"
        return connect(path, read_only=True)

    monkeypatch.setattr(auto_apply.storage, "connect", read_only)
    assert len(auto_apply.overview(lane.config)["runs"]) == int(not missing)
    if missing:
        with pytest.raises(ValueError, match="unknown question id"):
            auto_apply.save_answer(lane.config, "notice period", "30 days")
    else:
        auto_apply.save_answer(lane.config, "notice period", "30 days")


@pytest.mark.parametrize("command", ["/autoapply", "/autoapply on", "/autoapply off"])
def test_autoapply_commands_report_database_busy(lane, monkeypatch, command):
    from job_radar import main as entrypoint

    monkeypatch.setattr(entrypoint, "load_config", lambda: lane.config)
    monkeypatch.setattr(
        auto_apply, "_connect", Mock(side_effect=sqlite3.OperationalError("locked"))
    )
    job_db = dedupe.DATABASE_PATH
    if not job_db.exists():
        job_db.touch()
    reply = auto_apply.application_tracker._command_reply(command)
    assert "busy, try again" in reply.lower()


@pytest.mark.parametrize(
    "status,questions,expected",
    [
        ("confirmed", 0, "Applied: Example Labs - Backend Engineer"),
        ("skipped", 0, "Skipped: Example Labs - Backend Engineer (closed)."),
        ("skipped", 2, "Skipped: Example Labs - Backend Engineer (closed). "
         "2 new questions on the dashboard."),
        ("unsure", 0, "Not sure it was sent: Example Labs - Backend Engineer. "
         "Check your mail before applying again."),
    ],
)
def test_notifications_use_plain_outcome_text(lane, status, questions, expected):
    auto_apply._notify(
        {"company": "Example Labs", "title": "Backend Engineer"},
        status, "closed", questions,
    )
    lane.notify.assert_called_once_with(expected)


def test_deployment_docs_explain_service_write_access():
    document = Path(__file__).resolve().parents[1] / "docs" / "auto-apply.md"
    assert "systemd units and Docker setup need write access" in document.read_text()


def test_every_job_has_a_hard_time_limit(lane, monkeypatch):
    job()
    auto_apply.turn(lane.config, True)
    start, cancel = Mock(), Mock()
    monkeypatch.setattr(auto_apply.faulthandler, "dump_traceback_later", start)
    monkeypatch.setattr(auto_apply.faulthandler, "cancel_dump_traceback_later", cancel)
    lane.form.apply.side_effect = lambda url, **kwargs: (
        start.assert_called_once() or cancel.assert_not_called() or result("skipped")
    )
    assert auto_apply.run(lane.config) == 1
    assert start.call_args.args == (15 * 60,) and start.call_args.kwargs["exit"]
    cancel.assert_called_once()


def test_check_reports_health_without_answers(lane, monkeypatch, tmp_path):
    from job_radar import main as entrypoint

    heartbeat = tmp_path / "heartbeat"
    monkeypatch.setattr(entrypoint, "worker_heartbeat_path", lambda: heartbeat)
    monkeypatch.setattr(auto_apply, "_chrome_starts", lambda: False)
    monkeypatch.setattr(auto_apply, "_mail_codes_work", lambda config: "")
    bad = [text for fine, text in auto_apply.check(lane.config) if not fine]
    assert bad == ["Chrome does not start", "Worker has never run"]

    monkeypatch.setattr(auto_apply, "_chrome_starts", lambda: True)
    heartbeat.touch()
    os.utime(heartbeat, (NOW.timestamp(), NOW.timestamp()))
    assert all(fine for fine, _ in auto_apply.check(lane.config))

    for identity, status, age in (
        ("unsure", "unsure", 1), ("stuck", "sending", 2), ("busy", "filling", 0),
        ("sent", "confirmed", 1),
    ):
        job(identity)
        form_run(identity, status, at=NOW - timedelta(hours=age))
    report = auto_apply.check(lane.config)
    bad = [text for fine, text in report if not fine]
    assert len(bad) == 2
    assert bad[0].startswith("Not sure it was sent")
    assert bad[1].startswith("Stuck while sending")

    lane.answers.problems.return_value = ["Fill in phone."]
    assert (False, "Fill in phone.") in auto_apply.check(lane.config)


def test_mail_codes_need_the_mailbox_used_in_applications(lane, monkeypatch):
    lane.answers.load.return_value = Answers({"email": "asha@example.com"}, {})
    monkeypatch.setenv("JOB_RADAR_SMTP_USER", "other@example.com")
    problem = auto_apply._mail_codes_work(lane.config)
    assert "not the email address" in problem and "@" not in problem


def test_flow_says_where_each_job_stopped_and_agrees_with_due(lane):
    lane.answers.load.return_value = Answers({"never_apply": ("Old Employer",)}, {})
    job("ready1")
    job("other1", matched=0, exclusion_reason="seniority title: senior")
    job("other2", matched=0)
    job("otherc", matched=0, exclusion_reason="requires 8 years")
    job("other3", country_eligible=0)
    job("other4", description_complete=0)
    job("other5", action_priority=49)
    job("other6", site="linkedin", company="Six Labs")
    job("other7", company="Old Employer")
    job("other8", company="Eight Labs")
    query(
        "INSERT INTO applications(job_id,status,applied_at,last_contact) "
        "VALUES('other8','submitted',?,?)", (NOW.isoformat(),) * 2,
    )
    question = Question("q", "Why us?", "text", True)
    job("other9", company="Nine Labs")
    form_run("other9", "skipped", questions=(question,))
    job("othera", company="Ten Labs")
    form_run("othera", "unsure")
    job("otherb", company="Eleven Labs")
    form_run("otherb", "confirmed")
    job("toolate", first_seen_at=(NOW - timedelta(days=4)).isoformat())

    assert [item["job_id"] for item in auto_apply.due(lane.config)] == ["ready1"]
    flow = auto_apply.flow(lane.config)
    assert [(step["key"], step["count"]) for step in flow["steps"]] == [
        ("found", 13), ("fit", 9), ("good", 7), ("form", 6), ("new", 4),
        ("answered", 2), ("sent", 1),
    ]
    stopped = {
        item["job_id"]: (step["key"], group["reason"], item["detail"])
        for step in flow["steps"]
        for group in step["stopped"]
        for item in group["jobs"]
    }
    assert stopped == {
        "other1": ("fit", "Seniority title", "senior"),
        "other2": ("fit", "Match score is too low", ""),
        "otherc": ("fit", "Asks for too many years", "requires 8 years"),
        "other3": ("fit", "Country not allowed", ""),
        "other4": ("good", "The full posting text is missing", ""),
        "other5": ("good", "Priority is below 50", "49"),
        "other6": ("form", "On LinkedIn", ""),
        "other7": ("new", "On your never-apply list", ""),
        "other8": ("new", "You already applied or plan to", ""),
        "ready1": ("answered", "Ready, but the switch is off", ""),
        "other9": ("answered", "Skipped", ""),
        "othera": ("sent", "Not sure it was sent", ""),
    }


@pytest.mark.parametrize(
    "site,reason",
    [
        ("linkedin", "The employer's own page is used instead"),
        ("indeed", "The employer's own page is used instead"),
        ("other", "The employer's own page is used instead"),
        ("ats:ashby", "On Ashby: it checks for bots, so apply yourself"),
        ("ats:lever", "On Lever: it checks for bots, so apply yourself"),
    ],
)
def test_flow_names_the_employer_form_or_manual_provider(lane, site, reason):
    job("direct")
    job("copy", site=site, title="Example Labs | Backend Engineer | Remote")
    step = auto_apply.flow(lane.config)["steps"][3]
    assert "The tool fills Greenhouse forms only." in step["help"]
    assert step["stopped"] == [{
        "reason": reason,
        "count": 1,
        "jobs": [{
            "job_id": "copy",
            "title": "Example Labs | Backend Engineer | Remote",
            "company": "Example Labs",
            "job_url": "https://boards.greenhouse.io/ex/jobs/copy",
            "detail": "",
        }],
    }]
    assert [item["job_id"] for item in auto_apply.due(lane.config)] == ["direct"]


def test_workable_is_manual_and_never_due_for_auto_apply(lane):
    job(site="workable", job_url="https://jobs.workable.com/view/a/backend-engineer")
    step = auto_apply.flow(lane.config)["steps"][3]
    assert step["stopped"][0]["reason"] == "On Workable: apply yourself"
    assert auto_apply.due(lane.config) == []
    lane.form.apply.assert_not_called()


@pytest.mark.parametrize(
    "changes",
    [
        {"company": "Another Employer"},
        {"title": "Backend Engineer - Application Platform"},
        {"first_seen_at": (NOW - timedelta(days=4)).isoformat()},
        {"site": "ats:ashby"},
        {"matched": 0},
        {"country_eligible": 0},
    ],
)
def test_flow_only_redirects_the_same_recent_greenhouse_opening(lane, changes):
    job("direct", **changes)
    job("copy", site="linkedin")
    stopped = {
        item["job_id"]: group["reason"]
        for step in auto_apply.flow(lane.config)["steps"]
        for group in step["stopped"]
        for item in group["jobs"]
    }
    assert stopped["copy"] == "On LinkedIn"


@pytest.mark.parametrize(
    "changes,handled,site,reason",
    [
        ({"description_complete": 0}, None, "linkedin", "On LinkedIn"),
        ({"description": ""}, None, "linkedin", "On LinkedIn"),
        ({"description": "   "}, None, "linkedin", "On LinkedIn"),
        ({"description": None}, None, "linkedin", "On LinkedIn"),
        ({"action_priority": 49}, None, "linkedin", "On LinkedIn"),
        ({"action_priority": 0}, None, "linkedin", "On LinkedIn"),
        ({}, "closed", "linkedin", "On LinkedIn"),
        ({}, "applied", "linkedin", "On LinkedIn"),
        ({}, "decided", "linkedin", "On LinkedIn"),
        ({}, "confirmed", "linkedin", "The employer's own page is used instead"),
        ({"action_priority": 50}, None, "linkedin",
         "The employer's own page is used instead"),
        ({}, None, "manual", "Added by you"),
    ],
)
def test_flow_redirects_only_to_usable_copies_and_preserves_manual_reason(
    lane, changes, handled, site, reason
):
    job("direct", **changes)
    job("copy", site=site)
    if handled == "closed":
        query("UPDATE seen_jobs SET is_active=0 WHERE job_id='direct'")
    elif handled in {"applied", "confirmed"}:
        query(
            "INSERT INTO applications(job_id,status,applied_at,last_contact) "
            "VALUES('direct','submitted',?,?)", (NOW.isoformat(),) * 2,
        )
        if handled == "confirmed":
            form_run("direct", "confirmed")
    elif handled == "decided":
        query(
            "INSERT INTO job_triage(job_id,decision,decided_at,updated_at) "
            "VALUES('direct','reject',?,?)", (NOW.isoformat(),) * 2,
        )
    stopped = {
        item["job_id"]: group["reason"]
        for step in auto_apply.flow(lane.config)["steps"]
        for group in step["stopped"]
        for item in group["jobs"]
    }
    assert stopped["copy"] == reason


def test_flow_names_the_daily_limit_and_a_broken_answers_file(lane):
    lane.config["auto_apply"]["max_per_day"] = 0
    job()

    def reason():
        step = auto_apply.flow(lane.config)["steps"][5]
        return step["key"], step["stopped"][0]["reason"]

    assert reason() == ("answered", "Waiting: the daily limit is reached")
    lane.answers.problems.return_value = ["Email is required"]
    assert reason() == ("answered", "Your answers file has a problem")


def test_every_asked_question_can_be_corrected_after_the_run(lane):
    job()
    auto_apply.turn(lane.config, True)
    known = Question("a", "First name", "text", True)
    empty = Question("b", "Website", "text", False)
    needed = Question("c", "Why us?", "text", True)
    lane.answers.answer.side_effect = lambda question, *_: (
        Answer("Asha", "legal_first_name") if question == known else None
    )

    def apply(*_args, resolve, **_kwargs):
        for question in (known, empty, needed):
            resolve(question)
        return result("skipped", unanswered=(needed,))

    lane.form.apply.side_effect = apply
    assert auto_apply.run(lane.config) == 1
    overview = auto_apply.overview(lane.config)
    assert [item["label"] for item in overview["questions"]] == ["Why us?"]
    assert [(item["label"], item["value"]) for item in overview["answers"]] == [
        ("First name", "Asha"), ("Website", None),
    ]
    auto_apply.save_answer(lane.config, "website", "https://example.com")
    assert lane.answers.remember.call_args.args[1:] == (empty, "https://example.com")
    stored = auto_apply._asked_path(lane.config, "aaaaaa")
    assert "Asha" not in stored.read_text()
    assert stored.stat().st_mode & 0o777 == 0o600


def test_flow_explains_jobs_behind_the_limit_and_later_decisions(lane):
    lane.config["auto_apply"]["max_per_day"] = 1
    lane.answers.load.return_value = Answers({"never_apply": ("Never Labs",)}, {})
    job("first1", action_priority=90)
    job("never1", company="Never Labs", action_priority=80)
    job("later1", company="Later Labs", action_priority=70)
    job("reject", company="Reject Labs")
    form_run("reject", "skipped", questions=(Question("q", "Why?", "text", True),))
    query(
        "INSERT INTO job_triage(job_id,decision,decided_at,updated_at) "
        "VALUES('reject','reject',?,?)",
        (NOW.isoformat(),) * 2,
    )

    def reasons():
        return {
            item["job_id"]: group["reason"]
            for step in auto_apply.flow(lane.config)["steps"]
            for group in step["stopped"]
            for item in group["jobs"]
        }

    expected = {
        "first1": "Ready, but the switch is off",
        "never1": "On your never-apply list",
        "later1": "Waiting: the daily limit is reached",
        "reject": "You already decided on it",
    }
    assert reasons() == expected
    assert [item["job_id"] for item in auto_apply.due(lane.config)] == ["first1"]
    lane.config["auto_apply"]["max_per_day"] = 0
    assert reasons() == expected | {"first1": "Waiting: the daily limit is reached"}
    assert auto_apply.due(lane.config) == []


def test_shown_answers_see_the_job_text_like_the_worker(lane):
    job(description="Django and PostgreSQL")
    form_run("aaaaaa", "confirmed")
    auto_apply._write_private(
        auto_apply._asked_path(lane.config, "aaaaaa"),
        [asdict(Question("q", "Cover letter", "textarea", True))],
    )
    lane.answers.answer.side_effect = lambda _q, _a, item: Answer(
        item["description"], "cover_letter"
    )
    shown = auto_apply.overview(lane.config)["answers"]
    assert [item["value"] for item in shown] == ["Django and PostgreSQL"]


@pytest.mark.parametrize(
    "history,status,sent,expected",
    [
        ("applications", "planned", False, "No"),
        ("applications", "applied", False, "Yes"),
        ("applications", "rejected", False, "Yes"),
        ("form_runs", "filling", False, "No"),
        ("form_runs", "skipped", False, "No"),
        ("form_runs", "unsure", False, "Yes"),
        ("form_runs", "sending", True, "Yes"),
        ("form_runs", "confirmed", True, "Yes"),
    ],
)
@pytest.mark.parametrize("seen_only", [False, True])
def test_previous_application_uses_recorded_history(
    lane, history, status, sent, expected, seen_only,
):
    original = Answers({"applied_before_at": ()}, {})
    lane.answers.load.return_value = original
    job("first1")
    job("later1", title="Platform Engineer")
    question = Question("q", "Have you applied here before?", "select", True,
                        ("Yes", "No"))
    current_job = {"job_id": "later1", "company": "Example Labs"}
    assert real_answers.answer(
        question, auto_apply._answers(lane.config), current_job
    ) == Answer("No", "applied_before_at")
    if history == "applications":
        query(
            "INSERT INTO applications(job_id,status,applied_at,last_contact) "
            "VALUES('first1',?,?,?)",
            (status, NOW.isoformat(), NOW.isoformat()),
        )
    else:
        form_run("first1", status)
        query("UPDATE form_runs SET sent_at=? WHERE job_id='first1'",
              (NOW.isoformat() if sent else None,))
    if seen_only:
        query("DELETE FROM market_jobs WHERE job_id='first1'")
    else:
        query("UPDATE seen_jobs SET company='Other Labs' WHERE job_id='first1'")
    answers = auto_apply._answers(lane.config)
    assert real_answers.answer(question, answers, current_job) == Answer(
        expected, "applied_before_at"
    )
    assert original.values == {"applied_before_at": ()}
    with pytest.raises(TypeError):
        answers.values["applied_before_at"] = ()
    assert real_answers.answer(
        question, auto_apply._with_history(original, "first1"), current_job
    ) == Answer("No", "applied_before_at")


@pytest.mark.parametrize("value", [None, "", "No", False, (None,)])
def test_previous_application_history_does_not_fill_unknown_or_fix_invalid(lane, value):
    original = Answers({"applied_before_at": value}, {})
    lane.answers.load.return_value = original
    job()
    form_run("aaaaaa", "confirmed")
    answers = auto_apply._answers(lane.config)
    assert real_answers.problems(answers) == real_answers.problems(original)
    if value in (None, ""):
        question = Question("q", "Have you applied here before?", "text", True)
        assert real_answers.answer(question, answers, {"company": "Example Labs"}) is None
    lane.answers.load.return_value = Answers({}, {})
    question = Question("q", "Have you applied here before?", "text", True)
    assert real_answers.answer(
        question, auto_apply._answers(lane.config), {"company": "Example Labs"}
    ) is None


@pytest.mark.parametrize("missing", ["database", "applications", "form_runs",
                                     "market_jobs", "seen_jobs"])
def test_previous_application_without_history_schema(lane, missing):
    original = Answers({"applied_before_at": ()}, {})
    lane.answers.load.return_value = original
    if missing != "database":
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            for table in {"applications", "form_runs", "market_jobs", "seen_jobs"} - {
                missing
            }:
                connection.execute(f"CREATE TABLE {table}(job_id TEXT)")
    assert auto_apply._answers(lane.config) is original
    assert dedupe.DATABASE_PATH.exists() is (missing != "database")


def test_previous_application_overview_excludes_the_jobs_own_history(lane):
    lane.answers.load.return_value = Answers({"applied_before_at": ()}, {})
    lane.answers.answer.side_effect = real_answers.answer
    job()
    question = Question("q", "Have you applied here before?", "select", True,
                        ("Yes", "No"))
    form_run("aaaaaa", "confirmed")
    query(
        "INSERT INTO applications(job_id,status,applied_at,last_contact) "
        "VALUES('aaaaaa','applied',?,?)", (NOW.isoformat(), NOW.isoformat()),
    )
    auto_apply._write_private(
        auto_apply._asked_path(lane.config, "aaaaaa"), [asdict(question)],
    )
    auto_apply._write_evidence(lane.config, "aaaaaa", [(question.label, "No")])
    shown = auto_apply.overview(lane.config)
    assert [item["value"] for item in shown["answers"]] == ["No"]
    assert shown["runs"][0]["sent"] == [{"label": question.label, "value": "No"}]


def test_history_falls_back_to_the_seen_company_and_problems_need_no_database(
    lane, monkeypatch,
):
    lane.answers.load.return_value = Answers({"applied_before_at": ()}, {})
    job()
    form_run("aaaaaa", "unsure")
    query("UPDATE market_jobs SET company=' ' WHERE job_id='aaaaaa'")
    assert auto_apply._answers(lane.config).values["applied_before_at"] == (
        "Example Labs",
    )
    monkeypatch.setattr(auto_apply, "_connect", Mock(side_effect=sqlite3.OperationalError))
    auto_apply._problems(lane.config)
    with pytest.raises(sqlite3.OperationalError):
        auto_apply._answers(lane.config)


def test_an_answered_form_gets_two_fresh_tries(lane):
    job()
    question = Question("q", "Motivation", "text", True)
    form_run("aaaaaa", "skipped", attempts=2, questions=(question,))
    lane.answers.answer.side_effect = lambda *_: Answer("Yes", "saved")
    auto_apply.turn(lane.config, True)
    lane.form.apply.return_value = result("retry")
    seen = []
    for _ in range(3):
        auto_apply.run(lane.config)
        seen.append(tuple(query("SELECT status,attempts FROM form_runs")[0]))
    assert seen == [("retry", 1), ("skipped", 2), ("skipped", 2)]
    assert lane.form.apply.call_count == 2


@pytest.fixture
def written_lane(lane):
    for name in (
        "_normalise", "blocked", "employer_bound", "answer", "question_id", "remember",
    ):
        setattr(lane.answers, name, getattr(real_answers, name))
    lane.answers.load.side_effect = real_answers.load
    Path(lane.config["auto_apply"]["answers_path"]).write_text(json.dumps({
        "written_answers": [
            {"for": ["project"], "text": "Example project answer."},
            {"for": ["describe a project"], "text": "Example detailed answer."},
        ],
    }))
    return lane


@pytest.mark.parametrize("required", [True, False])
def test_written_suggestion_waits_for_save_without_a_model(
    written_lane, monkeypatch, required,
):
    lane = written_lane
    question = Question("q", "Please DESCRIBE—a project?", "textarea", required)
    for identity in ("written-1", "written-2"):
        job(identity)
        form_run(identity, "skipped", questions=(question,))
    classify = Mock(side_effect=AssertionError("written answers need no model"))
    monkeypatch.setattr(question_matcher, "kinds", classify)
    answers = auto_apply._load_answers(lane.config)
    assert auto_apply._resolve(question, answers, {}) is None
    shown, = auto_apply.overview(lane.config)["questions"]
    assert shown["suggestion"] == {
        "type": "Your written answer", "value": "Example detailed answer.",
    }
    assert shown["jobs"] == 2
    assert auto_apply._resolve(question, answers, {}) is None
    assert not Path(lane.config["auto_apply"]["saved_answers_path"]).exists()
    auto_apply.save_answer(lane.config, shown["question_id"], "Edited example answer.")
    answers = auto_apply._load_answers(lane.config)
    assert auto_apply._resolve(question, answers, {}).value == "Edited example answer."
    assert auto_apply.overview(lane.config)["questions"] == []
    classify.assert_not_called()
    lane.form.apply.assert_not_called()


@pytest.mark.parametrize("phrases,label,expected", [
    (["project"], "Describe a project", "Example second answer."),
    (["project", "describe a project"], "Describe a project", "Example first answer."),
    (["describe a"], "Describe a project", "Example first answer."),
    (["a project"], "Describe a project", ["a project", "Second"]),
    (["A—PROJECT"], "Describe a project", ["A—PROJECT", "Second"]),
    (["unmatched longer phrase", "a project"], "Describe a project",
     ["unmatched longer phrase", "Second"]),
])
def test_written_suggestion_longest_matching_phrase_or_choices(
    written_lane, monkeypatch, phrases, label, expected,
):
    lane = written_lane
    Path(lane.config["auto_apply"]["answers_path"]).write_text(json.dumps({
        "written_answers": [
            {"for": phrases, "text": "Example first answer.\n"},
            {"title": "Second", "for": ["a project"], "text": "Example second answer."},
            {"title": "Same text", "for": ["a project"],
             "text": "Example second answer."},
        ],
    }))
    question = Question("q", label, "textarea", True)
    job()
    form_run("aaaaaa", "skipped", questions=(question,))
    monkeypatch.setattr(question_matcher, "kinds", Mock(side_effect=AssertionError))
    shown, = auto_apply.overview(lane.config)["questions"]
    assert shown["suggestion"] == (
        {"type": "Your written answer", "value": expected}
        if isinstance(expected, str) else {
            "type": "Your written answers",
            "choices": [
                {"title": expected[0], "text": "Example first answer."},
                {"title": expected[1], "text": "Example second answer."},
            ],
        }
    )
    assert not Path(lane.config["auto_apply"]["saved_answers_path"]).exists()


@pytest.mark.parametrize("kind,label", [
    ("textarea", "Describe a project and provide your passport number"),
    ("textarea", "Describe a project in your own words without AI assistance"),
    ("textarea", "Describe a project. Do you agree to AI evaluating your application?"),
    ("text", "Describe a project"),
    ("textarea", "Describe your interests"),
])
def test_written_suggestion_excludes_blocked_employer_bound_and_unmatched(
    written_lane, monkeypatch, kind, label,
):
    question = Question("q", label, kind, True)
    job()
    form_run("aaaaaa", "skipped", questions=(question,))
    classify = Mock(return_value={})
    monkeypatch.setattr(question_matcher, "kinds", classify)
    shown = auto_apply.overview(written_lane.config)["questions"]
    assert all(item["suggestion"] is None for item in shown)
    assert bool(shown) == (not real_answers.blocked(question))
    if "AI evaluating" in label:
        assert not real_answers.blocked(question)
        assert real_answers.employer_bound(question)
    if real_answers.blocked(question) or real_answers.employer_bound(question):
        classify.assert_not_called()
    else:
        classify.assert_called_once()


def test_written_suggestions_false_does_no_matching(written_lane, monkeypatch):
    question = Question("q", "Describe a project", "textarea", True)
    job()
    form_run("aaaaaa", "skipped", questions=(question,))
    normalise = Mock(side_effect=AssertionError("must not match written answers"))
    written_lane.answers._normalise = normalise
    classify = Mock(side_effect=AssertionError("must not start the model"))
    monkeypatch.setattr(question_matcher, "kinds", classify)
    shown, = auto_apply.overview(written_lane.config, suggestions=False)["questions"]
    assert shown["suggestion"] is None
    normalise.assert_not_called()
    classify.assert_not_called()


def test_suggestions_batch_saved_labels_and_use_newest_job_with_history(
    lane, monkeypatch,
):
    question = Question("q", "Any earlier dealings?", "text", True)
    saved = {"saved-id": {
        "label": "Other phrasing", "kind": "text", "options": [], "value": "Yes",
    }}
    lane.answers.load.return_value = Answers({"applied_before_at": ()}, saved)
    for identity, company, minutes in (
        ("older1", "Older Labs", 2), ("newer1", "Newer Labs", 1),
    ):
        job(identity, company=company)
        form_run(identity, "skipped", questions=(question,),
                 at=NOW - timedelta(minutes=minutes))
    job("prior1", company="Applied Labs")
    form_run("prior1", "confirmed", at=NOW - timedelta(days=1))
    classify = Mock(return_value={question.label: ("applied_before",)})
    monkeypatch.setattr(question_matcher, "kinds", classify)
    contexts = []

    def suggest(asked, types, answers, current_job, previous):
        assert asked == question
        assert types == classify.return_value
        assert previous == saved
        contexts.append((current_job["company"], answers.values["applied_before_at"]))
        return {"type": current_job["company"], "value": "No"}

    monkeypatch.setattr(question_matcher, "suggest", suggest)
    shown = auto_apply.overview(lane.config)["questions"]
    assert shown[0]["suggestion"] == {"type": "Newer Labs", "value": "No"}
    assert shown[0]["jobs"] == 2
    assert contexts == [
        ("Newer Labs", ("Applied Labs",)), ("Older Labs", ("Applied Labs",)),
    ]
    classify.assert_called_once()
    assert set(classify.call_args.args[0]) == {question.label, "Other phrasing"}


@pytest.mark.parametrize("older_value", ["No", None])
def test_suggestions_disappear_when_another_waiting_job_disagrees(
    lane, monkeypatch, older_value,
):
    question = Question("q", "Any previous employment here?", "text", True)
    for identity, minutes in (("older1", 2), ("newer1", 1)):
        job(identity)
        form_run(identity, "skipped", questions=(question,),
                 at=NOW - timedelta(minutes=minutes))
    monkeypatch.setattr(question_matcher, "kinds",
                        lambda labels: {question.label: ("worked_here_before",)})

    def suggest(_q, _types, _answers, current_job, _saved):
        value = "Yes" if current_job["job_id"] == "newer1" else older_value
        return {"type": "Worked here before", "value": value} if value else None

    monkeypatch.setattr(question_matcher, "suggest", suggest)
    assert auto_apply.overview(lane.config)["questions"][0]["suggestion"] is None


def test_a_form_is_classified_once_and_telegram_never_starts_the_matcher(
    lane, monkeypatch,
):
    from job_radar import main as entrypoint

    question = Question("q", "A question needing review", "text", True)
    job("waiter", company="Waiting Labs")
    form_run("waiter", "skipped", questions=(question,))
    job()
    auto_apply.turn(lane.config, True)
    second = replace(question, key="q2", label="Another unknown question")
    monkeypatch.setattr(
        form_questions, "required_questions", Mock(return_value=(question, second))
    )
    classify = Mock(side_effect=lambda labels: list(labels))
    monkeypatch.setattr(question_matcher, "kinds", classify)
    sure = Mock(side_effect=lambda q, *_: Answer("Yes", "model") if q == second else None)
    monkeypatch.setattr(question_matcher, "certain", sure)
    assert auto_apply._run(lane.config) == 1
    classify.assert_called_once()
    lane.form.apply.assert_not_called()
    # Only the one the model was not sure of still waits for the owner.
    with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
        waiting, = connection.execute(
            "SELECT questions FROM form_runs WHERE job_id='aaaaaa'"
        ).fetchone()
    assert [item["key"] for item in json.loads(waiting)] == ["q"]
    classify.reset_mock()
    monkeypatch.setattr(entrypoint, "load_config", lambda: lane.config)
    assert "1 questions" in auto_apply.application_tracker._command_reply("/autoapply")
    classify.assert_not_called()


@pytest.mark.parametrize("ready", [False, True])
def test_suggestion_check_only_inspects_installation_files(lane, monkeypatch, ready):
    python = lane.tmp / "matcher-python"
    predict = lane.tmp / "predict.py"
    model = lane.tmp / "model"
    monkeypatch.setattr(question_matcher, "_PYTHON", python)
    monkeypatch.setattr(question_matcher, "_PREDICT", predict)
    monkeypatch.setattr(question_matcher, "_MODEL", model)
    if ready:
        python.touch()
        predict.touch()
        model.mkdir()
    monkeypatch.setattr(auto_apply, "_chrome_starts", lambda: False)
    monkeypatch.setattr(auto_apply, "_mail_codes_work", lambda config: "")
    classify = Mock(side_effect=AssertionError("Checking must not run the model"))
    monkeypatch.setattr(question_matcher, "kinds", classify)
    status = "ready" if ready else "not installed"
    assert (True, f"Question suggestions: {status}") in auto_apply.check(lane.config)
    classify.assert_not_called()


def test_permission_suggestion_requires_save_and_stays_country_bound(lane, monkeypatch):
    for name in ("_normalise", "_valid_question", "_valid_value", "_format"):
        monkeypatch.setattr(lane.answers, name, getattr(real_answers, name), raising=False)
    lane.answers.answer.side_effect = real_answers.answer
    lane.answers.question_id = real_answers.question_id
    lane.answers.remember = real_answers.remember
    values = {"work_authorized_countries": ("India",)}
    lane.answers.load.return_value = Answers(values, {})
    question = Question("q", "Is your work authorization sorted?", "select", True,
                        ("Yes", "No"))
    for identity, country in (("india1", "India"), ("canada", "Canada")):
        job(identity, company=f"{country} Labs", country=country)
        form_run(identity, "skipped", questions=(question,))
    monkeypatch.setattr(question_matcher, "kinds",
                        lambda labels: {question.label: ("work_permission",)})
    shown = auto_apply.overview(lane.config)["questions"]
    india_id = real_answers.question_id(question, "India")
    canada_id = real_answers.question_id(question, "Canada")
    assert {item["question_id"]: item["suggestion"]["value"] for item in shown} == {
        india_id: "Yes", canada_id: "No",
    }
    assert not auto_apply.due(lane.config)
    auto_apply.save_answer(lane.config, india_id, "Yes")
    saved = json.loads(Path(lane.config["auto_apply"]["saved_answers_path"]).read_text())
    assert saved[india_id]["country"] == "india"
    assert canada_id not in saved
    lane.answers.load.return_value = Answers(values, saved)
    assert [item["question_id"] for item in auto_apply.overview(lane.config)["questions"]] == [
        canada_id,
    ]
    assert [item["job_id"] for item in auto_apply.due(lane.config)] == ["india1"]


def test_overview_hides_country_unbound_permission_suggestion(lane, monkeypatch):
    for name in ("_normalise", "_valid_question", "_valid_value", "_format"):
        monkeypatch.setattr(lane.answers, name, getattr(real_answers, name), raising=False)
    lane.answers.answer.side_effect = real_answers.answer
    lane.answers.question_id = real_answers.question_id
    lane.answers.load.return_value = Answers({"work_authorized_countries": ("India",)}, {})
    question = Question("q", "Do you have a valid work pass?", "select", True,
                        ("Yes", "No"))
    job("india1", company="India Labs", country="India")
    form_run("india1", "skipped", questions=(question,))
    monkeypatch.setattr(question_matcher, "kinds",
                        lambda labels: {question.label: ("work_permission",)})
    assert auto_apply.overview(lane.config)["questions"][0]["suggestion"] is None


def test_required_checkbox_false_does_not_retry_or_remind_forever(lane):
    job()
    question = Question(
        "marketing", "I agree to receive marketing emails", "checkbox", True
    )
    form_run("aaaaaa", "skipped", questions=(question,))
    lane.answers.answer.return_value = Answer(False, "marketing")
    assert auto_apply.due(lane.config) == []
    assert auto_apply._due(lane.config, waiting_for_answers=True) == []
    lane.answers.answer.return_value = Answer(True, "saved")
    assert [row["job_id"] for row in auto_apply.due(lane.config)] == ["aaaaaa"]


def test_exhausted_retries_clear_stale_questions_and_stop(lane):
    job()
    question = Question("notice", "Notice period", "text", True)
    form_run("aaaaaa", "skipped", attempts=1, questions=(question,))
    lane.answers.answer.return_value = Answer("30 days", "saved")
    auto_apply.turn(lane.config, True)
    lane.form.apply.side_effect = SystemExit("simulated crash")
    for _ in range(2):
        with pytest.raises(SystemExit):
            auto_apply.run(lane.config)
        auto_apply._recover(lane.config)
    assert query("SELECT status,attempts,questions,reason FROM form_runs") == [
        ("skipped", 2, "[]", "could not be completed twice")
    ]
    assert auto_apply.due(lane.config) == []
    # Pre-existing exhausted rows with stale questions are cleared too.
    query(
        "UPDATE form_runs SET status='retry',attempts=2,questions=? "
        "WHERE job_id='aaaaaa'",
        (json.dumps([asdict(question)]),),
    )
    auto_apply._recover(lane.config)
    assert query("SELECT status,questions FROM form_runs") == [("skipped", "[]")]
    assert auto_apply.due(lane.config) == []


@pytest.mark.parametrize("blank_field", ["company", "title"])
def test_duplicate_opening_falls_back_to_seen_company_and_title(lane, blank_field):
    job("aaaaaa")
    other = job("bbbbbb", company="Example Labs Inc.")
    auto_apply.application_tracker.mark_applied(other, now=NOW)
    query(f"UPDATE market_jobs SET {blank_field}=' ' WHERE job_id=?", (other,))
    assert auto_apply.due(lane.config) == []


def test_dashboard_employer_bound_ai_answers_are_scoped_per_company(lane, monkeypatch):
    Path(lane.config["auto_apply"]["answers_path"]).write_text("{}")
    lane.answers.load.side_effect = real_answers.load
    lane.answers.blocked = real_answers.blocked
    lane.answers.employer_bound = real_answers.employer_bound
    lane.answers.answer = real_answers.answer
    lane.answers.question_id = real_answers.question_id
    lane.answers.remember = real_answers.remember
    monkeypatch.setattr(
        question_matcher,
        "kinds",
        Mock(side_effect=AssertionError("model must not run for employer_bound")),
    )
    question = Question(
        "ai-interview",
        "Do you agree not to use AI in any interview activities?",
        "select",
        True,
        ("Yes", "No"),
    )
    for identity, company in (
        ("acme-1", "Acme Labs"),
        ("other-1", "Other Labs"),
        ("unknown-1", ""),
    ):
        job(identity, company=company)
        form_run(identity, "skipped", questions=(question,))
    acme_id = real_answers.question_id(question, "India", "Acme Labs")
    other_id = real_answers.question_id(question, "India", "Other Labs")
    unknown_id = real_answers.question_id(question, "India", "")
    shown = auto_apply.overview(lane.config)["questions"]
    by_id = {item["question_id"]: item for item in shown}
    assert set(by_id) == {acme_id, other_id, unknown_id}
    assert by_id[acme_id]["company"] == "Acme Labs"
    assert by_id[other_id]["company"] == "Other Labs"
    assert "company" not in by_id[unknown_id]
    assert all(item["suggestion"] is None for item in shown)
    waiting = auto_apply._due(lane.config, waiting_for_answers=True)
    assert {item["job_id"]: item["open_questions"] for item in waiting} == {
        "acme-1": {acme_id}, "other-1": {other_id},
    }
    assert auto_apply._answer_message(lane.config, waiting[0], (question,)).startswith(
        f"Answer needed: {waiting[0]['company']} - Backend Engineer\n"
    )
    assert auto_apply.due(lane.config) == []
    auto_apply.save_answer(lane.config, acme_id, "Yes")
    assert [item["job_id"] for item in auto_apply.due(lane.config)] == ["acme-1"]
    assert auto_apply._answer_message(
        lane.config, next(item for item in waiting if item["job_id"] == "acme-1"),
        (question,),
    ) is None
    remaining = auto_apply.overview(lane.config)["questions"]
    assert {item["question_id"] for item in remaining} == {other_id, unknown_id}
    # Register item keeps company scope too.
    auto_apply._write_private(
        auto_apply._asked_path(lane.config, "acme-1"),
        [asdict(question)],
    )
    register = {
        item["question_id"]: item
        for item in auto_apply.overview(lane.config)["answers"]
    }
    assert register[acme_id]["company"] == "Acme Labs"
    assert register[acme_id]["value"] == "Yes"
    with pytest.raises(ValueError, match="company"):
        auto_apply.save_answer(lane.config, unknown_id, "Yes")
    # Suggest returns None directly for employer_bound questions,
    # even when the model predicts a type with a rule.
    monkeypatch.setattr(job_radar, "form_answers", real_answers)
    monkeypatch.setitem(sys.modules, "job_radar.form_answers", real_answers)
    assert (
        question_matcher.suggest(
            question,
            {question.label: ("over_18",)},
            real_answers.Answers({"over_18": True}, {}),
            {"country": "India", "company": "Acme Labs", "city": "Pune"},
            {},
        )
        is None
    )
