"""Tests for application state, Telegram commands, and stale reminders."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from job_radar import application_tracker, dedupe


class ApplicationTrackerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_dedupe_path = dedupe.DATABASE_PATH
        self.original_tracker_path = application_tracker.DATABASE_PATH
        database = Path(self.temporary_directory.name) / "jobs.db"
        dedupe.DATABASE_PATH = database
        application_tracker.DATABASE_PATH = database
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "company": "Acme",
                    "site": "google",
                    "job_url": "https://example.test/jobs/1",
                    "match_reasons": "backend, python, fastapi",
                }
            ]
        )
        dedupe.filter_new(jobs)
        self.job_id = str(dedupe.pending_notifications().iloc[0]["job_id"])

    def tearDown(self) -> None:
        dedupe.DATABASE_PATH = self.original_dedupe_path
        application_tracker.DATABASE_PATH = self.original_tracker_path
        self.temporary_directory.cleanup()

    def test_applied_is_idempotent_and_creates_feedback(self) -> None:
        first_time = datetime(2026, 7, 1, tzinfo=timezone.utc)
        later = first_time + timedelta(days=2)

        first = application_tracker.mark_applied(
            self.job_id[:12], now=first_time
        )
        second = application_tracker.mark_applied(
            self.job_id[:12], now=later
        )

        self.assertTrue(first.created)
        self.assertFalse(second.created)
        connection = sqlite3.connect(application_tracker.DATABASE_PATH)
        try:
            application = connection.execute(
                """
                SELECT applied_at, status, last_contact
                FROM applications WHERE job_id = ?
                """,
                (self.job_id,),
            ).fetchone()
            feedback = connection.execute(
                "SELECT label FROM job_feedback WHERE job_id = ?",
                (self.job_id,),
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(
            application,
            (first_time.isoformat(), "submitted", first_time.isoformat()),
        )
        self.assertEqual(feedback, ("applied",))

    def test_contact_and_status_control_stale_followups(self) -> None:
        applied_at = datetime(2026, 7, 1, tzinfo=timezone.utc)
        check_time = applied_at + timedelta(days=8)
        application_tracker.mark_applied(self.job_id, now=applied_at)

        stale = application_tracker.stale_applications(7, now=check_time)
        self.assertEqual([item["job_id"] for item in stale], [self.job_id])

        application_tracker.mark_contacted(
            self.job_id[:12], now=check_time
        )
        self.assertEqual(
            application_tracker.stale_applications(7, now=check_time), []
        )

        application_tracker.set_status(
            self.job_id[:12], "interview", now=check_time
        )
        later = check_time + timedelta(days=8)
        self.assertEqual(
            len(application_tracker.stale_applications(7, now=later)), 1
        )
        application_tracker.set_status(
            self.job_id[:12], "rejected", now=later
        )
        self.assertEqual(
            application_tracker.stale_applications(
                7, now=later + timedelta(days=8)
            ),
            [],
        )

    def test_commands_use_authorized_chat_and_persist_offset(self) -> None:
        updates = [
            {
                "update_id": 40,
                "message": {
                    "chat": {"id": 111},
                    "text": f"/applied {self.job_id[:12]}",
                },
            },
            {
                "update_id": 41,
                "message": {
                    "chat": {"id": 222},
                    "text": f"/applied {self.job_id[:12]}",
                },
            },
        ]
        replies: list[str] = []
        with patch(
            "job_radar.application_tracker.notifier.get_credentials",
            return_value=("123:token", "111"),
        ), patch(
            "job_radar.application_tracker.notifier.fetch_updates",
            return_value=updates,
        ) as fetch, patch(
            "job_radar.application_tracker.notifier.send_text",
            side_effect=replies.append,
        ):
            processed = application_tracker.process_telegram_commands()

        self.assertEqual(processed, 1)
        self.assertEqual(len(replies), 1)
        self.assertIn("Application saved", replies[0])
        self.assertEqual(application_tracker.update_offset(), 42)
        fetch.assert_called_once_with(offset=None)

    def test_inline_feedback_callback_uses_authorized_chat(self) -> None:
        updates = [
            {
                "update_id": 50,
                "callback_query": {
                    "id": "callback-1",
                    "message": {"chat": {"id": 111}},
                    "data": f"jr:irrelevant:{self.job_id[:12]}",
                },
            },
            {
                "update_id": 51,
                "callback_query": {
                    "id": "callback-2",
                    "message": {"chat": {"id": 222}},
                    "data": f"jr:relevant:{self.job_id[:12]}",
                },
            },
        ]
        replies: list[tuple[str, str]] = []
        with patch(
            "job_radar.application_tracker.notifier.get_credentials",
            return_value=("123:token", "111"),
        ), patch(
            "job_radar.application_tracker.notifier.fetch_updates",
            return_value=updates,
        ), patch(
            "job_radar.application_tracker.notifier.answer_callback_query",
            side_effect=lambda callback_id, text: replies.append((callback_id, text)),
        ):
            processed = application_tracker.process_telegram_commands()

        self.assertEqual(processed, 1)
        self.assertEqual(replies[0][0], "callback-1")
        self.assertIn("irrelevant", replies[0][1])
        self.assertEqual(application_tracker.update_offset(), 52)
        connection = sqlite3.connect(application_tracker.DATABASE_PATH)
        try:
            label = connection.execute(
                "SELECT label FROM job_feedback WHERE job_id = ?",
                (self.job_id,),
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(label, "irrelevant")

    def test_new_job_commands_and_buttons_use_existing_workflow(self) -> None:
        self.assertIn("/saved", application_tracker._command_reply("/help"))
        draft = {
            "short_message": "Hello, I saw the role.",
            "contacts": ["founder@acme.test", "hiring@acme.test"],
            "people_search_url": "https://www.linkedin.com/search/?q=acme",
        }

        with patch(
            "job_radar.market.set_triage",
            return_value={"job_id": self.job_id, "decision": "network_first"},
        ) as set_triage, patch(
            "job_radar.main.load_config",
            return_value={"resume": {"cache_path": "data/profile.json"}},
        ), patch(
            "job_radar.resume_profile.saved_skills", return_value=["python"]
        ) as saved_skills, patch(
            "job_radar.outreach.draft", return_value=draft
        ) as draft_message, patch(
            "job_radar.application_tracker.notifier.send_text"
        ) as send_text:
            network_reply = application_tracker._callback_reply(
                f"jr:network:{self.job_id[:12]}"
            )

        self.assertIn("Networking-first saved", network_reply or "")
        set_triage.assert_called_once_with(
            self.job_id[:12], "network_first", actor="telegram"
        )
        saved_skills.assert_called_once_with("data/profile.json")
        draft_message.assert_called_once_with(self.job_id[:12], ["python"])
        send_text.assert_called_once_with(
            "Hello, I saw the role.\n"
            "founder@acme.test\n"
            "hiring@acme.test\n"
            "https://www.linkedin.com/search/?q=acme"
        )

    def test_network_message_omits_missing_people_search_url(self) -> None:
        draft = {
            "short_message": "Hello.",
            "contacts": ["founder@acme.test"],
            "people_search_url": None,
        }
        with patch(
            "job_radar.market.set_triage",
            return_value={"job_id": self.job_id, "decision": "network_first"},
        ), patch(
            "job_radar.main.load_config",
            return_value={"resume": {}},
        ), patch(
            "job_radar.resume_profile.saved_skills", return_value=[]
        ), patch(
            "job_radar.outreach.draft", return_value=draft
        ), patch(
            "job_radar.application_tracker.notifier.send_text"
        ) as send_text:
            application_tracker._callback_reply(f"jr:network:{self.job_id[:12]}")

        send_text.assert_called_once_with("Hello.\nfounder@acme.test")

    def test_old_callback_falls_back_to_plain_message_and_advances(self) -> None:
        updates = [
            {
                "update_id": 60,
                "callback_query": {
                    "id": "old-callback",
                    "message": {"chat": {"id": 111}},
                    "data": f"jr:irrelevant:{self.job_id[:12]}",
                },
            },
            {
                "update_id": 61,
                "callback_query": {
                    "id": "new-callback",
                    "message": {"chat": {"id": 111}},
                    "data": f"jr:relevant:{self.job_id[:12]}",
                },
            },
        ]
        messages: list[str] = []
        answers: list[str] = []

        def answer(callback_id: str, text: str) -> None:
            if callback_id == "old-callback":
                raise RuntimeError("too old")
            answers.append(callback_id)

        with patch(
            "job_radar.application_tracker.notifier.get_credentials",
            return_value=("123:token", "111"),
        ), patch(
            "job_radar.application_tracker.notifier.fetch_updates",
            return_value=updates,
        ), patch(
            "job_radar.application_tracker.notifier.answer_callback_query",
            side_effect=answer,
        ), patch(
            "job_radar.application_tracker.notifier.send_text",
            side_effect=messages.append,
        ):
            processed = application_tracker.process_telegram_commands()

        self.assertEqual(processed, 2)
        self.assertEqual(answers, ["new-callback"])
        self.assertEqual(len(messages), 1)
        self.assertIn("irrelevant", messages[0])
        self.assertEqual(application_tracker.update_offset(), 62)

    def test_old_callback_fallback_send_failure_still_retries_update(self) -> None:
        updates = [
            {
                "update_id": 70,
                "callback_query": {
                    "id": "old-callback",
                    "message": {"chat": {"id": 111}},
                    "data": f"jr:irrelevant:{self.job_id[:12]}",
                },
            }
        ]
        with patch(
            "job_radar.application_tracker.notifier.get_credentials",
            return_value=("123:token", "111"),
        ), patch(
            "job_radar.application_tracker.notifier.fetch_updates",
            return_value=updates,
        ), patch(
            "job_radar.application_tracker.notifier.answer_callback_query",
            side_effect=RuntimeError("too old"),
        ), patch(
            "job_radar.application_tracker.notifier.send_text",
            side_effect=RuntimeError("send failed"),
        ):
            with self.assertRaisesRegex(RuntimeError, "send failed"):
                application_tracker.process_telegram_commands()

        self.assertIsNone(application_tracker.update_offset())

    def test_stale_summary_is_sent_only_once_per_interval(self) -> None:
        applied_at = datetime(2026, 7, 1, tzinfo=timezone.utc)
        check_time = applied_at + timedelta(days=8)
        application_tracker.mark_applied(self.job_id, now=applied_at)
        messages: list[str] = []
        settings = {
            "enabled": True,
            "stale_after_days": 7,
            "reminder_interval_hours": 24,
            "max_reminders_per_message": 10,
        }

        with patch(
            "job_radar.application_tracker.notifier.send_text",
            side_effect=messages.append,
        ):
            first = application_tracker.maybe_send_stale_reminder(
                settings, now=check_time
            )
            second = application_tracker.maybe_send_stale_reminder(
                settings, now=check_time + timedelta(hours=1)
            )

        self.assertEqual(first, 1)
        self.assertEqual(second, 0)
        self.assertEqual(len(messages), 1)
        self.assertIn("Backend Engineer", messages[0])
        self.assertIn(self.job_id[:12], messages[0])
        self.assertIn(
            'Follow-up: "Hello, I applied for the Backend Engineer role at Acme '
            'and I am still interested. Is there an update on the timeline?"',
            messages[0],
        )

    def test_run_automation_sends_only_the_reminder(self) -> None:
        settings = {"enabled": True, "stale_after_days": 7}
        with patch(
            "job_radar.application_tracker.process_telegram_commands"
        ) as commands, patch(
            "job_radar.application_tracker.maybe_send_stale_reminder",
            return_value=1,
        ) as reminder:
            result = application_tracker.run_automation(settings)

        self.assertEqual(result, 1)
        commands.assert_not_called()
        reminder.assert_called_once_with(settings)
