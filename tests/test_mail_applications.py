"""Tests for recording applications from mail; all mails and names are invented."""

from __future__ import annotations

import io
import os
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from job_radar import (
    application_packets,
    application_tracker,
    dedupe,
    job_import,
    mail_applications,
    main,
    market,
    scrape_state,
)
from job_radar.sources import mail_alerts

from .test_job_import import CONFIG, PROFILE
from .test_mail_alerts import FakeIMAP

NOW = datetime.now(timezone.utc).replace(microsecond=0)
ACME = "Acme <no-reply@us.greenhouse-mail.io>"
THANKS = "Thank you for applying to Acme"
ROLE = "<p>We received your application for the Backend Engineer role.</p>"
REJECTION = "<p>Unfortunately, we will not be moving forward with your application.</p>"


def _mail(
    subject: str, html: str = ROLE, *, sender: str = ACME, days_ago: float = 0,
    number: int = 1,
) -> bytes:
    message = EmailMessage()
    domain = sender.strip("<>").rpartition("@")[2]
    message["Authentication-Results"] = (
        f"mx.google.com; dkim=pass; dmarc=pass (p=REJECT) header.from={domain}"
    )
    message["From"] = sender
    message["Date"] = format_datetime(NOW - timedelta(days=days_ago))
    message["Subject"] = subject
    message["Message-ID"] = f"<invented-{number}@mail.example>"
    message.set_content("Unused plain text.")
    message.add_alternative(html, subtype="html")
    return message.as_bytes()


class MailApplicationsTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        for patcher in (
            patch.object(dedupe, "DATABASE_PATH", root / "jobs.db"),
            patch.object(scrape_state, "DATABASE_PATH", root / "jobs.db"),
            patch.dict(os.environ, {
                "JOB_RADAR_LOCK_PATH": str(root / "run.lock"),
                "JOB_RADAR_SMTP_USER": "owner@mail.example",
                "JOB_RADAR_SMTP_PASSWORD": "abcd",
            }),
            patch.object(main, "load_config", return_value=CONFIG),
            patch.object(
                job_import.resume_profile, "load_or_refresh", return_value=PROFILE
            ),
            patch.object(main.environment, "load_env_file"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        telegram = patch.object(
            mail_applications.notifier, "send_text", autospec=True
        )
        self.send_text = telegram.start()
        self.addCleanup(telegram.stop)
        self.addCleanup(mail_alerts._pending_events.clear)
        self.addCleanup(mail_alerts._pending_replies.clear)
        self.addCleanup(setattr, mail_alerts, "_pending_state", None)

    def _job(
        self, number: int = 1, *, seen: bool = True, days_ago: int = 0, **fields
    ) -> str:
        job = pd.DataFrame([{
            "title": "Backend Engineer", "company": "Acme Pvt Ltd",
            "site": "ats:greenhouse", "country_eligible": True, "matched": seen,
            "job_url": f"https://boards.greenhouse.io/acme/jobs/{number}", **fields,
        }])
        market.persist_evaluated(job, 1, now=NOW - timedelta(days=days_ago))
        if seen:
            dedupe.filter_new(job)
        return dedupe.job_id_for(job.iloc[0])

    def _read(self, *mails: bytes) -> list[dict]:
        fake = FakeIMAP(dict(enumerate(mails, start=1)))
        with patch.object(mail_alerts.imaplib, "IMAP4_SSL", return_value=fake):
            jobs = mail_alerts.scrape({"max_posting_age_days": 14}, object(), 9)
        self.jobs = jobs
        return mail_alerts.pending_events()

    def _process(self, *mails: bytes) -> list[str]:
        """Handle mails like a run does and return the messages sent."""
        self.send_text.reset_mock()
        mail_applications.process(self._read(*mails))
        return [call.args[0] for call in self.send_text.call_args_list]

    def _rows(self, sql: str) -> list[tuple]:
        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            return connection.execute(sql).fetchall()
        finally:
            connection.close()

    def _applications(self) -> list[tuple]:
        return self._rows("SELECT job_id, status, channel, applied_at FROM applications")

    def test_one_match_is_recorded_with_the_mail_date_and_provider(self) -> None:
        job_id = self._job()
        (text,) = self._process(_mail(THANKS, days_ago=2))

        sent = (NOW - timedelta(days=2)).isoformat()
        self.assertEqual(
            self._applications(), [(job_id, "submitted", "greenhouse", sent)]
        )
        self.assertIn("Backend Engineer — Acme", text)
        self.assertTrue(self.jobs.empty, "hiring systems never add job rows")
        self.assertTrue(dedupe.pending_notifications().empty)

    def test_exact_link_matches_without_a_title(self) -> None:
        job_id = self._job(7, title="Platform Engineer")
        self._job(8)
        link = '<a href="https://boards.greenhouse.io/acme/jobs/7?utm_source=x">Job</a>'
        self._process(_mail(THANKS, f"<p>We received your application.</p>{link}"))
        self.assertEqual([row[0] for row in self._applications()], [job_id])

    def test_link_to_a_similar_job_is_not_the_application(self) -> None:
        self._job(7, title="Data Engineer")
        links = "".join(
            f'<a href="https://boards.greenhouse.io/acme/jobs/{number}">Job</a>'
            for number in (6, 7)
        )
        (text,) = self._process(_mail(THANKS, f"<p>Application received.</p>{links}"))
        self.assertIn("not clear", text)
        self.assertEqual(self._applications(), [])

    def test_linkedin_receipt_uses_its_own_job_card(self) -> None:
        self._job(site="linkedin", job_url="https://www.linkedin.com/jobs/view/2",
                  title="Data Engineer", company="Globex")
        html = (
            "<table><tr><td><a href='https://www.linkedin.com/comm/jobs/view/1?t=x'>"
            "Backend Engineer</a></td></tr><tr><td>Acme · Pune</td></tr></table>"
            "<h2>Similar jobs</h2><table><tr><td>"
            "<a href='https://www.linkedin.com/comm/jobs/view/2'>Data Engineer</a></td>"
            "</tr><tr><td>Globex · Pune</td></tr></table>"
        )
        self._process(_mail(
            "Dana, your application was sent to Acme", html,
            sender="LinkedIn <jobs-noreply@linkedin.com>",
        ))
        ((_, status, channel, _),) = self._applications()
        self.assertEqual((status, channel), ("submitted", "linkedin"))
        self.assertEqual(
            self._rows("""SELECT m.title, m.job_url FROM applications a
                          JOIN market_jobs m ON m.job_id = a.job_id"""),
            [("Backend Engineer", "https://www.linkedin.com/jobs/view/1")],
        )

    def test_unknown_job_is_added_quietly(self) -> None:
        with patch.object(job_import, "_run_automations") as automations, patch.object(
            application_packets, "create_packet"
        ) as prepare:
            self._process(_mail(THANKS))
        automations.assert_not_called()
        prepare.assert_not_called()
        self.assertEqual(
            self._rows("""SELECT s.title, s.company, s.site, a.status
                          FROM applications a JOIN seen_jobs s ON s.job_id = a.job_id"""),
            [("Backend Engineer", "Acme", "manual", "submitted")],
        )
        self.assertTrue(dedupe.pending_notifications().empty)
        self.assertEqual(market.today(), [])

    def test_job_that_did_not_match_the_rules_can_still_be_recorded(self) -> None:
        job_id = self._job(seen=False)
        self._process(_mail(THANKS))
        self.assertEqual([row[0] for row in self._applications()], [job_id])
        self.assertTrue(dedupe.pending_notifications().empty)

    def test_unclear_mails_ask_once_and_record_nothing(self) -> None:
        self._job(1)
        self._job(2)
        self._job(3, title="Backend Engineer (Remote)", company="Globex")
        self._job(4, company="Initech", days_ago=200)
        cases = {
            "2 stored jobs match": _mail(THANKS, number=1),
            "title is not clear": _mail(
                "Thank you for applying to Umbrella", "<p>Hello</p>", number=2
            ),
            "looks similar": _mail("Thank you for applying to Globex", number=3),
            "looks similar, not": _mail("Thank you for applying to Initech", number=4),
            "sender does not name": _mail(
                "We received your application",
                "<p>Thank you for your interest in Engineering and for applying for the"
                " Data Engineer role.</p>", number=6,
            ),
            "may not be a finished": _mail(
                THANKS, ROLE + "<p>Please complete your application.</p>", number=5
            ),
        }
        for reason, mail in cases.items():
            with self.subTest(reason=reason):
                (text,) = self._process(mail)
                self.assertIn(reason, text)
                self.assertIn("https://mail.google.com/", text)
                self.assertEqual(self._process(mail), [])
        self.assertEqual(self._applications(), [])

    def test_receipt_never_moves_an_application_back(self) -> None:
        job_id = self._job()
        self._process(_mail(THANKS, days_ago=3))
        for status in ("recruiter_screen", "technical_interview", "offer", "rejected"):
            application_tracker.set_status(job_id, status)
            before = self._applications()
            self.assertEqual(self._process(_mail(THANKS, number=len(status))), [])
            self.assertEqual(self._applications(), before)

    def test_company_receipt_after_a_recorded_application_is_not_a_question(self) -> None:
        application_tracker.mark_applied(self._job())
        self.assertEqual(self._process(_mail(THANKS, "<p>Hello Dana</p>")), [])
        (text,) = self._process(_mail(THANKS, "<p>Hello</p>", days_ago=9, number=2))
        self.assertIn("not clear", text)

    def test_reading_the_same_mail_twice_changes_nothing(self) -> None:
        self._job()
        self._process(_mail(THANKS))
        before = self._rows("SELECT * FROM applications"), self._rows(
            "SELECT * FROM application_events"
        )
        self.assertEqual(self._process(_mail(THANKS)), [])
        # A crash after recording and before the mail was marked as handled.
        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        with connection:
            connection.execute("DELETE FROM runtime_state WHERE key LIKE 'mail_event:%'")
        connection.close()
        self.assertEqual(self._process(_mail(THANKS)), [])
        self.assertEqual(before, (
            self._rows("SELECT * FROM applications"),
            self._rows("SELECT * FROM application_events"),
        ))

    def test_rejection_suggests_and_changes_only_after_the_tap(self) -> None:
        job_id = self._job()
        application_tracker.mark_applied(job_id, now=NOW - timedelta(days=5))
        (text,) = self._process(_mail(THANKS, REJECTION))

        self.assertIn("Backend Engineer — Acme", text)
        self.assertEqual(self._applications()[0][1], "submitted")
        ((button,),) = self.send_text.call_args.kwargs["reply_markup"]["inline_keyboard"]
        self.assertLessEqual(len(button["callback_data"].encode()), 64)
        self.assertIn(
            "rejected", application_tracker._callback_reply(button["callback_data"])
        )
        self.assertEqual(self._applications()[0][1], "rejected")
        # An older button must not reopen it.
        reply = application_tracker._callback_reply(
            f"jr:stage_technical_interview:{job_id[:12]}"
        )
        self.assertIn("Not changed", reply)
        self.assertEqual(self._applications()[0][1], "rejected")

    def test_interview_without_one_application_is_listed_as_a_reply(self) -> None:
        mail = _mail("Next steps", "<p>We would like to invite you to a short call.</p>")
        self.assertEqual(self._process(mail), [])
        (text,) = mail_alerts.format_replies()
        self.assertIn("Next steps", text)

        application_tracker.mark_applied(self._job())
        self.assertEqual(len(self._process(mail)), 1)
        self.assertEqual(mail_alerts.format_replies(), [], "one message for one mail")

    def test_personal_answer_is_shown_and_not_filed_as_a_receipt(self) -> None:
        self._job()
        self.assertEqual(self._read(_mail("Re: " + THANKS)), [])
        self.assertEqual(len(mail_alerts.format_replies()), 1)

    def test_board_digest_is_not_an_application(self) -> None:
        self.assertEqual(self._read(_mail(
            "5 new jobs for Backend Engineer", ROLE, sender="x@linkedin.com"
        )), [])

    def test_one_odd_mail_is_asked_about_and_does_not_stop_the_others(self) -> None:
        event = {
            "key": "k1", "subject": "Thank you", "link": "", "kind": "confirmation",
            "provider": "greenhouse",
        }
        with patch.object(
            mail_applications, "decide", side_effect=[ValueError("odd"), KeyError("at")]
        ), patch.object(mail_applications.notifier, "send_text") as sent:
            mail_applications.process([event, {**event, "key": "k2"}])
            mail_applications.process([event])
        self.assertEqual(sent.call_count, 2)
        self.assertIn("Nothing was recorded", sent.call_args.args[0])

    def test_position_is_kept_until_every_message_is_delivered(self) -> None:
        self._read(_mail(THANKS, "<p>Hello</p>"))
        self.send_text.side_effect = RuntimeError("Telegram is down")
        with self.assertRaises(RuntimeError):
            mail_applications.process(mail_alerts.pending_events())
        self.assertIsNotNone(mail_alerts._pending_state)
        self.send_text.side_effect = None
        self.assertEqual(len(self._process(_mail(THANKS, "<p>Hello</p>"))), 1)

    def test_run_commits_the_position_after_the_events(self) -> None:
        self._job()
        events = self._read(_mail(THANKS))
        self.assertTrue(events)
        order = []
        real = mail_applications._record
        with patch.object(
            mail_applications, "_record",
            side_effect=lambda *args: order.append("stored") or real(*args),
        ), patch.object(
            scrape_state, "set_runtime_value",
            side_effect=lambda key, _value: order.append(key.partition(":")[0]),
        ):
            mail_applications.process(events)
            mail_alerts.commit_uids()
        self.assertEqual(order, ["stored", "mail_event", "mail_alerts_uid"])

    def _command(self, *arguments: str, mails: list[bytes]) -> tuple[str, FakeIMAP]:
        fake = FakeIMAP(dict(enumerate(mails, start=1)))
        output = io.StringIO()
        with patch.object(
            mail_alerts.imaplib, "IMAP4_SSL", return_value=fake
        ), redirect_stdout(output):
            main.main(["--record-mail-applications", "120", *arguments])
        return output.getvalue(), fake

    def test_command_counts_then_sends_one_summary(self) -> None:
        job_id = self._job(days_ago=100)
        mails = [
            _mail(THANKS, days_ago=99, number=1),
            _mail(THANKS, REJECTION, days_ago=80, number=2),
            _mail("Thank you for applying to Globex", days_ago=70, number=3),
            _mail("Thank you for applying to Globex", days_ago=70, number=4),
            _mail("Thank you for applying to Umbrella", "<p>Hi</p>", number=5),
        ]
        before = self._rows("SELECT * FROM runtime_state")
        output, fake = self._command("--dry-run", mails=mails)

        self.assertIn("provider=greenhouse record=1", output)
        self.assertIn("provider=greenhouse add=1", output)
        self.assertIn("provider=greenhouse ask=1", output)
        for private in ("Acme", "Globex", "Umbrella", "Engineer"):
            self.assertNotIn(private, output)
        self.assertEqual(self._applications(), [])
        self.assertEqual(self._rows("SELECT * FROM runtime_state"), before)
        self.send_text.assert_not_called()
        self.assertIn(("select", "INBOX", True), fake.calls)

        self._command(mails=mails)
        self.send_text.assert_called_once()
        text = self.send_text.call_args.args[0]
        self.assertIn("2 recorded, 1 already known, 1 unclear, 1 with news", text)
        self.assertLess(len(text), 4096)
        self.assertEqual(self._applications()[0][:2], (job_id, "submitted"))
        self.assertEqual(
            self._rows("SELECT 1 FROM runtime_state WHERE key LIKE 'mail_alerts_uid%'"),
            [], "the normal mail position must not move",
        )
        output, _fake = self._command(mails=mails)
        self.assertEqual(
            output, "mail_applications provider=greenhouse handled_before=5\n"
        )

    def test_long_summary_leaves_the_rest_for_the_next_call(self) -> None:
        mails = [
            _mail(f"Thank you for applying to Umbrella {'x' * 100}", "<p>Hi</p>",
                  number=number)
            for number in range(40)
        ]
        self._command(mails=mails)
        text = self.send_text.call_args.args[0]
        self.assertLess(len(text), 4096)
        self.assertIn("more: run the command again", text)
        with patch.object(mail_alerts.imaplib, "IMAP4_SSL", return_value=FakeIMAP(
            dict(enumerate(mails, start=1))
        )):
            counts = mail_applications.backfill(120, dry_run=True)
        self.assertGreater(counts["greenhouse", "handled_before"], 0)
        self.assertGreater(counts["greenhouse", "ask"], 0)

    def test_days_are_limited(self) -> None:
        for days in ("0", "181"):
            with self.assertRaises(SystemExit), patch("sys.stderr", io.StringIO()):
                main.main(["--record-mail-applications", days])

    def test_every_mail_provider_is_a_valid_channel(self) -> None:
        providers = {*mail_alerts._DOMAINS.values(), *mail_alerts._HIRING_DOMAINS.values()}
        self.assertLessEqual(providers, application_tracker.VALID_CHANNELS)

    def test_progress_email_does_not_match_wrong_company_via_footer_link(self) -> None:
        acme_id = self._job(1)
        application_tracker.mark_applied(acme_id, now=NOW - timedelta(days=5))
        html = (
            "<p>Unfortunately, we will not be moving forward with your application"
            " to Globex.</p>"
            "<h2>Similar jobs</h2>"
            '<a href="https://boards.greenhouse.io/acme/jobs/1">Backend Engineer</a>'
        )
        mail = _mail(
            "Update from Globex",
            html,
            sender="Globex <no-reply@us.greenhouse-mail.io>",
        )

        self.assertEqual(self._process(mail), [])
        (reply_text,) = mail_alerts.format_replies()
        self.assertIn("Update from Globex", reply_text)

    def test_progress_email_ignores_planned_applications(self) -> None:
        submitted_id = self._job(1, title="Backend Engineer")
        planned_id = self._job(2, title="Platform Engineer")
        application_tracker.mark_applied(submitted_id, now=NOW - timedelta(days=5))
        application_tracker.mark_applied(planned_id, now=NOW - timedelta(days=5))
        application_tracker.set_status(
            planned_id, "planned", now=NOW - timedelta(days=5)
        )

        (text,) = self._process(_mail(THANKS, REJECTION))

        self.assertIn("Backend Engineer — Acme", text)
        keyboard = self.send_text.call_args.kwargs["reply_markup"]["inline_keyboard"]
        ((button,),) = keyboard
        self.assertEqual(
            button["callback_data"], f"jr:stage_rejected:{submitted_id[:12]}"
        )


if __name__ == "__main__":
    unittest.main()
