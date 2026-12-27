"""Draft a short, truthful note to a job's hiring team. Nothing is sent."""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime
from typing import Any
from urllib.parse import quote_plus

from . import application_packets, contacts, dedupe, market, skills, storage

# LinkedIn's shortest limit for a connection note.
SHORT_LIMIT = 200
_QUESTION = "Are you the right person to ask about it?"
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}\b", re.IGNORECASE)
_NOT_HIRING = re.compile(
    r"accommodat|privacy|no-?reply|legal|security|fraud|support", re.IGNORECASE
)


def _contacts(description: str) -> list[str]:
    """Return addresses the posting itself publishes, including "a [at] b [dot] c"."""
    text = re.sub(r"\s*[\[({<]\s*at\s*[\])}>]\s*", "@", description, flags=re.I)
    text = re.sub(r"\s*[\[({<]\s*dot\s*[\])}>]\s*", ".", text, flags=re.I)
    text = re.sub(
        r"\b([\w.+-]+) at ([\w-]+) dot ([a-z]{2,})\b", r"\1@\2.\3", text, flags=re.I
    )
    found = dict.fromkeys(match.lower() for match in _EMAIL.findall(text))
    return [
        address for address in found if not _NOT_HIRING.search(address.split("@")[0])
    ][:3]


def _referrals(company: str, opening: str, job_url: str) -> list[dict[str, str]]:
    """Draft one request per person the owner knows there; the owner sends it."""
    return [
        {
            **person,
            "message": (
                f"Hi {person['name'].split()[0]}, I hope you are well. "
                f"I am applying for {opening}{f': {job_url}' if job_url else '.'}\n"
                "Would you be comfortable referring me, or telling me who to ask? "
                "I can send my resume and a short summary. No problem if not."
            ),
        }
        for person in contacts.at(company)[:3]
    ]


def _follow_up(opening: str, applied_at: str) -> str:
    """Ask about an application with nothing but its recorded facts."""
    date = datetime.fromisoformat(applied_at).astimezone()
    return (
        f"Hello,\n\nI applied for {opening} on {date.day} {date:%B %Y}. "
        "I am still interested in the role. "
        "Could you tell me where my application stands?\n\n[Your name]"
    )


def draft(job_id_or_prefix: str, resume_skills: Iterable[str]) -> dict[str, Any]:
    """Name only skills that both the posting and the owner's resume contain."""
    job_id = market.resolve_market_job_id(job_id_or_prefix)
    connection = storage.connect(dedupe.DATABASE_PATH, read_only=True)
    try:
        title, company, description, job_url = connection.execute(
            "SELECT title, company, description, job_url FROM market_jobs"
            " WHERE job_id = ?",
            (job_id,),
        ).fetchone()
        application = connection.execute(
            "SELECT applied_at FROM applications"
            " WHERE job_id = ? AND status != 'planned'",
            (job_id,),
        ).fetchone()
    finally:
        connection.close()
    role = application_packets.clean_title(title, company)
    employer = " ".join(str(company or "").split())
    if employer.lower() == "unknown company":
        employer = ""
    opening = f"the {role} role" if role else "your open role"
    if employer:
        opening += f" at {employer}"

    owned = {skills.canonical_term(str(value)) or str(value) for value in resume_skills}
    shared = [
        skills.display_name(item["normalized_term"])
        for item in sorted(
            market.extract_requirements(description),
            key=lambda item: item["requirement_type"] != "required",
        )
        if item["requirement_type"] in {"required", "preferred"}
        and item["normalized_term"] in owned
    ][:3]
    evidence = (
        f" My resume includes experience with {application_packets.join_names(shared)}."
        if shared
        else ""
    )
    short = f"Hello, I saw {opening}.{evidence} {_QUESTION}"
    if len(short) > SHORT_LIMIT:
        short = f"Hello, I saw {opening}. {_QUESTION}"
    if len(short) > SHORT_LIMIT:
        short = f"Hello, I saw your open role. {_QUESTION}"
    return {
        "job_id": job_id,
        "subject": f"{role or 'Open role'}" + (f" at {employer}" if employer else ""),
        "message": (
            f"Hello,\n\nI saw {opening} and I am interested in it.{evidence}"
            f"\n\n{_QUESTION}\n\n[Your name]"
        ),
        "short_message": short,
        "follow_up": _follow_up(opening, application[0]) if application else None,
        "referrals": _referrals(company, opening, str(job_url or "")),
        "contacts": _contacts(str(description or "")),
        "people_search_url": (
            "https://www.linkedin.com/search/results/people/?keywords="
            + quote_plus(f'"{employer}" engineering manager OR recruiter')
            if employer
            else None
        ),
    }
