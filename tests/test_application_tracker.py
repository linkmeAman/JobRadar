"""Tests for application state, Telegram commands, and stale reminders."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from job_radar import application_tracker, dedupe, document_library, market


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

    def test_network_message_includes_the_referral_request(self) -> None:
        draft = {
            "short_message": "Hello.", "contacts": [], "people_search_url": None,
            "referrals": [
                {"name": "Dana Iyer", "relation": "friend", "message": "Hi Dana"}
            ],
        }
        with patch(
            "job_radar.market.set_triage",
            return_value={"job_id": self.job_id, "decision": "network_first"},
        ), patch(
            "job_radar.main.load_config", return_value={"resume": {}},
        ), patch(
            "job_radar.resume_profile.saved_skills", return_value=[]
        ), patch(
            "job_radar.outreach.draft", return_value=draft
        ), patch(
            "job_radar.application_tracker.notifier.send_text"
        ) as send_text:
            application_tracker._callback_reply(f"jr:network:{self.job_id[:12]}")

        send_text.assert_called_once_with(
            "Hello.\n\nYou know Dana Iyer (friend). You could send:\nHi Dana"
        )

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

    def test_failed_reply_does_not_repeat_or_block_updates(self) -> None:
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

        self.assertEqual(application_tracker.update_offset(), 71)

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

    def test_update_details_without_notes_succeeds(self) -> None:
        application_tracker.mark_applied(self.job_id)

        change = application_tracker.update_details(
            self.job_id[:12],
            channel="referral",
            interview_at="2026-07-10T10:00:00+00:00",
        )

        self.assertEqual(change.job_id, self.job_id)
        self.assertEqual(change.status, "submitted")
        connection = sqlite3.connect(application_tracker.DATABASE_PATH)
        try:
            application = connection.execute(
                "SELECT channel, interview_at, notes FROM applications"
                " WHERE job_id = ?",
                (self.job_id,),
            ).fetchone()
            event = connection.execute(
                """
                SELECT note FROM application_events
                WHERE job_id = ? AND event_type = 'details_updated'
                """,
                (self.job_id,),
            ).fetchone()
        finally:
            connection.close()
        self.assertEqual(
            application, ("referral", "2026-07-10T10:00:00+00:00", "")
        )
        self.assertEqual(event, (None,))

    def test_failed_long_text_job_import_does_not_advance_offset(self) -> None:
        updates = [
            {
                "update_id": 80,
                "message": {
                    "chat": {"id": 111},
                    "text": "Backend Engineer at Acme in Pune. " * 10,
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
            "job_radar.job_import.queue_telegram",
            side_effect=RuntimeError("db busy"),
        ):
            with self.assertRaisesRegex(RuntimeError, "db busy"):
                application_tracker.process_telegram_commands()

        self.assertIsNone(application_tracker.update_offset())


class PrepareTests(unittest.TestCase):
    """The Prepare button, with invented data and no network."""

    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        job = pd.DataFrame([{
            "title": "Backend Engineer", "company": "Acme", "site": "linkedin",
            "job_url": "https://jobs.example/1", "matched": True,
            "country_eligible": True, "match_score": 9,
            "description": "Python is required for this backend role. " * 4,
        }])
        self.resume = self.root / "documents" / "0a1b2c.pdf"
        self.resume.parent.mkdir()
        self.resume.write_bytes(b"%PDF-1.4 invented")
        self.config = {"resume": {"paths": [str(self.resume)]}}
        for target, name, value in (
            (dedupe, "DATABASE_PATH", self.root / "jobs.db"),
            (document_library, "DOCUMENTS_DIR", self.resume.parent),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        for name in ("send_document", "send_text", "answer_callback_query"):
            patcher = patch.object(
                application_tracker.notifier, name, autospec=True
            )
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        for target, value in (
            ("job_radar.main.load_config", self.config),
            ("job_radar.application_packets._resume_text", "Python services at work"),
            ("job_radar.notifier.get_credentials", ("123:token", "111")),
        ):
            patcher = patch(target, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        dedupe.filter_new(job)
        market.persist_evaluated(job, 1)
        self.job_id = dedupe.job_id_for(job.iloc[0])
        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        with connection:
            connection.execute(
                """INSERT INTO documents (document_id, original_name, stored_name,
                       media_type, content_hash, size_bytes, status, created_at,
                       updated_at)
                   VALUES ('d', 'Dana Iyer CV.pdf', '0a1b2c.pdf', 'application/pdf',
                           'x', 1, 'ready', 'now', 'now')"""
            )
        connection.close()

    def _tap(self) -> None:
        update = {
            "update_id": 5,
            "callback_query": {
                "id": "tap-1", "message": {"chat": {"id": 111}},
                "data": f"jr:apply:{self.job_id[:12]}",
            },
        }
        with patch.object(
            application_tracker.notifier, "fetch_updates", return_value=[update]
        ):
            application_tracker.process_telegram_commands()

    def _in_inbox(self) -> bool:
        return bool(market.today())

    def test_prepare_sends_resume_introduction_link_and_buttons_once(self) -> None:
        self._tap()
        self._tap()  # The same update, seen again.

        self.send_document.assert_called_once_with(
            "Dana Iyer CV.pdf", b"%PDF-1.4 invented"
        )
        self.send_text.assert_called_once()
        text = self.send_text.call_args.args[0]
        self.assertIn("I am applying for the Backend Engineer role at Acme.", text)
        self.assertIn("https://jobs.example/1", text)
        self.assertEqual(
            self.send_text.call_args.kwargs["reply_markup"]["inline_keyboard"],
            [[
                {"text": "🔗 Open job", "url": "https://jobs.example/1"},
                {
                    "text": "📝 I applied",
                    "callback_data": f"jr:applied:{self.job_id[:12]}",
                },
            ]],
        )
        self.assertFalse(self._in_inbox())

    def test_failed_preparation_keeps_the_job_and_says_why(self) -> None:
        self.config["resume"]["paths"] = [str(self.root / "gone.pdf")]
        self._tap()

        self.assertTrue(self._in_inbox())
        self.send_document.assert_not_called()
        self.assertIn(
            "existing application resume file is required",
            self.answer_callback_query.call_args.args[1],
        )

    def test_text_is_sent_when_the_pdf_cannot_be(self) -> None:
        self.send_document.side_effect = RuntimeError("upload failed")
        self._tap()
        text = self.send_text.call_args.args[0]
        self.assertIn("could not be sent", text)
        self.assertIn("I am applying", text)

    def test_tailored_resume_that_failed_its_checks_is_not_sent(self) -> None:
        name, content, note = application_tracker._packet_pdf(
            {"resume_checks": {"errors": ["no verified bullets"]},
             "resume_path": "/nowhere/tailored.pdf"},
            [str(self.resume)],
        )
        self.assertEqual((name, content), ("Dana Iyer CV.pdf", b"%PDF-1.4 invented"))
        self.assertIn("no verified bullets", note)
