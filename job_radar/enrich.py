"""Add full descriptions to promising listings before the final match."""

from __future__ import annotations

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


def add_descriptions(
    evaluated: pd.DataFrame,
    *,
    linkedin_limit: int = 4,
    board_limit: int = 100,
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
    budget = {"linkedin": linkedin_limit, "ats:greenhouse": board_limit}
    if scrape_state.blocked_until(LINKEDIN_STATE, read_only=True):
        budget["linkedin"] = 0
    session = requests.Session()
    deadline = time.monotonic() + TIME_LIMIT_SECONDS
    for index, row in missing.iterrows():
        if ids[index] in stored:
            jobs.at[index, "description"] = stored[ids[index]]
            continue
        site = str(row.get("site"))
        if budget.get(site, 0) <= 0 or time.monotonic() > deadline:
            continue
        budget[site] -= 1
        try:
            if site == "linkedin":
                text, applicants = _linkedin(session, str(row.get("job_url")))
                jobs.at[index, "applicants"] = applicants
                time.sleep(random.uniform(3, 6))
                if persist_state:
                    scrape_state.record_success(LINKEDIN_STATE, 1)
            else:
                text, _ = _greenhouse(session, str(row.get("detail_url")))
        except (requests.RequestException, ValueError) as exc:
            logger.warning("description_failed site=%s error=%s", site, exc)
            response = getattr(exc, "response", None)
            status = getattr(response, "status_code", None)
            # Anything but a missing job means the site itself has a problem.
            if status not in {404, 410}:
                budget[site] = 0
            if site == "linkedin" and persist_state:
                if status in {403, 429, 999}:
                    scrape_state.record_blocked(
                        LINKEDIN_STATE,
                        120,
                        720,
                        retry_after=getattr(response, "headers", {}).get("Retry-After"),
                    )
                elif status not in {404, 410}:
                    scrape_state.record_failure(LINKEDIN_STATE, str(exc))
            continue
        if text:
            jobs.at[index, "description"] = text[:12000]
    return jobs
