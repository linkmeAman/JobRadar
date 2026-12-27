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


if __name__ == "__main__":
    unittest.main()
