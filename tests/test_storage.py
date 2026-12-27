"""Tests for SQLite migration and reliability defaults."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from job_radar import storage


class StorageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.database = Path(self.temporary_directory.name) / "jobs.db"

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_migration_creates_versioned_schema_and_safe_pragmas(self) -> None:
        connection = storage.connect(self.database)
        try:
            self.assertEqual(connection.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(connection.execute("PRAGMA busy_timeout").fetchone()[0], 10000)
            self.assertEqual(
                connection.execute("SELECT MAX(version) FROM schema_version").fetchone()[0],
                storage.SCHEMA_VERSION,
            )
            columns = {
                row[1] for row in connection.execute("PRAGMA table_info(applications)")
            }
            seen_columns = {
                row[1] for row in connection.execute("PRAGMA table_info(seen_jobs)")
            }
            self.assertIn("description_snapshot", columns)
            self.assertIn("next_follow_up_at", columns)
            self.assertIn("description", seen_columns)
            queue_columns = {
                row[1]
                for row in connection.execute("PRAGMA table_info(application_queue)")
            }
            attempt_columns = {
                row[1]
                for row in connection.execute(
                    "PRAGMA table_info(application_attempts)"
                )
            }
            self.assertIn("submission_started_at", queue_columns)
            self.assertIn("claim_token", queue_columns)
            self.assertIn("screenshot_path", attempt_columns)
            self.assertIn("trace_path", attempt_columns)
            self.assertIn("error_ref", attempt_columns)
        finally:
            connection.close()
        self.assertEqual(storage.integrity_check(self.database), "ok")

    def test_legacy_application_packets_gain_resume_hash_and_keep_rows(self) -> None:
        connection = sqlite3.connect(self.database)
        connection.execute(
            """CREATE TABLE application_packets (
                packet_id TEXT PRIMARY KEY, job_id TEXT NOT NULL, status TEXT NOT NULL,
                resume_version TEXT, extractor_version INTEGER NOT NULL,
                introduction TEXT NOT NULL DEFAULT '', checklist TEXT NOT NULL DEFAULT '[]',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                approved_at TEXT, submitted_at TEXT, UNIQUE(job_id))"""
        )
        connection.execute(
            "INSERT INTO application_packets (packet_id, job_id, status, extractor_version,"
            " created_at, updated_at) VALUES ('p1', 'j1', 'queued', 1, 'now', 'now')"
        )
        connection.commit()
        connection.close()

        connection = storage.connect(self.database)
        try:
            row = connection.execute(
                "SELECT status, resume_hash FROM application_packets WHERE packet_id='p1'"
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(row, ("queued", None))

    def test_legacy_schema_gains_automation_tables_without_changing_jobs(self) -> None:
        connection = storage.connect(self.database)
        connection.execute("DROP TABLE automation_runs")
        connection.execute("DROP TABLE automations")
        connection.execute("DELETE FROM schema_version")
        connection.execute(
            "INSERT INTO seen_jobs(job_id,title,company,site) "
            "VALUES ('legacy-job','Engineer','Juniper Example','manual')"
        )
        connection.commit()
        connection.close()

        connection = storage.connect(self.database)
        try:
            self.assertEqual(connection.execute(
                "SELECT title FROM seen_jobs WHERE job_id='legacy-job'"
            ).fetchone(), ("Engineer",))
            connection.execute(
                "INSERT INTO automations VALUES "
                "('a','Example','{}','[\"save\"]',1,'now','now','now',NULL)"
            )
            connection.execute(
                "INSERT INTO market_jobs(job_id,first_seen_at,last_seen_at) "
                "VALUES ('job','now','now')"
            )
            connection.execute(
                "INSERT INTO automation_runs(automation_id,job_id,status,ran_at) "
                "VALUES ('a','job','success','now')"
            )
            self.assertEqual(connection.execute(
                "SELECT failures FROM automation_runs"
            ).fetchone()[0], "{}")
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute(
                    "INSERT INTO automation_runs(automation_id,job_id,status,ran_at) "
                    "VALUES ('a','job','success','now')"
                )
            connection.execute("DELETE FROM automations WHERE automation_id='a'")
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM automation_runs"
            ).fetchone()[0], 0)
        finally:
            connection.close()

    def test_legacy_documents_gain_a_nullable_cv_marker_and_keep_rows(self) -> None:
        connection = storage.connect(self.database)
        connection.execute("ALTER TABLE documents DROP COLUMN resume_set_at")
        connection.execute("DELETE FROM schema_version")
        connection.execute(
            "INSERT INTO documents VALUES ('d1', 'cv.pdf', 'd1.pdf', 'application/pdf',"
            " 'hash', 1, 'ready', NULL, 0, 'now', 'now', 'now')"
        )
        connection.commit()
        connection.close()

        connection = storage.connect(self.database)
        try:
            row = connection.execute(
                "SELECT original_name, resume_set_at FROM documents"
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(row, ("cv.pdf", None))

    def test_legacy_tables_receive_new_columns(self) -> None:
        connection = sqlite3.connect(self.database)
        connection.execute("CREATE TABLE seen_jobs (job_id TEXT PRIMARY KEY)")
        connection.execute(
            "CREATE TABLE applications (job_id TEXT PRIMARY KEY, applied_at TEXT NOT NULL, status TEXT NOT NULL, last_contact TEXT NOT NULL)"
        )
        connection.commit()
        connection.close()

        connection = storage.connect(self.database)
        try:
            seen = {row[1] for row in connection.execute("PRAGMA table_info(seen_jobs)")}
            applications = {
                row[1] for row in connection.execute("PRAGMA table_info(applications)")
            }
        finally:
            connection.close()
        self.assertIn("notification_payload", seen)
        self.assertIn("normalized_company", seen)
        self.assertIn("description", seen)
        connection = storage.connect(self.database)
        try:
            self.assertIn(
                "submission_started_at",
                {row[1] for row in connection.execute("PRAGMA table_info(application_queue)")},
            )
            self.assertIn(
                "error_ref",
                {row[1] for row in connection.execute("PRAGMA table_info(application_attempts)")},
            )
        finally:
            connection.close()
        self.assertIn("notes", applications)
