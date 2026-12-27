"""Offline contract tests for external source adapters and scheduling."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from job_radar import scrape_state
from job_radar.sources import (
    cutshort,
    feeds,
    hacker_news,
    hirist,
    is_within_window,
    runner,
)
from job_radar.sources.common import collect

FIXTURES = Path(__file__).parent / "fixtures"
_TEST_NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)


class FakeResponse:
    def __init__(
        self,
        *,
        text: str = "",
        payload=None,
        status_code: int = 200,
    ):
        self.text = text
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self._payload


class RoutingSession:
    def __init__(self, routes: dict[str, FakeResponse]):
        self.routes = routes

    def get(self, url: str, **_kwargs) -> FakeResponse:
        for marker, response in self.routes.items():
            if marker in url:
                return response
        raise AssertionError(f"unexpected URL: {url}")


class SourceAdapterTests(unittest.TestCase):
    def setUp(self) -> None:
        patchers = [
            patch.object(
                module,
                "is_within_window",
                side_effect=lambda value, days: is_within_window(
                    value, days, now=_TEST_NOW
                ),
            )
            for module in (cutshort, feeds, hacker_news, hirist)
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_hacker_news_maps_company_post_and_remote_restriction(self) -> None:
        session = RoutingSession(
            {
                "/item/123.json": FakeResponse(
                    payload={"id": 123, "kids": [456]}
                ),
                "/item/456.json": FakeResponse(
                    payload={
                        "id": 456,
                        "by": "founder",
                        "time": 1785090600,
                        "text": (
                            "Acme | Backend Engineer | REMOTE (US only)"
                            "<p>Python, FastAPI, AWS and Docker."
                        ),
                    }
                ),
            }
        )
        jobs = hacker_news.scrape(
            {"thread_id": 123, "max_comments": 10}, session, 20
        )
        self.assertEqual(len(jobs), 1)
        row = jobs.iloc[0]
        self.assertEqual(row["company"], "Acme")
        self.assertTrue(row["is_remote"])
        self.assertEqual(row["remote_restriction"], "United States")
        self.assertEqual(row["site"], "hn_whos_hiring")

    def test_hacker_news_skips_job_seekers_but_keeps_founders(self) -> None:
        def row(text: str):
            return hacker_news._comment_row({"id": 1, "text": text})

        self.assertIsNone(row("I'm Ada, a software engineer who works with Python"))
        self.assertIsNone(row("SEEKING WORK | Remote | Python"))
        self.assertIsNotNone(row("I'm the CTO of Acme and we are hiring backend engineers"))
        self.assertIsNotNone(row("Acme | Backend Engineer | Remote"))

    def test_hacker_news_shares_candidate_and_remote_rules_with_matcher(self) -> None:
        self.assertIsNone(hacker_news._comment_row({
            "id": 42,
            "text": "Location: Riverton Remote: Yes Willing to relocate: Yes Technologies: Go",
        }))
        cases = [
            ("ONSITE | no remote", "Remote collaboration", False, None),
            ("Not remote", "Python", False, None),
            ("ONSITE", "Remote collaboration", False, None),
            ("REMOTE (EEA)", "Python", True, "Europe"),
            ("Remote (Japan)", "Python", True, "Japan"),
            ("Remote (US)", "Python", True, "United States"),
            ("REMOTE US/CAN", "Python", True, "United States, Canada"),
            ("Remote within Europe", "Python", True, "Europe"),
            ("Switzerland, EU (Remote)", "Python", True, "Europe"),
            ("100% Remote (Global)", "Python", True, "Worldwide"),
            ("Remote (worldwide)", "Python", True, "Worldwide"),
            ("REMOTE", "Python", True, None),
            ("Remote (India)", "Python", True, "India"),
            ("Remote (Full-time)", "Python", True, None),
        ]
        for headline, body, remote, restriction in cases:
            with self.subTest(headline=headline):
                row = hacker_news._comment_row({
                    "id": 42,
                    "text": f"Orbitnest | Backend Engineer | {headline}<p>{body}",
                })
                self.assertIsNotNone(row)
                self.assertEqual(row["is_remote"], remote)
                self.assertEqual(row["remote_restriction"], restriction)

    def test_hacker_news_search_selects_exact_newest_thread(self) -> None:
        session = RoutingSession(
            {
                "hn.algolia.com": FakeResponse(
                    payload={
                        "hits": [
                            {
                                "objectID": "100",
                                "title": "Ask HN: Who is dating? (July 2026)",
                                "created_at": "2026-07-18T00:00:00Z",
                            },
                            {
                                "objectID": "200",
                                "title": "Ask HN: Who is hiring? (July 2026)",
                                "created_at": "2026-07-01T00:00:00Z",
                            },
                        ]
                    }
                ),
                "/item/200.json": FakeResponse(
                    payload={
                        "id": 200,
                        "title": "Ask HN: Who is hiring?",
                        "kids": [],
                    }
                ),
            }
        )
        thread = hacker_news._find_thread(session, 20, None)
        self.assertEqual(thread["id"], 200)

    def test_cutshort_reads_embedded_page_data(self) -> None:
        html = (FIXTURES / "cutshort_jobs.html").read_text(encoding="utf-8")
        session = RoutingSession({"cutshort.io": FakeResponse(text=html)})
        jobs = cutshort.scrape(
            {"pages": ["https://cutshort.io/jobs/api-jobs"]}, session, 20
        )
        self.assertEqual(len(jobs), 1)
        row = jobs.iloc[0]
        self.assertEqual(row["title"], "Backend Engineer")
        self.assertEqual(row["company"], "Acme")
        self.assertTrue(row["is_remote"])
        self.assertEqual(row["min_amount"], 800000)
        self.assertEqual(row["date_posted"], "2026-07-31T08:43:38.981Z")
        self.assertIn("Requires 2+ years", row["description"])
        self.assertIn("Python", row["description"])

    def test_hirist_maps_structured_category_feed(self) -> None:
        html = (FIXTURES / "hirist_category.html").read_text(encoding="utf-8")
        payload = json.loads(
            (FIXTURES / "hirist_feed.json").read_text(encoding="utf-8")
        )
        session = RoutingSession(
            {
                "www.hirist.tech": FakeResponse(text=html),
                "gladiator.hirist.tech": FakeResponse(payload=payload),
            }
        )
        page = "https://www.hirist.tech/c/backend-development-jobs"
        jobs = hirist.scrape({"categories": [{"page_url": page}]}, session, 20)
        self.assertEqual(len(jobs), 1)
        row = jobs.iloc[0]
        self.assertEqual(row["company"], "Example Labs")
        self.assertEqual(row["min_amount"], 800000)
        self.assertIn("FastAPI", row["description"])
        self.assertTrue(row["job_url"].endswith("-1657001"))

    def test_remote_feeds_keep_region_limits(self) -> None:
        session = RoutingSession(
            {
                "himalayas.app": FakeResponse(
                    payload={
                        "jobs": [
                            {
                                "title": "Backend Engineer",
                                "companyName": "Acme",
                                "applicationLink": "https://himalayas.app/a",
                                "description": "<p>Python &amp; Go</p>",
                                "locationRestrictions": ["India"],
                                "pubDate": _TEST_NOW.timestamp(),
                            }
                        ]
                    }
                ),
                "remoteok.com": FakeResponse(
                    payload=[
                        {"legal": "terms"},
                        {
                            "position": "Go Developer",
                            "company": "Beta",
                            "url": "https://remoteok.com/b",
                            "location": "Germany",
                            "date": _TEST_NOW.isoformat(),
                        },
                    ]
                ),
                "jobicy.com": FakeResponse(
                    payload={
                        "jobs": [
                            {
                                "jobTitle": "API Engineer",
                                "companyName": "Gamma",
                                "url": "https://jobicy.com/c",
                                "jobGeo": "Anywhere",
                                "pubDate": _TEST_NOW.isoformat(),
                            }
                        ]
                    }
                ),
                "weworkremotely.com": FakeResponse(
                    text=(
                        "<rss><channel><item><title>Delta: Python Developer</title>"
                        "<link>https://weworkremotely.com/d</link>"
                        "<region>Anywhere in the World</region>"
                        "<pubDate>Sat, 01 Aug 2026 00:00:00 +0000</pubDate>"
                        "</item></channel></rss>"
                    )
                ),
            }
        )
        found = {
            name: getattr(feeds, name)({}, session, 20).iloc[0]
            for name in ("himalayas", "remoteok", "jobicy", "weworkremotely")
        }
        self.assertEqual(found["himalayas"]["description"], "Python & Go")
        self.assertEqual(found["himalayas"]["remote_restriction"], "India")
        self.assertEqual(found["remoteok"]["remote_restriction"], "Germany")
        self.assertIn("nywhere", found["jobicy"]["remote_restriction"])
        self.assertEqual(found["weworkremotely"]["company"], "Delta")
        self.assertEqual(found["weworkremotely"]["title"], "Python Developer")


class SourceRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_database_path = scrape_state.DATABASE_PATH
        scrape_state.DATABASE_PATH = (
            Path(self.temporary_directory.name) / "jobs.db"
        )
        self.config = {
            "enabled": True,
            "sources": {
                "cutshort": {
                    "enabled": True,
                    "interval_hours": 6,
                }
            },
        }

    def tearDown(self) -> None:
        scrape_state.DATABASE_PATH = self.original_database_path
        self.temporary_directory.cleanup()

    def test_successful_source_is_skipped_until_interval_expires(self) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "company": "Acme",
                    "site": "cutshort",
                }
            ]
        )
        with patch.dict(
            runner.ADAPTERS, {"cutshort": lambda *_args: jobs}, clear=False
        ):
            first = runner.run_all(self.config, persist_state=True)
            second = runner.run_all(self.config, persist_state=True)

        self.assertEqual(len(first.jobs), 1)
        self.assertEqual(first.provider_status["cutshort"]["status"], "success")
        self.assertTrue(second.jobs.empty)
        self.assertEqual(
            second.provider_status["cutshort"]["status"], "scheduled_skip"
        )

    def test_forced_dry_run_does_not_create_sqlite(self) -> None:
        with patch.dict(
            runner.ADAPTERS,
            {"cutshort": lambda *_args: pd.DataFrame()},
            clear=False,
        ):
            result = runner.run_all(
                self.config, persist_state=False, force=True
            )
        self.assertEqual(
            result.provider_status["cutshort"]["status"], "success"
        )
        self.assertFalse(scrape_state.DATABASE_PATH.exists())

    def test_one_failed_page_keeps_the_others(self) -> None:
        def fetch(item: str) -> list[str]:
            if item == "bad":
                raise RuntimeError("timeout")
            return [item]

        rows, errors = collect(["a", "bad", "b"], fetch)
        self.assertEqual((rows, len(errors)), (["a", "b"], 1))
        with self.assertRaisesRegex(RuntimeError, "timeout"):
            collect(["bad"], fetch)

    def test_failed_source_is_retried_on_the_next_run(self) -> None:
        calls: list[int] = []

        def failing(*_args: object) -> pd.DataFrame:
            calls.append(1)
            raise RuntimeError("offline")

        with patch.dict(runner.ADAPTERS, {"cutshort": failing}, clear=False):
            runner.run_all(self.config, persist_state=True)
            runner.run_all(self.config, persist_state=True)
        self.assertEqual(len(calls), 2)

    def test_partial_source_failure_is_reported_without_discarding_jobs(self) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "company": "Acme",
                    "site": "cutshort",
                }
            ]
        )
        jobs.attrs["source_errors"] = ["one company failed"]
        with patch.dict(
            runner.ADAPTERS, {"cutshort": lambda *_args: jobs}, clear=False
        ):
            result = runner.run_all(self.config, persist_state=True)

        self.assertEqual(len(result.jobs), 1)
        self.assertEqual(
            result.provider_status["cutshort"]["status"], "partial_success"
        )
        self.assertIn(
            "one company failed",
            result.provider_status["cutshort"]["errors"],
        )
        self.assertFalse(result.all_providers_failed)
    def test_one_source_failure_does_not_discard_another_source(self) -> None:
        config = {
            "enabled": True,
            "sources": {
                "hn_whos_hiring": {
                    "enabled": True,
                    "interval_hours": 6,
                },
                "cutshort": {
                    "enabled": True,
                    "interval_hours": 6,
                },
            },
        }
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "company": "Acme",
                    "site": "cutshort",
                }
            ]
        )

        def fail(*_args):
            raise RuntimeError("source unavailable")

        with patch.dict(
            runner.ADAPTERS,
            {
                "hn_whos_hiring": fail,
                "cutshort": lambda *_args: jobs,
            },
            clear=False,
        ):
            result = runner.run_all(config, persist_state=True)

        self.assertEqual(len(result.jobs), 1)
        self.assertEqual(
            result.provider_status["hn_whos_hiring"]["status"],
            "failure",
        )
        self.assertEqual(
            result.provider_status["cutshort"]["status"], "success"
        )


class FreshnessFilterTests(unittest.TestCase):
    def test_is_within_window_date_filtering(self) -> None:
        from datetime import datetime, timedelta, timezone

        from job_radar.sources import is_within_window

        now = datetime(2026, 8, 1, 12, 0, 0, tzinfo=timezone.utc)

        # Recent ISO string (3 days old)
        self.assertTrue(is_within_window("2026-07-29T12:00:00Z", 14, now=now))

        # Old ISO string (20 days old)
        self.assertFalse(is_within_window("2026-07-10T12:00:00Z", 14, now=now))

        # None / missing date returns True
        self.assertTrue(is_within_window(None, 14, now=now))

        # Timestamp in seconds
        ts_recent = (now - timedelta(days=5)).timestamp()
        ts_old = (now - timedelta(days=20)).timestamp()
        self.assertTrue(is_within_window(ts_recent, 14, now=now))
        self.assertFalse(is_within_window(ts_old, 14, now=now))

        # Timestamp in milliseconds
        self.assertTrue(is_within_window(ts_recent * 1000, 14, now=now))
        self.assertFalse(is_within_window(ts_old * 1000, 14, now=now))
