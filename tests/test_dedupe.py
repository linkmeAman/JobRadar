"""Tests for persisted job and notification state."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from job_radar import application_tracker, dedupe, market


class DedupeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_database_path = dedupe.DATABASE_PATH
        dedupe.DATABASE_PATH = Path(self.temporary_directory.name) / "jobs.db"

    def tearDown(self) -> None:
        dedupe.DATABASE_PATH = self.original_database_path
        self.temporary_directory.cleanup()

    def test_only_unnotified_jobs_are_pending(self) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "company": "Acme",
                    "site": "linkedin",
                    "job_url": "https://example.test/a",
                    "is_remote": True,
                },
                {
                    "title": "Go Developer",
                    "company": "Beta",
                    "site": "indeed",
                    "job_url": "https://example.test/b",
                    "is_remote": False,
                },
            ]
        )

        self.assertEqual(len(dedupe.filter_new(jobs)), 2)
        pending = dedupe.pending_notifications()
        self.assertEqual(len(pending), 2)

        dedupe.mark_notified(pending.iloc[0]["job_id"])
        retry = dedupe.pending_notifications()
        self.assertEqual(len(retry), 1)
        self.assertEqual(retry.iloc[0]["title"], "Go Developer")

        self.assertTrue(dedupe.filter_new(jobs).empty)

    def test_pending_jobs_are_ranked_and_limited(self) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Role A",
                    "company": "Acme",
                    "site": "linkedin",
                    "job_url": "https://example.test/a",
                    "match_score": 7,
                    "match_reasons": "python",
                },
                {
                    "title": "Role B",
                    "company": "Beta",
                    "site": "google",
                    "job_url": "https://example.test/b",
                    "match_score": 12,
                    "match_reasons": "backend, fastapi",
                },
            ]
        )
        dedupe.filter_new(jobs)
        pending = dedupe.pending_notifications(limit=1)

        self.assertEqual(len(pending), 1)
        self.assertEqual(pending.iloc[0]["title"], "Role B")
        self.assertEqual(pending.iloc[0]["match_score"], 12)

    def test_later_description_is_saved_after_notification(self) -> None:
        initial = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "company": "Acme",
                    "site": "google",
                    "job_url": "https://example.test/jobs/description",
                }
            ]
        )
        dedupe.filter_new(initial)
        job_id = dedupe.pending_notifications().iloc[0]["job_id"]
        dedupe.mark_notified(job_id)

        refreshed = initial.assign(
            description="Build Python services with FastAPI, PostgreSQL, and AWS."
        )
        self.assertTrue(dedupe.filter_new(refreshed).empty)

        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            stored = connection.execute(
                "SELECT description FROM seen_jobs WHERE job_id = ?", (job_id,)
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(stored, refreshed.iloc[0]["description"])

    def test_normalized_url_ignores_tracking_parameters(self) -> None:
        first = "https://Example.test/jobs/123/?utm_source=mail&ref=feed"
        second = "https://example.test/jobs/123"
        self.assertEqual(
            dedupe.normalize_job_url(first),
            dedupe.normalize_job_url(second),
        )

    def test_legacy_identity_migrates_without_resending(self) -> None:
        job = {
            "title": "Backend Engineer",
            "company": "Acme",
            "site": "linkedin",
            "job_url": "https://example.test/jobs/123?utm_source=old",
            "match_score": 10,
        }
        legacy_id = dedupe._job_id(
            job["title"], job["company"], job["site"]
        )
        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            connection.execute(
                """
                CREATE TABLE seen_jobs (
                    job_id TEXT PRIMARY KEY, title TEXT, company TEXT, site TEXT,
                    first_seen_at TIMESTAMP, notification_payload TEXT,
                    notified_at TIMESTAMP
                )
                """
            )
            connection.execute(
                """
                INSERT INTO seen_jobs VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP, ?, CURRENT_TIMESTAMP)
                """,
                (
                    legacy_id,
                    job["title"],
                    job["company"],
                    job["site"],
                    json.dumps({"job_url": job["job_url"]}),
                ),
            )
            connection.execute(
                """
                CREATE TABLE applications (
                    job_id TEXT PRIMARY KEY,
                    applied_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    last_contact TEXT NOT NULL
                )
                """
            )
            connection.execute(
                """
                INSERT INTO applications
                    (job_id, applied_at, status, last_contact)
                VALUES (?, CURRENT_TIMESTAMP, 'applied', CURRENT_TIMESTAMP)
                """,
                (legacy_id,),
            )
            connection.commit()
        finally:
            connection.close()

        current = pd.DataFrame(
            [{**job, "job_url": "https://example.test/jobs/123"}]
        )
        self.assertTrue(dedupe.filter_new(current).empty)

        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            migrated = connection.execute(
                "SELECT job_id FROM seen_jobs"
            ).fetchone()[0]
            migrated_application = connection.execute(
                "SELECT job_id FROM applications"
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(migrated, dedupe.job_id_for(current.iloc[0]))
        self.assertEqual(migrated_application, migrated)
        self.assertNotEqual(migrated, legacy_id)

    def test_same_legacy_fields_with_different_urls_are_distinct(self) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "company": "Acme",
                    "site": "linkedin",
                    "job_url": "https://example.test/jobs/one",
                },
                {
                    "title": "Backend Engineer",
                    "company": "Acme",
                    "site": "linkedin",
                    "job_url": "https://example.test/jobs/two",
                },
            ]
        )
        self.assertEqual(len(dedupe.filter_new(jobs)), 2)
        self.assertTrue(dedupe.filter_new(jobs).empty)

    def test_missing_url_falls_back_to_fields_after_url_identity(self) -> None:
        with_url = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "company": "Acme",
                    "site": "linkedin",
                    "job_url": "https://example.test/jobs/one",
                }
            ]
        )
        dedupe.filter_new(with_url)
        without_url = with_url.drop(columns="job_url")
        self.assertTrue(dedupe.seen_status(without_url).iloc[0])
        self.assertTrue(dedupe.filter_new(without_url).empty)

    def test_pending_job_expiry_stops_retries(self) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Old Role",
                    "company": "Acme",
                    "site": "google",
                    "job_url": "https://example.test/old",
                }
            ]
        )
        dedupe.filter_new(jobs)
        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            connection.execute(
                """
                UPDATE seen_jobs
                SET first_seen_at = datetime('now', '-8 days')
                """
            )
            connection.commit()
        finally:
            connection.close()
        self.assertEqual(dedupe.expire_pending(7), 1)
        self.assertTrue(dedupe.pending_notifications().empty)

    def test_feedback_builds_conservative_scoring_adjustments(self) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Python Backend Engineer",
                    "company": "Acme",
                    "site": "google",
                    "job_url": "https://example.test/relevant",
                    "match_reasons": "backend, python, fastapi",
                },
                {
                    "title": "Backend Engineer",
                    "company": "SpamCo",
                    "site": "google",
                    "job_url": "https://example.test/irrelevant",
                    "match_reasons": "backend, python",
                },
            ]
        )
        dedupe.filter_new(jobs)
        pending = dedupe.pending_notifications()
        relevant = pending[pending["company"] == "Acme"].iloc[0]["job_id"]
        irrelevant = pending[pending["company"] == "SpamCo"].iloc[0]["job_id"]
        dedupe.record_feedback(relevant[:12], "applied")
        dedupe.record_feedback(irrelevant[:12], "irrelevant")

        adjustments = dedupe.feedback_adjustments()
        self.assertIn("python", adjustments["preferred_skills"])
        self.assertIn("fastapi", adjustments["preferred_skills"])
        self.assertIn("spamco", adjustments["penalized_companies"])

    def test_only_a_company_reason_or_show_fewer_penalizes_the_company(self) -> None:
        cases = {
            "Skipped": ("other", "telegram", False, False),
            "Too Senior": ("seniority", "web", False, False),
            "Wrong City": ("location", "web", False, False),
            "Bad Employer": ("company", "web", False, True),
            "Fewer Please": (None, None, True, True),
            "Skipped Then Fewer": ("other", "telegram", True, True),
        }
        jobs = pd.DataFrame(
            [
                {"title": "Backend Engineer", "company": company, "site": "google",
                 "job_url": f"https://example.test/feedback/{index}"}
                for index, company in enumerate(cases)
            ]
        )
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1)
        for (_, row), (reason, actor, fewer, _) in zip(
            jobs.iterrows(), cases.values(), strict=True
        ):
            job_id = dedupe.job_id_for(row)
            if reason:
                market.set_triage(job_id, "reject", reason=reason, actor=actor)
            if fewer:
                application_tracker._callback_reply(f"jr:less:{job_id[:12]}")
        expected = sorted(
            company.lower() for company, case in cases.items() if case[3]
        )
        for read_only in (False, True):
            self.assertEqual(
                dedupe.feedback_adjustments(read_only=read_only)["penalized_companies"],
                expected,
            )
        # Changing the reason later also changes the penalty.
        market.set_triage(dedupe.job_id_for(jobs.iloc[3]), "reject", reason="stack")
        self.assertNotIn(
            "bad employer", dedupe.feedback_adjustments()["penalized_companies"]
        )

    def test_metrics_track_feedback_and_duplicate_events(self) -> None:
        job = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "company": "Acme Technologies Pvt Ltd",
                    "site": "google",
                    "job_url": "https://example.test/metrics",
                    "match_score": 8,
                    "match_reasons": "backend, python",
                }
            ]
        )
        dedupe.filter_new(job)
        dedupe.filter_new(job)
        dedupe.record_feedback(dedupe.pending_notifications().iloc[0]["job_id"], "relevant")

        metrics = dedupe.metrics()
        self.assertEqual(metrics["feedback_events"], 1)
        self.assertGreater(metrics["duplicate_rate"], 0)

    def test_recheck_revival_requires_never_notified_and_active(self) -> None:
        jobs = pd.DataFrame([
            {"title": "Backend Engineer", "company": "Ferncloud", "site": "fixture",
             "job_url": f"https://example.test/revive/{index}"}
            for index in range(3)
        ])
        dedupe.filter_new(jobs)
        ids = [dedupe.job_id_for(row) for _, row in jobs.iterrows()]
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute("UPDATE seen_jobs SET expired_at = CURRENT_TIMESTAMP")
            connection.execute("UPDATE seen_jobs SET notified_at = CURRENT_TIMESTAMP "
                               "WHERE job_id = ?", (ids[1],))
            connection.execute("UPDATE seen_jobs SET is_active = 0 WHERE job_id = ?",
                               (ids[2],))
        self.assertTrue(dedupe.filter_new(jobs).empty)
        self.assertTrue(dedupe.pending_notifications().empty)
        revived = dedupe.filter_new(jobs, revive_expired=True)
        self.assertEqual([dedupe.job_id_for(row) for _, row in revived.iterrows()],
                         [ids[0]])
        self.assertEqual(list(dedupe.pending_notifications()["job_id"]), [ids[0]])
        self.assertTrue(dedupe.filter_new(jobs, revive_expired=True).empty)

    def test_filter_new_shared_transaction_does_not_commit_or_close(self) -> None:
        jobs = pd.DataFrame([{
            "title": "Backend Engineer", "company": "Cloudwillow", "site": "fixture"
        }])
        connection = dedupe._connect()
        try:
            connection.execute("BEGIN")
            self.assertEqual(len(dedupe.filter_new(jobs, connection=connection)), 1)
            self.assertTrue(connection.in_transaction)
            connection.rollback()
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM seen_jobs"
            ).fetchone()[0], 0)
        finally:
            connection.close()
