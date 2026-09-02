"""Offline unit tests for DuckDuckGo ATS discovery adapter."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import requests

from job_radar import scrape_state
from job_radar.sources import discovery
from job_radar.sources.common import MAX_RESPONSE_BYTES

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
    def __init__(
        self,
        text: str = "",
        status_code: int = 200,
        json_payload: Any | None = None,
        headers: dict[str, str] | None = None,
    ):
        self.text = text
        self.status_code = status_code
        self._json_payload = json_payload
        self.headers = headers or {}

    def json(self) -> Any:
        return self._json_payload

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"HTTP {self.status_code}")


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
        session.get.assert_called_once()
        self.assertEqual(
            session.get.call_args.args[0], discovery._DDG_LITE_URL
        )

    def test_ddg_202_lite_success_is_not_a_provider_failure(self) -> None:
        """A 202 HTML response followed by Lite 200 returns normally."""
        session = MagicMock()
        session.post.return_value = FakeHTTPResponse(status_code=202)
        session.get.return_value = FakeHTTPResponse(
            text=(
                '<a class="result-link" href="'
                "https://boards.greenhouse.io/acme/jobs/123"
                '">Acme</a>'
            )
        )

        with patch("job_radar.sources.discovery.time.sleep"):
            urls = discovery._ddg_site_search(
                session, "boards.greenhouse.io", "backend engineer"
            )

        self.assertEqual(urls, ["https://boards.greenhouse.io/acme/jobs/123"])
        self.assertEqual(session.post.call_count, 1)
        self.assertEqual(session.get.call_count, 1)

    def test_ddg_202_lite_failure_is_propagated(self) -> None:
        """A failed fallback remains a source error with Lite's status."""
        session = MagicMock()
        session.post.return_value = FakeHTTPResponse(status_code=202)
        lite_response = FakeHTTPResponse(text="blocked", status_code=503)
        session.get.return_value = lite_response

        with patch("job_radar.sources.discovery.time.sleep"), self.assertRaises(
            requests.HTTPError
        ) as context:
            discovery._ddg_site_search(
                session, "boards.greenhouse.io", "backend engineer"
            )

        error = context.exception
        self.assertIs(error.response, lite_response)
        self.assertIn("Lite GET endpoint returned HTTP 503", str(error))
        session.get.assert_called_once()

    def test_ddg_202_lite_202_retries_html_get_once(self) -> None:
        """A Lite challenge gets one bounded HTML GET recovery attempt."""
        session = MagicMock()
        session.post.return_value = FakeHTTPResponse(status_code=202)
        session.get.side_effect = [
            FakeHTTPResponse(status_code=202),
            FakeHTTPResponse(
                text=(
                    '<a class="result__a" href="'
                    "https://jobs.lever.co/acme/abc"
                    '">Acme</a>'
                )
            ),
        ]

        with patch("job_radar.sources.discovery.time.sleep"):
            urls = discovery._ddg_site_search(
                session, "jobs.lever.co", "backend engineer"
            )

        self.assertEqual(urls, ["https://jobs.lever.co/acme/abc"])
        self.assertEqual(session.get.call_count, 2)
        self.assertEqual(
            session.get.call_args_list[0].args[0], discovery._DDG_LITE_URL
        )
        self.assertEqual(
            session.get.call_args_list[1].args[0], discovery._DDG_HTML_URL
        )

    def test_ddg_202_lite_202_retry_failure_is_propagated(self) -> None:
        """A failed bounded retry remains a source error."""
        session = MagicMock()
        session.post.return_value = FakeHTTPResponse(status_code=202)
        retry_response = FakeHTTPResponse(text="blocked", status_code=503)
        session.get.side_effect = [
            FakeHTTPResponse(status_code=202),
            retry_response,
        ]

        with patch("job_radar.sources.discovery.time.sleep"), self.assertRaises(
            requests.HTTPError
        ) as context:
            discovery._ddg_site_search(
                session, "jobs.lever.co", "backend engineer"
            )

        error = context.exception
        self.assertIs(error.response, retry_response)
        self.assertIn("HTML GET retry endpoint returned HTTP 503", str(error))
        self.assertEqual(session.get.call_count, 2)

    def test_extract_slug_rejects_unsafe_identifiers(self) -> None:
        """Encoded traversal, query injection, and odd slugs are discarded."""
        for url in (
            "https://boards.greenhouse.io/stripe%2F..%2Fv1/jobs/1",
            "https://boards.greenhouse.io/a=b/c",
            "https://jobs.lever.co/has%20space/jobs/1",
            "https://jobs.lever.co/x*y/jobs/1",
        ):
            self.assertIsNone(discovery.extract_slug_from_url(url))

    def test_google_cse_uses_header_not_url_for_api_key(self) -> None:
        """The CSE key must never appear in the request URL or its params."""
        session = MagicMock()
        session.get.return_value = FakeHTTPResponse(
            json_payload={"items": [{"link": "https://jobs.lever.co/acme"}]}
        )

        with patch.dict(
            os.environ,
            {"GOOGLE_CSE_KEY": "test-key-123456", "GOOGLE_CSE_ID": "engine"},
        ):
            discovery._google_cse_site_search(
                session, "jobs.lever.co", "backend", timeout=5
            )
            _, kwargs = session.get.call_args
            self.assertEqual(kwargs["headers"]["X-goog-api-key"], "test-key-123456")
            self.assertNotIn("key", kwargs["params"])
            self.assertNotIn("test-key-123456", kwargs["params"].get("q", ""))

    def test_bounded_text_rejects_declared_oversize_body(self) -> None:
        response = FakeHTTPResponse(
            text="ok", headers={"Content-Length": str(10 * 1024 * 1024)}
        )
        with self.assertRaises(ValueError):
            discovery.bounded_text(response)

    def test_bounded_text_rejects_actual_oversize_body(self) -> None:
        response = FakeHTTPResponse(text="x" * (MAX_RESPONSE_BYTES + 1))
        with self.assertRaises(ValueError):
            discovery.bounded_text(response)
