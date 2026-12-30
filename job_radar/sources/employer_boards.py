"""Find public ATS boards from eligible market listings and a public directory."""

from __future__ import annotations

import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime
from itertools import batched, product, repeat
from pathlib import Path
from threading import Event
from typing import Any

import pandas as pd
import requests
from bs4 import BeautifulSoup

from .. import scrape_state, storage
from ..dedupe import normalize_company
from ..matcher import _GLOBAL_REMOTE_TERMS, _country_matches
from . import ats_apis
from .common import bounded_json, bounded_text, frame, remote_restriction, validate_slug

logger = logging.getLogger(__name__)
CHECKED_KEY = "employer_boards_checked"
DIRECTORY_KEY = "employer_boards_directory"
DIRECTORY_PATH = Path(__file__).with_name("ats_directory.json")
# An unreachable board is tried again on later runs, but not for ever.
MAX_TRIES = 3
# Slow sites must not delay the other sources of the same run.
TIME_LIMIT_SECONDS = 120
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


def _employers(checked: dict[str, int]) -> list[tuple[str, str]]:
    """Employers still to check, newest first, with their most common spelling."""
    if not scrape_state.DATABASE_PATH.exists():
        return []
    connection = storage.connect(scrape_state.DATABASE_PATH, read_only=True)
    try:
        rows = connection.execute(
            """SELECT normalized_company, MIN(first_seen_at), company
               FROM market_jobs
               WHERE country_eligible = 1 AND site NOT LIKE 'ats:%'
                 AND TRIM(COALESCE(normalized_company, '')) <> ''
                 AND TRIM(COALESCE(company, '')) <> ''
               GROUP BY normalized_company, company ORDER BY COUNT(*) DESC, company"""
        ).fetchall()
    finally:
        connection.close()
    spelling: dict[str, str] = {}
    first_seen: dict[str, str] = {}
    for name, seen, company in rows:
        if checked.get(name, 0) < MAX_TRIES:
            spelling.setdefault(name, company)
            first_seen[name] = min(seen, first_seen.get(name, seen))
    return sorted(spelling.items(), key=lambda item: first_seen[item[0]], reverse=True)


def _limited(outcome: object) -> bool:
    return getattr(getattr(outcome, "response", None), "status_code", None) == 429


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
            or any(
                term in str(row.get("remote_restriction") or location).lower()
                for term in _GLOBAL_REMOTE_TERMS
            )
        )
    )


def scrape(
    settings: dict[str, Any], session: requests.Session, timeout: int
) -> pd.DataFrame:
    """Cache verified boards; the following ATS adapter reads their jobs."""
    checked = json.loads(scrape_state.get_runtime_value(CHECKED_KEY) or "{}")
    employers = _employers(checked)[: max(1, int(settings.get("batch_size", 100)))]
    directory_size = max(0, int(settings.get("directory_batch_size", 40)))
    directory = (
        json.loads(DIRECTORY_PATH.read_text(encoding="utf-8")) if directory_size else []
    )
    today = datetime.now(UTC).date()
    progress = json.loads(scrape_state.get_runtime_value(DIRECTORY_KEY) or "null")
    if progress is None or (
        progress["position"] >= len(directory)
        and (today - date.fromisoformat(progress["started"])).days >= 30
    ):
        progress = {"position": 0, "started": today.isoformat()}
    start = progress["position"]
    pending = directory[start : start + directory_size]
    result = frame([])
    result.attrs.update(checked=max(1, len(employers)))
    if not employers and not pending:
        return result

    companies = settings.get("ats_companies", settings.get("companies", [])) or []
    known = {
        (str(provider).strip().lower(), str(slug).strip().lower())
        for provider, slug, _name in json.loads(
            ats_apis.BOARDS_PATH.read_text(encoding="utf-8")
        )
    }
    known.update(
        (str(item["provider"]).strip().lower(), str(item["slug"]).strip().lower())
        for item in [*companies, *scrape_state.get_discovered_companies()]
    )
    countries = settings.get("countries", ["india"])
    persist = settings.get("persist_state", True)
    timeout = min(timeout, 10)
    stopped = Event()
    deadline = time.monotonic() + TIME_LIMIT_SECONDS

    def expired() -> bool:
        return stopped.is_set() or time.monotonic() > deadline

    def probe(
        pair: tuple[str, str], company: str, given: bool = False
    ) -> str | bool | Exception | None:
        provider, slug = pair
        if expired():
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
            if _UNSAFE_NAME.search(name) or (
                not given and not _name_matches(company, name)
            ):
                return False
            if given and provider == "greenhouse":
                company = name.strip() or company
            if expired():
                return None
            rows = ats_apis.FETCHERS[provider](
                slug,
                session=session,
                timeout=timeout,
                # An older opening also shows that this employer hires here.
                max_age_days=36500,
                company_name=company,
            )
            suitable = any(
                _suitable(row, countries)
                or (
                    given
                    and _country_matches(str(row.get("location") or ""), countries)
                )
                for row in rows
            )
            return company if suitable else False
        except Exception as exc:
            cause = exc.__cause__ or exc
            if _limited(cause):
                stopped.set()
                return cause
            logger.warning(
                "Employer board check failed: %s/%s: %s", provider, slug, exc
            )
            return cause

    succeeded = 0
    directory_checked = 0
    errors: list[Exception] = []

    def record(outcomes: dict[tuple[str, str], str | bool | Exception | None]) -> None:
        nonlocal succeeded
        for pair, outcome in outcomes.items():
            if isinstance(outcome, Exception):
                errors.append(outcome)
            elif outcome is not None:
                succeeded += 1
                if isinstance(outcome, str) and persist:
                    scrape_state.save_discovered_company(*pair, outcome)
                    known.add(pair)

    # Probes must neither reuse nor commit versions whose jobs were never stored.
    etags = ats_apis._etags.copy()
    ats_apis._etags.clear()
    try:
        with ThreadPoolExecutor(max_workers=8) as executor:
            for group in batched(employers, 10):
                pairs: dict[tuple[str, str], str] = {}
                for name, company in group:
                    for pair in product(_BOARD_URLS, _slugs(name)):
                        if pair not in known:
                            # Two employers can share a slug; the first one keeps it.
                            pairs.setdefault(pair, company)
                outcomes = dict(zip(pairs, executor.map(probe, pairs, pairs.values())))
                record(outcomes)
                for name, company in group:
                    mine = [
                        outcomes[pair] if pairs[pair] == company else None
                        for pair in product(_BOARD_URLS, _slugs(name))
                        if pair in outcomes
                    ]
                    if None in mine or any(map(_limited, mine)):
                        continue
                    failed = any(isinstance(item, Exception) for item in mine)
                    # shortcut: a checked employer is never read again, add a date to revisit.
                    checked[name] = checked.get(name, 0) + 1 if failed else MAX_TRIES
                if expired():
                    break
            save_checked = succeeded or not errors
            answered, failed_before = succeeded, len(errors)
            for group in batched(enumerate(pending, start), 10):
                if expired():
                    break
                pairs = {
                    (provider, validate_slug(slug)): name
                    for _, (provider, slug, name) in group
                    if (provider, validate_slug(slug)) not in known
                    and not _UNSAFE_NAME.search(name)
                }
                outcomes = dict(
                    zip(pairs, executor.map(probe, pairs, pairs.values(), repeat(True)))
                )
                record(outcomes)
                directory_checked += sum(
                    outcome is not None for outcome in outcomes.values()
                )
                for index, (provider, slug, _name) in group:
                    outcome = outcomes.get((provider, validate_slug(slug)), False)
                    if outcome is None or _limited(outcome):
                        break
                    progress["position"] = index + 1
                if progress["position"] < group[-1][0] + 1:
                    break
    finally:
        ats_apis._etags.clear()
        ats_apis._etags.update(etags)

    if persist and save_checked:
        scrape_state.set_runtime_value(CHECKED_KEY, json.dumps(checked))
    # When every board failed we are probably offline: keep the place in the list,
    # except at its end, where a few dead boards would block the next round.
    if persist and progress["position"] > start and (
        succeeded > answered
        or len(errors) == failed_before
        or start + directory_size >= len(directory)
    ):
        scrape_state.set_runtime_value(DIRECTORY_KEY, json.dumps(progress))
    result.attrs["checked"] = max(1, len(employers) + directory_checked)
    if stopped.is_set():
        raise next(filter(_limited, errors))
    if errors and not succeeded:
        raise RuntimeError("Every employer board check failed") from errors[-1]
    return result
