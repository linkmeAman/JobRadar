"""Tests for per-site scraping isolation."""

from __future__ import annotations

import logging
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from bs4 import BeautifulSoup
from jobspy.linkedin import LinkedIn

from job_radar import matcher, scrape_state, scraper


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

    def _page(self, start: int, count: int, **extra) -> pd.DataFrame:
        return pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "job_url": f"https://www.linkedin.com/jobs/view/{number}",
                    "is_remote": False,
                    **extra,
                }
                for number in range(start, start + count)
            ]
        )

    def _linkedin_run(self, available: int, wanted: int, **search):
        calls: list[tuple[int, int]] = []

        def fake_scrape_jobs(**params):
            start, size = params["offset"], params["results_wanted"]
            calls.append((start, size))
            return self._page(start, max(0, min(size, available - start)))

        configured = {
            **self.searches[0], "site_name": ["linkedin"],
            "results_wanted": wanted, "hours_old": 4, **search,
        }
        with patch("job_radar.scraper.scrape_jobs", side_effect=fake_scrape_jobs), patch(
            "job_radar.scraper.time.sleep"
        ) as sleep:
            outcome = scraper.run_all([configured], return_report=True)
        self.assertEqual(sleep.call_count, max(0, len(calls) - 1))
        return calls, outcome

    def test_linkedin_reads_every_offset_up_to_the_same_total(self) -> None:
        for wanted, expected in (
            (30, [(0, 20), (20, 10)]),
            (50, [(0, 20), (20, 20), (40, 10)]),
            (20, [(0, 20)]),
        ):
            with self.subTest(wanted=wanted):
                calls, outcome = self._linkedin_run(100, wanted)
                self.assertEqual(calls, expected)
                self.assertEqual(
                    [int(url.rsplit("/", 1)[1]) for url in outcome.jobs["job_url"]],
                    list(range(wanted)),
                )

    def test_linkedin_stops_at_an_empty_or_short_slice(self) -> None:
        for available, expected in ((0, 1), (7, 1), (20, 2), (25, 2)):
            with self.subTest(available=available):
                calls, outcome = self._linkedin_run(available, 50)
                self.assertEqual(len(calls), expected)
                self.assertEqual(len(outcome.jobs), available)
                self.assertEqual(outcome.completed_searches, [("linkedin", "first")])

    def test_linkedin_refusal_keeps_partial_results(self) -> None:
        def logged(**_params):
            logging.getLogger("JobSpy:LinkedIn").error("429 Response - Blocked")
            return pd.DataFrame()

        def raised(**_params):
            raise RuntimeError("unreadable card")

        for refuse, searched_again in ((logged, False), (raised, True)):
            with self.subTest(refuse=refuse.__name__):
                calls: list[int] = []

                def fake_scrape_jobs(**params):
                    calls.append(params["offset"])
                    if params["offset"]:
                        return refuse(**params)
                    return self._page(0, params["results_wanted"])

                searches = [
                    dict(search, site_name=["linkedin"], results_wanted=50)
                    for search in self.searches
                ]
                with patch(
                    "job_radar.scraper.scrape_jobs", side_effect=fake_scrape_jobs
                ), patch("job_radar.scraper.time.sleep"):
                    outcome = scraper.run_all(
                        searches, return_report=True, persist_state=False
                    )
                self.assertEqual(calls, [0, 20, 0, 20] if searched_again else [0, 20])
                self.assertEqual(len(outcome.jobs), 40 if searched_again else 20)
                # Not checkpointed, so the next run looks back as far again.
                self.assertEqual(outcome.completed_searches, [])

    def test_refusal_after_the_first_slice_starts_the_cooldown(self) -> None:
        def fake_scrape_jobs(**params):
            if params["offset"]:
                logging.getLogger("JobSpy:LinkedIn").error("429 Response - Blocked")
                return pd.DataFrame()
            return self._page(0, params["results_wanted"])

        search = dict(self.searches[0], site_name=["linkedin"], results_wanted=50)
        with patch(
            "job_radar.scraper.scrape_jobs", side_effect=fake_scrape_jobs
        ), patch("job_radar.scraper.time.sleep"), patch.object(
            scraper.scrape_state, "record_blocked"
        ) as blocked, patch.object(
            scraper.scrape_state, "record_success"
        ) as success, patch.object(
            scraper.scrape_state, "blocked_until", return_value=None
        ):
            outcome = scraper.run_all([search], return_report=True, persist_state=True)
        self.assertEqual(len(outcome.jobs), 20)
        blocked.assert_called_once()
        success.assert_not_called()

    def test_reaching_the_catch_up_cap_is_logged(self) -> None:
        with self.assertLogs("job_radar.scraper", "WARNING") as logs:
            self._linkedin_run(100, 20, hours_old=72)
        self.assertIn("catch_up_cap=reached", logs.output[0])
        with self.assertNoLogs("job_radar.scraper", "WARNING"):
            self._linkedin_run(49, 20, hours_old=72)
            self._linkedin_run(100, 20)

    def test_remote_search_marks_its_jobs_remote(self) -> None:
        search = dict(self.searches[0], site_name=["linkedin"])
        nearby = dict(search, name="market")
        del nearby["is_remote"]
        jobs = pd.concat(
            [
                self._page(1, 1, location="Pune, Maharashtra, India"),
                self._page(2, 1, location="Austin, TX, United States"),
            ]
        )
        with patch("job_radar.scraper.scrape_jobs", return_value=jobs):
            both = scraper.run_all([search, nearby])
            plain = scraper.run_all([nearby])
        # The same posting stays remote when a search without the filter finds it too.
        self.assertEqual(both["is_remote"].map(bool).tolist(), [True] * 4)
        self.assertEqual(plain["is_remote"].map(bool).tolist(), [False] * 2)
        evaluated = matcher.evaluate_jobs(
            both.iloc[:2], {"skills": ["python"]}, 1,
            allowed_countries=["India"], allow_global_remote=True, allow_relocation=True,
        )
        self.assertEqual(evaluated["country_eligible"].map(bool).tolist(), [True, False])
        self.assertIn("Austin", evaluated.loc[1, "exclusion_reason"])

    def test_scheduled_skip_does_not_count_as_provider_failure(self) -> None:
        outcome = scraper.ScrapeOutcome(
            pd.DataFrame(),
            {"cutshort": {"status": "scheduled_skip"}},
        )
        self.assertFalse(outcome.all_providers_failed)

    def test_linkedin_location_keeps_country_only_and_region_cards(self) -> None:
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
            location = LinkedIn()._get_location(soup)
            self.assertEqual(location.city, city)
