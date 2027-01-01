"""Offline automation rules, delivery state, drafts, and failure isolation."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pandas as pd
import pytest

from job_radar import automations, dedupe, job_alerts, market, storage


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setattr(dedupe, "DATABASE_PATH", tmp_path / "jobs.db")
    connection = storage.connect(dedupe.DATABASE_PATH)
    connection.close()
    return dedupe.DATABASE_PATH


def add_jobs(count=1, **overrides):
    now = datetime.now(timezone.utc).isoformat()
    jobs = pd.DataFrame([
        {
            "title": "Python Backend Engineer", "company": f"Invented Works {index}",
            "site": "ats:greenhouse", "job_url": f"https://example.test/jobs/{index}",
            "description": "Required Python and Kubernetes experience. " * 4,
            "country_eligible": True, "country_eligibility": "India", "matched": True,
            "match_score": 12, "required_experience": 3, "is_remote": True,
            "date_posted": now, **overrides,
        }
        for index in range(count)
    ])
    dedupe.filter_new(jobs)
    market.persist_evaluated(market.add_action_scores(jobs), 1)
    return [dedupe.job_id_for(row) for _, row in jobs.iterrows()]


def rule(actions=None, **overrides):
    return automations.create({
        "name": "Python roles", "filters": {"skills": ["python"]},
        "actions": ["save"] if actions is None else actions, "include_current": True, **overrides,
    })


def query(sql, parameters=()):
    connection = storage.connect(dedupe.DATABASE_PATH)
    try:
        with connection:
            return connection.execute(sql, parameters).fetchall()
    finally:
        connection.close()


@pytest.mark.parametrize("payload,message", [
    ({"name": ""}, "name"),
    ({"name": "x" * 81}, "name"),
    ({"actions": []}, "actions"),
    ({"actions": ["submit"]}, "actions"),
    ({"actions": ["hide", "save"]}, "hide"),
    ({"filters": {}}, "filter"),
    ({"enabled": 1}, "enabled"),
    ({"include_current": 1}, "include_current"),
    ({"unknown": "value"}, "unknown"),
])
def test_validation(database, payload, message):
    with pytest.raises(ValueError, match=message):
        rule(**payload)


def test_crud_and_limit(database):
    created = rule()
    assert created["job_count"] == 0
    assert created["recent"] == []
    assert created["enabled"] is True
    with pytest.raises(ValueError, match="already exists"):
        rule()
    changed = automations.update(created["automation_id"], {"name": "Draft roles", "enabled": False})
    assert changed["name"] == "Draft roles"
    assert changed["enabled"] is False
    assert automations.list_automations() == [changed]
    for index in range(29):
        rule(name=f"Invented filter {index}")
    with pytest.raises(ValueError, match="30"):
        rule(name="Overflow")
    automations.delete(created["automation_id"])
    with pytest.raises(ValueError, match="not found"):
        automations.delete(created["automation_id"])


def test_preview_and_creation_start(database):
    add_jobs(6)
    preview = automations.preview({"skills": ["python"], "work": "remote"})
    assert preview["count"] == 6
    assert len(preview["items"]) == 5
    assert set(preview["items"][0]) == {"job_id", "title", "company", "match_score"}
    created = rule(include_current=False)
    assert automations.run_for_new_jobs({}) == 0
    query("UPDATE market_jobs SET first_seen_at=?", (
        (datetime.now(timezone.utc) + timedelta(seconds=5)).isoformat(),
    ))
    assert automations.run_for_new_jobs({}) == 6
    assert automations.list_automations()[0]["automation_id"] == created["automation_id"]


def test_once_only_save_before_alert_and_prepare(database):
    job_id = add_jobs()[0]
    created = rule(["save", "alert", "prepare"])
    config = {"resume": {"paths": ["invented.pdf"]}, "resume_tailoring": {"enabled": False}}

    def sent(jobs, on_sent):
        assert query("SELECT decision FROM job_triage WHERE job_id=?", (job_id,)) == [("save",)]
        on_sent(str(jobs.iloc[0]["job_id"]))
        return 1

    with patch.object(automations.notifier, "send_all", side_effect=sent) as alert, patch.object(
        automations.application_packets, "create_packet", return_value={"status": "draft"}
    ) as prepare, patch.object(
        automations.document_library, "resume_paths", return_value=["invented.pdf"]
    ):
        assert automations.run_for_new_jobs(config) == 1
        assert automations.run_for_new_jobs(config) == 0
    assert alert.call_count == prepare.call_count == 1
    prepare.assert_called_once_with(
        job_id, ["invented.pdf"], resume_version=None, tailoring={"enabled": False}
    )
    assert query("SELECT notified_at IS NOT NULL FROM seen_jobs") == [(1,)]
    item = automations.list_automations()[0]
    assert item["automation_id"] == created["automation_id"]
    assert item["job_count"] == 1
    assert item["recent"][0]["actions"] == ["save", "alert", "prepare"]
    assert item["recent"][0]["status"] == "success"


def test_notified_jobs_are_never_alerted_again(database):
    job_id = add_jobs()[0]
    dedupe.mark_notified(job_id)
    rule(["alert"])
    with patch.object(automations.notifier, "send_all") as alert:
        assert automations.run_for_new_jobs({}) == 1
    alert.assert_not_called()


@pytest.mark.parametrize("telegram,email,configured", [
    (True, True, True), (True, False, True), (False, True, True),
    (False, False, True), (False, True, False),
])
def test_rule_alert_channels(database, telegram, email, configured):
    add_jobs()
    rule(["alert"])
    job_alerts.turn("telegram", telegram)
    job_alerts.turn("email", email)
    before = query("SELECT * FROM seen_jobs")

    def sent(jobs, on_sent):
        on_sent(jobs.iloc[0]["job_id"])
        return 1

    with (
        patch.object(automations.notifier, "send_all", side_effect=sent) as alert,
        patch.object(automations.emailer, "configured", return_value=configured),
        patch("job_radar.main._email_jobs", return_value=True) as mail,
    ):
        assert automations.run_for_new_jobs({}) == 1
        assert alert.call_count == int(telegram)
        assert mail.call_count == int(not telegram and email and configured)
        available = telegram or email and configured
        assert query("SELECT notified_at IS NOT NULL FROM seen_jobs") == [
            (int(available),),
        ]
        recent = automations.list_automations()[0]["recent"][0]
        assert recent["status"] == "success"
        assert recent["actions"] == ["alert"]
        if not available:
            assert recent["detail"] == "alerts are off"
            assert query("SELECT * FROM seen_jobs") == before
        job_alerts.turn("telegram", True)
        job_alerts.turn("email", True)
        assert automations.run_for_new_jobs({}) == 0
        assert alert.call_count == int(telegram)


def test_rule_email_failure_retries(database):
    add_jobs()
    rule(["alert"])
    job_alerts.turn("telegram", False)
    with (
        patch.object(automations.notifier, "send_all") as alert,
        patch.object(automations.emailer, "configured", return_value=True),
        patch("job_radar.main._email_jobs", side_effect=[False, True]) as mail,
    ):
        assert automations.run_for_new_jobs({}) == 0
        assert query("SELECT notified_at FROM seen_jobs") == [(None,)]
        assert query("SELECT attempts,failures FROM automation_runs") == [
            (1, '{"alert": 1}'),
        ]
        assert automations.run_for_new_jobs({}) == 1
        assert query("SELECT notified_at IS NOT NULL FROM seen_jobs") == [(1,)]
        assert mail.call_count == 2
        alert.assert_not_called()


@pytest.mark.parametrize("actions", [
    ["alert"], ["alert", "save"], ["save", "alert"],
])
def test_paused_rule_handles_all_matches_without_replay(database, actions):
    add_jobs(30)
    rule(actions)
    job_alerts.turn("telegram", False)
    job_alerts.turn("email", False)
    before = query("SELECT * FROM seen_jobs")

    def sent(jobs, on_sent):
        on_sent(jobs.iloc[0]["job_id"])
        return 1

    with patch.object(automations.notifier, "send_all", side_effect=sent) as alert:
        config = {"matching": {"max_alerts_per_run": 0}}
        assert automations.run_for_new_jobs(config) == (
            25 if "save" in actions else 30
        )
        assert query("SELECT COUNT(*) FROM automation_runs") == [(30,)]
        assert all("alert" in json.loads(row[0]) for row in query(
            "SELECT actions FROM automation_runs"
        ))
        assert query("SELECT COUNT(*) FROM job_triage") == [
            (25 if "save" in actions else 0,),
        ]
        job_alerts.turn("telegram", True)
        job_alerts.turn("email", True)
        assert automations.run_for_new_jobs({}) == (5 if "save" in actions else 0)
        alert.assert_not_called()
        assert query("SELECT * FROM seen_jobs") == before
        assert query("SELECT DISTINCT status,detail,attempts,failures "
                     "FROM automation_runs") == [
            ("success", "alerts are off", 0, '{}'),
        ]
        assert query("SELECT COUNT(*) FROM job_triage WHERE decision='save'") == [
            (30 if "save" in actions else 0,),
        ]
        new_id = add_jobs(job_url="https://example.test/jobs/after-resume")[0]
        assert automations.run_for_new_jobs({}) == 1
        alert.assert_called_once()
        assert alert.call_args.args[0].iloc[0]["job_id"] == new_id


def test_off_rule_finishes_at_zero_budget_without_creating_seen_jobs(database):
    add_jobs()
    query("DELETE FROM seen_jobs")
    rule(["alert", "save"])
    job_alerts.turn("telegram", False)
    job_alerts.turn("email", False)
    assert automations.run_for_new_jobs({"matching": {"max_alerts_per_run": 0}}) == 1
    assert query("SELECT count(*) FROM seen_jobs") == [(0,)]
    assert query("SELECT attempts,failures,detail FROM automation_runs") == [
        (0, '{}', "alerts are off"),
    ]
    assert query("SELECT decision FROM job_triage") == [("save",)]


def test_off_rule_does_not_use_alert_budget(database):
    add_jobs(2)
    rule(["alert"])

    def sent(jobs, on_sent):
        on_sent(jobs.iloc[0]["job_id"])
        return 1

    with (
        patch.object(job_alerts, "state", side_effect=[
            {"telegram": True, "email": True},
            {"telegram": False, "email": False},
            {"telegram": True, "email": True},
        ]),
        patch.object(automations.notifier, "send_all", side_effect=sent) as alert,
    ):
        config = {"matching": {"max_alerts_per_run": 1}}
        assert automations.run_for_new_jobs(config) == 2
        alert.assert_called_once()


def test_nonhide_wins_even_when_hide_created_first(database):
    add_jobs()
    rule(["hide"], name="Hide Python")
    rule(["save"], name="Save Python")
    assert automations.run_for_new_jobs({}) == 1
    assert query("SELECT decision,actor FROM job_triage") == [("save", "automation")]
    assert query("SELECT status FROM automation_runs ORDER BY status") == [("skipped",), ("success",)]
    assert query("SELECT COUNT(*) FROM job_feedback") == [(0,)]


def test_hide_is_not_feedback_and_prevents_alerts(database):
    add_jobs()
    rule(["hide"])
    assert automations.run_for_new_jobs({}) == 1
    assert query("SELECT decision,reason,actor FROM job_triage") == [("reject", "other", "automation")]
    assert query("SELECT COUNT(*) FROM job_feedback") == [(0,)]
    assert market.pick_daily_top() == []
    assert market.pending_urgent_jobs(threshold=0).empty


def test_daily_prepare_cap_waits_without_losing_saved_jobs(database):
    add_jobs(12)
    rule(["save", "prepare"])
    config = {"resume": {"paths": []}}
    with patch.object(automations.application_packets, "create_packet") as prepare, patch.object(
        automations.document_library, "resume_paths", return_value=[]
    ):
        assert automations.run_for_new_jobs(config) == 10
        assert prepare.call_count == 10
        assert automations.run_for_new_jobs(config) == 0
        assert prepare.call_count == 10
        assert query("SELECT COUNT(*) FROM automation_runs WHERE status='pending'") == [(2,)]
        tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        with patch.object(automations, "_now", return_value=tomorrow):
            assert automations.run_for_new_jobs(config) == 2
        assert prepare.call_count == 12
    assert query("SELECT COUNT(*) FROM automation_runs WHERE status='success'") == [(12,)]


def test_global_daily_cap_and_per_automation_batch(database):
    add_jobs(30)
    rule(["prepare"], name="Draft Python")
    rule(["prepare"], name="Draft remote", filters={"work": "remote"})
    with patch.object(automations.application_packets, "create_packet") as prepare, patch.object(
        automations.document_library, "resume_paths", return_value=[]
    ):
        assert automations.run_for_new_jobs({"resume": {}}) == 10
    assert prepare.call_count == 10
    assert query("SELECT COUNT(*) FROM automation_runs GROUP BY automation_id") == [(25,), (25,)]


def test_failed_actions_retry_three_attempts_without_repeating_successes(database):
    ids = add_jobs(2)
    rule(["save", "alert", "prepare"])

    def sent(jobs, on_sent):
        job_id = str(jobs.iloc[0]["job_id"])
        if job_id == ids[0]:
            raise RuntimeError("private secret must never be recorded")
        on_sent(job_id)
        return 1

    with patch.object(automations.notifier, "send_all", side_effect=sent) as alert, patch.object(
        automations.application_packets, "create_packet"
    ) as prepare, patch.object(automations.document_library, "resume_paths", return_value=[]):
        assert automations.run_for_new_jobs({"resume": {}}) == 1
        assert automations.run_for_new_jobs({"resume": {}}) == 0
        assert automations.run_for_new_jobs({"resume": {}}) == 0
        assert automations.run_for_new_jobs({"resume": {}}) == 0
    assert alert.call_count == 4
    assert prepare.call_count == 2
    failed = query("SELECT status,detail,attempts,actions FROM automation_runs WHERE job_id=?", (ids[0],))[0]
    assert failed[:3] == ("failed", "alert failed", 3)
    assert json.loads(failed[3]) == ["save", "prepare"]


def test_country_triage_application_and_disabled_rules_are_excluded(database):
    ids = add_jobs(4)
    query("UPDATE market_jobs SET country_eligible=0 WHERE job_id=?", (ids[0],))
    market.set_triage(ids[1], "save")
    query("INSERT INTO applications(job_id,applied_at,status,last_contact) VALUES (?,'now','submitted','now')", (ids[2],))
    rule(enabled=False)
    assert automations.run_for_new_jobs({}) == 0
    automations.update(automations.list_automations()[0]["automation_id"], {"enabled": True})
    assert automations.run_for_new_jobs({}) == 1
    assert query("SELECT job_id FROM automation_runs") == [(ids[3],)]


def test_runner_failure_is_safe_and_does_not_escape(database):
    with patch.object(automations, "_run", side_effect=RuntimeError("private text")):
        assert automations.run_for_new_jobs({}) == 0


def test_alert_creates_delivery_identity_even_after_save(database):
    job_id = add_jobs()[0]
    query("DELETE FROM seen_jobs")
    rule(["save", "alert"])

    def sent(jobs, on_sent):
        on_sent(str(jobs.iloc[0]["job_id"]))
        return 1

    with patch.object(automations.notifier, "send_all", side_effect=sent) as alert:
        assert automations.run_for_new_jobs({}) == 1
        rule(["alert"], name="Another alert")
        query("DELETE FROM job_triage")
        assert automations.run_for_new_jobs({}) == 1
    assert alert.call_count == 1
    assert query("SELECT notified_at IS NOT NULL FROM seen_jobs WHERE job_id=?", (job_id,)) == [(1,)]


def test_daily_budget_survives_rule_deletion(database):
    add_jobs(11)
    created = rule(["prepare"])
    with patch.object(automations.application_packets, "create_packet") as prepare, patch.object(
        automations.document_library, "resume_paths", return_value=[]
    ):
        assert automations.run_for_new_jobs({"resume": {}}) == 10
        automations.delete(created["automation_id"])
        rule(["prepare"], name="Replacement")
        assert automations.run_for_new_jobs({"resume": {}}) == 0
    assert prepare.call_count == 10


def test_start_timestamp_preserves_subseconds(database):
    add_jobs()
    with patch.object(automations, "_now", return_value="2026-01-01T00:00:00.900000+00:00"):
        rule(include_current=False)
    query("UPDATE market_jobs SET first_seen_at='2026-01-01T00:00:00.800000+00:00'")
    assert automations.run_for_new_jobs({}) == 0
    query("UPDATE market_jobs SET first_seen_at='2026-01-01T00:00:00.900001+00:00'")
    assert automations.run_for_new_jobs({}) == 1


def test_overlapping_alert_rules_share_delivery_state(database):
    add_jobs()
    rule(["alert"], name="Python alert")
    rule(["alert"], name="Remote alert", filters={"work": "remote"})

    def sent(jobs, on_sent):
        on_sent(str(jobs.iloc[0]["job_id"]))
        return 1

    with patch.object(automations.notifier, "send_all", side_effect=sent) as alert:
        assert automations.run_for_new_jobs({}) == 2
    assert alert.call_count == 1


def test_busy_runner_does_no_work(database):
    with automations.run_lock.single_instance(database.with_suffix(".automations.lock")):
        with patch.object(automations, "_run") as run:
            assert automations.run_for_new_jobs({}) == 0
    run.assert_not_called()


def test_deferred_prepare_survives_exhausted_alert_retries(database):
    add_jobs()
    rule(["alert", "prepare"])
    query("INSERT INTO runtime_state(key,value) VALUES ('automation_prepares',?)", (
        json.dumps({"day": datetime.now(timezone.utc).date().isoformat(), "count": 10}),
    ))
    with patch.object(automations.notifier, "send_all", side_effect=RuntimeError("private")) as alert, patch.object(
        automations.application_packets, "create_packet"
    ) as prepare, patch.object(automations.document_library, "resume_paths", return_value=[]):
        for _ in range(4):
            assert automations.run_for_new_jobs({"resume": {}}) == 0
        assert alert.call_count == 3
        prepare.assert_not_called()
        tomorrow = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
        with patch.object(automations, "_now", return_value=tomorrow):
            assert automations.run_for_new_jobs({"resume": {}}) == 0
            assert automations.run_for_new_jobs({"resume": {}}) == 0
        assert alert.call_count == 3
        assert prepare.call_count == 1
    assert query("SELECT status,actions FROM automation_runs") == [("failed", '["prepare"]')]


def test_skill_filter_reads_titles_of_jobs_without_a_description(database):
    titles = {
        "Python/Django Developer": 1, "Backend Developer (GO)": 0, "Pythonista Lead": 0,
    }
    for index, title in enumerate(titles):
        add_jobs(title=title, description="", job_url=f"https://example.test/title/{index}")
    found = automations.preview({"skills": ["python"]})
    assert [item["title"] for item in found["items"]] == ["Python/Django Developer"]
    assert automations.preview({"skills": ["go"]})["count"] == 1
    assert automations.preview({"skills": ["java"]})["count"] == 0


def test_alerts_of_one_run_are_limited_and_the_rest_wait(database):
    add_jobs(3)
    rule(["alert"])
    config = {"matching": {"max_alerts_per_run": 2}, "resume": {}}

    def sent(jobs, on_sent):
        on_sent(jobs.iloc[0]["job_id"])
        return 1

    with patch.object(automations.notifier, "send_all", side_effect=sent) as send:
        assert automations.run_for_new_jobs(config) == 2
        assert automations.run_for_new_jobs(config) == 1
        assert automations.run_for_new_jobs(config) == 0
    assert send.call_count == 3


def test_automation_never_replaces_the_owners_decision_or_hides_an_added_job(database):
    saved, added = add_jobs(2)
    # Both happen after the automation has already chosen the jobs.
    market.set_triage(saved, "save")
    query("""INSERT INTO job_imports(import_id,original_name,origin,job_id,created_at,updated_at)
             VALUES ('i','post.png','web',?,'2026-01-01','2026-01-01')""", (added,))
    for job_id in (saved, added):
        market.set_triage(job_id, "reject", reason="other", actor="automation")
    assert query("SELECT job_id,decision,actor FROM job_triage") == [(saved, "save", "web")]
    market.set_triage(added, "reject", reason="other")
    assert query("SELECT decision FROM job_triage WHERE job_id=?", (added,)) == [("reject",)]


def test_a_period_alone_keeps_the_company_limit(database):
    add_jobs(4, company="Invented Works")
    assert len(market.today(10, 2, filters={"days": 7})) == 2
    assert len(market.today(10, 2, filters={"days": 7, "q": "python"})) == 4
