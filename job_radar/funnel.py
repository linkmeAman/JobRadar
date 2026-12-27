"""Application funnel analytics and canonical stage metadata."""

from __future__ import annotations

import sqlite3
import statistics
from datetime import datetime, timedelta, timezone
from typing import Any

from . import dedupe, storage

STAGE_ORDER = [
    "planned", "submitted", "recruiter_screen", "assessment",
    "technical_interview", "hiring_manager", "final_interview", "offer",
    "rejected", "withdrawn", "ghosted",
]


def advances(current: str, new: str) -> bool:
    """Whether a mail may move an application from one stage to the other."""
    if current == "ghosted":  # The company answered after all.
        return new != "submitted"
    if current in {"offer", "rejected", "withdrawn"}:
        return False
    return STAGE_ORDER.index(new) > STAGE_ORDER.index(current)


def _connection() -> sqlite3.Connection:
    return storage.connect(dedupe.DATABASE_PATH)


def _ratio(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator else 0.0


def metrics() -> dict[str, Any]:
    connection = _connection()
    try:
        rows = connection.execute(
            """SELECT a.job_id,a.applied_at,a.status,a.channel,a.resume_version,
                      s.site,s.first_seen_at
               FROM applications a JOIN seen_jobs s ON s.job_id=a.job_id"""
        ).fetchall()
        events = connection.execute(
            """SELECT job_id,COALESCE(new_status,event_type),occurred_at
               FROM application_events
               WHERE new_status IS NOT NULL OR event_type='replied'"""
        ).fetchall()
        triage_total, triage_done = connection.execute(
            """SELECT COUNT(*),SUM(t.job_id IS NOT NULL) FROM market_jobs m
               LEFT JOIN job_triage t ON t.job_id=m.job_id WHERE m.matched=1"""
        ).fetchone()
    finally:
        connection.close()
    reached: dict[str, set[str]] = {}
    recent_screen_jobs: set[str] = set()
    cutoff = datetime.now(timezone.utc) - timedelta(days=7)
    screen_stages = {
        "recruiter_screen", "assessment", "technical_interview",
        "hiring_manager", "final_interview", "offer",
    }
    for job_id, status, occurred_at in events:
        reached.setdefault(str(job_id), set()).add(str(status))
        try:
            if str(status) in screen_stages and datetime.fromisoformat(str(occurred_at)) >= cutoff:
                recent_screen_jobs.add(str(job_id))
        except ValueError:
            pass
    # A rejection is a reply too, and so is a message without a new stage.
    reply_stages = screen_stages | {"rejected", "replied"}
    applications: list[dict[str, Any]] = []
    for job_id, applied_at, status, channel, resume_version, site, first_seen in rows:
        values = reached.setdefault(str(job_id), set())
        values.add(str(status))
        applications.append({
            "job_id": str(job_id), "applied_at": applied_at, "status": str(status),
            "channel": channel or "unknown", "resume_version": resume_version or "unknown",
            "site": site or "unknown", "first_seen_at": first_seen, "reached": values,
        })

    def has(item: dict[str, Any], stages: set[str]) -> bool:
        return bool(item["reached"] & stages)

    submitted = len(applications)
    screened = sum(has(item, screen_stages) for item in applications)
    technical = sum(has(item, {"technical_interview", "hiring_manager", "final_interview", "offer"}) for item in applications)
    final = sum(has(item, {"final_interview", "offer"}) for item in applications)
    offers = sum(has(item, {"offer"}) for item in applications)
    recent_screens = len(recent_screen_jobs)
    delays: list[float] = []
    for item in applications:
        try:
            delays.append((datetime.fromisoformat(str(item["applied_at"])) - datetime.fromisoformat(str(item["first_seen_at"]))).total_seconds() / 3600)
        except (TypeError, ValueError):
            pass

    def breakdown(field: str) -> list[dict[str, Any]]:
        groups: dict[str, list[dict[str, Any]]] = {}
        for item in applications:
            key = str(item[field])
            groups.setdefault(key, []).append(item)
        return [
            {"value": key, "applications": len(values), "replies": sum(has(item, reply_stages) for item in values), "screens": sum(has(item, screen_stages) for item in values), "screen_conversion": _ratio(sum(has(item, screen_stages) for item in values), len(values))}
            for key, values in sorted(groups.items())
        ]

    cohorts: dict[str, list[dict[str, Any]]] = {}
    for item in applications:
        try:
            date = datetime.fromisoformat(str(item["applied_at"])).date()
            week = (date - timedelta(days=date.weekday())).isoformat()
        except ValueError:
            week = "unknown"
        cohorts.setdefault(week, []).append(item)
    return {
        "qualified_screens_7d": recent_screens,
        "triage_completion_rate": _ratio(int(triage_done or 0), int(triage_total or 0)),
        "median_alert_to_submission_hours": round(statistics.median(delays), 2) if delays else None,
        "application_to_screen_conversion": _ratio(screened, submitted),
        "screen_to_technical_conversion": _ratio(technical, screened),
        "technical_to_final_conversion": _ratio(final, technical),
        "final_to_offer_conversion": _ratio(offers, final),
        "applications": submitted, "replies": sum(has(item, reply_stages) for item in applications), "screens": screened, "technical": technical,
        "finals": final, "offers": offers,
        "by_source": breakdown("site"), "by_channel": breakdown("channel"),
        "by_resume_version": breakdown("resume_version"),
        "cohorts": [{"week": week, "applications": len(values), "replies": sum(has(item, reply_stages) for item in values), "screens": sum(has(item, screen_stages) for item in values)} for week, values in sorted(cohorts.items())],
    }
