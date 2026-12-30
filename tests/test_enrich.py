"""Offline tests for description enrichment."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd
import requests

from job_radar import dedupe, enrich, main, market, scrape_state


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
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "jobs.db"
        for target in (
            patch.object(dedupe, "DATABASE_PATH", path),
            patch.object(scrape_state, "DATABASE_PATH", path),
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

    def test_smartrecruiters_text_joins_sections_without_company(self) -> None:
        payload = {
            "jobAd": {
                "sections": {
                    "companyDescription": {
                        "title": "About us",
                        "text": "<p>We sell cloud software.</p>",
                    },
                    "jobDescription": {
                        "title": "Role",
                        "text": "<p>Build Python services.</p>",
                    },
                    "qualifications": {
                        "title": "Qualifications",
                        "text": "<ul><li>Five years experience</li></ul>",
                    },
                    "additionalInformation": {
                        "title": "More",
                        "text": "<p>Remote friendly</p>",
                    },
                }
            }
        }
        session = Mock()
        session.get.return_value = Mock(json=Mock(return_value=payload))
        text, applicants = enrich._smartrecruiters(
            session,
            "https://api.smartrecruiters.com/v1/companies/acme/postings/sr-1",
        )
        self.assertEqual(
            text,
            "Build Python services.\nFive years experience\nRemote friendly",
        )
        self.assertNotIn("cloud software", text)
        self.assertIsNone(applicants)

    def test_smartrecruiters_missing_or_null_section_is_ignored(self) -> None:
        payload = {
            "jobAd": {
                "sections": {
                    "jobDescription": {"text": "<p>Build APIs</p>"},
                    "qualifications": None,
                }
            }
        }
        session = Mock()
        session.get.return_value = Mock(json=Mock(return_value=payload))
        text, _ = enrich._smartrecruiters(session, "https://example.test/sr-2")
        self.assertEqual(text, "Build APIs")

    def test_smartrecruiters_refusal_stops_only_that_site(self) -> None:
        response = requests.Response()
        response.status_code = 429
        error = requests.HTTPError("429", response=response)
        rows = [
            {
                "title": "Platform Engineer",
                "site": "ats:smartrecruiters",
                "job_url": "https://jobs.smartrecruiters.com/acme/sr-1",
                "detail_url": (
                    "https://api.smartrecruiters.com/v1/companies/acme/"
                    "postings/sr-1"
                ),
                "description": None,
                "match_score": 8,
                "exclusion_reason": None,
            },
            {
                "title": "Backend Engineer",
                "site": "ats:smartrecruiters",
                "job_url": "https://jobs.smartrecruiters.com/acme/sr-2",
                "detail_url": (
                    "https://api.smartrecruiters.com/v1/companies/acme/"
                    "postings/sr-2"
                ),
                "description": None,
                "match_score": 7,
                "exclusion_reason": None,
            },
            {
                "title": "Software Engineer",
                "site": "ats:greenhouse",
                "job_url": "https://boards.greenhouse.io/acme/jobs/1",
                "detail_url": "https://boards-api.greenhouse.io/v1/boards/acme/jobs/1",
                "description": None,
                "match_score": 5,
                "exclusion_reason": None,
            },
        ]
        with patch.object(
            enrich, "_smartrecruiters", side_effect=error
        ) as smartrecruiters, patch.object(
            enrich, "_greenhouse", return_value=("Greenhouse text", None)
        ) as greenhouse:
            enrich.add_descriptions(pd.DataFrame(rows))
        self.assertEqual(smartrecruiters.call_count, 1)
        self.assertEqual(greenhouse.call_count, 1)

    def test_bad_detail_answers_and_missing_links_do_not_stop_the_run(self) -> None:
        base = {"site": "ats:smartrecruiters", "description": None,
                "exclusion_reason": None, "job_url": "https://example.test/job"}
        frame = pd.DataFrame([
            {**base, "title": "Backend Engineer", "match_score": 9, "detail_url": None},
            {**base, "title": "API Engineer", "match_score": 8, "detail_url": "https://x.test/1"},
        ])
        for payload in ([], {"jobAd": "bad"}, {"jobAd": {"sections": []}}):
            session = Mock()
            session.get.return_value = Mock(json=Mock(return_value=payload))
            with patch.object(enrich.requests, "Session", return_value=session):
                jobs = enrich.add_descriptions(frame)
            self.assertIsNone(jobs.iloc[1]["description"])
        with patch.object(
            enrich, "_smartrecruiters", return_value=("Python services. " * 9, None)
        ) as read:
            jobs = enrich.add_descriptions(frame)
        read.assert_called_once()
        self.assertIsNone(jobs.iloc[0]["description"])
        self.assertIn("Python", jobs.iloc[1]["description"])


DESCRIPTION = "Python and FastAPI services for an invented lender. " * 4
OPTIONS = main._matching_options(
    {
        "matching": {
            "minimum_score": 6, "allowed_countries": ["India"],
            "maximum_required_years": 5, "years_of_experience": 3,
        }
    }
)
PROFILE = {"skills": ["python", "fastapi"]}


class StoredCandidateTests(unittest.TestCase):
    """Jobs whose description could not be read when they were first seen."""

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        path = Path(temporary.name) / "jobs.db"
        for target in (
            patch.object(dedupe, "DATABASE_PATH", path),
            patch.object(scrape_state, "DATABASE_PATH", path),
            patch.object(enrich.time, "sleep"),
        ):
            self.enterContext(target)

    def _store(self, number: int, *, hours: float = 1, **changes) -> str:
        job = {
            "title": "Software Engineer",
            "company": f"Invented {number}",
            "site": "linkedin",
            "job_url": f"https://www.linkedin.com/jobs/view/{number}",
            "location": "Pune, Maharashtra, India",
            "city": "Pune",
            "is_remote": False,
            "date_posted": datetime.now(timezone.utc).isoformat(),
            "_search_name": "market_backend",
            **changes,
        }
        evaluated = market.rank(
            main.matcher.evaluate_jobs(pd.DataFrame([job]), PROFILE, **OPTIONS)
        )
        market.persist_evaluated(
            evaluated, 1, now=datetime.now(timezone.utc) - timedelta(hours=hours)
        )
        dedupe.filter_new(evaluated[evaluated["matched"]])
        return dedupe.job_id_for(evaluated.iloc[0])

    def _run(self, budget: int = 4, **fetch) -> list[int]:
        """Run the retry once and return the job numbers that were requested."""
        fetch = fetch or {"return_value": (DESCRIPTION, "17")}
        with patch.object(enrich, "_linkedin", **fetch) as linkedin:
            main._describe_stored(
                {"linkedin": budget}, PROFILE, OPTIONS, {}, 7
            )
        return [int(call.args[1].rsplit("/", 1)[1]) for call in linkedin.call_args_list]

    def _query(self, sql: str, *parameters):
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            return connection.execute(sql, parameters).fetchall()

    def test_new_match_is_stored_and_alerted_once(self) -> None:
        job_id = self._store(1)
        self.assertTrue(dedupe.pending_notifications().empty)
        before = self._query(
            "SELECT first_seen_at, last_seen_at, (SELECT COUNT(*) FROM job_sightings), "
            "(SELECT COUNT(*) FROM dedupe_events) FROM market_jobs"
        )
        self.assertEqual(self._run(), [1])
        self.assertEqual(
            self._query(
                "SELECT first_seen_at, last_seen_at, (SELECT COUNT(*) FROM job_sightings), "
                "(SELECT COUNT(*) FROM dedupe_events) FROM market_jobs"
            ),
            before,
        )
        pending = market.pending_urgent_jobs(30)
        self.assertEqual(list(pending["job_id"]), [job_id])
        self.assertEqual(pending.iloc[0]["applicants"], "17")
        self.assertEqual(pending.iloc[0]["description"], DESCRIPTION)
        self.assertEqual(
            self._query("SELECT normalized_term FROM job_requirements ORDER BY 1"),
            [("fastapi",), ("python",)],
        )
        dedupe.mark_notified(job_id)
        self.assertEqual(self._run(), [])
        self.assertTrue(dedupe.pending_notifications().empty)

    def test_description_can_also_remove_a_waiting_match(self) -> None:
        self._store(1, title="Backend Engineer")
        self.assertEqual(len(dedupe.pending_notifications()), 1)
        self._run(return_value=("Requires 9 years of experience. " + DESCRIPTION, None))
        self.assertTrue(dedupe.pending_notifications().empty)
        self.assertEqual(
            self._query("SELECT matched, exclusion_reason FROM market_jobs"),
            [(0, "requires 9 years")],
        )

    def test_decided_jobs_are_never_alerted_again(self) -> None:
        notified = self._store(1, title="Backend Engineer")
        dedupe.mark_notified(notified)
        rejected, applied, saved = (self._store(number) for number in (2, 3, 4))
        market.set_triage(rejected, "reject", reason="stack")
        market.set_triage(saved, "save")
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute(
                """INSERT INTO seen_jobs(job_id, title, company, site, expired_at)
                   VALUES (?, 'x', 'y', 'linkedin', CURRENT_TIMESTAMP)""", (applied,),
            )
            connection.execute(
                """INSERT INTO applications(job_id, applied_at, status, last_contact)
                   VALUES (?, '2026-01-01', 'submitted', '2026-01-01')""", (applied,),
            )
        self.assertEqual(sorted(self._run()), [1, 4])
        self.assertTrue(dedupe.pending_notifications().empty)

    def test_priority_then_score_then_newest_within_budget_and_three_days(self) -> None:
        self._store(1, hours=80)
        self._store(2, hours=30)
        self._store(3, hours=2)
        self._store(4, title="Senior Software Engineer")
        self._store(5, title="Office Assistant")
        self._store(6, site="indeed")
        self._store(7, description=DESCRIPTION)
        inactive = self._store(8, title="Backend Engineer")
        dedupe.set_active(inactive, False)
        now = datetime.now(timezone.utc)
        with patch.object(market, "_now", return_value=now):
            self._store(9)
            self._store(10, title="Backend Engineer")
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.executemany(
                "UPDATE market_jobs SET action_priority=?, match_score=? "
                "WHERE job_url=?",
                [
                    (priority, score, f"https://www.linkedin.com/jobs/view/{number}")
                    for number, priority, score in (
                        (2, 83, 19), (3, 83, 18), (9, 83, 18), (10, 82, 25)
                    )
                ],
            )
        self.assertEqual(self._run(3), [2, 9, 3])
        self.assertEqual(self._run(3), [10])

    def test_refusal_and_cooldown_stop_the_retry(self) -> None:
        self._store(1)
        self._store(2)
        response = requests.Response()
        response.status_code = 429
        refused = requests.HTTPError("429", response=response)
        self.assertEqual(len(self._run(side_effect=refused)), 1)
        self.assertIsNotNone(scrape_state.blocked_until(enrich.LINKEDIN_STATE))
        self.assertEqual(self._run(), [])
        self.assertEqual(self._run(0), [])

    def test_missing_job_is_not_requested_again(self) -> None:
        for number, status in enumerate((404, 410), start=1):
            with self.subTest(status=status):
                self._store(number)
                response = requests.Response()
                response.status_code = status
                gone = requests.HTTPError(str(status), response=response)
                self.assertEqual(self._run(side_effect=gone), [number])
                self.assertEqual(self._run(side_effect=gone), [])
        # Nor when a search lists it again.
        with patch.object(enrich, "_linkedin") as fetch:
            enrich.add_descriptions(_jobs().iloc[[0]])
        fetch.assert_not_called()

    def test_unreadable_page_cannot_block_the_queue_forever(self) -> None:
        self._store(1, hours=1)
        self._store(2, hours=2)
        requested = [
            self._run(side_effect=ValueError("no job description")) for _ in range(4)
        ]
        self.assertEqual(requested, [[1], [1], [1], [2]])

    def test_run_and_stored_candidates_share_one_budget(self) -> None:
        self._store(50)
        self._store(51)
        budget = {"linkedin": 3}
        with patch.object(
            enrich, "_linkedin", return_value=(DESCRIPTION, None)
        ) as fetch:
            # The same posting found by two searches costs one request.
            frame = pd.concat([_jobs(), _jobs()], ignore_index=True)
            jobs = enrich.add_descriptions(frame, budget=budget)
            self.assertEqual(jobs["description"].notna().sum(), 4)
            main._describe_stored(budget, PROFILE, OPTIONS, {}, 7)
        self.assertEqual(fetch.call_count, 3)

    def test_known_remote_job_stays_remote_when_seen_again(self) -> None:
        self._store(1, is_remote=True)
        frame = _jobs().iloc[[0]].assign(is_remote=False)
        with patch.object(enrich, "_linkedin", return_value=(DESCRIPTION, None)):
            jobs = enrich.add_descriptions(frame)
        self.assertTrue(jobs.iloc[0]["is_remote"])

    def test_unparseable_linkedin_url_spends_no_budget_and_records_no_success(
        self,
    ) -> None:
        bad_url = "https://www.linkedin.com/jobs/search/?currentJobId=1"
        bad_id = self._store(1, job_url=bad_url)
        scrape_state.record_failure(enrich.LINKEDIN_STATE, "previous error")
        budget = {"linkedin": 1}
        with (
            patch.object(enrich, "_linkedin") as fetch,
            patch.object(enrich.time, "sleep") as sleep,
        ):
            self.assertEqual(enrich.fetch_stored(budget), {})
        fetch.assert_not_called()
        sleep.assert_not_called()
        self.assertEqual(budget["linkedin"], 1)
        self.assertEqual(
            self._query(
                "SELECT consecutive_failures FROM provider_state WHERE provider = ?",
                enrich.LINKEDIN_STATE,
            ),
            [(1,)],
        )
        self.assertEqual(enrich._failures()[bad_id], enrich.MAX_ATTEMPTS)
        self._store(2)
        self.assertEqual(self._run(budget=1), [2])


if __name__ == "__main__":
    unittest.main()
