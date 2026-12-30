"""ATS public JSON API adapters (Greenhouse, Lever, Ashby, SmartRecruiters)."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
import requests

from . import is_within_window
from .common import bounded_json, frame, remote_restriction, validate_slug

logger = logging.getLogger(__name__)

BOARDS_PATH = Path(__file__).with_name("ats_boards.json")
ETAG_KEY = "ats_etags"
UNREAD_KEY = "ats_unread_boards"
# Lever and Ashby include every description, so large employers exceed the default.
MAX_BOARD_BYTES = 20 * 1024 * 1024
_TECH_TITLE = re.compile(
    r"\b(engineer|developer|programmer|backend|back-end|sde|sre|devops|python|golang)",
    re.IGNORECASE,
)
# Board versions seen by the last run and not yet committed. main commits them
# only after the jobs are stored, so a crashed run rereads those boards.
_etags: dict[str, str] = {}
# Boards a rate limit kept from being read; the next run reads them first.
_unread: list[str] = []


def _get_board(
    url: str,
    session: requests.Session,
    timeout: int,
    expected: type[Any] = dict,
) -> Any:
    """Return a board's JSON, or None when it is missing or unchanged."""
    headers = {"If-None-Match": _etags[url]} if url in _etags else {}
    response = session.get(url, headers=headers, timeout=timeout)
    if response.status_code == 404:
        logger.warning("ATS board not found: %s", url)
        return None
    if response.status_code == 304:
        return None
    response.raise_for_status()
    data = bounded_json(response, max_bytes=MAX_BOARD_BYTES)
    # Remember the version only after it parsed, or a bad read would be skipped.
    etag = getattr(response, "headers", {}).get("ETag")
    if etag and isinstance(data, expected):
        _etags[url] = etag
    return data or {}


def commit_etags(unfinished_urls: Sequence[str] = ()) -> None:
    """Persist board versions once the jobs they returned are safely stored.

    A board with an unfinished job is forgotten, so the next run reads it again.
    """
    from .. import scrape_state

    for url in list(_etags):
        board = url.partition("?")[0]
        if any(job_url.startswith(f"{board}/") for job_url in unfinished_urls):
            del _etags[url]
    scrape_state.set_runtime_value(ETAG_KEY, json.dumps(_etags))
    scrape_state.set_runtime_value(UNREAD_KEY, json.dumps(_unread))


def fetch_greenhouse(
    slug: str,
    session: requests.Session,
    timeout: int = 30,
    max_age_days: int = 14,
    company_name: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch jobs from Greenhouse public JSON API."""
    if not slug or not slug.strip():
        return []
    normalized_slug = validate_slug(slug)
    url = f"https://boards-api.greenhouse.io/v1/boards/{normalized_slug}/jobs"
    try:
        data = _get_board(url, session, timeout)
        if data is None:
            return []
    except Exception as exc:
        raise RuntimeError(
            f"Greenhouse fetch failed for slug={normalized_slug}: {exc}"
        ) from exc

    jobs_data = data.get("jobs") or []
    company = company_name or normalized_slug.capitalize()
    rows: list[dict[str, Any]] = []

    for item in jobs_data:
        date_posted = item.get("first_published") or item.get("updated_at")
        if not is_within_window(date_posted, max_age_days):
            continue

        title = str(item.get("title", "")).strip()
        if not title:
            continue

        job_url = str(item.get("absolute_url", "")).strip()
        location_obj = item.get("location") or {}
        location_str = (
            location_obj.get("name")
            if isinstance(location_obj, dict)
            else str(location_obj)
        ) or ""

        is_remote = bool(
            re.search(r"\bremote\b", location_str, re.IGNORECASE)
            or re.search(r"\bremote\b", title, re.IGNORECASE)
        )

        content = str(item.get("content") or "").strip()

        rows.append(
            {
                "title": title,
                "company": company,
                "city": location_str or None,
                "location": location_str or None,
                "state": None,
                "country": None,
                "job_url": job_url,
                "description": content[:12000] or None,
                "detail_url": f"{url}/{int(item['id'])}",
                "greenhouse_board": normalized_slug,
                "is_remote": is_remote,
                "remote_restriction": remote_restriction(location_str),
                "site": "ats:greenhouse",
                "date_posted": date_posted,
                "min_amount": None,
                "max_amount": None,
                "currency": None,
            }
        )
    return rows


def fetch_lever(
    slug: str,
    session: requests.Session,
    timeout: int = 30,
    max_age_days: int = 14,
    company_name: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch jobs from Lever public JSON API."""
    if not slug or not slug.strip():
        return []
    normalized_slug = validate_slug(slug)
    url = f"https://api.lever.co/v0/postings/{normalized_slug}?mode=json"
    try:
        data = _get_board(url, session, timeout, expected=list)
        if data is None:
            return []
        if not isinstance(data, list):
            data = []
    except Exception as exc:
        raise RuntimeError(
            f"Lever fetch failed for slug={normalized_slug}: {exc}"
        ) from exc

    company = company_name or normalized_slug.capitalize()
    rows: list[dict[str, Any]] = []

    for item in data:
        if not isinstance(item, dict):
            continue
        created_at = item.get("createdAt")
        date_posted = None
        if created_at is not None:
            try:
                date_posted = datetime.fromtimestamp(
                    float(created_at) / 1000.0, tz=timezone.utc
                ).isoformat()
            except (ValueError, TypeError, OSError):
                date_posted = None

        if not is_within_window(date_posted or created_at, max_age_days):
            continue

        title = str(item.get("text", "")).strip()
        if not title:
            continue

        job_url = str(item.get("hostedUrl", "")).strip()
        categories = item.get("categories") or {}
        if not isinstance(categories, dict):
            categories = {}
        location_str = "; ".join(
            str(value)
            for value in categories.get("allLocations")
            or [categories.get("location")]
            if value
        )
        workplace_type = str(item.get("workplaceType") or "").lower()

        is_remote = workplace_type == "remote" or bool(
            re.search(r"\bremote\b", location_str, re.IGNORECASE)
            or re.search(r"\bremote\b", title, re.IGNORECASE)
        )

        desc = str(
            item.get("descriptionPlain") or item.get("description") or ""
        ).strip()

        rows.append(
            {
                "title": title,
                "company": company,
                "city": location_str or None,
                "location": location_str or None,
                "state": None,
                "country": None,
                "job_url": job_url,
                "description": desc[:12000] if desc else title,
                "is_remote": is_remote,
                "remote_restriction": remote_restriction(location_str),
                "site": "ats:lever",
                "date_posted": date_posted,
                "min_amount": None,
                "max_amount": None,
                "currency": None,
            }
        )
    return rows


def fetch_ashby(
    slug: str,
    session: requests.Session,
    timeout: int = 30,
    max_age_days: int = 14,
    company_name: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch jobs from Ashby public JSON API."""
    if not slug or not slug.strip():
        return []
    normalized_slug = validate_slug(slug)
    url = f"https://api.ashbyhq.com/posting-api/job-board/{normalized_slug}"
    try:
        data = _get_board(url, session, timeout)
        if data is None:
            return []
    except Exception as exc:
        raise RuntimeError(
            f"Ashby fetch failed for slug={normalized_slug}: {exc}"
        ) from exc

    jobs_data = data.get("jobs") or []
    company = company_name or normalized_slug.capitalize()
    rows: list[dict[str, Any]] = []

    for item in jobs_data:
        date_posted = item.get("publishedAt")
        if not is_within_window(date_posted, max_age_days):
            continue

        title = str(item.get("title", "")).strip()
        if not title:
            continue

        job_url = str(item.get("jobUrl", "")).strip()
        location_str = "; ".join(
            str(value)
            for value in (
                item.get("locationName") or item.get("location"),
                *(
                    place.get("location")
                    for place in item.get("secondaryLocations") or []
                ),
            )
            if value
        )
        # Ashby sets isRemote for hybrid roles too; workplaceType is precise.
        workplace = str(item.get("workplaceType") or "").lower()
        is_remote = bool(
            (workplace == "remote" if workplace else item.get("isRemote"))
            or re.search(r"\bremote\b", location_str, re.IGNORECASE)
            or re.search(r"\bremote\b", title, re.IGNORECASE)
        )

        desc = str(
            item.get("descriptionPlain") or item.get("descriptionHtml") or ""
        ).strip()

        rows.append(
            {
                "title": title,
                "company": company,
                "city": location_str or None,
                "location": location_str or None,
                "state": None,
                "country": None,
                "job_url": job_url,
                "description": desc[:12000] if desc else title,
                "is_remote": is_remote,
                "remote_restriction": remote_restriction(location_str),
                "site": "ats:ashby",
                "date_posted": date_posted,
                "min_amount": None,
                "max_amount": None,
                "currency": None,
            }
        )
    return rows


def fetch_smartrecruiters(
    slug: str,
    session: requests.Session,
    timeout: int = 30,
    max_age_days: int = 14,
    company_name: str | None = None,
) -> list[dict[str, Any]]:
    """Fetch jobs from SmartRecruiters public JSON API."""
    if not slug or not slug.strip():
        return []
    normalized_slug = validate_slug(slug)
    url = f"https://api.smartrecruiters.com/v1/companies/{normalized_slug}/postings"
    items: list[Any] = []
    try:
        offset = 0
        for _ in range(10):
            page_url = url if offset == 0 else f"{url}?offset={offset}"
            data = _get_board(page_url, session, timeout)
            if data is None:
                break
            if not isinstance(data, dict):
                break
            content = data.get("content") or []
            if not isinstance(content, list):
                break
            page_offset = data.get("offset")
            if offset and isinstance(page_offset, int) and page_offset != offset:
                break
            items.extend(content)
            if not content:
                break
            offset += len(content)
            total = data.get("totalFound")
            if not isinstance(total, int) or offset >= total:
                break
    except Exception as exc:
        # No job of this company is kept, so the next run must read page 1 again.
        _etags.pop(url, None)
        raise RuntimeError(
            f"SmartRecruiters fetch failed for slug={normalized_slug}: {exc}"
        ) from exc

    company = company_name or normalized_slug.capitalize()
    rows: list[dict[str, Any]] = []

    for item in items:
        date_posted = item.get("releasedDate")
        if not is_within_window(date_posted, max_age_days):
            continue

        title = str(item.get("name", "")).strip()
        if not title:
            continue

        job_id = str(item.get("id") or "").strip()
        job_url = (
            f"https://jobs.smartrecruiters.com/{normalized_slug}/{job_id}"
            if job_id
            else ""
        )
        detail_url = f"{url}/{job_id}" if job_id else None
        location_obj = item.get("location") or {}
        city = (
            location_obj.get("city")
            if isinstance(location_obj, dict)
            else None
        )
        state = (
            location_obj.get("region")
            if isinstance(location_obj, dict)
            else None
        )
        country = (
            location_obj.get("country")
            if isinstance(location_obj, dict)
            else None
        )
        is_remote_flag = (
            location_obj.get("remote")
            if isinstance(location_obj, dict)
            else None
        )
        is_remote = bool(
            is_remote_flag or re.search(r"\bremote\b", title, re.IGNORECASE)
        )
        location_text = ", ".join(
            str(value) for value in (city, state, country) if value
        )
        if is_remote:
            location_text = f"Remote, {location_text}" if location_text else "Remote"

        rows.append(
            {
                "title": title,
                "company": company,
                "city": city,
                "location": location_text or None,
                "state": state,
                "country": country,
                "job_url": job_url,
                "detail_url": detail_url,
                "description": None,
                "is_remote": is_remote,
                "remote_restriction": remote_restriction(location_text),
                "site": "ats:smartrecruiters",
                "date_posted": date_posted,
                "min_amount": None,
                "max_amount": None,
                "currency": None,
            }
        )
    return rows


FETCHERS = {
    "greenhouse": fetch_greenhouse,
    "lever": fetch_lever,
    "ashby": fetch_ashby,
    "smartrecruiters": fetch_smartrecruiters,
}


def scrape(
    settings: dict[str, Any],
    session: requests.Session,
    timeout: int,
) -> pd.DataFrame:
    """Fetch job postings for all configured and discovered ATS company slugs."""
    configured_companies = settings.get("ats_companies")
    if configured_companies is None:
        configured_companies = settings.get("companies", [])
    companies = [dict(item) for item in configured_companies]
    companies += [
        {"provider": provider, "slug": slug, "name": name}
        for provider, slug, name in json.loads(BOARDS_PATH.read_text(encoding="utf-8"))
    ]
    max_age_days = int(settings.get("max_posting_age_days", 14))

    try:
        from .. import scrape_state

        companies += scrape_state.get_discovered_companies()
        _etags.clear()
        _etags.update(
            json.loads(scrape_state.get_runtime_value(ETAG_KEY) or "{}")
        )
        _unread[:] = json.loads(scrape_state.get_runtime_value(UNREAD_KEY) or "[]")
    except Exception as exc:
        logger.warning("Could not load saved ATS state: %s", exc)
    unique = {
        (
            str(item.get("provider", "")).strip().lower(),
            str(item.get("slug", "")).strip().lower(),
        ): item
        for item in reversed(companies)
    }

    waiting = {board: place for place, board in enumerate(_unread)}
    boards = sorted(
        (item for item in unique.items() if item[0][0] in FETCHERS),
        key=lambda item: waiting.get("/".join(item[0]), len(waiting)),
    )
    _unread.clear()
    limited: set[str] = set()
    refused: set[str] = set()

    def fetch(item: tuple[tuple[str, str], dict[str, Any]]) -> Any:
        (provider, slug), company = item
        if provider in limited:
            # Before the refused board, which may be refused again.
            _unread.insert(0, f"{provider}/{slug}")
            return f"{provider}/{slug}: skipped after a rate limit"
        try:
            return FETCHERS[provider](
                slug,
                session=session,
                timeout=timeout,
                max_age_days=max_age_days,
                company_name=company.get("name"),
            )
        except Exception as exc:
            logger.warning("ATS company fetch failed: %s/%s: %s", provider, slug, exc)
            response = getattr(exc.__cause__ or exc, "response", None)
            if getattr(response, "status_code", None) == 429:
                limited.add(provider)
                refused.add(f"{provider}/{slug}")
                _unread.append(f"{provider}/{slug}")
            return f"{provider}/{slug}: {type(exc).__name__}: {exc}"

    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(executor.map(fetch, boards))
    # Keep boards still waiting from earlier runs ahead of ones already read,
    # and refused boards behind skipped ones so repeated 429s cannot starve any.
    _unread.sort(key=lambda board: (board not in waiting, board in refused))
    errors = [result for result in results if isinstance(result, str)]
    if errors and len(errors) == len(results):
        raise RuntimeError("; ".join(errors)[:500])
    rows = [
        row
        for result in results
        if not isinstance(result, str)
        for row in result
        if _TECH_TITLE.search(row["title"])
    ]
    frame_rows = frame(rows)
    # A few dead boards among hundreds are normal; many failures are an outage.
    if len(errors) > max(1, len(results) // 10):
        frame_rows.attrs["source_errors"] = errors[:20]
    # Unchanged boards return no rows, so report boards read, not jobs found.
    frame_rows.attrs["checked"] = len(results) - len(errors)
    return frame_rows
