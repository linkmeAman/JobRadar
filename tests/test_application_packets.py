"""Tests for approval-gated, evidence-backed application packets."""

from __future__ import annotations

import hashlib
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from job_radar import application_packets, dedupe, market

RESUME_TEXT = (
    "Backend engineer. Built Python services on AWS with Docker and SQL databases. "
    "Designed internal tools, wrote tests, reviewed code, and supported releases "
    "for billing, onboarding, and reporting teams across several product launches."
)


class ApplicationPacketTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_path = dedupe.DATABASE_PATH
        dedupe.DATABASE_PATH = Path(self.temporary_directory.name) / "jobs.db"
        self.job = market.add_action_scores(pd.DataFrame([{
            "title": "Python Backend Engineer", "company": "Acme",
            "site": "ats:greenhouse", "job_url": "https://boards.greenhouse.io/acme/jobs/1",
            "description": "Required Python and Kubernetes. PostgreSQL is preferred. " * 4,
            "country_eligible": True, "required_experience": 3,
            "match_score": 12, "matched": True,
        }]))
        dedupe.filter_new(self.job)
        market.persist_evaluated(self.job, 1)
        self.job_id = dedupe.job_id_for(self.job.iloc[0])
        self.resume = Path(self.temporary_directory.name) / "backend-resume.pdf"
        self.resume.write_bytes(b"offline resume v1")

    def tearDown(self) -> None:
        dedupe.DATABASE_PATH = self.original_path
        self.temporary_directory.cleanup()

    def _packet(self, text: str = RESUME_TEXT, keywords: tuple[str, ...] = ()):
        with patch("job_radar.application_packets.resume_profile._extract_text", return_value=text), patch("job_radar.application_packets.document_library.active_keywords", return_value=list(keywords)):
            return application_packets.create_packet(self.job_id, [str(self.resume)], resume_version="backend-v1")

    def _confirm_matches(self, packet):
        items = [
            {**item, "confirmed": True}
            for item in packet["items"]
            if item["evidence_status"] == "supported"
        ]
        return application_packets.update_packet(packet["packet_id"], {"items": items})

    def test_packet_uses_exact_evidence_and_starts_as_draft(self) -> None:
        packet = self._packet()
        items = {item["normalized_term"]: item for item in packet["items"]}
        self.assertEqual(items["python"]["evidence_status"], "supported")
        self.assertTrue(items["python"]["evidence_excerpt"])
        self.assertEqual(items["kubernetes"]["evidence_status"], "related")
        self.assertEqual(packet["status"], "draft")

    def test_approval_is_idempotent_and_leaves_submission_to_the_owner(self) -> None:
        packet = self._confirm_matches(self._packet())
        first = application_packets.approve_packet(packet["packet_id"])
        second = application_packets.approve_packet(packet["packet_id"])
        self.assertEqual(first["status"], "approved")
        self.assertIsNotNone(first["approved_at"])
        self.assertIsNone(first["submitted_at"])
        self.assertEqual(first, second)
        self.assertNotIn("notice", first)
        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            self.assertEqual(
                connection.execute("SELECT COUNT(*) FROM applications").fetchone()[0],
                0,
            )
        finally:
            connection.close()

    def test_manual_submission_records_canonical_stage(self) -> None:
        packet = self._packet()
        result = application_packets.mark_manually_submitted(self.job_id, channel="referral")
        self.assertEqual(result["application_status"], "submitted")
        stored = application_packets.get_packet(packet["packet_id"])
        self.assertEqual(stored["status"], "submitted")

    def test_i_applied_anywhere_closes_the_prepared_packet(self) -> None:
        packet = self._packet()
        # Telegram, the CLI, and the dashboard stage list all end here.
        application_packets.application_tracker.mark_applied(self.job_id)
        closed = application_packets.get_packet(packet["packet_id"])
        self.assertEqual(closed["status"], "submitted")
        application_packets.application_tracker.mark_applied(self.job_id)
        again = application_packets.approve_packet(packet["packet_id"])
        self.assertEqual(
            (again["status"], again["submitted_at"]), ("submitted", closed["submitted_at"])
        )
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            self.assertEqual(
                connection.execute("SELECT packet_id FROM applications").fetchall(),
                [(packet["packet_id"],)],
            )

    def test_matches_start_unconfirmed_and_record_the_resume_file(self) -> None:
        packet = self._packet()
        items = {item["normalized_term"]: item for item in packet["items"]}

        self.assertEqual(items["python"]["requirement_type"], "required")
        self.assertEqual(items["postgresql"]["requirement_type"], "preferred")
        self.assertFalse(items["python"]["confirmed"])
        self.assertEqual(packet["resume_version"], "backend-v1")
        self.assertEqual(
            packet["resume_hash"],
            hashlib.sha256(self.resume.read_bytes()).hexdigest(),
        )

    def test_approval_requires_every_match_to_be_confirmed(self) -> None:
        packet = self._packet()

        with self.assertRaisesRegex(ValueError, "confirm or downgrade .*Python"):
            application_packets.approve_packet(packet["packet_id"])
        self.assertEqual(
            application_packets.get_packet(packet["packet_id"])["status"], "draft"
        )

        approved = application_packets.approve_packet(
            self._confirm_matches(packet)["packet_id"]
        )
        self.assertEqual(approved["status"], "approved")

    def test_introduction_uses_clean_title_and_employer_spelling(self) -> None:
        introduction = application_packets._introduction(
            "Backend Engineer (Remote) - Urgent Hiring!!",
            "Acme",
            ["python", "fastapi", "ci/cd", "rest api", "aws"],
        )

        self.assertEqual(
            introduction,
            "I am applying for the Backend Engineer role at Acme. My resume includes "
            "experience with Python, FastAPI, CI/CD, and REST APIs.",
        )
        self.assertEqual(
            application_packets._introduction("", "", []),
            "I am applying for this role.",
        )

    def test_listing_titles_are_reduced_to_the_role(self) -> None:
        cases = [
            ("CyberAtlas | | https://cyberatlas.ai | | Software Engineer | REMOTE Worldwide | Full-time", "CyberAtlas", "Software Engineer"),
            ("Flexibits | Android Software Engineer | Remote | Full-time | https://flexibits.com/jobs", "Flexibits", "Android Software Engineer"),
            ("Lead Software Engineer - Python, Rest API, Microservices, Kafka/RabbitMQ", "Blue Yonder", "Lead Software Engineer"),
            ("SymphonyAI - Technical Architect - Backend Development", "SymphonyAI", "Technical Architect - Backend Development"),
            ("Cloud Engineer - $150,000-$250,000 + Bonus", "Hunter Bond", "Cloud Engineer"),
            ("Software Engineer - Application Platform", "Figma", "Software Engineer - Application Platform"),
            ("Backend Engineer, Payments & Risk", "Stripe", "Backend Engineer, Payments & Risk"),
        ]
        for title, company, expected in cases:
            with self.subTest(title=title):
                self.assertEqual(application_packets.clean_title(title, company), expected)
        self.assertEqual(
            application_packets._introduction(cases[0][0], "CyberAtlas", ["python"]),
            "I am applying for the Software Engineer role at CyberAtlas. "
            "My resume includes experience with Python.",
        )

    def test_introduction_cannot_claim_unconfirmed_skills_or_keep_placeholders(
        self,
    ) -> None:
        packet = self._confirm_matches(self._packet())
        for text, reason in (
            ("I have built Kubernetes platforms.", "without confirmed .*Kubernetes"),
            ("I am applying to {company}.", "placeholder"),
            ("I improved latency by XX%.", "placeholder"),
        ):
            with self.subTest(text=text):
                application_packets.update_packet(
                    packet["packet_id"], {"introduction": text}
                )
                with self.assertRaisesRegex(ValueError, reason):
                    application_packets.approve_packet(packet["packet_id"])

    def test_everyday_words_and_search_keywords_are_not_resume_evidence(self) -> None:
        text = "Led the go-live of billing. Helped the team react to incidents."
        self.assertEqual(application_packets._classify("go", text, set())[0], "missing")
        self.assertEqual(application_packets._classify("react", text, set())[0], "missing")
        self.assertEqual(
            application_packets._classify("docker", "Ran containers in production.", set())[0],
            "missing",
        )
        self.assertEqual(
            application_packets._classify("go", "Services written in Go and Python.", set())[:2],
            ("supported", "Services written in Go and Python."),
        )
        self.assertEqual(
            application_packets._classify("kubernetes", "Python only.", {"kubernetes"}),
            ("related", application_packets.SEARCH_KEYWORD_ONLY, False),
        )

    def test_unreadable_resume_is_rejected_instead_of_marking_everything_missing(
        self,
    ) -> None:
        with self.assertRaisesRegex(ValueError, "no readable text"):
            self._packet(text="   ")

    def test_changed_resume_rebuilds_draft_and_approved_packets(self) -> None:
        first = self._confirm_matches(self._packet())
        self.resume.write_bytes(b"offline resume v2")

        rebuilt = self._packet()
        self.assertEqual(rebuilt["packet_id"], first["packet_id"])
        self.assertNotEqual(rebuilt["resume_hash"], first["resume_hash"])
        self.assertFalse(
            any(item["confirmed"] for item in rebuilt["items"]),
            "a rebuilt packet must be reviewed again",
        )

        approved = application_packets.approve_packet(
            self._confirm_matches(rebuilt)["packet_id"]
        )
        self.resume.write_bytes(b"offline resume v3")
        fresh = self._packet()
        self.assertEqual(fresh["packet_id"], approved["packet_id"])
        self.assertEqual(fresh["status"], "draft")
        self.assertNotEqual(fresh["resume_hash"], approved["resume_hash"])
        self.assertIsNone(fresh["approved_at"])
        self.assertFalse(any(item["confirmed"] for item in fresh["items"]))

    def test_legacy_packet_without_resume_hash_must_be_prepared_again(self) -> None:
        packet = self._confirm_matches(self._packet())
        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            connection.execute("UPDATE application_packets SET resume_hash=NULL")
            connection.commit()
        finally:
            connection.close()

        with self.assertRaisesRegex(ValueError, "not tied to a resume file"):
            application_packets.approve_packet(packet["packet_id"])
        self.assertTrue(self._packet()["resume_hash"])

    def test_submitted_packet_is_unchanged_by_approval_or_resume_changes(self) -> None:
        packet = self._packet()
        application_packets.mark_manually_submitted(self.job_id)
        submitted = application_packets.get_packet(packet["packet_id"])

        self.assertEqual(
            application_packets.approve_packet(packet["packet_id"]), submitted
        )
        self.resume.write_bytes(b"offline resume v2")
        self.assertEqual(self._packet(), submitted)
