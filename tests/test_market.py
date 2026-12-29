"""Tests for market persistence, extraction, analytics, and daily triage."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import yaml

from job_radar import dedupe, market


class MarketTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_path = dedupe.DATABASE_PATH
        dedupe.DATABASE_PATH = Path(self.temporary_directory.name) / "jobs.db"

    def tearDown(self) -> None:
        dedupe.DATABASE_PATH = self.original_path
        self.temporary_directory.cleanup()

    def _jobs(self, count: int = 1) -> pd.DataFrame:
        rows = []
        for index in range(count):
            rows.append({
                "title": "Python Backend Engineer",
                "company": "Acme" if index < 3 else f"Company {index}",
                "site": "ats:greenhouse",
                "job_url": f"https://example.test/jobs/{index}",
                "description": "Required Python, Kubernetes and AWS experience. " * 4,
                "date_posted": datetime.now(timezone.utc).isoformat(),
                "country_eligible": True,
                "country_eligibility": "India",
                "required_experience": 3,
                "match_score": 12 - index / 10,
                "match_reasons": "backend, python",
                "opportunity_score": 80,
                "matched": True,
                "_search_name": "market_python_backend",
            })
        return market.add_action_scores(pd.DataFrame(rows))

    def test_token_aware_versioned_extraction(self) -> None:
        requirements = market.extract_requirements(
            "We use Google products. Required: Golang and Kubernetes experience. " * 3
        )
        terms = {item["normalized_term"]: item for item in requirements}
        self.assertIn("go", terms)
        self.assertEqual(terms["go"]["requirement_type"], "required")
        self.assertIn("kubernetes", terms)
        self.assertNotIn("gcp", terms)
        self.assertTrue(all(item["extractor_version"] == market.EXTRACTOR_VERSION for item in requirements))

    def test_requirement_type_stays_within_its_clause_and_section(self) -> None:
        requirements = market.extract_requirements(
            "You will go above and beyond and react quickly to customers. "
            "Experience with Python is a plus. Built in Go.\n"
            "Requirements:\n- Kubernetes\n- Golang services\n"
            "Nice to have:\n- Kafka\n- REST APIs\n"
        )
        terms = {item["normalized_term"]: item["requirement_type"] for item in requirements}

        self.assertEqual(terms["python"], "preferred")
        self.assertEqual(terms["go"], "required")
        self.assertEqual(terms["kubernetes"], "required")
        self.assertEqual(terms["kafka"], "preferred")
        self.assertEqual(terms["rest api"], "preferred")
        self.assertNotIn("react", terms)

    def test_everyday_words_are_not_technology_terms(self) -> None:
        for text in ("go-live", "Go above", "Pokemon go", "react to alerts", "React to alerts"):
            with self.subTest(text=text):
                self.assertIsNone(market.term_pattern("go").search(text))
                self.assertIsNone(market.term_pattern("react").search(text))
        self.assertIsNotNone(market.term_pattern("go").search("APIs in Go, Python"))
        self.assertIsNotNone(market.term_pattern("react").search("Using React and Redux"))
        self.assertIsNone(market.term_pattern("docker").search("Ran containers"))
        self.assertEqual(market.display_name("ci/cd"), "CI/CD")

    def test_extraction_uses_the_shared_skill_taxonomy(self) -> None:
        requirements = market.extract_requirements(
            "Required: PHP, Next.js and Nginx. "
            "Nice to have: WebSockets and role-based access control. "
            "You will own the go-live. " * 2
        )
        terms = {item["normalized_term"]: item for item in requirements}

        self.assertEqual(market.EXTRACTOR_VERSION, 4)
        self.assertEqual(terms["php"]["category"], "language")
        self.assertEqual(terms["next.js"]["requirement_type"], "required")
        self.assertEqual(terms["nginx"]["category"], "infrastructure")
        self.assertEqual(terms["websocket"]["requirement_type"], "preferred")
        self.assertEqual(terms["rbac"]["category"], "security")
        self.assertNotIn("go", terms)

    def test_persists_all_jobs_sightings_and_company_bounded_today(self) -> None:
        jobs = self._jobs(10)
        dedupe.filter_new(jobs)
        self.assertEqual(market.persist_evaluated(jobs, 7), 10)
        self.assertEqual(market.persist_evaluated(jobs, 7), 10)

        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM market_jobs").fetchone()[0], 10)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM job_sightings").fetchone()[0], 10)
            self.assertGreater(connection.execute("SELECT COUNT(*) FROM job_requirements").fetchone()[0], 0)
        finally:
            connection.close()
        today = market.today()
        self.assertEqual(len(today), 8)
        self.assertLessEqual(sum(item["company"] == "Acme" for item in today), 2)

    def test_triage_requires_reason_and_removes_job_from_today(self) -> None:
        jobs = self._jobs()
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1)
        job_id = dedupe.job_id_for(jobs.iloc[0])
        with self.assertRaisesRegex(ValueError, "require a valid reason"):
            market.set_triage(job_id, "reject")
        decision = market.set_triage(job_id, "reject", reason="stack")
        self.assertEqual(decision["decision"], "reject")
        self.assertEqual(market.today(), [])

    def test_filters_remove_company_cap_and_total_precedes_limits(self) -> None:
        jobs = self._jobs(5)
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1)
        unfiltered = market.today_page(limit=3)
        self.assertEqual(unfiltered["total"], 5)
        self.assertEqual(len(unfiltered["items"]), 3)
        self.assertIn("Python", unfiltered["items"][0]["skills"])
        filtered = market.today_page(filters={"q": "Python Acme"})
        self.assertEqual(filtered["total"], 3)
        self.assertEqual(len(filtered["items"]), 3)
        market.set_triage(filtered["items"][0]["job_id"], "save")
        self.assertEqual(market.today_page(filters={"q": "Python Acme"})["total"], 2)

    def test_automation_hide_never_teaches_or_gets_alerted(self) -> None:
        jobs = self._jobs(1)
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1)
        market.set_triage(
            dedupe.job_id_for(jobs.iloc[0]), "reject",
            reason="other", actor="automation",
        )
        self.assertEqual(market.pick_daily_top(), [])
        self.assertTrue(market.pending_urgent_jobs(50).empty)
        self.assertTrue(market.without_hidden_jobs(dedupe.pending_notifications()).empty)
        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            for table in ("job_feedback", "feedback_events"):
                self.assertEqual(
                    connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0
                )
        finally:
            connection.close()

    def test_filter_options_only_cover_recent_inbox_jobs(self) -> None:
        now = datetime.now(timezone.utc)
        jobs = self._jobs(5)
        jobs.loc[2, "site"] = "ats:lever"
        jobs.loc[3, "country_eligible"] = False
        market.persist_evaluated(jobs.iloc[:4], 1, now=now)
        market.persist_evaluated(jobs.iloc[[4]], 2, now=now - timedelta(days=31))
        market.set_triage(dedupe.job_id_for(jobs.iloc[0]), "save")
        options = market.filter_options()
        self.assertEqual(
            options["sources"],
            [{"value": "ats", "label": "Company boards", "count": 2}],
        )
        python = next(item for item in options["skills"] if item["value"] == "python")
        self.assertEqual(python["count"], 2)
        self.assertLessEqual(len(options["skills"]), 40)

    def test_analytics_report_posting_and_employer_frequency(self) -> None:
        jobs = self._jobs(4)
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 2)
        result = market.skills(30, "python_backend")
        python = next(item for item in result["items"] if item["term"] == "python")
        self.assertEqual(python["postings"], 4)
        self.assertEqual(python["companies"], 2)
        self.assertEqual(result["description_coverage"], 1.0)

    def test_prune_is_daily_and_forceable(self) -> None:
        old = datetime.now(timezone.utc) - timedelta(days=181)
        jobs = self._jobs()
        market.persist_evaluated(jobs, 3, now=old)
        self.assertEqual(market.prune_sightings(180, force=True), 1)
        self.assertEqual(market.prune_sightings(180), 0)

    def test_only_a_strong_described_match_is_alerted_at_the_shipped_threshold(self) -> None:
        config = yaml.safe_load(
            (Path(__file__).parents[1] / "config.yaml").read_text(encoding="utf-8")
        )
        now = datetime(2026, 8, 22, 3, 30, tzinfo=timezone.utc)
        jobs = market.add_action_scores(
            pd.DataFrame(
                [
                    {
                        "title": title,
                        "site": "linkedin",
                        "match_score": score,
                        "description": text,
                        "country_eligible": True,
                        "date_posted": "2026-08-22T02:30:00+00:00",
                    }
                    for title, score, text in (
                        ("Python Backend Engineer", 15, "Python and APIs. " * 10),
                        ("Backend Engineer", 8, None),
                    )
                ]
            ),
            now=now,
        )
        urgent = market.urgent_jobs(
            jobs, config["notifications"]["urgent_priority"], now=now
        )
        self.assertEqual(urgent["title"].tolist(), ["Python Backend Engineer"])

    def test_digest_is_sent_once_a_day_and_counts_the_rest(self) -> None:
        before = datetime(2026, 8, 22, 3, 29, tzinfo=timezone.utc)
        due = datetime(2026, 8, 22, 3, 30, tzinfo=timezone.utc)
        self.assertIsNone(market.digest_due(now=before))
        self.assertEqual(market.digest_due(now=due), "2026-08-22 09")
        market.mark_digest_sent("2026-08-22 09")
        self.assertIsNone(market.digest_due(now=due))
        self.assertIsNone(market.digest_due(now=due + timedelta(hours=12)))
        self.assertIn("7 more", market.format_digest([], 0, "", more=7))

    def test_each_digest_slot_is_sent_once(self) -> None:
        def due(hour: int, day: int = 22) -> str | None:
            # 03:30 UTC is 09:00 in Kolkata.
            now = datetime(2026, 8, day, 3, 30, tzinfo=timezone.utc)
            return market.digest_due(hours=[9, 18], now=now + timedelta(hours=hour - 9))

        self.assertIsNone(due(8))
        self.assertEqual(due(9), "2026-08-22 09")
        market.mark_digest_sent("2026-08-22 09")
        self.assertIsNone(due(17))
        self.assertEqual(due(18), "2026-08-22 18")
        market.mark_digest_sent("2026-08-22 18")
        self.assertIsNone(due(23))
        # The Mac slept through the next morning: only the evening digest is due.
        self.assertEqual(due(19, day=23), "2026-08-23 18")
        market.mark_digest_sent("2026-08-23 18")
        self.assertIsNone(due(20, day=23))
        # The version with one digest stored a bare date.
        market.mark_digest_sent("2026-08-24")
        self.assertIsNone(due(12, day=24))
        self.assertEqual(due(18, day=24), "2026-08-24 18")

    def test_digest_hours_accept_the_old_single_setting(self) -> None:
        for settings, hours in (
            ({}, [9]),
            ({"digest_hour": 7}, [7]),
            ({"digest_hour": 7, "digest_hours": [18, 9]}, [9, 18]),
            ({"digest_hours": []}, [9]),
        ):
            with self.subTest(settings=settings):
                self.assertEqual(market.digest_hours(settings), hours)
        for wrong in ([24], ["nine"], 9, [True]):
            with self.subTest(wrong=wrong), self.assertRaisesRegex(
                ValueError, "digest_hours"
            ):
                market.digest_hours({"digest_hours": wrong})

    def _stored(self, count: int, **changes) -> list[str]:
        """Store matches of different companies, the best one first."""
        jobs = self._jobs(count).assign(
            company=[f"Invented {number}" for number in range(count)],
            action_priority=[90 - number for number in range(count)],
            **changes,
        )
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1)
        return [dedupe.job_id_for(row) for _, row in jobs.iterrows()]

    def _pick(self, slot: str) -> list[str]:
        picked = [str(job["job_id"]) for job in market.pick_daily_top()]
        market.mark_digest_sent(slot, picked)
        return picked

    def test_the_daily_pick_takes_the_best_undecided_jobs_once(self) -> None:
        ids = self._stored(8)
        dedupe.mark_notified(ids[0])  # Alerted, but not decided yet.
        market.set_triage(ids[1], "save")
        self.assertEqual(market.daily_top(), {"picked": 0, "items": []})
        self.assertEqual(self._pick("2026-08-22 09"), [ids[0], ids[2], ids[3]])
        market.set_triage(ids[2], "reject", reason="stack")
        top = market.daily_top()
        self.assertEqual(top["picked"], 3)
        self.assertEqual([job["job_id"] for job in top["items"]], [ids[0], ids[3]])
        dedupe.set_active(ids[3], False)
        self.assertEqual([job["job_id"] for job in market.daily_top()["items"]], ids[:1])
        # The two left over are not offered again, on the next day or later.
        self.assertEqual(self._pick("2026-08-23 09"), ids[4:7])
        self.assertEqual(self._pick("2026-08-24 09"), ids[7:])
        self.assertEqual(self._pick("2026-08-25 09"), [])

    def test_the_daily_pick_leaves_out_repeats_hidden_and_old_jobs(self) -> None:
        old = self._jobs(1).assign(company="Invented Old", job_url="https://example.test/old")
        dedupe.filter_new(old)
        market.persist_evaluated(
            old, 1, now=datetime.now(timezone.utc) - timedelta(days=4)
        )
        ids = self._stored(4)
        dedupe.set_active(ids[0], False)
        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            with connection:
                connection.execute(
                    "UPDATE seen_jobs SET expired_at=CURRENT_TIMESTAMP WHERE job_id=?",
                    (ids[1],),
                )
        finally:
            connection.close()
        self.assertEqual(self._pick("2026-08-22 09"), ids[2:])

    def test_the_daily_pick_offers_one_job_per_company(self) -> None:
        self._stored(3)
        same = self._jobs(3).assign(
            company="Invented 0", action_priority=95,
            job_url=[f"https://example.test/same/{number}" for number in range(3)],
        )
        dedupe.filter_new(same)
        market.persist_evaluated(same, 2)
        companies = [job["company"] for job in market.pick_daily_top()]
        self.assertEqual(companies, ["Invented 0", "Invented 1", "Invented 2"])

    def test_the_digest_message_has_three_decisions_per_job(self) -> None:
        self._stored(3)
        items = market.pick_daily_top()
        text = market.format_digest(items, 2, "", more=181)
        self.assertTrue(text.startswith("📡 Your top 3 for today\n1. "))
        self.assertIn("2 follow-ups due", text)
        self.assertIn("181 more in the dashboard", text)
        markup = market.digest_buttons(items)
        assert markup is not None
        rows = markup["inline_keyboard"]
        self.assertEqual(
            [button["callback_data"] for button in rows[1]],
            [f"jr:{action}:{items[1]['job_id'][:12]}" for action in ("apply", "save", "skip")],
        )
        self.assertEqual(len(rows), 3)
        self.assertIn("No top jobs left", market.format_digest([], 0, ""))
        self.assertIsNone(market.digest_buttons([]))

    def test_saved_jobs_are_available_for_telegram_command(self) -> None:
        jobs = self._jobs(1)
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1)
        market.set_triage(dedupe.job_id_for(jobs.iloc[0]), "save")

        saved = market.saved_jobs()

        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["title"], "Python Backend Engineer")
        self.assertIn("Saved jobs: 1", market.format_saved_jobs(saved))

    def _listings(self, *rows: dict) -> list[str]:
        """Store matched listings of one invented opening; return their IDs."""
        jobs = self._jobs(1)
        jobs = pd.concat(
            [
                jobs.assign(**{"company": "Invented Harbor", "city": "Pune",
                               "job_url": f"https://example.test/{index}", **row})
                for index, row in enumerate(rows)
            ],
            ignore_index=True,
        )
        jobs = market.add_action_scores(jobs)
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1)
        return [dedupe.job_id_for(row) for _, row in jobs.iterrows()]

    def _waiting(self) -> set[str]:
        pending = dedupe.pending_notifications()
        return set() if pending.empty else set(pending["job_id"])

    def test_employers_own_listing_is_the_one_alerted(self) -> None:
        linkedin, board = self._listings(
            {"site": "linkedin", "match_score": 20, "city": "Pune, Maharashtra, India"},
            {"site": "ats:lever", "match_score": 7, "city": "Remote - India",
             "company": "Invented Harbor Pvt Ltd", "title": "PYTHON  Backend-Engineer"},
        )
        self.assertEqual(market.skip_repeat_alerts(), 1)
        self.assertEqual(self._waiting(), {board})
        self.assertEqual(
            {job["job_id"] for job in market.today(company_limit=5)}, {linkedin, board}
        )
        self.assertEqual(market.skip_repeat_alerts(), 0)

    def test_confirmed_application_hides_other_copies_of_only_that_opening(self) -> None:
        linkedin, board, similar, other_company = self._listings(
            {"site": "linkedin", "match_score": 20,
             "title": "Invented Harbor | Python Backend Engineer | Remote | Full-time"},
            {"site": "ats:greenhouse", "company": "Invented Harbor Pvt Ltd"},
            {"site": "linkedin", "title": "Python Backend Engineer - Application Platform"},
            {"site": "linkedin", "company": "Invented Quay"},
        )
        timestamp = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute(
                """INSERT INTO form_runs
                   (job_id,system,form_url,status,created_at,updated_at)
                   VALUES (?,'greenhouse',?,'skipped',?,?)""",
                (board, "https://boards.greenhouse.io/example/jobs/123",
                 timestamp, timestamp),
            )

        def alert_ids() -> set[str]:
            jobs = market.without_hidden_jobs(dedupe.pending_notifications())
            return set(jobs["job_id"]) if not jobs.empty else set()

        self.assertEqual(
            {job["job_id"] for job in market.today(company_limit=5)},
            {linkedin, board, similar, other_company},
        )
        self.assertEqual(market.pick_daily_top()[0]["job_id"], linkedin)
        self.assertIn(linkedin, alert_ids())
        self.assertIn(linkedin, set(market.pending_urgent_jobs(0)["job_id"]))

        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute(
                "UPDATE form_runs SET status='confirmed',sent_at=? WHERE job_id=?",
                (timestamp, board),
            )
            connection.execute(
                """INSERT INTO applications
                   (job_id,applied_at,status,last_contact)
                   VALUES (?,?,'submitted',?)""",
                (board, timestamp, timestamp),
            )

        page = market.today_page(company_limit=5)
        self.assertEqual(page["total"], 2)
        self.assertEqual(market.inbox_count(), 2)
        self.assertEqual(market.filter_options()["sources"], [
            {"value": "linkedin", "count": 2, "label": "linkedin"}
        ])
        self.assertEqual(
            {job["job_id"] for job in page["items"]}, {similar, other_company}
        )
        self.assertEqual(
            {job["job_id"] for job in market.pick_daily_top()},
            {similar, other_company},
        )
        market.mark_digest_sent("2026-08-22 09", [linkedin, similar, other_company])
        self.assertEqual(
            {job["job_id"] for job in market.daily_top()["items"]},
            {similar, other_company},
        )
        self.assertNotIn(linkedin, alert_ids())
        self.assertIn(similar, alert_ids())
        self.assertIn(other_company, alert_ids())
        urgent = set(market.pending_urgent_jobs(0)["job_id"])
        self.assertNotIn(linkedin, urgent)
        self.assertIn(similar, urgent)
        self.assertIn(other_company, urgent)

        long_ago = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat()
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute("UPDATE applications SET applied_at=?", (long_ago,))
        self.assertIn(linkedin, set(market.pending_urgent_jobs(0)["job_id"]))

    def test_applied_opening_preserves_all_role_qualifiers(self) -> None:
        job_id, = self._listings({"company": "Acme"})
        timestamp = datetime.now(timezone.utc).isoformat()
        cases = [
            ("Software Engineer - Payments, Core",
             "Software Engineer - Search, Ranking", False),
            ("Software Engineer - Payments, Core",
             "Software Engineer - Payments, Edge", False),
            ("Software Engineer - Payments for the Core Platform Team",
             "Software Engineer - Search for the Core Platform Team", False),
            ("Software Engineer - Payments - Core",
             "Software Engineer - Payments - Edge", False),
            ("Acme | Backend Engineer | Payments Team | Remote",
             "Acme | Backend Engineer | Data Team | Remote", False),
            ("Software Engineer - " + "Payments " * 12 + "Core",
             "Software Engineer - " + "Payments " * 12 + "Edge", False),
            ("Acme | Backend Engineer | Payments Team | Remote",
             "Backend Engineer - Payments Team - Bengaluru - Full-time", True),
            ("Acme - Backend Engineer - Pune - Contract",
             "Backend Engineer | Hybrid | India | Permanent", True),
            ("Acme, Inc. | Backend Engineer | Remote",
             "Backend Engineer | Bengaluru, India | Full-time", True),
        ]
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute(
                """INSERT INTO applications(job_id,applied_at,status,last_contact)
                   VALUES (?,?,'submitted',?)""", (job_id, timestamp, timestamp),
            )
            for applied, candidate, expected in cases:
                with self.subTest(applied=applied, candidate=candidate):
                    connection.execute(
                        "UPDATE market_jobs SET title=? WHERE job_id=?",
                        (applied, job_id),
                    )
                    contains = market._applied_opening(connection)
                    self.assertEqual(contains("Acme Pvt Ltd", candidate), expected)
                    self.assertEqual(connection.execute(
                        "SELECT opening_applied(?,?)", ("Acme", candidate),
                    ).fetchone()[0], expected)

    def test_applied_opening_skips_titles_without_an_applied_company(self) -> None:
        job_id, = self._listings({})
        timestamp = datetime.now(timezone.utc).isoformat()
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            contains = market._applied_opening(connection)
            with patch.object(dedupe, "normalize_title", side_effect=AssertionError):
                self.assertFalse(contains("Invented Harbor", "Backend Engineer"))
            connection.execute(
                """INSERT INTO applications(job_id,applied_at,status,last_contact)
                   VALUES (?,?,'submitted',?)""", (job_id, timestamp, timestamp),
            )
            contains = market._applied_opening(connection)
            with patch.object(dedupe, "normalize_title", side_effect=AssertionError):
                self.assertFalse(contains("Other Employer", "Backend Engineer"))

    def test_job_alerted_in_the_last_two_weeks_is_not_alerted_again(self) -> None:
        linkedin, board = self._listings({"site": "linkedin"}, {"site": "ats:lever"})
        dedupe.mark_notified(linkedin)
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute(
                "UPDATE seen_jobs SET notified_at = datetime('now', '-15 days') "
                "WHERE job_id = ?", (linkedin,),
            )
        self.assertEqual(market.skip_repeat_alerts(), 0)
        dedupe.mark_notified(linkedin)
        self.assertEqual(market.skip_repeat_alerts(), 1)
        self.assertEqual(self._waiting(), set())
        self.assertEqual(len(market.today()), 2)

    def test_two_openings_on_the_employers_own_board_both_alert(self) -> None:
        ids = self._listings({"site": "ats:lever"}, {"site": "ats:lever"})
        self.assertEqual(market.skip_repeat_alerts(), 0)
        self.assertEqual(self._waiting(), set(ids))
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute(
                "UPDATE market_jobs SET first_seen_at = datetime('now', '-40 days')"
            )
        new = {"company": "Invented Harbor", "title": "Python Backend Engineer",
               "city": "Pune", "job_url": "https://example.test/new"}
        jobs = pd.DataFrame([{**new, "site": "ats:lever"}, {**new, "site": "linkedin"}])
        self.assertEqual(market._reposted(jobs), [False, True])

    def test_other_cities_titles_and_companies_still_alert(self) -> None:
        ids = self._listings(
            {"city": "Bangalore"},
            {"city": "Hyderabad, Telangana, India"},
            {"city": "Mysore, Karnataka, India"},
            {"title": "Go Backend Engineer"},
            {"company": "Invented Quay"},
            {"company": None},
            {"company": None},
        )
        self.assertEqual(market.skip_repeat_alerts(), 0)
        self.assertEqual(self._waiting(), set(ids))
        same = self._listings(
            *[{"job_url": f"https://example.test/same/{city}", "city": city,
               "site": "linkedin"}
              for city in ("Bengaluru, Karnataka, India", "Bangalore / Chennai")]
        )
        self.assertEqual(market.skip_repeat_alerts(), 2)
        # Bangalore is Bengaluru, so one of the three stays.
        self.assertEqual(len(self._waiting() & {ids[0], *same}), 1)

    def test_hidden_or_unmatched_listing_does_not_silence_the_other(self) -> None:
        linkedin, hidden, unmatched = self._listings(
            {"site": "linkedin"}, {"site": "ats:lever"}, {"site": "ats:ashby"}
        )
        market.set_triage(hidden, "reject", reason="other", actor="automation")
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute(
                "UPDATE market_jobs SET matched = 0 WHERE job_id = ?", (unmatched,)
            )
        self.assertEqual(market.skip_repeat_alerts(), 0)
        self.assertIn(linkedin, self._waiting())

    def test_repost_ranks_lower_with_a_reason(self) -> None:
        now = datetime.now(timezone.utc)
        jobs = self._jobs(1).assign(
            company="Invented Harbor", city="Pune", site="linkedin"
        )
        market.persist_evaluated(jobs, 1, now=now - timedelta(days=31))
        recent = self._jobs(1).assign(
            company="Invented Quay", city="Pune", job_url="https://example.test/quay"
        )
        market.persist_evaluated(recent, 1, now=now - timedelta(days=29))

        def score(**changes) -> tuple[int, str]:
            job = jobs.assign(job_url="https://example.test/new").assign(**changes)
            row = market.rank(job).iloc[0]
            return int(row["opportunity_score"]), row["opportunity_reasons"]

        points, reasons = score()
        self.assertIn("reposted -10", reasons)
        for changes in (
            {"company": "Invented Quay"},
            {"city": "Chennai"},
            {"title": "Python Engineer"},
            {"job_url": jobs.iloc[0]["job_url"]},
        ):
            with self.subTest(changes=changes):
                other, reasons = score(**changes)
                self.assertNotIn("reposted", reasons)
                self.assertEqual(other, points + 10)

    def test_warned_job_is_listed_last_with_its_warning(self) -> None:
        jobs = pd.concat(
            [
                self._jobs(1).assign(
                    company="Invented Harbor", job_url="https://example.test/fee",
                    match_score=15,
                    description="Python. Candidates must pay a registration fee. " * 3,
                ),
                self._jobs(1).assign(company="Invented Quay", match_score=8),
            ],
            ignore_index=True,
        )
        jobs = market.rank(jobs)
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1)
        listed = market.pick_daily_top()
        self.assertEqual(
            [job["company"] for job in listed], ["Invented Quay", "Invented Harbor"]
        )
        digest = market.format_digest(listed, 0, "")
        self.assertEqual(digest.count("⚠️ asks for a fee or deposit"), 1)

    def test_pending_urgent_jobs_are_retryable_from_previous_runs(self) -> None:
        jobs = self._jobs(1)
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1)
        urgent = market.pending_urgent_jobs(75)
        self.assertEqual(len(urgent), 1)
        dedupe.mark_notified(str(urgent.iloc[0]["job_id"]))
        self.assertTrue(market.pending_urgent_jobs(75).empty)

    def test_urgent_requires_every_quality_condition(self) -> None:
        jobs = self._jobs()
        self.assertEqual(len(market.urgent_jobs(jobs, 75)), 1)
        jobs.loc[0, "country_eligible"] = False
        self.assertTrue(market.urgent_jobs(jobs, 75).empty)

    def test_fresh_linkedin_match_alerts_immediately(self) -> None:
        jobs = self._jobs(1)
        jobs["site"] = "linkedin"
        jobs = market.add_action_scores(jobs)
        self.assertEqual(len(market.urgent_jobs(jobs, 60)), 1)
        stale = datetime.now(timezone.utc) - timedelta(days=2)
        jobs["date_posted"] = stale.isoformat()
        self.assertTrue(market.urgent_jobs(jobs, 60).empty)

    def test_inbox_is_newest_first_and_hides_old_jobs(self) -> None:
        jobs = self._jobs(2)
        now = datetime.now(timezone.utc)
        market.persist_evaluated(jobs.iloc[[0]], 1, now=now - timedelta(days=9))
        market.persist_evaluated(jobs.iloc[[1]], 2, now=now)
        self.assertEqual(len(market.today()), 2)
        recent = market.today(50, newest_first=True, max_age_days=7)
        self.assertEqual([job["job_url"][-1] for job in recent], ["1"])

    def test_newest_first_follows_posting_time_not_discovery(self) -> None:
        jobs = self._jobs(2)
        now = datetime.now(timezone.utc)
        jobs["date_posted"] = [
            (now - timedelta(days=3)).isoformat(),
            (now - timedelta(hours=1)).isoformat(),
        ]
        market.persist_evaluated(jobs.iloc[[1]], 1, now=now - timedelta(hours=1))
        market.persist_evaluated(jobs.iloc[[0]], 2, now=now)
        found = market.today(50, newest_first=True)
        self.assertEqual([job["job_url"][-1] for job in found], ["1", "0"])

    def test_legacy_backfill_is_idempotent(self) -> None:
        jobs = self._jobs()
        dedupe.filter_new(jobs)
        self.assertEqual(market.backfill_seen_jobs(), 1)
        self.assertEqual(market.backfill_seen_jobs(), 1)
        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM market_jobs").fetchone()[0], 1)
        finally:
            connection.close()

    def test_nan_description_is_stored_as_null(self) -> None:
        jobs = self._jobs(1)
        jobs["description"] = float("nan")
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1)
        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            row = connection.execute(
                "SELECT description, description_complete FROM market_jobs"
            ).fetchone()
        finally:
            connection.close()
        self.assertIsNone(row[0])
        self.assertEqual(row[1], 0)

    def test_pending_urgent_limits_company_and_keeps_surplus_pending(self) -> None:
        now = datetime.now(timezone.utc)
        jobs = self._jobs(5)
        jobs["company"] = "Acme"
        jobs["date_posted"] = (now - timedelta(hours=1)).isoformat()
        jobs["action_priority"] = [90, 80, 70, 60, 50]
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1, now=now)

        urgent = market.pending_urgent_jobs(50, company_limit=2, now=now)

        self.assertEqual(len(urgent), 2)
        self.assertEqual(list(urgent["action_priority"]), [90, 80])
        self.assertEqual(len(market.pending_urgent_jobs(50, now=now)), 2)
        self.assertEqual(
            len(market.pending_urgent_jobs(50, company_limit=4, now=now)), 4
        )

    def test_pending_urgent_does_not_limit_jobs_without_company(self) -> None:
        now = datetime.now(timezone.utc)
        jobs = self._jobs(4)
        jobs["company"] = None
        jobs["date_posted"] = (now - timedelta(hours=1)).isoformat()
        jobs["action_priority"] = [90, 80, 70, 60]
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1, now=now)

        self.assertEqual(
            len(market.pending_urgent_jobs(50, company_limit=1, now=now)), 4
        )

    def test_pending_urgent_counts_recent_company_notifications(self) -> None:
        now = datetime.now(timezone.utc)
        jobs = self._jobs(4)
        jobs["company"] = "Acme"
        jobs["date_posted"] = (now - timedelta(hours=1)).isoformat()
        jobs["action_priority"] = [90, 80, 70, 60]
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1, now=now)
        job_ids = [dedupe.job_id_for(row) for _, row in jobs.iterrows()]
        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            with connection:
                for job_id in job_ids[:2]:
                    connection.execute(
                        "UPDATE seen_jobs SET notified_at=? WHERE job_id=?",
                        ((now - timedelta(hours=1)).isoformat(), job_id),
                    )
        finally:
            connection.close()

        self.assertTrue(market.pending_urgent_jobs(50, company_limit=2, now=now).empty)
        remaining = market.pending_urgent_jobs(50, company_limit=3, now=now)
        self.assertEqual(len(remaining), 1)
        self.assertEqual(int(remaining.iloc[0]["action_priority"]), 70)

        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            with connection:
                for job_id in job_ids[:2]:
                    connection.execute(
                        "UPDATE seen_jobs SET notified_at=? WHERE job_id=?",
                        ((now - timedelta(hours=25)).isoformat(), job_id),
                    )
        finally:
            connection.close()
        self.assertEqual(
            len(market.pending_urgent_jobs(50, company_limit=2, now=now)), 2
        )

    def test_matched_experienced_jobs_have_no_fixed_five_year_ceiling(self) -> None:
        jobs = self._jobs().assign(company="Cloudbracken", required_experience=8)
        market.persist_evaluated(jobs, 1)
        self.assertEqual(len(market.today()), 1)
        # Demand figures describe realistic targets, so they keep the limit.
        self.assertEqual(market.summary()["matched_jobs"], 0)
