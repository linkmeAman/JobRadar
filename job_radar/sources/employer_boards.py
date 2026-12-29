"""Find employers' public ATS boards from already eligible market listings."""

from __future__ import annotations

import json
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from itertools import batched, product
from threading import Event
from typing import Any

import pandas as pd
import requests
from bs4 import BeautifulSoup

from .. import scrape_state, storage
from ..dedupe import normalize_company
from ..matcher import _country_matches
from . import ats_apis
from .common import bounded_json, bounded_text, frame, remote_restriction, validate_slug

logger = logging.getLogger(__name__)
WATERMARK_KEY = "employer_boards_watermark"
_BOARD_URLS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{}",
    "ashby": "https://jobs.ashbyhq.com/{}",
    "lever": "https://jobs.lever.co/{}",
}
_GENERIC_WORDS = set(
    "technologies technology software labs systems solutions group india global "
    "ai io hq pbc gmbh inc incorporated corporation corp company limited private "
    "pvt ltd llc".split()
)
_UNSAFE_NAME = re.compile(r"\b(sandbox|test|testing|demo|partner[\W_]+account)\b", re.I)


def _name_matches(employer: str, board_name: str) -> bool:
    if _UNSAFE_NAME.search(board_name):
        return False
    board_name = re.sub(r"\s+Jobs\s*$", "", board_name, flags=re.I)
    left, right = normalize_company(employer), normalize_company(board_name)
    if not left or not right:
        return False
    for shorter, longer in ((left, right), (right, left)):
        words = longer.split()
        while words:
            if shorter.replace(" ", "") == "".join(words):
                return True
            if words[-1] not in _GENERIC_WORDS:
                break
            words.pop()
    return False


def _employers(after: list[str], batch_size: int) -> list[tuple[str, str, str]]:
    if not scrape_state.DATABASE_PATH.exists():
        return []
    connection = storage.connect(scrape_state.DATABASE_PATH, read_only=True)
    try:
        return connection.execute(
            """
            WITH employers AS (
                SELECT normalized_company, MIN(first_seen_at) AS first_seen
                FROM market_jobs
                WHERE country_eligible = 1 AND site NOT LIKE 'ats:%'
                  AND TRIM(COALESCE(normalized_company, '')) <> ''
                GROUP BY normalized_company
            )
            SELECT first_seen, normalized_company, (
                SELECT company FROM market_jobs AS jobs
                WHERE jobs.normalized_company = employers.normalized_company
                  AND TRIM(COALESCE(company, '')) <> ''
                GROUP BY company ORDER BY COUNT(*) DESC, company LIMIT 1
            )
            FROM employers WHERE (first_seen, normalized_company) > (?, ?)
            ORDER BY first_seen, normalized_company LIMIT ?
            """,
            (*after, batch_size),
        ).fetchall()
    finally:
        connection.close()


def _slugs(normalized: str) -> list[str]:
    slugs = []
    for value in (normalized.replace(" ", ""), normalized.replace(" ", "-")):
        try:
            slugs.append(validate_slug(value))
        except ValueError:
            continue
    return list(dict.fromkeys(slugs))


def _suitable(row: dict[str, Any], countries: list[str]) -> bool:
    if not ats_apis._TECH_TITLE.search(str(row.get("title") or "")):
        return False
    location = str(row.get("location") or "")
    restriction = row.get("remote_restriction") or remote_restriction(location)
    return _country_matches(location, countries) or bool(
        row.get("is_remote")
        and (
            not restriction
            or _country_matches(str(restriction), countries)
            or str(restriction).lower() in {"worldwide", "global", "anywhere"}
        )
    )


def scrape(
    settings: dict[str, Any], session: requests.Session, timeout: int
) -> pd.DataFrame:
    """Cache verified boards; the following ATS adapter reads their jobs."""
    after = json.loads(scrape_state.get_runtime_value(WATERMARK_KEY) or '["", ""]')
    employers = _employers(after, max(1, int(settings.get("batch_size", 100))))
    result = frame([])
    result.attrs.update(checked=max(1, len(employers)))
    if not employers:
        return result

    companies = settings.get("ats_companies", settings.get("companies", [])) or []
    known = {
        (str(provider).lower(), str(slug).lower())
        for provider, slug, _name in json.loads(
            ats_apis.BOARDS_PATH.read_text(encoding="utf-8")
        )
    }
    known.update(
        (str(item["provider"]).lower(), str(item["slug"]).lower())
        for item in [*companies, *scrape_state.get_discovered_companies()]
    )
    countries = settings.get("countries", ["india"])
    persist = settings.get("persist_state", True)
    stopped = Event()

    def probe(pair: tuple[str, str], company: str) -> bool | Exception | None:
        provider, slug = pair
        if stopped.is_set():
            return None
        try:
            response = session.get(_BOARD_URLS[provider].format(slug), timeout=timeout)
            if response.status_code == 404:
                return False
            response.raise_for_status()
            if provider == "greenhouse":
                name = bounded_json(response)["name"]
            else:
                title = BeautifulSoup(bounded_text(response), "html.parser").title
                name = title.get_text(" ", strip=True) if title else ""
            if not _name_matches(company, name):
                return False
            if stopped.is_set():
                return None
            rows = ats_apis.FETCHERS[provider](
                slug,
                session=session,
                timeout=timeout,
                max_age_days=int(settings.get("max_posting_age_days", 14)),
                company_name=company,
            )
            return any(_suitable(row, countries) for row in rows)
        except Exception as exc:
            cause = exc.__cause__ or exc
            if getattr(getattr(cause, "response", None), "status_code", None) == 429:
                stopped.set()
                return cause
            logger.warning(
                "Employer board check failed: %s/%s: %s", provider, slug, exc
            )
            return exc

    completed = after
    succeeded = 0
    errors: list[Exception] = []
    # Probes must neither reuse nor commit versions whose jobs were never stored.
    etags = ats_apis._etags.copy()
    ats_apis._etags.clear()
    try:
        with ThreadPoolExecutor(max_workers=8) as executor:
            for group in batched(employers, 10):
                pairs: dict[tuple[str, str], str] = {}
                for _, normalized, company in group:
                    for pair in product(_BOARD_URLS, _slugs(normalized)):
                        if pair not in known:
                            # Two spellings can share a slug; the first seen keeps it.
                            pairs.setdefault(pair, company or normalized)
                outcomes = dict(zip(pairs, executor.map(probe, pairs, pairs.values())))
                for pair, outcome in outcomes.items():
                    if isinstance(outcome, Exception):
                        errors.append(outcome)
                    elif outcome is not None:
                        succeeded += 1
                        if outcome and persist:
                            scrape_state.save_discovered_company(*pair, pairs[pair])
                            known.add(pair)
                if stopped.is_set():
                    break
                # shortcut: employers are checked once, revisit only with a retry policy.
                completed = list(group[-1][:2])
    finally:
        ats_apis._etags.clear()
        ats_apis._etags.update(etags)

    if persist and completed != after and (succeeded or not errors):
        scrape_state.set_runtime_value(WATERMARK_KEY, json.dumps(completed))
    if stopped.is_set():
        raise next(
            exc
            for exc in errors
            if getattr(getattr(exc, "response", None), "status_code", None) == 429
        )
    if errors and not succeeded:
        raise RuntimeError("Every employer board check failed") from errors[-1]
    return result
