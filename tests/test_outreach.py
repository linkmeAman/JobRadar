"""Offline tests for hiring-team note drafts."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from job_radar import dedupe, market, outreach

_TEXT = (
    "Requirements: strong Python and Kubernetes experience is required for this "
    "role. You will build and operate reliable backend services. "
)


class OutreachTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        database = patch.object(
            dedupe, "DATABASE_PATH", Path(directory.name) / "jobs.db"
        )
        database.start()
        self.addCleanup(database.stop)

    def _draft(self, skills: list[str], **job: str) -> dict:
        row = {
            "title": "Backend Engineer",
            "company": "Acme",
            "site": "linkedin",
            "job_url": "https://example.test/1",
            "description": _TEXT,
            "match_score": 9,
            "matched": True,
            **job,
        }
        market.persist_evaluated(pd.DataFrame([row]), 1)
        return outreach.draft(dedupe.job_id_for(pd.Series(row)), skills)

    def test_names_only_skills_in_both_the_posting_and_resume(self) -> None:
        note = self._draft(["python", "django"])
        for text in (note["message"], note["short_message"]):
            self.assertIn("Python", text)
            self.assertNotIn("Kubernetes", text)
            self.assertNotIn("Django", text)
        self.assertNotIn("experience", self._draft(["django"])["message"])

    def test_limits_hold_for_long_names(self) -> None:
        note = self._draft(
            ["python", "kubernetes"],
            title="Backend Engineer Platform Reliability Infrastructure " * 3,
            company="Very Long Company Name Holdings International " * 3,
        )
        self.assertLessEqual(len(note["short_message"]), outreach.SHORT_LIMIT)
        self.assertLessEqual(len(note["message"].split()), 90)

    def test_unknown_company_has_no_people_link(self) -> None:
        note = self._draft([], company="Unknown company")
        self.assertIsNone(note["people_search_url"])
        self.assertNotIn("Unknown", note["message"])

    def test_contacts_come_from_the_posting(self) -> None:
        self.assertEqual(
            outreach._contacts(
                "Write to jobs@acme.com or Jobs@Acme.com, ana [at] acme [dot] io, "
                "bo at acme dot dev. For help: accommodations@acme.com"
            ),
            ["jobs@acme.com", "ana@acme.io", "bo@acme.dev"],
        )
        self.assertEqual(outreach._contacts("Look at acme and dot the i"), [])


if __name__ == "__main__":
    unittest.main()
