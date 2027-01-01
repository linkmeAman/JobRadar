"""Offline HTTP coverage for shared filters and automation management."""

from __future__ import annotations

import io
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import urlencode

import pandas as pd
import pytest

from job_radar import dedupe, job_alerts, market, storage
from job_radar.web import server


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(dedupe, "DATABASE_PATH", tmp_path / "jobs.db")
    monkeypatch.setenv("JOB_RADAR_UI_TOKEN", "offline-test-token")
    rows = []
    for index, overrides in enumerate((
        {},
        {"is_remote": False},
        {"description": "Required Go experience. " * 5},
        {"required_experience": 5},
        {"site": "google"},
    )):
        rows.append({
            "title": "Backend Engineer",
            "company": "Cloud Lantern",
            "site": "ats:greenhouse",
            "job_url": f"https://example.test/jobs/filter-{index}",
            "description": "Required Python and Kubernetes experience. " * 4,
            "date_posted": datetime.now(timezone.utc).isoformat(),
            "city": "Pune",
            "country": "India",
            "is_remote": True,
            "country_eligible": True,
            "country_eligibility": "India",
            "required_experience": 3,
            "min_amount": 100,
            "match_score": 12,
            "matched": True,
            "action_priority": 90,
            **overrides,
        })
    jobs = pd.DataFrame(rows)
    dedupe.filter_new(jobs)
    market.persist_evaluated(jobs, 1)
    def request(path, method="GET", body=None, *, authenticated=True, origin=None):
        raw_body = body if isinstance(body, bytes) else (
            json.dumps(body).encode() if body is not None else b""
        )
        headers = {
            "Content-Type": "application/json", "Host": "localhost",
            "Content-Length": str(len(raw_body)),
        }
        if authenticated:
            headers["Authorization"] = "Bearer offline-test-token"
        if origin:
            headers["Origin"] = origin
        handler = server.RequestHandler.__new__(server.RequestHandler)
        handler.server = SimpleNamespace(allowed_hosts={"localhost"})
        handler.rfile = io.BytesIO((
            f"{method} {path} HTTP/1.1\r\n"
            + "".join(f"{key}: {value}\r\n" for key, value in headers.items())
            + "\r\n"
        ).encode() + raw_body)
        handler.wfile = io.BytesIO()
        handler.handle_one_request()
        response_headers, response_body = handler.wfile.getvalue().split(b"\r\n\r\n", 1)
        return int(response_headers.split()[1]), json.loads(response_body)

    return request, jobs


def test_job_alerts_api_guards_state_and_audit(api, monkeypatch):
    request, _ = api
    monkeypatch.setattr(server.emailer, "configured", lambda: True)
    path = "/api/job-alerts"
    body = {"channel": "telegram", "on": False}
    assert request(path, authenticated=False)[0] == 401
    assert request(path, "POST", body, authenticated=False)[0] == 401
    assert request(path, "POST", body,
                   origin="https://elsewhere.example.test")[0] == 403
    assert request(path) == (200, {
        "telegram": True, "email": True, "email_configured": True,
    })
    assert request(path, "POST", body, origin="http://localhost") == (200, {
        "telegram": False, "email": True, "email_configured": True,
    })
    assert request(path, "POST", {"channel": "email", "on": False}) == (200, {
        "telegram": False, "email": False, "email_configured": True,
    })
    assert request(path)[1]["telegram"] is False
    connection = storage.connect(dedupe.DATABASE_PATH, read_only=True)
    try:
        audit = connection.execute(
            "SELECT action,details FROM audit_log ORDER BY audit_id"
        ).fetchall()
    finally:
        connection.close()
    assert [row[0] for row in audit] == ["job_alerts_turned"] * 2
    assert json.loads(audit[0][1]) == body
    monkeypatch.setattr(server.emailer, "configured", lambda: False)
    assert request(path)[1] == {
        "telegram": False, "email": False, "email_configured": False,
    }


@pytest.mark.parametrize("body", [
    {}, [], b"", b"null", {"channel": "email"}, {"on": True},
    {"channel": ["telegram", "email"], "on": False},
    {"channel": "other", "on": True}, {"channel": [], "on": True},
    {"channel": "email", "on": 1}, {"channel": "email", "on": "false"},
    {"channel": "email", "on": None},
    {"channel": "email", "on": True, "extra": True},
    b'{"channel": "email", "on": false}' + b" " * 2_000_000,
])
def test_job_alerts_api_bad_input(api, body):
    request, _ = api
    status, response = request("/api/job-alerts", "POST", body)
    assert status == 400
    assert response["error"]
    assert job_alerts.state() == {"telegram": True, "email": True}


def test_job_alerts_api_database_error(api, monkeypatch):
    request, _ = api

    def busy(*args):
        raise sqlite3.OperationalError("busy")

    monkeypatch.setattr(job_alerts, "turn", busy)
    assert request("/api/job-alerts", "POST", {
        "channel": "telegram", "on": False,
    }) == (503, {"error": "busy"})


def test_job_alerts_api_audit_failure_still_reports_saved(api, monkeypatch, caplog):
    request, _ = api
    monkeypatch.setattr(server.emailer, "configured", lambda: True)

    def busy(*args):
        raise sqlite3.OperationalError("busy")

    monkeypatch.setattr(server, "_audit", busy)
    assert request("/api/job-alerts", "POST", {
        "channel": "telegram", "on": False,
    }) == (200, {
        "telegram": False, "email": True, "email_configured": True,
    })
    assert job_alerts.state() == {"telegram": False, "email": True}
    assert "job_alerts_audit=skipped" in caplog.text


def test_filter_results_agree_across_today_jobs_and_automation_preview(api):
    request, jobs = api
    filters = {
        "q": "backend cloud Pune", "sources": ["ats"], "work": "remote",
        "skills": ["python", "kubernetes"], "min_fit": 10, "max_years": 3,
        "has_salary": True, "days": 30,
    }
    query = urlencode([
        ("q", filters["q"]), ("source", "ats"), ("work", "remote"),
        ("skill", "python"), ("skill", "kubernetes"), ("min_fit", 10),
        ("max_years", 3), ("has_salary", "1"), ("days", 30),
    ])
    status, today = request(f"/api/today?{query}")
    assert status == 200
    status, all_jobs = request(f"/api/jobs?{query}")
    assert status == 200
    status, preview = request(
        "/api/automations/preview", "POST", {"filters": filters}
    )
    assert status == 200
    expected = [dedupe.job_id_for(jobs.iloc[0])]
    assert [item["job_id"] for item in today["items"]] == expected
    assert [item["job_id"] for item in all_jobs["items"]] == expected
    assert [item["job_id"] for item in preview["items"]] == expected
    assert today["total"] == all_jobs["total"] == preview["count"] == 1


def test_today_total_precedes_company_limit_and_search_removes_limit(api):
    request, _ = api
    status, today = request("/api/today")
    assert status == 200
    assert len(today["items"]) == 2
    assert today["total"] == 5
    status, today = request("/api/today?q=cloud")
    assert status == 200
    assert len(today["items"]) == today["total"] == 5


def test_legacy_jobs_remain_visible_and_searchable_without_market_row(api):
    request, _ = api
    legacy = pd.DataFrame([{
        "title": "Legacy 100%_ Engineer", "company": "Copper Kite",
        "site": "google", "job_url": "https://example.test/legacy",
    }])
    dedupe.filter_new(legacy)
    status, page = request("/api/jobs")
    assert status == 200
    assert page["total"] == 6
    query = urlencode({"q": "copper 100%_"})
    status, page = request(f"/api/jobs?{query}")
    assert status == 200
    assert [item["job_id"] for item in page["items"]] == [
        dedupe.job_id_for(legacy.iloc[0])
    ]
    status, page = request("/api/jobs?q=%27%20OR%201%3D1%20--")
    assert status == 200
    assert page["items"] == []


def test_filter_options_only_count_recent_inbox_eligible_jobs(api):
    request, jobs = api
    market.set_triage(dedupe.job_id_for(jobs.iloc[0]), "save")
    connection = storage.connect(dedupe.DATABASE_PATH)
    with connection:
        connection.execute(
            "UPDATE market_jobs SET first_seen_at=? WHERE job_id=?",
            ((datetime.now(timezone.utc) - timedelta(days=31)).isoformat(),
             dedupe.job_id_for(jobs.iloc[1])),
        )
    connection.close()
    status, options = request("/api/filter-options")
    assert status == 200
    assert options["sources"] == [
        {"value": "ats", "label": "Company boards", "count": 2},
        {"value": "google", "label": "google", "count": 1},
    ]
    assert next(item for item in options["skills"] if item["value"] == "python")[
        "count"
    ] == 2
    assert len(options["skills"]) <= 40


def test_automation_crud_guards_validation_and_audit(api):
    request, _ = api
    payload = {
        "name": "Lantern matches", "filters": {"skills": ["python"]},
        "actions": ["save"], "enabled": True, "include_current": True,
    }
    for path in ("/api/automations", "/api/filter-options"):
        assert request(path, authenticated=False)[0] == 401
    assert request("/api/automations", "POST", payload,
                   authenticated=False)[0] == 401
    assert request("/api/automations", "POST", payload,
                   origin="https://elsewhere.example.test")[0] == 403
    status, created = request("/api/automations", "POST", payload)
    assert status == 201
    identifier = created["automation_id"]
    path = f"/api/automations/{identifier}"
    assert created["name"] == payload["name"]
    assert created["job_count"] == 0
    assert created["recent"] == []
    status, listing = request("/api/automations")
    assert status == 200
    assert [item["automation_id"] for item in listing["items"]] == [identifier]
    assert request(path, "PATCH", {"enabled": False},
                   origin="https://elsewhere.example.test")[0] == 403
    status, updated = request(path, "PATCH", {"enabled": False})
    assert status == 200
    assert updated["enabled"] is False
    assert request("/api/automations", "POST", payload)[0] == 400
    assert request("/api/automations/preview", "POST", {"filters": {}})[0] == 200
    assert request("/api/automations/preview", "POST", {
        "filters": {"not_a_filter": True},
    })[0] == 400
    assert request("/api/automations", "POST", [payload])[0] == 400
    assert request("/api/automations", "POST", {"name": "x" * 10001})[0] == 400
    assert request("/api/jobs?max_years=-1")[0] == 400
    assert request("/api/today?has_salary=maybe")[0] == 400
    assert request("/api/automations/missing", "PATCH", {"enabled": False})[0] == 404
    assert request(path, "DELETE", origin="https://elsewhere.example.test")[0] == 403
    assert request(path, "DELETE")[0] == 200
    assert request("/api/automations")[1] == {"items": []}
    connection = storage.connect(dedupe.DATABASE_PATH)
    try:
        actions = [row[0] for row in connection.execute(
            "SELECT action FROM audit_log WHERE action LIKE 'automation_%'"
        )]
    finally:
        connection.close()
    assert actions == [
        "automation_created", "automation_updated",
        "automation_deleted",
    ]
