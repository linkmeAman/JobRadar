"""ATS Company Discovery adapter using DuckDuckGo site-dork searches."""

from __future__ import annotations

import logging
import os
import re
import time
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import pandas as pd
import requests
from bs4 import BeautifulSoup

from .. import scrape_state
from . import ats_apis
from .common import SLUG_PATTERN, bounded_json, bounded_text, frame

logger = logging.getLogger(__name__)

# ATS providers and their job-board domains to dork against
ATS_DOMAINS = {
    "greenhouse": "boards.greenhouse.io",
    "lever": "jobs.lever.co",
    "ashby": "jobs.ashbyhq.com",
    "smartrecruiters": "jobs.smartrecruiters.com",
}

# DuckDuckGo HTML endpoint — no API key, no quota
_DDG_HTML_URL = "https://html.duckduckgo.com/html/"
_DDG_LITE_URL = "https://lite.duckduckgo.com/lite/"
_GOOGLE_CSE_URL = "https://www.googleapis.com/customsearch/v1"

# Polite delay between DDG requests (seconds)
_DDG_REQUEST_DELAY = 1.5


def extract_slug_from_url(url: str) -> tuple[str, str] | None:
    """Extract (provider, slug) from an ATS result URL."""
    if not url:
        return None
    try:
        parsed = urlsplit(url)
        netloc = parsed.netloc.lower()
        path_parts = [p for p in parsed.path.split("/") if p]
        if not path_parts:
            return None

        slug = path_parts[0].lower().strip()
        if not slug or not SLUG_PATTERN.fullmatch(slug):
            # Reject anything that is not a plain board identifier before it
            # can reach ATS API URL construction.
            return None

        if "greenhouse.io" in netloc:
            if slug in {"embed", "jobs", "get", "api"}:
                return None
            return ("greenhouse", slug)
        elif "lever.co" in netloc:
            if slug in {"parse", "postings"}:
                return None
            return ("lever", slug)
        elif "ashbyhq.com" in netloc:
            if slug in {"api", "posting-api"}:
                return None
            return ("ashby", slug)
        elif "smartrecruiters.com" in netloc:
            if slug in {"api", "job", "jobs"}:
                return None
            return ("smartrecruiters", slug)
    except Exception:
        return None
    return None


def extract_role_terms(config: dict[str, Any]) -> list[str]:
    """Extract unique role search terms from config."""
    terms: list[str] = []
    searches = config.get("searches") or []
    for s in searches:
        term = s.get("search_term") or s.get("google_search_term")
        if term and isinstance(term, str):
            # Strip boolean operators / filter words to get a clean role phrase
            cleaned = re.sub(
                r"\b(OR|AND|fulltime|remote)\b", "", term, flags=re.IGNORECASE
            )
            cleaned = re.sub(r"[()\"']", "", cleaned).strip()
            if cleaned:
                terms.append(cleaned)

    if not terms:
        terms = [
            "python backend engineer",
            "golang backend engineer",
            "platform engineer",
        ]

    # Deduplicate and cap at 3 to keep DDG request count reasonable
    unique_terms: list[str] = []
    for t in terms:
        normalized = " ".join(t.lower().split())
        if normalized and normalized not in unique_terms:
            unique_terms.append(normalized)
    return unique_terms[:3]


def _ddg_site_search(
    session: requests.Session,
    domain: str,
    term: str,
    timeout: int = 30,
) -> list[str]:
    """Search DuckDuckGo, falling back to Lite when HTML returns 202.

    DuckDuckGo's HTML surface can return ``202 Accepted`` for a bot-check
    response without yielding usable search results.  A 202 is therefore not
    a successful empty search: switch to the separate Lite surface and use
    that response for parsing.  If Lite also returns 202, make one bounded
    HTML GET retry.  Only a final non-200 response is raised, so a successful
    fallback is indistinguishable from a normal HTML search to the source
    runner and cannot increment its failure streak.
    """
    query = f'site:{domain} "{term}"'
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept-Language": "en-US,en;q=0.9",
    }
    try:
        resp = session.post(
            _DDG_HTML_URL,
            data={"q": query, "b": "", "kl": "us-en"},
            headers=headers,
            timeout=timeout,
        )
        endpoint = "HTML POST"
        if resp.status_code == 202:
            # The HTML endpoint increasingly responds with a bot-check page.
            # The lightweight endpoint is a separate, public HTML surface.
            resp = session.get(
                _DDG_LITE_URL,
                params={"q": query, "kl": "us-en"},
                headers=headers,
                timeout=timeout,
            )
            endpoint = "Lite GET"
            if resp.status_code == 202:
                # Lite can be challenged too.  This is intentionally one
                # retry: repeated retries would amplify rate limiting and
                # make a source failure harder to diagnose.
                resp = session.get(
                    _DDG_HTML_URL,
                    params={"q": query, "kl": "us-en"},
                    headers=headers,
                    timeout=timeout,
                )
                endpoint = "HTML GET retry"
        if resp.status_code != 200:
            raise requests.HTTPError(
                "DDG {} endpoint returned HTTP {} for query={}".format(
                    endpoint,
                    resp.status_code,
                    query,
                ),
                response=resp,
            )

        soup = BeautifulSoup(bounded_text(resp), "lxml")
        urls: list[str] = []
        for a in soup.select("a.result__a, a.result-link"):
            href = str(a.get("href") or "")
            if "uddg=" in href:
                href = unquote(parse_qs(urlsplit(href).query).get("uddg", [href])[0])
            if href.startswith("//"):
                href = f"https:{href}"
            if href.startswith("http"):
                urls.append(href)

        logger.debug(
            "DDG %s query=%r returned %d result URLs",
            endpoint,
            query,
            len(urls),
        )
        return urls
    finally:
        # Polite delay to avoid hammering DDG
        time.sleep(_DDG_REQUEST_DELAY)


def _google_cse_site_search(
    session: requests.Session,
    domain: str,
    term: str,
    timeout: int = 30,
) -> list[str]:
    """Use Google Programmable Search when its optional credentials exist."""
    key = os.environ.get("GOOGLE_CSE_KEY", "").strip()
    search_engine_id = os.environ.get("GOOGLE_CSE_ID", "").strip()
    if not key or not search_engine_id:
        return []
    # The API key travels in a header so it can never leak into request URLs,
    # exception messages, persisted run errors, or alerts.
    search_params: dict[str, str | int] = {
        "cx": search_engine_id,
        "q": f'site:{domain} "{term}"',
        "num": 10,
    }
    response = session.get(
        _GOOGLE_CSE_URL,
        params=search_params,
        headers={"X-goog-api-key": key},
        timeout=timeout,
    )
    response.raise_for_status()
    return [
        str(item["link"])
        for item in (bounded_json(response) or {}).get("items", [])
        if item.get("link")
    ]


def discover_slugs(
    session: requests.Session,
    config: dict[str, Any],
    timeout: int = 30,
) -> list[tuple[str, str]]:
    """Use CSE or HTML site searches to discover new ATS company slugs."""
    role_terms = extract_role_terms(config)
    discovered: list[tuple[str, str]] = []

    for provider, domain in ATS_DOMAINS.items():
        for term in role_terms:
            urls = _google_cse_site_search(
                session, domain, term, timeout=timeout
            )
            if not urls:
                urls = _ddg_site_search(session, domain, term, timeout=timeout)
            for url in urls:
                result = extract_slug_from_url(url)
                if not result:
                    continue
                prov, slug = result
                if not scrape_state.is_company_discovered(prov, slug):
                    scrape_state.save_discovered_company(prov, slug)
                    logger.info(
                        "Discovered new ATS company provider=%s slug=%s",
                        prov,
                        slug,
                    )
                    discovered.append((prov, slug))

    return discovered


def scrape(
    settings: dict[str, Any],
    session: requests.Session,
    timeout: int,
) -> pd.DataFrame:
    """Run DuckDuckGo dork discovery and fetch jobs from newly discovered ATS companies."""
    discovered = discover_slugs(session, settings, timeout=timeout)
    if not discovered:
        return frame([])

    max_age_days = int(settings.get("max_posting_age_days", 14))
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    successful_fetches = 0

    for provider, slug in discovered:
        fetcher = ats_apis.FETCHERS.get(provider)
        if not fetcher:
            continue
        try:
            company_jobs = fetcher(
                slug,
                session=session,
                timeout=timeout,
                max_age_days=max_age_days,
            )
            successful_fetches += 1
            rows.extend(company_jobs)
        except Exception as exc:
            message = f"{provider}/{slug}: {type(exc).__name__}: {exc}"
            errors.append(message)
            logger.warning("Discovered ATS fetch failed: %s", message)

    if errors and successful_fetches == 0:
        raise RuntimeError("; ".join(errors))
    result = frame(rows)
    if errors:
        result.attrs["source_errors"] = errors
    return result
