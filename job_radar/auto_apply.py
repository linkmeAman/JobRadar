"""Durable asynchronous application queue and webhook submission backend."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable

import pandas as pd
import requests

from . import application_tracker, dedupe, storage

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
                    claimed_at = NULL, last_error = NULL, updated_at = ?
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


def get_queue_item(job_id_or_prefix: str) -> dict[str, Any]:
    job_id = dedupe.resolve_job_id(job_id_or_prefix)
    connection = _connect()
    try:
        cursor = connection.execute(
            """
            SELECT q.job_id, q.status, q.priority, q.source, q.attempts,
                   q.available_at, q.claimed_at, q.last_error, q.external_id,
                   q.created_at, q.updated_at, s.title, s.company, s.site,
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
                   q.created_at, q.updated_at, s.title, s.company, s.site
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
            SET status = 'retry', available_at = ?, claimed_at = NULL,
                last_error = COALESCE(last_error, 'worker lease expired'),
                updated_at = ?
            WHERE status = 'processing' AND claimed_at < ?
            """,
            (current.isoformat(), current.isoformat(), stale),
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
                claimed_at = ?, updated_at = ?
            WHERE job_id = ?
            """,
            (current.isoformat(), current.isoformat(), job_id),
        )
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
    return get_queue_item(job_id)


def _finish(
    job_id: str,
    result: SubmissionResult,
    *,
    max_attempts: int,
    retry_base_minutes: int,
    now: datetime,
) -> None:
    connection = _connect()
    try:
        row = connection.execute(
            "SELECT attempts FROM application_queue WHERE job_id = ?", (job_id,)
        ).fetchone()
        attempts = int(row[0]) if row else 1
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
            None if status == "submitted" else result.message[:1000] or None
        )
        with connection:
            connection.execute(
                """
                UPDATE application_queue
                SET status = ?, available_at = ?, claimed_at = NULL,
                    last_error = ?, external_id = COALESCE(?, external_id),
                    updated_at = ?
                WHERE job_id = ?
                """,
                (
                    status,
                    available_at,
                    last_error,
                    result.external_id,
                    now.isoformat(),
                    job_id,
                ),
            )
            connection.execute(
                """
                INSERT INTO application_attempts
                    (job_id, attempt_number, status, message, external_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    attempts,
                    status,
                    result.message[:1000] or None,
                    result.external_id,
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
        return SubmissionResult(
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
        return SubmissionResult("retry", f"{type(exc).__name__}: {exc}")
    if response.status_code == 429 or response.status_code >= 500:
        return SubmissionResult("retry", f"webhook HTTP {response.status_code}")
    if response.status_code >= 400:
        return SubmissionResult("needs_review", f"webhook HTTP {response.status_code}")
    try:
        data = response.json() or {}
    except ValueError:
        data = {}
    status = str(data.get("status") or "submitted").lower()
    if status not in {"submitted", "needs_review", "retry", "failed"}:
        return SubmissionResult("needs_review", f"unknown webhook status: {status}")
    return SubmissionResult(
        status,
        str(data.get("message") or ""),
        str(data["external_id"]) if data.get("external_id") is not None else None,
    )


def process_one(
    settings: dict[str, Any],
    *,
    submitter: Callable[[dict[str, Any], dict[str, Any]], SubmissionResult] = submit_webhook,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Claim and process one application, recording every attempt."""
    autonomous = settings.get("autonomous") or {}
    if not autonomous.get("enabled", False):
        return None
    current = now or _now()
    item = claim_next(
        lease_minutes=int(autonomous.get("lease_minutes", 30)), now=current
    )
    if item is None:
        return None
    try:
        result = submitter(item, settings)
    except Exception as exc:  # A plugin/backend must not kill the worker.
        logger.exception("application_submit=failed job_id=%s", item["job_id"])
        result = SubmissionResult("retry", f"{type(exc).__name__}: {exc}")
    _finish(
        str(item["job_id"]),
        result,
        max_attempts=max(1, int(autonomous.get("max_attempts", 4))),
        retry_base_minutes=max(1, int(autonomous.get("retry_base_minutes", 15))),
        now=current,
    )
    return get_queue_item(str(item["job_id"]))
