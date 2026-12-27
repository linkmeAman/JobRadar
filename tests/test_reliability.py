"""Failures that must never pass in silence, and never repeat all day."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import time
import unittest
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from job_radar import application_worker, dedupe, main, notifier, scrape_state, storage


class ReliabilityTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.database = self.root / "jobs.db"
        for module in (dedupe, scrape_state):
            self.enterContext(patch.object(module, "DATABASE_PATH", self.database))
        main._alerted.clear()
        self.addCleanup(main._alerted.clear)
        self.telegram = self.enterContext(patch.object(notifier, "send_health_alert"))
        self.email = self.enterContext(
            patch.object(main.emailer, "send_text", return_value=False)
        )

    # Database locks

    def test_connecting_to_a_current_database_needs_no_write_lock(self) -> None:
        storage.connect(self.database).close()
        writer = sqlite3.connect(self.database)
        self.addCleanup(writer.close)
        writer.execute("BEGIN IMMEDIATE")
        started = time.monotonic()
        storage.connect(self.database).close()
        self.assertLess(time.monotonic() - started, 2)

    def test_reading_feedback_needs_no_write_lock(self) -> None:
        storage.connect(self.database).close()
        writer = sqlite3.connect(self.database)
        self.addCleanup(writer.close)
        writer.execute("BEGIN IMMEDIATE")
        started = time.monotonic()
        dedupe.feedback_adjustments()
        self.assertLess(time.monotonic() - started, 2)

    def test_an_older_database_is_still_migrated(self) -> None:
        connection = storage.connect(self.database)
        with connection:
            connection.execute("DROP TABLE job_imports")
            connection.execute("DELETE FROM schema_version")
            connection.execute(
                "INSERT INTO schema_version VALUES (?, 'then')",
                (storage.SCHEMA_VERSION - 1,),
            )
        connection.close()
        connection = storage.connect(self.database)
        self.addCleanup(connection.close)
        connection.execute("SELECT * FROM job_imports")

    # Alarms

    def test_alarm_is_sent_when_the_database_is_damaged(self) -> None:
        self.database.write_bytes(b"not a database" * 100)
        main._alert_once("crash", "Job search crashed")
        self.telegram.assert_called_once()

    def test_alarm_is_sent_once_a_day_across_processes(self) -> None:
        main._alert_once("crash", "one")
        main._alerted.clear()  # A new process starts with an empty memory.
        main._alert_once("crash", "two")
        main._alert_once("backup", "another problem")
        self.assertEqual(self.telegram.call_count, 2)

    def test_alarm_does_not_repeat_when_nothing_can_be_written(self) -> None:
        with patch.object(Path, "write_text", side_effect=OSError("disk full")):
            main._alert_once("stale", "one")
            main._alert_once("stale", "two")
        self.telegram.assert_called_once()

    def test_undelivered_alarm_is_tried_again(self) -> None:
        self.telegram.side_effect = RuntimeError("offline")
        main._alert_once("crash", "one")
        self.telegram.side_effect = None
        main._alert_once("crash", "one")
        self.assertEqual(self.telegram.call_count, 2)

    # The worker watches the search

    def test_watchdog_alarms_when_the_database_cannot_be_read(self) -> None:
        clock = self.enterContext(
            patch("job_radar.application_worker.time.monotonic", return_value=0.0)
        )
        with patch.object(
            scrape_state, "latest_completed_run", side_effect=sqlite3.DatabaseError
        ):
            watchdog = application_worker.RunWatchdog()
            watchdog.check()
            self.telegram.assert_not_called()
            clock.return_value = application_worker.STALE_SECONDS + 1
            watchdog.check()
        self.telegram.assert_called_once()

    # The search watches the worker

    def _runs(self, *finished: datetime) -> None:
        connection = storage.connect(self.database)
        with connection:
            connection.executemany(
                """INSERT INTO scrape_runs(started_at, completed_at, mode,
                   selected_searches, status) VALUES (?, ?, 'normal', '[]', 'completed')""",
                [(value.isoformat(), value.isoformat()) for value in finished],
            )
        connection.close()

    def _worker_seen(self, moment: datetime) -> None:
        path = main.worker_heartbeat_path()
        path.touch()
        os.utime(path, (moment.timestamp(), moment.timestamp()))

    def test_search_alarms_when_the_worker_stopped(self) -> None:
        now = datetime.now(timezone.utc)
        self._runs(now - timedelta(minutes=15), now)
        self._worker_seen(now - timedelta(hours=1))
        main._check_worker()
        self.telegram.assert_called_once()

    def test_a_night_asleep_is_not_a_stopped_worker(self) -> None:
        now = datetime.now(timezone.utc)
        self._runs(now - timedelta(hours=9), now)
        self._worker_seen(now - timedelta(hours=9) + timedelta(minutes=4))
        main._check_worker()
        self.telegram.assert_not_called()

    def test_no_worker_installed_is_not_an_alarm(self) -> None:
        now = datetime.now(timezone.utc)
        self._runs(now - timedelta(minutes=15), now)
        main._check_worker()
        self.telegram.assert_not_called()

    # Stuck runs

    def test_stuck_run_is_recorded_reported_and_stopped(self) -> None:
        connection = storage.connect(self.database)
        with connection:
            connection.execute(
                "INSERT INTO scrape_runs(started_at, mode, selected_searches) "
                "VALUES ('2026-01-01T00:00:00+00:00', 'normal', '[]')"
            )
        connection.close()
        with patch.object(main.os, "_exit") as stop:
            main._stop_stuck_run()
        stop.assert_called_once_with(1)
        self.telegram.assert_called_once()
        connection = sqlite3.connect(self.database)
        self.addCleanup(connection.close)
        self.assertEqual(
            connection.execute("SELECT status FROM scrape_runs").fetchone()[0], "failed"
        )

    def test_a_finished_run_is_not_stopped(self) -> None:
        with patch.object(main, "RUN_LIMIT_SECONDS", 0.05), patch.object(
            main, "_stop_stuck_run"
        ) as stop:
            with main._time_limit():
                pass
            time.sleep(0.2)
            stop.assert_not_called()
            with main._time_limit():
                time.sleep(0.3)
            stop.assert_called_once()

    def test_every_real_search_has_a_time_limit(self) -> None:
        # The dashboard and Docker call run() directly.
        with patch.object(main, "load_config", return_value={}), patch.object(
            main.environment, "load_env_file"
        ), patch.object(main.run_lock, "single_instance", nullcontext), patch.object(
            main.semantic, "validate_settings", side_effect=InterruptedError
        ), patch.object(main, "_time_limit", side_effect=nullcontext) as limit:
            with self.assertRaises(InterruptedError):
                main.run(mode="manual_ui")
            limit.assert_called_once_with()
            with self.assertRaises(InterruptedError):
                main.run(dry_run=True)
            limit.assert_called_once_with()

    def test_telegram_cannot_ask_for_an_endless_wait(self) -> None:
        response = type("R", (), {"headers": {"Retry-After": "86400"}})()
        self.assertEqual(notifier._retry_delay(response, 0), 60)

    # Backups

    def test_backup_is_made_once_a_day(self) -> None:
        storage.connect(self.database).close()
        config = {"backups": {"path": str(self.root / "backups"), "retention_days": 7}}
        main._daily_backup(config)
        main._daily_backup(config)
        made = list((self.root / "backups").glob("jobs-*.db"))
        self.assertEqual(len(made), 1)
        old = time.time() - 25 * 3600
        os.utime(made[0], (old, old))
        with patch.object(main.backup, "backup_database") as again:
            main._daily_backup(config)
        again.assert_called_once()

    def test_failed_backup_raises_an_alarm_but_not_an_error(self) -> None:
        storage.connect(self.database).close()
        with patch.object(
            main.backup, "backup_database", side_effect=OSError("disk full")
        ):
            main._daily_backup({"backups": {"path": str(self.root / "backups")}})
        self.telegram.assert_called_once()

    def test_disabled_backup_does_nothing(self) -> None:
        with patch.object(main.backup, "backup_database") as made:
            main._daily_backup({"backups": {"enabled": False}})
        made.assert_not_called()

    # Providers

    def test_a_provider_that_stays_down_is_reported_again_the_next_day(self) -> None:
        down = [{"provider": "linkedin", "failures": 9, "status": "failure"}]
        status = {"linkedin": {"status": "failure"}}
        with patch.object(
            scrape_state, "degraded_providers", side_effect=[down, [], []]
        ), patch.object(
            scrape_state, "evaluate_provider_alert_transitions", return_value=([], [])
        ), patch.object(scrape_state, "mark_provider_alert_sent"), patch.object(
            scrape_state, "known_degraded", return_value=["linkedin"]
        ):
            main._maybe_send_provider_alert({}, status)
            main._maybe_send_provider_alert({}, status)
            self.assertEqual(self.telegram.call_count, 1)
            main._alerted.clear()
            for marker in self.root.glob("alert-*.txt"):
                marker.write_text("2000-01-01")
            main._maybe_send_provider_alert({}, status)
        self.assertEqual(self.telegram.call_count, 2)
        self.assertIn("linkedin", self.telegram.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
