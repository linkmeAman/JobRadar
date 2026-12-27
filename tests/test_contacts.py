"""Offline tests for the private contacts file, with invented people."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from job_radar import contacts, dedupe, emailer, market, notifier, outreach

_JOB = {
    "title": "Backend Engineer", "company": "ACME Technologies", "site": "linkedin",
    "job_url": "https://jobs.example/1", "matched": True,
}


class ContactsTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.path = self.root / "contacts.csv"
        environment = patch.dict(
            os.environ, {"JOB_RADAR_CONTACTS_PATH": str(self.path)}
        )
        environment.start()
        self.addCleanup(environment.stop)
        contacts._load.cache_clear()

    def _write(self, *rows: str) -> None:
        self.path.write_text(
            "\n".join(["name,company,relation,note", *rows]) + "\n", encoding="utf-8"
        )

    def test_missing_file_is_silent(self) -> None:
        with self.assertNoLogs():
            self.assertEqual(contacts.line("Acme"), "")

    def test_matches_only_the_same_normalized_company(self) -> None:
        self._write("Dana Iyer,Acme Pvt Ltd,former colleague,private note")
        expected = "You know 1 person here: Dana Iyer (former colleague)"
        self.assertEqual(contacts.line("ACME Technologies"), expected)
        for other in ("Acme Labs", "", None, float("nan"), "Pvt Ltd"):
            self.assertEqual(contacts.line(other), "")

    def test_bad_rows_are_counted_without_their_content(self) -> None:
        self._write(
            "Dana Iyer,Acme,friend,", "No Company,,friend,",
            "Too,Many,Cells,here,Zanzibar",
        )
        with self.assertLogs(level="INFO") as logs:
            self.assertIn("Dana Iyer", contacts.line("Acme"))
        self.assertIn("people=1 skipped=2", logs.output[0])
        for private in ("Dana", "Zanzibar", "No Company"):
            self.assertNotIn(private, "".join(logs.output))

    def test_unreadable_file_turns_the_feature_off(self) -> None:
        self.path.write_bytes(b"name,company\n\xff\xfe\xfa,Acme\n")
        with self.assertLogs(level="WARNING"):
            self.assertEqual(contacts.line("Acme"), "")

    def test_line_is_shown_in_alert_digest_and_email(self) -> None:
        self._write("Dana <b>Iyer,Acme,friend,")
        known = "You know 1 person here: Dana <b>Iyer (friend)"
        self.assertIn(known, notifier.format_job_message(pd.Series(_JOB)))
        self.assertIn(known, market.format_digest([_JOB], 0, ""))
        message = emailer.build_message(
            [_JOB] * 11, "New", sender="me@mail.example", recipient="me@mail.example"
        )
        plain, html = (part.get_content() for part in message.iter_parts())
        self.assertEqual(plain.count(known), 11)
        self.assertEqual(html.count("Dana &lt;b&gt;Iyer (friend)"), 11)

    def test_referral_request_names_the_job_and_link(self) -> None:
        self._write("Dana Iyer,Acme,friend,private note")
        with patch.object(dedupe, "DATABASE_PATH", self.root / "jobs.db"):
            market.persist_evaluated(pd.DataFrame([_JOB]), 1)
            draft = outreach.draft(dedupe.job_id_for(pd.Series(_JOB)), [])
        (referral,) = draft["referrals"]
        self.assertEqual(referral["name"], "Dana Iyer")
        for text in (
            "Hi Dana,", "Backend Engineer role at ACME Technologies",
            "https://jobs.example/1",
        ):
            self.assertIn(text, referral["message"])
        self.assertNotIn("private note", str(draft))

    def test_example_file_is_valid(self) -> None:
        example = Path(__file__).parents[1] / "docs" / "contacts.example.csv"
        with patch.dict(os.environ, {"JOB_RADAR_CONTACTS_PATH": str(example)}):
            self.assertIn("Dana Iyer", contacts.line("Acme"))
