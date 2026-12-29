"""Local market intelligence, daily triage, and demand analytics."""

from __future__ import annotations

import json
import re
import sqlite3
import time
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from . import contacts, dedupe, job_filters, matcher, opportunity, storage

# The shared taxonomy lives in skills; re-export it for existing callers.
from .skills import DISPLAY_NAMES as DISPLAY_NAMES
from .skills import TAXONOMY as TAXONOMY
from .skills import display_name as display_name
from .skills import term_pattern as term_pattern

EXTRACTOR_VERSION = 4
TRIAGE_DECISIONS = {"apply", "network_first", "save", "reject", "ineligible"}
TRIAGE_REASONS = {
    "seniority", "location", "compensation", "stack", "company",
    "poor_description", "duplicate", "experience", "work_authorization", "other",
}

_REQUIRED = re.compile(r"\b(required|must|need(?:ed)?|minimum|proficien(?:t|cy)|strong)\b", re.I)
_PREFERRED = re.compile(r"\b(preferred|nice[ -]to[ -]have|bonus|ideally|plus)\b", re.I)
_REQUIRED_HEADING = re.compile(
    r"\b(requirements?|qualifications|what you(?:'ll)? (?:need|bring))\b", re.I
)
_HEADING = re.compile(r"^[^\n.]{1,60}:[ \t]*$", re.M)
_CLAUSE_BOUNDARY = re.compile(r"[.!?;](?=\s)|\n")
_KIND_RANK = {"required": 0, "preferred": 1, "mentioned": 2}

_MARKET_ROLES = (
    ("backend", "backend engineer"),
    ("python_backend", "python backend engineer"),
    ("go_backend", "golang backend engineer"),
    ("api", "api engineer"),
    ("platform", "platform engineer"),
)


def _now(now: datetime | None = None) -> datetime:
    return now or datetime.now(timezone.utc)


def _connection(*, read_only: bool = False) -> sqlite3.Connection:
    return storage.connect(dedupe.DATABASE_PATH, read_only=read_only)


def _present(value: Any) -> bool:
    return value is not None and not pd.isna(value) and str(value).strip() != ""


def _json_value(value: Any) -> Any:
    if not _present(value):
        return None
    if isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _requirement_kind(text: str, start: int, end: int) -> tuple[str, float]:
    """Classify from the matching clause only, then from its section heading."""
    boundaries = [item.end() for item in _CLAUSE_BOUNDARY.finditer(text, 0, start)]
    left = boundaries[-1] if boundaries else 0
    right_match = _CLAUSE_BOUNDARY.search(text, end)
    clause = text[left: right_match.start() if right_match else len(text)]
    if _PREFERRED.search(clause):
        return "preferred", 0.9
    if _REQUIRED.search(clause):
        return "required", 0.9
    headings = list(_HEADING.finditer(text, 0, start))
    if headings:
        heading = headings[-1].group(0)
        if _PREFERRED.search(heading):
            return "preferred", 0.8
        if _REQUIRED.search(heading) or _REQUIRED_HEADING.search(heading):
            return "required", 0.8
    return "mentioned", 0.65


def _excerpt(text: str, start: int, end: int, limit: int = 240) -> str:
    left = max(0, text.rfind("\n", 0, start), text.rfind(".", 0, start))
    right_candidates = [value for value in (text.find("\n", end), text.find(".", end)) if value >= 0]
    right = min(right_candidates) + 1 if right_candidates else min(len(text), end + 140)
    return " ".join(text[left:right].strip().split())[:limit]


def extract_requirements(description: str | None) -> list[dict[str, Any]]:
    """Extract versioned, evidence-backed requirements from one description."""
    text = str(description or "").strip()
    if len(text) < 80:
        return []
    found: list[dict[str, Any]] = []
    for term, (category, _aliases) in TAXONOMY.items():
        ranked = [
            (_requirement_kind(text, match.start(), match.end()), match)
            for match in term_pattern(term).finditer(text)
        ]
        if not ranked:
            continue
        # The strongest mention wins; ties keep the earliest occurrence.
        (kind, confidence), match = min(
            ranked, key=lambda pair: _KIND_RANK[pair[0][0]]
        )
        excerpt = _excerpt(text, match.start(), match.end())
        found.append({
            "normalized_term": term,
            "category": category,
            "requirement_type": kind,
            "confidence": confidence,
            "evidence_excerpt": excerpt,
            "extractor_version": EXTRACTOR_VERSION,
        })
    return found


def role_family(title: Any) -> str | None:
    value = str(title or "").lower()
    if "platform" in value or "devops" in value or "site reliability" in value:
        return "platform"
    if "python" in value and any(term in value for term in ("backend", "engineer", "developer")):
        return "python_backend"
    if ("golang" in value or re.search(r"(?<!\w)go(?!\w)", value)) and any(
        term in value for term in ("backend", "engineer", "developer")
    ):
        return "go_backend"
    if "api" in value and any(term in value for term in ("engineer", "developer")):
        return "api"
    if any(term in value for term in ("backend", "back-end", "server side")):
        return "backend"
    return None


def seniority(title: Any) -> str:
    value = matcher.role_title(str(title or "")).lower()
    if any(term in value for term in ("principal", "staff", "lead", "manager", "director", "head")):
        return "senior_plus"
    if re.search(r"(?<!\w)(senior|sr\.?)(?!\w)", value):
        return "senior"
    if any(term in value for term in ("junior", "jr.", "entry")):
        return "junior"
    return "mid_or_unspecified"


def action_priority(row: pd.Series, *, now: datetime | None = None) -> tuple[int, str]:
    """Score daily action value separately from legacy opportunity quality."""
    reasons: list[str] = []
    try:
        match_score = max(0.0, float(row.get("match_score") or 0))
    except (TypeError, ValueError):
        match_score = 0.0
    fit = min(60, round(match_score / 15 * 60))
    score = fit
    reasons.append(f"fit {fit}/60")
    if _present(row.get("date_posted")):
        try:
            posted = pd.to_datetime(row.get("date_posted"), utc=True).to_pydatetime()
            age = max(0.0, (_now(now) - posted).total_seconds() / 86400)
            fresh = 15 if age <= 1 else 10 if age <= 3 else 5 if age <= 7 else 0
            score += fresh
            if fresh:
                reasons.append(f"fresh +{fresh}")
        except (TypeError, ValueError, OverflowError):
            pass
    site = str(row.get("site") or "").lower()
    direct = 10 if site.startswith("ats:") else 8 if site in {"cutshort", "hirist", "hn_whos_hiring"} else 3 if site in {"linkedin", "naukri", "indeed"} else 0
    score += direct
    if direct:
        reasons.append(f"source +{direct}")
    description = str(row.get("description") or "").strip()
    if len(description) >= 80:
        score += 5
        reasons.append("description +5")
    if _present(row.get("is_remote")) and bool(row.get("is_remote")):
        score += 5
        reasons.append("remote +5")
    if any(_present(row.get(name)) for name in ("min_amount", "max_amount")):
        score += 5
        reasons.append("salary +5")
    return min(100, score), ", ".join(reasons)


def add_action_scores(jobs: pd.DataFrame, *, now: datetime | None = None) -> pd.DataFrame:
    scored = jobs.copy()
    if scored.empty:
        scored["action_priority"] = pd.Series(dtype="int64")
        scored["action_reasons"] = pd.Series(dtype="object")
        return scored
    values = [action_priority(row, now=now) for _, row in scored.iterrows()]
    scored["action_priority"] = [value[0] for value in values]
    scored["action_reasons"] = [value[1] for value in values]
    return scored


_INDIAN_CITIES = [
    name for name in matcher._COUNTRY_ALIASES["india"] if name not in {"india", "ind"}
]
_CITY_NAMES = {
    "bangalore": "bengaluru", "gurgaon": "gurugram",
    "trivandrum": "thiruvananthapuram",
}
_NO_CITY = re.compile(
    r"[^\w\s]|\b(?:remote|hybrid|on[- ]?site|anywhere|worldwide|global|greater|area"
    r"|india|united states|usa|us|united kingdom|uk|canada|australia)\b"
)


def _cities(value: Any) -> set[str]:
    """Return the cities a location names; empty when it names none."""
    text = str(value).lower() if _present(value) else ""
    known = {
        _CITY_NAMES.get(name, name)
        for name in _INDIAN_CITIES
        if re.search(rf"\b{name}\b", text)
    }
    first = " ".join(_NO_CITY.sub(" ", text.split(",")[0]).split())
    return known or ({first} if first else set())


def _may_be_same_place(one: set[str], other: set[str]) -> bool:
    return not one or not other or bool(one & other)


def _separate_listings(site: Any, other: Any) -> bool:
    """An employer lists each opening once on its own board; job sites repeat them."""
    return site == other and str(site).startswith("ats:")


def _opening(company: Any, title: Any) -> tuple[str, str] | None:
    """Identify one opening across sources; None when a part is missing."""
    key = (dedupe.normalize_company(company), dedupe.normalize_title(title))
    return key if all(key) else None


# shortcut: places use matcher aliases; extend those when a new place needs matching.
_OPENING_TITLE_NOISE = re.compile(
    r"(?:(?:remote|hybrid|on ?site|wfh|full ?time|part ?time|contract(?:or)?|"
    r"freelance|temporary|permanent|worldwide|global|anywhere|"
    + "|".join(
        re.escape(dedupe.normalize_title(alias))
        for aliases in matcher._COUNTRY_ALIASES.values() for alias in aliases
    ) + r")\s*)+"
)


def _applied_opening(connection: sqlite3.Connection):
    """Know the openings applied to lately; a later repost is offered again."""
    def title_key(company, title):
        # Keep every role qualifier; only whole company/place/work fragments go.
        parts = re.split(r"\s+[-–]\s+|[|()[\]]", str(title or ""))
        return " ".join(
            part for raw in parts if (part := dedupe.normalize_title(raw))
            and dedupe.normalize_company(raw) != company
            and not _OPENING_TITLE_NOISE.fullmatch(part)
        )

    applied: dict[str, set[str]] = {}
    for company, title in connection.execute(
        """SELECT COALESCE(m.company,s.company),COALESCE(m.title,s.title)
           FROM applications a LEFT JOIN market_jobs m USING(job_id)
           LEFT JOIN seen_jobs s USING(job_id) WHERE a.status!='planned'
             AND julianday(a.applied_at)>=julianday('now','-30 days')"""
    ):
        company = dedupe.normalize_company(company)
        if company and (title := title_key(company, title)):
            applied.setdefault(company, set()).add(title)

    def contains(company, title):
        if not applied:
            return False
        company = dedupe.normalize_company(company)
        return company in applied and title_key(company, title) in applied[company]

    connection.create_function("opening_applied", 2, contains, deterministic=True)
    return contains


def _reposted(jobs: pd.DataFrame, days: int = 30) -> list[bool]:
    """Say which jobs were first seen long ago under another ID."""
    openings = [_opening(row.get("company"), row.get("title")) for _, row in jobs.iterrows()]
    if not any(openings) or not dedupe.DATABASE_PATH.exists():
        return [False] * len(jobs)
    companies = {opening[0] for opening in openings if opening}
    older: dict[tuple[str, str] | None, list[tuple[str, str, set[str]]]] = {}
    connection = _connection(read_only=True)
    try:
        for job_id, company, title, city, site in connection.execute(
            f"""SELECT job_id, normalized_company, title, city, site FROM market_jobs
                WHERE normalized_company IN ({','.join('?' * len(companies))})
                    AND julianday(first_seen_at) < julianday('now', ?)""",
            (*companies, f"-{days} days"),
        ):
            older.setdefault(_opening(company, title), []).append(
                (job_id, site, _cities(city))
            )
    finally:
        connection.close()
    result = []
    for (_, row), opening in zip(jobs.iterrows(), openings, strict=True):
        known = older.get(opening, []) if opening else []
        job_id = dedupe.job_id_for(row) if known else ""
        cities = _cities(row.get("city"))
        result.append(any(
            other != job_id
            and _may_be_same_place(cities, place)
            and not _separate_listings(row.get("site"), site)
            for other, site, place in known
        ))
    return result


def rank(jobs: pd.DataFrame) -> pd.DataFrame:
    """Add the opportunity score and action priority to evaluated jobs."""
    return add_action_scores(opportunity.score_jobs(jobs, reposted=_reposted(jobs)))


def skip_repeat_alerts(days: int = 14) -> int:
    """Expire waiting alerts for an opening another listing already announced.

    The employer's own board wins when several listings wait. Only the alert is
    dropped: the job stays in the Inbox.
    """
    connection = _connection()
    try:
        with connection:
            rows = connection.execute(
                f"""SELECT s.job_id, s.company, s.title,
                           COALESCE(m.city, json_extract(s.notification_payload, '$.city')),
                           s.notified_at IS NOT NULL AS notified, s.site
                    FROM seen_jobs s LEFT JOIN market_jobs m ON m.job_id = s.job_id
                    WHERE julianday(s.notified_at) >= julianday('now', ?)
                       OR (s.notified_at IS NULL AND s.expired_at IS NULL
                           AND s.is_active = 1
                           AND (m.job_id IS NULL OR ({job_filters.INBOX_WHERE})))
                    ORDER BY notified DESC, s.site LIKE 'ats:%' DESC,
                             m.action_priority DESC, s.first_seen_at, s.job_id""",
                (f"-{days} days",),
            ).fetchall()
            announced: dict[tuple[str, str], list[tuple[str, set[str]]]] = {}
            repeats = []
            for job_id, company, title, city, notified, site in rows:
                opening = _opening(company, title)
                if not opening:
                    continue
                cities = _cities(city)
                places = announced.setdefault(opening, [])
                if not notified and any(
                    _may_be_same_place(cities, place)
                    and not _separate_listings(site, other)
                    for other, place in places
                ):
                    repeats.append((job_id,))
                else:
                    places.append((site, cities))
            connection.executemany(
                "UPDATE seen_jobs SET expired_at = CURRENT_TIMESTAMP WHERE job_id = ?",
                repeats,
            )
    finally:
        connection.close()
    return len(repeats)


def selected_market_searches(settings: dict[str, Any], *, advance: bool = True, now: datetime | None = None) -> list[dict[str, Any]]:
    """Return due, independently rotating backend/platform market searches."""
    if not settings.get("enabled", False):
        return []
    current = _now(now)
    cursor = 0
    count = max(1, min(int(settings.get("searches_per_run", 2)), len(_MARKET_ROLES)))
    if advance or dedupe.DATABASE_PATH.exists():
        connection = _connection(read_only=not advance)
        try:
            last = connection.execute("SELECT value FROM runtime_state WHERE key='market_last_attempt'").fetchone()
            interval = float(settings.get("interval_hours", 6))
            if last and current < datetime.fromisoformat(str(last[0])) + timedelta(hours=interval):
                return []
            row = connection.execute("SELECT value FROM runtime_state WHERE key='market_search_cursor'").fetchone()
            cursor = int(row[0]) % len(_MARKET_ROLES) if row else 0
            if advance:
                with connection:
                    connection.execute("INSERT INTO runtime_state(key,value) VALUES('market_search_cursor',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (str((cursor + count) % len(_MARKET_ROLES)),))
                    connection.execute("INSERT INTO runtime_state(key,value) VALUES('market_last_attempt',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (current.isoformat(),))
        finally:
            connection.close()
    chosen = [_MARKET_ROLES[(cursor + offset) % len(_MARKET_ROLES)] for offset in range(count)]
    sites = settings.get("site_name", ["linkedin", "naukri"])
    sites = [sites] if isinstance(sites, str) else list(sites)
    return [
        {
            "name": f"market_{family}", "site_name": sites,
            "search_term": term, "location": str(settings.get("location", "India")),
            "job_type": "fulltime", "hours_old": int(settings.get("hours_old", 168)),
            "results_wanted": int(settings.get("results_wanted", 30)),
        }
        for family, term in chosen
    ]


def _search_names(row: pd.Series) -> list[str]:
    value = row.get("search_name") or row.get("_search_name") or row.get("site") or "unknown"
    return sorted({item.strip() for item in str(value).split(",") if item.strip()}) or ["unknown"]


def persist_evaluated(jobs: pd.DataFrame, run_id: int, *, now: datetime | None = None) -> int:
    """Upsert every evaluated job, its sightings, and extracted requirements."""
    if jobs.empty:
        return 0
    observed = _now(now).isoformat()
    protected = job_filters.owner_added("market_jobs")
    connection = _connection()
    stored = 0
    try:
        with connection:
            for _, row in jobs.iterrows():
                job_id = dedupe.job_id_for(row)
                description = (
                    str(row.get("description")).strip()
                    if _present(row.get("description"))
                    else ""
                )
                complete = len(description) >= 80
                payload = {str(key): _json_value(value) for key, value in row.items()}
                values = (
                    job_id, _json_value(row.get("title")), _json_value(row.get("company")),
                    dedupe.normalize_company(row.get("company")), _json_value(row.get("site")),
                    _json_value(row.get("job_url")), description or None,
                    _json_value(row.get("city")), _json_value(row.get("state")),
                    _json_value(row.get("country")),
                    None if not _present(row.get("is_remote")) else int(bool(row.get("is_remote"))),
                    _json_value(row.get("date_posted")), _json_value(row.get("min_amount")),
                    _json_value(row.get("max_amount")), _json_value(row.get("currency")),
                    observed, observed, role_family(row.get("title")), seniority(row.get("title")),
                    _json_value(row.get("required_experience")),
                    None if not _present(row.get("country_eligible")) else int(bool(row.get("country_eligible"))),
                    _json_value(row.get("country_eligibility")), _json_value(row.get("match_score")),
                    _json_value(row.get("match_reasons")), _json_value(row.get("opportunity_score")),
                    _json_value(row.get("opportunity_reasons")), int(row.get("action_priority") or 0),
                    _json_value(row.get("action_reasons")), _json_value(row.get("exclusion_reason")),
                    int(bool(row.get("matched"))), int(complete), "complete" if complete else "incomplete",
                    EXTRACTOR_VERSION if complete else None,
                    json.dumps(payload, default=str, allow_nan=False),
                )
                connection.execute(
                    f"""
                    INSERT INTO market_jobs(
                        job_id,title,company,normalized_company,site,job_url,description,
                        city,state,country,is_remote,date_posted,min_amount,max_amount,currency,
                        first_seen_at,last_seen_at,role_family,seniority,required_experience,
                        country_eligible,country_eligibility,match_score,match_reasons,
                        opportunity_score,opportunity_reasons,action_priority,action_reasons,
                        exclusion_reason,matched,description_complete,data_quality,
                        extractor_version,raw_payload)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(job_id) DO UPDATE SET
                        title=COALESCE(excluded.title,market_jobs.title),
                        company=COALESCE(excluded.company,market_jobs.company),
                        normalized_company=COALESCE(excluded.normalized_company,market_jobs.normalized_company),
                        site=CASE WHEN market_jobs.site='manual' THEN 'manual' ELSE COALESCE(excluded.site,market_jobs.site) END, job_url=COALESCE(excluded.job_url,market_jobs.job_url),
                        description=CASE WHEN length(COALESCE(excluded.description,'')) > length(COALESCE(market_jobs.description,'')) THEN excluded.description ELSE market_jobs.description END,
                        city=COALESCE(excluded.city,market_jobs.city), state=COALESCE(excluded.state,market_jobs.state),
                        country=COALESCE(excluded.country,market_jobs.country), is_remote=COALESCE(excluded.is_remote,market_jobs.is_remote),
                        date_posted=COALESCE(excluded.date_posted,market_jobs.date_posted),
                        min_amount=COALESCE(excluded.min_amount,market_jobs.min_amount), max_amount=COALESCE(excluded.max_amount,market_jobs.max_amount),
                        currency=COALESCE(excluded.currency,market_jobs.currency), last_seen_at=excluded.last_seen_at,
                        role_family=COALESCE(excluded.role_family,market_jobs.role_family), seniority=excluded.seniority,
                        required_experience=COALESCE(excluded.required_experience,market_jobs.required_experience),
                        country_eligible=CASE WHEN {protected} THEN 1 ELSE COALESCE(excluded.country_eligible,market_jobs.country_eligible) END, country_eligibility=COALESCE(excluded.country_eligibility,market_jobs.country_eligibility),
                        match_score=excluded.match_score, match_reasons=excluded.match_reasons,
                        opportunity_score=excluded.opportunity_score, opportunity_reasons=excluded.opportunity_reasons,
                        action_priority=excluded.action_priority, action_reasons=excluded.action_reasons,
                        exclusion_reason=excluded.exclusion_reason,
                        matched=CASE WHEN {protected} THEN 1 ELSE excluded.matched END,
                        description_complete=MAX(market_jobs.description_complete,excluded.description_complete),
                        data_quality=CASE WHEN MAX(market_jobs.description_complete,excluded.description_complete)=1 THEN 'complete' ELSE 'incomplete' END,
                        extractor_version=COALESCE(excluded.extractor_version,market_jobs.extractor_version), raw_payload=excluded.raw_payload
                    """,
                    values,
                )
                for name in _search_names(row):
                    connection.execute(
                        """INSERT OR IGNORE INTO job_sightings
                           (job_id,run_id,search_name,observed_at,match_score,matched,exclusion_reason)
                           VALUES (?,?,?,?,?,?,?)""",
                        (job_id, run_id, name, observed, _json_value(row.get("match_score")), int(bool(row.get("matched"))), _json_value(row.get("exclusion_reason"))),
                    )
                if complete:
                    connection.execute("DELETE FROM job_requirements WHERE job_id = ?", (job_id,))
                    for requirement in extract_requirements(description):
                        connection.execute(
                            """INSERT INTO job_requirements
                               (job_id,normalized_term,category,requirement_type,confidence,evidence_excerpt,extractor_version)
                               VALUES (?,?,?,?,?,?,?)""",
                            (job_id, requirement["normalized_term"], requirement["category"], requirement["requirement_type"], requirement["confidence"], requirement["evidence_excerpt"], EXTRACTOR_VERSION),
                        )
                stored += 1
    finally:
        connection.close()
    return stored


def prune_sightings(retention_days: int = 180, *, now: datetime | None = None, force: bool = False) -> int:
    current = _now(now)
    cutoff = (current - timedelta(days=max(1, retention_days))).isoformat()
    connection = _connection()
    try:
        previous = connection.execute("SELECT value FROM runtime_state WHERE key='market_last_prune_date'").fetchone()
        if not force and previous and str(previous[0]) == current.date().isoformat():
            return 0
        with connection:
            cursor = connection.execute("DELETE FROM job_sightings WHERE observed_at < ?", (cutoff,))
            connection.execute("INSERT INTO runtime_state(key,value) VALUES('market_last_prune_date',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (current.date().isoformat(),))
            return int(cursor.rowcount)
    finally:
        connection.close()


def today(
    limit: int = 8,
    company_limit: int = 2,
    *,
    newest_first: bool = False,
    max_age_days: int | None = None,
    filters: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return a stable, bounded list of every unreviewed match."""
    return today_page(
        limit, company_limit, newest_first=newest_first,
        max_age_days=max_age_days, filters=filters,
    )["items"]


def today_page(
    limit: int = 8,
    company_limit: int = 2,
    *,
    newest_first: bool = False,
    max_age_days: int | None = None,
    filters: dict[str, Any] | None = None,
    include_description: bool = True,
    only: Sequence[str] | None = None,
    exclude: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Return unreviewed matches: just the `only` jobs, or none of the `exclude`
    jobs. Both serve the daily pick, which has no hidden, expired, or repeated ones."""
    filters = job_filters.normalize(filters)
    filter_sql, parameters = job_filters.where(filters)
    limit = max(1, min(limit, 50))
    delivery_join = ""
    delivery_filter = ""
    if only is not None or exclude is not None:
        delivery_join = "JOIN seen_jobs s ON s.job_id = m.job_id"
        delivery_filter = " AND s.expired_at IS NULL AND s.is_active = 1"
    cutoff = (
        (_now() - timedelta(days=max_age_days)).isoformat() if max_age_days else ""
    )
    order = (
        "COALESCE(datetime(m.date_posted),datetime(m.first_seen_at)) DESC,"
        "m.action_priority DESC,m.job_id"
        if newest_first
        else "COALESCE(m.opportunity_reasons,'') LIKE '%warning:%',"
        "m.action_priority DESC,COALESCE(m.opportunity_score,0) DESC,"
        "m.first_seen_at DESC,m.job_id"
    )
    connection = _connection()
    try:
        connection.execute("BEGIN")
        _applied_opening(connection)
        conditions = f"""FROM market_jobs m {delivery_join}
            WHERE {job_filters.INBOX_WHERE} {delivery_filter}
              AND NOT opening_applied(m.company,m.title)
              AND {filter_sql}"""
        if cutoff:
            conditions += " AND julianday(m.first_seen_at) >= julianday(?)"
            parameters.append(cutoff)
        for operator, ids in (("IN", only), ("NOT IN", exclude)):
            if ids is not None:
                conditions += f" AND m.job_id {operator} ({','.join('?' * len(ids))})"
                parameters.extend(ids)
        total = connection.execute(
            f"SELECT COUNT(*) {conditions}", parameters
        ).fetchone()[0]
        candidates = connection.execute(
            f"SELECT m.job_id,m.company {conditions} ORDER BY {order} LIMIT 250",
            parameters,
        ).fetchall()
        selected_ids = []
        companies: dict[str, int] = {}
        for job_id, company_name in candidates:
            company = dedupe.normalize_company(company_name) or job_id
            if not set(filters) - {"days"} and companies.get(company, 0) >= company_limit:
                continue
            selected_ids.append(job_id)
            companies[company] = companies.get(company, 0) + 1
            if len(selected_ids) >= limit:
                break
        description = "m.description" if include_description else (
            "COALESCE(trim(m.description,char(9)||char(10)||char(11)||"
            "char(12)||char(13)||' ') != '',0)"
        )
        rows = connection.execute(
            f"""
            SELECT m.job_id,m.title,m.company,m.site,m.job_url,{description},
                   m.date_posted,m.is_remote,m.match_score,m.match_reasons,
                   m.action_priority,m.action_reasons,m.role_family,
                   m.required_experience,m.country_eligibility,m.first_seen_at,
                   m.city,m.min_amount,m.max_amount,m.currency,
                   json_extract(m.raw_payload,'$.applicants'),m.opportunity_reasons
            FROM market_jobs m
            WHERE m.job_id IN ({','.join('?' * len(selected_ids))})
            """,
            selected_ids,
        ).fetchall()
    finally:
        connection.close()
    columns = ["job_id","title","company","site","job_url","description","date_posted","is_remote","match_score","match_reasons","action_priority","action_reasons","role_family","required_experience","country_eligibility","first_seen_at","city","min_amount","max_amount","currency","applicants","opportunity_reasons"]
    if not include_description:
        columns[5] = "has_description"
    by_id = {row[0]: row for row in rows}
    selected: list[dict[str, Any]] = []
    for job_id in selected_ids:
        row = by_id[job_id]
        item = dict(zip(columns, row))
        item["is_remote"] = bool(item["is_remote"]) if item["is_remote"] is not None else None
        if not include_description:
            item["has_description"] = bool(item["has_description"])
        selected.append(item)
    _add_skills(selected)
    return {"items": selected, "limit": limit, "total": total}


def inbox_count() -> int:
    filter_sql, parameters = job_filters.where({"days": 7})
    connection = _connection()
    try:
        _applied_opening(connection)
        return int(connection.execute(
            f"""SELECT COUNT(*) FROM market_jobs m
                WHERE {job_filters.INBOX_WHERE} AND {filter_sql}
                  AND NOT opening_applied(m.company,m.title)""", parameters,
        ).fetchone()[0])
    finally:
        connection.close()


def _add_skills(jobs: list[dict[str, Any]]) -> None:
    """Give each job the skills its post names, required ones first."""
    if not jobs:
        return
    by_id: dict[str, dict[str, Any]] = {job["job_id"]: job for job in jobs}
    for job in jobs:
        job["skills"] = []
    connection = _connection()
    try:
        rows = connection.execute(
            f"""SELECT job_id,normalized_term FROM job_requirements
                WHERE job_id IN ({",".join("?" * len(by_id))})
                ORDER BY CASE requirement_type WHEN 'required' THEN 0
                         WHEN 'preferred' THEN 1 ELSE 2 END,requirement_id""",
            list(by_id),
        ).fetchall()
    finally:
        connection.close()
    for job_id, term in rows:
        by_id[job_id]["skills"].append(display_name(term))


_filter_options_cache: tuple[str, float, dict[str, list[dict[str, Any]]]] | None = None


def filter_options() -> dict[str, list[dict[str, Any]]]:
    global _filter_options_cache
    now = time.monotonic()
    key = str(dedupe.DATABASE_PATH)
    if _filter_options_cache is not None:
        path, expires, result = _filter_options_cache
        if path == key and now < expires:
            return result
    cutoff = (_now() - timedelta(days=30)).isoformat()
    connection = _connection()
    try:
        _applied_opening(connection)
        sources = connection.execute(
            f"""SELECT CASE WHEN m.site LIKE 'ats:%' THEN 'ats' ELSE m.site END,
                       COUNT(*) AS n
                FROM market_jobs m
                WHERE {job_filters.INBOX_WHERE} AND m.first_seen_at >= ?
                  AND NOT opening_applied(m.company,m.title)
                  AND m.site IS NOT NULL AND m.site != ''
                GROUP BY 1 ORDER BY n DESC,1""", (cutoff,),
        ).fetchall()
        skills = connection.execute(
            f"""SELECT r.normalized_term,COUNT(DISTINCT m.job_id) AS n
                FROM market_jobs m JOIN job_requirements r ON r.job_id=m.job_id
                WHERE {job_filters.INBOX_WHERE} AND m.first_seen_at >= ?
                  AND NOT opening_applied(m.company,m.title)
                GROUP BY r.normalized_term ORDER BY n DESC,r.normalized_term
                LIMIT 40""", (cutoff,),
        ).fetchall()
    finally:
        connection.close()
    result = {
        "sources": [
            {"value": source, "count": count,
             "label": "Company boards" if source == "ats" else source}
            for source, count in sources
        ],
        "skills": [
            {"value": skill, "label": display_name(skill), "count": count}
            for skill, count in skills
        ],
    }
    _filter_options_cache = (key, now + 60, result)
    return result


def saved_jobs(limit: int = 10) -> list[dict[str, Any]]:
    """Return the user's saved jobs, newest decision first."""
    connection = _connection()
    try:
        rows = connection.execute(
            """
            SELECT m.job_id,m.title,m.company,m.site,m.job_url,m.match_score,
                   m.action_priority,m.action_reasons,t.updated_at
            FROM job_triage t
            JOIN market_jobs m ON m.job_id = t.job_id
            WHERE t.decision = 'save'
            ORDER BY t.updated_at DESC, m.action_priority DESC
            LIMIT ?
            """,
            (max(1, min(int(limit), 50)),),
        ).fetchall()
    finally:
        connection.close()
    columns = [
        "job_id", "title", "company", "site", "job_url", "match_score",
        "action_priority", "action_reasons", "updated_at",
    ]
    return [dict(zip(columns, row)) for row in rows]


def _format_job_list_item(number: int, item: dict[str, Any]) -> list[str]:
    title = str(item.get("title") or "Untitled role")[:90]
    company = str(item.get("company") or "Unknown company")[:60]
    fit = item.get("match_score")
    priority = item.get("action_priority")
    scores = []
    if fit is not None:
        scores.append(f"fit {fit}")
    if priority is not None:
        scores.append(f"priority {priority}/100")
    source = str(item.get("site") or "unknown")
    lines = [f"{number}. {title} — {company}"]
    lines.append(f"   🎯 {' · '.join(scores) or 'score unavailable'} · 🔎 {source}")
    known = contacts.line(item.get("company"))
    if known:
        lines.append(f"   🤝 {known}")
    lines.extend(
        f"   ⚠️ {warning}"
        for warning in opportunity.warnings(item.get("opportunity_reasons"))
    )
    if item.get("job_url"):
        lines.append(f"   🔗 {item['job_url']}")
    lines.append(f"   🆔 {str(item.get('job_id', ''))[:12]}")
    return lines


def format_saved_jobs(items: list[dict[str, Any]]) -> str:
    """Format saved jobs for a compact Telegram command response."""
    lines = [f"💾 Saved jobs: {len(items)}"]
    if not items:
        lines.append("No saved jobs yet. Tap 💾 Save on a job card.")
    for number, item in enumerate(items, start=1):
        lines.extend(_format_job_list_item(number, item))
    return "\n".join(lines)


def pending_urgent_jobs(
    threshold: int = 75,
    *,
    company_limit: int = 2,
    now: datetime | None = None,
) -> pd.DataFrame:
    """Return all still-pending jobs that satisfy the urgent alert contract."""
    current = _now(now)
    connection = _connection()
    try:
        _applied_opening(connection)
        rows = connection.execute(
            """
            SELECT m.job_id,m.title,m.company,m.site,m.job_url,m.description,
                   m.city,m.state,m.country,m.is_remote,m.date_posted,
                   m.min_amount,m.max_amount,m.currency,m.match_score,
                   m.match_reasons,m.opportunity_score,m.opportunity_reasons,
                   m.action_priority,m.action_reasons,m.country_eligible,
                   m.required_experience,json_extract(m.raw_payload,'$.applicants'),
                   m.normalized_company
            FROM market_jobs m
            JOIN seen_jobs s ON s.job_id = m.job_id
            WHERE s.notified_at IS NULL AND s.expired_at IS NULL
              AND s.is_active = 1 AND m.matched = 1
              AND NOT opening_applied(m.company,m.title)
              AND NOT EXISTS (SELECT 1 FROM job_triage t WHERE t.job_id=m.job_id
                              AND t.decision IN ('reject','ineligible'))
            ORDER BY m.action_priority DESC,m.first_seen_at DESC
            """
        ).fetchall()
        recent = connection.execute(
            """
            SELECT m.normalized_company,COUNT(*)
            FROM market_jobs m
            JOIN seen_jobs s ON s.job_id = m.job_id
            WHERE s.notified_at IS NOT NULL
              AND datetime(s.notified_at) >= datetime(?)
              AND datetime(s.notified_at) <= datetime(?)
              AND m.normalized_company IS NOT NULL AND m.normalized_company != ''
            GROUP BY m.normalized_company
            """,
            ((current - timedelta(hours=24)).isoformat(), current.isoformat()),
        ).fetchall()
    finally:
        connection.close()
    columns = [
        "job_id", "title", "company", "site", "job_url", "description",
        "city", "state", "country", "is_remote", "date_posted",
        "min_amount", "max_amount", "currency", "match_score",
        "match_reasons", "opportunity_score", "opportunity_reasons",
        "action_priority", "action_reasons", "country_eligible",
        "required_experience", "applicants", "normalized_company",
    ]
    jobs = pd.DataFrame(
        [dict(zip(columns, row)) for row in rows],
        columns=columns,
    )
    selected = urgent_jobs(jobs, threshold, now=now)
    counts = {str(company): int(count) for company, count in recent}
    keep: list[bool] = []
    for _, row in selected.iterrows():
        company = (
            str(row.get("normalized_company"))
            if _present(row.get("normalized_company"))
            else ""
        )
        if company and counts.get(company, 0) >= company_limit:
            keep.append(False)
            continue
        if company:
            counts[company] = counts.get(company, 0) + 1
        keep.append(True)
    return selected.iloc[keep].reset_index(drop=True)


def without_hidden_jobs(jobs: pd.DataFrame) -> pd.DataFrame:
    """Remove rejected jobs and applied openings from realtime notifications."""
    if jobs.empty:
        return jobs.copy()
    connection = _connection()
    try:
        applied = _applied_opening(connection)
        hidden = {
            row[0] for row in connection.execute(
                "SELECT job_id FROM job_triage WHERE decision IN ('reject','ineligible')"
            )
        }
    finally:
        connection.close()
    ids = jobs["job_id"] if "job_id" in jobs else jobs.apply(dedupe.job_id_for, axis=1)
    sent = jobs.apply(lambda row: applied(row.get("company"), row.get("title")), axis=1)
    return jobs.loc[~ids.isin(hidden) & ~sent].copy().reset_index(drop=True)


def urgent_jobs(jobs: pd.DataFrame, threshold: int = 75, *, now: datetime | None = None) -> pd.DataFrame:
    """Select fresh, eligible jobs from any source for immediate alerting."""
    if jobs.empty:
        return jobs.copy()
    current = _now(now)
    keep: list[bool] = []
    for _, row in jobs.iterrows():
        eligible = bool(row.get("country_eligible")) if _present(row.get("country_eligible")) else False
        fresh = False
        if _present(row.get("date_posted")):
            try:
                posted = pd.to_datetime(row.get("date_posted"), utc=True).to_pydatetime()
                fresh = timedelta(0) <= current - posted <= timedelta(hours=24)
            except (TypeError, ValueError, OverflowError):
                pass
        keep.append(eligible and fresh and int(row.get("action_priority") or 0) >= threshold)
    return jobs.loc[keep].copy().reset_index(drop=True)


def digest_hours(settings: dict[str, Any]) -> list[int]:
    """Return the daily digest hours; a lone `digest_hour` still works."""
    hours = settings.get("digest_hours") or [settings.get("digest_hour", 9)]
    if not isinstance(hours, list) or not all(
        type(hour) is int and 0 <= hour <= 23 for hour in hours
    ):
        raise ValueError("notifications.digest_hours must list hours from 0 to 23")
    return sorted(set(hours))


def digest_due(*, hours: Sequence[int] = (9,), timezone_name: str = "Asia/Kolkata", now: datetime | None = None) -> str | None:
    """Return the latest digest slot that started today, unless it was handled.

    Earlier slots the Mac slept through are dropped, so two never arrive together.
    """
    local = _now(now).astimezone(ZoneInfo(timezone_name))
    started = [hour for hour in hours if hour <= local.hour]
    if not started:
        return None
    slot = f"{local.date().isoformat()} {max(started):02}"
    connection = _connection()
    try:
        row = connection.execute("SELECT value FROM runtime_state WHERE key='daily_digest_date'").fetchone()
    finally:
        connection.close()
    handled = str(row[0]) if row else ""
    if len(handled) == 10:  # A bare date was the day's first digest.
        handled += f" {min(hours):02}"
    return slot if slot > handled else None


def mark_digest_sent(slot: str, top: Sequence[str] | None = None) -> None:
    """Close this slot and, when jobs were picked for it, remember them."""
    values = [("daily_digest_date", slot)]
    if top is not None:
        earlier = [job_id for pick in _daily_picks() for job_id in pick]
        # Picks reach back three days, so this never runs out of memory of them.
        values.append(("daily_top", json.dumps([list(top), earlier[:200]])))
    connection = _connection()
    try:
        with connection:
            connection.executemany("INSERT INTO runtime_state(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", values)
    finally:
        connection.close()


def _daily_picks() -> list[list[str]]:
    """Return the jobs picked last, then the ones picked before them."""
    connection = _connection()
    try:
        row = connection.execute("SELECT value FROM runtime_state WHERE key='daily_top'").fetchone()
    finally:
        connection.close()
    return json.loads(row[0]) if row else [[], []]


def pick_daily_top(limit: int = 3) -> list[dict[str, Any]]:
    """Choose the best recent undecided jobs, one per company, never one twice.

    Jobs that were already alerted count too: the best ones usually were.
    """
    earlier = [job_id for pick in _daily_picks() for job_id in pick]
    return today_page(limit, 1, max_age_days=3, exclude=earlier)["items"]


def daily_top() -> dict[str, Any]:
    """Return how many jobs were picked last and the ones still undecided."""
    picked = _daily_picks()[0]
    items = today_page(50, 50, only=picked, include_description=False)["items"]
    return {"picked": len(picked), "items": items}


def format_digest(
    items: list[dict[str, Any]], followups: int, ui_url: str, more: int = 0
) -> str:
    lines = [f"📡 Your top {len(items)} for today" if items else "📡 No top jobs left for today"]
    for number, item in enumerate(items, start=1):
        lines.extend(_format_job_list_item(number, item))
    if followups:
        lines.append(f"📩 {followups} follow-ups due")
    if more > 0:
        lines.append(f"➕ {more} more in the dashboard Inbox")
    if ui_url:
        lines.append(f"📊 Dashboard: {ui_url}")
    return "\n".join(lines)


def digest_buttons(items: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Return one row of decisions per listed job."""
    rows = [
        [
            {"text": f"{icon} {number} {label}", "callback_data": f"jr:{action}:{str(item['job_id'])[:12]}"}
            for icon, label, action in (("✅", "Prepare", "apply"), ("💾", "Save", "save"), ("⏭️", "Skip", "skip"))
        ]
        for number, item in enumerate(items, start=1)
    ]
    return {"inline_keyboard": rows} if rows else None


def set_triage(job_id_or_prefix: str, decision: str, *, reason: str | None = None, notes: str = "", actor: str = "web") -> dict[str, Any]:
    normalized = decision.strip().lower()
    if normalized not in TRIAGE_DECISIONS:
        raise ValueError("invalid triage decision")
    reason_value = str(reason or "").strip().lower() or None
    if normalized in {"reject", "ineligible"} and reason_value not in TRIAGE_REASONS:
        raise ValueError("reject and ineligible decisions require a valid reason")
    if reason_value and reason_value not in TRIAGE_REASONS:
        raise ValueError("invalid triage reason")
    job_id = resolve_market_job_id(job_id_or_prefix)
    timestamp = _now().isoformat()
    connection = _connection()
    try:
        with connection:
            # An automation never replaces the owner's decision or hides a job they added,
            # even when either happened after it chose the job.
            connection.execute(
                f"""INSERT INTO job_triage(job_id,decision,reason,notes,actor,decided_at,updated_at)
                   SELECT ?,?,?,?,?,?,?
                   WHERE ?!='automation' OR ?!='reject' OR NOT EXISTS (
                       SELECT 1 FROM market_jobs m
                       WHERE m.job_id=? AND {job_filters.owner_added()})
                   ON CONFLICT(job_id) DO UPDATE SET
                   decision=excluded.decision,reason=excluded.reason,notes=excluded.notes,
                   actor=excluded.actor,updated_at=excluded.updated_at
                   WHERE excluded.actor!='automation' OR job_triage.actor='automation'""",
                (job_id, normalized, reason_value, str(notes)[:2000], actor, timestamp, timestamp,
                 actor, normalized, job_id),
            )
    finally:
        connection.close()
    try:
        if normalized in {"apply", "network_first"}:
            dedupe.record_feedback(job_id, "relevant", source="triage")
        elif normalized in {"reject", "ineligible"} and actor != "automation":
            dedupe.record_feedback(job_id, "irrelevant", source="triage")
    except ValueError:
        pass
    return {"job_id": job_id, "decision": normalized, "reason": reason_value, "notes": str(notes)[:2000], "decided_at": timestamp}


def resolve_market_job_id(value: str) -> str:
    connection = _connection()
    try:
        rows = connection.execute("SELECT job_id FROM market_jobs WHERE job_id LIKE ? LIMIT 2", (f"{value.strip()}%",)).fetchall()
    finally:
        connection.close()
    if not rows:
        raise ValueError(f"no market job matches ID {value}")
    if len(rows) > 1:
        raise ValueError(f"job ID prefix {value} is ambiguous")
    return str(rows[0][0])


def summary(window: int = 30, role: str | None = None) -> dict[str, Any]:
    window = window if window in {7, 30, 90} else 30
    cutoff = (_now() - timedelta(days=window)).isoformat()
    conditions = ["m.last_seen_at >= ?", "m.country_eligible=1", "m.role_family IN ('backend','python_backend','go_backend','api','platform')", "(m.required_experience IS NULL OR m.required_experience <= 5)"]
    params: list[Any] = [cutoff]
    if role:
        conditions.append("m.role_family=?")
        params.append(role)
    where = " AND ".join(conditions)
    connection = _connection()
    try:
        row = connection.execute(
            f"""SELECT COUNT(*),COUNT(DISTINCT normalized_company),
                       SUM(description_complete),SUM(matched)
                FROM market_jobs m WHERE {where}""", params
        ).fetchone()
    finally:
        connection.close()
    jobs, companies, described, matched = (int(value or 0) for value in row)
    return {"window_days": window, "jobs": jobs, "companies": companies, "described_jobs": described, "description_coverage": round(described/jobs, 4) if jobs else 0.0, "matched_jobs": matched}


def skills(window: int = 30, role: str | None = None) -> dict[str, Any]:
    stats = summary(window, role)
    cutoff = (_now() - timedelta(days=stats["window_days"])).isoformat()
    conditions = ["m.last_seen_at >= ?", "m.country_eligible=1", "m.description_complete=1", "m.role_family IN ('backend','python_backend','go_backend','api','platform')", "(m.required_experience IS NULL OR m.required_experience <= 5)"]
    params: list[Any] = [cutoff]
    if role:
        conditions.append("m.role_family=?")
        params.append(role)
    where = " AND ".join(conditions)
    denominator = int(stats["described_jobs"])
    connection = _connection()
    try:
        rows = connection.execute(
            f"""SELECT r.normalized_term,MIN(r.category),
                       CASE MIN(CASE r.requirement_type
                           WHEN 'required' THEN 0 WHEN 'preferred' THEN 1 ELSE 2 END)
                           WHEN 0 THEN 'required' WHEN 1 THEN 'preferred'
                           ELSE 'mentioned' END,
                       COUNT(DISTINCT r.job_id),
                       COUNT(DISTINCT m.normalized_company)
                FROM job_requirements r JOIN market_jobs m ON m.job_id=r.job_id
                WHERE {where}
                GROUP BY r.normalized_term
                ORDER BY COUNT(DISTINCT m.normalized_company) DESC,COUNT(DISTINCT r.job_id) DESC,r.normalized_term""", params
        ).fetchall()
    finally:
        connection.close()
    items = [{"term": row[0], "label": display_name(row[0]), "searchable": row[0] in TAXONOMY, "category": row[1], "requirement_type": row[2], "postings": int(row[3]), "companies": int(row[4]), "posting_frequency": round(int(row[3])/denominator, 4) if denominator else 0.0} for row in rows]
    return {**stats, "items": items}


def backfill_seen_jobs() -> int:
    """Idempotently import legacy delivered jobs without fabricating fields."""
    connection = _connection()
    try:
        rows = connection.execute("SELECT job_id,title,company,site,first_seen_at,notification_payload FROM seen_jobs").fetchall()
    finally:
        connection.close()
    frame_rows: list[dict[str, Any]] = []
    for job_id, title, company, site, first_seen, payload in rows:
        try:
            item = json.loads(payload or "{}")
        except (TypeError, json.JSONDecodeError):
            item = {}
        item.update({"job_id": job_id, "title": item.get("title") or title, "company": item.get("company") or company, "site": item.get("site") or site, "matched": True, "search_name": "legacy_import", "_legacy_first_seen": first_seen})
        frame_rows.append(item)
    # job_id_for reproduces URL IDs; legacy payloads without URLs may differ, so
    # persist through the normal path only when identity remains stable.
    if not frame_rows:
        return 0
    frame = add_action_scores(pd.DataFrame(frame_rows))
    imported = persist_evaluated(frame, 0)
    connection = _connection()
    try:
        with connection:
            for row in frame_rows:
                if row.get("_legacy_first_seen"):
                    connection.execute("UPDATE market_jobs SET first_seen_at=? WHERE job_id=?", (row["_legacy_first_seen"], row["job_id"]))
    finally:
        connection.close()
    return imported
