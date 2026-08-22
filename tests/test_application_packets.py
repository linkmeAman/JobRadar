"""Tests for approval-gated, evidence-backed application packets."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from job_radar import application_packets, dedupe, market


class ApplicationPacketTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_path = dedupe.DATABASE_PATH
        dedupe.DATABASE_PATH = Path(self.temporary_directory.name) / "jobs.db"
        self.job = market.add_action_scores(pd.DataFrame([{
            "title": "Python Backend Engineer", "company": "Acme",
            "site": "ats:greenhouse", "job_url": "https://example.test/jobs/packet",
            "description": "Required Python and Kubernetes. PostgreSQL is preferred. " * 4,
            "country_eligible": True, "required_experience": 3,
            "match_score": 12, "matched": True,
        }]))
        dedupe.filter_new(self.job)
        market.persist_evaluated(self.job, 1)
        self.job_id = dedupe.job_id_for(self.job.iloc[0])

    def tearDown(self) -> None:
        dedupe.DATABASE_PATH = self.original_path
        self.temporary_directory.cleanup()

    def _packet(self):
        with patch("job_radar.application_packets.resume_profile._extract_text", return_value="Built Python services on AWS with Docker and SQL databases."), patch("job_radar.application_packets.document_library.active_keywords", return_value=[]):
            return application_packets.create_packet(self.job_id, ["resume.pdf"], resume_version="backend-v1")

    def test_packet_uses_exact_evidence_and_does_not_queue_before_approval(self) -> None:
        packet = self._packet()
        items = {item["normalized_term"]: item for item in packet["items"]}
        self.assertEqual(items["python"]["evidence_status"], "supported")
        self.assertTrue(items["python"]["evidence_excerpt"])
        self.assertEqual(items["kubernetes"]["evidence_status"], "related")
        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM application_queue").fetchone()[0], 0)
        finally:
            connection.close()

    def test_approval_is_idempotent_and_is_only_queue_transition(self) -> None:
        packet = self._packet()
        first = application_packets.approve_packet(packet["packet_id"])
        second = application_packets.approve_packet(packet["packet_id"])
        self.assertEqual(first["status"], "queued")
        self.assertEqual(second["status"], "queued")
        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM application_queue").fetchone()[0], 1)
        finally:
            connection.close()

    def test_manual_submission_records_canonical_stage(self) -> None:
        packet = self._packet()
        result = application_packets.mark_manually_submitted(self.job_id, channel="referral")
        self.assertEqual(result["application_status"], "submitted")
        stored = application_packets.get_packet(packet["packet_id"])
        self.assertEqual(stored["status"], "submitted")
