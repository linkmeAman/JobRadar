"""Persistent scraper cooldown and search-rotation state."""

from __future__ import annotations

import json
import math
import os
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from . import storage

DATABASE_PATH = Path(os.environ.get("JOB_RADAR_DATABASE_PATH", "data/jobs.db"))

# Secret values that must never reach persisted errors or Telegram alerts.
_REDACTED_ENV_KEYS = (
    "TELEGRAM_BOT_TOKEN",
    "OPENAI_API_KEY",
    "GOOGLE_CSE_KEY",
    "JOB_RADAR_SMTP_PASSWORD",
    "JOB_RADAR_UI_TOKEN",
    "JOB_RADAR_APPLICATION_WEBHOOK_SECRET",
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def redact_secrets(text: str | None) -> str | None:
    """Mask configured secret values before persisting or alerting."""
    if not text:
        return text
    redacted = str(text)
    for key in _REDACTED_ENV_KEYS:
        value = os.environ.get(key, "").strip()
        if len(value) >= 8 and value in redacted:
            redacted = redacted.replace(value, "[redacted]")
    return redacted


def _connect(*, read_only: bool = False) -> sqlite3.Connection:
    return storage.connect(DATABASE_PATH, read_only=read_only)


def _connect_read_only() -> sqlite3.Connection:
    return storage.connect(DATABASE_PATH, read_only=True)


def blocked_until(
    provider: str,
    now: datetime | None = None,
    *,
    read_only: bool = False,
) -> datetime | None:
    """Return an active provider cooldown, or None when it may be called."""
    current = now or _now()
    if not DATABASE_PATH.exists():
        return None
    connection = _connect_read_only() if read_only else _connect()
    try:
        if read_only and not connection.execute(
            """
            SELECT 1 FROM sqlite_master
            WHERE type = 'table' AND name = 'provider_state'
            """
        ).fetchone():
            return None
        row = connection.execute(
            "SELECT blocked_until FROM provider_state WHERE provider = ?",
            (provider,),
        ).fetchone()
    finally:
        connection.close()

    if not row or not row[0]:
        return None
    cooldown_end = datetime.fromisoformat(row[0])
    return cooldown_end if cooldown_end > current else None


def _retry_after_time(value: str | None, current: datetime) -> datetime:
    """Parse a Retry-After header in either form, ignoring unusable values."""
    text = str(value or "").strip()
    try:
        parsed = (
            current + timedelta(seconds=int(text))
            if text.isdigit()
            else parsedate_to_datetime(text)
        )
        return max(current, min(parsed, current + timedelta(days=7)))
    except (TypeError, ValueError, OverflowError):
        return current


def record_blocked(
    provider: str,
    base_cooldown_minutes: int,
    max_cooldown_minutes: int,
    now: datetime | None = None,
    retry_after: str | None = None,
) -> datetime:
    """Persist an exponential cooldown, or the server's longer Retry-After."""
    current = now or _now()
    connection = _connect()
    try:
        row = connection.execute(
            """SELECT consecutive_429, consecutive_failures
               FROM provider_state WHERE provider = ?""",
            (provider,),
        ).fetchone()
        consecutive = (int(row[0]) if row else 0) + 1
        failures = (int(row[1]) if row else 0) + 1
        cooldown_minutes = min(
            base_cooldown_minutes * (2 ** (consecutive - 1)),
            max_cooldown_minutes,
        )
        cooldown_end = max(
            current + timedelta(minutes=cooldown_minutes),
            _retry_after_time(retry_after, current),
        )
        with connection:
            connection.execute(
                """
                INSERT INTO provider_state
                    (provider, blocked_until, consecutive_429,
                     consecutive_failures, last_status, last_result_count,
                     updated_at)
                VALUES (?, ?, ?, ?, 'blocked_429', NULL, ?)
                ON CONFLICT(provider) DO UPDATE SET
                    blocked_until = excluded.blocked_until,
                    consecutive_429 = excluded.consecutive_429,
                    consecutive_failures = excluded.consecutive_failures,
                    consecutive_empty_results = 0,
                    last_status = excluded.last_status,
                    last_result_count = NULL,
                    updated_at = excluded.updated_at
                """,
                (
                    provider,
                    cooldown_end.isoformat(),
                    consecutive,
                    failures,
                    current.isoformat(),
                ),
            )
    finally:
        connection.close()
    return cooldown_end


def provider_historical_median(provider: str) -> float:
    """Return the median of a provider's 20 latest non-empty runs, or zero."""
    if not DATABASE_PATH.exists():
        return 0.0
    try:
        connection = _connect(read_only=True)
    except sqlite3.OperationalError:
        return 0.0
    try:
        try:
            rows = connection.execute(
                """SELECT provider_status FROM scrape_runs
                   WHERE mode = 'normal' AND status IN ('completed', 'failed')
                   ORDER BY run_id DESC"""
            )
        except sqlite3.OperationalError:
            return 0.0

        results: list[int] = []
        for (serialized,) in rows:
            try:
                history = json.loads(serialized or "{}")
            except (TypeError, json.JSONDecodeError):
                continue
            provider_data = history.get(provider, {})
            if not isinstance(provider_data, dict):
                continue
            status = provider_data.get("status")
            if status in ("scheduled_skip", "cooldown", "skipped_blocked"):
                continue
            res_count = provider_data.get("results")
            # Empty runs must not erase the baseline that exposes them.
            if isinstance(res_count, (int, float)) and res_count > 0:
                results.append(int(res_count))
                if len(results) >= 20:
                    break

        if not results:
            return 0.0
        import statistics

        return float(statistics.median(results))
    finally:
        connection.close()


def record_success(
    provider: str,
    result_count: int,
    base_cooldown_minutes: int = 120,
    max_cooldown_minutes: int = 720,
    empty_run_circuit_breaker: int = 6,
    now: datetime | None = None,
) -> datetime | None:
    """Clear provider cooldown state after a successful non-empty request, or trigger circuit breaker on soft blocking."""
    current = now or _now()
    connection = _connect()
    cooldown_end: datetime | None = None
    try:
        try:
            row = connection.execute(
                """SELECT consecutive_empty_runs, consecutive_empty_results
                   FROM provider_state WHERE provider = ?""",
                (provider,),
            ).fetchone()
        except sqlite3.OperationalError:
            row = None

        if row:
            prev_runs = row[0] if row[0] is not None else row[1]
        else:
            prev_runs = 0

        if result_count > 0:
            empty_runs = 0
            status = "success"
            blocked_until_val = None
        else:
            empty_runs = int(prev_runs or 0) + 1
            status = "success_empty"
            blocked_until_val = None

            if empty_run_circuit_breaker > 0 and empty_runs >= empty_run_circuit_breaker:
                median = provider_historical_median(provider)
                if median > 0.0:
                    k = empty_runs - empty_run_circuit_breaker + 1
                    cooldown_minutes = min(
                        base_cooldown_minutes * (2 ** (k - 1)),
                        max_cooldown_minutes,
                    )
                    cooldown_end = current + timedelta(minutes=cooldown_minutes)
                    blocked_until_val = cooldown_end.isoformat()
                    status = "blocked_empty"

        with connection:
            connection.execute(
                """
                INSERT INTO provider_state
                    (provider, blocked_until, consecutive_429,
                     consecutive_failures, consecutive_empty_results,
                     consecutive_empty_runs, last_status,
                     last_result_count, updated_at)
                VALUES (?, ?, 0, 0, ?, ?, ?, ?, ?)
                ON CONFLICT(provider) DO UPDATE SET
                    blocked_until = excluded.blocked_until,
                    consecutive_429 = 0,
                    consecutive_failures = 0,
                    consecutive_empty_results = excluded.consecutive_empty_results,
                    consecutive_empty_runs = excluded.consecutive_empty_runs,
                    last_status = excluded.last_status,
                    last_result_count = excluded.last_result_count,
                    updated_at = excluded.updated_at
                """,
                (
                    provider,
                    blocked_until_val,
                    empty_runs,
                    empty_runs,
                    status,
                    result_count,
                    current.isoformat(),
                ),
            )
    finally:
        connection.close()
    return cooldown_end


def record_failure(provider: str, status: str, now: datetime | None = None) -> None:
    """Record a non-rate-limit provider failure without starting a cooldown."""
    status = redact_secrets(status) or ""
    current = now or _now()
    connection = _connect()
    try:
        row = connection.execute(
            "SELECT consecutive_failures FROM provider_state WHERE provider = ?",
            (provider,),
        ).fetchone()
        failures = (int(row[0]) if row else 0) + 1
        with connection:
            connection.execute(
                """
                INSERT INTO provider_state
                    (provider, blocked_until, consecutive_429,
                     consecutive_failures, last_status, last_result_count,
                     updated_at)
                VALUES (?, NULL, 0, ?, ?, NULL, ?)
                ON CONFLICT(provider) DO UPDATE SET
                    consecutive_failures = excluded.consecutive_failures,
                    consecutive_empty_results = 0,
                    consecutive_empty_runs = 0,
                    last_status = excluded.last_status,
                    last_result_count = NULL,
                    updated_at = excluded.updated_at
                """,
                (provider, failures, status[:200], current.isoformat()),
            )
    finally:
        connection.close()


def record_cooldown(provider: str, now: datetime | None = None) -> None:
    """Count a provider that remained unavailable during this run."""
    current = now or _now()
    connection = _connect()
    try:
        row = connection.execute(
            "SELECT consecutive_failures FROM provider_state WHERE provider = ?",
            (provider,),
        ).fetchone()
        failures = (int(row[0]) if row else 0) + 1
        with connection:
            connection.execute(
                """
                INSERT INTO provider_state
                    (provider, blocked_until, consecutive_429,
                     consecutive_failures, last_status, last_result_count,
                     updated_at)
                VALUES (?, NULL, 0, ?, 'cooldown', NULL, ?)
                ON CONFLICT(provider) DO UPDATE SET
                    consecutive_failures = excluded.consecutive_failures,
                    consecutive_empty_results = 0,
                    consecutive_empty_runs = 0,
                    last_status = 'cooldown',
                    last_result_count = NULL,
                    updated_at = excluded.updated_at
                """,
                (provider, failures, current.isoformat()),
            )
    finally:
        connection.close()


def get_alert_state(provider: str) -> str:
    """Return the current alert state ('healthy' or 'degraded') for a provider."""
    if not DATABASE_PATH.exists():
        return "healthy"
    try:
        connection = _connect(read_only=True)
    except sqlite3.OperationalError:
        return "healthy"
    try:
        try:
            row = connection.execute(
                "SELECT alert_state FROM provider_state WHERE provider = ?",
                (provider,),
            ).fetchone()
        except sqlite3.OperationalError:
            return "healthy"
        return str(row[0]) if row and row[0] else "healthy"
    finally:
        connection.close()


def set_alert_state(provider: str, state: str) -> None:
    """Update persisted alert_state ('healthy' or 'degraded') for a provider."""
    connection = _connect()
    try:
        with connection:
            connection.execute(
                """
                INSERT INTO provider_state (provider, alert_state, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(provider) DO UPDATE SET
                    alert_state = excluded.alert_state,
                    updated_at = excluded.updated_at
                """,
                (provider, state, _now().isoformat()),
            )
    finally:
        connection.close()


def evaluate_provider_alert_transitions(
    provider_status: Mapping[str, Mapping[str, Any]],
    failure_threshold: int,
    empty_threshold: int = 6,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Evaluate provider status and return (newly_degraded, newly_recovered) providers based on alert_state transitions."""
    if not provider_status or failure_threshold <= 0:
        return [], []

    if not DATABASE_PATH.exists():
        return [], []

    try:
        connection = _connect(read_only=True)
    except sqlite3.OperationalError:
        return [], []

    newly_degraded: list[dict[str, Any]] = []
    newly_recovered: list[str] = []

    try:
        try:
            run_rows = connection.execute(
                """SELECT provider_status FROM scrape_runs
                   WHERE mode = 'normal' AND status IN ('completed', 'failed')
                   ORDER BY run_id DESC LIMIT 500"""
            ).fetchall()
        except sqlite3.OperationalError:
            run_rows = []

        for provider, status in provider_status.items():
            if status.get("status") == "scheduled_skip":
                continue
            current_status = str(status.get("status", "unknown"))
            if current_status not in {
                "failure",
                "blocked_429",
                "blocked_challenge",
                "blocked_empty",
                "cooldown",
                "skipped_blocked",
                "success",
            }:
                continue

            failures = 0
            for (serialized,) in run_rows:
                try:
                    history = json.loads(serialized or "{}")
                except (TypeError, json.JSONDecodeError):
                    break
                history_status = history.get(provider, {}).get("status")
                if history_status in {None, "scheduled_skip"}:
                    continue
                if history_status not in {
                    "failure",
                    "blocked_429",
                    "blocked_challenge",
                    "blocked_empty",
                    "cooldown",
                    "skipped_blocked",
                }:
                    break
                failures += 1

            try:
                row = connection.execute(
                    """SELECT consecutive_failures, failure_alert_sent,
                              consecutive_empty_results, consecutive_empty_runs,
                              alert_state
                       FROM provider_state WHERE provider = ?""",
                    (provider,),
                ).fetchone()
            except sqlite3.OperationalError:
                row = None

            last_alert_state = (
                str(row[4])
                if (row and len(row) > 4 and row[4])
                else ("degraded" if (row and row[1]) else "healthy")
            )
            empty_runs = int(
                row[3]
                if (row and len(row) > 3 and row[3] is not None)
                else (row[2] if row else 0)
            )

            median = provider_historical_median(provider)
            is_empty_degraded = (
                current_status == "success"
                and empty_runs >= empty_threshold
                and median > 0.0
            )
            is_failure_degraded = failures >= failure_threshold or (
                current_status in {"failure", "blocked_429"}
                and failures >= failure_threshold
            )

            is_degraded = is_empty_degraded or is_failure_degraded

            if is_degraded:
                if last_alert_state != "degraded":
                    err_msg = status.get("error") or (
                        status.get("errors") or [None]
                    )[-1]
                    if is_empty_degraded and not err_msg:
                        err_msg = "successful runs returned zero listings"
                    err_msg = redact_secrets(err_msg)
                    newly_degraded.append(
                        {
                            "provider": provider,
                            "failures": (
                                empty_runs if is_empty_degraded else failures
                            ),
                            "status": (
                                "success_empty"
                                if is_empty_degraded
                                else current_status
                            ),
                            "error": err_msg,
                        }
                    )
            else:
                if last_alert_state == "degraded":
                    newly_recovered.append(provider)

        return newly_degraded, newly_recovered
    finally:
        connection.close()


def degraded_providers(
    provider_status: Mapping[str, Mapping[str, Any]],
    threshold: int,
    empty_threshold: int = 6,
) -> list[dict[str, Any]]:
    """Return providers that transitioned from healthy to degraded."""
    newly_degraded, _ = evaluate_provider_alert_transitions(
        provider_status, threshold, empty_threshold=empty_threshold
    )
    return newly_degraded


def known_degraded(providers: Iterable[str]) -> list[str]:
    """Return providers whose failure was already reported and has not ended."""
    return [name for name in providers if get_alert_state(name) == "degraded"]


def mark_provider_alert_sent(providers: Sequence[str]) -> None:
    """Suppress duplicate alerts until each provider succeeds again."""
    if not providers:
        return
    connection = _connect()
    try:
        with connection:
            connection.executemany(
                "UPDATE provider_state SET failure_alert_sent = 1, alert_state = 'degraded' WHERE provider = ?",
                [(provider,) for provider in providers],
            )
    finally:
        connection.close()


def mark_provider_recovered(providers: Sequence[str]) -> None:
    """Mark providers as healthy after recovery alert has been sent."""
    if not providers:
        return
    connection = _connect()
    try:
        with connection:
            connection.executemany(
                "UPDATE provider_state SET failure_alert_sent = 0, alert_state = 'healthy' WHERE provider = ?",
                [(provider,) for provider in providers],
            )
    finally:
        connection.close()


def select_searches(
    searches: Sequence[Mapping[str, Any]],
    searches_per_run: int,
    *,
    advance: bool = True,
) -> list[Mapping[str, Any]]:
    """Round-robin rotating searches while including every always-run search."""
    rotating = [search for search in searches if not search.get("always_run")]
    always_run = [search for search in searches if search.get("always_run")]
    if not rotating or searches_per_run <= 0 or searches_per_run >= len(rotating):
        return list(rotating) + list(always_run)

    if not advance and not DATABASE_PATH.exists():
        cursor = 0
        selected = [
            rotating[(cursor + offset) % len(rotating)]
            for offset in range(searches_per_run)
        ]
        return selected + list(always_run)

    connection = _connect_read_only() if not advance else _connect()
    try:
        if not advance and not connection.execute(
            """
            SELECT 1 FROM sqlite_master
            WHERE type = 'table' AND name = 'runtime_state'
            """
        ).fetchone():
            cursor = 0
            selected = [
                rotating[(cursor + offset) % len(rotating)]
                for offset in range(searches_per_run)
            ]
            return selected + list(always_run)
        row = connection.execute(
            "SELECT value FROM runtime_state WHERE key = 'search_rotation_cursor'"
        ).fetchone()
        cursor = int(row[0]) % len(rotating) if row else 0
        selected = [
            rotating[(cursor + offset) % len(rotating)]
            for offset in range(searches_per_run)
        ]
        if advance:
            next_cursor = (cursor + searches_per_run) % len(rotating)
            with connection:
                connection.execute(
                    """
                    INSERT INTO runtime_state (key, value)
                    VALUES ('search_rotation_cursor', ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (str(next_cursor),),
                )
    finally:
        connection.close()
    return selected + list(always_run)


def get_runtime_value(key: str) -> str | None:
    """Return one persisted runtime value."""
    if not DATABASE_PATH.exists():
        return None
    connection = _connect_read_only()
    try:
        row = connection.execute(
            "SELECT value FROM runtime_state WHERE key = ?", (key,)
        ).fetchone()
    finally:
        connection.close()
    return str(row[0]) if row else None


def set_runtime_value(key: str, value: str) -> None:
    """Persist one runtime value."""
    connection = _connect()
    try:
        with connection:
            connection.execute(
                """
                INSERT INTO runtime_state(key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )
    finally:
        connection.close()


def previous_run_completed_at() -> datetime | None:
    """Return when the run before the newest completed one finished."""
    connection = _connect_read_only()
    try:
        row = connection.execute(
            """SELECT completed_at FROM scrape_runs WHERE status = 'completed'
               ORDER BY run_id DESC LIMIT 1 OFFSET 1"""
        ).fetchone()
    finally:
        connection.close()
    return datetime.fromisoformat(row[0]) if row and row[0] else None


def fail_unfinished_run(error: str) -> None:
    """Close the newest run record when its process has to be stopped."""
    connection = _connect()
    try:
        with connection:
            connection.execute(
                """UPDATE scrape_runs SET status = 'failed', completed_at = ?, error = ?
                   WHERE status = 'running'
                     AND run_id = (SELECT MAX(run_id) FROM scrape_runs)""",
                (_now().isoformat(), error),
            )
    finally:
        connection.close()


def latest_completed_run() -> int | None:
    """Return the newest successfully completed run ID."""
    if not DATABASE_PATH.exists():
        return None
    connection = _connect_read_only()
    try:
        row = connection.execute(
            """SELECT run_id FROM scrape_runs WHERE status = 'completed'
               ORDER BY run_id DESC LIMIT 1"""
        ).fetchone()
    finally:
        connection.close()
    return int(row[0]) if row else None


def search_window_hours(
    site: str,
    search_name: str,
    maximum: int,
    *,
    now: datetime | None = None,
) -> int:
    """Return how far back a search must look to miss nothing since it last worked."""
    value = get_runtime_value(f"search_last_success:{site.lower()}:{search_name}")
    if not value:
        return maximum
    elapsed = (now or _now()) - datetime.fromisoformat(value)
    # One extra hour covers provider indexing lag.
    return max(2, min(maximum, math.ceil(elapsed.total_seconds() / 3600) + 1))


def record_search_success(
    site: str, search_name: str, *, now: datetime | None = None
) -> None:
    """Remember when a search last completed without an error."""
    set_runtime_value(
        f"search_last_success:{site.lower()}:{search_name}",
        (now or _now()).isoformat(),
    )


def source_due(
    source: str,
    interval_hours: float,
    *,
    now: datetime | None = None,
    read_only: bool = False,
) -> bool:
    """Return whether a low-frequency external source should run."""
    if interval_hours <= 0 or not DATABASE_PATH.exists():
        return True
    connection = _connect_read_only() if read_only else _connect()
    key = f"external_source_last_attempt:{source}"
    try:
        if read_only and not connection.execute(
            """
            SELECT 1 FROM sqlite_master
            WHERE type = 'table' AND name = 'runtime_state'
            """
        ).fetchone():
            return True
        row = connection.execute(
            "SELECT value FROM runtime_state WHERE key = ?", (key,)
        ).fetchone()
    finally:
        connection.close()
    if not row:
        return True
    last_attempt = datetime.fromisoformat(row[0])
    return (now or _now()) >= last_attempt + timedelta(hours=interval_hours)


def record_source_attempt(
    source: str, *, now: datetime | None = None
) -> None:
    """Persist the attempt time used to enforce source-specific intervals."""
    connection = _connect()
    try:
        with connection:
            connection.execute(
                """
                INSERT INTO runtime_state (key, value)
                VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (
                    f"external_source_last_attempt:{source}",
                    (now or _now()).isoformat(),
                ),
            )
    finally:
        connection.close()


def start_run(
    selected_searches: Sequence[Mapping[str, Any]], mode: str = "normal"
) -> int:
    """Create an auditable run record and return its identifier."""
    names = [str(search.get("name", "unnamed")) for search in selected_searches]
    connection = _connect()
    try:
        with connection:
            cursor = connection.execute(
                """
                INSERT INTO scrape_runs (started_at, mode, selected_searches)
                VALUES (?, ?, ?)
                """,
                (_now().isoformat(), mode, json.dumps(names)),
            )
            if cursor.lastrowid is None:
                raise sqlite3.DatabaseError("scrape run insert returned no id")
            return int(cursor.lastrowid)
    finally:
        connection.close()


def complete_run(
    run_id: int,
    *,
    started_at: datetime,
    provider_status: Mapping[str, Any],
    scraped_count: int,
    matched_count: int,
    new_count: int,
    pending_count: int,
    queued_count: int,
    deferred_count: int,
    expired_count: int,
    sent_count: int,
    all_providers_failed: bool,
    status: str = "completed",
    error: str | None = None,
) -> None:
    """Finalize a run with counts and provider-level outcomes."""
    completed_at = _now()
    duration = max(0.0, (completed_at - started_at).total_seconds())
    redacted_error = redact_secrets(error)
    connection = _connect()
    try:
        with connection:
            connection.execute(
                """
                UPDATE scrape_runs
                SET completed_at = ?, duration_seconds = ?, provider_status = ?,
                    scraped_count = ?, matched_count = ?, new_count = ?,
                    pending_count = ?, queued_count = ?, deferred_count = ?,
                    expired_count = ?, sent_count = ?,
                    all_providers_failed = ?, status = ?, error = ?
                WHERE run_id = ?
                """,
                (
                    completed_at.isoformat(),
                    duration,
                    redact_secrets(
                        json.dumps(provider_status, default=str, sort_keys=True)
                    ),
                    scraped_count,
                    matched_count,
                    new_count,
                    pending_count,
                    queued_count,
                    deferred_count,
                    expired_count,
                    sent_count,
                    int(all_providers_failed),
                    status,
                    redacted_error[:1000] if redacted_error else None,
                    run_id,
                ),
            )
    finally:
        connection.close()


def consecutive_all_failed_runs() -> int:
    """Count consecutive completed normal runs where no provider succeeded."""
    if not DATABASE_PATH.exists():
        return 0
    connection = _connect()
    try:
        rows = connection.execute(
            """
            SELECT all_providers_failed
            FROM scrape_runs
            WHERE mode = 'normal' AND status IN ('completed', 'failed')
            ORDER BY run_id DESC
            """
        ).fetchall()
    finally:
        connection.close()

    count = 0
    for (all_failed,) in rows:
        if not all_failed:
            break
        count += 1
    return count


def mark_health_alert_sent(run_id: int) -> None:
    """Record successful delivery of the health warning for a run."""
    connection = _connect()
    try:
        with connection:
            connection.execute(
                """
                UPDATE scrape_runs
                SET health_alert_sent = 1
                WHERE run_id = ?
                """,
                (run_id,),
            )
    finally:
        connection.close()


def current_failure_streak_alerted() -> bool:
    """Return whether the current all-failed streak already emitted an alert."""
    if not DATABASE_PATH.exists():
        return False
    connection = _connect()
    try:
        rows = connection.execute(
            """
            SELECT all_providers_failed, health_alert_sent
            FROM scrape_runs
            WHERE mode = 'normal' AND status IN ('completed', 'failed')
            ORDER BY run_id DESC
            """
        ).fetchall()
    finally:
        connection.close()
    for all_failed, alerted in rows:
        if not all_failed:
            break
        if alerted:
            return True
    return False


def record_scraper_health_event(
    source: str, event: str, now: datetime | None = None
) -> None:
    """Insert a row into scraper_health when Scrapling triggers an adaptive re-locate."""
    connection = _connect()
    try:
        with connection:
            connection.execute(
                "INSERT INTO scraper_health (source, event, ts) VALUES (?, ?, ?)",
                (source, event, (now or _now()).isoformat()),
            )
    finally:
        connection.close()


def check_adaptive_degradation(
    source: str, threshold: int = 3, now: datetime | None = None
) -> bool:
    """Return True and log a warning if adaptive re-locate events for one source
    in the current run exceed the threshold — a degradation signal.

    Phase 1: warning only, no alert delivery.
    """
    if not DATABASE_PATH.exists():
        return False
    connection = _connect(read_only=True)
    try:
        if not connection.execute(
            """
            SELECT 1 FROM sqlite_master
            WHERE type = 'table' AND name = 'scraper_health'
            """
        ).fetchone():
            return False
        cutoff = ((now or _now()) - timedelta(minutes=30)).isoformat()
        row = connection.execute(
            "SELECT COUNT(*) FROM scraper_health WHERE source = ? AND ts >= ?",
            (source, cutoff),
        ).fetchone()
        count = int(row[0]) if row else 0
        if count >= threshold:
            import logging

            logging.getLogger("job_radar.scrape_state").warning(
                "adaptive degradation: source=%s relocate_events=%d in last 30min "
                "(threshold=%d) — DOM structure may be unstable",
                source,
                count,
                threshold,
            )
            return True
        return False
    finally:
        connection.close()


def get_discovered_companies() -> list[dict[str, Any]]:
    """Return all cached discovered ATS companies from SQLite."""
    if not DATABASE_PATH.exists():
        return []
    connection = _connect(read_only=True)
    try:
        if not connection.execute(
            """
            SELECT 1 FROM sqlite_master
            WHERE type = 'table' AND name = 'discovered_companies'
            """
        ).fetchone():
            return []
        rows = connection.execute(
            "SELECT provider, slug, company_name FROM discovered_companies"
        ).fetchall()
        return [
            {"provider": row[0], "slug": row[1], "name": row[2]}
            for row in rows
        ]
    finally:
        connection.close()


def save_discovered_company(
    provider: str,
    slug: str,
    company_name: str | None = None,
    now: datetime | None = None,
) -> None:
    """Save a newly discovered ATS company slug to SQLite."""
    if not provider or not slug:
        return
    current = (now or _now()).isoformat()
    connection = _connect()
    try:
        with connection:
            connection.execute(
                """
                INSERT INTO discovered_companies (provider, slug, company_name, discovered_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(provider, slug) DO UPDATE SET
                    company_name = COALESCE(excluded.company_name, discovered_companies.company_name)
                """,
                (provider.lower().strip(), slug.lower().strip(), company_name, current),
            )
    finally:
        connection.close()


def is_company_discovered(provider: str, slug: str) -> bool:
    """Check if an ATS company slug has already been discovered."""
    if not DATABASE_PATH.exists():
        return False
    connection = _connect(read_only=True)
    try:
        if not connection.execute(
            """
            SELECT 1 FROM sqlite_master
            WHERE type = 'table' AND name = 'discovered_companies'
            """
        ).fetchone():
            return False
        row = connection.execute(
            "SELECT 1 FROM discovered_companies WHERE provider = ? AND slug = ?",
            (provider.lower().strip(), slug.lower().strip()),
        ).fetchone()
        return bool(row)
    finally:
        connection.close()
