"""Record applications found in the owner's mail; ask when it is not clear.

Each mail is handled once: its key is stored only after its record or message
exists, and a crash in between repeats the mail, which changes nothing.
"""

from __future__ import annotations

import logging
import sqlite3
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import pandas as pd

from . import (
    application_packets,
    application_tracker,
    dedupe,
    funnel,
    notifier,
    scrape_state,
    storage,
)
from .sources import mail_alerts

MATCH_DAYS = 90
_MAX_MESSAGE = 3900
_MAX_BUTTONS = 10


@dataclass(frozen=True)
class Decision:
    """What one mail means: record, add, already, ask, suggest, or none."""

    outcome: str
    label: str = ""
    job_id: str = ""
    status: str = ""
    reason: str = ""


def _connection() -> sqlite3.Connection:
    if not dedupe.DATABASE_PATH.exists():
        storage.connect(dedupe.DATABASE_PATH).close()
    connection = storage.connect(dedupe.DATABASE_PATH, read_only=True)
    connection.row_factory = sqlite3.Row
    return connection


def _when(event: dict[str, Any]) -> datetime:
    now = datetime.now(timezone.utc)
    return min(now, datetime.fromisoformat(event["at"])) if event["at"] else now


def _time(value: Any) -> datetime:
    return pd.to_datetime(value, utc=True).to_pydatetime()


def _label(title: Any, company: Any) -> str:
    return f"{str(title or 'Untitled role')[:90]} — {str(company or 'Unknown')[:60]}"


def _mentions(event: dict[str, Any]) -> str:
    """Return the sender and subject as spaced words, to look for a company in."""
    return f" {dedupe.normalize_company(f'{event["sender"]} {event["subject"]}')} "


def _titles(value: Any, company: Any) -> tuple[str, str]:
    """Return the exact and the simplified form used to compare titles."""
    return (
        dedupe.normalize_title(value),
        dedupe.normalize_title(application_packets.clean_title(value, company)),
    )


_JOBS = """SELECT m.job_id, m.title, m.company, m.job_url, m.first_seen_at,
                  m.last_seen_at, a.status, a.applied_at
           FROM market_jobs m LEFT JOIN applications a ON a.job_id = m.job_id"""


def _linked(connection: sqlite3.Connection, links: Iterable[str]) -> list[sqlite3.Row]:
    urls = list(links)
    ids = [dedupe.job_id_for(pd.Series({"job_url": url})) for url in urls]
    marks = ",".join("?" * len(urls))
    return connection.execute(
        f"{_JOBS} WHERE m.job_id IN ({marks}) OR m.job_url IN ({marks})", [*ids, *urls]
    ).fetchall()


def _applied_lately(
    connection: sqlite3.Connection, company: str, sent: datetime
) -> bool:
    """Whether this company's receipt belongs to an application already recorded."""
    return any(
        abs(_time(applied_at) - sent) <= timedelta(days=3)
        for (name, applied_at) in connection.execute(
            """SELECT s.company, a.applied_at FROM applications a
               JOIN seen_jobs s ON s.job_id = a.job_id WHERE a.status != 'planned'"""
        )
        if dedupe.normalize_company(name) == company
    )


def _confirmation(connection: sqlite3.Connection, event: dict[str, Any]) -> Decision:
    label = _label(event["title"], event["company"])
    if event["unsure"]:
        return Decision("ask", reason="It may not be a finished application.")
    company = dedupe.normalize_company(event["company"])
    title, simple = _titles(event["title"], event["company"])

    def recorded(rows: list[sqlite3.Row]) -> bool:
        return any(row["status"] not in {None, "planned"} for row in rows)

    hits = _linked(connection, event["links"])
    mailed = {dedupe.normalize_job_url(row["job_url"]) for row in hits}
    if hits and len(mailed | set(event["job_links"])) == 1:
        if company and any(
            dedupe.normalize_company(row["company"]) != company for row in hits
        ):
            return Decision("ask", reason="Its link and its company do not agree.")
    else:
        # Mails also link similar jobs, so a link alone proves nothing here.
        hits = [
            row for row in hits
            if company and title
            and dedupe.normalize_company(row["company"]) == company
            and _titles(row["title"], row["company"])[0] == title
        ]
    if not hits and company and title:
        known = connection.execute(
            f"{_JOBS} WHERE m.normalized_company = ?", (company,)
        ).fetchall()
        same = [
            row for row in known if _titles(row["title"], row["company"])[0] == title
        ]
        sent = _when(event)
        hits = [
            row for row in same
            if _time(row["last_seen_at"]) >= sent - timedelta(days=MATCH_DAYS)
            and _time(row["first_seen_at"]) <= sent + timedelta(days=7)
        ]
        if not hits and recorded(same):
            return Decision("already")
        if not hits and any(
            _titles(row["title"], row["company"])[1] == simple for row in known
        ):
            return Decision("ask", reason="A stored job looks similar, not the same.")
        if not hits and event["provider"] in mail_alerts.HIRING_SYSTEMS and (
            f" {company} " not in _mentions(event)
        ):
            return Decision("ask", reason="Its sender does not name the same company.")
        if not hits:
            return Decision("add", label)
    if recorded(hits):
        return Decision("already")
    if len(hits) == 1:
        row = hits[0]
        return Decision("record", _label(row["title"], row["company"]), row["job_id"])
    if hits:
        return Decision("ask", reason=f"{len(hits)} stored jobs match it.")
    if company and not title and _applied_lately(connection, company, _when(event)):
        return Decision("already")
    return Decision("ask", reason="Its company or job title is not clear.")


def _progress(connection: sqlite3.Connection, event: dict[str, Any]) -> Decision:
    """Find the one recorded application a rejection or interview is about."""
    rows = connection.execute(
        """SELECT a.job_id, a.status, a.applied_at, s.title, s.company
           FROM applications a JOIN seen_jobs s ON s.job_id = a.job_id
           WHERE a.status != 'planned'"""
    ).fetchall()
    stated = dedupe.normalize_company(event["company"])
    linked = {row["job_id"] for row in _linked(connection, event["links"])}
    hits = [
        row for row in rows
        if row["job_id"] in linked
        and (not stated or dedupe.normalize_company(row["company"]) == stated)
    ]
    if not hits:
        for row in rows:
            name = dedupe.normalize_company(row["company"])
            if name and (
                name == stated if stated else f" {name} " in _mentions(event)
            ):
                hits.append(row)
    if event["title"]:
        titles = _titles(event["title"], event["company"])
        hits = [
            row for row in hits
            if _titles(row["title"], row["company"])[1] == titles[1]
        ]
    status = "rejected" if event["kind"] == "rejection" else event["stage"]
    if (
        len(hits) != 1
        or _time(hits[0]["applied_at"]) > _when(event) + timedelta(days=1)
        or not funnel.advances(hits[0]["status"], status)
    ):
        return Decision("none")
    row = hits[0]
    return Decision(
        "suggest", _label(row["title"], row["company"]), row["job_id"], status
    )


def decide(event: dict[str, Any]) -> Decision:
    """Decide what a mail means without changing anything."""
    connection = _connection()
    try:
        if event["kind"] == "confirmation":
            return _confirmation(connection, event)
        return _progress(connection, event)
    finally:
        connection.close()


def _store(event: dict[str, Any], decision: Decision) -> str:
    """Make sure the job has the stored form an application needs."""
    from . import job_import

    fields = {
        "title": event["title"], "company": event["company"], "location": "",
        "url": event["job_links"][0] if len(event["job_links"]) == 1 else "",
    }
    if decision.job_id:
        connection = _connection()
        try:
            if connection.execute(
                "SELECT 1 FROM seen_jobs WHERE job_id = ?", (decision.job_id,)
            ).fetchone():
                return decision.job_id
            # Only matched jobs are in seen_jobs; the owner applied to this one anyway.
            job = connection.execute(
                f"{_JOBS} WHERE m.job_id = ?", (decision.job_id,)
            ).fetchone()
        finally:
            connection.close()
        fields |= {
            "title": job["title"], "company": job["company"],
            "url": job["job_url"] or "",
        }
    # No alert, packet, or automation: those belong to the import that follows this.
    job_id, _note, _years = job_import._add_job(
        {"import_id": "", "job_id": None, "text": "",
         "created_at": _when(event).isoformat()},
        fields,
    )
    if decision.job_id and job_id != decision.job_id:
        raise ValueError("the stored job could not be matched")
    return job_id


def _record(event: dict[str, Any], decision: Decision) -> Decision:
    try:
        job_id = _store(event, decision)
    except (RuntimeError, ValueError) as exc:
        return Decision("ask", reason=f"It could not be recorded: {str(exc)[:200]}")
    when = _when(event)
    application_packets.mark_manually_submitted(
        job_id, channel=event["provider"], when=when
    )
    application_tracker.advance_status(job_id, "submitted", now=when)  # From planned.
    connection = storage.connect(dedupe.DATABASE_PATH)
    try:
        with connection:
            # It is no longer news, so never alert it.
            connection.execute(
                """UPDATE seen_jobs SET expired_at = CURRENT_TIMESTAMP
                   WHERE job_id = ? AND notified_at IS NULL AND expired_at IS NULL""",
                (job_id,),
            )
    finally:
        connection.close()
    return decision


def _handled(event: dict[str, Any]) -> bool:
    return scrape_state.get_runtime_value(f"mail_event:{event['key']}") is not None


def _mark(event: dict[str, Any], outcome: str) -> None:
    scrape_state.set_runtime_value(f"mail_event:{event['key']}", outcome)


def _question(event: dict[str, Any], decision: Decision) -> str:
    return (
        f"❓ {event['subject']}\n{decision.reason} Nothing was recorded.\n"
        f"{event['link']}"
    ).strip()


def _button(decision: Decision) -> dict[str, str]:
    stage = decision.status.replace("_", " ")
    return {
        "text": f"Set to {stage}: {decision.label}"[:60],
        "callback_data": f"jr:stage_{decision.status}:{decision.job_id[:12]}",
    }


def process(events: list[dict[str, Any]]) -> None:
    """Record or ask about each new mail; raise if Telegram refuses a message."""
    recorded: list[str] = []
    for event in events:
        if _handled(event):
            continue
        try:
            decision = decide(event)
            if decision.outcome in {"record", "add"}:
                decision = _record(event, decision)
        except (LookupError, TypeError, ValueError) as exc:
            # One odd mail must not fail this search and every later one.
            logging.error("mail_application=failed error=%s", type(exc).__name__)
            decision = Decision("ask", reason="It could not be read automatically.")
        if decision.outcome in {"record", "add"}:
            recorded.append(decision.label)
        elif decision.outcome == "ask":
            notifier.send_text(
                f"{_question(event, decision)}\n"
                'If you applied, press "I applied" on the job, or send me the job.'
            )
        elif decision.outcome == "suggest":
            notifier.send_text(
                f"📬 {event['subject']}\nThis looks like news about {decision.label}.\n"
                f"{event['link']}".strip(),
                reply_markup={"inline_keyboard": [[_button(decision)]]},
            )
        elif decision.outcome == "none":
            mail_alerts.add_reply(event)
            continue
        _mark(event, decision.outcome)
    for start in range(0, len(recorded), 20):
        notifier.send_text(
            "\n".join([
                "✅ Applications recorded from your mail:",
                *(f"• {label}" for label in recorded[start : start + 20]),
            ])
        )


def backfill(days: int, *, dry_run: bool = False) -> Counter[tuple[str, str]]:
    """Apply the same rules once to older mail and send one summary."""
    events, unread = mail_alerts.application_events(days)
    counts: Counter[tuple[str, str]] = Counter()
    if unread:
        counts["mail", "unreadable"] = unread
    added: set[tuple[str, ...]] = set()
    recorded: list[str] = []
    questions: list[tuple[dict[str, Any], str]] = []
    suggestions: dict[str, tuple[dict[str, Any], Decision]] = {}
    for event in events:
        if _handled(event):
            counts[event["provider"], "handled_before"] += 1
            continue
        decision = decide(event)
        if decision.outcome in {"record", "add"}:
            if dry_run:
                job = (decision.job_id or decision.label.casefold(),)
                if job in added:
                    decision = Decision("already")
                added.add(job)
            else:
                decision = _record(event, decision)
        counts[event["provider"], decision.outcome] += 1
        if dry_run:
            continue
        if decision.outcome in {"record", "add"}:
            recorded.append(decision.label)
        elif decision.outcome == "ask":
            questions.append((event, _question(event, decision)))
        elif decision.outcome == "suggest":
            suggestions[decision.job_id] = (event, decision)  # The newest mail wins.
        if decision.outcome in {"record", "add", "already"}:
            _mark(event, decision.outcome)
    if dry_run:
        return counts

    totals = Counter()
    for (_provider, outcome), count in counts.items():
        totals[outcome] += count
    text = (
        f"📬 Application mail of the last {days} days: "
        f"{totals['record'] + totals['add']} recorded, {totals['already']} already "
        f"known, {len(questions)} unclear, {len(suggestions)} with news."
    )
    shown: list[dict[str, Any]] = []
    buttons: list[list[dict[str, str]]] = []
    for event, decision in list(suggestions.values())[:_MAX_BUTTONS]:
        buttons.append([_button(decision)])
        shown.append(event)
    for event, question in questions:
        if len(text) + len(question) > _MAX_MESSAGE - 700:
            break
        text += f"\n\n{question}"
        shown.append(event)
    left = len(questions) + len(suggestions) - len(shown)
    if left:
        text += f"\n\n{left} more: run the command again to see them."
    for position, label in enumerate(recorded):
        if len(text) + len(label) > _MAX_MESSAGE:
            text += f"\n…and {len(recorded) - position} more"
            break
        text += f"\n✅ {label}" if position else f"\n\n✅ {label}"
    notifier.send_text(
        text, reply_markup={"inline_keyboard": buttons} if buttons else None
    )
    for event in shown:
        _mark(event, "asked")
    return counts
