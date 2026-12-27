"""Tests for opportunity-quality ranking."""

from __future__ import annotations

import unittest
from datetime import datetime, timedelta, timezone

import pandas as pd

from job_radar import opportunity


class OpportunityTests(unittest.TestCase):
    def test_fresh_direct_remote_job_ranks_above_thin_aggregator(self) -> None:
        now = datetime(2026, 8, 22, tzinfo=timezone.utc)
        jobs = pd.DataFrame(
            [
                {
                    "match_score": 10,
                    "date_posted": (now - timedelta(hours=6)).isoformat(),
                    "is_remote": True,
                    "max_amount": 2_000_000,
                    "site": "ats:greenhouse",
                    "description": "Detailed backend role " * 20,
                },
                {
                    "match_score": 10,
                    "site": "google",
                    "description": "Backend role",
                },
            ]
        )

        scored = opportunity.score_jobs(jobs, now=now)

        self.assertGreater(
            int(scored.iloc[0]["opportunity_score"]),
            int(scored.iloc[1]["opportunity_score"]),
        )
        self.assertIn("direct ATS", scored.iloc[0]["opportunity_reasons"])
        self.assertIn("thin description", scored.iloc[1]["opportunity_reasons"])

    def _reasons(self, text: str) -> str:
        jobs = pd.DataFrame([{"match_score": 10, "site": "linkedin", "description": text}])
        return opportunity.score_jobs(jobs).iloc[0]["opportunity_reasons"]

    def test_fee_or_chat_only_contact_adds_a_warning(self) -> None:
        for text in (
            "Selected candidates must pay a refundable security deposit before joining.",
            "Applicants are required to pay Rs. 500 as a processing fee.",
            "You need to deposit INR 2,000 for the training kit.",
            "Registration fee: Rs. 999",
            "Training fees are payable on the first day.",
            "Pay the registration fee to confirm your seat.",
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    opportunity.warnings(self._reasons(text)),
                    ["asks for a fee or deposit"],
                )
        for text in (
            "Contact HR only on WhatsApp.",
            "Interested? Send your CV on WhatsApp to 90000 00000.",
            "Message the recruiter on Telegram to get started.",
            "WhatsApp your resume: +91 90000 00000",
            "Interviews are held through Telegram only.",
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    opportunity.warnings(self._reasons(text)),
                    ["wants contact only by WhatsApp or Telegram"],
                )

    def test_ordinary_posts_get_no_warning(self) -> None:
        for text in (
            "There is no registration fee.",
            "We never ask candidates to pay a registration fee or security deposit.",
            "Beware of fraud: anyone saying candidates must pay a deposit is not us.",
            "Invented Harbor doesn't charge applicants. Training fees are not payable.",
            "Benefits: a yearly training budget and paid certification fees.",
            "Build the ledger for payment fees, security deposits and refunds.",
            "You will own the service that lets merchants pay processing fees.",
            "Customers must pay a registration fee in our app, which you will build.",
            "We reimburse your joining and relocation charges.",
            "WhatsApp is hiring backend engineers to scale messaging.",
            "You will build bots that send messages on Telegram and WhatsApp.",
            "Our users contact us on WhatsApp, so you will integrate its API.",
            "Send your CV on WhatsApp or by email to jobs@example.test.",
            "Send your CV on WhatsApp or apply on our careers page.",
            "Clients share their details over WhatsApp with our support bot.",
        ):
            with self.subTest(text=text):
                self.assertEqual(opportunity.warnings(self._reasons(text)), [])

    def test_an_employers_own_board_never_wants_only_chat(self) -> None:
        jobs = pd.DataFrame([
            {"title": "Backend Engineer", "site": site,
             "description": "For questions, contact HR on WhatsApp."}
            for site in ("ats:greenhouse", "linkedin")
        ])
        reasons = opportunity.score_jobs(jobs)["opportunity_reasons"]
        self.assertEqual([len(opportunity.warnings(item)) for item in reasons], [0, 1])

    def test_labels_lower_the_rank_but_never_exclude(self) -> None:
        plain = "Python and FastAPI services for an invented lender. " * 3
        jobs = pd.DataFrame(
            [
                {"match_score": 10, "description": plain},
                {"match_score": 10, "description": plain},
                {"match_score": 10,
                 "description": plain + "Candidates must pay a joining fee."},
            ]
        )
        scored = opportunity.score_jobs(jobs, reposted=[False, True, False])
        points = scored["opportunity_score"].tolist()
        self.assertEqual([points[0] - points[1], points[0] - points[2]], [10, 20])
        self.assertEqual(len(scored), 3)
        self.assertIn("reposted -10", scored.iloc[1]["opportunity_reasons"])

    def test_scores_are_bounded(self) -> None:
        jobs = pd.DataFrame(
            [{"match_score": 100, "site": "ats:lever", "is_remote": True}]
        )
        scored = opportunity.score_jobs(jobs)
        self.assertLessEqual(int(scored.iloc[0]["opportunity_score"]), 100)
