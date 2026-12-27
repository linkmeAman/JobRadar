"""Tests for market persistence, extraction, analytics, and daily triage."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from job_radar import dedupe, market


class MarketTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_path = dedupe.DATABASE_PATH
        dedupe.DATABASE_PATH = Path(self.temporary_directory.name) / "jobs.db"

    def tearDown(self) -> None:
        dedupe.DATABASE_PATH = self.original_path
        self.temporary_directory.cleanup()

    def _jobs(self, count: int = 1) -> pd.DataFrame:
        rows = []
        for index in range(count):
            rows.append({
                "title": "Python Backend Engineer",
                "company": "Acme" if index < 3 else f"Company {index}",
                "site": "ats:greenhouse",
                "job_url": f"https://example.test/jobs/{index}",
                "description": "Required Python, Kubernetes and AWS experience. " * 4,
                "date_posted": datetime.now(timezone.utc).isoformat(),
                "country_eligible": True,
                "country_eligibility": "India",
                "required_experience": 3,
                "match_score": 12 - index / 10,
                "match_reasons": "backend, python",
                "opportunity_score": 80,
                "matched": True,
                "_search_name": "market_python_backend",
            })
        return market.add_action_scores(pd.DataFrame(rows))

    def test_token_aware_versioned_extraction(self) -> None:
        requirements = market.extract_requirements(
            "We use Google products. Required: Golang and Kubernetes experience. " * 3
        )
        terms = {item["normalized_term"]: item for item in requirements}
        self.assertIn("go", terms)
        self.assertEqual(terms["go"]["requirement_type"], "required")
        self.assertIn("kubernetes", terms)
        self.assertNotIn("gcp", terms)
        self.assertTrue(all(item["extractor_version"] == market.EXTRACTOR_VERSION for item in requirements))

    def test_requirement_type_stays_within_its_clause_and_section(self) -> None:
        requirements = market.extract_requirements(
            "You will go above and beyond and react quickly to customers. "
            "Experience with Python is a plus. Built in Go.\n"
            "Requirements:\n- Kubernetes\n- Golang services\n"
            "Nice to have:\n- Kafka\n- REST APIs\n"
        )
        terms = {item["normalized_term"]: item["requirement_type"] for item in requirements}

        self.assertEqual(terms["python"], "preferred")
        self.assertEqual(terms["go"], "required")
        self.assertEqual(terms["kubernetes"], "required")
        self.assertEqual(terms["kafka"], "preferred")
        self.assertEqual(terms["rest api"], "preferred")
        self.assertNotIn("react", terms)

    def test_everyday_words_are_not_technology_terms(self) -> None:
        for text in ("go-live", "Go above", "Pokemon go", "react to alerts", "React to alerts"):
            with self.subTest(text=text):
                self.assertIsNone(market.term_pattern("go").search(text))
                self.assertIsNone(market.term_pattern("react").search(text))
        self.assertIsNotNone(market.term_pattern("go").search("APIs in Go, Python"))
        self.assertIsNotNone(market.term_pattern("react").search("Using React and Redux"))
        self.assertIsNone(market.term_pattern("docker").search("Ran containers"))
        self.assertEqual(market.display_name("ci/cd"), "CI/CD")

    def test_extraction_uses_the_shared_skill_taxonomy(self) -> None:
        requirements = market.extract_requirements(
            "Required: PHP, Next.js and Nginx. "
            "Nice to have: WebSockets and role-based access control. "
            "You will own the go-live. " * 2
        )
        terms = {item["normalized_term"]: item for item in requirements}

        self.assertEqual(market.EXTRACTOR_VERSION, 3)
        self.assertEqual(terms["php"]["category"], "language")
        self.assertEqual(terms["next.js"]["requirement_type"], "required")
        self.assertEqual(terms["nginx"]["category"], "infrastructure")
        self.assertEqual(terms["websocket"]["requirement_type"], "preferred")
        self.assertEqual(terms["rbac"]["category"], "security")
        self.assertNotIn("go", terms)

    def test_persists_all_jobs_sightings_and_company_bounded_today(self) -> None:
        jobs = self._jobs(10)
        dedupe.filter_new(jobs)
        self.assertEqual(market.persist_evaluated(jobs, 7), 10)
        self.assertEqual(market.persist_evaluated(jobs, 7), 10)

        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM market_jobs").fetchone()[0], 10)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM job_sightings").fetchone()[0], 10)
            self.assertGreater(connection.execute("SELECT COUNT(*) FROM job_requirements").fetchone()[0], 0)
        finally:
            connection.close()
        today = market.today()
        self.assertEqual(len(today), 8)
        self.assertLessEqual(sum(item["company"] == "Acme" for item in today), 2)

    def test_triage_requires_reason_and_removes_job_from_today(self) -> None:
        jobs = self._jobs()
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1)
        job_id = dedupe.job_id_for(jobs.iloc[0])
        with self.assertRaisesRegex(ValueError, "require a valid reason"):
            market.set_triage(job_id, "reject")
        decision = market.set_triage(job_id, "reject", reason="stack")
        self.assertEqual(decision["decision"], "reject")
        self.assertEqual(market.today(), [])

    def test_analytics_report_posting_and_employer_frequency(self) -> None:
        jobs = self._jobs(4)
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 2)
        result = market.skills(30, "python_backend")
        python = next(item for item in result["items"] if item["term"] == "python")
        self.assertEqual(python["postings"], 4)
        self.assertEqual(python["companies"], 2)
        self.assertEqual(result["description_coverage"], 1.0)

    def test_prune_is_daily_and_forceable(self) -> None:
        old = datetime.now(timezone.utc) - timedelta(days=181)
        jobs = self._jobs()
        market.persist_evaluated(jobs, 3, now=old)
        self.assertEqual(market.prune_sightings(180, force=True), 1)
        self.assertEqual(market.prune_sightings(180), 0)

    def test_digest_and_urgent_claims_are_restart_safe(self) -> None:
        before = datetime(2026, 8, 22, 3, 29, tzinfo=timezone.utc)
        due = datetime(2026, 8, 22, 3, 30, tzinfo=timezone.utc)
        self.assertFalse(market.digest_due(now=before))
        self.assertTrue(market.digest_due(now=due))
        market.mark_digest_sent(now=due)
        self.assertFalse(market.digest_due(now=due))
        self.assertEqual(market.claim_urgent(["one", "two"]), {"one", "two"})
        self.assertEqual(market.claim_urgent(["one", "two"]), set())
        market.release_urgent(["one", "two"])
        self.assertEqual(market.claim_urgent(["one", "two"]), {"one", "two"})

    def test_pending_today_excludes_already_delivered_jobs(self) -> None:
        jobs = self._jobs(1)
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1)
        self.assertEqual(len(market.today(pending_only=True)), 1)
        dedupe.mark_notified(dedupe.job_id_for(jobs.iloc[0]))
        self.assertEqual(market.today(pending_only=True), [])
        self.assertEqual(len(market.today()), 1)

    def test_saved_jobs_are_available_for_telegram_command(self) -> None:
        jobs = self._jobs(1)
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1)
        market.set_triage(dedupe.job_id_for(jobs.iloc[0]), "save")

        saved = market.saved_jobs()

        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["title"], "Python Backend Engineer")
        self.assertIn("Saved jobs: 1", market.format_saved_jobs(saved))

    def test_pending_urgent_jobs_are_retryable_from_previous_runs(self) -> None:
        jobs = self._jobs(1)
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1)
        urgent = market.pending_urgent_jobs(75)
        self.assertEqual(len(urgent), 1)
        dedupe.mark_notified(str(urgent.iloc[0]["job_id"]))
        self.assertTrue(market.pending_urgent_jobs(75).empty)

    def test_urgent_requires_every_quality_condition(self) -> None:
        jobs = self._jobs()
        self.assertEqual(len(market.urgent_jobs(jobs, 75)), 1)
        jobs.loc[0, "description"] = None
        self.assertTrue(market.urgent_jobs(jobs, 75).empty)

    def test_legacy_backfill_is_idempotent(self) -> None:
        jobs = self._jobs()
        dedupe.filter_new(jobs)
        self.assertEqual(market.backfill_seen_jobs(), 1)
        self.assertEqual(market.backfill_seen_jobs(), 1)
        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM market_jobs").fetchone()[0], 1)
        finally:
            connection.close()
