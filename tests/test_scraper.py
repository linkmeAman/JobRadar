"""Tests for per-site scraping isolation."""

from __future__ import annotations

import logging
import sys
import tempfile
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from bs4 import BeautifulSoup

jobspy_stub = types.ModuleType("jobspy")
jobspy_stub.scrape_jobs = lambda **_params: pd.DataFrame()
jobspy_linkedin_stub = types.ModuleType("jobspy.linkedin")
class _LinkedInStub:
    def _get_location(self, metadata_card):
        return None
jobspy_linkedin_stub.LinkedIn = _LinkedInStub
jobspy_model_stub = types.ModuleType("jobspy.model")
class _Location:
    def __init__(self, city=None, state=None, country=None):
        self.city = city
        self.state = state
        self.country = country
jobspy_model_stub.Location = _Location
sys.modules.setdefault("jobspy", jobspy_stub)
sys.modules.setdefault("jobspy.linkedin", jobspy_linkedin_stub)
sys.modules.setdefault("jobspy.model", jobspy_model_stub)

from job_radar import scrape_state, scraper


class ScraperTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_database_path = scrape_state.DATABASE_PATH
        scrape_state.DATABASE_PATH = (
            Path(self.temporary_directory.name) / "jobs.db"
        )
        self.searches = [
            {
                "name": "first",
                "site_name": ["linkedin", "google"],
                "search_term": "backend engineer",
                "google_search_term": "backend engineer jobs India remote",
                "location": "India",
                "is_remote": True,
                "job_type": "fulltime",
                "hours_old": 24,
                "results_wanted": 10,
            },
            {
                "name": "second",
                "site_name": ["linkedin", "google"],
                "search_term": "python backend",
                "google_search_term": "python backend jobs India remote",
                "location": "India",
                "is_remote": True,
                "job_type": "fulltime",
                "hours_old": 24,
                "results_wanted": 10,
            },
        ]

    def tearDown(self) -> None:
        scrape_state.DATABASE_PATH = self.original_database_path
        self.temporary_directory.cleanup()

    def test_rate_limited_site_does_not_discard_other_site(self) -> None:
        calls: list[str] = []

        def fake_scrape_jobs(**params):
            site = params["site_name"][0]
            calls.append(site)
            if site == "linkedin":
                raise RuntimeError("HTTP 429 Too Many Requests")
            return pd.DataFrame(
                [{"title": "Backend Engineer", "company": "Acme", "site": site}]
            )

        with patch("job_radar.scraper.scrape_jobs", side_effect=fake_scrape_jobs):
            jobs = scraper.run_all(self.searches)

        self.assertEqual(len(jobs), 2)
        self.assertEqual(set(jobs["site"]), {"google"})
        self.assertEqual(calls.count("linkedin"), 1)
        self.assertEqual(calls.count("google"), 2)

    def test_indeed_validation_still_requires_country(self) -> None:
        search = {
            "site_name": ["indeed"],
            "search_term": "backend",
            "is_remote": True,
            "job_type": "fulltime",
        }
        with self.assertRaisesRegex(ValueError, "country_indeed"):
            scraper._validate_search(search)

    def test_persisted_cooldown_skips_provider_on_next_run(self) -> None:
        calls: list[str] = []

        def fake_scrape_jobs(**params):
            site = params["site_name"][0]
            calls.append(site)
            if site == "linkedin":
                raise RuntimeError("HTTP 429 Too Many Requests")
            return pd.DataFrame()

        with patch("job_radar.scraper.scrape_jobs", side_effect=fake_scrape_jobs):
            scraper.run_all(self.searches[:1])
            scraper.run_all(self.searches[:1])

        self.assertEqual(calls.count("linkedin"), 1)
        self.assertEqual(calls.count("google"), 2)

    def test_recaptcha_challenge_stops_later_provider_searches(self) -> None:
        calls: list[str] = []

        def fake_scrape_jobs(**params):
            site = params["site_name"][0]
            calls.append(site)
            if site == "linkedin":
                raise RuntimeError(
                    "Naukri API response status code 406 - recaptcha required"
                )
            return pd.DataFrame()

        with patch("job_radar.scraper.scrape_jobs", side_effect=fake_scrape_jobs):
            outcome = scraper.run_all(self.searches, return_report=True)

        self.assertEqual(calls.count("linkedin"), 1)
        self.assertEqual(
            outcome.provider_status["linkedin"]["status"],
            "blocked_challenge",
        )

    def test_dry_run_returns_report_without_writing_state(self) -> None:
        with patch("job_radar.scraper.scrape_jobs", return_value=pd.DataFrame()):
            outcome = scraper.run_all(
                self.searches[:1],
                persist_state=False,
                return_report=True,
            )
        self.assertIsInstance(outcome, scraper.ScrapeOutcome)
        self.assertEqual(outcome.provider_status["google"]["status"], "success")
        self.assertFalse(scrape_state.DATABASE_PATH.exists())

    def test_every_run_reads_the_newest_page(self) -> None:
        calls: list[dict] = []

        def fake_scrape_jobs(**params):
            calls.append(params)
            return pd.DataFrame(
                [{"title": "Backend Engineer", "company": "Acme", "date_posted": None}]
            )

        search = [dict(self.searches[0], site_name=["linkedin"], hours_old=72)]
        with patch("job_radar.scraper.scrape_jobs", side_effect=fake_scrape_jobs):
            scraper.run_all(search)
            # Nothing was stored yet, so the next run must look back as far.
            first = scraper.run_all(search, return_report=True)
            for site, name in first.completed_searches:
                scrape_state.record_search_success(site, name)
            jobs = scraper.run_all(search)

        self.assertEqual([call.get("offset", 0) for call in calls], [0, 0, 0])
        self.assertEqual([call["hours_old"] for call in calls], [72, 72, 2])
        # LinkedIn's newest cards have no date; the window bounds their age.
        age = datetime.now(timezone.utc) - pd.to_datetime(jobs.iloc[0]["date_posted"])
        self.assertAlmostEqual(age.total_seconds() / 3600, 2, delta=0.1)

    def test_logged_block_is_not_reported_as_an_empty_success(self) -> None:
        def blocked(**_params):
            logging.getLogger("JobSpy:LinkedIn").error("429 Response - Blocked")
            return pd.DataFrame()

        search = [dict(self.searches[0], site_name=["linkedin"])]
        with patch("job_radar.scraper.scrape_jobs", side_effect=blocked):
            outcome = scraper.run_all(search, return_report=True)
        self.assertEqual(
            outcome.provider_status["linkedin"]["status"], "blocked_429"
        )
        self.assertIsNotNone(scrape_state.blocked_until("linkedin"))

    def test_scheduled_skip_does_not_count_as_provider_failure(self) -> None:
        outcome = scraper.ScrapeOutcome(
            pd.DataFrame(),
            {"cutshort": {"status": "scheduled_skip"}},
        )
        self.assertFalse(outcome.all_providers_failed)

    def test_linkedin_location_keeps_country_only_and_region_cards(self) -> None:
        def original(_self, metadata_card):
            text = metadata_card.find(
                "span", class_="job-search-card__location"
            ).get_text(strip=True)
            parts = [part.strip() for part in text.split(", ")]
            if len(parts) == 3:
                return scraper.Location(city=parts[0], state=parts[1], country=parts[2])
            if len(parts) == 2:
                return scraper.Location(city=parts[0], state=parts[1])
            return None

        cards = {
            "United States": "United States",
            "India": "India",
            "Greater Boston": "Greater Boston",
            "Pune, Maharashtra, India": "Pune",
        }
        for text, city in cards.items():
            soup = BeautifulSoup(
                f'<div><span class="job-search-card__location">{text}</span></div>',
                "html.parser",
            )
            with patch("job_radar.scraper._ORIGINAL_LINKEDIN_GET_LOCATION", original):
                location = scraper._linkedin_location(object(), soup)
            self.assertEqual(location.city, city)
