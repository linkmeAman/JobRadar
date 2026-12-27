"""Tests for canonical application funnel metrics."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

import pandas as pd

from job_radar import application_tracker, dedupe, funnel


class FunnelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_path = dedupe.DATABASE_PATH
        dedupe.DATABASE_PATH = Path(self.temporary_directory.name) / "jobs.db"
        job = pd.DataFrame([{
            "title": "Backend Engineer", "company": "Acme", "site": "linkedin",
            "job_url": "https://example.test/funnel", "description": "Python " * 30,
        }])
        dedupe.filter_new(job)
        self.job_id = dedupe.job_id_for(job.iloc[0])

    def tearDown(self) -> None:
        dedupe.DATABASE_PATH = self.original_path
        self.temporary_directory.cleanup()

    def test_aliases_store_canonical_stages_and_metrics_keep_zero_safe(self) -> None:
        application_tracker.mark_applied(self.job_id, channel="referral")
        change = application_tracker.set_status(self.job_id, "screening")
        self.assertEqual(change.status, "recruiter_screen")
        application_tracker.set_status(self.job_id, "technical_interview")
        result = funnel.metrics()
        self.assertEqual(result["applications"], 1)
        self.assertEqual(result["application_to_screen_conversion"], 1.0)
        self.assertEqual(result["screen_to_technical_conversion"], 1.0)
        self.assertEqual(result["technical_to_final_conversion"], 0.0)
        self.assertEqual(result["by_channel"][0]["value"], "referral")

    def test_a_rejection_counts_as_a_reply_but_not_as_an_interview(self) -> None:
        application_tracker.mark_applied(self.job_id)
        self.assertEqual(funnel.metrics()["replies"], 0)
        application_tracker.set_status(self.job_id, "rejected")
        result = funnel.metrics()
        self.assertEqual((result["replies"], result["screens"]), (1, 0))
        self.assertEqual(result["by_source"][0]["replies"], 1)
        self.assertEqual(result["cohorts"][0]["replies"], 1)

    def test_a_message_from_the_company_counts_as_a_reply_but_yours_does_not(self) -> None:
        application_tracker.mark_applied(self.job_id)
        application_tracker.mark_contacted(self.job_id)
        self.assertEqual(funnel.metrics()["replies"], 0)
        application_tracker.mark_contacted(self.job_id, replied=True)
        result = funnel.metrics()
        self.assertEqual((result["replies"], result["screens"]), (1, 0))
        self.assertEqual(result["by_source"][0]["replies"], 1)
        self.assertEqual(result["cohorts"][0]["replies"], 1)

    def test_a_planned_application_becomes_a_sent_one(self) -> None:
        application_tracker.mark_applied(self.job_id)
        application_tracker.set_status(self.job_id, "planned")
        change = application_tracker.mark_applied(self.job_id, channel="referral")
        self.assertTrue(change.created)
        self.assertEqual(funnel.metrics()["by_channel"][0]["value"], "referral")
        self.assertFalse(application_tracker.mark_applied(self.job_id).created)
        application_tracker.set_status(self.job_id, "planned")
        application_tracker.mark_applied(self.job_id)
        self.assertEqual(funnel.metrics()["by_channel"][0]["value"], "referral")
