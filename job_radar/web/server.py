"""Small localhost-only web UI for Job Radar state and manual runs."""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import logging
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from .. import (
    application_packets,
    application_tracker,
    automations,
    dedupe,
    document_library,
    emailer,
    environment,
    funnel,
    job_alerts,
    job_filters,
    job_import,
    main,
    market,
    outreach,
    resume_builder,
    resume_profile,
    storage,
)

STATIC_DIR = Path(__file__).with_name("static")

# Host header values a browser may legitimately present for loopback binds.
# Anything else paired with a matching Origin indicates DNS rebinding.
_LOOPBACK_HOST_NAMES = ("127.0.0.1", "localhost", "::1")


def _loopback_host_allowlist(host: str, port: int) -> set[str] | None:
    """Return acceptable Host headers for loopback binds, else None."""
    if host not in _LOOPBACK_HOST_NAMES:
        return None
    variants: set[str] = set()
    for name in _LOOPBACK_HOST_NAMES:
        display = f"[{name}]" if ":" in name else name
        variants.update({display, f"{display}:{port}"})
    return variants


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connection() -> sqlite3.Connection:
    return storage.connect(dedupe.DATABASE_PATH)


def _audit(action: str, job_id: str | None, details: dict[str, Any]) -> None:
    connection = _connection()
    try:
        with connection:
            connection.execute(
                """
                INSERT INTO audit_log(action, job_id, actor, details, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    action,
                    job_id,
                    "web",
                    json.dumps(details, default=str, sort_keys=True),
                    _now(),
                ),
            )
    finally:
        connection.close()


def _health() -> dict[str, Any]:
    try:
        connection = _connection()
        try:
            connection.execute("SELECT 1").fetchone()
            last_run = connection.execute(
                """
                SELECT run_id, completed_at, status
                FROM scrape_runs ORDER BY run_id DESC LIMIT 1
                """
            ).fetchone()
            completed = connection.execute(
                """SELECT completed_at FROM scrape_runs WHERE status = 'completed'
                   ORDER BY run_id DESC LIMIT 1"""
            ).fetchone()
            degraded = _rows_as_dicts(
                connection.execute(
                    """
                    SELECT provider, last_status, consecutive_failures
                    FROM provider_state
                    WHERE consecutive_failures > 0
                    ORDER BY provider
                    """
                )
            )
        finally:
            connection.close()
        return {
            "ok": True,
            "database": "ok",
            "time": _now(),
            "last_run": (
                {
                    "run_id": last_run[0],
                    "completed_at": last_run[1],
                    "status": last_run[2],
                }
                if last_run
                else None
            ),
            "last_completed_at": completed[0] if completed else None,
            "email_configured": emailer.configured(),
            "degraded_providers": degraded,
        }
    except sqlite3.Error as exc:
        return {"ok": False, "database": str(exc), "time": _now()}


def _rows_as_dicts(cursor: sqlite3.Cursor) -> list[dict[str, Any]]:
    columns = [description[0] for description in cursor.description or []]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def _packet_resume(packet_id: str) -> tuple[str, bytes]:
    """Return the exact resume a packet pins, refusing any other file."""
    packet = application_packets.get_packet(packet_id)
    stored = str(packet.get("resume_path") or "").strip()
    if not stored or not packet.get("resume_hash"):
        raise ValueError("packet is not tied to a resume file; prepare it again")
    path = Path(stored).expanduser().resolve()
    config = main.load_config()
    tailoring = resume_builder.settings_with_defaults(config.get("resume_tailoring"))
    allowed_root = Path(str(tailoring["output_path"])).expanduser().resolve()
    resume = config.get("resume") or {}
    try:
        configured = resume_profile.application_resume_path(
            resume.get("paths") or resume.get("path")
        ).resolve()
    except RuntimeError:
        configured = None
    # Uploads stay downloadable after the owner switches to another CV.
    if (
        not path.is_relative_to(allowed_root)
        and path != configured
        and document_library.original_name(path) is None
    ):
        raise ValueError("packet resume is outside the allowed locations")
    if not path.is_file():
        raise ValueError("packet resume file is missing; prepare it again")
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != packet["resume_hash"]:
        raise ValueError("resume file changed after the packet was prepared")
    return document_library.attachment_name(path), content


def cv_profile() -> dict[str, Any]:
    """Return what the current CV says, without its path or text."""
    resume = main.load_config().get("resume") or {}
    current = document_library.current_cv()
    try:
        profile = resume_profile.load_or_refresh(
            document_library.resume_paths(resume),
            resume.get("cache_path", "data/resume_profile.json"),
            write_cache=False,
        )
    except Exception as exc:  # noqa: BLE001 - an unreadable CV still shows the page
        logging.warning("cv_profile=unavailable error=%s", type(exc).__name__)
        profile = {}
    source = str(profile.get("source_path") or "")
    return {
        "source": "uploaded" if current else "configured",
        "file_name": (
            (document_library.original_name(source) or Path(source).name)
            if source else None
        ),
        "updated_at": current[2] if current else profile.get("updated_at"),
        "skills": [market.display_name(term) for term in profile.get("skills", [])],
        "roles": profile.get("roles", []),
        "primary_languages": [
            market.display_name(term) for term in profile.get("primary_languages", [])
        ],
        "years_of_experience": profile.get("years_of_experience"),
    }


def summary() -> dict[str, Any]:
    connection = _connection()
    try:
        jobs = connection.execute(
            """
            SELECT
                COUNT(*) AS total,
                SUM(CASE WHEN is_active = 1 THEN 1 ELSE 0 END) AS active,
                SUM(CASE WHEN is_active = 1 AND notified_at IS NULL
                    AND expired_at IS NULL THEN 1 ELSE 0 END) AS pending,
                SUM(CASE WHEN a.job_id IS NOT NULL THEN 1 ELSE 0 END) AS applied
            FROM seen_jobs s
            LEFT JOIN applications a ON a.job_id = s.job_id
            """
        ).fetchone()
        last_run = connection.execute(
            """
            SELECT run_id, started_at, completed_at, status,
                   scraped_count, matched_count, sent_count
            FROM scrape_runs ORDER BY run_id DESC LIMIT 1
            """
        ).fetchone()
    finally:
        connection.close()
    return {
        "total": int(jobs[0] or 0),
        "active": int(jobs[1] or 0),
        "pending": int(jobs[2] or 0),
        "applied": int(jobs[3] or 0),
        "last_run": (
            {
                "run_id": last_run[0],
                "started_at": last_run[1],
                "completed_at": last_run[2],
                "status": last_run[3],
                "scraped_count": last_run[4],
                "matched_count": last_run[5],
                "sent_count": last_run[6],
            }
            if last_run
            else None
        ),
    }


_DERIVED_STATUS_SQL = """
CASE
    WHEN s.is_active = 0 THEN 'inactive'
    WHEN a.status IS NOT NULL THEN a.status
    WHEN s.expired_at IS NOT NULL THEN 'expired'
    WHEN s.notified_at IS NOT NULL THEN 'notified'
    ELSE 'pending'
END
"""
_JOB_STATUSES = {
    "inactive", "expired", "notified", "pending",
    *application_tracker.VALID_STATUSES,
}
_APPLICATION_STATUSES = set(application_tracker.VALID_STATUSES)


def _job_filters(
    status: str | None,
    query: str | None,
    application_status: str | None,
    triage_status: str | None = None,
    role_family: str | None = None,
    minimum_action_priority: int | None = None,
    filters: dict[str, Any] | None = None,
) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    parameters: list[Any] = []
    if status and status != "all":
        if status not in _JOB_STATUSES:
            raise ValueError("invalid job status")
        clauses.append(f"({_DERIVED_STATUS_SQL}) = ?")
        parameters.append(status)
    if application_status and application_status != "all":
        application_status = application_tracker.STATUS_ALIASES.get(
            application_status, application_status
        )
        if application_status == "none":
            clauses.append("a.job_id IS NULL")
        elif application_status == "tracked":
            clauses.append("a.job_id IS NOT NULL")
        elif application_status in _APPLICATION_STATUSES:
            clauses.append("a.status = ?")
            parameters.append(application_status)
        else:
            raise ValueError("invalid application status")
    if triage_status and triage_status != "all":
        if triage_status == "unreviewed":
            clauses.append("t.job_id IS NULL")
        elif triage_status in market.TRIAGE_DECISIONS:
            clauses.append("t.decision = ?")
            parameters.append(triage_status)
        else:
            raise ValueError("invalid triage status")
    if role_family and role_family != "all":
        if role_family not in {"backend", "python_backend", "go_backend", "api", "platform"}:
            raise ValueError("invalid role family")
        clauses.append("m.role_family = ?")
        parameters.append(role_family)
    if minimum_action_priority is not None:
        clauses.append("COALESCE(m.action_priority, 0) >= ?")
        parameters.append(max(0, min(int(minimum_action_priority), 100)))
    shared_filters = job_filters.normalize(filters)
    if query is not None:
        shared_filters["q"] = query
    shared_sql, shared_parameters = job_filters.where(
        shared_filters,
        text_columns=(
            "COALESCE(m.title,json_extract(s.notification_payload,'$.title'),s.title)",
            "COALESCE(m.company,json_extract(s.notification_payload,'$.company'),s.company)",
            "m.city", "m.description",
        ),
    )
    clauses.append(shared_sql)
    parameters.extend(shared_parameters)
    return (" WHERE " + " AND ".join(clauses) if clauses else ""), parameters


_CURRENT_FIELDS = (
    "job_url", "city", "state", "country", "is_remote", "date_posted",
    "min_amount", "max_amount", "currency", "match_score", "match_reasons",
    "opportunity_score", "opportunity_reasons", "required_experience",
)


def jobs(
    status: str | None = None,
    limit: int = 10000,
    *,
    offset: int = 0,
    query: str | None = None,
    application_status: str | None = None,
    triage_status: str | None = None,
    role_family: str | None = None,
    minimum_action_priority: int | None = None,
    sort: str = "newest",
    filters: dict[str, Any] | None = None,
    include_description: bool = True,
    job_id: str | None = None,
) -> list[dict[str, Any]]:
    where_sql, parameters = _job_filters(
        status, query, application_status, triage_status,
        role_family, minimum_action_priority, filters,
    )
    order_sql = {
        "newest": "s.first_seen_at DESC, s.rowid DESC",
        "score": (
            "CAST(COALESCE(m.opportunity_score, json_extract(s.notification_payload, "
            "'$.opportunity_score'), m.match_score, "
            "json_extract(s.notification_payload, '$.match_score')) AS REAL) "
            "DESC, s.first_seen_at DESC"
        ),
        "company": (
            "LOWER(COALESCE(json_extract(s.notification_payload, '$.company'), "
            "s.company, '')), s.first_seen_at DESC"
        ),
    }.get(sort)
    if order_sql is None:
        raise ValueError("sort must be newest, score, or company")
    from_sql = "seen_jobs s"
    market_key = "s.job_id"
    identity_sql = "s.title,s.company,s.site,s.first_seen_at"
    payload_sql = "s.notification_payload"
    if job_id is not None:
        from_sql = """(SELECT job_id FROM seen_jobs WHERE job_id=?
                       UNION SELECT job_id FROM market_jobs WHERE job_id=?) j
                      LEFT JOIN seen_jobs s ON s.job_id=j.job_id"""
        market_key = "j.job_id"
        identity_sql = ",".join(
            f"COALESCE(s.{field},m.{field})"
            for field in ("title", "company", "site", "first_seen_at")
        )
        parameters = [job_id, job_id, *parameters]
        payload_sql = "COALESCE(s.notification_payload,m.raw_payload)"
    valid_payload = f"CASE WHEN json_valid({payload_sql}) THEN {payload_sql} END"
    description_sql = (
        "COALESCE(NULLIF(m.description,''),NULLIF(s.description,''),"
        f"json_extract({valid_payload},'$.description'))"
    )
    presence_sql = (
        f"COALESCE(trim({description_sql},char(9)||char(10)||char(11)||"
        "char(12)||char(13)||' ') != '',0)"
    )
    if not include_description:
        payload_sql = f"json_remove({valid_payload},'$.description')"
    current_sql = ",".join(f"'{field}',m.{field}" for field in _CURRENT_FIELDS)
    connection = _connection()
    try:
        rows = connection.execute(
            f"""
            SELECT COALESCE(s.job_id,m.job_id), {identity_sql},
                   {payload_sql}, s.notified_at, s.expired_at,
                   COALESCE(s.is_active,1), a.applied_at, a.status AS application_status,
                   a.last_contact, f.label AS feedback_label, a.notes,
                   a.next_follow_up_at, a.interview_at, a.resume_version,
                   a.cover_letter_version, a.description_snapshot,
                   m.action_priority,m.action_reasons,m.role_family,
                   t.decision AS triage_status,t.reason AS triage_reason,
                   a.channel,a.rejection_reason,a.packet_id,
                   {description_sql if include_description else 'NULL'},
                   {presence_sql},
                   json_object({current_sql}), r.last_reply_at
            FROM {from_sql}
            LEFT JOIN market_jobs m ON m.job_id = {market_key}
            LEFT JOIN applications a ON a.job_id = COALESCE(s.job_id,m.job_id)
            LEFT JOIN job_feedback f ON f.job_id = COALESCE(s.job_id,m.job_id)
            LEFT JOIN job_triage t ON t.job_id = COALESCE(s.job_id,m.job_id)
            LEFT JOIN (SELECT job_id, MAX(occurred_at) AS last_reply_at
                       FROM application_events WHERE event_type = 'replied'
                       GROUP BY job_id) r ON r.job_id = a.job_id
            {where_sql}
            ORDER BY {order_sql}
            LIMIT ? OFFSET ?
            """,
            (*parameters, max(1, min(limit, 10000)), max(0, offset)),
        ).fetchall()
    finally:
        connection.close()

    result: list[dict[str, Any]] = []
    for row in rows:
        try:
            payload = json.loads(row[5] or "{}")
        except (TypeError, json.JSONDecodeError):
            payload = {}
        # The payload is what the first alert said; the columns are judged again later.
        current = json.loads(row[29])
        payload |= {key: value for key, value in current.items() if value is not None}
        if current["is_remote"] is not None:
            payload["is_remote"] = bool(current["is_remote"])
        if row[8] == 0:
            current_status = "inactive"
        elif row[10]:
            current_status = str(row[10])
        elif row[7]:
            current_status = "expired"
        elif row[6]:
            current_status = "notified"
        else:
            current_status = "pending"
        item = {
            "job_id": row[0],
            "title": payload.get("title") or row[1],
            "company": payload.get("company") or row[2],
            "site": row[3],
            "first_seen_at": row[4],
            "notified_at": row[6],
            "expired_at": row[7],
            "is_active": bool(row[8]),
            "status": current_status,
            "application_status": row[10],
            "applied_at": row[9],
            "last_contact": row[11],
            "last_reply_at": row[30],
            "feedback_label": row[12],
            "notes": row[13],
            "next_follow_up_at": row[14],
            "interview_at": row[15],
            "resume_version": row[16],
            "cover_letter_version": row[17],
            "description_snapshot": row[18],
            "action_priority": row[19],
            "action_reasons": row[20],
            "role_family": row[21],
            "triage_status": row[22] or "unreviewed",
            "triage_reason": row[23],
            "channel": row[24],
            "rejection_reason": row[25],
            "packet_id": row[26],
            "job_url": payload.get("job_url"),
            "city": payload.get("city"),
            "state": payload.get("state"),
            "is_remote": payload.get("is_remote"),
            "match_score": payload.get("match_score"),
            "match_reasons": payload.get("match_reasons"),
            "opportunity_score": payload.get("opportunity_score"),
            "opportunity_reasons": payload.get("opportunity_reasons"),
            "date_posted": payload.get("date_posted"),
            "required_experience": payload.get("required_experience"),
            "has_description": bool(row[28]),
            "country": payload.get("country"),
            "min_amount": payload.get("min_amount"),
            "max_amount": payload.get("max_amount"),
            "currency": payload.get("currency"),
        }
        if include_description:
            item["description"] = row[27] or payload.get("description")
        result.append(item)
    return result


def jobs_page(
    *,
    status: str | None = None,
    limit: int = 100,
    offset: int = 0,
    query: str | None = None,
    application_status: str | None = None,
    triage_status: str | None = None,
    role_family: str | None = None,
    minimum_action_priority: int | None = None,
    sort: str = "newest",
    filters: dict[str, Any] | None = None,
) -> dict[str, Any]:
    page_limit = max(1, min(limit, 250))
    page_offset = max(0, offset)
    where_sql, parameters = _job_filters(
        status, query, application_status, triage_status,
        role_family, minimum_action_priority, filters,
    )
    connection = _connection()
    try:
        total = int(
            connection.execute(
                f"""
                SELECT COUNT(*)
                FROM seen_jobs s
                LEFT JOIN applications a ON a.job_id = s.job_id
                LEFT JOIN market_jobs m ON m.job_id = s.job_id
                LEFT JOIN job_triage t ON t.job_id = s.job_id
                {where_sql}
                """,
                parameters,
            ).fetchone()[0]
        )
    finally:
        connection.close()
    return {
        "items": jobs(
            status,
            page_limit,
            offset=page_offset,
            query=query,
            application_status=application_status,
            triage_status=triage_status,
            role_family=role_family,
            minimum_action_priority=minimum_action_priority,
            sort=sort,
            filters=filters,
            include_description=False,
        ),
        "total": total,
        "limit": page_limit,
        "offset": page_offset,
    }


def job_detail(job_id: str) -> dict[str, Any] | None:
    items = jobs(limit=1, job_id=job_id)
    if not items:
        return None
    item = items[0]
    market._add_skills(items)
    connection = _connection()
    try:
        packet = connection.execute(
            "SELECT packet_id FROM application_packets WHERE job_id=?", (job_id,)
        ).fetchone()
    finally:
        connection.close()
    if packet:
        item["packet_id"] = packet[0]
    return item


def unfinished(limit: int = 3) -> dict[str, Any]:
    """Return the newest jobs saved or prepared but never recorded as applied."""
    connection = _connection()
    try:
        rows = connection.execute(
            """
            SELECT m.job_id, m.title, m.company, m.job_url, t.decision,
                   p.packet_id, COUNT(*) OVER ()
            FROM market_jobs m
            JOIN seen_jobs s ON s.job_id = m.job_id AND s.is_active = 1
            LEFT JOIN job_triage t ON t.job_id = m.job_id
            LEFT JOIN application_packets p ON p.job_id = m.job_id
            LEFT JOIN applications a ON a.job_id = m.job_id
            WHERE a.job_id IS NULL
              AND (t.decision IN ('save', 'apply', 'network_first')
                   OR (t.job_id IS NULL AND p.status IN ('draft', 'approved')))
            ORDER BY COALESCE(t.updated_at, p.updated_at) DESC, m.job_id
            LIMIT ?
            """,
            (max(1, min(limit, 50)),),
        ).fetchall()
    finally:
        connection.close()
    columns = ("job_id", "title", "company", "job_url", "decision", "packet_id")
    return {
        "items": [
            {**dict(zip(columns, row)),
             "title": application_packets.clean_title(row[1], row[2]) or row[1]}
            for row in rows
        ],
        "total": rows[0][-1] if rows else 0,
    }


def sources() -> list[dict[str, Any]]:
    """Return the latest recorded state of every job source."""
    connection = _connection()
    try:
        return _rows_as_dicts(
            connection.execute(
                """
                SELECT provider, last_status, last_result_count, updated_at,
                       blocked_until, consecutive_failures, consecutive_empty_runs
                FROM provider_state ORDER BY updated_at DESC
                """
            )
        )
    finally:
        connection.close()


def runs(limit: int = 50) -> list[dict[str, Any]]:
    connection = _connection()
    try:
        cursor = connection.execute(
            """
            SELECT run_id, started_at, completed_at, duration_seconds, mode,
                   provider_status, scraped_count, matched_count, new_count,
                   pending_count, queued_count, deferred_count, sent_count,
                   status, error
            FROM scrape_runs ORDER BY run_id DESC LIMIT ?
            """,
            (max(1, min(limit, 10000)),),
        )
        return _rows_as_dicts(cursor)
    finally:
        connection.close()


def trigger_history(limit: int = 50) -> list[dict[str, Any]]:
    connection = _connection()
    try:
        cursor = connection.execute(
            """
            SELECT trigger_id, requested_at, started_at, completed_at,
                   status, run_id, error
            FROM web_trigger_history
            ORDER BY trigger_id DESC LIMIT ?
            """,
            (max(1, min(limit, 10000)),),
        )
        return _rows_as_dicts(cursor)
    finally:
        connection.close()


def _update_trigger(
    trigger_id: int,
    status: str,
    *,
    started_at: str | None = None,
    completed_at: str | None = None,
    run_id: int | None = None,
    error: str | None = None,
) -> None:
    connection = _connection()
    try:
        with connection:
            connection.execute(
                """
                UPDATE web_trigger_history
                SET status = ?, started_at = COALESCE(?, started_at),
                    completed_at = COALESCE(?, completed_at),
                    run_id = COALESCE(?, run_id), error = ?
                WHERE trigger_id = ?
                """,
                (
                    status,
                    started_at,
                    completed_at,
                    run_id,
                    error,
                    trigger_id,
                ),
            )
    finally:
        connection.close()


def _run_trigger(trigger_id: int) -> None:
    _update_trigger(trigger_id, "running", started_at=_now())
    try:
        result = main.run(mode="manual_ui") or {}
        _update_trigger(
            trigger_id,
            "completed",
            completed_at=_now(),
            run_id=result.get("run_id"),
        )
    except Exception as exc:  # UI must record failures and remain available.
        _update_trigger(
            trigger_id,
            "failed",
            completed_at=_now(),
            error=f"{type(exc).__name__}: {exc}"[:500],
        )
        logging.exception("ui_trigger=failed trigger_id=%d", trigger_id)


def queue_trigger(executor: ThreadPoolExecutor) -> int:
    connection = _connection()
    try:
        with connection:
            cursor = connection.execute(
                """
                INSERT INTO web_trigger_history (requested_at, status)
                VALUES (?, 'queued')
                """,
                (_now(),),
            )
            if cursor.lastrowid is None:
                raise sqlite3.DatabaseError("trigger insert returned no id")
            trigger_id = int(cursor.lastrowid)
    finally:
        connection.close()
    executor.submit(_run_trigger, trigger_id)
    return trigger_id


class JobRadarServer(ThreadingHTTPServer):
    daemon_threads = True
    # A view asks several things at once; the default of 5 drops some on a busy computer.
    request_queue_size = 64

    def __init__(self, address: tuple[str, int]):
        self.trigger_executor = ThreadPoolExecutor(max_workers=1)
        self.document_executor = ThreadPoolExecutor(max_workers=1)
        self.last_trigger_at = 0.0
        super().__init__(address, RequestHandler)
        # Compute after binding so ephemeral ports resolve to the real value.
        self.allowed_hosts = _loopback_host_allowlist(
            str(self.server_address[0]), int(self.server_address[1])
        )
        for document_id in document_library.pending_document_ids():
            self.document_executor.submit(
                document_library.process_document, document_id
            )
        for import_id in job_import.pending_import_ids():
            self.document_executor.submit(job_import.process_import, import_id)

    def server_close(self) -> None:
        self.trigger_executor.shutdown(wait=False, cancel_futures=True)
        self.document_executor.shutdown(wait=False, cancel_futures=True)
        super().server_close()


class RequestHandler(BaseHTTPRequestHandler):
    server: JobRadarServer

    def log_message(self, format: str, *args: Any) -> None:
        logging.info("ui %s", format % args)

    def _json(self, payload: Any, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _download(self, filename: str, body: bytes, content_type: str) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header(
            "Content-Disposition", f'attachment; filename="{filename}"'
        )
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _error(self, message: str, status: int = HTTPStatus.BAD_REQUEST) -> None:
        self._json({"error": message}, status)

    def _authorized(self) -> bool:
        configured = os.environ.get("JOB_RADAR_UI_TOKEN", "").strip()
        if not configured:
            return True
        supplied = self.headers.get("Authorization", "")
        return hmac.compare_digest(supplied, f"Bearer {configured}")

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True
        return urlsplit(origin).netloc == self.headers.get("Host", "")

    def _known_host(self) -> bool:
        # DNS-rebinding guard: on loopback binds the presented Host must
        # itself be a loopback name; rebinding pages cannot produce one.
        allowed_hosts = getattr(self.server, "allowed_hosts", None)
        host = self.headers.get("Host", "").lower()
        return allowed_hosts is None or host in allowed_hosts

    def _guard(self, *, mutating: bool = False) -> bool:
        if not self._known_host():
            self._error("unknown host rejected", HTTPStatus.FORBIDDEN)
            return False
        if not self._authorized():
            self._error("authentication required", HTTPStatus.UNAUTHORIZED)
            return False
        if mutating and not self._same_origin():
            self._error("cross-origin request rejected", HTTPStatus.FORBIDDEN)
            return False
        return True

    def _body(self, limit: int = 10000) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", 0))
        if length > limit:
            raise ValueError("request body is too large")
        raw = self.rfile.read(length) if length else b"{}"
        value = json.loads(raw.decode("utf-8"))
        if not isinstance(value, dict):
            raise ValueError("request body must be a JSON object")
        return value

    def _uploaded_document(self, flag: str = "use_as_cv") -> tuple[str, bytes, bool]:
        content_type = self.headers.get("Content-Type", "")
        if not content_type.lower().startswith("multipart/form-data;"):
            raise ValueError("document upload must use multipart/form-data")
        length = int(self.headers.get("Content-Length", 0))
        maximum = document_library.MAX_UPLOAD_BYTES + 1024 * 1024
        if length <= 0 or length > maximum:
            raise ValueError("document exceeds the 25 MiB upload limit")
        raw = self.rfile.read(length)
        message = BytesParser(policy=policy.default).parsebytes(
            (
                f"Content-Type: {content_type}\r\n"
                "MIME-Version: 1.0\r\n\r\n"
            ).encode("utf-8")
            + raw
        )
        fields = [
            (part.get_param("name", header="content-disposition"), part)
            for part in message.iter_parts()
            if part.get_content_disposition() == "form-data"
        ]
        uploads = [
            part for name, part in fields if name == "document" and part.get_filename()
        ]
        if len(uploads) != 1:
            raise ValueError("provide exactly one document upload")
        filename = str(uploads[0].get_filename())
        content = uploads[0].get_payload(decode=True)
        if not isinstance(content, bytes):
            raise ValueError("could not read uploaded document")
        choices = [
            (part.get_payload(decode=True) or b"").strip()
            for name, part in fields
            if name == flag
        ]
        if any(choice not in {b"true", b"false"} for choice in choices):
            raise ValueError(f"{flag} must be true or false")
        return filename, content, b"true" in choices

    def _create_job_import(self) -> dict[str, Any]:
        content_type = self.headers.get("Content-Type", "").lower()
        if content_type.startswith("multipart/form-data;"):
            filename, content, prepare = self._uploaded_document("prepare")
            return job_import.create_file_import(filename, content, prepare=prepare)
        # JSON escapes can spell one character with twelve bytes.
        body = self._body(job_import.MAX_TEXT_CHARS * 12 + 10000)
        text, prepare = body.get("text"), body.get("prepare", False)
        if not isinstance(text, str):
            raise ValueError("provide a document upload or text")
        if not isinstance(prepare, bool):
            raise ValueError("prepare must be true or false")
        return job_import.create_text_import(text, prepare=prepare)

    def _import_error(self, exc: ValueError, status: int) -> None:
        missing = str(exc) == "import not found"
        self._error(str(exc), HTTPStatus.NOT_FOUND if missing else status)

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path == "/":
            self._static("index.html")
            return
        try:
            if parsed.path == "/api/summary":
                if not self._guard():
                    return
                self._json(summary())
            elif parsed.path == "/api/jobs":
                if not self._guard():
                    return
                query = parse_qs(parsed.query)
                self._json(jobs_page(
                    status=query.get("status", [None])[0],
                    limit=int(query.get("limit", [100])[0]),
                    offset=int(query.get("offset", [0])[0]),
                    query=query.get("q", [None])[0],
                    application_status=query.get("application_status", [None])[0],
                    triage_status=query.get("triage_status", [None])[0],
                    role_family=query.get("role_family", [None])[0],
                    minimum_action_priority=(
                        int(query["minimum_action_priority"][0])
                        if "minimum_action_priority" in query else None
                    ),
                    sort=query.get("sort", ["newest"])[0],
                    filters=job_filters.from_query(query),
                ))
            elif parsed.path == "/api/today":
                if not self._guard():
                    return
                query = parse_qs(parsed.query)
                limit = int(query.get("limit", [8])[0])
                newest = query.get("sort", ["priority"])[0] == "newest"
                page = market.today_page(
                    limit,
                    company_limit=5 if newest else 2,
                    newest_first=newest,
                    filters=job_filters.from_query(query),
                    include_description=False,
                )
                if query.get("top") == ["1"]:
                    top = market.daily_top()
                    first = {job["job_id"] for job in top["items"]}
                    page["top"] = top["picked"]
                    page["items"] = [
                        *({**job, "top": True} for job in top["items"]),
                        *(job for job in page["items"] if job["job_id"] not in first),
                    ]
                self._json(page)
            elif parsed.path == "/api/inbox-count":
                if not self._guard():
                    return
                self._json({"total": market.inbox_count()})
            elif parsed.path == "/api/filter-options":
                if not self._guard():
                    return
                self._json(market.filter_options())
            elif parsed.path == "/api/automations":
                if not self._guard():
                    return
                self._json({"items": automations.list_automations()})
            elif parsed.path == "/api/auto-apply":
                if not self._guard():
                    return
                from .. import auto_apply

                config = main.load_config()
                self._json(
                    auto_apply.overview(config) | {"flow": auto_apply.flow(config)}
                )
            elif parsed.path == "/api/job-alerts":
                if not self._guard():
                    return
                self._json(
                    job_alerts.state() | {"email_configured": emailer.configured()}
                )
            elif parsed.path == "/api/unfinished":
                if not self._guard():
                    return
                query = parse_qs(parsed.query)
                self._json(unfinished(int(query.get("limit", [3])[0])))
            elif parsed.path == "/api/sources":
                if not self._guard():
                    return
                self._json(sources())
            elif parsed.path == "/api/market/summary":
                if not self._guard():
                    return
                query = parse_qs(parsed.query)
                self._json(market.summary(
                    int(query.get("window", [30])[0]),
                    query.get("role_family", [None])[0],
                ))
            elif parsed.path == "/api/market/skills":
                if not self._guard():
                    return
                query = parse_qs(parsed.query)
                self._json(market.skills(
                    int(query.get("window", [30])[0]),
                    query.get("role_family", [None])[0],
                ))
            elif parsed.path == "/api/applications/funnel":
                if not self._guard():
                    return
                self._json(funnel.metrics())
            elif parsed.path == "/api/runs":
                if not self._guard():
                    return
                self._json(runs())
            elif parsed.path == "/api/triggers":
                if not self._guard():
                    return
                self._json(trigger_history())
            elif parsed.path == "/api/metrics":
                if not self._guard():
                    return
                self._json({**dedupe.metrics(), **funnel.metrics()})
            elif parsed.path == "/api/documents":
                if not self._guard():
                    return
                self._json(document_library.list_documents())
            elif parsed.path == "/api/job-imports":
                if not self._guard():
                    return
                self._json({"items": job_import.list_imports()})
            elif parsed.path == "/api/profile":
                if not self._guard():
                    return
                self._json(cv_profile())
            elif (
                parsed.path.startswith("/api/application-packets/")
                and parsed.path.endswith("/resume")
            ):
                if not self._guard():
                    return
                packet_id = unquote(parsed.path.split("/")[3])
                name, content = _packet_resume(packet_id)
                self._download(name, content, "application/pdf")
            elif parsed.path.startswith("/api/application-packets/"):
                if not self._guard():
                    return
                packet_id = unquote(parsed.path.rsplit("/", 1)[-1])
                self._json(application_packets.get_packet(packet_id))
            elif parsed.path.startswith("/api/jobs/") and parsed.path.endswith(
                "/outreach"
            ):
                if not self._guard():
                    return
                self._json(
                    outreach.draft(
                        unquote(parsed.path.split("/")[3]),
                        resume_profile.saved_skills(
                            main.load_config()["resume"]["cache_path"]
                        ),
                    )
                )
            elif parsed.path == "/health":
                health = _health()
                self._json(
                    health,
                    HTTPStatus.OK if health["ok"] else HTTPStatus.SERVICE_UNAVAILABLE,
                )
            elif parsed.path.startswith("/api/jobs/") and len(
                parsed.path.strip("/").split("/")
            ) == 3:
                if not self._guard():
                    return
                item = job_detail(unquote(parsed.path.rsplit("/", 1)[-1]))
                if item is None:
                    self._error("job not found", HTTPStatus.NOT_FOUND)
                else:
                    self._json(item)
            else:
                self._error("not found", HTTPStatus.NOT_FOUND)
        except (ValueError, sqlite3.Error) as exc:
            self._error(str(exc), HTTPStatus.BAD_REQUEST)

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if path == "/api/job-alerts":
            if not self._guard(mutating=True):
                return
            try:
                body = self._body()
                if set(body) != {"channel", "on"}:
                    raise ValueError("provide channel and on")
                job_alerts.turn(body["channel"], body["on"])
                try:
                    _audit("job_alerts_turned", None, body)
                except sqlite3.Error as exc:
                    # The switch is committed already: do not report a failure.
                    logging.warning("job_alerts_audit=skipped error=%s", exc)
                self._json(
                    job_alerts.state() | {"email_configured": emailer.configured()}
                )
            except (ValueError, sqlite3.Error) as exc:
                logging.warning("job_alerts_save=refused reason=%s", exc)
                self._error(
                    str(exc),
                    HTTPStatus.BAD_REQUEST if isinstance(exc, ValueError)
                    else HTTPStatus.SERVICE_UNAVAILABLE,
                )
            return
        if path in {"/api/auto-apply", "/api/auto-apply/answers"}:
            if not self._guard(mutating=True):
                return
            try:
                body = self._body()
                if path.endswith("/answers"):
                    if set(body) != {"question_id", "value"} or not isinstance(
                        body["question_id"], str
                    ) or not body["question_id"].strip():
                        raise ValueError("provide question_id and value")
                    value = body["value"]
                    if not (
                        isinstance(value, (str, bool))
                        or isinstance(value, list)
                        and all(isinstance(item, str) for item in value)
                    ):
                        raise ValueError("value must be text, a list of text, or boolean")
                    from .. import auto_apply

                    auto_apply.save_answer(
                        main.load_config(), body["question_id"], value
                    )
                    try:
                        _audit("auto_apply_answer_saved", None, {
                            "question_id": body["question_id"],
                        })
                    except sqlite3.Error as exc:
                        # The answer is in its file already: do not report a failure.
                        logging.warning("answer_audit=skipped error=%s", exc)
                else:
                    if set(body) != {"on"} or not isinstance(body["on"], bool):
                        raise ValueError("on must be true or false")
                    from .. import auto_apply

                    auto_apply.turn(main.load_config(), body["on"])
                    _audit("auto_apply_turned", None, {"on": body["on"]})
                self._json({"ok": True})
            except (ValueError, sqlite3.Error) as exc:
                logging.warning("auto_apply_save=refused reason=%s", exc)
                self._error(str(exc), HTTPStatus.BAD_REQUEST)
            return
        if path in {"/api/automations", "/api/automations/preview"}:
            if not self._guard(mutating=True):
                return
            try:
                body = self._body()
                if path.endswith("/preview"):
                    if set(body) != {"filters"}:
                        raise ValueError("provide filters")
                    result = automations.preview(body["filters"])
                    self._json(result)
                else:
                    result = automations.create(body)
                    _audit("automation_created", None, {
                        "automation_id": result["automation_id"],
                    })
                    self._json(result, HTTPStatus.CREATED)
            except (ValueError, sqlite3.Error) as exc:
                self._error(str(exc), HTTPStatus.BAD_REQUEST)
            return
        if path == "/api/documents":
            if not self._guard(mutating=True):
                return
            try:
                filename, content, use_as_cv = self._uploaded_document()
                document = document_library.create_document(
                    filename, content, use_as_cv=use_as_cv
                )
                self.server.document_executor.submit(
                    document_library.process_document,
                    document["document_id"],
                )
                _audit(
                    "document_uploaded",
                    None,
                    {
                        "document_id": document["document_id"],
                        "original_name": document["original_name"],
                        "size_bytes": document["size_bytes"],
                        "use_as_cv": use_as_cv,
                    },
                )
                self._json(document, HTTPStatus.ACCEPTED)
            except (ValueError, sqlite3.Error) as exc:
                self._error(str(exc))
            return

        parts = [unquote(value) for value in path.strip("/").split("/")]
        if path == "/api/job-imports" or (
            len(parts) == 4
            and parts[:2] == ["api", "job-imports"]
            and parts[3] == "retry"
        ):
            if not self._guard(mutating=True):
                return
            retried = len(parts) == 4
            try:
                item = (
                    job_import.retry_import(parts[2])
                    if retried else self._create_job_import()
                )
            except ValueError as exc:
                self._import_error(
                    exc, HTTPStatus.CONFLICT if retried else HTTPStatus.BAD_REQUEST
                )
                return
            except sqlite3.Error as exc:
                self._error(str(exc))
                return
            self.server.document_executor.submit(
                job_import.process_import, item["import_id"]
            )
            _audit(
                "job_import_retried" if retried else "job_import_created",
                None,
                {"import_id": item["import_id"]},
            )
            self._json(item, HTTPStatus.ACCEPTED)
            return
        if (
            len(parts) == 4
            and parts[:2] == ["api", "documents"]
            and parts[3] == "retry"
        ):
            if not self._guard(mutating=True):
                return
            try:
                document = document_library.retry_document(parts[2])
            except ValueError as exc:
                missing = "not found" in str(exc)
                self._error(
                    str(exc),
                    HTTPStatus.NOT_FOUND if missing else HTTPStatus.CONFLICT,
                )
                return
            except sqlite3.Error as exc:
                self._error(str(exc))
                return
            self.server.document_executor.submit(
                document_library.process_document, parts[2]
            )
            _audit("document_retried", None, {"document_id": parts[2]})
            self._json(document, HTTPStatus.ACCEPTED)
            return
        if (
            len(parts) == 4
            and parts[:2] == ["api", "application-packets"]
            and parts[3] == "approve"
        ):
            if not self._guard(mutating=True):
                return
            try:
                packet = application_packets.approve_packet(parts[2])
                _audit("application_packet_approved", packet["job_id"], {"packet_id": packet["packet_id"]})
                self._json(packet, HTTPStatus.ACCEPTED)
            except (ValueError, sqlite3.Error) as exc:
                self._error(str(exc))
            return
        if (
            len(parts) == 4
            and parts[:2] == ["api", "jobs"]
            and parts[3] == "application-packet"
        ):
            if not self._guard(mutating=True):
                return
            try:
                config = main.load_config()
                packet = application_packets.create_packet(
                    parts[2], document_library.resume_paths(config["resume"]),
                    resume_version=str((self._body()).get("resume_version") or "") or None,
                    tailoring=config.get("resume_tailoring") or {},
                )
                _audit("application_packet_created", packet["job_id"], {"packet_id": packet["packet_id"]})
                self._json(packet, HTTPStatus.CREATED)
            except (ValueError, RuntimeError, sqlite3.Error) as exc:
                self._error(str(exc))
            return
        if (
            len(parts) == 4
            and parts[:2] == ["api", "jobs"]
            and parts[3] == "submitted"
        ):
            if not self._guard(mutating=True):
                return
            try:
                result = application_packets.mark_manually_submitted(
                    parts[2], channel=str(self._body().get("channel", "cold"))
                )
                _audit("application_manually_submitted", result["job_id"], result)
                self._json(result, HTTPStatus.CREATED)
            except (ValueError, sqlite3.Error) as exc:
                self._error(str(exc))
            return
        if len(parts) == 4 and parts[:2] == ["api", "documents"] and parts[3] == "keywords":
            if not self._guard(mutating=True):
                return
            try:
                body = self._body()
                enabled = body.get("enabled", True)
                if not isinstance(enabled, bool):
                    raise ValueError("enabled must be true or false")
                keyword = document_library.add_keyword(
                    parts[2], str(body.get("keyword", "")), enabled=enabled
                )
                _audit(
                    "document_keyword_added",
                    None,
                    {"document_id": parts[2], "keyword_id": keyword["keyword_id"]},
                )
                self._json(keyword, HTTPStatus.CREATED)
            except (ValueError, sqlite3.Error) as exc:
                self._error(str(exc))
            return

        if path != "/api/triggers":
            self._error("not found", HTTPStatus.NOT_FOUND)
            return
        if not self._guard(mutating=True):
            return
        if time.monotonic() - self.server.last_trigger_at < 30:
            self._error("trigger rate limited", HTTPStatus.TOO_MANY_REQUESTS)
            return
        try:
            trigger_id = queue_trigger(self.server.trigger_executor)
            self.server.last_trigger_at = time.monotonic()
            self._json(
                {"trigger_id": trigger_id, "status": "queued"},
                HTTPStatus.ACCEPTED,
            )
        except sqlite3.Error as exc:
            self._error(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_PATCH(self) -> None:
        path = urlsplit(self.path).path
        parts = [unquote(value) for value in path.strip("/").split("/")]
        if len(parts) == 3 and parts[:2] == ["api", "automations"]:
            if not self._guard(mutating=True):
                return
            try:
                result = automations.update(parts[2], self._body())
                _audit("automation_updated", None, {"automation_id": parts[2]})
                self._json(result)
            except (ValueError, sqlite3.Error) as exc:
                self._error(
                    str(exc),
                    HTTPStatus.NOT_FOUND if "not found" in str(exc)
                    else HTTPStatus.BAD_REQUEST,
                )
            return
        if (
            len(parts) == 3
            and parts[:2] == ["api", "application-packets"]
        ):
            if not self._guard(mutating=True):
                return
            try:
                packet = application_packets.update_packet(parts[2], self._body())
                _audit("application_packet_updated", packet["job_id"], {"packet_id": packet["packet_id"]})
                self._json(packet)
            except (ValueError, sqlite3.Error) as exc:
                self._error(str(exc))
            return
        if (
            len(parts) == 4
            and parts[:2] == ["api", "jobs"]
            and parts[3] == "triage"
        ):
            if not self._guard(mutating=True):
                return
            try:
                body = self._body()
                result = market.set_triage(
                    parts[2], str(body.get("decision", "")),
                    reason=body.get("reason"), notes=str(body.get("notes", "")),
                )
                if result["decision"] == "apply":
                    config = main.load_config()
                    result["application_packet"] = application_packets.create_packet(
                        result["job_id"],
                        document_library.resume_paths(config["resume"]),
                        tailoring=config.get("resume_tailoring") or {},
                    )
                _audit("job_triaged", result["job_id"], body)
                self._json(result)
            except (ValueError, RuntimeError, sqlite3.Error) as exc:
                self._error(str(exc))
            return
        if len(parts) == 3 and parts[:2] == ["api", "job-imports"]:
            if not self._guard(mutating=True):
                return
            try:
                item = job_import.update_import(parts[2], self._body())
                _audit("job_import_updated", item["job_id"], {"import_id": parts[2]})
                self._json(item)
            except ValueError as exc:
                self._import_error(exc, HTTPStatus.BAD_REQUEST)
            except sqlite3.Error as exc:
                self._error(str(exc))
            return
        if len(parts) == 3 and parts[:2] == ["api", "documents"]:
            if not self._guard(mutating=True):
                return
            try:
                body = self._body()
                field = "use_as_cv" if "use_as_cv" in body else "use_for_scraping"
                enabled = body.get(field)
                if not isinstance(enabled, bool):
                    raise ValueError(f"{field} must be true or false")
                update = (
                    document_library.set_document_cv
                    if field == "use_as_cv"
                    else document_library.set_document_enabled
                )
                document = update(parts[2], enabled)
                _audit(
                    "document_updated", None, {"document_id": parts[2], field: enabled}
                )
                self._json(document)
            except (ValueError, sqlite3.Error) as exc:
                self._error(str(exc))
            return
        if (
            len(parts) == 5
            and parts[:2] == ["api", "documents"]
            and parts[3] == "keywords"
        ):
            if not self._guard(mutating=True):
                return
            try:
                body = self._body()
                enabled = body.get("enabled")
                if enabled is not None and not isinstance(enabled, bool):
                    raise ValueError("enabled must be true or false")
                keyword = document_library.update_keyword(
                    parts[2],
                    int(parts[4]),
                    keyword=(str(body["keyword"]) if "keyword" in body else None),
                    enabled=enabled,
                )
                _audit(
                    "document_keyword_updated",
                    None,
                    {"document_id": parts[2], "keyword_id": int(parts[4])},
                )
                self._json(keyword)
            except (ValueError, sqlite3.Error) as exc:
                self._error(str(exc))
            return

        prefix = "/api/jobs/"
        if not path.startswith(prefix):
            self._error("not found", HTTPStatus.NOT_FOUND)
            return
        if not self._guard(mutating=True):
            return
        job_id = unquote(path[len(prefix) :]).strip()
        try:
            body = self._body()
            response: dict[str, Any] = {"job_id": job_id}
            if "active" in body:
                if not isinstance(body["active"], bool):
                    raise ValueError("active must be true or false")
                response["job_id"] = dedupe.set_active(
                    job_id, body["active"]
                )
                response["active"] = body["active"]
            if "application_status" in body:
                status = str(body["application_status"]).strip().lower()
                if status == "applied":
                    change = application_tracker.mark_applied(job_id)
                else:
                    change = application_tracker.set_status(job_id, status)
                response["application_status"] = change.status
            if body.get("contacted") is True:
                application_tracker.mark_contacted(job_id)
                response["contacted"] = True
            if body.get("replied") is True:
                application_tracker.mark_contacted(job_id, replied=True)
                response["replied"] = True
            detail_keys = {
                "notes",
                "next_follow_up_at",
                "interview_at",
                "resume_version",
                "cover_letter_version",
                "channel",
                "rejection_reason",
            }
            details = {key: body[key] for key in detail_keys if key in body}
            if details:
                change = application_tracker.update_details(job_id, **details)
                response["application_status"] = change.status
            if len(response) == 1:
                raise ValueError("provide active, application_status, contacted, or replied")
            _audit("job_updated", job_id, body)
            self._json(response)
        except ValueError as exc:
            self._error(str(exc))
        except sqlite3.Error as exc:
            self._error(str(exc), HTTPStatus.INTERNAL_SERVER_ERROR)

    def do_DELETE(self) -> None:
        path = urlsplit(self.path).path
        parts = [unquote(value) for value in path.strip("/").split("/")]
        if not self._guard(mutating=True):
            return
        try:
            if len(parts) == 3 and parts[:2] == ["api", "automations"]:
                try:
                    automations.delete(parts[2])
                except ValueError as exc:
                    self._error(str(exc), HTTPStatus.NOT_FOUND)
                    return
                _audit("automation_deleted", None, {"automation_id": parts[2]})
                self._json({"automation_id": parts[2], "deleted": True})
                return
            if len(parts) == 3 and parts[:2] == ["api", "documents"]:
                document_library.delete_document(parts[2])
                _audit("document_deleted", None, {"document_id": parts[2]})
                self._json({"document_id": parts[2], "deleted": True})
                return
            if len(parts) == 3 and parts[:2] == ["api", "job-imports"]:
                try:
                    job_import.delete_import(parts[2])
                except ValueError as exc:
                    self._import_error(exc, HTTPStatus.BAD_REQUEST)
                    return
                _audit("job_import_deleted", None, {"import_id": parts[2]})
                self._json({"import_id": parts[2], "deleted": True})
                return
            if (
                len(parts) == 5
                and parts[:2] == ["api", "documents"]
                and parts[3] == "keywords"
            ):
                keyword_id = int(parts[4])
                document_library.delete_keyword(parts[2], keyword_id)
                _audit(
                    "document_keyword_deleted",
                    None,
                    {"document_id": parts[2], "keyword_id": keyword_id},
                )
                self._json({"keyword_id": keyword_id, "deleted": True})
                return
            self._error("not found", HTTPStatus.NOT_FOUND)
        except (ValueError, sqlite3.Error) as exc:
            self._error(str(exc))

    def _static(self, name: str) -> None:
        if name != "index.html":
            self._error("not found", HTTPStatus.NOT_FOUND)
            return
        body = (STATIC_DIR / name).read_bytes()
        etag = '"' + hashlib.sha256(body).hexdigest() + '"'
        validators = self.headers.get("If-None-Match", "").split(",")
        unchanged = any(value.strip().removeprefix("W/") in {etag, "*"}
                        for value in validators)
        self.send_response(HTTPStatus.NOT_MODIFIED if unchanged else HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("ETag", etag)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline' 'self'; script-src 'unsafe-inline' 'self'; connect-src 'self'; img-src 'self' data:")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if not unchanged:
            self.wfile.write(body)


def run_server(host: str = "127.0.0.1", port: int = 8765) -> None:
    environment.load_env_file()
    nonlocal_bind = host not in {"127.0.0.1", "localhost", "::1"}
    if nonlocal_bind:
        if os.environ.get("JOB_RADAR_ALLOW_NONLOCAL_UI") != "1":
            raise ValueError(
                "non-loopback UI binding requires JOB_RADAR_ALLOW_NONLOCAL_UI=1"
            )
        if not os.environ.get("JOB_RADAR_UI_TOKEN", "").strip():
            raise ValueError(
                "non-loopback UI binding requires JOB_RADAR_UI_TOKEN"
            )
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    server = JobRadarServer((host, port))
    logging.info("Job Radar UI listening at http://%s:%d", host, port)
    try:
        server.serve_forever()
    finally:
        server.server_close()


def main_cli() -> None:
    parser = argparse.ArgumentParser(description="Job Radar local web UI")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    run_server(args.host, args.port)


if __name__ == "__main__":
    main_cli()
