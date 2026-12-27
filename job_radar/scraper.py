"""Run each configured JobSpy search and merge the results."""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import pandas as pd
from jobspy import scrape_jobs
from jobspy.linkedin import LinkedIn
from jobspy.model import Location

from . import scrape_state

logger = logging.getLogger(__name__)

_CONFIG_ONLY_KEYS = {"name", "always_run"}
_LINKEDIN_SLICE = 20
_ORIGINAL_LINKEDIN_GET_LOCATION = LinkedIn._get_location


def _linkedin_location(self: Any, metadata_card: Any) -> Location | None:
    original = _ORIGINAL_LINKEDIN_GET_LOCATION(self, metadata_card)
    node = metadata_card.find(
        "span", class_="job-search-card__location"
    ) if metadata_card else None
    text = node.get_text(strip=True) if node else ""
    if text:
        parts = [part.strip() for part in text.split(", ")]
        # JobSpy only parses "City, State" or "City, State, Country".
        if len(parts) == 1 or len(parts) > 3:
            return Location(city=text)
    return original


LinkedIn._get_location = _linkedin_location


@dataclass
class ScrapeOutcome:
    """Merged jobs plus provider-level status for run monitoring."""

    jobs: pd.DataFrame
    provider_status: dict[str, dict[str, Any]] = field(default_factory=dict)
    # (site, search) pairs to checkpoint once their jobs are stored.
    completed_searches: list[tuple[str, str]] = field(default_factory=list)

    @property
    def all_providers_failed(self) -> bool:
        attempted = [
            state
            for state in self.provider_status.values()
            if state.get("status") != "scheduled_skip"
        ]
        return bool(attempted) and all(
            state.get("status") not in {"success", "partial_success"}
            for state in attempted
        )


_JOBSPY_LOGGERS = {"linkedin": "LinkedIn", "indeed": "Indeed", "naukri": "Naukri"}


@contextmanager
def _provider_errors(site: str) -> Iterator[list[str]]:
    """Collect errors JobSpy only logs, so a block is not read as "no jobs"."""
    errors: list[str] = []
    handler = logging.Handler(logging.ERROR)
    handler.emit = lambda record: errors.append(record.getMessage())  # type: ignore[method-assign]
    logger = logging.getLogger(f"JobSpy:{_JOBSPY_LOGGERS.get(site, site)}")
    logger.addHandler(handler)
    try:
        yield errors
    finally:
        logger.removeHandler(handler)


def _linkedin_slices(params: Mapping[str, Any], errors: list[str]) -> pd.DataFrame:
    """Read LinkedIn results without gaps, keeping what arrived before a refusal.

    JobSpy adds the running total to its offset, so one call for 30 results reads
    0, 10 and 30. The first two pages of a call are always contiguous.
    """
    wanted = int(params.get("results_wanted", 15) or 15)
    frames: list[pd.DataFrame] = []
    for offset in range(0, wanted, _LINKEDIN_SLICE):
        size = min(_LINKEDIN_SLICE, wanted - offset)
        if frames:
            time.sleep(random.uniform(3, 7))  # JobSpy waits as long between pages.
        try:
            jobs = scrape_jobs(**{**params, "offset": offset, "results_wanted": size})
        except Exception as exc:
            if not frames:
                raise
            errors.append(str(exc))
            break
        if jobs is None or jobs.empty:
            break
        frames.append(jobs)
        if errors or len(jobs) < size:
            break
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def _bound_posting_age(jobs: pd.DataFrame, window_hours: int) -> pd.DataFrame:
    """Use the search window as the oldest possible posting time.

    JobSpy drops the date of LinkedIn's newest cards and otherwise returns a
    bare day, which made the freshest jobs look undated or a day old.
    """
    oldest = datetime.now(timezone.utc) - timedelta(hours=window_hours)
    dates = jobs["date_posted"] if "date_posted" in jobs else [None] * len(jobs)
    parsed = pd.to_datetime(pd.Series(list(dates)), utc=True, errors="coerce")
    jobs["date_posted"] = [
        oldest.isoformat() if pd.isna(value) or value < oldest else value.isoformat()
        for value in parsed
    ]
    return jobs


def _validate_search(search: Mapping[str, Any]) -> None:
    """Check the JobSpy constraints that are easy to violate in YAML."""
    configured_sites = search.get("site_name", [])
    if isinstance(configured_sites, str):
        configured_sites = [configured_sites]
    site_names = {str(site).lower() for site in configured_sites}

    if "indeed" not in site_names:
        return

    if not search.get("country_indeed"):
        raise ValueError("Indeed searches require country_indeed")

    if (
        "hours_old" in search
        and search.get("job_type")
        and search.get("is_remote")
    ):
        raise ValueError(
            "Indeed cannot combine hours_old with job_type and is_remote"
        )


def run_all(
    searches: Sequence[Mapping[str, Any]],
    cooldown_minutes: int = 120,
    max_cooldown_minutes: int = 720,
    *,
    empty_run_circuit_breaker: int = 6,
    max_posting_age_days: int = 14,
    persist_state: bool = True,
    return_report: bool = False,
) -> pd.DataFrame | ScrapeOutcome:
    """Scrape every configured search, retaining results from successful runs.

    Each configured site is called separately. Once a site returns 429 it is
    skipped for the rest of the run, while all other sites continue normally.
    """
    results: list[pd.DataFrame] = []
    blocked_sites: set[str] = set()
    provider_status: dict[str, dict[str, Any]] = {}
    completed_searches: list[tuple[str, str]] = []

    def state_for(site: str) -> dict[str, Any]:
        return provider_status.setdefault(
            site,
            {
                "status": "pending",
                "results": 0,
                "searches": {},
                "errors": [],
            },
        )

    for search in searches:
        name = str(search.get("name", "unnamed"))
        configured_sites = search.get("site_name", [])
        if isinstance(configured_sites, str):
            configured_sites = [configured_sites]

        for configured_site in configured_sites:
            site = str(configured_site).lower()
            if site in blocked_sites:
                print(f"search={name} site={site} skipped=blocked")
                state = state_for(site)
                state["searches"][name] = {
                    "status": "skipped_blocked",
                    "results": 0,
                }
                continue
            cooldown_end = scrape_state.blocked_until(
                site, read_only=not persist_state
            )
            if cooldown_end is not None:
                print(
                    f"search={name} site={site} skipped=cooldown "
                    f"until={cooldown_end.isoformat()}"
                )
                state = state_for(site)
                state["status"] = "cooldown"
                state["cooldown_until"] = cooldown_end.isoformat()
                state["searches"][name] = {
                    "status": "cooldown",
                    "results": 0,
                    "cooldown_until": cooldown_end.isoformat(),
                }
                continue

            site_search = dict(search)
            site_search["site_name"] = [site]
            if "hours_old" not in site_search:
                if not (
                    site == "indeed"
                    and site_search.get("job_type")
                    and site_search.get("is_remote")
                ):
                    site_search["hours_old"] = max_posting_age_days * 24
            # Always read the newest page, looking back only as far as needed.
            window_hours = None
            if "hours_old" in site_search:
                window_hours = scrape_state.search_window_hours(
                    site,
                    name,
                    int(site_search["hours_old"]),
                )
                site_search["hours_old"] = window_hours
                if window_hours > 6:
                    # Catch up after the Mac slept.
                    site_search["results_wanted"] = max(
                        int(site_search.get("results_wanted", 15) or 15), 50
                    )

            try:
                _validate_search(site_search)
                params = {
                    key: value
                    for key, value in site_search.items()
                    if key not in _CONFIG_ONLY_KEYS
                }
                with _provider_errors(site) as provider_errors:
                    jobs = (
                        _linkedin_slices(params, provider_errors)
                        if site == "linkedin"
                        else scrape_jobs(**params)
                    )
                if provider_errors and (jobs is None or jobs.empty):
                    raise RuntimeError(provider_errors[-1])
                if not provider_errors:
                    completed_searches.append((site, name))
                elif "429" in provider_errors[-1]:
                    blocked_sites.add(site)

                if jobs is None or jobs.empty:
                    cooldown_end = None
                    if persist_state:
                        cooldown_end = scrape_state.record_success(
                            site,
                            0,
                            base_cooldown_minutes=cooldown_minutes,
                            max_cooldown_minutes=max_cooldown_minutes,
                            empty_run_circuit_breaker=empty_run_circuit_breaker,
                        )
                    if cooldown_end is not None:
                        blocked_sites.add(site)
                    state = state_for(site)
                    current_st = "blocked_empty" if cooldown_end else "success"
                    state["status"] = current_st
                    state["searches"][name] = {
                        "status": current_st,
                        "results": 0,
                    }
                    print(f"search={name} site={site} scraped=0")
                    continue

                jobs = jobs.copy()
                if "site" not in jobs.columns:
                    jobs["site"] = site
                else:
                    jobs["site"] = jobs["site"].fillna(site)
                jobs["_search_name"] = name
                if site == "linkedin" and site_search.get("is_remote"):
                    # JobSpy only says remote when the card's words do.
                    jobs["is_remote"] = True
                if (window_hours or 0) > 6 and len(jobs) >= site_search["results_wanted"]:
                    logger.warning(
                        "catch_up_cap=reached search=%s site=%s results=%d window_hours=%d",
                        name, site, len(jobs), window_hours,
                    )
                if window_hours is not None and window_hours <= 24:
                    jobs = _bound_posting_age(jobs, window_hours)

                results.append(jobs)
                if persist_state and site in blocked_sites:
                    # Refused partway: keep the jobs, but do not ask again too soon.
                    scrape_state.record_blocked(
                        site,
                        base_cooldown_minutes=cooldown_minutes,
                        max_cooldown_minutes=max_cooldown_minutes,
                    )
                elif persist_state:
                    scrape_state.record_success(
                        site,
                        len(jobs),
                        base_cooldown_minutes=cooldown_minutes,
                        max_cooldown_minutes=max_cooldown_minutes,
                        empty_run_circuit_breaker=empty_run_circuit_breaker,
                    )
                state = state_for(site)
                state["status"] = "success"
                state["results"] = int(state["results"]) + len(jobs)
                state["searches"][name] = {
                    "status": "success",
                    "results": len(jobs),
                }
                print(f"search={name} site={site} scraped={len(jobs)}")
            except Exception as exc:  # One provider must not stop other providers.
                message = str(exc)
                normalized_message = message.lower()
                blocked_reason = (
                    "blocked_429"
                    if "429" in message
                    else "blocked_challenge"
                    if "recaptcha" in normalized_message
                    or "captcha required" in normalized_message
                    or "status code 406" in normalized_message
                    else None
                )
                if blocked_reason:
                    blocked_sites.add(site)
                    cooldown_end = None
                    if persist_state:
                        cooldown_end = scrape_state.record_blocked(
                            site,
                            base_cooldown_minutes=cooldown_minutes,
                            max_cooldown_minutes=max_cooldown_minutes,
                        )
                    state = state_for(site)
                    if state["status"] != "success":
                        state["status"] = blocked_reason
                    state["cooldown_until"] = (
                        cooldown_end.isoformat() if cooldown_end else None
                    )
                    state["errors"].append(message[:200])
                    state["searches"][name] = {
                        "status": blocked_reason,
                        "results": 0,
                        "cooldown_until": state["cooldown_until"],
                        "error": message[:200],
                    }
                    print(
                        f"search={name} site={site} blocked={blocked_reason}; "
                        + (
                            f"cooldown_until={cooldown_end.isoformat()}"
                            if cooldown_end
                            else "dry_run=no_cooldown_written"
                        )
                    )
                else:
                    if persist_state:
                        scrape_state.record_failure(
                            site, f"{type(exc).__name__}: {message}"
                        )
                    state = state_for(site)
                    error = f"{type(exc).__name__}: {message}"[:200]
                    if state["status"] != "success":
                        state["status"] = "failure"
                    state["errors"].append(error)
                    state["searches"][name] = {
                        "status": "failure",
                        "results": 0,
                        "error": error,
                    }
                    print(
                        f"search={name} site={site} "
                        f"failed={type(exc).__name__}: {message}"
                    )

    jobs = pd.concat(results, ignore_index=True) if results else pd.DataFrame()
    if {"job_url", "is_remote"} <= set(jobs.columns):
        # A search without the remote filter must not undo what the other one knows.
        remote = jobs["site"].eq("linkedin") & jobs["is_remote"].eq(True)
        urls = jobs.loc[remote, "job_url"].dropna()
        jobs.loc[jobs["job_url"].isin(urls), "is_remote"] = True
    outcome = ScrapeOutcome(jobs, provider_status, completed_searches)
    return outcome if return_report else jobs
