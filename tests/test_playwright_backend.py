"""Offline tests for the fail-closed Greenhouse Playwright backend."""

from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from job_radar import (
    auto_apply,
    dedupe,
    document_library,
    market,
    playwright_backend,
)


class FakeLocator:
    def __init__(self, page: "FakePage", selector: str) -> None:
        self.page = page
        self.selector = selector
        self.first = self

    def is_visible(self, timeout: int = 0) -> bool:
        return self.selector not in {
            "#application_confirmation",
        } or self.page.confirmed

    def fill(self, value: str) -> None:
        self.page.filled[self.selector] = value

    def count(self) -> int:
        if self.selector == "form input[required], form textarea[required], form select[required]":
            return 0
        return 1

    def nth(self, index: int) -> "FakeLocator":
        return self

    def get_attribute(self, name: str) -> str | None:
        return None

    def set_input_files(self, files: str | dict) -> None:
        self.page.uploaded = files

    def click(self, timeout: int = 0) -> None:
        self.page.clicked = True
        self.page.confirmed = self.page.confirmation_enabled

    def inner_text(self, timeout: int = 0) -> str:
        if self.selector == "body":
            return "Thanks for applying" if self.page.confirmed else self.page.body_text
        return ""


class FakePage:
    def __init__(self, *, confirmation: bool) -> None:
        self.confirmation_enabled = confirmation
        self.confirmed = False
        self.clicked = False
        self.body_text = "Backend Engineer at Acme"
        self.filled: dict[str, str] = {}
        self.uploaded: str | dict | None = None
        self.url = "https://boards.greenhouse.io/acme/jobs/123"

    def goto(self, url: str, **kwargs) -> None:
        self.url = url

    def title(self) -> str:
        return "Backend Engineer"

    def locator(self, selector: str) -> FakeLocator:
        return FakeLocator(self, selector)

    def wait_for_load_state(self, state: str, timeout: int = 0) -> None:
        return None

    def screenshot(self, *, path: str, full_page: bool) -> None:
        Path(path).write_bytes(b"offline screenshot")


class FakeTracing:
    def __init__(self) -> None:
        self.started = False

    def start(self, **kwargs) -> None:
        self.started = True

    def stop(self, path: str | None = None) -> None:
        self.started = False
        if path:
            Path(path).write_bytes(b"offline trace")


class FakeContext:
    def __init__(self, page: FakePage) -> None:
        self.page = page
        self.tracing = FakeTracing()

    def new_page(self) -> FakePage:
        return self.page

    def close(self) -> None:
        return None


class FakeBrowser:
    def __init__(self, context: FakeContext) -> None:
        self.context = context

    def new_context(self, **kwargs) -> FakeContext:
        return self.context

    def close(self) -> None:
        return None


class FakeBrowserType:
    def __init__(self, browser: FakeBrowser) -> None:
        self.browser = browser

    def launch(self, **kwargs) -> FakeBrowser:
        return self.browser


class FakePlaywright:
    def __init__(self, browser: FakeBrowser) -> None:
        self.chromium = FakeBrowserType(browser)


class FakePlaywrightFactory:
    def __init__(self, playwright: FakePlaywright) -> None:
        self.playwright = playwright

    def __enter__(self) -> FakePlaywright:
        return self.playwright

    def __exit__(self, *args) -> None:
        return None


class PlaywrightBackendTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_path = dedupe.DATABASE_PATH
        dedupe.DATABASE_PATH = Path(self.temporary_directory.name) / "jobs.db"
        self.resume = Path(self.temporary_directory.name) / "resume.pdf"
        self.resume.write_bytes(b"offline resume")
        job = market.add_action_scores(
            pd.DataFrame(
                [
                    {
                        "title": "Backend Engineer",
                        "company": "Acme",
                        "site": "ats:greenhouse",
                        "job_url": "https://boards.greenhouse.io/acme/jobs/123",
                        "description": "Python backend role",
                        "country_eligible": True,
                        "required_experience": 3,
                        "match_score": 12,
                        "matched": True,
                    }
                ]
            )
        )
        dedupe.filter_new(job)
        market.persist_evaluated(job, 1)
        self.job_id = dedupe.job_id_for(job.iloc[0])
        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            connection.execute(
                """
                INSERT INTO application_packets
                    (packet_id, job_id, status, extractor_version, introduction,
                     checklist, created_at, updated_at, approved_at)
                VALUES ('packet-1', ?, 'queued', 1, 'I am applying.', '[]',
                        '2026-08-22T00:00:00+00:00',
                        '2026-08-22T00:00:00+00:00',
                        '2026-08-22T00:00:00+00:00')
                """,
                (self.job_id,),
            )
            connection.commit()
        finally:
            connection.close()
        auto_apply.queue_job(self.job_id)
        self.settings = {
            "autonomous": {"enabled": True, "max_attempts": 2},
            "resume": {"paths": [str(self.resume)]},
            "playwright": {
                "evidence_path": str(Path(self.temporary_directory.name) / "evidence"),
            },
        }

    def tearDown(self) -> None:
        dedupe.DATABASE_PATH = self.original_path
        self.temporary_directory.cleanup()

    def _run(
        self, confirmation: bool, *, resume_hash: str | None = None
    ) -> auto_apply.SubmissionResult:
        item = auto_apply.claim_next()
        assert item is not None
        if resume_hash is None:
            resume_hash = hashlib.sha256(self.resume.read_bytes()).hexdigest()
        self.page = page = FakePage(confirmation=confirmation)
        browser = FakeBrowser(FakeContext(page))
        with patch.dict(
            "os.environ",
            {
                "JOB_RADAR_APPLICATION_FULL_NAME": "Ada Lovelace",
                "JOB_RADAR_APPLICATION_EMAIL": "ada@example.test",
            },
            clear=False,
        ):
            result = playwright_backend.submit_playwright(
                {
                    **item,
                    "packet": {
                        "job_id": self.job_id,
                        "job_url": "https://boards.greenhouse.io/acme/jobs/123",
                        "title": "Backend Engineer",
                        "introduction": "I am applying.",
                        "resume_hash": resume_hash,
                    },
                },
                self.settings,
                playwright_factory=lambda: FakePlaywrightFactory(
                    FakePlaywright(browser)
                ),
            )
        auto_apply._finish(
            self.job_id,
            result,
            max_attempts=2,
            retry_base_minutes=15,
            now=auto_apply._now(),
        )
        return result

    def test_confirmation_is_required_and_failure_artifacts_are_private(self) -> None:
        result = self._run(confirmation=False)

        self.assertEqual(result.status, "needs_review")
        self.assertTrue(result.error_ref.startswith("app-"))
        self.assertIsNotNone(result.screenshot_path)
        self.assertIsNotNone(result.trace_path)
        evidence_root = Path(self.settings["playwright"]["evidence_path"])
        self.assertTrue((evidence_root / result.screenshot_path).is_file())
        self.assertTrue((evidence_root / result.trace_path).is_file())
        queue_item = auto_apply.get_queue_item(self.job_id)
        self.assertEqual(queue_item["status"], "needs_review")
        self.assertIn("confirmation", queue_item["last_error"])

    def test_verified_confirmation_can_submit_once(self) -> None:
        result = self._run(confirmation=True)

        self.assertEqual(result.status, "submitted")
        item = auto_apply.get_queue_item(self.job_id)
        self.assertEqual(item["status"], "submitted")
        self.assertIsNone(item["last_error"])
        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            self.assertEqual(
                connection.execute(
                    "SELECT COUNT(*) FROM application_attempts WHERE job_id=?",
                    (self.job_id,),
                ).fetchone()[0],
                1,
            )
            self.assertEqual(
                connection.execute(
                    "SELECT status FROM applications WHERE job_id=?", (self.job_id,)
                ).fetchone()[0],
                "submitted",
            )
        finally:
            connection.close()

    def test_uploaded_cv_is_attached_under_its_original_name(self) -> None:
        documents = Path(self.temporary_directory.name) / "documents"
        with patch.object(document_library, "DOCUMENTS_DIR", documents):
            content = b"%PDF-1.4 offline"
            uploaded = document_library.create_document("Ada CV.pdf", content)
            connection = sqlite3.connect(dedupe.DATABASE_PATH)
            try:
                connection.execute(
                    "UPDATE documents SET resume_set_at='now', processed_at='now'"
                    " WHERE document_id=?", (uploaded["document_id"],),
                )
                connection.commit()
            finally:
                connection.close()
            result = self._run(
                confirmation=True, resume_hash=hashlib.sha256(content).hexdigest()
            )

        self.assertEqual(result.status, "submitted")
        self.assertEqual(
            self.page.uploaded,
            {"name": "Ada CV.pdf", "mimeType": "application/pdf", "buffer": content},
        )

    def test_unpinned_packet_never_opens_the_browser(self) -> None:
        result = self._run(confirmation=True, resume_hash="")

        self.assertEqual(result.status, "needs_review")
        self.assertIn("not tied to a resume", result.message)
        self.assertIsNone(self.page.uploaded)
        self.assertFalse(self.page.clicked)

    def test_resume_changed_after_approval_is_not_uploaded(self) -> None:
        approved_hash = hashlib.sha256(self.resume.read_bytes()).hexdigest()
        self.resume.write_bytes(b"edited resume after approval")

        result = self._run(confirmation=True, resume_hash=approved_hash)

        self.assertEqual(result.status, "needs_review")
        self.assertIn("resume file changed", result.message)
        self.assertIsNone(self.page.uploaded)
        self.assertFalse(self.page.clicked)
