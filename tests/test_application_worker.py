"""Tests for the long-running application worker loop."""

from __future__ import annotations

import sqlite3
import unittest
from unittest.mock import patch

from job_radar import application_worker


class _Stop(Exception):
    pass


class ApplicationWorkerTests(unittest.TestCase):
    def setUp(self) -> None:
        patcher = patch("job_radar.application_worker.threading.Thread")
        self.thread = patcher.start()
        self.addCleanup(patcher.stop)

    def test_imports_run_in_one_background_thread(self) -> None:
        with patch(
            "job_radar.application_worker.environment.load_env_file"
        ), patch(
            "job_radar.application_worker.load_config", side_effect=_Stop
        ), patch(
            "job_radar.application_worker.RunWatchdog.check"
        ), patch(
            "job_radar.application_worker.logging.exception"
        ), patch(
            "job_radar.application_worker.time.sleep", side_effect=[None, _Stop]
        ):
            with self.assertRaises(_Stop):
                application_worker.run_forever()
        self.thread.assert_called_once_with(
            target=application_worker.job_import.run_telegram_imports,
            name="telegram-imports", daemon=True,
        )
        self.thread.return_value.start.assert_called_once_with()

    def test_enabled_settings_process_commands_and_log_count(self) -> None:
        config = {"applications": {"enabled": True}, "resume": {}}
        with patch(
            "job_radar.application_worker.environment.load_env_file"
        ), patch(
            "job_radar.application_worker.load_config", return_value=config
        ), patch(
            "job_radar.application_worker.RunWatchdog.check"
        ), patch(
            "job_radar.application_worker.auto_apply.process_one",
            return_value=None,
        ) as process_one, patch(
            "job_radar.application_worker.application_tracker.process_telegram_commands",
            return_value=3,
        ) as process_commands, patch(
            "job_radar.application_worker.logging.info"
        ) as log_info, patch(
            "job_radar.application_worker.time.sleep", side_effect=_Stop
        ):
            with self.assertRaises(_Stop):
                application_worker.run_forever()

        process_commands.assert_called_once_with()
        process_one.assert_called_once_with({"enabled": True, "resume": {}})
        log_info.assert_any_call("application_commands=%d", 3)

    def test_disabled_settings_skip_command_polling(self) -> None:
        config = {"applications": {"enabled": False}, "resume": {}}
        with patch(
            "job_radar.application_worker.environment.load_env_file"
        ), patch(
            "job_radar.application_worker.load_config", return_value=config
        ), patch(
            "job_radar.application_worker.RunWatchdog.check"
        ), patch(
            "job_radar.application_worker.auto_apply.process_one",
            return_value=None,
        ) as process_one, patch(
            "job_radar.application_worker.application_tracker.process_telegram_commands"
        ) as process_commands, patch(
            "job_radar.application_worker.time.sleep", side_effect=_Stop
        ):
            with self.assertRaises(_Stop):
                application_worker.run_forever()

        process_commands.assert_not_called()
        process_one.assert_called_once()

    def test_zero_processed_commands_are_not_logged_as_count(self) -> None:
        config = {"applications": {"enabled": True}, "resume": {}}
        with patch(
            "job_radar.application_worker.environment.load_env_file"
        ), patch(
            "job_radar.application_worker.load_config", return_value=config
        ), patch(
            "job_radar.application_worker.RunWatchdog.check"
        ), patch(
            "job_radar.application_worker.auto_apply.process_one",
            return_value=None,
        ), patch(
            "job_radar.application_worker.application_tracker.process_telegram_commands",
            return_value=0,
        ), patch(
            "job_radar.application_worker.logging.info"
        ) as log_info, patch(
            "job_radar.application_worker.time.sleep", side_effect=_Stop
        ):
            with self.assertRaises(_Stop):
                application_worker.run_forever()

        for call in log_info.call_args_list:
            self.assertNotEqual(call.args[0], "application_commands=%d")

    def test_command_failure_does_not_stop_loop_or_queue_work(self) -> None:
        for error in (
            RuntimeError("old callback"),
            ValueError("bad update"),
            sqlite3.OperationalError("locked"),
        ):
            with self.subTest(error=type(error).__name__):
                config = {"applications": {"enabled": True}, "resume": {}}
                with patch(
                    "job_radar.application_worker.environment.load_env_file"
                ), patch(
                    "job_radar.application_worker.load_config",
                    return_value=config,
                ), patch(
                    "job_radar.application_worker.RunWatchdog.check"
                ), patch(
                    "job_radar.application_worker.auto_apply.process_one",
                    return_value=None,
                ) as process_one, patch(
                    "job_radar.application_worker.application_tracker.process_telegram_commands",
                    side_effect=[error, 1],
                ) as process_commands, patch(
                    "job_radar.application_worker.logging.error"
                ) as log_error, patch(
                    "job_radar.application_worker.logging.info"
                ) as log_info, patch(
                    "job_radar.application_worker.time.sleep",
                    side_effect=[None, _Stop],
                ):
                    with self.assertRaises(_Stop):
                        application_worker.run_forever()

                self.assertEqual(process_commands.call_count, 2)
                self.assertEqual(process_one.call_count, 2)
                log_error.assert_called_once_with(
                    "application_commands=failed error=%s", error
                )
                log_info.assert_any_call("application_commands=%d", 1)


if __name__ == "__main__":
    unittest.main()
