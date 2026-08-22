"""Offline unit tests for DuckDuckGo ATS discovery adapter."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

from job_radar import scrape_state
from job_radar.sources import discovery

# Minimal DDG HTML response containing two ATS result links
_DDG_HTML_RESPONSE = """
<html><body>
<div class="result">
  <a class="result__a" href="https://boards.greenhouse.io/datadog/jobs/12345">Datadog</a>
</div>
<div class="result">
  <a class="result__a" href="https://jobs.lever.co/figma/abc-123">Figma</a>
</div>
</body></html>
"""


class FakeHTTPResponse:
    def __init__(self, text: str = "", status_code: int = 200):
        self.text = text
        self.status_code = status_code


class DiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_database_path = scrape_state.DATABASE_PATH
        scrape_state.DATABASE_PATH = (
            Path(self.temporary_directory.name) / "jobs.db"
        )

    def tearDown(self) -> None:
        scrape_state.DATABASE_PATH = self.original_database_path
        self.temporary_directory.cleanup()

    def test_extract_slug_from_url(self) -> None:
        self.assertEqual(
            discovery.extract_slug_from_url(
                "https://boards.greenhouse.io/stripe/jobs/4019284"
            ),
            ("greenhouse", "stripe"),
        )
        self.assertEqual(
            discovery.extract_slug_from_url(
                "https://jobs.lever.co/postman/848201-abc"
            ),
            ("lever", "postman"),
        )
        self.assertEqual(
            discovery.extract_slug_from_url(
                "https://jobs.ashbyhq.com/linear/91823-xyz"
            ),
            ("ashby", "linear"),
        )
        self.assertEqual(
            discovery.extract_slug_from_url(
                "https://jobs.smartrecruiters.com/Canva/123-backend-engineer"
            ),
            ("smartrecruiters", "canva"),
        )
        # Ignored paths
        self.assertIsNone(
            discovery.extract_slug_from_url(
                "https://boards.greenhouse.io/embed/job_board?for=stripe"
            )
        )

    def test_extract_role_terms(self) -> None:
        config = {
            "searches": [
                {"search_term": "Python backend engineer FastAPI"},
                {"google_search_term": "Golang backend AWS engineer jobs India remote"},
            ]
        }
        terms = discovery.extract_role_terms(config)
        self.assertIn("python backend engineer fastapi", terms)
        self.assertIn("golang backend aws engineer jobs india", terms)

    def test_extract_role_terms_fallback(self) -> None:
        """Falls back to default terms when config has no searches."""
        terms = discovery.extract_role_terms({})
        self.assertGreater(len(terms), 0)
        self.assertLessEqual(len(terms), 3)

    def test_discover_slugs_parses_ddg_html_and_caches_in_sqlite(self) -> None:
        session = MagicMock()
        session.post.return_value = FakeHTTPResponse(text=_DDG_HTML_RESPONSE)

        # Patch time.sleep so the test doesn't actually wait
        with patch("job_radar.sources.discovery.time.sleep"):
            discovered = discovery.discover_slugs(
                session, {"searches": [{"search_term": "python backend"}]}
            )

        self.assertIn(("greenhouse", "datadog"), discovered)
        self.assertIn(("lever", "figma"), discovered)

        # Verify SQLite persistence
        cached = scrape_state.get_discovered_companies()
        cached_pairs = [(c["provider"], c["slug"]) for c in cached]
        self.assertIn(("greenhouse", "datadog"), cached_pairs)
        self.assertIn(("lever", "figma"), cached_pairs)

    def test_discover_slugs_deduplicates_across_runs(self) -> None:
        """Already-discovered slugs are not returned again."""
        session = MagicMock()
        session.post.return_value = FakeHTTPResponse(text=_DDG_HTML_RESPONSE)

        with patch("job_radar.sources.discovery.time.sleep"):
            first = discovery.discover_slugs(
                session, {"searches": [{"search_term": "python backend"}]}
            )
            second = discovery.discover_slugs(
                session, {"searches": [{"search_term": "python backend"}]}
            )

        self.assertGreater(len(first), 0)
        self.assertEqual(second, [], "Already-cached slugs should not be re-discovered")

    def test_discover_slugs_propagates_ddg_rate_limit(self) -> None:
        """HTTP rate limits reach the runner so persisted cooldowns can apply."""
        session = MagicMock()
        session.post.return_value = FakeHTTPResponse(text="", status_code=429)

        with patch("job_radar.sources.discovery.time.sleep"), self.assertRaises(
            requests.HTTPError
        ):
            discovery.discover_slugs(
                session, {"searches": [{"search_term": "python backend"}]}
            )

    def test_ddg_202_falls_back_to_lite_and_unwraps_redirect(self) -> None:
        session = MagicMock()
        session.post.return_value = FakeHTTPResponse(status_code=202)
        session.get.return_value = FakeHTTPResponse(
            text=(
                '<a class="result-link" href="//duckduckgo.com/l/?uddg='
                'https%3A%2F%2Fjobs.ashbyhq.com%2Flinear%2Fabc">Linear</a>'
            )
        )

        with patch("job_radar.sources.discovery.time.sleep"):
            urls = discovery._ddg_site_search(
                session, "jobs.ashbyhq.com", "backend engineer"
            )

        self.assertEqual(urls, ["https://jobs.ashbyhq.com/linear/abc"])
