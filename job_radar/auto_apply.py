"""Durable asynchronous application queue and submission backend dispatch."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable
from urllib.parse import urlsplit

import pandas as pd
import requests

from . import (
    application_packets,
    application_tracker,
    dedupe,
    notifier,
    scrape_state,
    storage,
)

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = {"submitted", "needs_review", "failed", "cancelled"}
RETRYABLE_STATUSES = {"queued", "retry"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _connect() -> sqlite3.Connection:
    return storage.connect(dedupe.DATABASE_PATH)


@dataclass(frozen=True)
class SubmissionResult:
    status: str
    message: str = ""
    external_id: str | None = None
    screenshot_path: str | None = None
    trace_path: str | None = None
    error_ref: str | None = None


def _safe_error(message: str) -> tuple[str, str]:
    """Return a bounded redacted message and opaque reference for an error."""
    redacted = scrape_state.redact_secrets(str(message)) or "application failure"
    redacted = re.sub(
        r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b",
        "[redacted-email]",
        redacted,
        flags=re.IGNORECASE,
    )
    redacted = re.sub(r"(?<!\d)(?:\+?\d[\d ()-]{7,}\d)(?!\d)", "[redacted-phone]", redacted)
    redacted = re.sub(r"(https?://[^\s?]+)\?[^\s]+", r"\1?[redacted-query]", redacted)
    redacted = redacted[:1000]
    reference = "app-" + hashlib.sha256(redacted.encode()).hexdigest()[:16]
    return redacted, reference


def _failure_result(status: str, message: str, **kwargs: Any) -> SubmissionResult:
    safe_message, error_ref = _safe_error(message)
    return SubmissionResult(status, safe_message, error_ref=error_ref, **kwargs)


def form_filler_supports(url: Any, settings: dict[str, Any]) -> bool:
    """Whether the browser worker may fill in the form behind this link."""
    allowed = {
        str(value).strip().lower()
        for value in (settings.get("playwright") or {}).get(
            "allowed_hosts", ["boards.greenhouse.io", "job-boards.greenhouse.io"]
        )
    }
    parsed = urlsplit(str(url or "").strip())
    return parsed.scheme == "https" and (parsed.hostname or "").lower() in allowed


def submission_may_have_started(job_id: str) -> bool:
    """Whether an unfinished attempt may already have reached the employer."""
    connection = _connect()
    try:
        # Rows finished by older versions lost the fence but kept the message.
        return bool(
            connection.execute(
                """SELECT 1 FROM application_queue
                   WHERE job_id = ? AND submission_started_at IS NOT NULL
                   UNION ALL
                   SELECT 1 FROM application_attempts
                   WHERE job_id = ? AND status = 'needs_review'
                     AND (message LIKE 'browser %' OR message LIKE '%submission%')""",
                (job_id, job_id),
            ).fetchone()
        )
    finally:
        connection.close()


def queue_job(
    job_id_or_prefix: str,
    *,
    source: str = "manual",
    priority: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Queue a stored job once; terminal queue rows remain idempotent."""
    job_id = dedupe.resolve_job_id(job_id_or_prefix)
    current = (now or _now()).isoformat()
    connection = _connect()
    try:
        row = connection.execute(
            "SELECT notification_payload FROM seen_jobs WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        if not row:
            raise ValueError(f"unknown job id: {job_id_or_prefix}")
        try:
            payload = json.loads(row[0] or "{}")
        except (TypeError, json.JSONDecodeError):
            payload = {}
        effective_priority = int(
            priority
            if priority is not None
            else payload.get("opportunity_score") or payload.get("match_score") or 0
        )
        with connection:
            connection.execute(
                """
                INSERT INTO application_queue
                    (job_id, status, priority, source, attempts, available_at,
                     created_at, updated_at)
                VALUES (?, 'queued', ?, ?, 0, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    priority = MAX(application_queue.priority, excluded.priority),
                    updated_at = excluded.updated_at
                """,
                (job_id, effective_priority, source, current, current, current),
            )
        return get_queue_item(job_id)
    finally:
        connection.close()


def retry_job(
    job_id_or_prefix: str, *, now: datetime | None = None
) -> dict[str, Any]:
    """Explicitly requeue a failed/review/cancelled item after remediation."""
    job_id = dedupe.resolve_job_id(job_id_or_prefix)
    current = (now or _now()).isoformat()
    connection = _connect()
    try:
        with connection:
            cursor = connection.execute(
                """
                UPDATE application_queue
                SET status = 'queued', attempts = 0, available_at = ?,
                    claimed_at = NULL, claim_token = NULL,
                    submission_started_at = NULL,
                    last_error = NULL, updated_at = ?
                WHERE job_id = ?
                  AND status IN ('needs_review', 'failed', 'cancelled')
                """,
                (current, current, job_id),
            )
            if cursor.rowcount != 1:
                row = connection.execute(
                    "SELECT status FROM application_queue WHERE job_id = ?",
                    (job_id,),
                ).fetchone()
                if not row:
                    raise ValueError(f"job {job_id[:12]} is not queued")
                raise ValueError(
                    f"job {job_id[:12]} cannot be retried from status {row[0]}"
                )
        return get_queue_item(job_id)
    finally:
        connection.close()


def enqueue_eligible(
    jobs: pd.DataFrame, settings: dict[str, Any]
) -> list[str]:
    """Queue the best new jobs that satisfy the autonomous-application policy."""
    mode = str(settings.get("submission_mode", "review_required")).strip().lower()
    if mode != "autonomous":
        return []
    autonomous = settings.get("autonomous") or {}
    if not autonomous.get("enabled", False) or jobs.empty:
        return []
    minimum_match = float(autonomous.get("minimum_match_score", 9))
    minimum_opportunity = float(autonomous.get("minimum_opportunity_score", 60))
    maximum = max(0, int(autonomous.get("max_queued_per_run", 3)))
    allowed_sources = {
        str(value).strip().lower()
        for value in autonomous.get("allowed_sources", [])
        if str(value).strip()
    }
    candidates = jobs.copy()
    candidates["_match"] = pd.to_numeric(
        candidates.get("match_score"), errors="coerce"
    ).fillna(0)
    candidates["_opportunity"] = pd.to_numeric(
        candidates.get("opportunity_score"), errors="coerce"
    ).fillna(0)
    candidates = candidates[
        (candidates["_match"] >= minimum_match)
        & (candidates["_opportunity"] >= minimum_opportunity)
    ]
    if allowed_sources:
        candidates = candidates[
            candidates.get("site", pd.Series(index=candidates.index, dtype="object"))
            .fillna("")
            .astype(str)
            .str.lower()
            .isin(allowed_sources)
        ]
    candidates = candidates.sort_values(
        ["_opportunity", "_match"], ascending=False, kind="stable"
    ).head(maximum)
    queued: list[str] = []
    for _, row in candidates.iterrows():
        item = queue_job(
            dedupe.job_id_for(row),
            source="autonomous",
            priority=int(row["_opportunity"]),
        )
        queued.append(str(item["job_id"]))
    return queued


def get_queue_item(
    job_id_or_prefix: str, *, include_claim_token: bool = False
) -> dict[str, Any]:
    job_id = dedupe.resolve_job_id(job_id_or_prefix)
    connection = _connect()
    try:
        cursor = connection.execute(
            """
            SELECT q.job_id, q.status, q.priority, q.source, q.attempts,
                   q.available_at, q.claimed_at, q.last_error, q.external_id,
                   q.claim_token, q.submission_started_at, q.created_at,
                   q.updated_at,
                   (SELECT screenshot_path FROM application_attempts aa
                    WHERE aa.job_id = q.job_id ORDER BY aa.attempt_id DESC LIMIT 1)
                    AS screenshot_path,
                   (SELECT trace_path FROM application_attempts aa
                    WHERE aa.job_id = q.job_id ORDER BY aa.attempt_id DESC LIMIT 1)
                    AS trace_path,
                   (SELECT error_ref FROM application_attempts aa
                    WHERE aa.job_id = q.job_id ORDER BY aa.attempt_id DESC LIMIT 1)
                    AS error_ref,
                   s.title, s.company, s.site,
                   s.notification_payload
            FROM application_queue q
            JOIN seen_jobs s ON s.job_id = q.job_id
            WHERE q.job_id = ?
            """,
            (job_id,),
        )
        row = cursor.fetchone()
        if not row:
            raise ValueError(f"job {job_id[:12]} is not queued")
        columns = [item[0] for item in cursor.description or []]
        item = dict(zip(columns, row))
        try:
            item["job"] = json.loads(item.pop("notification_payload") or "{}")
        except (TypeError, json.JSONDecodeError):
            item["job"] = {}
        if not include_claim_token:
            item.pop("claim_token", None)
        return item
    finally:
        connection.close()


def list_queue(*, limit: int = 250, status: str | None = None) -> list[dict[str, Any]]:
    connection = _connect()
    try:
        parameters: list[Any] = []
        where = ""
        if status and status != "all":
            where = "WHERE q.status = ?"
            parameters.append(status)
        cursor = connection.execute(
            f"""
            SELECT q.job_id, q.status, q.priority, q.source, q.attempts,
                   q.available_at, q.claimed_at, q.last_error, q.external_id,
                   q.submission_started_at, q.created_at,
                   q.updated_at,
                   (SELECT screenshot_path FROM application_attempts aa
                    WHERE aa.job_id = q.job_id ORDER BY aa.attempt_id DESC LIMIT 1)
                    AS screenshot_path,
                   (SELECT trace_path FROM application_attempts aa
                    WHERE aa.job_id = q.job_id ORDER BY aa.attempt_id DESC LIMIT 1)
                    AS trace_path,
                   (SELECT error_ref FROM application_attempts aa
                    WHERE aa.job_id = q.job_id ORDER BY aa.attempt_id DESC LIMIT 1)
                    AS error_ref,
                   s.title, s.company, s.site
            FROM application_queue q
            JOIN seen_jobs s ON s.job_id = q.job_id
            {where}
            ORDER BY q.priority DESC, q.created_at
            LIMIT ?
            """,
            (*parameters, max(1, min(limit, 1000))),
        )
        columns = [item[0] for item in cursor.description or []]
        return [dict(zip(columns, row)) for row in cursor.fetchall()]
    finally:
        connection.close()


def claim_next(
    *, lease_minutes: int = 30, now: datetime | None = None
) -> dict[str, Any] | None:
    """Atomically lease one due item, recovering abandoned processing rows."""
    current = now or _now()
    stale = (current - timedelta(minutes=max(1, lease_minutes))).isoformat()
    connection = _connect()
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            """
            UPDATE application_queue
            SET status = CASE WHEN submission_started_at IS NULL
                              THEN 'retry' ELSE 'needs_review' END,
                available_at = ?, claimed_at = NULL,
                claim_token = NULL,
                last_error = COALESCE(
                    last_error,
                    CASE WHEN submission_started_at IS NULL
                         THEN 'worker lease expired'
                         ELSE 'worker lease expired after submission started'
                    END
                ),
                updated_at = ?
            WHERE status = 'processing' AND claimed_at < ?
            """,
            (current.isoformat(), current.isoformat(), stale),
        )
        connection.execute(
            """
            UPDATE application_attempts
            SET status = CASE WHEN EXISTS (
                              SELECT 1 FROM application_queue q
                              WHERE q.job_id = application_attempts.job_id
                                AND q.status = 'needs_review'
                                AND q.submission_started_at IS NOT NULL
                                AND q.attempts = application_attempts.attempt_number
                          ) THEN 'needs_review' ELSE 'retry' END,
                message = CASE WHEN EXISTS (
                              SELECT 1 FROM application_queue q
                              WHERE q.job_id = application_attempts.job_id
                                AND q.status = 'needs_review'
                                AND q.submission_started_at IS NOT NULL
                                AND q.attempts = application_attempts.attempt_number
                          ) THEN 'worker lease expired after submission started'
                          ELSE 'worker lease expired' END,
                error_ref = CASE WHEN EXISTS (
                              SELECT 1 FROM application_queue q
                              WHERE q.job_id = application_attempts.job_id
                                AND q.status = 'needs_review'
                                AND q.submission_started_at IS NOT NULL
                                AND q.attempts = application_attempts.attempt_number
                          ) THEN ? ELSE ? END
            WHERE status = 'processing'
              AND EXISTS (
                  SELECT 1 FROM application_queue q
                  WHERE q.job_id = application_attempts.job_id
                    AND q.status IN ('retry', 'needs_review')
                    AND q.attempts = application_attempts.attempt_number
              )
            """,
            (
                _safe_error("worker lease expired after submission started")[1],
                _safe_error("worker lease expired")[1],
            ),
        )
        row = connection.execute(
            """
            SELECT job_id FROM application_queue
            WHERE status IN ('queued', 'retry') AND available_at <= ?
            ORDER BY priority DESC, created_at
            LIMIT 1
            """,
            (current.isoformat(),),
        ).fetchone()
        if not row:
            connection.commit()
            return None
        job_id = str(row[0])
        connection.execute(
            """
            UPDATE application_queue
            SET status = 'processing', attempts = attempts + 1,
                claimed_at = ?, claim_token = ?, submission_started_at = NULL,
                updated_at = ?
            WHERE job_id = ?
            """,
            (current.isoformat(), uuid.uuid4().hex, current.isoformat(), job_id),
        )
        attempts = int(
            connection.execute(
                "SELECT attempts FROM application_queue WHERE job_id = ?", (job_id,)
            ).fetchone()[0]
        )
        connection.execute(
            """
            INSERT INTO application_attempts
                (job_id, attempt_number, status, created_at)
            VALUES (?, ?, 'processing', ?)
            """,
            (job_id, attempts, current.isoformat()),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
    return get_queue_item(job_id, include_claim_token=True)


def mark_submission_started(
    job_id: str,
    attempt_number: int,
    *,
    claim_token: str | None = None,
    screenshot_path: str | None = None,
    trace_path: str | None = None,
    now: datetime | None = None,
) -> None:
    """Fence a browser side effect before clicking the final submit control."""
    current = (now or _now()).isoformat()
    connection = _connect()
    try:
        with connection:
            cursor = connection.execute(
                """
                UPDATE application_queue
                SET submission_started_at = ?, updated_at = ?
                WHERE job_id = ? AND status = 'processing' AND attempts = ?
                  AND (? IS NULL OR claim_token = ?)
                """,
                (
                    current,
                    current,
                    job_id,
                    attempt_number,
                    claim_token,
                    claim_token,
                ),
            )
            if cursor.rowcount != 1:
                raise ValueError("application lease is no longer active")
            connection.execute(
                """
                UPDATE application_attempts
                SET screenshot_path = ?, trace_path = ?
                WHERE job_id = ? AND attempt_number = ? AND status = 'processing'
                """,
                (screenshot_path, trace_path, job_id, attempt_number),
            )
    finally:
        connection.close()


def _approved_packet(job_id: str) -> dict[str, Any]:
    try:
        packet = application_packets.get_packet(job_id)
    except (ValueError, sqlite3.Error) as exc:
        raise ValueError("approved application packet is missing") from exc
    if packet.get("job_id") != job_id or not packet.get("approved_at"):
        raise ValueError("application packet is not approved")
    if packet.get("status") not in {"approved", "queued"}:
        raise ValueError("application packet is not queueable")
    return packet


def _finish(
    job_id: str,
    result: SubmissionResult,
    *,
    max_attempts: int,
    retry_base_minutes: int,
    now: datetime,
    claim_token: str | None = None,
) -> None:
    connection = _connect()
    try:
        row = connection.execute(
            "SELECT attempts, claim_token, status FROM application_queue "
            "WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        attempts = int(row[0]) if row else 1
        if (
            claim_token is not None
            and (not row or row[2] != "processing" or row[1] != claim_token)
        ):
            logger.warning("application_finish=stale job_id=%s", job_id)
            return
        status = result.status
        available_at = now.isoformat()
        if status == "retry":
            if attempts >= max_attempts:
                status = "failed"
            else:
                delay = retry_base_minutes * (2 ** max(0, attempts - 1))
                available_at = (now + timedelta(minutes=delay)).isoformat()
        if status not in TERMINAL_STATUSES | {"retry"}:
            raise ValueError(f"invalid submission status: {status}")
        last_error = (
            None
            if status == "submitted"
            else _safe_error(result.message or status)[0]
        )
        attempt_message = (
            _safe_error(result.message)[0]
            if result.message
            else (None if status == "submitted" else last_error)
        )
        error_ref = (
            None
            if status == "submitted"
            else result.error_ref
            or (_safe_error(last_error or "application failure")[1])
        )
        with connection:
            connection.execute(
                """
                UPDATE application_queue
                SET status = ?, available_at = ?, claimed_at = NULL,
                    claim_token = NULL,
                    submission_started_at = CASE
                        WHEN ? IN ('needs_review', 'failed')
                        THEN submission_started_at END,
                    last_error = ?, external_id = COALESCE(?, external_id),
                    updated_at = ?
                WHERE job_id = ? AND status = 'processing'
                  AND (? IS NULL OR claim_token = ?)
                """,
                (
                    status,
                    available_at,
                    status,
                    last_error,
                    result.external_id,
                    now.isoformat(),
                    job_id,
                    claim_token,
                    claim_token,
                ),
            )
            updated = connection.execute(
                """
                UPDATE application_attempts
                SET status = ?, message = ?, external_id = ?, screenshot_path = ?,
                    trace_path = ?, error_ref = ?
                WHERE job_id = ? AND attempt_number = ?
                """,
                (
                    status,
                    attempt_message,
                    result.external_id,
                    result.screenshot_path,
                    result.trace_path,
                    error_ref,
                    job_id,
                    attempts,
                ),
            )
            if updated.rowcount != 1:
                connection.execute(
                    """
                    INSERT INTO application_attempts
                        (job_id, attempt_number, status, message, external_id,
                         screenshot_path, trace_path, error_ref, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        job_id,
                        attempts,
                        status,
                        attempt_message,
                        result.external_id,
                        result.screenshot_path,
                        result.trace_path,
                        error_ref,
                        now.isoformat(),
                    ),
                )
    finally:
        connection.close()
    if status == "submitted":
        application_tracker.mark_applied(job_id, now=now)
        connection = _connect()
        try:
            with connection:
                packet = connection.execute(
                    "SELECT packet_id FROM application_packets WHERE job_id = ?",
                    (job_id,),
                ).fetchone()
                if packet:
                    connection.execute(
                        """UPDATE application_packets
                           SET status='submitted', submitted_at=?, updated_at=?
                           WHERE packet_id=?""",
                        (now.isoformat(), now.isoformat(), packet[0]),
                    )
                    connection.execute(
                        "UPDATE applications SET packet_id=? WHERE job_id=?",
                        (packet[0], job_id),
                    )
        finally:
            connection.close()


def submit_webhook(item: dict[str, Any], settings: dict[str, Any]) -> SubmissionResult:
    """Dispatch one idempotent application request to a private backend."""
    autonomous = settings.get("autonomous") or {}
    url = os.environ.get("JOB_RADAR_APPLICATION_WEBHOOK_URL", "").strip()
    if not url:
        return _failure_result(
            "needs_review", "JOB_RADAR_APPLICATION_WEBHOOK_URL is not configured"
        )
    payload = {
        "idempotency_key": item["job_id"],
        "job_id": item["job_id"],
        "title": item.get("title"),
        "company": item.get("company"),
        "site": item.get("site"),
        "job": item.get("job") or {},
    }
    body = json.dumps(payload, separators=(",", ":"), default=str).encode()
    headers = {
        "Content-Type": "application/json",
        "Idempotency-Key": str(item["job_id"]),
        "User-Agent": "JobRadar-ApplicationWorker/1.0",
    }
    secret = os.environ.get("JOB_RADAR_APPLICATION_WEBHOOK_SECRET", "")
    if secret:
        headers["X-Job-Radar-Signature"] = hmac.new(
            secret.encode(), body, hashlib.sha256
        ).hexdigest()
    timeout = int(autonomous.get("webhook_timeout_seconds", 60))
    try:
        response = requests.post(url, data=body, headers=headers, timeout=timeout)
    except requests.RequestException as exc:
        return _failure_result("retry", f"{type(exc).__name__}: {exc}")
    if response.status_code == 429 or response.status_code >= 500:
        return _failure_result("retry", f"webhook HTTP {response.status_code}")
    if response.status_code >= 400:
        return _failure_result(
            "needs_review", f"webhook HTTP {response.status_code}"
        )
    try:
        data = response.json() or {}
    except ValueError:
        data = {}
    status = str(data.get("status") or "submitted").lower()
    if status not in {"submitted", "needs_review", "retry", "failed"}:
        return _failure_result("needs_review", f"unknown webhook status: {status}")
    message = str(data.get("message") or "")
    if status == "submitted":
        return SubmissionResult(
            status,
            scrape_state.redact_secrets(message) or "",
            str(data["external_id"])
            if data.get("external_id") is not None
            else None,
        )
    return _failure_result(
        status,
        message,
        external_id=(
            str(data["external_id"])
            if data.get("external_id") is not None
            else None
        ),
    )


def send_review_notices(*, now: datetime | None = None) -> int:
    """Tell the owner once about each attempt that stopped and needs them."""
    current = now or _now()
    connection = _connect()
    sent = 0
    try:
        # A day is enough to retry a failed send without repeating old history.
        rows = connection.execute(
            """SELECT q.job_id, q.status, q.last_error, s.title, s.company,
                      m.job_url,
                      COALESCE((SELECT MAX(attempt_id) FROM application_attempts a
                                WHERE a.job_id = q.job_id), 0) AS attempt
               FROM application_queue q JOIN seen_jobs s ON s.job_id = q.job_id
               LEFT JOIN market_jobs m ON m.job_id = q.job_id
               WHERE q.status IN ('needs_review', 'failed') AND q.updated_at >= ?
                 AND NOT EXISTS (
                     SELECT 1 FROM application_events e
                     WHERE e.job_id = q.job_id AND e.event_type = 'review_notice'
                       AND e.note = CAST(attempt AS TEXT))""",
            ((current - timedelta(days=1)).isoformat(),),
        ).fetchall()
        for job_id, status, reason, title, company, url, attempt in rows:
            head = "failed" if status == "failed" else "needs you"
            lines = [
                f"✋ Application {head}: {title} — {company}",
                f"Reason: {reason or status}",
            ]
            if submission_may_have_started(job_id):
                lines.append("It may already have been sent, so check before applying.")
            if url:
                lines.append(f"🔗 {url}")
            notifier.send_text("\n".join(lines))
            with connection:
                connection.execute(
                    """INSERT INTO application_events
                           (job_id, event_type, note, occurred_at)
                       VALUES (?, 'review_notice', ?, ?)""",
                    (job_id, str(attempt), current.isoformat()),
                )
            sent += 1
    except (RuntimeError, sqlite3.Error) as exc:
        logger.error("application_notice=failed error=%s", exc)
    finally:
        connection.close()
    return sent


def process_one(
    settings: dict[str, Any],
    *,
    submitter: Callable[[dict[str, Any], dict[str, Any]], SubmissionResult]
    | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Process one application, then report any that stopped."""
    if not (settings.get("autonomous") or {}).get("enabled", False):
        return None
    item = _process_next(settings, submitter=submitter, now=now)
    send_review_notices(now=now)
    return item


def _process_next(
    settings: dict[str, Any],
    *,
    submitter: Callable[[dict[str, Any], dict[str, Any]], SubmissionResult] | None,
    now: datetime | None,
) -> dict[str, Any] | None:
    """Claim and process one application, recording every attempt."""
    autonomous = settings.get("autonomous") or {}
    current = now or _now()
    item = claim_next(
        lease_minutes=int(autonomous.get("lease_minutes", 30)), now=current
    )
    if item is None:
        return None
    try:
        item["packet"] = _approved_packet(str(item["job_id"]))
    except ValueError as exc:
        _finish(
            str(item["job_id"]),
            _failure_result("needs_review", str(exc)),
            max_attempts=max(1, int(autonomous.get("max_attempts", 4))),
            retry_base_minutes=max(1, int(autonomous.get("retry_base_minutes", 15))),
            now=current,
            claim_token=str(item.get("claim_token") or ""),
        )
        return get_queue_item(str(item["job_id"]))
    if submitter is None:
        backend = str(autonomous.get("backend", "webhook")).strip().lower()
        if backend == "playwright":
            from .playwright_backend import submit_playwright

            submitter = submit_playwright
        elif backend == "webhook":
            submitter = submit_webhook
        else:
            def unsupported_backend(
                _item: dict[str, Any], _settings: dict[str, Any]
            ) -> SubmissionResult:
                return _failure_result(
                    "needs_review", f"unknown application backend: {backend}"
                )

            submitter = unsupported_backend
    try:
        result = submitter(item, settings)
    except Exception as exc:  # A plugin/backend must not kill the worker.
        logger.exception("application_submit=failed job_id=%s", item["job_id"])
        result = _failure_result("retry", f"{type(exc).__name__}: {exc}")
    _finish(
        str(item["job_id"]),
        result,
        max_attempts=max(1, int(autonomous.get("max_attempts", 4))),
        retry_base_minutes=max(1, int(autonomous.get("retry_base_minutes", 15))),
        now=current,
        claim_token=str(item.get("claim_token") or ""),
    )
    return get_queue_item(str(item["job_id"]))
