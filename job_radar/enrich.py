"""Add full descriptions to promising listings before the final match."""

from __future__ import annotations

import json
import logging
import random
import re
import time
from html import unescape

import pandas as pd
import requests
from bs4 import BeautifulSoup

from . import dedupe, scrape_state, storage
from .sources.common import bounded_json, bounded_text

logger = logging.getLogger(__name__)

MINIMUM_LENGTH = 80
# Title-only scores this low can still match once the description is known.
CANDIDATE_SCORE = 4
# Slow sites must not delay the next scheduled run.
TIME_LIMIT_SECONDS = 180
# LinkedIn refuses bursts of detail pages, so refusals pause this step alone.
LINKEDIN_STATE = "linkedin_details"
# Stored candidates are worth a request for as long as they are fresh.
RETRY_HOURS = 72
# A missing job is given up at once, an unreadable page after this many tries.
MAX_ATTEMPTS = 3
FAILURES_STATE = "description_failures"
_LINKEDIN_ID = re.compile(r"linkedin\.com/jobs/view/(?:[^/?]*-)?(\d+)")
_APPLICANTS = re.compile(r"(\d[\d,]*)\s+applicants", re.IGNORECASE)
_LINKEDIN_DETAIL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{}"
_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/140.0 Safari/537.36"
)


def _linkedin(session: requests.Session, url: str) -> tuple[str, str | None]:
    match = _LINKEDIN_ID.search(url)
    if not match:
        return "", None
    response = session.get(
        _LINKEDIN_DETAIL.format(match.group(1)),
        headers={"User-Agent": _USER_AGENT},
        timeout=15,
    )
    response.raise_for_status()
    html = bounded_text(response)
    body = BeautifulSoup(html, "lxml").select_one(".show-more-less-html__markup")
    if body is None:
        raise ValueError("LinkedIn page has no job description")
    applicants = _APPLICANTS.search(html)
    return (
        body.get_text("\n", strip=True),
        applicants.group(1) if applicants else None,
    )


def _greenhouse(session: requests.Session, url: str) -> tuple[str, str | None]:
    response = session.get(url, timeout=15)
    response.raise_for_status()
    html = unescape(str(bounded_json(response).get("content") or ""))
    return BeautifulSoup(html, "lxml").get_text("\n", strip=True), None


def _smartrecruiters(session: requests.Session, url: str) -> tuple[str, str | None]:
    response = session.get(url, timeout=15)
    response.raise_for_status()
    job_ad = bounded_json(response).get("jobAd") or {}
    sections = job_ad.get("sections") or {}
    parts: list[str] = []
    for key in ("jobDescription", "qualifications", "additionalInformation"):
        section = sections.get(key) or {}
        html = str(section.get("text") or "")
        text = BeautifulSoup(html, "lxml").get_text("\n", strip=True)
        if text:
            parts.append(text)
    return "\n".join(parts), None


def _stored_descriptions(job_ids: list[str]) -> dict[str, str]:
    if not job_ids or not dedupe.DATABASE_PATH.exists():
        return {}
    connection = storage.connect(dedupe.DATABASE_PATH, read_only=True)
    try:
        marks = ",".join("?" * len(job_ids))
        return dict(
            connection.execute(
                f"""SELECT job_id, description FROM market_jobs
                    WHERE description_complete = 1 AND job_id IN ({marks})""",
                job_ids,
            ).fetchall()
        )
    finally:
        connection.close()


def _stored_remote(job_ids: list[str]) -> set[str]:
    """LinkedIn jobs an earlier remote-only search already found."""
    if not job_ids or not dedupe.DATABASE_PATH.exists():
        return set()
    connection = storage.connect(dedupe.DATABASE_PATH, read_only=True)
    try:
        marks = ",".join("?" * len(job_ids))
        return {
            row[0]
            for row in connection.execute(
                f"""SELECT job_id FROM market_jobs
                    WHERE site = 'linkedin' AND is_remote = 1 AND job_id IN ({marks})""",
                job_ids,
            )
        }
    finally:
        connection.close()


def _missing(jobs: pd.DataFrame) -> pd.DataFrame:
    return jobs[
        jobs["exclusion_reason"].isna()
        & (jobs["match_score"] >= CANDIDATE_SCORE)
        & (jobs["description"].fillna("").astype(str).str.len() < MINIMUM_LENGTH)
    ].sort_values("match_score", ascending=False)


def undescribed_urls(jobs: pd.DataFrame) -> list[str]:
    """Return board job URLs that still need a description on a later run."""
    if not {"detail_url", "description", "exclusion_reason"} <= set(jobs.columns):
        return []
    return _missing(jobs)["detail_url"].dropna().astype(str).tolist()


def new_budget() -> dict[str, int]:
    """Requests one run may spend, shared by its own and by stored candidates."""
    return {"linkedin": 4, "ats:greenhouse": 100, "ats:smartrecruiters": 60}


def _failures() -> dict[str, int]:
    return json.loads(scrape_state.get_runtime_value(FAILURES_STATE) or "{}")


def _count_failure(job_id: str, attempts: int) -> None:
    failures = _failures()
    # Reinserted last, so only the oldest entries fall off.
    failures[job_id] = failures.pop(job_id, 0) + attempts
    scrape_state.set_runtime_value(
        FAILURES_STATE, json.dumps(dict(list(failures.items())[-500:]))
    )


def _fetch(
    session: requests.Session,
    job_id: str,
    site: str,
    url: str,
    budget: dict[str, int],
    persist_state: bool,
) -> tuple[str, str | None]:
    """Spend one request; a refusal or outage empties the site's budget."""
    if site == "linkedin" and not _LINKEDIN_ID.search(url):
        if persist_state:
            _count_failure(job_id, MAX_ATTEMPTS)
        return "", None
    budget[site] -= 1
    applicants = None
    try:
        if site == "linkedin":
            text, applicants = _linkedin(session, url)
            time.sleep(random.uniform(3, 6))
            if persist_state:
                scrape_state.record_success(LINKEDIN_STATE, 1)
        elif site == "ats:smartrecruiters":
            text, _ = _smartrecruiters(session, url)
        else:
            text, _ = _greenhouse(session, url)
    except (requests.RequestException, ValueError, AttributeError) as exc:
        logger.warning("description_failed site=%s error=%s", site, exc)
        response = getattr(exc, "response", None)
        status = getattr(response, "status_code", None)
        # Anything but a missing job means the site itself has a problem.
        gone = status in {404, 410}
        if not gone:
            budget[site] = 0
        if site == "linkedin" and persist_state:
            if status in {403, 429, 999}:
                scrape_state.record_blocked(
                    LINKEDIN_STATE,
                    120,
                    720,
                    retry_after=getattr(response, "headers", {}).get("Retry-After"),
                )
                return "", None
            if not gone:
                scrape_state.record_failure(LINKEDIN_STATE, str(exc))
            if status or not isinstance(exc, requests.RequestException):
                _count_failure(job_id, MAX_ATTEMPTS if gone else 1)
        return "", None
    if len(text) < MINIMUM_LENGTH and site == "linkedin" and persist_state:
        _count_failure(job_id, MAX_ATTEMPTS)
    return text[:12000], applicants


def add_descriptions(
    evaluated: pd.DataFrame,
    *,
    budget: dict[str, int] | None = None,
    persist_state: bool = True,
) -> pd.DataFrame:
    """Fill missing descriptions for unexcluded candidates, best titles first."""
    if evaluated.empty:
        return evaluated
    jobs = evaluated.copy()
    for column in ("description", "applicants", "detail_url"):
        if column not in jobs:
            jobs[column] = None
        jobs[column] = jobs[column].astype("object")
    missing = _missing(jobs)
    ids = {index: dedupe.job_id_for(row) for index, row in missing.iterrows()}
    stored = _stored_descriptions(list(ids.values()))
    remote = _stored_remote(list(ids.values()))
    if remote:
        jobs.loc[[i for i, job_id in ids.items() if job_id in remote], "is_remote"] = True
    budget = new_budget() if budget is None else budget
    if scrape_state.blocked_until(LINKEDIN_STATE, read_only=True):
        budget["linkedin"] = 0
    failures = _failures()
    session = requests.Session()
    deadline = time.monotonic() + TIME_LIMIT_SECONDS
    for index, row in missing.iterrows():
        job_id = ids[index]
        if job_id in stored:
            jobs.at[index, "description"] = stored[job_id]
            continue
        site = str(row.get("site"))
        if (
            budget.get(site, 0) <= 0
            or time.monotonic() > deadline
            or failures.get(job_id, 0) >= MAX_ATTEMPTS
        ):
            continue
        url = row.get("job_url" if site == "linkedin" else "detail_url")
        if site != "linkedin" and not (isinstance(url, str) and url):
            continue
        text, applicants = _fetch(
            session, job_id, site, str(url), budget, persist_state
        )
        if applicants:
            jobs.at[index, "applicants"] = applicants
        if text:
            jobs.at[index, "description"] = stored[job_id] = text
    return jobs


def fetch_stored(budget: dict[str, int]) -> dict[str, tuple[str, str | None]]:
    """Spend the LinkedIn budget on recent candidates, highest priority first.

    LinkedIn refuses job pages for hours at a time, so most jobs get their text
    only on a later run, when they are no longer in the search results.
    """
    if (
        budget["linkedin"] <= 0
        or not dedupe.DATABASE_PATH.exists()
        or scrape_state.blocked_until(LINKEDIN_STATE, read_only=True)
    ):
        return {}
    connection = storage.connect(dedupe.DATABASE_PATH, read_only=True)
    try:
        rows = connection.execute(
            """SELECT m.job_id, m.job_url FROM market_jobs m
               LEFT JOIN seen_jobs s ON s.job_id = m.job_id
               WHERE m.site = 'linkedin' AND m.description_complete = 0
                   AND m.exclusion_reason IS NULL AND m.match_score >= ?
                   AND julianday(m.last_seen_at) >= julianday('now', ?)
                   AND COALESCE(s.is_active, 1) = 1
                   AND NOT EXISTS (SELECT 1 FROM applications a
                                   WHERE a.job_id = m.job_id)
                   AND NOT EXISTS (SELECT 1 FROM job_triage t
                                   WHERE t.job_id = m.job_id
                                       AND t.decision IN ('reject', 'ineligible'))
               ORDER BY m.action_priority DESC, m.match_score DESC,
                        m.first_seen_at DESC""",
            (CANDIDATE_SCORE, f"-{RETRY_HOURS} hours"),
        ).fetchall()
    finally:
        connection.close()
    failures = _failures()
    session = requests.Session()
    found: dict[str, tuple[str, str | None]] = {}
    for job_id, url in rows:
        if budget["linkedin"] <= 0:
            break
        if failures.get(job_id, 0) >= MAX_ATTEMPTS:
            continue
        text, applicants = _fetch(session, job_id, "linkedin", str(url), budget, True)
        if len(text) >= MINIMUM_LENGTH:
            found[job_id] = (text, applicants)
    return found
