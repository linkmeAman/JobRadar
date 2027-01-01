"""Saved job filters and bounded, review-only automation actions."""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from datetime import datetime, timezone
from typing import Any

import pandas as pd

from . import (
    application_packets,
    dedupe,
    document_library,
    emailer,
    job_alerts,
    job_filters,
    market,
    notifier,
    run_lock,
    storage,
)

_ACTIONS = {"alert", "save", "prepare", "hide"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connection() -> sqlite3.Connection:
    connection = storage.connect(dedupe.DATABASE_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def _validate(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("automation must be an object")
    unknown = set(payload) - {"name", "filters", "actions", "enabled", "include_current"}
    if unknown:
        raise ValueError(f"unknown automation field: {sorted(unknown)[0]}")
    name = payload.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
        raise ValueError("name must be 1-80 characters")
    filters = job_filters.normalize(payload.get("filters", {}))
    if not filters:
        raise ValueError("at least one filter is required")
    actions = payload.get("actions")
    if (
        not isinstance(actions, list) or not actions
        or any(not isinstance(action, str) or action not in _ACTIONS for action in actions)
    ):
        raise ValueError("actions must include alert, save, prepare or hide")
    if "hide" in actions and len(set(actions)) != 1:
        raise ValueError("hide cannot be combined with other actions")
    for key in ("enabled", "include_current"):
        if key in payload and not isinstance(payload[key], bool):
            raise ValueError(f"{key} must be true or false")
    return {
        "name": name.strip(), "filters": filters,
        "actions": list(dict.fromkeys(actions)), "enabled": payload.get("enabled", True),
        "include_current": payload.get("include_current", False),
    }


def _item(connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    item = dict(row)
    item.pop("start_at")
    item["enabled"] = bool(item["enabled"])
    item["filters"] = json.loads(item["filters"])
    item["actions"] = json.loads(item["actions"])
    item["job_count"] = connection.execute(
        "SELECT COUNT(*) FROM automation_runs WHERE automation_id=?",
        (item["automation_id"],),
    ).fetchone()[0]
    recent = connection.execute(
        """SELECT r.job_id,m.title,m.company,r.actions,r.status,r.detail,r.ran_at
           FROM automation_runs r JOIN market_jobs m ON m.job_id=r.job_id
           WHERE r.automation_id=? ORDER BY r.ran_at DESC,r.job_id LIMIT 10""",
        (item["automation_id"],),
    ).fetchall()
    item["recent"] = [dict(run) for run in recent]
    for run in item["recent"]:
        run["actions"] = json.loads(run["actions"])
    return item


def list_automations() -> list[dict[str, Any]]:
    connection = _connection()
    try:
        rows = connection.execute(
            "SELECT * FROM automations ORDER BY created_at,automation_id"
        ).fetchall()
        return [_item(connection, row) for row in rows]
    finally:
        connection.close()


def create(payload: dict[str, Any]) -> dict[str, Any]:
    values = _validate(payload)
    timestamp = _now()
    automation_id = uuid.uuid4().hex
    connection = _connection()
    try:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT COUNT(*) FROM automations").fetchone()[0] >= 30:
                raise ValueError("at most 30 automations are allowed")
            try:
                connection.execute(
                    """INSERT INTO automations
                       (automation_id,name,filters,actions,enabled,created_at,
                        updated_at,start_at) VALUES (?,?,?,?,?,?,?,?)""",
                    (automation_id, values["name"], json.dumps(values["filters"]),
                     json.dumps(values["actions"]), int(values["enabled"]), timestamp,
                     timestamp, "0001-01-01T00:00:00+00:00"
                     if values["include_current"] else timestamp),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("automation name already exists") from exc
        row = connection.execute(
            "SELECT * FROM automations WHERE automation_id=?", (automation_id,)
        ).fetchone()
        return _item(connection, row)
    finally:
        connection.close()


def update(automation_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("automation must be an object")
    connection = _connection()
    try:
        row = connection.execute(
            "SELECT * FROM automations WHERE automation_id=?", (automation_id,)
        ).fetchone()
        if not row:
            raise ValueError("automation not found")
        previous = {key: row[key] for key in ("name", "enabled")}
        previous["enabled"] = bool(previous["enabled"])
        previous.update(filters=json.loads(row["filters"]), actions=json.loads(row["actions"]))
        values = _validate(previous | payload)
        start_at = row["start_at"]
        if "include_current" in payload:
            start_at = (
                "0001-01-01T00:00:00+00:00" if values["include_current"] else row["created_at"]
            )
        with connection:
            try:
                connection.execute(
                    """UPDATE automations SET name=?,filters=?,actions=?,enabled=?,
                       updated_at=?,start_at=? WHERE automation_id=?""",
                    (values["name"], json.dumps(values["filters"]),
                     json.dumps(values["actions"]), int(values["enabled"]), _now(),
                     start_at, automation_id),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError("automation name already exists") from exc
        return _item(connection, connection.execute(
            "SELECT * FROM automations WHERE automation_id=?", (automation_id,)
        ).fetchone())
    finally:
        connection.close()


def delete(automation_id: str) -> None:
    connection = _connection()
    try:
        with connection:
            if not connection.execute(
                "DELETE FROM automations WHERE automation_id=?", (automation_id,)
            ).rowcount:
                raise ValueError("automation not found")
    finally:
        connection.close()


def preview(filters: dict[str, Any]) -> dict[str, Any]:
    where, params = job_filters.where(filters)
    connection = _connection()
    try:
        base = f"""FROM market_jobs m
            LEFT JOIN job_triage t ON t.job_id=m.job_id
            LEFT JOIN applications a ON a.job_id=m.job_id
            WHERE m.matched=1 AND m.country_eligible=1
              AND t.job_id IS NULL AND a.job_id IS NULL AND ({where})"""
        count = connection.execute(f"SELECT COUNT(*) {base}", params).fetchone()[0]
        rows = connection.execute(
            f"SELECT m.job_id,m.title,m.company,m.match_score {base} "
            "ORDER BY m.action_priority DESC,m.first_seen_at DESC,m.job_id LIMIT 5",
            params,
        ).fetchall()
        return {"count": count, "items": [dict(row) for row in rows]}
    finally:
        connection.close()


def _candidate_query(automation: dict[str, Any]) -> tuple[str, list[Any]]:
    where, params = job_filters.where(automation["filters"])
    if "hide" in automation["actions"]:
        where += f" AND NOT {job_filters.owner_added()}"
    return (
        f"""FROM market_jobs m
            LEFT JOIN job_triage t ON t.job_id=m.job_id
            LEFT JOIN applications a ON a.job_id=m.job_id
            LEFT JOIN automation_runs r ON r.job_id=m.job_id AND r.automation_id=?
            WHERE m.matched=1 AND m.country_eligible=1 AND a.job_id IS NULL
              AND (t.job_id IS NULL OR
                   (r.job_id IS NOT NULL AND t.actor='automation' AND t.decision='save'))
              AND m.first_seen_at>=? AND ({where})
              AND (r.job_id IS NULL OR r.status='pending' OR (r.status='failed' AND
                   EXISTS (SELECT 1 FROM json_each(r.failures) WHERE value<3)))""",
        [automation["automation_id"], automation["start_at"], *params],
    )


def _candidates(
    connection: sqlite3.Connection, automation: dict[str, Any],
) -> list[dict[str, Any]]:
    query, params = _candidate_query(automation)
    rows = connection.execute(
        f"""SELECT m.*,r.actions AS completed,r.attempts,r.prepared_at,r.failures,
                   r.detail {query}
            ORDER BY m.action_priority DESC,m.first_seen_at,m.job_id LIMIT 25""",
        params,
    ).fetchall()
    return [dict(row) for row in rows]


def _pause_alerts(connection: sqlite3.Connection, automation: dict[str, Any]) -> int:
    query, params = _candidate_query(automation)
    with connection:
        rows = connection.execute(
            f"""INSERT INTO automation_runs
                (automation_id,job_id,actions,status,detail,attempts,ran_at,
                 prepared_at,failures)
                SELECT ?,m.job_id,json_insert(COALESCE(r.actions,'[]'),'$[#]','alert'),
                    CASE WHEN EXISTS (
                        SELECT 1 FROM json_each(?) WHERE value!='alert'
                        AND value NOT IN (SELECT value FROM json_each(r.actions))
                    ) THEN 'pending'
                    WHEN json_remove(COALESCE(r.failures,'{{}}'),'$.alert')!='{{}}'
                    THEN 'failed' ELSE 'success' END,
                    'alerts are off',COALESCE(r.attempts,0),?,r.prepared_at,
                    json_remove(COALESCE(r.failures,'{{}}'),'$.alert')
                {query}
                AND NOT EXISTS (SELECT 1 FROM json_each(r.actions) WHERE value='alert')
                ON CONFLICT(automation_id,job_id) DO UPDATE SET
                    actions=excluded.actions,status=excluded.status,
                    detail=excluded.detail,ran_at=excluded.ran_at,
                    failures=excluded.failures
                RETURNING status""",
            [automation["automation_id"], json.dumps(automation["actions"]), _now(),
             *params],
        ).fetchall()
    return sum(row[0] == "success" for row in rows)


def _record(
    connection: sqlite3.Connection, automation_id: str, job: dict[str, Any],
    completed: list[str], status: str, detail: str, attempts: int,
    prepared_at: str | None,
) -> None:
    with connection:
        connection.execute(
            """INSERT INTO automation_runs
               (automation_id,job_id,actions,status,detail,attempts,ran_at,prepared_at,failures)
               VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(automation_id,job_id) DO UPDATE SET
               actions=excluded.actions,status=excluded.status,detail=excluded.detail,
               attempts=excluded.attempts,ran_at=excluded.ran_at,
               prepared_at=excluded.prepared_at,failures=excluded.failures""",
            (automation_id, job["job_id"], json.dumps(completed), status, detail,
             attempts, _now(), prepared_at, json.dumps(job.get("failures") or {})),
        )


def _non_hide_match(
    connection: sqlite3.Connection, job_id: str, automations: list[dict[str, Any]],
) -> bool:
    for automation in automations:
        if "hide" in automation["actions"]:
            continue
        where, params = job_filters.where(automation["filters"])
        if connection.execute(
            f"""SELECT 1 FROM market_jobs m WHERE m.job_id=?
                AND m.first_seen_at>=? AND ({where})""",
            [job_id, automation["start_at"], *params],
        ).fetchone():
            return True
    return False


def _run(config: dict[str, Any]) -> int:
    connection = _connection()
    handled = 0
    try:
        automations = [dict(row) for row in connection.execute(
            "SELECT * FROM automations WHERE enabled=1 ORDER BY created_at,automation_id"
        ).fetchall()]
        for automation in automations:
            automation["filters"] = json.loads(automation["filters"])
            automation["actions"] = json.loads(automation["actions"])
        channels = job_alerts.state()
        if not channels["telegram"] and not (
            channels["email"] and emailer.configured()
        ):
            for automation in automations:
                if "alert" in automation["actions"]:
                    handled += _pause_alerts(connection, automation)
        candidates = [(automation, _candidates(connection, automation)) for automation in automations]
        prepare_day = _now()[:10]
        daily_state = connection.execute(
            "SELECT value FROM runtime_state WHERE key='automation_prepares'"
        ).fetchone()
        daily_state = json.loads(daily_state[0]) if daily_state else {}
        prepared_today = daily_state.get("count", 0) if daily_state.get("day") == prepare_day else 0
        alerts_left = int(config.get("matching", {}).get("max_alerts_per_run", 10))
        for automation, jobs in candidates:
            for job in jobs:
                completed = json.loads(job["completed"] or "[]")
                attempts = job["attempts"] or 0
                prepared_at = job["prepared_at"]
                failures = json.loads(job["failures"] or "{}")
                job["failures"] = failures
                new_failure = False
                deferred = False
                alerts_off = "alerts are off" in (job["detail"] or "")
                if "hide" in automation["actions"] and _non_hide_match(
                    connection, job["job_id"], automations
                ):
                    _record(connection, automation["automation_id"], job, [], "skipped",
                            "a matching automation keeps this job", attempts, prepared_at)
                    continue
                for action in automation["actions"]:
                    if action in completed or failures.get(action, 0) >= 3:
                        continue
                    if action == "alert":
                        channels = job_alerts.state()
                        if not channels["telegram"] and not (
                            channels["email"] and emailer.configured()
                        ):
                            completed.append(action)
                            failures.pop(action, None)
                            alerts_off = True
                            continue
                    if (action == "prepare" and prepared_today >= 10) or (
                        action == "alert" and alerts_left <= 0
                    ):
                        deferred = True
                        continue
                    try:
                        if action == "save":
                            market.set_triage(job["job_id"], "save", actor="automation")
                        elif action == "hide":
                            market.set_triage(job["job_id"], "reject", reason="other", actor="automation")
                        elif action == "prepare":
                            application_packets.create_packet(
                                job["job_id"], document_library.resume_paths(config["resume"]),
                                resume_version=None, tailoring=config.get("resume_tailoring") or {},
                            )
                            prepared_at = _now()
                            prepared_today += 1
                            with connection:
                                connection.execute(
                                    """INSERT INTO runtime_state(key,value)
                                       VALUES ('automation_prepares',?) ON CONFLICT(key)
                                       DO UPDATE SET value=excluded.value""",
                                    (json.dumps({"day": prepare_day, "count": prepared_today}),),
                                )
                        else:
                            delivered = connection.execute(
                                "SELECT notified_at FROM seen_jobs WHERE job_id=?", (job["job_id"],)
                            ).fetchone()
                            if not delivered:
                                with connection:
                                    connection.execute(
                                        """INSERT OR IGNORE INTO seen_jobs
                                           (job_id,title,company,site,first_seen_at,
                                            description,notification_payload,normalized_company)
                                           VALUES (?,?,?,?,?,?,?,?)""",
                                        (job["job_id"], job["title"], job["company"], job["site"],
                                         job["first_seen_at"], job["description"], json.dumps(job),
                                         job["normalized_company"]),
                                    )
                            if not delivered or not delivered[0]:
                                alerts_left -= 1
                                if channels["telegram"]:
                                    if notifier.send_all(
                                        pd.DataFrame([job]),
                                        on_sent=dedupe.mark_notified,
                                    ) != 1:
                                        raise RuntimeError("alert was not delivered")
                                else:
                                    from .main import _email_jobs

                                    if not _email_jobs([job], "New match"):
                                        raise RuntimeError("alert was not delivered")
                                    dedupe.mark_notified(job["job_id"])
                        completed.append(action)
                        failures.pop(action, None)
                        _record(connection, automation["automation_id"], job, completed,
                                "pending", "alerts are off" if alerts_off else "",
                                attempts, prepared_at)
                    except Exception as exc:
                        logging.warning(
                            "automation_action=failed action=%s job_id=%s error=%s",
                            action, job["job_id"][:12], type(exc).__name__,
                        )
                        failures[action] = failures.get(action, 0) + 1
                        new_failure = True
                status = "pending" if deferred else "failed" if failures else "success"
                details = [f"{', '.join(failures)} failed"] if failures else []
                if alerts_off:
                    details.append("alerts are off")
                if deferred:
                    details.append("waiting: limit reached")
                _record(connection, automation["automation_id"], job, completed, status,
                        "; ".join(details), attempts + new_failure, prepared_at)
                handled += status == "success"
            with connection:
                connection.execute(
                    "UPDATE automations SET last_run_at=? WHERE automation_id=?",
                    (_now(), automation["automation_id"]),
                )
    finally:
        connection.close()
    return handled


def run_for_new_jobs(config: dict[str, Any]) -> int:
    """Run local actions; preparation creates a draft and never queues submission."""
    try:
        with run_lock.single_instance(dedupe.DATABASE_PATH.with_suffix(".automations.lock")):
            return _run(config)
    except run_lock.AlreadyRunningError:
        return 0
    except Exception:
        logging.exception("automations=failed")
        return 0
