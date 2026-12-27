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
    resume_builder,
    resume_profile,
    storage,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connection() -> sqlite3.Connection:
    return storage.connect(dedupe.DATABASE_PATH)


_MIN_RESUME_WORDS = 30
_INTRO_SKILL_LIMIT = 4
_KIND_ORDER = {"required": 0, "preferred": 1}
_PLACEHOLDER = resume_builder.PLACEHOLDER
_TITLE_NOISE = re.compile(
    r"\s*[(\[][^)\]]*\b(?:remote|hybrid|on-?site|wfh|urgent|hiring|immediate)\b"
    r"[^)\]]*[)\]]",
    re.I,
)
_TITLE_TAIL = re.compile(
    r"\s+[-–|:]\s+[^-–|:]*\b(?:urgent|hiring|immediate joiner|apply now)\b.*$",
    re.I,
)
SEARCH_KEYWORD_ONLY = "Search keyword only; not found in the resume text."


def _excerpt(text: str, match: re.Match[str]) -> str:
    start = max(0, text.rfind("\n", 0, match.start()))
    end = text.find("\n", match.end())
    if end < 0:
        end = min(len(text), match.end() + 180)
    return " ".join(text[start:end].strip().split())[:300]


def _resume_text(path: Path) -> str:
    text = resume_profile._extract_text(path)
    if len(re.findall(r"[A-Za-z]{2,}", text)) < _MIN_RESUME_WORDS:
        raise ValueError(
            "the application resume has no readable text; export a text-based PDF "
            "instead of a scanned image"
        )
    return text


def _classify(
    term: str, resume_text: str, search_keywords: set[str]
) -> tuple[str, str, bool]:
    """Map one requirement to resume evidence; humans confirm every match."""
    match = market.term_pattern(term).search(resume_text)
    if match:
        return "supported", _excerpt(resume_text, match), False
    if term in search_keywords:
        # A search keyword says what to look for, not what the candidate has done.
        return "related", SEARCH_KEYWORD_ONLY, False
    category = market.TAXONOMY.get(term, ("", ()))[0]
    for related, (related_category, _aliases) in market.TAXONOMY.items():
        if related != term and related_category == category:
            related_match = market.term_pattern(related).search(resume_text)
            if related_match:
                return "related", _excerpt(resume_text, related_match), False
    return "missing", "", False


_ROLE_WORD = re.compile(
    r"\b(engineer|developer|programmer|architect|scientist|sre|devops|devsecops|"
    r"analyst|designer|manager|lead|intern|consultant|specialist|administrator)\b",
    re.I,
)
_URL_PART = re.compile(r"https?://|www\.|^\S+\.(?:com|ai|io|co|org|net|dev|app|in)\b", re.I)
_NOISE_PART = re.compile(
    r"^(?:remote|hybrid|on-?site|onsite|full[- ]?time|part[- ]?time|contract(?:or)?|"
    r"freelance|internship|worldwide|global|anywhere|visa|relocation)\b"
    r"|\bremote\b|\bfull[- ]?time\b|[$€£₹]|\b\d+\s?k\b|\bbonus\b|\bsalary\b|\bequity\b",
    re.I,
)


def clean_title(value: Any, company: Any = "") -> str:
    """Return just the role from a listing title, for employer-facing text.

    Listing titles often carry the company, links, location, salary, or a skill
    list ("Acme | https://acme.ai | Backend Engineer | Remote | Full-time").
    """
    title = " ".join(str(value or "").split())
    title = _TITLE_TAIL.sub("", _TITLE_NOISE.sub("", title))
    employer = " ".join(str(company or "").split()).lower()
    if "|" in title:
        parts = [part.strip(" -–:!") for part in title.split("|")]
        parts = [
            part for part in parts
            if part
            and not _URL_PART.search(part)
            and part.lower() != employer
            and not _NOISE_PART.search(part)
            and len(part.split()) <= 8
        ]
        title = next((part for part in parts if _ROLE_WORD.search(part)), parts[0] if parts else "")
    pieces = [piece.strip() for piece in re.split(r"\s+[-–]\s+", title) if piece.strip()]
    if len(pieces) > 1 and employer and pieces[0].lower() == employer:
        pieces = pieces[1:]
    if pieces:
        head, tail = pieces[0], pieces[1:]
        # Keep a short qualifier ("Application Platform"); drop skill lists,
        # salaries, and long fragments.
        kept = [
            piece for piece in tail
            if "," not in piece and not _NOISE_PART.search(piece) and len(piece.split()) <= 4
        ]
        title = " - ".join([head, *kept[:1]])
    title = title.strip(" -–|:!")
    return title if len(title) <= 80 else title[:80].rsplit(" ", 1)[0]


def _clean_title(value: Any, company: Any = "") -> str:
    return clean_title(value, company)


def join_names(names: list[str]) -> str:
    if len(names) <= 2:
        return " and ".join(names)
    return ", ".join(names[:-1]) + f", and {names[-1]}"


def _introduction(title: Any, company: Any, supported: list[str]) -> str:
    """Draft a plain introduction that names only resume-backed skills."""
    role = _clean_title(title, company)
    employer = " ".join(str(company or "").split())
    target = f"the {role} role" if role else "this role"
    sentence = f"I am applying for {target}" + (
        f" at {employer}." if employer else "."
    )
    names = [market.display_name(term) for term in supported[:_INTRO_SKILL_LIMIT]]
    if names:
        sentence += f" My resume includes experience with {join_names(names)}."
    return sentence


def _requirements(
    connection: sqlite3.Connection, job_id: str, description: Any
) -> list[tuple[str, str]]:
    """Use the current extractor when the description is stored locally."""
    extracted = market.extract_requirements(description)
    if extracted:
        rows = [
            (str(item["normalized_term"]), str(item["requirement_type"]))
            for item in extracted
        ]
    else:
        rows = [
            (str(term), str(kind))
            for term, kind in connection.execute(
                "SELECT normalized_term,requirement_type FROM job_requirements"
                " WHERE job_id=?",
                (job_id,),
            ).fetchall()
        ]
    return sorted(rows, key=lambda row: (_KIND_ORDER.get(row[1], 2), row[0]))


def _rebuildable(
    connection: sqlite3.Connection,
    job_id: str,
    existing: tuple[Any, ...],
    resume_hash: str,
) -> bool:
    """Whether a stored packet no longer reflects the resume it would upload."""
    _packet_id, status, stored_hash, extractor_version = existing
    if status == "draft":
        return (
            stored_hash != resume_hash
            or extractor_version != market.EXTRACTOR_VERSION
        )
    if status not in {"approved", "queued"} or stored_hash == resume_hash:
        return False
    queue = connection.execute(
        "SELECT status FROM application_queue WHERE job_id=?", (job_id,)
    ).fetchone()
    # Never pull an approval out from under an active or finished submission.
    return not queue or queue[0] in {"needs_review", "failed", "cancelled"}


def create_packet(
    job_id_or_prefix: str,
    resume_paths: str | Iterable[str],
    *,
    resume_version: str | None = None,
    tailoring: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Create one idempotent draft using only verifiable local evidence.

    Evidence comes only from the resume file that will be uploaded, and the
    packet records that file's path and hash. With tailoring enabled, that file
    is a per-job resume built from verified facts. A packet prepared against a
    different resume is rebuilt as a fresh draft unless a submission is active
    or done.
    """
    job_id = market.resolve_market_job_id(job_id_or_prefix)
    tailoring_settings = resume_builder.settings_with_defaults(tailoring)
    tailored: dict[str, Any] | None = None
    if tailoring is not None and tailoring_settings["enabled"]:
        tailored = resume_builder.build_for_job(job_id, tailoring_settings)
        resume_path = Path(tailored["path"])
        resume_hash = str(tailored["resume_hash"])
    else:
        configured = [resume_paths] if isinstance(resume_paths, str) else list(resume_paths)
        resume_path = resume_profile.application_resume_path(configured)
        resume_hash = resume_profile.file_hash(resume_path)
    connection = _connection()
    try:
        existing = connection.execute(
            "SELECT packet_id,status,resume_hash,extractor_version"
            " FROM application_packets WHERE job_id=?",
            (job_id,),
        ).fetchone()
        if existing and not _rebuildable(connection, job_id, existing, resume_hash):
            return get_packet(str(existing[0]))
        job = connection.execute("SELECT title,company,description FROM market_jobs WHERE job_id=?", (job_id,)).fetchone()
        requirements = _requirements(connection, job_id, job[2]) if job else []
    finally:
        connection.close()
    if not job:
        raise ValueError("unknown market job")
    # Bullets come first so an excerpt cites real work before the skills line.
    text = str(tailored["evidence"]) if tailored else _resume_text(resume_path)
    checks = (
        {key: tailored[key] for key in ("errors", "warnings", "coverage")}
        if tailored else {}
    )
    search_keywords = {value.lower() for value in document_library.active_keywords()}
    packet_id = str(existing[0]) if existing else uuid.uuid4().hex
    now = _now()
    classified = [(term, kind, *_classify(term, text, search_keywords)) for term, kind in requirements]
    supported = [term for term, kind, status, _excerpt_value, _confirmed in classified if status == "supported" and kind in _KIND_ORDER]
    introduction = _introduction(job[0], job[1], supported)
    checklist = ["Confirm or downgrade every matched requirement", "Confirm the selected resume version", "Verify location and work authorization", "Review the original job listing before submission"]
    version = resume_version or (
        str(tailored["version"])
        if tailored
        else document_library.attachment_name(resume_path)
    )
    connection = _connection()
    try:
        with connection:
            if existing:
                connection.execute("DELETE FROM application_packet_items WHERE packet_id=?", (packet_id,))
                connection.execute(
                    """UPDATE application_packets SET status='draft',resume_version=?,resume_hash=?,
                       resume_path=?,resume_checks=?,extractor_version=?,introduction=?,checklist=?,
                       updated_at=?,approved_at=NULL
                       WHERE packet_id=?""",
                    (version, resume_hash, str(resume_path), json.dumps(checks), market.EXTRACTOR_VERSION, introduction, json.dumps(checklist), now, packet_id),
                )
            else:
                connection.execute(
                    """INSERT INTO application_packets
                       (packet_id,job_id,status,resume_version,resume_hash,resume_path,resume_checks,
                        extractor_version,introduction,checklist,created_at,updated_at)
                       VALUES (?,?,'draft',?,?,?,?,?,?,?,?,?)""",
                    (packet_id, job_id, version, resume_hash, str(resume_path), json.dumps(checks), market.EXTRACTOR_VERSION, introduction, json.dumps(checklist), now, now),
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


def approval_problems(packet: dict[str, Any]) -> list[str]:
    """Return every reason a draft is not ready to be approved for submission."""
    problems: list[str] = []
    if not packet.get("resume_hash"):
        problems.append("the packet is not tied to a resume file; prepare it again")
    for error in (packet.get("resume_checks") or {}).get("errors", []):
        problems.append(f"tailored resume check failed: {error}")
    unconfirmed = [
        market.display_name(item["normalized_term"])
        for item in packet["items"]
        if item["evidence_status"] == "supported" and not item["confirmed"]
    ]
    if unconfirmed:
        problems.append(
            "confirm or downgrade each matched requirement: " + ", ".join(unconfirmed)
        )
    introduction = str(packet.get("introduction") or "")
    placeholder = _PLACEHOLDER.search(introduction)
    if placeholder:
        problems.append(f"the introduction contains a placeholder: {placeholder.group(0)}")
    confirmed = {
        item["normalized_term"]
        for item in packet["items"]
        if item["evidence_status"] == "supported" and item["confirmed"]
    }
    unbacked = [
        market.display_name(term)
        for term in market.TAXONOMY
        if term not in confirmed and market.term_pattern(term).search(introduction)
    ]
    if unbacked:
        problems.append(
            "the introduction names skills without confirmed resume evidence: "
            + ", ".join(unbacked)
        )
    return problems


def get_packet(packet_id_or_job_id: str) -> dict[str, Any]:
    connection = _connection()
    try:
        cursor = connection.execute(
            """SELECT p.packet_id,p.job_id,p.status,p.resume_version,p.resume_hash,
                      p.resume_path,p.resume_checks,p.extractor_version,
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
        packet["resume_checks"] = json.loads(packet["resume_checks"] or "{}")
        packet["display_title"] = clean_title(packet["title"], packet["company"])
        for item in packet["items"]:
            item["display_name"] = market.display_name(item["normalized_term"])
        packet["approval_problems"] = (
            approval_problems(packet) if packet["status"] == "draft" else []
        )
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


def _queue_approved(packet: dict[str, Any], settings: dict[str, Any]) -> str | None:
    """Queue an approved packet when safe; otherwise say what the owner must do."""
    job_id = packet["job_id"]
    link = str(packet.get("job_url") or "")
    backend = str((settings.get("autonomous") or {}).get("backend", "webhook"))
    if backend.strip().lower() == "playwright" and not (
        auto_apply.form_filler_supports(link, settings)
    ):
        return f"Approved. Apply by hand, this site has no form filler: {link}".strip()
    connection = _connection()
    try:
        row = connection.execute(
            "SELECT status FROM application_queue WHERE job_id=?", (job_id,)
        ).fetchone()
        applied = connection.execute(
            "SELECT 1 FROM applications WHERE job_id=? AND status!='planned'", (job_id,)
        ).fetchone()
    finally:
        connection.close()
    if applied:
        return "Not queued: you already applied to this job."
    if row and row[0] in {"needs_review", "failed", "cancelled"}:
        if auto_apply.submission_may_have_started(job_id):
            return (
                "Not queued again: this application may already have been sent. "
                f"Check it by hand: {link}"
            ).strip()
        auto_apply.retry_job(job_id)
    elif not row:
        auto_apply.queue_job(job_id, source="packet_approval")
    return None


def approve_packet(packet_id: str, settings: dict[str, Any]) -> dict[str, Any]:
    """Approve once and only then hand the job to the durable worker queue.

    ``settings`` is the ``applications`` configuration. The returned ``notice``
    is set when the packet was approved but not queued.
    """
    packet = get_packet(packet_id)
    if packet["status"] == "submitted":
        return {**packet, "notice": None}
    if packet["status"] not in {"draft", "approved", "queued"}:
        raise ValueError("packet cannot be approved")
    now = _now()
    if packet["status"] == "draft":
        problems = approval_problems(packet)
        if problems:
            raise ValueError("packet is not ready to approve: " + "; ".join(problems))
        connection = _connection()
        try:
            with connection:
                connection.execute("UPDATE application_packets SET status='approved',approved_at=?,updated_at=? WHERE packet_id=?", (now, now, packet_id))
        finally:
            connection.close()
    notice = _queue_approved(packet, settings)
    if notice is None:
        connection = _connection()
        try:
            with connection:
                connection.execute("UPDATE application_packets SET status='queued',updated_at=? WHERE packet_id=?", (_now(), packet_id))
        finally:
            connection.close()
    return {**get_packet(packet_id), "notice": notice}


def mark_manually_submitted(
    job_id_or_prefix: str, *, channel: str = "cold", when: datetime | None = None
) -> dict[str, Any]:
    job_id = market.resolve_market_job_id(job_id_or_prefix)
    change = application_tracker.mark_applied(job_id, channel=channel, now=when)
    now = when.isoformat() if when else _now()
    connection = _connection()
    try:
        with connection:
            row = connection.execute("SELECT packet_id FROM application_packets WHERE job_id=?", (job_id,)).fetchone()
            packet_id = str(row[0]) if row else None
            # The form filler must not apply a second time.
            connection.execute("UPDATE application_queue SET status='cancelled',updated_at=? WHERE job_id=? AND status IN ('queued','retry')", (_now(), job_id))
            if packet_id:
                connection.execute("UPDATE application_packets SET status='submitted',submitted_at=?,updated_at=? WHERE packet_id=?", (now, now, packet_id))
                connection.execute("UPDATE applications SET packet_id=? WHERE job_id=?", (packet_id, job_id))
    finally:
        connection.close()
    return {"job_id": change.job_id, "application_status": change.status, "packet_id": packet_id}
