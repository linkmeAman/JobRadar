"""Offline checks for the durable Greenhouse application runner."""

from __future__ import annotations

import json
import sqlite3
import sys
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock

import pytest

import job_radar
from job_radar import auto_apply, dedupe
from job_radar import form_answers as real_answers
from job_radar.form_answers import Answer, Question

NOW = datetime(2026, 12, 29, 8, tzinfo=timezone.utc)


class Skip(Exception):
    pass


@pytest.fixture
def lane(tmp_path, monkeypatch):
    monkeypatch.setattr(dedupe, "DATABASE_PATH", tmp_path / "jobs.db")
    monkeypatch.setattr(auto_apply, "_now", lambda: NOW)
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"synthetic resume for Asha Example")
    answers = ModuleType("job_radar.form_answers")
    answers.Question = Question
    answers.AnswersError = type("AnswersError", (ValueError,), {})
    answers.load = Mock(
        return_value=SimpleNamespace(
            never_apply=(),
            resume_path=resume,
        )
    )
    answers.problems = Mock(return_value=[])
    answers.blocked = Mock(return_value=None)
    answers.answer = Mock(return_value=None)
    answers.cover_letter = Mock(return_value="Asha Example's cover letter")
    answers.question_id = lambda question, country="": question.label.casefold()
    answers.remember = Mock()
    form = ModuleType("job_radar.greenhouse_form")
    form.Skip = Skip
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
    notify = Mock()
    monkeypatch.setattr(auto_apply.notifier, "send_text", notify)
    monkeypatch.setattr(auto_apply, "_boards", lambda: {})
    monkeypatch.setattr(auto_apply, "_child", None)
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
        lane.answers.load.return_value.never_apply = ("Example Labs",)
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
        }
    ]
    auto_apply.save_answer(lane.config, "notice period", "30 days")
    lane.answers.remember.assert_called_once_with(
        Path(lane.config["auto_apply"]["saved_answers_path"]),
        question,
        "30 days",
        country="India",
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
    ordinary_id = real_answers.question_id(ordinary)
    questions = auto_apply.overview(lane.config)["questions"]
    assert {item["question_id"]: item["jobs"] for item in questions} == {
        india_id: 2,
        canada_id: 1,
        real_answers.question_id(question): 1,
        ordinary_id: 4,
    }
    auto_apply.save_answer(lane.config, india_id, "Yes")
    auto_apply.save_answer(lane.config, ordinary_id, "AH-sha")
    assert {
        item["question_id"] for item in auto_apply.overview(lane.config)["questions"]
    } == {
        canada_id,
        real_answers.question_id(question),
    }
    with pytest.raises(ValueError, match="country"):
        auto_apply.save_answer(lane.config, real_answers.question_id(question), "Yes")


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
    boards = auto_apply._boards()
    assert boards[dedupe.normalize_company("Asha Example Labs")] == {
        "made-up",
        "another",
    }
    assert boards[dedupe.normalize_company("Plain-board")] == {"plain-board"}
    assert dedupe.normalize_company("Other Example") not in boards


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
    content = auto_apply.overview(lane.config)["runs"][0]["sent"]
    assert content == [{"label": "Email", "value": "asha@example.com"}]
    assert (
        auto_apply._evidence_path(lane.config, "aaaaaa").stat().st_mode & 0o777 == 0o600
    )
    assert "asha@example.com" not in repr(query("SELECT * FROM form_runs"))
    assert "asha@example.com" not in lane.notify.call_args.args[0]
    assert "sent" in lane.notify.call_args.args[0]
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
    assert query("SELECT status,attempts FROM form_runs") == [("retry", 2)]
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
    lane.answers.load.return_value.resume_path = None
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
    expected = {"filling": "retry", "sending": "unsure", "unsure": "confirmed"}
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
    assert "1 new questions" in lane.notify.call_args.args[0]
    assert auto_apply.overview(lane.config)["questions"][0]["label"] == "Notice period"
    assert auto_apply.run(lane.config) == 0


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
            lambda: {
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
    assert bool(auto_apply.due(lane.config)) is expected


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
        ("Remote - India", "India"),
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
    for identity, days in [("new-one", 0), ("new-two", 3), ("old", 4)]:
        job(identity, first_seen_at=(NOW - timedelta(days=days)).isoformat())
        form_run(identity, "skipped", questions=(question, question))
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


def test_child_entrypoint_logs_error_type_without_answers(lane, monkeypatch, caplog):
    from job_radar import environment
    from job_radar import main as entrypoint

    monkeypatch.setattr(environment, "load_env_file", Mock())
    monkeypatch.setattr(entrypoint, "load_config", lambda: lane.config)
    monkeypatch.setattr(
        auto_apply, "run", Mock(side_effect=RuntimeError("asha@example.com"))
    )
    auto_apply.main()
    assert "RuntimeError" in caplog.text
    assert "asha@example.com" not in caplog.text
