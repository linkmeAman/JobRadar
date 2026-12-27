"""Offline tests for readonly job-alert mailbox ingestion."""

from __future__ import annotations

import json
import os
import ssl
import unittest
from email.message import EmailMessage
from unittest.mock import patch

from job_radar import dedupe, scrape_state
from job_radar.sources import mail_alerts


def _message(
    sender: str,
    html: str,
    date: str = "Sat, 27 Dec 2026 15:30:00 +0530",
    subject: str = "Synthetic alert",
) -> bytes:
    message = EmailMessage()
    domain = sender.strip("<>").rpartition("@")[2]
    message["Authentication-Results"] = (
        f"mx.google.com; dkim=pass; dmarc=pass (p=REJECT) header.from={domain}"
    )
    message["From"] = sender
    message["To"] = "owner@example.test"
    message["Date"] = date
    message["Subject"] = subject
    message["Message-ID"] = "<synthetic-1@example.test>"
    message.set_content("Plain text is intentionally ignored.")
    message.add_alternative(html, subtype="html")
    return message.as_bytes()


class FakeIMAP:
    def __init__(
        self,
        messages: dict[int, bytes],
        *,
        search_uids: list[int] | None = None,
        sizes: dict[int, int] | None = None,
    ) -> None:
        self.messages = messages
        self.search_uids = search_uids or list(messages)
        self.sizes = sizes or {}
        self.calls: list[tuple[object, ...]] = []
        self.logged_out = False

    def login(self, user: str, password: str):
        self.calls.append(("login", user, password))
        return "OK", [b"logged in"]

    def select(self, mailbox: str, readonly: bool = False):
        self.calls.append(("select", mailbox, readonly))
        return "OK", [str(len(self.messages)).encode()]

    def response(self, code: str):
        self.calls.append(("response", code))
        return code, [b"777"]

    def uid(self, command: str, *args: object):
        self.calls.append(("uid", command, *args))
        if command == "search":
            return "OK", [b" ".join(str(uid).encode() for uid in self.search_uids)]
        uid = int(str(args[0]))
        query = str(args[1])
        if query == "(RFC822.SIZE)":
            size = self.sizes.get(uid, len(self.messages[uid]))
            return "OK", [f"{uid} (RFC822.SIZE {size})".encode()]
        if query == "(BODY.PEEK[])":
            return "OK", [(f"{uid} (BODY[]".encode(), self.messages[uid]), b")"]
        raise AssertionError(f"unexpected IMAP query: {query}")

    def logout(self):
        self.calls.append(("logout",))
        self.logged_out = True
        return "BYE", [b"logged out"]


class MailAlertsTests(unittest.TestCase):
    def setUp(self) -> None:
        mail_alerts._pending_state = None
        mail_alerts._pending_replies.clear()
        self.environment = patch.dict(
            os.environ,
            {
                "JOB_RADAR_SMTP_USER": " owner@example.test ",
                "JOB_RADAR_SMTP_PASSWORD": "abcd efgh ijkl mnop",
            },
            clear=False,
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.addCleanup(setattr, mail_alerts, "_pending_state", None)

    def _scrape(self, fake: FakeIMAP, saved: str | None = None):
        imap = patch.object(
            mail_alerts.imaplib,
            "IMAP4_SSL",
            autospec=True,
            return_value=fake,
        )
        state = patch.object(
            scrape_state,
            "get_runtime_value",
            autospec=True,
            return_value=saved,
        )
        with imap as create_imap, state:
            result = mail_alerts.scrape(
                {"max_posting_age_days": 14}, object(), timeout=19
            )
        create_imap.assert_called_once()
        self.assertEqual(create_imap.call_args.args, ("imap.gmail.com", 993))
        context = create_imap.call_args.kwargs["ssl_context"]
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        return result

    def test_canonicalizes_supported_alert_links_and_uses_best_title(self) -> None:
        linkedin = _message(
            "LinkedIn Jobs <jobs@alerts.linkedin.com>",
            """
            <table><tr><td>
              <a href="https://www.linkedin.com/comm/jobs/view/123?trk=email">View job</a>
              <a href="https://www.linkedin.com/jobs/view/123?ref=email">Remote Backend Engineer</a>
              <span>Example Labs</span><span>Remote, India</span>
            </td></tr></table>
            """,
        )
        naukri_target = (
            "https%3A%2F%2Fwww.naukri.com%2Fjob-listings-python-engineer-"
            "example-bengaluru-123%3Fsrc%3Demail"
        )
        naukri = _message(
            "Naukri <jobs@naukri.com>",
            f'<table><tr><td><a href="https://alerts.naukri.com/click?url={naukri_target}">Python Engineer</a><span>Acme</span><span>Bengaluru</span></td></tr></table>',
        )
        indeed = _message(
            "Indeed <alerts@indeed.com>",
            '<a href="https://in.indeed.com/rc/clk?jk=abc123&utm_source=email">Platform Engineer</a>',
        )
        fake = FakeIMAP({3: indeed, 1: linkedin, 2: naukri}, search_uids=[3, 1, 2])

        jobs = self._scrape(fake)

        self.assertEqual(
            set(jobs["job_url"]),
            {
                "https://www.linkedin.com/jobs/view/123",
                "https://www.naukri.com/job-listings-python-engineer-example-bengaluru-123",
                "https://in.indeed.com/viewjob?jk=abc123",
            },
        )
        linkedin_row = jobs[jobs["site"] == "linkedin"].iloc[0]
        self.assertEqual(linkedin_row["title"], "Remote Backend Engineer")
        self.assertEqual(linkedin_row["company"], "Example Labs")
        self.assertTrue(linkedin_row["is_remote"])
        self.assertEqual(linkedin_row["date_posted"], "2026-12-27T10:00:00+00:00")
        self.assertEqual(jobs[jobs["site"] == "naukri"].iloc[0]["country"], "India")
        size_order = [call[2] for call in fake.calls if call[:2] == ("uid", "fetch")]
        self.assertEqual(size_order[::2], ["1", "2", "3"])

    def test_linkedin_card_keeps_each_company_with_its_own_title(self) -> None:
        def card(number: int, title: str, line: str) -> str:
            return (
                "<table><tr><td><a href='https://www.linkedin.com/comm/jobs/view/"
                f"{number}'>{title}</a></td></tr><tr><td>{line}</td></tr>"
                "<tr><td>8 connections</td></tr></table>"
            )

        html = (
            "<table><tr><td>"
            + card(1, "Python Developer | Remote", "Acme · Pune (Hybrid)")
            + card(2, "Backend Engineer", "Globex · Mumbai")
            + "</td></tr></table>"
        )
        jobs = self._scrape(FakeIMAP({1: _message("jobs@linkedin.com", html)}))
        self.assertEqual(
            {
                row["title"]: (row["company"], row["location"])
                for row in jobs.to_dict("records")
            },
            {
                "Python Developer | Remote": ("Acme", "Pune (Hybrid)"),
                "Backend Engineer": ("Globex", "Mumbai"),
            },
        )

    def test_naukri_invite_becomes_a_job_without_its_sign_in_link(self) -> None:
        html = (
            "<p>Ada, you're invited to apply to this job</p><p>Acme Services</p>"
            "<p>Backend Engineer</p><p>3 - 5 years</p>"
            "<a href='https://example.test/?f=7'>https://my.naukri.com/Apply/SECRET</a>"
            "<a href='https://my.naukri.com/Apply/SECRET?f=091226000001'>Apply now</a>"
            "<p>Job description</p><p>Python and FastAPI</p>"
            "<a href='https://www.naukri.com/x'>block this recruiter</a>"
        )
        jobs = self._scrape(
            FakeIMAP({
                1: _message(
                    "someone@naukri.com", html,
                    subject="Job | Backend Engineer in Pune, Mumbai",
                )
            })
        )
        row = jobs.iloc[0]
        self.assertEqual(
            (row["title"], row["company"], row["city"]),
            ("Backend Engineer", "Acme Services", "Pune, Mumbai"),
        )
        self.assertIn("Python and FastAPI", row["description"])
        self.assertNotIn("block this recruiter", row["description"])
        self.assertTrue(row["job_url"].startswith("https://mail.google.com/"))
        self.assertNotIn("SECRET", str(row.to_dict()))
        # The fragment is ignored in job identity, so the number must survive.
        self.assertIn("091226000001", dedupe.normalize_job_url(row["job_url"]))

    def test_recruiter_replies_are_listed_until_committed(self) -> None:
        self._scrape(
            FakeIMAP({
                1: _message("a@reply.cutshort.io", "<p>Hi</p>", subject="RE: Backend Engineer at Acme"),
                2: _message("a@cutshort.io", "<p>Hi</p>", subject="Weekly tips"),
                3: _message("a@example.test", "<p>Hi</p>", subject="RE: private"),
            })
        )
        (text,) = mail_alerts.format_replies()
        self.assertIn("Replies to your applications: 1", text)
        self.assertIn("RE: Backend Engineer at Acme", text)
        self.assertNotIn("private", text)
        with patch.object(scrape_state, "set_runtime_value"):
            mail_alerts.commit_uids()
        self.assertEqual(mail_alerts.format_replies(), [])

    def test_every_reply_is_sent_in_messages_telegram_accepts(self) -> None:
        mail_alerts._pending_replies.extend(
            {"subject": f"RE: job {number} " + "x" * 140, "link": "https://x/" + "y" * 400}
            for number in range(20)
        )
        messages = mail_alerts.format_replies()
        self.assertTrue(all(len(text) < 4096 for text in messages))
        for number in range(20):
            self.assertEqual(sum(f"RE: job {number} " in text for text in messages), 1)

    def test_forged_sender_is_ignored(self) -> None:
        real = _message("a@cutshort.io", "<p>Hi</p>", subject="RE: Backend Engineer")
        forged = (
            real.replace(b"dmarc=pass", b"dmarc=fail"),
            real.replace(b"header.from=cutshort.io", b"header.from=evil.test"),
            real.replace(b"mx.google.com;", b"evil.test;"),
            b"Authentication-Results: mx.google.com; dmarc=none\n" + real,
        )
        for message in forged:
            self._scrape(FakeIMAP({1: message}))
            self.assertEqual(mail_alerts.format_replies(), [])
        self._scrape(FakeIMAP({1: real}))
        self.assertEqual(len(mail_alerts.format_replies()), 1)

    def test_rechecks_sender_domain_and_ignores_nonallowlisted_links(self) -> None:
        messages = {
            1: _message(
                "linkedin.com <alerts@evil-linkedin.com>",
                '<a href="https://www.linkedin.com/jobs/view/1">Backend Engineer</a>',
            ),
            2: _message(
                "LinkedIn <alerts@linkedin.com>",
                '<a href="https://jobs.example.test/job/2">Backend Engineer</a>',
            ),
        }

        jobs = self._scrape(FakeIMAP(messages))

        self.assertTrue(jobs.empty)

    def test_uses_readonly_peek_and_commits_only_when_asked(self) -> None:
        fake = FakeIMAP(
            {
                8: _message(
                    "LinkedIn <alerts@linkedin.com>",
                    '<a href="https://linkedin.com/jobs/view/8">Backend Engineer</a>',
                )
            }
        )
        with patch.object(
            scrape_state, "set_runtime_value", autospec=True
        ) as save_state:
            self._scrape(fake)
            save_state.assert_not_called()
            mail_alerts.commit_uids()

        self.assertIn(("select", "INBOX", True), fake.calls)
        self.assertTrue(fake.logged_out)
        fetch_queries = [call[3] for call in fake.calls if call[:2] == ("uid", "fetch")]
        self.assertEqual(fetch_queries, ["(RFC822.SIZE)", "(BODY.PEEK[])"])
        saved = json.loads(save_state.call_args.args[1])
        self.assertEqual(saved, {"uidvalidity": "777", "uid": 8})
        search = next(call for call in fake.calls if call[:2] == ("uid", "search"))
        self.assertIn("SINCE", str(search[3]))
        for domain in mail_alerts._DOMAINS:
            self.assertIn(f'FROM "{domain}"', str(search[3]))

    def test_malformed_email_does_not_lose_later_messages(self) -> None:
        fake = FakeIMAP(
            {
                4: b"this is not a MIME message",
                5: _message(
                    "Indeed <alerts@indeed.com>",
                    '<a href="https://www.indeed.com/pagead/clk?jk=later">API Engineer</a>',
                ),
            }
        )

        jobs = self._scrape(fake)

        self.assertEqual(list(jobs["job_url"]), ["https://www.indeed.com/viewjob?jk=later"])
        self.assertEqual(jobs.attrs["checked"], 2)

    def test_oversized_message_is_not_fetched_and_old_checkpoint_is_honored(self) -> None:
        messages = {
            6: _message(
                "Naukri <jobs@naukri.com>",
                '<a href="https://naukri.com/job-listings-old-6">Old Engineer</a>',
            ),
            7: _message(
                "Naukri <jobs@naukri.com>",
                '<a href="https://naukri.com/job-listings-large-7">Large Engineer</a>',
            ),
            8: _message(
                "Naukri <jobs@naukri.com>",
                '<a href="https://naukri.com/job-listings-new-8">New Engineer</a>',
            ),
        }
        fake = FakeIMAP(
            messages,
            search_uids=[8, 6, 7],
            sizes={7: mail_alerts.MAX_MESSAGE_BYTES + 1},
        )
        saved = json.dumps({"uidvalidity": "777", "uid": 6})

        jobs = self._scrape(fake, saved)

        self.assertEqual(list(jobs["title"]), ["New Engineer"])
        fetched = [call for call in fake.calls if call[:2] == ("uid", "fetch")]
        self.assertNotIn(("uid", "fetch", "7", "(BODY.PEEK[])"), fetched)
        self.assertTrue(jobs.attrs["source_errors"])
