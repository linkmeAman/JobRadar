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

    def test_scores_are_bounded(self) -> None:
        jobs = pd.DataFrame(
            [{"match_score": 100, "site": "ats:lever", "is_remote": True}]
        )
        scored = opportunity.score_jobs(jobs)
        self.assertLessEqual(int(scored.iloc[0]["opportunity_score"]), 100)
