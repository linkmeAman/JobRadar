"""Offline tests for job-alert email."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

from job_radar import emailer

_JOB = {
    "title": "Backend <script>alert(1)</script>\r\nBcc: x@example.test",
    "company": "Acme & Co",
    "job_url": "https://example.test/job?a=1&b=2",
    "site": "linkedin",
    "is_remote": True,
    "required_experience": float("nan"),
}


class EmailerTests(unittest.TestCase):
    def test_listing_text_cannot_inject_html_or_headers(self) -> None:
        message = emailer.build_message(
            [_JOB, {**_JOB, "job_url": "javascript:alert(1)"}],
            "New match",
            sender="me@example.test",
            recipient="me@example.test",
        )
        html = message.get_body(("html",)).get_content()
        self.assertNotIn("<script>", html)
        self.assertNotIn("javascript:", html)
        self.assertIn("Acme &amp; Co", html)
        self.assertEqual(html.count("View and apply"), 1)
        self.assertIsNone(message["Bcc"])
        self.assertIn("+1 more", message["Subject"])

    def test_nothing_is_sent_without_an_account(self) -> None:
        with patch.dict(os.environ, {}, clear=True), patch.object(
            emailer, "load_env_file"
        ), patch.object(emailer.smtplib, "SMTP_SSL") as smtp:
            self.assertFalse(emailer.send_jobs([_JOB], "New match"))
        smtp.assert_not_called()

    def test_sends_over_tls_with_the_configured_account(self) -> None:
        account = {
            "JOB_RADAR_SMTP_USER": "me@example.test",
            "JOB_RADAR_SMTP_PASSWORD": "abcd efgh",
        }
        with patch.dict(os.environ, account, clear=True), patch.object(
            emailer, "load_env_file"
        ), patch.object(emailer.smtplib, "SMTP_SSL") as smtp:
            self.assertTrue(emailer.send_jobs([_JOB], "New match"))
        server = smtp.return_value.__enter__.return_value
        server.login.assert_called_once_with("me@example.test", "abcdefgh")
        self.assertEqual(
            server.send_message.call_args.args[0]["To"], "me@example.test"
        )

    def test_long_location_is_summarized_in_facts(self) -> None:
        job = {
            **_JOB,
            "is_remote": False,
            "city": "Pune, Mumbai, Delhi, India, Kolkata, Chennai",
        }
        facts = emailer._facts(job)
        self.assertEqual(facts[0], "India + 5 more places")

    def test_only_first_ten_jobs_are_full_cards(self) -> None:
        jobs = [
            {
                **_JOB,
                "title": f"Role {index}",
                "job_url": f"https://example.test/{index}",
            }
            for index in range(12)
        ]
        message = emailer.build_message(
            jobs,
            "Today's best jobs",
            sender="me@example.test",
            recipient="me@example.test",
        )
        html = message.get_body(("html",)).get_content()
        text = message.get_body(("plain",)).get_content()
        self.assertEqual(html.count("View and apply"), 10)
        self.assertIn("More matches", html)
        self.assertIn('href="https://example.test/11"', html)
        for index in range(12):
            self.assertIn(f"Role {index} at Acme & Co", text)
            self.assertIn(f"Role {index}", html)
        self.assertEqual(
            message["Subject"],
            "Today's best jobs: 12 matches, top: Role 0 at Acme & Co",
        )

    def test_compact_rows_escape_text_and_only_link_http(self) -> None:
        jobs = [
            {
                **_JOB,
                "title": f"Role {index}",
                "job_url": f"https://example.test/{index}",
            }
            for index in range(10)
        ]
        jobs.append(
            {
                **_JOB,
                "title": "<b>Bad</b>",
                "company": "Evil <Co>",
                "job_url": "javascript:alert(1)",
            }
        )
        message = emailer.build_message(
            jobs,
            "Today's best jobs",
            sender="me@example.test",
            recipient="me@example.test",
        )
        html = message.get_body(("html",)).get_content()
        self.assertIn("More matches", html)
        self.assertNotIn("<b>Bad</b>", html)
        self.assertIn("&lt;b&gt;Bad&lt;/b&gt;", html)
        self.assertIn("Evil &lt;Co&gt;", html)
        self.assertNotIn("javascript:", html)

    def test_single_digest_job_keeps_existing_subject(self) -> None:
        message = emailer.build_message(
            [{**_JOB, "title": "Role 0", "company": "Acme"}],
            "Today's best jobs",
            sender="me@example.test",
            recipient="me@example.test",
        )
        self.assertEqual(message["Subject"], "Today's best jobs: Role 0 at Acme")


if __name__ == "__main__":
    unittest.main()
