"""Tests for the durable autonomous application worker."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from job_radar import auto_apply, dedupe, market, storage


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

    def _approved_packet(self) -> None:
        market_job = market.add_action_scores(
            pd.DataFrame(
                [
                    {
                        **self.job,
                        "country_eligible": True,
                        "required_experience": 3,
                        "matched": True,
                    }
                ]
            )
        )
        market.persist_evaluated(market_job, 1)
        connection = storage.connect(dedupe.DATABASE_PATH)
        try:
            with connection:
                connection.execute(
                    """
                    INSERT INTO application_packets
                        (packet_id, job_id, status, extractor_version,
                         introduction, checklist, created_at, updated_at,
                         approved_at)
                    VALUES ('packet-1', ?, 'queued', 1, 'Hello', '[]',
                            '2026-08-22T00:00:00+00:00',
                            '2026-08-22T00:00:00+00:00',
                            '2026-08-22T00:00:00+00:00')
                    """,
                    (self.job_id,),
                )
        finally:
            connection.close()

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
        self._approved_packet()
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

    def test_expired_lease_after_submission_fence_needs_review(self) -> None:
        current = datetime(2026, 8, 22, tzinfo=timezone.utc)
        self._approved_packet()
        auto_apply.queue_job(self.job_id, now=current)
        claimed = auto_apply.claim_next(now=current)
        assert claimed is not None
        auto_apply.mark_submission_started(
            self.job_id,
            claimed["attempts"],
            screenshot_path="job/attempt-01/failure.png",
            trace_path="job/attempt-01/trace.zip",
            now=current,
        )

        recovered = auto_apply.claim_next(
            now=current.replace(minute=53), lease_minutes=30
        )

        self.assertIsNone(recovered)
        item = auto_apply.get_queue_item(self.job_id)
        self.assertEqual(item["status"], "needs_review")
        self.assertEqual(item["screenshot_path"], "job/attempt-01/failure.png")
        self.assertEqual(item["trace_path"], "job/attempt-01/trace.zip")

    def test_expired_pre_submission_lease_closes_attempt_for_retry(self) -> None:
        current = datetime(2026, 8, 22, tzinfo=timezone.utc)
        self._approved_packet()
        auto_apply.queue_job(self.job_id, now=current)
        self.assertIsNotNone(auto_apply.claim_next(now=current))

        auto_apply.claim_next(now=current.replace(minute=53), lease_minutes=30)

        connection = storage.connect(dedupe.DATABASE_PATH)
        try:
            attempt = connection.execute(
                "SELECT status, message, error_ref FROM application_attempts "
                "WHERE job_id=? AND attempt_number=1",
                (self.job_id,),
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(attempt[0], "retry")
        self.assertEqual(attempt[1], "worker lease expired")
        self.assertTrue(attempt[2].startswith("app-"))

    def test_late_result_cannot_overwrite_reclaimed_attempt(self) -> None:
        current = datetime(2026, 8, 22, tzinfo=timezone.utc)
        self._approved_packet()
        auto_apply.queue_job(self.job_id, now=current)
        first = auto_apply.claim_next(now=current)
        assert first is not None
        self.assertTrue(first["claim_token"])
        self.assertNotIn("claim_token", auto_apply.list_queue())

        second = auto_apply.claim_next(
            now=current.replace(minute=53), lease_minutes=30
        )

        assert second is not None
        self.assertEqual(second["attempts"], 2)
        auto_apply._finish(
            self.job_id,
            auto_apply.SubmissionResult("submitted", "late result"),
            max_attempts=2,
            retry_base_minutes=15,
            now=current,
            claim_token=first["claim_token"],
        )
        item = auto_apply.get_queue_item(self.job_id)
        self.assertEqual(item["status"], "processing")
        self.assertEqual(item["attempts"], 2)

    def test_missing_webhook_needs_review_instead_of_submitting(self) -> None:
        auto_apply.queue_job(self.job_id)
        settings = {"autonomous": {"enabled": True}}
        submitter_called = False

        def submitter(_item, _settings):
            nonlocal submitter_called
            submitter_called = True
            return auto_apply.SubmissionResult("submitted")

        item = auto_apply.process_one(settings, submitter=submitter)

        assert item is not None
        self.assertEqual(item["status"], "needs_review")
        self.assertIn("approved application packet", item["last_error"])
        self.assertFalse(submitter_called)
        self.assertTrue(item["last_error"])
        retried = auto_apply.retry_job(self.job_id)
        self.assertEqual(retried["status"], "queued")
        self.assertEqual(retried["attempts"], 0)
        self.assertIsNone(retried["last_error"])

    def test_failure_messages_are_redacted_and_have_opaque_reference(self) -> None:
        message, reference = auto_apply._safe_error(
            "contact ada@example.test at +1 (555) 123-4567 "
            "https://example.test/apply?token=secret"
        )

        self.assertNotIn("ada@example.test", message)
        self.assertNotIn("555", message)
        self.assertNotIn("token=secret", message)
        self.assertTrue(reference.startswith("app-"))
