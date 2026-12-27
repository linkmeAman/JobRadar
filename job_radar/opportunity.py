"""Opportunity-quality scoring layered on top of resume relevance."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

import pandas as pd

_FEE = (
    r"\b(?:registration|training|joining|onboarding|security|refundable|interview"
    r"|enrol?ment|verification|application|processing|certification|kit|laptop)"
    r"\s+(?:fees?|deposits?|charges?)\b"
)
# Someone applying is told to pay; fees a product handles do not read like this.
_ASKS_FEE = re.compile(
    r"\b(?:you|candidates?|applicants?|freshers?|trainees?|joiners?)\s+"
    r"(?:(?:will|must|should|shall|may|need|have|are|be|required|expected|asked|to"
    r"|first|also)\s+)*(?:pay|deposit|transfer|remit)\b(?!\s+(?:\w+\s+)?attention)"
    r".{0,60}?(?:\b(?:fees?|deposits?|charges?|rs|inr)\b|₹)"
    rf"|{_FEE}\s*(?:\([^)]*\)\s*)?(?:(?:is|are|will|be|of|also)\s+|[:–-]\s*)*"
    r"(?:(?:required|mandatory|payable|applicable|compulsory|(?:non-)?refundable"
    r"|rs|inr)\b|₹)"
    rf"|\bpay\s+(?:\w+\s+){{0,3}}?{_FEE}\s+(?:to|before|for)\s+"
    r"(?:confirm|join|secure|book|start|proceed|reserve|complete)",
    re.I,
)
_CHAT = r"(?:whatsapp|telegram)\b"
_CHAT_CONTACT = re.compile(
    r"\b(?:send|share|drop|submit|forward)\b.{0,30}"
    r"\b(?:cv|resume|résumé|your\s+(?:\w+\s+)?(?:profile|details))\b.{0,30}"
    rf"\b(?:on|via|through|over|by)\s+(?:our\s+)?{_CHAT}"
    r"|\b(?:contact|message|reach|ping|dm|text)\s+"
    r"(?:us|me|hr|recruiter|(?:the|our)\s+(?:recruiter|hr|hiring\s+\w+)|@\w+)\s+"
    rf"(?:only\s+|directly\s+)?(?:on|via|through|over|by)\s+(?:our\s+)?{_CHAT}"
    rf"|\b(?:contact|apply|interviews?)\b.{{0,40}}(?:\bonly\b.{{0,15}}\b{_CHAT}"
    rf"|\b{_CHAT}\s+only\b)"
    rf"|\b{_CHAT}\s+(?:(?:me|us)\s+)?(?:your\s+)?(?:\w+\s+)?(?:cv|resume|résumé)\b"
    rf"|\b{_CHAT}\s*(?:no|number)?\s*[:–-]?\s*\+?\d[\d\s-]{{8,}}",
    re.I,
)
_OTHER_CONTACT = re.compile(
    r"@[\w-]+\.\w|\be-?mail\b|\b(?:careers?\s+(?:page|site|portal)|website)\b"
    r"|https?://(?!(?:wa|t)\.me|chat\.whatsapp)",
    re.I,
)
# A sentence that refuses, warns about, or refunds a fee, or is about customers.
_NOT_THE_APPLICANT = re.compile(
    r"\b(?:no|not|never|without|zero|nor|neither|cannot|fraud\w*|scam\w*|beware|fake"
    r"|anyone|reimburse\w*|cover\w*|sponsor\w*|budget|benefits?|customers?|users?"
    r"|clients?|merchants?|students?|members?|sellers?|borrowers?|patients?)\b"
    r"|n['’]t\b",
    re.I,
)
_WORTH_READING = re.compile(
    r"\b(?:fees?|deposits?|charges?|rs|inr|whatsapp|telegram)\b|₹", re.I
)


def _cautions(row: pd.Series) -> list[str]:
    """Name wording that is common in job scams; never a reason to hide a job."""
    text = str(row.get("description") or "")
    # Most posts name none of these, and the full check is slow.
    if not _WORTH_READING.search(text):
        return []
    text = re.sub(r"\b(rs|no)\.\s*", r"\1 ", text, flags=re.I)
    sentences = [
        sentence
        for sentence in re.split(r"[.!?;](?=\s)|\n", text)
        if _WORTH_READING.search(sentence)
        and not _NOT_THE_APPLICANT.search(sentence)
    ]
    found = []
    if any(_ASKS_FEE.search(sentence) for sentence in sentences):
        found.append("asks for a fee or deposit")
    if (
        # An employer's own board always has a form.
        not str(row.get("site") or "").startswith("ats:")
        and any(_CHAT_CONTACT.search(sentence) for sentence in sentences)
        and not _OTHER_CONTACT.search(text)
        and not re.search(rf"\b{_CHAT}", str(row.get("company") or ""), re.I)
    ):
        found.append("wants contact only by WhatsApp or Telegram")
    return found


def warnings(reasons: Any) -> list[str]:
    """Return the cautions stored among opportunity reasons."""
    if not isinstance(reasons, str):
        return []
    return [
        re.sub(r" -\d+$", "", reason.removeprefix("warning: "))
        for reason in reasons.split(", ")
        if reason.startswith("warning: ")
    ]


def _posted_age_days(value: Any, now: datetime) -> float | None:
    if value is None or pd.isna(value):
        return None
    try:
        posted = pd.to_datetime(value, utc=True).to_pydatetime()
    except (TypeError, ValueError, OverflowError):
        return None
    return max(0.0, (now - posted).total_seconds() / 86400)


def _score_row(
    row: pd.Series, now: datetime, reposted: bool = False
) -> tuple[int, str]:
    """Return a 0-100 quality score and compact explanation."""
    reasons: list[str] = []
    try:
        match_score = float(row.get("match_score") or 0)
    except (TypeError, ValueError):
        match_score = 0
    score = min(65, max(0, round(match_score / 15 * 65)))
    reasons.append(f"fit {score}/65")

    age_days = _posted_age_days(row.get("date_posted"), now)
    freshness = 0
    if age_days is not None:
        if age_days <= 1:
            freshness = 15
        elif age_days <= 3:
            freshness = 10
        elif age_days <= 7:
            freshness = 5
    if freshness:
        score += freshness
        reasons.append(f"fresh +{freshness}")

    is_remote = row.get("is_remote")
    if pd.notna(is_remote) and bool(is_remote):
        score += 5
        reasons.append("remote +5")

    has_salary = any(
        value is not None and not pd.isna(value)
        for value in (row.get("min_amount"), row.get("max_amount"))
    )
    if has_salary:
        score += 5
        reasons.append("salary +5")

    site = str(row.get("site") or "").lower()
    if site.startswith("ats:"):
        score += 10
        reasons.append("direct ATS +10")
    elif site in {"cutshort", "hirist"}:
        score += 7
        reasons.append("direct board +7")
    elif site == "linkedin":
        score += 3
        reasons.append("verified board +3")

    description = str(row.get("description") or "").strip()
    if len(description) < 80:
        score -= 5
        reasons.append("thin description -5")

    if reposted:
        score -= 10
        reasons.append("reposted -10")
    for caution in _cautions(row):
        score -= 20
        reasons.append(f"warning: {caution} -20")

    return min(100, max(0, score)), ", ".join(reasons)


def score_jobs(
    jobs: pd.DataFrame,
    *,
    now: datetime | None = None,
    reposted: Sequence[bool] | None = None,
) -> pd.DataFrame:
    """Add opportunity score fields without changing match eligibility."""
    scored = jobs.copy()
    if scored.empty:
        scored["opportunity_score"] = pd.Series(dtype="int64")
        scored["opportunity_reasons"] = pd.Series(dtype="object")
        return scored
    current = now or datetime.now(timezone.utc)
    values = [
        _score_row(row, current, old)
        for (_, row), old in zip(
            scored.iterrows(), reposted or [False] * len(scored), strict=True
        )
    ]
    scored["opportunity_score"] = [score for score, _ in values]
    scored["opportunity_reasons"] = [reasons for _, reasons in values]
    return scored
