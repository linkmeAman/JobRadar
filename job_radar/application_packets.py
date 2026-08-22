"""Deterministic, evidence-backed application preparation."""

from __future__ import annotations

import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from . import (
    application_tracker,
    auto_apply,
    dedupe,
    document_library,
    market,
    resume_profile,
    storage,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connection() -> sqlite3.Connection:
    return storage.connect(dedupe.DATABASE_PATH)


def _pattern(term: str) -> re.Pattern[str]:
    aliases = market.TAXONOMY.get(term, ("", (term,)))[1]
    return re.compile("|".join(rf"(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9])" for alias in aliases), re.I)


def _excerpt(text: str, match: re.Match[str]) -> str:
    start = max(0, text.rfind("\n", 0, match.start()))
    end = text.find("\n", match.end())
    if end < 0:
        end = min(len(text), match.end() + 180)
    return " ".join(text[start:end].strip().split())[:300]


def _resume_text(paths: str | Iterable[str]) -> str:
    values = [paths] if isinstance(paths, str) else list(paths)
    return "\n".join(resume_profile._extract_text(Path(value).expanduser()) for value in values)


def _classify(term: str, resume_text: str, reviewed_keywords: set[str]) -> tuple[str, str, bool]:
    match = _pattern(term).search(resume_text)
    if match:
        return "supported", _excerpt(resume_text, match), True
    if term in reviewed_keywords:
        return "supported", f"Reviewed document keyword: {term}", True
    category = market.TAXONOMY.get(term, ("", ()))[0]
    for related, (related_category, _aliases) in market.TAXONOMY.items():
        if related != term and related_category == category:
            related_match = _pattern(related).search(resume_text)
            if related_match:
                return "related", _excerpt(resume_text, related_match), False
    return "missing", "", False


def create_packet(job_id_or_prefix: str, resume_paths: str | Iterable[str], *, resume_version: str | None = None) -> dict[str, Any]:
    """Create one idempotent draft using only verifiable local evidence."""
    job_id = market.resolve_market_job_id(job_id_or_prefix)
    connection = _connection()
    try:
        existing = connection.execute("SELECT packet_id FROM application_packets WHERE job_id=?", (job_id,)).fetchone()
        if existing:
            return get_packet(str(existing[0]))
        job = connection.execute("SELECT title,company FROM market_jobs WHERE job_id=?", (job_id,)).fetchone()
        requirements = connection.execute(
            """SELECT normalized_term,requirement_type FROM job_requirements
               WHERE job_id=? ORDER BY CASE requirement_type WHEN 'required' THEN 0 WHEN 'preferred' THEN 1 ELSE 2 END,normalized_term""",
            (job_id,),
        ).fetchall()
    finally:
        connection.close()
    if not job:
        raise ValueError("unknown market job")
    text = _resume_text(resume_paths)
    reviewed = {value.lower() for value in document_library.active_keywords()}
    packet_id = uuid.uuid4().hex
    now = _now()
    classified = [(term, kind, *_classify(str(term), text, reviewed)) for term, kind in requirements]
    supported = [term for term, _kind, status, _excerpt_value, confirmed in classified if status == "supported" and confirmed]
    introduction = (
        f"I am applying for {job[0]} at {job[1]}. My relevant experience includes "
        + ", ".join(supported[:4])
        + "."
        if supported else f"I am applying for {job[0]} at {job[1]}."
    )
    checklist = ["Review every evidence mapping", "Confirm the selected resume version", "Verify location and work authorization", "Review the original job listing before submission"]
    connection = _connection()
    try:
        with connection:
            connection.execute(
                """INSERT INTO application_packets
                   (packet_id,job_id,status,resume_version,extractor_version,introduction,checklist,created_at,updated_at)
                   VALUES (?,?,'draft',?,?,?,?,?,?)""",
                (packet_id, job_id, resume_version, market.EXTRACTOR_VERSION, introduction, json.dumps(checklist), now, now),
            )
            for term, kind, evidence_status, evidence_excerpt, confirmed in classified:
                connection.execute(
                    """INSERT INTO application_packet_items
                       (packet_id,normalized_term,requirement_type,evidence_status,evidence_excerpt,confirmed,updated_at)
                       VALUES (?,?,?,?,?,?,?)""",
                    (packet_id, term, kind, evidence_status, evidence_excerpt, int(confirmed), now),
                )
    finally:
        connection.close()
    return get_packet(packet_id)


def get_packet(packet_id_or_job_id: str) -> dict[str, Any]:
    connection = _connection()
    try:
        cursor = connection.execute(
            """SELECT p.packet_id,p.job_id,p.status,p.resume_version,p.extractor_version,
                      p.introduction,p.checklist,p.created_at,p.updated_at,p.approved_at,
                      p.submitted_at,m.title,m.company,m.job_url
               FROM application_packets p JOIN market_jobs m ON m.job_id=p.job_id
               WHERE p.packet_id=? OR p.job_id=?""",
            (packet_id_or_job_id, packet_id_or_job_id),
        )
        row = cursor.fetchone()
        if not row:
            raise ValueError("application packet not found")
        columns = [item[0] for item in cursor.description or []]
        packet = dict(zip(columns, row))
        items_cursor = connection.execute(
            """SELECT item_id,normalized_term,requirement_type,evidence_status,
                      evidence_excerpt,confirmed,updated_at
               FROM application_packet_items WHERE packet_id=?
               ORDER BY CASE requirement_type WHEN 'required' THEN 0 WHEN 'preferred' THEN 1 ELSE 2 END,normalized_term""",
            (packet["packet_id"],),
        )
        item_columns = [item[0] for item in items_cursor.description or []]
        packet["items"] = [dict(zip(item_columns, value)) for value in items_cursor.fetchall()]
        for item in packet["items"]:
            item["confirmed"] = bool(item["confirmed"])
        packet["checklist"] = json.loads(packet["checklist"] or "[]")
        return packet
    finally:
        connection.close()


def update_packet(packet_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Update editable packet text and evidence confirmations while still draft."""
    packet = get_packet(packet_id)
    if packet["status"] != "draft":
        raise ValueError("only draft packets can be edited")
    introduction = payload.get("introduction")
    if introduction is not None and len(str(introduction)) > 2000:
        raise ValueError("introduction must be 2000 characters or fewer")
    now = _now()
    connection = _connection()
    try:
        with connection:
            if introduction is not None:
                connection.execute("UPDATE application_packets SET introduction=?,updated_at=? WHERE packet_id=?", (str(introduction), now, packet_id))
            for item in payload.get("items", []):
                if not isinstance(item, dict) or "item_id" not in item:
                    raise ValueError("packet items require item_id")
                status = str(item.get("evidence_status", "")).strip().lower()
                if status not in {"supported", "related", "missing"}:
                    raise ValueError("invalid evidence status")
                excerpt = str(item.get("evidence_excerpt", ""))[:500]
                confirmed = item.get("confirmed", False)
                if not isinstance(confirmed, bool):
                    raise ValueError("confirmed must be true or false")
                if status == "supported" and confirmed and not excerpt.strip():
                    raise ValueError("confirmed support requires an evidence excerpt")
                connection.execute(
                    """UPDATE application_packet_items SET evidence_status=?,evidence_excerpt=?,confirmed=?,updated_at=?
                       WHERE packet_id=? AND item_id=?""",
                    (status, excerpt, int(confirmed), now, packet_id, int(item["item_id"])),
                )
            connection.execute("UPDATE application_packets SET updated_at=? WHERE packet_id=?", (now, packet_id))
    finally:
        connection.close()
    return get_packet(packet_id)


def approve_packet(packet_id: str) -> dict[str, Any]:
    """Approve once and only then hand the job to the durable worker queue."""
    packet = get_packet(packet_id)
    if packet["status"] in {"approved", "queued", "submitted"}:
        return packet
    if packet["status"] != "draft":
        raise ValueError("packet cannot be approved")
    now = _now()
    connection = _connection()
    try:
        with connection:
            connection.execute("UPDATE application_packets SET status='approved',approved_at=?,updated_at=? WHERE packet_id=?", (now, now, packet_id))
    finally:
        connection.close()
    auto_apply.queue_job(packet["job_id"], source="packet_approval")
    connection = _connection()
    try:
        with connection:
            connection.execute("UPDATE application_packets SET status='queued',updated_at=? WHERE packet_id=?", (_now(), packet_id))
    finally:
        connection.close()
    return get_packet(packet_id)


def mark_manually_submitted(job_id_or_prefix: str, *, channel: str = "cold") -> dict[str, Any]:
    job_id = market.resolve_market_job_id(job_id_or_prefix)
    change = application_tracker.mark_applied(job_id, channel=channel)
    now = _now()
    connection = _connection()
    try:
        with connection:
            row = connection.execute("SELECT packet_id FROM application_packets WHERE job_id=?", (job_id,)).fetchone()
            packet_id = str(row[0]) if row else None
            if packet_id:
                connection.execute("UPDATE application_packets SET status='submitted',submitted_at=?,updated_at=? WHERE packet_id=?", (now, now, packet_id))
                connection.execute("UPDATE applications SET packet_id=? WHERE job_id=?", (packet_id, job_id))
    finally:
        connection.close()
    return {"job_id": change.job_id, "application_status": change.status, "packet_id": packet_id}
