"""Public remote-job feeds: Himalayas, RemoteOK, Jobicy, and We Work Remotely."""

from __future__ import annotations

import re
from email.utils import parsedate_to_datetime
from html import unescape
from typing import Any
from xml.etree import ElementTree

import requests

from . import is_within_window
from .common import (
    bounded_json,
    bounded_text,
    collect,
    frame,
    remote_restriction,
    utc_from_milliseconds,
)

_TAGS = re.compile(r"<[^>]+>")


def _plain(html: Any) -> str:
    text = _TAGS.sub(" ", unescape(str(html or "")))
    return re.sub(r"[ \t]+", " ", unescape(text)).strip()[:12000]


def _get(session: requests.Session, url: str, timeout: int, **params: Any) -> Any:
    response = session.get(url, params=params, timeout=timeout)
    response.raise_for_status()
    return response


def _row(
    site: str, title: Any, company: Any, url: Any, location: str, **extra: Any
) -> dict[str, Any]:
    return {
        "title": str(title or "").strip(),
        "company": str(company or "Unknown company").strip(),
        "job_url": str(url or ""),
        "location": location or "Remote",
        "is_remote": True,
        "remote_restriction": remote_restriction(location),
        "site": site,
        **extra,
    }


def _recent(rows: list[dict[str, Any]], settings: dict[str, Any]) -> Any:
    days = int(settings.get("max_posting_age_days", 14))
    unique = {row["job_url"]: row for row in rows if row["title"] and row["job_url"]}
    return frame(
        [row for row in unique.values() if is_within_window(row["date_posted"], days)]
    )


def himalayas(settings: dict[str, Any], session: requests.Session, timeout: int) -> Any:
    def search(query: str) -> list[dict[str, Any]]:
        response = _get(
            session,
            "https://himalayas.app/jobs/api/search",
            timeout,
            q=query,
            country=settings.get("country", "IN"),
            sort="recent",
        )
        return [
            _row(
                "himalayas",
                job.get("title"),
                job.get("companyName"),
                job.get("applicationLink") or job.get("guid"),
                ", ".join(map(str, job.get("locationRestrictions") or [])),
                description=_plain(job.get("description")),
                date_posted=utc_from_milliseconds(
                    float(job.get("pubDate") or 0) * 1000
                ),
                min_amount=job.get("minSalary"),
                max_amount=job.get("maxSalary"),
                currency=job.get("currency"),
            )
            for job in bounded_json(response).get("jobs") or []
        ]

    rows, errors = collect(settings.get("queries") or ["backend"], search)
    result = _recent(rows, settings)
    result.attrs["source_errors"] = errors
    return result


def remoteok(settings: dict[str, Any], session: requests.Session, timeout: int) -> Any:
    jobs = bounded_json(_get(session, "https://remoteok.com/api", timeout))
    return _recent(
        [
            _row(
                "remoteok",
                job.get("position"),
                job.get("company"),
                job.get("url"),
                str(job.get("location") or ""),
                description=_plain(job.get("description")),
                date_posted=job.get("date"),
                min_amount=job.get("salary_min") or None,
                max_amount=job.get("salary_max") or None,
                currency="USD" if job.get("salary_min") else None,
            )
            for job in jobs
            if job.get("position")
        ],
        settings,
    )


def jobicy(settings: dict[str, Any], session: requests.Session, timeout: int) -> Any:
    response = _get(
        session,
        "https://jobicy.com/api/v2/remote-jobs",
        timeout,
        count=50,
        industry="engineering",
    )
    return _recent(
        [
            _row(
                "jobicy",
                unescape(str(job.get("jobTitle") or "")),
                unescape(str(job.get("companyName") or "")),
                job.get("url"),
                str(job.get("jobGeo") or ""),
                description=_plain(job.get("jobDescription")),
                date_posted=job.get("pubDate"),
            )
            for job in bounded_json(response).get("jobs") or []
        ],
        settings,
    )


def weworkremotely(
    settings: dict[str, Any], session: requests.Session, timeout: int
) -> Any:
    response = _get(
        session,
        "https://weworkremotely.com/categories/remote-back-end-programming-jobs.rss",
        timeout,
    )
    rows = []
    for item in ElementTree.fromstring(bounded_text(response)).iter("item"):
        company, _, title = str(item.findtext("title") or "").partition(": ")
        posted = item.findtext("pubDate")
        rows.append(
            _row(
                "weworkremotely",
                title or company,
                company,
                item.findtext("link"),
                str(item.findtext("region") or ""),
                description=_plain(item.findtext("description")),
                date_posted=(
                    parsedate_to_datetime(posted).isoformat() if posted else None
                ),
            )
        )
    return _recent(rows, settings)
