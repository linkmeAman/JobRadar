"""Offline unit tests for ATS JSON API adapters."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import requests

from job_radar import scrape_state
from job_radar.sources import ats_apis, is_within_window

_TEST_NOW = datetime(2026, 8, 1, tzinfo=timezone.utc)


class FakeResponse:
    def __init__(self, payload=None, status_code: int = 200, headers=None):
        self._payload = payload
        self.headers = headers or {}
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
        return FakeResponse(status_code=404)


class AtsApisTests(unittest.TestCase):
    def setUp(self) -> None:
        patcher = patch.object(
            ats_apis,
            "is_within_window",
            side_effect=lambda value, days: is_within_window(
                value, days, now=_TEST_NOW
            ),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_fetch_greenhouse_parses_jobs_and_filters_dates(self) -> None:
        session = RoutingSession(
            {
                "boards-api.greenhouse.io": FakeResponse(
                    payload={
                        "jobs": [
                            {
                                "id": 101,
                                "title": "Senior Python Backend Engineer",
                                "absolute_url": "https://boards.greenhouse.io/stripe/jobs/101",
                                "first_published": "2026-07-30T10:00:00Z",
                                "location": {"name": "Remote, US"},
                                "content": "<p>FastAPI experience required.</p>",
                            },
                            {
                                "id": 102,
                                "title": "Old Engineer",
                                "absolute_url": "https://boards.greenhouse.io/stripe/jobs/102",
                                "first_published": "2026-06-01T10:00:00Z",
                                # An edit must not make an old job look new.
                                "updated_at": "2026-07-31T10:00:00Z",
                                "location": {"name": "San Francisco, CA"},
                                "content": "<p>Old job.</p>",
                            },
                        ]
                    }
                )
            }
        )

        jobs = ats_apis.fetch_greenhouse(
            "stripe", session, timeout=10, max_age_days=14
        )
        self.assertEqual(len(jobs), 1)
        row = jobs[0]
        self.assertEqual(row["title"], "Senior Python Backend Engineer")
        self.assertEqual(row["company"], "Stripe")
        self.assertTrue(row["is_remote"])
        self.assertEqual(row["remote_restriction"], "United States")
        self.assertEqual(row["site"], "ats:greenhouse")

    def test_fetch_lever_parses_postings(self) -> None:
        session = RoutingSession(
            {
                "api.lever.co": FakeResponse(
                    payload=[
                        {
                            "id": "lever-1",
                            "text": "Golang Platform Engineer",
                            "hostedUrl": "https://jobs.lever.co/postman/lever-1",
                            "createdAt": 1785090600000,
                            "workplaceType": "remote",
                            "categories": {"location": "Remote"},
                            "descriptionPlain": "Build scalable platform APIs.",
                        }
                    ]
                )
            }
        )

        jobs = ats_apis.fetch_lever(
            "postman", session, timeout=10, max_age_days=300
        )
        self.assertEqual(len(jobs), 1)
        row = jobs[0]
        self.assertEqual(row["title"], "Golang Platform Engineer")
        self.assertEqual(row["company"], "Postman")
        self.assertTrue(row["is_remote"])
        self.assertEqual(row["site"], "ats:lever")

    def test_fetch_ashby_parses_jobs(self) -> None:
        session = RoutingSession(
            {
                "api.ashbyhq.com": FakeResponse(
                    payload={
                        "jobs": [
                            {
                                "id": "ashby-1",
                                "title": "API Backend Developer",
                                "jobUrl": "https://jobs.ashbyhq.com/linear/ashby-1",
                                "publishedAt": "2026-07-28T12:00:00Z",
                                "isRemote": True,
                                "locationName": "Remote",
                                "descriptionPlain": "API development using Python and Go.",
                            }
                        ]
                    }
                )
            }
        )

        jobs = ats_apis.fetch_ashby(
            "linear", session, timeout=10, max_age_days=14
        )
        self.assertEqual(len(jobs), 1)
        row = jobs[0]
        self.assertEqual(row["title"], "API Backend Developer")
        self.assertEqual(row["company"], "Linear")
        self.assertTrue(row["is_remote"])
        self.assertEqual(row["site"], "ats:ashby")

    def test_fetch_smartrecruiters_parses_postings(self) -> None:
        session = RoutingSession(
            {
                "api.smartrecruiters.com": FakeResponse(
                    payload={
                        "content": [
                            {
                                "id": "sr-1",
                                "name": "Software Engineer",
                                "releasedDate": "2026-07-29T08:00:00Z",
                                "location": {
                                    "city": "Bengaluru",
                                    "country": "India",
                                    "remote": True,
                                },
                            }
                        ]
                    }
                )
            }
        )

        jobs = ats_apis.fetch_smartrecruiters(
            "acme", session, timeout=10, max_age_days=14
        )
        self.assertEqual(len(jobs), 1)
        row = jobs[0]
        self.assertEqual(row["title"], "Software Engineer")
        self.assertEqual(row["city"], "Bengaluru")
        self.assertEqual(row["country"], "India")
        self.assertTrue(row["is_remote"])
        self.assertEqual(row["site"], "ats:smartrecruiters")

    def test_fetch_smartrecruiters_reads_later_pages(self) -> None:
        class PagedSession:
            def get(self, url: str, **_kwargs) -> FakeResponse:
                if "offset=" in url:
                    return FakeResponse(
                        payload={
                            "offset": 1,
                            "limit": 1,
                            "totalFound": 2,
                            "content": [
                                {
                                    "id": "sr-2",
                                    "name": "Backend Engineer",
                                    "releasedDate": "2026-07-29T08:00:00Z",
                                    "location": {"city": "Pune", "country": "India"},
                                }
                            ],
                        }
                    )
                return FakeResponse(
                    payload={
                        "offset": 0,
                        "limit": 1,
                        "totalFound": 2,
                        "content": [
                            {
                                "id": "sr-1",
                                "name": "Platform Engineer",
                                "releasedDate": "2026-07-29T08:00:00Z",
                                "location": {"city": "Pune", "country": "India"},
                            }
                        ],
                    }
                )

        jobs = ats_apis.fetch_smartrecruiters(
            "acme", PagedSession(), timeout=10, max_age_days=14
        )
        self.assertEqual(
            [job["title"] for job in jobs],
            ["Platform Engineer", "Backend Engineer"],
        )

    def test_fetch_smartrecruiters_does_not_store_title_as_description(self) -> None:
        session = RoutingSession(
            {
                "api.smartrecruiters.com": FakeResponse(
                    payload={
                        "content": [
                            {
                                "id": "sr-1",
                                "name": (
                                    "Senior Python Backend Engineer for Distributed "
                                    "Payments Platform"
                                ),
                                "releasedDate": "2026-07-29T08:00:00Z",
                                "location": {"city": "Bengaluru", "country": "India"},
                            }
                        ]
                    }
                )
            }
        )

        jobs = ats_apis.fetch_smartrecruiters(
            "acme", session, timeout=10, max_age_days=14
        )
        self.assertEqual(len(jobs), 1)
        self.assertIsNone(jobs[0]["description"])

    def test_fetch_smartrecruiters_keeps_region_as_state(self) -> None:
        session = RoutingSession(
            {
                "api.smartrecruiters.com": FakeResponse(
                    payload={
                        "content": [
                            {
                                "id": "sr-1",
                                "name": "Software Engineer",
                                "releasedDate": "2026-07-29T08:00:00Z",
                                "location": {
                                    "city": "Bengaluru",
                                    "region": "Karnataka",
                                    "country": "India",
                                    "remote": False,
                                },
                            }
                        ]
                    }
                )
            }
        )

        jobs = ats_apis.fetch_smartrecruiters(
            "acme", session, timeout=10, max_age_days=14
        )
        self.assertEqual(jobs[0]["state"], "Karnataka")
        self.assertEqual(jobs[0]["location"], "Bengaluru, Karnataka, India")

    def test_fetch_smartrecruiters_sets_detail_url(self) -> None:
        session = RoutingSession(
            {
                "api.smartrecruiters.com": FakeResponse(
                    payload={
                        "content": [
                            {
                                "id": "sr-1",
                                "name": "Software Engineer",
                                "releasedDate": "2026-07-29T08:00:00Z",
                                "location": {"city": "Pune", "country": "India"},
                            },
                            {
                                "name": "Backend Engineer",
                                "releasedDate": "2026-07-29T08:00:00Z",
                                "location": {"city": "Pune", "country": "India"},
                            },
                            {
                                "id": None,
                                "name": "Platform Engineer",
                                "releasedDate": "2026-07-29T08:00:00Z",
                                "location": {"city": "Pune", "country": "India"},
                            },
                        ]
                    }
                )
            }
        )

        jobs = ats_apis.fetch_smartrecruiters(
            "acme", session, timeout=10, max_age_days=14
        )
        self.assertEqual(
            [job["detail_url"] for job in jobs],
            [
                "https://api.smartrecruiters.com/v1/companies/acme/postings/sr-1",
                None,
                None,
            ],
        )

    def test_ats_fetcher_handles_404_gracefully(self) -> None:
        session = RoutingSession({})  # returns 404 for any URL
        jobs = ats_apis.fetch_greenhouse("nonexistent", session, timeout=10)
        self.assertEqual(jobs, [])

        jobs_lever = ats_apis.fetch_lever("nonexistent", session, timeout=10)
        self.assertEqual(jobs_lever, [])

    def test_ats_fetchers_reject_unsafe_slugs(self) -> None:
        """Slugs from untrusted discovery results cannot alter request URLs."""
        session = RoutingSession({})
        for slug in ("stripe/jobs", "..%2Fv1", "a?content=false", "x y"):
            with self.assertRaises(ValueError):
                ats_apis.fetch_greenhouse(slug, session, timeout=10)
            with self.assertRaises(ValueError):
                ats_apis.fetch_lever(slug, session, timeout=10)
            with self.assertRaises(ValueError):
                ats_apis.fetch_ashby(slug, session, timeout=10)
            with self.assertRaises(ValueError):
                ats_apis.fetch_smartrecruiters(slug, session, timeout=10)

    def test_ats_fetchers_normalize_slug_case(self) -> None:
        captured: dict[str, str] = {}

        class CaptureSession(RoutingSession):
            def get(self, url: str, **kwargs):
                captured["url"] = url
                return super().get(url, **kwargs)

        ats_apis.fetch_greenhouse(
            "Stripe", CaptureSession({"boards-api.greenhouse.io": FakeResponse(payload={"jobs": []})}), timeout=10
        )
        self.assertIn("/boards/stripe/", captured["url"])

    def test_only_unread_board_versions_are_fetched_again(self) -> None:
        board = {
            "jobs": [
                {
                    "id": 7,
                    "title": title,
                    "absolute_url": f"https://example.test/{title}",
                    "first_published": "2026-07-30T10:00:00Z",
                    "location": {"name": "Bengaluru"},
                }
                for title in ("Backend Engineer", "Account Executive")
            ]
        }

        class BoardSession:
            def get(self, url: str, headers=None, **_kwargs):
                if (headers or {}).get("If-None-Match") == "v1":
                    return FakeResponse(status_code=304)
                return FakeResponse(payload=board, headers={"ETag": "v1"})

        with tempfile.TemporaryDirectory() as directory:
            boards = Path(directory) / "boards.json"
            boards.write_text('[["greenhouse", "acme", "Acme"]]', encoding="utf-8")
            with patch.object(ats_apis, "BOARDS_PATH", boards), patch.object(
                scrape_state, "DATABASE_PATH", Path(directory) / "jobs.db"
            ):
                scrape_state.set_runtime_value("other", "1")
                first = ats_apis.scrape({}, BoardSession(), 10)
                # Not committed: a crash before storage must reread the board.
                retried = ats_apis.scrape({}, BoardSession(), 10)
                ats_apis.commit_etags()
                unchanged = ats_apis.scrape({}, BoardSession(), 10)
                # A job still without a description keeps its board due.
                board_url = next(iter(ats_apis._etags))
                ats_apis.commit_etags([f"{board_url}/1"])
                self.assertEqual(ats_apis._etags, {})

        self.assertEqual(list(first["title"]), ["Backend Engineer"])
        self.assertEqual(len(retried), 1)
        self.assertTrue(unchanged.empty)
        self.assertEqual(unchanged.attrs["checked"], 1)

    def test_rate_limit_stops_the_rest_of_that_provider(self) -> None:
        response = requests.Response()
        response.status_code = 429
        session = Mock()
        session.get.return_value = response
        with tempfile.TemporaryDirectory() as directory, patch.object(
            scrape_state, "DATABASE_PATH", Path(directory) / "jobs.db"
        ), patch.object(ats_apis, "ThreadPoolExecutor") as pool:
            pool.return_value.__enter__.return_value.map = map
            boards = Path(directory) / "boards.json"
            boards.write_text(
                '[["greenhouse", "a", "A"], ["greenhouse", "b", "B"]]',
                encoding="utf-8",
            )
            with patch.object(ats_apis, "BOARDS_PATH", boards), self.assertRaises(
                RuntimeError
            ):
                ats_apis.scrape({}, session, 10)
        self.assertEqual(session.get.call_count, 1)

    def test_boards_missed_by_a_rate_limit_are_read_first_next_time(self) -> None:
        asked: list[str] = []
        limit = [2]

        class LimitedSession:
            def get(self, url: str, **_kwargs):
                asked.append(url.split("/")[-2])
                if len(asked) > limit[0]:
                    refused = requests.Response()
                    refused.status_code = 429
                    return refused
                return FakeResponse(payload={"jobs": []})

        with tempfile.TemporaryDirectory() as directory, patch.object(
            scrape_state, "DATABASE_PATH", Path(directory) / "jobs.db"
        ), patch.object(ats_apis, "ThreadPoolExecutor") as pool:
            pool.return_value.__enter__.return_value.map = map
            boards = Path(directory) / "boards.json"
            boards.write_text(
                json.dumps([["greenhouse", slug, slug] for slug in "edcba"]),
                encoding="utf-8",
            )
            with patch.object(ats_apis, "BOARDS_PATH", boards):
                scrape_state.set_runtime_value("other", "1")
                ats_apis.scrape({}, LimitedSession(), 10)
                ats_apis.commit_etags()
                self.assertEqual(asked, ["a", "b", "c"])
                asked.clear()
                limit[0] = 9
                ats_apis.scrape({}, LimitedSession(), 10)
                ats_apis.commit_etags()
                self.assertEqual(asked, ["e", "d", "c", "a", "b"])
                self.assertEqual(
                    scrape_state.get_runtime_value(ats_apis.UNREAD_KEY), "[]"
                )

    def test_shipped_board_list_is_valid(self) -> None:
        boards = json.loads(ats_apis.BOARDS_PATH.read_text(encoding="utf-8"))
        self.assertGreater(len(boards), 400)
        for provider, slug, _name in boards:
            self.assertIn(provider, ats_apis.FETCHERS)
            self.assertEqual(ats_apis.validate_slug(slug), slug)

    def test_repeated_rate_limits_read_every_board_without_starving_middle(
        self,
    ) -> None:
        read: set[str] = set()

        class LimitedSession:
            def __init__(self) -> None:
                self.count = 0

            def get(self, url: str, **_kwargs):
                slug = url.split("/")[-2]
                self.count += 1
                if self.count > 2:
                    refused = requests.Response()
                    refused.status_code = 429
                    return refused
                read.add(slug)
                return FakeResponse(payload={"jobs": []})

        with tempfile.TemporaryDirectory() as directory, patch.object(
            scrape_state, "DATABASE_PATH", Path(directory) / "jobs.db"
        ), patch.object(ats_apis, "ThreadPoolExecutor") as pool:
            pool.return_value.__enter__.return_value.map = map
            boards = Path(directory) / "boards.json"
            boards.write_text(
                json.dumps([["greenhouse", slug, slug] for slug in "fedcba"]),
                encoding="utf-8",
            )
            with patch.object(ats_apis, "BOARDS_PATH", boards):
                scrape_state.set_runtime_value("other", "1")
                for _ in range(3):
                    ats_apis.scrape({}, LimitedSession(), 10)
                    ats_apis.commit_etags()

        self.assertEqual(read, set("abcdef"))

    def test_commit_etags_clears_stored_etags_when_all_boards_are_unfinished(
        self,
    ) -> None:
        board_url = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
        with tempfile.TemporaryDirectory() as directory, patch.object(
            scrape_state, "DATABASE_PATH", Path(directory) / "jobs.db"
        ), patch.object(ats_apis, "_etags", {board_url: "v2"}):
            scrape_state.set_runtime_value(
                ats_apis.ETAG_KEY, json.dumps({board_url: "v1"})
            )
            ats_apis.commit_etags([f"{board_url}/1"])
            self.assertEqual(ats_apis._etags, {})
            self.assertEqual(scrape_state.get_runtime_value(ats_apis.ETAG_KEY), "{}")

    def test_failed_later_page_forgets_the_version_of_the_first(self) -> None:
        board = "https://api.smartrecruiters.com/v1/companies/acme/postings"
        first = FakeResponse(
            payload={"offset": 0, "limit": 1, "totalFound": 2, "content": [{"id": "1"}]},
            headers={"ETag": "v2"},
        )
        session = RoutingSession({})
        session.get = lambda url, **_: (
            FakeResponse(status_code=500) if "offset" in url else first
        )
        with patch.object(ats_apis, "_etags", {board: "v1"}):
            with self.assertRaises(RuntimeError):
                ats_apis.fetch_smartrecruiters("acme", session, timeout=10)
            self.assertEqual(ats_apis._etags, {})

    def test_unfinished_job_on_a_later_page_reads_every_page_again(self) -> None:
        board = "https://api.smartrecruiters.com/v1/companies/acme/postings"
        versions = {board: "v1", f"{board}?offset=100": "v1", f"{board}x": "v1"}
        with tempfile.TemporaryDirectory() as directory, patch.object(
            scrape_state, "DATABASE_PATH", Path(directory) / "jobs.db"
        ), patch.object(ats_apis, "_etags", versions):
            ats_apis.commit_etags([f"{board}/sr-101"])
            self.assertEqual(ats_apis._etags, {f"{board}x": "v1"})

    def test_scrape_strips_provider_and_slug_before_deduplicating(self) -> None:
        urls: list[str] = []

        class CaptureSession:
            def get(self, url: str, **_kwargs) -> FakeResponse:
                urls.append(url)
                return FakeResponse(payload={"jobs": []})

        with tempfile.TemporaryDirectory() as directory, patch.object(
            scrape_state, "DATABASE_PATH", Path(directory) / "jobs.db"
        ):
            boards = Path(directory) / "boards.json"
            boards.write_text('[["greenhouse", "acme", "Acme"]]', encoding="utf-8")
            with patch.object(ats_apis, "BOARDS_PATH", boards):
                result = ats_apis.scrape(
                    {
                        "ats_companies": [
                            {
                                "provider": " greenhouse ",
                                "slug": " acme ",
                                "name": "Acme",
                            }
                        ]
                    },
                    CaptureSession(),
                    10,
                )

        self.assertEqual(len(urls), 1)
        self.assertEqual(result.attrs["checked"], 1)

    def test_get_board_does_not_store_etag_for_unexpected_json_shape(self) -> None:
        session = RoutingSession(
            {
                "api.lever.co": FakeResponse(
                    payload={"error": "rate limit"}, headers={"ETag": "bad1"}
                ),
                "boards-api.greenhouse.io": FakeResponse(
                    payload=[1], headers={"ETag": "bad2"}
                ),
            }
        )
        with patch.object(ats_apis, "_etags", {}):
            self.assertEqual(ats_apis.fetch_lever("acme", session, timeout=10), [])
            self.assertEqual(ats_apis._etags, {})
            with self.assertRaises(AttributeError):
                ats_apis.fetch_greenhouse("acme", session, timeout=10)
            self.assertEqual(ats_apis._etags, {})
