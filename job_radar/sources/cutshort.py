"""Cutshort public job-page adapter, read from the page's embedded JSON."""

from __future__ import annotations

import json
import re
from typing import Any

import requests

from .. import scrape_state
from . import is_within_window
from .common import bounded_text, collect, frame

_NEXT_DATA = re.compile(
    r"""<script[^>]+id=["']__NEXT_DATA__["'][^>]*>(.*?)</script>""", re.DOTALL
)
_TAGS = re.compile(r"<[^>]+>")


def _page_jobs(html: str) -> list[dict[str, Any]]:
    match = _NEXT_DATA.search(html)
    if not match:
        return []
    queries = json.loads(match.group(1))["props"]["pageProps"]["dehydratedState"][
        "queries"
    ]
    for query in queries:
        data = (query.get("state") or {}).get("data") or {}
        jobs = ((data.get("data") or {}).get("pageData") or {}).get("jobs")
        if jobs:
            return jobs
    return []


def _job_row(job: dict[str, Any]) -> dict[str, Any]:
    facts = job.get("jobFactSummary") or {}
    salary = job.get("salaryRange") or {}
    minimum_years = (job.get("expRange") or {}).get("min")
    skills = ", ".join((job.get("allSkillsObj") or {}).values())
    location = job.get("locationsText") or facts.get("locations")
    description = _TAGS.sub(" ", str(job.get("sanitizedComment") or ""))
    if minimum_years:
        description = f"Requires {minimum_years}+ years of experience. {description}"
    return {
        "title": str(job.get("headline") or "Untitled role"),
        "company": facts.get("companyName") or "Unknown company",
        "city": location,
        "location": location,
        "country": "India",
        "job_url": str(job.get("publicUrl") or ""),
        "description": f"{description} Skills: {skills}."[:12000],
        "is_remote": bool(re.search(r"\bremote\b", str(location), re.IGNORECASE)),
        "site": "cutshort",
        "date_posted": facts.get("postedDate"),
        "min_amount": salary.get("min"),
        "max_amount": salary.get("max"),
        "currency": salary.get("currency"),
    }


def scrape(settings: dict[str, Any], session: requests.Session, timeout: int) -> Any:
    """Fetch configured public Cutshort search pages."""

    def page(page_url: Any) -> list[dict[str, Any]]:
        response = session.get(str(page_url), timeout=timeout)
        response.raise_for_status()
        jobs = _page_jobs(bounded_text(response))
        if not jobs:
            scrape_state.record_scraper_health_event(
                "cutshort", f"zero_results:{page_url}"
            )
            raise RuntimeError(f"Cutshort returned no jobs: {page_url}")
        return [_job_row(job) for job in jobs]

    found, errors = collect(settings.get("pages") or [], page)
    rows = {row["job_url"]: row for row in found}
    max_age_days = int(settings.get("max_posting_age_days", 14))
    result = frame(
        [
            row
            for row in rows.values()
            if is_within_window(row["date_posted"], max_age_days)
        ]
    )
    result.attrs["source_errors"] = errors
    return result
