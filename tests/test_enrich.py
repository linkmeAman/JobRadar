"""Offline tests for description enrichment."""

from __future__ import annotations

import unittest
from unittest.mock import Mock, patch

import pandas as pd
import requests

from job_radar import enrich


def _jobs() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "title": title,
                "site": "linkedin",
                "job_url": f"https://www.linkedin.com/jobs/view/{number}",
                "description": None,
                "match_score": score,
                "exclusion_reason": excluded,
            }
            for number, (title, score, excluded) in enumerate(
                [
                    ("Software Engineer", 5, None),
                    ("Backend Engineer", 8, None),
                    ("Senior Engineer", 8, "seniority title: senior"),
                    ("Designer", 0, None),
                ],
                start=1,
            )
        ]
    )


class EnrichTests(unittest.TestCase):
    def setUp(self) -> None:
        for target in (
            patch.object(enrich.time, "sleep"),
            patch.object(enrich, "_stored_descriptions", return_value={}),
            patch.object(enrich.scrape_state, "blocked_until", return_value=None),
            patch.object(enrich.scrape_state, "record_success", autospec=True),
        ):
            target.start()
            self.addCleanup(target.stop)

    def test_only_promising_jobs_are_fetched(self) -> None:
        with patch.object(
            enrich, "_linkedin", return_value=("Requires 8 years experience", "42")
        ) as fetch:
            jobs = enrich.add_descriptions(_jobs())
        self.assertEqual(
            [call.args[1][-1] for call in fetch.call_args_list], ["2", "1"]
        )
        self.assertEqual(jobs.loc[1, "applicants"], "42")
        self.assertIsNone(jobs.loc[2, "description"])

    def test_refusal_stops_requests_and_keeps_jobs(self) -> None:
        response = requests.Response()
        response.status_code = 429
        error = requests.HTTPError("429", response=response)
        with patch.object(
            enrich, "_linkedin", side_effect=error
        ) as fetch, patch.object(
            enrich.scrape_state, "record_blocked", autospec=True
        ) as pause:
            jobs = enrich.add_descriptions(_jobs())
        self.assertEqual(fetch.call_count, 1)
        pause.assert_called_once_with("linkedin_details", 120, 720, retry_after=None)
        self.assertEqual(len(jobs), 4)

    def test_challenge_page_or_outage_stops_that_site(self) -> None:
        page = Mock(headers={}, text="<html>Please sign in</html>")
        with patch.object(
            enrich.requests.Session, "get", return_value=page
        ) as get, patch.object(
            enrich.scrape_state, "record_failure", autospec=True
        ) as failure:
            enrich.add_descriptions(_jobs())
        self.assertEqual(get.call_count, 1)
        failure.assert_called_once()
        enrich.scrape_state.record_success.assert_not_called()

        boards = _jobs().assign(site="ats:greenhouse", detail_url="https://b/jobs/1")
        with patch.object(
            enrich, "_greenhouse", side_effect=requests.Timeout("slow")
        ) as fetch:
            result = enrich.add_descriptions(boards)
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(len(enrich.undescribed_urls(result)), 2)

    def test_stored_description_is_reused(self) -> None:
        jobs = _jobs().iloc[[1]]
        job_id = enrich.dedupe.job_id_for(jobs.iloc[0])
        with patch.object(
            enrich, "_stored_descriptions", return_value={job_id: "saved text"}
        ), patch.object(enrich, "_linkedin") as fetch:
            result = enrich.add_descriptions(jobs)
        fetch.assert_not_called()
        self.assertEqual(result.iloc[0]["description"], "saved text")


if __name__ == "__main__":
    unittest.main()
