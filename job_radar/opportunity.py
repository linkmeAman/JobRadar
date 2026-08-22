"""Opportunity-quality scoring layered on top of resume relevance."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import pandas as pd


def _posted_age_days(value: Any, now: datetime) -> float | None:
    if value is None or pd.isna(value):
        return None
    try:
        posted = pd.to_datetime(value, utc=True).to_pydatetime()
    except (TypeError, ValueError, OverflowError):
        return None
    return max(0.0, (now - posted).total_seconds() / 86400)


def _score_row(row: pd.Series, now: datetime) -> tuple[int, str]:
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

    return min(100, max(0, score)), ", ".join(reasons)


def score_jobs(
    jobs: pd.DataFrame, *, now: datetime | None = None
) -> pd.DataFrame:
    """Add opportunity score fields without changing match eligibility."""
    scored = jobs.copy()
    if scored.empty:
        scored["opportunity_score"] = pd.Series(dtype="int64")
        scored["opportunity_reasons"] = pd.Series(dtype="object")
        return scored
    current = now or datetime.now(timezone.utc)
    values = [_score_row(row, current) for _, row in scored.iterrows()]
    scored["opportunity_score"] = [score for score, _ in values]
    scored["opportunity_reasons"] = [reasons for _, reasons in values]
    return scored
