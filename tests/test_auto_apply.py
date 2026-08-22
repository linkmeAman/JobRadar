"""Tests for the durable autonomous application worker."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from job_radar import auto_apply, dedupe


class AutoApplyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_database_path = dedupe.DATABASE_PATH
        dedupe.DATABASE_PATH = Path(self.temporary_directory.name) / "jobs.db"
        self.job = {
            "title": "Backend Engineer",
            "company": "Acme",
            "site": "ats:greenhouse",
            "job_url": "https://boards.greenhouse.io/acme/jobs/123",
            "description": "Python backend role " * 20,
            "match_score": 12,
            "opportunity_score": 82,
        }
        dedupe.filter_new(pd.DataFrame([self.job]))
        self.job_id = dedupe.job_id_for(pd.Series(self.job))

    def tearDown(self) -> None:
        dedupe.DATABASE_PATH = self.original_database_path
        self.temporary_directory.cleanup()

    def test_queue_is_idempotent_and_claim_is_atomic(self) -> None:
        first = auto_apply.queue_job(self.job_id, source="test")
        second = auto_apply.queue_job(self.job_id[:12], source="test")

        self.assertEqual(first["job_id"], second["job_id"])
        claimed = auto_apply.claim_next()
        self.assertIsNotNone(claimed)
        assert claimed is not None
        self.assertEqual(claimed["status"], "processing")
        self.assertEqual(claimed["attempts"], 1)
        self.assertIsNone(auto_apply.claim_next())

    def test_success_marks_application_and_records_attempt(self) -> None:
        current = datetime(2026, 8, 22, tzinfo=timezone.utc)
        auto_apply.queue_job(self.job_id, now=current)
        settings = {"autonomous": {"enabled": True, "max_attempts": 3}}

        item = auto_apply.process_one(
            settings,
            submitter=lambda _item, _settings: auto_apply.SubmissionResult(
                "submitted", "accepted", "external-7"
            ),
            now=current,
        )

        assert item is not None
        self.assertEqual(item["status"], "submitted")
        self.assertEqual(item["external_id"], "external-7")
        self.assertIsNone(item["last_error"])
        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            application = connection.execute(
                "SELECT status FROM applications WHERE job_id = ?", (self.job_id,)
            ).fetchone()
            attempt = connection.execute(
                "SELECT status, message FROM application_attempts WHERE job_id = ?",
                (self.job_id,),
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(application, ("submitted",))
        self.assertEqual(attempt, ("submitted", "accepted"))

    def test_eligible_policy_only_queues_allowed_high_quality_jobs(self) -> None:
        settings = {
            "submission_mode": "autonomous",
            "autonomous": {
                "enabled": True,
                "minimum_match_score": 9,
                "minimum_opportunity_score": 60,
                "allowed_sources": ["ats:greenhouse"],
                "max_queued_per_run": 3,
            }
        }

        queued = auto_apply.enqueue_eligible(pd.DataFrame([self.job]), settings)

        self.assertEqual(queued, [self.job_id])
        self.assertEqual(auto_apply.list_queue()[0]["status"], "queued")

    def test_missing_webhook_needs_review_instead_of_submitting(self) -> None:
        auto_apply.queue_job(self.job_id)
        settings = {"autonomous": {"enabled": True}}

        item = auto_apply.process_one(settings)

        assert item is not None
        self.assertEqual(item["status"], "needs_review")
        self.assertIn("WEBHOOK_URL", item["last_error"])

        retried = auto_apply.retry_job(self.job_id)
        self.assertEqual(retried["status"], "queued")
        self.assertEqual(retried["attempts"], 0)
        self.assertIsNone(retried["last_error"])
