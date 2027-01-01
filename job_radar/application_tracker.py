"""SQLite application tracking and Telegram command handling."""

from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import (
    dedupe,
    document_library,
    emailer,
    funnel,
    job_alerts,
    notifier,
    resume_profile,
    storage,
)

DATABASE_PATH = dedupe.DATABASE_PATH
ACTIVE_STATUSES = {
    "planned", "submitted", "recruiter_screen", "assessment",
    "technical_interview", "hiring_manager", "final_interview",
}
TERMINAL_STATUSES = {"offer", "rejected", "withdrawn", "ghosted"}
VALID_STATUSES = ACTIVE_STATUSES | TERMINAL_STATUSES
STATUS_ALIASES = {
    "applied": "submitted",
    "screening": "recruiter_screen",
    "interview": "technical_interview",
}
VALID_CHANNELS = {
    "cold", "referral", "recruiter_outreach",
    "hiring_manager_outreach", "agency", "other",
    # Applications recorded from mail carry the site that confirmed them.
    "linkedin", "naukri", "indeed", "instahyre", "cutshort", "hirist", "foundit",
    "wellfound", "greenhouse", "ashby", "lever", "workday", "smartrecruiters",
}
VALID_REJECTION_REASONS = {
    "role_filled", "experience", "skills", "location", "work_authorization",
    "compensation", "assessment", "interview", "culture", "no_reason", "other",
}
_UPDATE_OFFSET_KEY = "telegram_application_update_offset"
_REMINDER_CHECK_KEY = "application_last_reminder_check"
_UNSET = object()

def _database_path():
    """Use the dedupe database path as the single source of truth."""
    return dedupe.DATABASE_PATH


@dataclass(frozen=True)
class ApplicationChange:
    job_id: str
    created: bool = False
    status: str | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _connect() -> sqlite3.Connection:
    database_path = _database_path()
    return storage.connect(database_path)


def _job_snapshot(connection: sqlite3.Connection, job_id: str) -> dict[str, Any]:
    row = connection.execute(
        "SELECT notification_payload FROM seen_jobs WHERE job_id = ?",
        (job_id,),
    ).fetchone()
    if not row or not row[0]:
        return {}
    try:
        value = json.loads(row[0])
    except (TypeError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def mark_applied(
    job_id_or_prefix: str, *, now: datetime | None = None, channel: str = "cold"
) -> ApplicationChange:
    """Track an application once and retain its original application time.

    A planned application was not sent before, so it becomes a sent one now.
    """
    job_id = dedupe.resolve_job_id(job_id_or_prefix)
    normalized_channel = channel.strip().lower()
    if normalized_channel not in VALID_CHANNELS:
        raise ValueError("invalid application channel")
    timestamp = (now or _now()).isoformat()
    connection = _connect()
    try:
        snapshot = _job_snapshot(connection, job_id)
        with connection:
            cursor = connection.execute(
                """
                INSERT INTO applications
                    (job_id, applied_at, status, last_contact,
                     description_snapshot, updated_at, channel, submitted_at)
                VALUES (?, ?, 'submitted', ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    applied_at = excluded.applied_at, status = excluded.status,
                    last_contact = excluded.last_contact,
                    updated_at = excluded.updated_at,
                    channel = CASE WHEN excluded.channel = 'cold'
                        THEN COALESCE(applications.channel, 'cold')
                        ELSE excluded.channel END,
                    submitted_at = excluded.submitted_at
                WHERE applications.status = 'planned'
                """,
                (
                    job_id,
                    timestamp,
                    timestamp,
                    snapshot.get("description"),
                    timestamp,
                    normalized_channel,
                    timestamp,
                ),
            )
            if cursor.rowcount == 1:
                connection.execute(
                    """
                    INSERT INTO application_events
                        (job_id, event_type, new_status, occurred_at)
                    VALUES (?, 'submitted', 'submitted', ?)
                    """,
                    (job_id, timestamp),
                )
            # Its prepared packet must not ask to be sent again.
            connection.execute(
                """UPDATE application_packets
                   SET status = 'submitted', submitted_at = ?, updated_at = ?
                   WHERE job_id = ? AND status != 'submitted'""",
                (timestamp, timestamp, job_id),
            )
            connection.execute(
                """UPDATE applications SET packet_id = (
                       SELECT packet_id FROM application_packets p
                       WHERE p.job_id = applications.job_id)
                   WHERE job_id = ? AND packet_id IS NULL""",
                (job_id,),
            )
    finally:
        connection.close()
    dedupe.record_feedback(job_id, "applied", source="application")
    return ApplicationChange(
        job_id=job_id,
        created=cursor.rowcount == 1,
        status="submitted",
    )


def mark_contacted(
    job_id_or_prefix: str, *, now: datetime | None = None, replied: bool = False
) -> ApplicationChange:
    """Record the latest contact time and whether the company wrote (``replied``)."""
    job_id = dedupe.resolve_job_id(job_id_or_prefix)
    timestamp = (now or _now()).isoformat()
    connection = _connect()
    try:
        with connection:
            cursor = connection.execute(
                """
                UPDATE applications SET last_contact = ?
                WHERE job_id = ?
                """,
                (timestamp, job_id),
            )
            if cursor.rowcount != 1:
                raise ValueError(
                    f"job {job_id[:12]} is not tracked; use /applied first"
                )
            status = connection.execute(
                "SELECT status FROM applications WHERE job_id = ?",
                (job_id,),
            ).fetchone()[0]
            connection.execute(
                """
                INSERT INTO application_events
                    (job_id, event_type, occurred_at)
                VALUES (?, ?, ?)
                """,
                (job_id, "replied" if replied else "contacted", timestamp),
            )
    finally:
        connection.close()
    return ApplicationChange(job_id=job_id, status=str(status))


def set_status(
    job_id_or_prefix: str,
    status: str,
    *,
    now: datetime | None = None,
) -> ApplicationChange:
    """Set an application stage and treat the transition as fresh contact."""
    normalized = STATUS_ALIASES.get(status.strip().lower(), status.strip().lower())
    if normalized not in VALID_STATUSES:
        choices = ", ".join(sorted(VALID_STATUSES))
        raise ValueError(f"status must be one of: {choices}")
    job_id = dedupe.resolve_job_id(job_id_or_prefix)
    connection = _connect()
    try:
        with connection:
            old = connection.execute(
                "SELECT status FROM applications WHERE job_id = ?",
                (job_id,),
            ).fetchone()
            cursor = connection.execute(
                """
                UPDATE applications
                SET status = ?, last_contact = ?
                WHERE job_id = ?
                """,
                (normalized, (now or _now()).isoformat(), job_id),
            )
            if cursor.rowcount != 1:
                raise ValueError(
                    f"job {job_id[:12]} is not tracked; use /applied first"
                )
            timestamp = (now or _now()).isoformat()
            connection.execute(
                """
                INSERT INTO application_events
                    (job_id, event_type, old_status, new_status, occurred_at)
                VALUES (?, 'status_changed', ?, ?, ?)
                """,
                (job_id, old[0] if old else None, normalized, timestamp),
            )
    finally:
        connection.close()
    return ApplicationChange(job_id=job_id, status=normalized)


def advance_status(
    job_id_or_prefix: str, status: str, *, now: datetime | None = None
) -> ApplicationChange | None:
    """Set a later stage, or return None instead of moving backwards."""
    job_id = dedupe.resolve_job_id(job_id_or_prefix)
    connection = _connect()
    try:
        row = connection.execute(
            "SELECT status FROM applications WHERE job_id = ?", (job_id,)
        ).fetchone()
    finally:
        connection.close()
    if row and not funnel.advances(str(row[0]), status):
        return None
    return set_status(job_id, status, now=now)


def update_details(
    job_id_or_prefix: str,
    *,
    notes: str | None | object = _UNSET,
    next_follow_up_at: str | None | object = _UNSET,
    interview_at: str | None | object = _UNSET,
    resume_version: str | None | object = _UNSET,
    cover_letter_version: str | None | object = _UNSET,
    channel: str | None | object = _UNSET,
    rejection_reason: str | None | object = _UNSET,
) -> ApplicationChange:
    """Update optional application details without changing its status."""
    job_id = dedupe.resolve_job_id(job_id_or_prefix)
    fields = {
        "notes": notes,
        "next_follow_up_at": next_follow_up_at,
        "interview_at": interview_at,
        "resume_version": resume_version,
        "cover_letter_version": cover_letter_version,
        "channel": channel,
        "rejection_reason": rejection_reason,
    }
    if channel is not _UNSET and channel is not None and str(channel) not in VALID_CHANNELS:
        raise ValueError("invalid application channel")
    if (
        rejection_reason is not _UNSET
        and rejection_reason is not None
        and str(rejection_reason) not in VALID_REJECTION_REASONS
    ):
        raise ValueError("invalid rejection reason")
    updates = [(name, value) for name, value in fields.items() if value is not _UNSET]
    if not updates:
        raise ValueError("provide at least one application detail")
    connection = _connect()
    try:
        with connection:
            columns = ", ".join(f"{name} = ?" for name, _ in updates)
            values = [value for _, value in updates]
            values.extend([(datetime.now(timezone.utc)).isoformat(), job_id])
            cursor = connection.execute(
                f"UPDATE applications SET {columns}, updated_at = ? WHERE job_id = ?",
                values,
            )
            if cursor.rowcount != 1:
                raise ValueError(
                    f"job {job_id[:12]} is not tracked; use /applied first"
                )
            connection.execute(
                """
                INSERT INTO application_events
                    (job_id, event_type, note, occurred_at)
                VALUES (?, 'details_updated', ?, ?)
                """,
                (
                    job_id,
                    None if notes is _UNSET else notes,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            status = connection.execute(
                "SELECT status FROM applications WHERE job_id = ?", (job_id,)
            ).fetchone()[0]
    finally:
        connection.close()
    return ApplicationChange(job_id=job_id, status=str(status))


def stale_applications(
    silent_days: int,
    *,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Return active applications with no contact inside the threshold."""
    if silent_days <= 0 or not _database_path().exists():
        return []
    connection = _connect()
    try:
        cutoff = ((now or _now()) - timedelta(days=silent_days)).isoformat()
        rows = connection.execute(
            """
            SELECT a.job_id, a.applied_at, a.status, a.last_contact,
                   s.title, s.company, s.notification_payload
            FROM applications a
            JOIN seen_jobs s ON s.job_id = a.job_id
            WHERE a.status IN ('planned', 'submitted', 'recruiter_screen',
                               'assessment', 'technical_interview',
                               'hiring_manager', 'final_interview')
              AND a.last_contact <= ?
            ORDER BY a.last_contact, a.applied_at
            """,
            (cutoff,),
        ).fetchall()
    finally:
        connection.close()

    results: list[dict[str, Any]] = []
    for (
        job_id,
        applied_at,
        status,
        last_contact,
        title,
        company,
        payload,
    ) in rows:
        try:
            stored = json.loads(payload or "{}")
        except (json.JSONDecodeError, TypeError):
            stored = {}
        results.append(
            {
                "job_id": job_id,
                "applied_at": applied_at,
                "status": status,
                "last_contact": last_contact,
                "title": stored.get("title") or title,
                "company": stored.get("company") or company,
            }
        )
    return results


def _runtime_value(key: str) -> str | None:
    if not _database_path().exists():
        return None
    connection = _connect()
    try:
        row = connection.execute(
            "SELECT value FROM runtime_state WHERE key = ?", (key,)
        ).fetchone()
        return None if row is None else str(row[0])
    finally:
        connection.close()


def _set_runtime_value(key: str, value: str) -> None:
    connection = _connect()
    try:
        with connection:
            connection.execute(
                """
                INSERT INTO runtime_state (key, value)
                VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )
    finally:
        connection.close()


def update_offset() -> int | None:
    value = _runtime_value(_UPDATE_OFFSET_KEY)
    return None if value is None else int(value)


def _record_update(update_id: int) -> None:
    _set_runtime_value(_UPDATE_OFFSET_KEY, str(update_id + 1))


def reminder_due(
    interval_hours: float, *, now: datetime | None = None
) -> bool:
    value = _runtime_value(_REMINDER_CHECK_KEY)
    if value is None:
        return True
    return (now or _now()) >= (
        datetime.fromisoformat(value) + timedelta(hours=interval_hours)
    )


def _record_reminder_check(*, now: datetime | None = None) -> None:
    _set_runtime_value(_REMINDER_CHECK_KEY, (now or _now()).isoformat())


def _command_reply(text: str) -> str | None:
    parts = text.strip().split()
    if not parts:
        return None
    command = parts[0].split("@", 1)[0].lower()
    try:
        if command in {"/start", "/help"}:
            return (
                "🤖 Job Radar commands\n"
                "/today — show today's top jobs you have not decided on\n"
                "/saved — show saved jobs\n"
                "/autoapply [on|off] — automatic Greenhouse applications\n"
                "/alerts [telegram|email] [on|off] — job alerts\n"
                "/applied <id> — record an application\n"
                "/contacted <id> — reset follow-up clock\n"
                "/status <id> <status> — update hiring stage\n\n"
                "Send a job screenshot, file, or its full text to add that job.\n\n"
                "Buttons on each job card prepare applications, save or skip "
                "jobs, and record networking or applications."
            )
        if command == "/alerts":
            args = [part.lower() for part in parts[1:]]
            if len(args) == 1 and args[0] in {"on", "off"}:
                for channel in ("telegram", "email"):
                    job_alerts.turn(channel, args[0] == "on")
            elif (
                len(args) == 2 and args[0] in {"telegram", "email"}
                and args[1] in {"on", "off"}
            ):
                job_alerts.turn(args[0], args[1] == "on")
            elif args:
                return "Usage: /alerts [on|off] or /alerts telegram|email on|off"
            channels = job_alerts.state()
            reply = "\n".join(
                f"{channel.title()} job alerts: {'on' if on else 'off'}"
                for channel, on in channels.items()
            )
            if not emailer.configured():
                reply += "\nEmail is not set up. The README explains how."
            return reply
        if command == "/autoapply":
            from . import auto_apply
            from .main import load_config

            if len(parts) > 2 or (len(parts) == 2 and parts[1] not in {"on", "off"}):
                return "Usage: /autoapply [on|off]"
            config = load_config()
            if len(parts) == 2:
                auto_apply.turn(config, parts[1] == "on")
            state = auto_apply.overview(config, suggestions=False)
            return "\n".join([
                f"Auto apply: {'on' if state['on'] else 'off'}",
                f"{len(state['runs'])} runs; {len(state['questions'])} questions",
                "Needs attention: " + " ".join("; ".join(state["problems"]).split())
                if state["problems"] else "Greenhouse only",
            ])
        if command == "/today":
            from . import market

            items = market.daily_top()["items"]
            return market.format_digest(
                items, 0, "", more=market.inbox_count() - len(items)
            )
        if command == "/saved":
            from . import market

            return market.format_saved_jobs(market.saved_jobs())
        if command == "/applied":
            if len(parts) != 2:
                return "Usage: /applied <job_id>"
            change = mark_applied(parts[1])
            prefix = "Application saved" if change.created else "Already tracked"
            return f"✅ {prefix}: {change.job_id[:12]}"
        if command == "/contacted":
            if len(parts) != 2:
                return "Usage: /contacted <job_id>"
            change = mark_contacted(parts[1])
            return f"✅ Contact updated: {change.job_id[:12]}"
        if command == "/status":
            if len(parts) != 3:
                return "Usage: /status <job_id> <status>"
            change = set_status(parts[1], parts[2])
            return (
                f"✅ Status updated: {change.job_id[:12]} → "
                f"{change.status}"
            )
    except sqlite3.Error:
        if command == "/alerts":
            return "Job alerts are busy, try again."
        if command == "/autoapply":
            return "Auto apply is busy, try again."
        raise
    except ValueError as exc:
        return f"❌ {exc}"
    return None


def _claim_tap(callback_id: str) -> bool:
    """Return True only the first time this button press asks for a delivery."""
    connection = _connect()
    try:
        with connection:
            # Telegram drops undelivered updates after a day.
            connection.execute(
                "DELETE FROM runtime_state WHERE key LIKE 'prepare_tap:%' AND value < ?",
                ((_now() - timedelta(days=7)).isoformat(),),
            )
            return connection.execute(
                "INSERT OR IGNORE INTO runtime_state (key, value) VALUES (?, ?)",
                (f"prepare_tap:{callback_id}", _now().isoformat()),
            ).rowcount == 1
    finally:
        connection.close()


def _packet_pdf(
    packet: dict[str, Any], resume_paths: list[str]
) -> tuple[str, bytes, str]:
    """Return the resume's name and content and, when it is not the pinned one, why."""
    errors = (packet.get("resume_checks") or {}).get("errors")
    if errors:
        # Approval refuses this tailored file, so the owner must not send it either.
        path = resume_profile.application_resume_path(resume_paths)
        note = "This is your normal resume. The tailored one failed: "
        note += "; ".join(errors)[:300]
        return document_library.attachment_name(path), path.read_bytes(), note
    path = Path(str(packet.get("resume_path") or ""))
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != packet.get("resume_hash"):
        raise RuntimeError("the resume file changed")
    return document_library.attachment_name(path), content, ""


def _prepare(job_id: str, callback_id: str) -> str:
    """Prepare one application and send everything needed to apply."""
    from . import application_packets, main, market

    try:
        config = main.load_config()
        resume_paths = document_library.resume_paths(config["resume"])
        packet = application_packets.create_packet(
            job_id, resume_paths, tailoring=config.get("resume_tailoring") or {}
        )
    except Exception as exc:  # noqa: BLE001 - one bad job must not block later taps
        logging.error("telegram_prepare=failed error=%s", type(exc).__name__)
        known = isinstance(exc, (ValueError, RuntimeError))
        reason = str(exc) if known else f"{type(exc).__name__}, try again"
        return f"Not prepared, the job stays in your Inbox: {reason}"
    job_id = str(packet["job_id"])
    market.set_triage(job_id, "apply", actor="telegram")
    done = f"Application packet prepared: {job_id[:12]}"
    if not _claim_tap(callback_id):
        return done

    try:
        name, content, note = _packet_pdf(packet, resume_paths)
        notifier.send_document(name, content)
    except (RuntimeError, OSError, sqlite3.Error) as exc:
        logging.error("telegram_document=failed error=%s", type(exc).__name__)
        note = "The resume PDF could not be sent; download it from the dashboard."
    url = str(packet.get("job_url") or "")
    lines = [
        f"📝 {packet['display_title']} — {packet['company']}",
        *([note] if note else []),
        f"\n{packet['introduction']}",
        *([f"\nApply: {url}"] if url else []),
    ]
    buttons = [{"text": "📝 I applied", "callback_data": f"jr:applied:{job_id[:12]}"}]
    if url:
        buttons.insert(0, {"text": "🔗 Open job", "url": url})
    try:
        notifier.send_text(
            "\n".join(lines), reply_markup={"inline_keyboard": [buttons]}
        )
    except RuntimeError as exc:
        logging.error("telegram_prepare=undelivered error=%s", exc)
        return f"{done}. The message failed; open it in the dashboard."
    return done


def _callback_reply(data: str, callback_id: str = "") -> str | None:
    parts = data.split(":")
    if len(parts) != 3 or parts[0] != "jr":
        return None
    action, job_id = parts[1], parts[2]
    try:
        if action == "apply":
            return _prepare(job_id, callback_id)
        if action in {"save", "reject"}:
            from . import market

            result = market.set_triage(
                job_id, action,
                reason="other" if action == "reject" else None,
                actor="telegram",
            )
            return f"Decision saved: {result['job_id'][:12]} {action}"
        if action == "skip":
            from . import market

            result = market.set_triage(
                job_id,
                "reject",
                reason="other",
                actor="telegram",
            )
            return f"Skipped: {result['job_id'][:12]}"
        if action == "network":
            from . import main, market, outreach

            result = market.set_triage(
                job_id,
                "network_first",
                actor="telegram",
            )
            skills = resume_profile.saved_skills(
                main.load_config()["resume"].get(
                    "cache_path", "data/resume_profile.json"
                )
            )
            draft = outreach.draft(job_id, skills)
            lines = [draft["short_message"], *draft["contacts"]]
            if draft.get("people_search_url"):
                lines.append(draft["people_search_url"])
            for person in draft.get("referrals") or []:
                relation = f" ({person['relation']})" if person["relation"] else ""
                lines.append(f"\nYou know {person['name']}{relation}. You could send:")
                lines.append(person["message"])
            notifier.send_text("\n".join(lines))
            return f"Networking-first saved: {result['job_id'][:12]}"
        if action == "less":
            saved = dedupe.record_feedback(job_id, "irrelevant", source="telegram")
            return f"Got it — showing fewer like this ({saved[:12]})"
        if action == "applied":
            change = mark_applied(job_id)
            prefix = "Application saved" if change.created else "Already tracked"
            return f"{prefix}: {change.job_id[:12]}"
        if action.startswith("stage_"):
            stage = action.removeprefix("stage_")
            moved = advance_status(job_id, stage) if stage in VALID_STATUSES else None
            if moved is None:
                return "Not changed: the application is already past that stage."
            return f"Status updated: {moved.job_id[:12]} → {moved.status}"
        if action == "contacted":
            change = mark_contacted(job_id)
            return f"Contact updated: {change.job_id[:12]}"
        if action in {"relevant", "irrelevant"}:
            saved = dedupe.record_feedback(job_id, action)
            return f"Feedback saved: {saved[:12]} {action}"
    except ValueError as exc:
        return str(exc)
    return None


def _is_job_message(message: dict[str, Any]) -> bool:
    """Whether the owner sent a job: a photo, a file, or a long text."""
    text = message.get("text")
    return bool(message.get("photo") or message.get("document")) or (
        isinstance(text, str)
        and len(text) >= 200
        and not text.lstrip().startswith("/")
    )


def process_telegram_commands() -> int:
    """Apply supported commands from the authorized Telegram chat."""
    _, configured_chat_id = notifier.get_credentials()
    updates = notifier.fetch_updates(offset=update_offset())
    processed = 0
    for update in updates:
        update_id = update.get("update_id")
        if not isinstance(update_id, int):
            continue
        message = update.get("message") or {}
        chat_id = str((message.get("chat") or {}).get("id", ""))
        text = message.get("text")
        if chat_id == configured_chat_id and isinstance(text, str):
            reply = _command_reply(text)
            if reply is not None:
                _record_update(update_id)
                notifier.send_text(reply)
                processed += 1
        if chat_id == configured_chat_id and _is_job_message(message):
            from . import job_import

            # Only stored here: the worker's import thread downloads and reads it.
            job_import.queue_telegram(update_id, message)
            processed += 1
        callback = update.get("callback_query") or {}
        callback_message = callback.get("message") or {}
        callback_chat_id = str((callback_message.get("chat") or {}).get("id", ""))
        callback_data = callback.get("data")
        callback_id = callback.get("id")
        if (
            callback_chat_id == configured_chat_id
            and isinstance(callback_data, str)
            and isinstance(callback_id, str)
        ):
            reply = _callback_reply(callback_data, callback_id)
            # Done now: a failed reply must not repeat it or block later taps.
            _record_update(update_id)
            if reply is not None:
                try:
                    notifier.answer_callback_query(callback_id, reply)
                except RuntimeError:
                    notifier.send_text(reply)
                processed += 1
        _record_update(update_id)
    return processed


def maybe_send_stale_reminder(
    settings: dict[str, Any], *, now: datetime | None = None
) -> int:
    """Send at most one stale-application summary per configured interval."""
    if not settings.get("enabled", False):
        return 0
    interval = float(settings.get("reminder_interval_hours", 24))
    if not reminder_due(interval, now=now):
        return 0

    silent_days = int(settings.get("stale_after_days", 7))
    stale = stale_applications(silent_days, now=now)
    if not stale:
        _record_reminder_check(now=now)
        return 0

    limit = max(1, int(settings.get("max_reminders_per_message", 10)))
    lines = [
        f"📋 Application follow-up: {len(stale)} silent for "
        f"{silent_days}+ days"
    ]
    for application in stale[:limit]:
        lines.append(
            "• {title} — {company} [{status}] · 🆔 {job_id}".format(
                title=application["title"],
                company=application["company"],
                status=application["status"],
                job_id=application["job_id"][:12],
            )
        )
        lines.append(
            f'Follow-up: "Hello, I applied for the {application["title"]} role '
            f'at {application["company"]} and I am still interested. Is there '
            'an update on the timeline?"'
        )
    if len(stale) > limit:
        lines.append(f"…and {len(stale) - limit} more")
    notifier.send_text("\n".join(lines))
    _record_reminder_check(now=now)
    return len(stale)


def run_automation(settings: dict[str, Any]) -> int:
    """Send the daily reminder without blocking scraping."""
    if not settings.get("enabled", False):
        return 0
    try:
        return maybe_send_stale_reminder(settings)
    except (RuntimeError, ValueError, sqlite3.Error) as exc:
        logging.error("application_reminder=failed error=%s", exc)
        return 0
