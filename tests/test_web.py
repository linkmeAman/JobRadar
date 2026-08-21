"""Tests for the framework-free local web state layer."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from threading import Thread
from unittest.mock import patch
from urllib.request import Request, urlopen

import pandas as pd

from job_radar import dedupe
from job_radar.web import server


class ImmediateExecutor:
    def submit(self, function, *args, **kwargs):
        function(*args, **kwargs)


class WebStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_database_path = dedupe.DATABASE_PATH
        dedupe.DATABASE_PATH = Path(self.temporary_directory.name) / "jobs.db"
        dedupe.filter_new(
            pd.DataFrame(
                [
                    {
                        "title": "Backend Engineer",
                        "company": "Acme",
                        "site": "google",
                        "job_url": "https://example.test/1",
                        "match_score": 10,
                        "match_reasons": "backend, python",
                    }
                ]
            )
        )

    def tearDown(self) -> None:
        dedupe.DATABASE_PATH = self.original_database_path
        self.temporary_directory.cleanup()

    def test_summary_and_active_filter_share_sqlite_state(self) -> None:
        job = server.jobs()[0]
        self.assertEqual(server.summary()["pending"], 1)
        self.assertTrue(job["is_active"])

        dedupe.set_active(job["job_id"], False)

        self.assertEqual(server.summary()["active"], 0)
        self.assertEqual(server.summary()["pending"], 0)
        self.assertEqual(server.jobs(status="inactive")[0]["status"], "inactive")

    def test_trigger_history_records_successful_ui_run(self) -> None:
        with patch(
            "job_radar.web.server.main.run",
            return_value={"run_id": 77},
        ):
            trigger_id = server.queue_trigger(ImmediateExecutor())

        history = server.trigger_history()
        self.assertEqual(trigger_id, history[0]["trigger_id"])
        self.assertEqual(history[0]["status"], "completed")
        self.assertEqual(history[0]["run_id"], 77)

    def test_http_report_and_active_toggle_endpoints(self) -> None:
        try:
            web_server = server.JobRadarServer(("127.0.0.1", 0))
        except PermissionError:
            self.skipTest("local TCP sockets are unavailable in this sandbox")
        thread = Thread(target=web_server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{web_server.server_address[1]}"
        try:
            with urlopen(f"{base_url}/api/summary") as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["Content-Type"].split(";")[0], "application/json")
            job_id = server.jobs()[0]["job_id"]
            request = Request(
                f"{base_url}/api/jobs/{job_id}",
                data=b'{"active": false}',
                method="PATCH",
                headers={"Content-Type": "application/json"},
            )
            with urlopen(request) as response:
                self.assertEqual(response.status, 200)
            request = Request(
                f"{base_url}/api/jobs/{job_id}",
                data=b'{"application_status": "applied"}',
                method="PATCH",
                headers={"Content-Type": "application/json"},
            )
            with urlopen(request) as response:
                self.assertEqual(response.status, 200)
            request = Request(
                f"{base_url}/api/jobs/{job_id}",
                data=b'{"application_status": "screening"}',
                method="PATCH",
                headers={"Content-Type": "application/json"},
            )
            with urlopen(request) as response:
                self.assertEqual(response.status, 200)
            request = Request(
                f"{base_url}/api/jobs/{job_id}",
                data=b'{"contacted": true}',
                method="PATCH",
                headers={"Content-Type": "application/json"},
            )
            with urlopen(request) as response:
                self.assertEqual(response.status, 200)
            updated = server.jobs()[0]
            self.assertEqual(updated["application_status"], "screening")
            self.assertIsNotNone(updated["last_contact"])
            with urlopen(f"{base_url}/") as response:
                self.assertIn(b"Run scraper", response.read())
        finally:
            web_server.shutdown()
            web_server.server_close()
            thread.join(timeout=2)

    def test_jobs_page_supports_server_side_search_and_pagination(self) -> None:
        page = server.jobs_page(query="backend", limit=1, offset=0)
        self.assertEqual(page["total"], 1)
        self.assertEqual(page["limit"], 1)
        self.assertEqual(len(page["items"]), 1)

        empty = server.jobs_page(query="frontend", limit=1, offset=0)
        self.assertEqual(empty["total"], 0)
        self.assertEqual(empty["items"], [])

    def test_health_reports_database_failure(self) -> None:
        with patch(
            "job_radar.web.server._connection",
            side_effect=sqlite3.OperationalError("unavailable"),
        ):
            health = server._health()
        self.assertFalse(health["ok"])
        self.assertIn("unavailable", health["database"])

    def test_nonlocal_bind_requires_ui_token(self) -> None:
        with patch(
            "job_radar.web.server.environment.load_env_file"
        ), patch.dict(
            os.environ,
            {"JOB_RADAR_ALLOW_NONLOCAL_UI": "1"},
            clear=True,
        ), self.assertRaisesRegex(ValueError, "JOB_RADAR_UI_TOKEN"):
            server.run_server("0.0.0.0", 8765)
