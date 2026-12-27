"""Validated filters shared by Inbox, job search, and automations."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from .skills import CASED_ALIASES, TAXONOMY

KEYS = {"q", "sources", "work", "skills", "min_fit", "max_years", "has_salary", "days"}
INBOX_WHERE = """m.matched=1 AND m.country_eligible=1
    AND NOT EXISTS (SELECT 1 FROM job_triage t WHERE t.job_id=m.job_id)
    AND NOT EXISTS (SELECT 1 FROM applications a WHERE a.job_id=m.job_id)"""


def owner_added(table: str = "m") -> str:
    """SQL condition: the owner added this job, so no rule may hide it."""
    return (
        f"({table}.site='manual' OR EXISTS "
        f"(SELECT 1 FROM job_imports i WHERE i.job_id={table}.job_id))"
    )


def normalize(filters: dict[str, Any] | None) -> dict[str, Any]:
    """Reject unknown fields and return bounded, effective filter values."""
    if filters is None:
        return {}
    if not isinstance(filters, dict):
        raise ValueError("filters must be an object")
    if set(filters) - KEYS:
        raise ValueError("unknown filter keys")
    result: dict[str, Any] = {}
    if "q" in filters:
        if not isinstance(filters["q"], str) or len(filters["q"]) > 500:
            raise ValueError("q must be a string of at most 500 characters")
        value = " ".join(filters["q"].split())
        if value:
            result["q"] = value
    for key in ("sources", "skills"):
        if key not in filters:
            continue
        values = filters[key]
        if not isinstance(values, list) or len(values) > 40:
            raise ValueError(f"{key} must be a list of at most 40 strings")
        cleaned = []
        for value in values:
            if not isinstance(value, str) or not 1 <= len(value.strip()) <= 80:
                raise ValueError(f"{key} values must be strings of 1 to 80 characters")
            value = value.strip().lower()
            if key == "skills" and value not in TAXONOMY:
                raise ValueError("skills must use known canonical skill names")
            if value not in cleaned:
                cleaned.append(value)
        if cleaned:
            result[key] = cleaned
    if "work" in filters:
        if filters["work"] not in ("remote", "onsite"):
            raise ValueError("work must be remote or onsite")
        result["work"] = filters["work"]
    for key, low, high in (("min_fit", 0, 100), ("max_years", 0, 60), ("days", 1, 365)):
        if key not in filters:
            continue
        value = filters[key]
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f"{key} must be an integer from {low} to {high}")
        if key != "min_fit" or value:
            result[key] = value
    if "has_salary" in filters:
        if not isinstance(filters["has_salary"], bool):
            raise ValueError("has_salary must be a boolean")
        result["has_salary"] = filters["has_salary"]
    return result


def from_query(query: dict[str, list[str]]) -> dict[str, Any]:
    """Decode only filter parameters, leaving existing endpoint options intact."""
    filters: dict[str, Any] = {}
    for parameter, key in (("source", "sources"), ("skill", "skills")):
        if parameter in query:
            filters[key] = query[parameter]
    for key in ("q", "work", "min_fit", "max_years", "has_salary", "days"):
        if key not in query:
            continue
        if len(query[key]) != 1:
            raise ValueError(f"{key} must be supplied once")
        value: Any = query[key][0]
        if value == "":
            continue
        if key in {"min_fit", "max_years", "days"}:
            try:
                value = int(value)
            except ValueError, TypeError:
                raise ValueError(f"{key} must be an integer") from None
        elif key == "has_salary":
            if value not in {"1", "0", "true", "false"}:
                raise ValueError("has_salary must be 1, 0, true, or false")
            value = value in {"1", "true"}
        filters[key] = value
    return normalize(filters)


def _title_globs(skill: str) -> tuple[list[str], list[str]]:
    """Return GLOB patterns for lowercase and original-case titles."""
    lowered = [f"*[^a-z0-9]{alias}[^a-z0-9+#]*" for alias in TAXONOMY[skill][1]]
    cased = CASED_ALIASES.get(skill, ("",))[0]
    return lowered, [
        f"*[^A-Za-z0-9.-]{word}[^A-Za-z0-9-]*" for word in {cased, cased.upper()} if word
    ]


def where(
    filters: dict[str, Any] | None,
    *,
    text_columns: tuple[str, ...] | None = None,
) -> tuple[str, list[Any]]:
    """Build a parameterized predicate over market_jobs alias m."""
    filters = normalize(filters)
    clauses: list[str] = []
    parameters: list[Any] = []
    columns = text_columns or ("m.title", "m.company", "m.city", "m.description")
    for word in filters.get("q", "").split():
        pattern = (
            "%"
            + word.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            + "%"
        )
        clauses.append(
            "("
            + " OR ".join(
                f"COALESCE({column},'') LIKE ? ESCAPE '\\'" for column in columns
            )
            + ")"
        )
        parameters.extend([pattern] * len(columns))
    if filters.get("sources"):
        sources = []
        for source in filters["sources"]:
            sources.append("m.site LIKE 'ats:%'" if source == "ats" else "m.site = ?")
            if source != "ats":
                parameters.append(source)
        clauses.append("(" + " OR ".join(sources) + ")")
    if "work" in filters:
        clauses.append("m.is_remote = ?")
        parameters.append(int(filters["work"] == "remote"))
    for skill in filters.get("skills", []):
        # Many LinkedIn jobs have no description, so the title counts too.
        lowered, cased = _title_globs(skill)
        clauses.append(
            "(EXISTS (SELECT 1 FROM job_requirements r "
            "WHERE r.job_id=m.job_id AND r.normalized_term=?)"
            + " OR ' '||LOWER(m.title)||' ' GLOB ?" * len(lowered)
            + " OR ' '||m.title||' ' GLOB ?" * len(cased)
            + ")"
        )
        parameters.extend([skill, *lowered, *cased])
    if "min_fit" in filters:
        clauses.append("m.match_score >= ?")
        parameters.append(filters["min_fit"])
    if "max_years" in filters:
        clauses.append("(m.required_experience IS NULL OR m.required_experience <= ?)")
        parameters.append(filters["max_years"])
    if "has_salary" in filters:
        salary = "(m.min_amount IS NOT NULL OR m.max_amount IS NOT NULL)"
        clauses.append(salary if filters["has_salary"] else f"NOT {salary}")
    if "days" in filters:
        clauses.append("julianday(m.first_seen_at) >= julianday(?)")
        parameters.append(
            (datetime.now(timezone.utc) - timedelta(days=filters["days"])).isoformat()
        )
    return " AND ".join(clauses) or "1=1", parameters
