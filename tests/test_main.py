"""Integration-style tests for Job Radar orchestration."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import ExitStack, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from job_radar import (
    dedupe,
    enrich,
    job_alerts,
    main,
    market,
    matcher,
    opportunity,
    resume_profile,
    scrape_state,
    scraper,
)


def _config() -> dict:
    return {
        "resume": {"paths": ["resume.pdf"]},
        "scraping": {
            "searches_per_run": 2,
            "cooldown_minutes": 120,
            "max_cooldown_minutes": 720,
        },
        "matching": {
            "minimum_score": 6,
            "max_alerts_per_run": 10,
            "pending_expiry_days": 7,
            "maximum_required_years": 5,
            "allowed_countries": ["India"],
        },
        "dynamic_searches": {"enabled": True},
        "applications": {"enabled": True},
        "semantic": {"enabled": False},
        # The default folder is relative, so a test would write into a real one.
        "backups": {"enabled": False},
        "searches": [{"name": "one"}, {"name": "two"}],
    }


class MainTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.enterContext(patch.object(
            dedupe, "DATABASE_PATH", Path(temporary.name) / "jobs.db"
        ))
        self.enterContext(patch.object(scrape_state, "DATABASE_PATH", dedupe.DATABASE_PATH))
        self.enterContext(patch.object(main.environment, "load_env_file"))

    def test_matching_experience_follows_cv_and_falls_back_to_config(self) -> None:
        config = _config()
        config["matching"]["years_of_experience"] = 3
        for years, own, maximum in ((3, 3, 5), (4, 4, 5), (8, 8, 5), (0, 0, 2),
                                    (None, 3, 5), ("8", 3, 5), (True, 3, 5)):
            with self.subTest(years=years):
                options = main._matching_options(config, {"years_of_experience": years})
                self.assertEqual(options["years_of_experience"], own)
                self.assertEqual(options["maximum_required_years"], maximum)
        self.assertEqual(main._matching_options(config)["years_of_experience"], 3)

    def test_console_entrypoint_reads_process_arguments(self) -> None:
        with patch.object(sys, "argv", ["job-radar", "--dry-run"]), patch(
            "job_radar.main.run"
        ) as run:
            main.main()
        run.assert_called_once_with(dry_run=True, explain=False)

    def test_environment_file_is_loaded_before_semantic_validation(self) -> None:
        def load_environment() -> None:
            os.environ["OPENAI_API_KEY"] = "from-env-file"

        def validate(settings) -> None:
            self.assertEqual(settings, {"enabled": True})
            self.assertEqual(os.environ["OPENAI_API_KEY"], "from-env-file")
            raise RuntimeError("validation reached")

        with patch.dict(os.environ, {}, clear=True), patch(
            "job_radar.main.environment.load_env_file",
            side_effect=load_environment,
        ), patch(
            "job_radar.main.load_config",
            return_value={"semantic": {"enabled": True}},
        ), patch(
            "job_radar.main.run_lock.single_instance",
            return_value=nullcontext(),
        ), patch(
            "job_radar.main.semantic.validate_settings",
            side_effect=validate,
        ), self.assertRaisesRegex(RuntimeError, "validation reached"):
            main.run(dry_run=True)

    def test_resume_paths_can_be_overridden_for_container_mounts(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ,
            {
                "JOB_RADAR_RESUME_PATHS":
                "/app/resumes/one.pdf,/app/resumes/two.pdf"
            },
            clear=False,
        ):
            path = Path(directory) / "config.yaml"
            path.write_text(json.dumps(_config()), encoding="utf-8")
            config = main.load_config(path)
        self.assertEqual(
            config["resume"]["paths"],
            ["/app/resumes/one.pdf", "/app/resumes/two.pdf"],
        )

    def test_crash_alerts_once_a_day_and_still_fails(self) -> None:
        state: dict[str, str] = {}
        with patch("job_radar.main.run", side_effect=RuntimeError("boom")), patch(
            "job_radar.main.scrape_state.get_runtime_value", side_effect=state.get
        ), patch(
            "job_radar.main.scrape_state.set_runtime_value",
            side_effect=state.__setitem__,
        ), patch(
            "job_radar.main.notifier.send_health_alert"
        ) as telegram, patch(
            "job_radar.main.emailer.send_text", return_value=False
        ):
            for _ in range(2):
                with self.assertRaisesRegex(RuntimeError, "boom"):
                    main.main([])
        telegram.assert_called_once()
        self.assertIn("boom", telegram.call_args.args[0])

    def test_renamed_resume_uses_the_last_saved_profile(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            cache = Path(directory) / "profile.json"
            missing = str(Path(directory) / "renamed.pdf")
            with self.assertRaises(RuntimeError):
                resume_profile.load_or_refresh(missing, str(cache))
            cache.write_text(
                json.dumps(
                    {"version": resume_profile.PROFILE_VERSION, "skills": ["go"]}
                ),
                encoding="utf-8",
            )
            profile = resume_profile.load_or_refresh(missing, str(cache))
        self.assertEqual(profile["skills"], ["go"])
        self.assertEqual(profile["missing_resumes"], [missing])

    def test_reviewed_document_keywords_augment_in_memory_profile(self) -> None:
        profile = {"skills": ["python"], "roles": ["backend engineer"]}
        with patch(
            "job_radar.main.document_library.active_keywords",
            return_value=["kubernetes", "python"],
        ):
            augmented = main._add_document_keywords(profile)
        self.assertEqual(augmented["skills"], ["python", "kubernetes"])
        self.assertEqual(
            augmented["document_keywords"], ["kubernetes", "python"]
        )
        self.assertNotIn("document_keywords", profile)

    def test_provider_alert_sends_once_for_degraded_provider(self) -> None:
        with patch(
            "job_radar.main.scrape_state.degraded_providers",
            return_value=[
                {
                    "provider": "linkedin",
                    "failures": 3,
                    "status": "failure",
                    "error": "HTTP 429",
                }
            ],
        ), patch(
            "job_radar.main.notifier.send_health_alert"
        ) as send_alert, patch(
            "job_radar.main.scrape_state.mark_provider_alert_sent"
        ) as mark_alert:
            main._maybe_send_provider_alert(
                {"monitoring": {"provider_failure_alert_runs": 3}},
                {"linkedin": {"status": "failure"}},
            )

        send_alert.assert_called_once()
        self.assertIn("linkedin", send_alert.call_args.args[0])
        mark_alert.assert_called_once_with(["linkedin"])

    def test_normal_run_caps_pending_alerts_and_records_history(self) -> None:
        config = _config()
        config["market_intelligence"] = {"enabled": True, "retention_days": 180}
        scraped = pd.DataFrame([
            {"title": "Backend Engineer"},
            {"title": "Senior Frontend Engineer"},
        ])
        evaluated = scraped.assign(
            match_score=[10, 1],
            match_reasons=["backend", ""],
            exclusion_reason=[None, "excluded title: frontend"],
            matched=[True, False],
        )
        matched = evaluated.iloc[:1].copy()
        pending = pd.DataFrame(
            [
                {"job_id": f"job-{index}", "title": f"Role {index}"}
                for index in range(12)
            ]
        )
        outcome = scraper.ScrapeOutcome(
            scraped, {"google": {"status": "success", "results": 1}}
        )

        with patch("job_radar.main.load_config", return_value=config), patch(
            "job_radar.main.run_lock.single_instance", return_value=nullcontext()
        ), patch(
            "job_radar.main.notifier.validate_delivery_target"
        ), patch(
            "job_radar.main.application_tracker.run_automation",
            return_value=2,
        ) as application_automation, patch(
            "job_radar.main.resume_profile.load_or_refresh",
            return_value={"skills": ["python"], "roles": ["backend engineer"]},
        ), patch(
            "job_radar.main._selected_searches", return_value=config["searches"]
        ), patch(
            "job_radar.main.market.selected_market_searches", return_value=[]
        ), patch(
            "job_radar.main.scrape_state.start_run", return_value=7
        ), patch(
            "job_radar.main.scraper.run_all", return_value=outcome
        ), patch(
            "job_radar.main.dedupe.feedback_adjustments", return_value={}
        ), patch(
            "job_radar.main.matcher.evaluate_jobs", return_value=evaluated
        ), patch(
            "job_radar.main.matcher.select_matches", return_value=matched
        ), patch(
            "job_radar.main.market.persist_evaluated", return_value=2
        ) as persist_market, patch(
            "job_radar.main.market.prune_sightings", return_value=0
        ), patch(
            "job_radar.main.dedupe.filter_new", return_value=matched
        ), patch(
            "job_radar.main.dedupe.expire_pending", return_value=0
        ), patch(
            "job_radar.main.dedupe.pending_notifications", return_value=pending
        ), patch(
            "job_radar.main.notifier.send_all", return_value=10
        ) as send_all, patch(
            "job_radar.main.scrape_state.complete_run"
        ) as complete, patch(
            "job_radar.main._maybe_send_health_alert"
        ):
            main.main([])

        queued = send_all.call_args.args[0]
        self.assertEqual(len(queued), 10)
        self.assertEqual(queued.iloc[0]["job_id"], "job-0")
        self.assertEqual(complete.call_args.kwargs["sent_count"], 10)
        self.assertEqual(len(persist_market.call_args.args[0]), 2)
        self.assertEqual(persist_market.call_args.args[1], 7)
        application_automation.assert_called_once_with(
            config["applications"]
        )

    def _deliver(self, urgent: pd.DataFrame, waiting: list[dict], **mocks) -> dict:
        """Run delivery alone, with scraping and SQLite replaced."""
        config = _config()
        config["notifications"] = {"mode": "digest_urgent"}
        jobs = pd.DataFrame([{"title": "Backend Engineer", "site": "linkedin"}])
        evaluated = jobs.assign(match_score=9, matched=True)
        outcome = scraper.ScrapeOutcome(
            jobs, {"linkedin": {"status": "success"}}, [("linkedin", "first")]
        )
        results = {
            "load_config": config,
            "run_lock.single_instance": nullcontext(),
            "notifier.validate_delivery_target": None,
            "application_tracker.run_automation": 0,
            "application_tracker.stale_applications": [],
            "resume_profile.load_or_refresh": {"skills": [], "roles": []},
            "resume_profile.saved_skills": [],
            "outreach.draft": lambda *_args: (_ for _ in ()).throw(
                ValueError("no outreach")
            ),
            "_selected_searches": config["searches"],
            "market.selected_market_searches": [],
            "scrape_state.start_run": 8,
            "scrape_state.complete_run": None,
            "scrape_state.record_search_success": None,
            "scraper.run_all": outcome,
            "dedupe.feedback_adjustments": {},
            "matcher.evaluate_jobs": evaluated,
            "matcher.select_matches": evaluated,
            "dedupe.filter_new": evaluated,
            "automations.run_for_new_jobs": 0,
            "dedupe.expire_pending": 0,
            "dedupe.pending_notifications": pd.DataFrame(),
            "dedupe.mark_notified": None,
            "market.pending_urgent_jobs": urgent,
            "market.digest_due": "2026-08-22 09" if waiting else None,
            "market.pick_daily_top": waiting,
            "market.inbox_count": 184,
            "market.mark_digest_sent": None,
            "notifier.send_text": None,
            "emailer.send_jobs": True,
            "_maybe_send_health_alert": None,
            "_maybe_send_provider_alert": None,
            **mocks,
        }
        with ExitStack() as stack:
            patched = {
                name: stack.enter_context(
                    patch(f"job_radar.main.{name}", side_effect=value)
                    if callable(value)
                    else patch(f"job_radar.main.{name}", return_value=value)
                )
                for name, value in results.items()
            }
            try:
                main.run()
            except RuntimeError as exc:
                patched["error"] = exc
        return patched

    def test_automations_run_after_storage_before_notification_selection(self) -> None:
        order = []

        def stored(jobs):
            order.append("stored")
            return jobs

        def automated(config):
            order.append("automated")
            return 0

        def urgent(*args, **kwargs):
            order.append("urgent")
            return pd.DataFrame()

        self._deliver(pd.DataFrame(), [], **{
            "dedupe.filter_new": stored,
            "automations.run_for_new_jobs": automated,
            "market.pending_urgent_jobs": urgent,
        })
        self.assertEqual(order, ["stored", "automated", "urgent"])

    def test_linkedin_budget_is_reserved_for_the_combined_queue_before_alerts(
        self,
    ) -> None:
        config = _config()
        config["notifications"] = {"mode": "digest_urgent"}
        config["scraping"]["fetch_descriptions"] = True
        config["market_intelligence"] = {"enabled": True}
        order = []

        def add(jobs, *, budget, persist_state):
            self.assertEqual(
                budget,
                {"linkedin": 0, "ats:greenhouse": 100, "ats:smartrecruiters": 60},
            )
            self.assertTrue(persist_state)
            return jobs

        def describe(budget, *_args):
            order.append(budget["linkedin"])
            raise sqlite3.OperationalError("locked")

        def stored(jobs):
            order.append("stored")
            return jobs

        def urgent(*_args, **_kwargs):
            order.append("urgent")
            return pd.DataFrame()

        with self.assertLogs(level="ERROR") as logs:
            calls = self._deliver(pd.DataFrame(), [], **{
                "load_config": config,
                "enrich.add_descriptions": add,
                "_describe_stored": describe,
                "dedupe.filter_new": stored,
                "market.pending_urgent_jobs": urgent,
            })
        self.assertNotIn("error", calls)
        self.assertIn("stored_descriptions=failed", "\n".join(logs.output))
        self.assertEqual(order, ["stored", 4, "urgent"])

    def test_without_stored_market_jobs_this_run_reads_linkedin_first(self) -> None:
        config = _config()
        config["scraping"]["fetch_descriptions"] = True
        budgets = []

        def add(jobs, *, budget, persist_state):
            budgets.append(dict(budget))
            return jobs

        self._deliver(pd.DataFrame(), [], **{
            "load_config": config, "enrich.add_descriptions": add,
            "_describe_stored": None, "notifier.send_all": 0,
        })
        self.assertEqual(
            budgets,
            [{"linkedin": 4, "ats:greenhouse": 100, "ats:smartrecruiters": 60}],
        )

    def test_realtime_delivery_excludes_automatically_hidden_jobs(self) -> None:
        jobs = pd.DataFrame([
            {"title": "Backend Engineer", "company": "Invented Elm",
             "site": "google", "job_url": "https://example.test/hidden"},
            {"title": "Backend Engineer", "company": "Invented Pine",
             "site": "google", "job_url": "https://example.test/visible"},
        ])
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1)
        hidden = dedupe.job_id_for(jobs.iloc[0])
        visible = dedupe.job_id_for(jobs.iloc[1])
        market.set_triage(hidden, "reject", reason="other", actor="automation")
        calls = self._deliver(pd.DataFrame(), [], **{
            "load_config": _config(),
            "dedupe.pending_notifications": dedupe.pending_notifications(),
            "notifier.send_all": 1,
        })
        self.assertEqual(
            list(calls["notifier.send_all"].call_args.args[0]["job_id"]), [visible]
        )

    def test_current_and_stored_linkedin_jobs_share_priority_order_before_alerts(
        self,
    ) -> None:
        config = _config()
        config["scraping"]["fetch_descriptions"] = True
        config["notifications"] = {"mode": "digest_urgent", "urgent_priority": 70}
        config["market_intelligence"] = {"enabled": True}
        stored = pd.DataFrame([
            {
                "title": "Backend Engineer", "company": f"Invented {number}",
                "site": "linkedin",
                "job_url": f"https://www.linkedin.com/jobs/view/{number}",
                "location": "Pune, India", "description": None,
                "match_score": 19, "action_priority": priority,
                "exclusion_reason": None, "matched": False,
            }
            for number, priority in ((101, 83), (102, 55), (103, 50), (104, 40))
        ])
        market.persist_evaluated(stored, 1)
        current = pd.DataFrame([
            {
                "title": title, "company": f"Invented {number}",
                "site": "linkedin",
                "job_url": f"https://www.linkedin.com/jobs/view/{number}",
                "location": "Pune, India", "description": None,
                "date_posted": datetime.now(timezone.utc).isoformat(),
            }
            for number, title in (
                (1, "Python FastAPI Backend Engineer"), (2, "Software Engineer")
            )
        ])
        description = "Python and FastAPI backend services. " * 4
        strong_id = dedupe.job_id_for(current.iloc[0])
        select_urgent = market.pending_urgent_jobs

        def urgent(*args, **kwargs):
            pending = select_urgent(*args, **kwargs)
            self.assertIn(strong_id, pending["job_id"].tolist())
            self.assertEqual(
                pending.set_index("job_id").loc[strong_id, "description"], description
            )
            return pending

        with patch.object(enrich.time, "sleep"), patch.object(
            enrich, "_linkedin", return_value=(description, None)
        ) as fetch:
            calls = self._deliver(pd.DataFrame(), [], **{
                "load_config": config,
                "_rejudge_stored": None,
                "resume_profile.load_or_refresh": {
                    "skills": ["python", "fastapi"], "roles": ["backend engineer"]
                },
                "scraper.run_all": scraper.ScrapeOutcome(
                    current, {"linkedin": {"status": "success"}}
                ),
                "matcher.evaluate_jobs": matcher.evaluate_jobs,
                "matcher.select_matches": matcher.select_matches,
                "dedupe.filter_new": dedupe.filter_new,
                "market.pending_urgent_jobs": urgent,
                "notifier.send_all": 0,
            })
        self.assertNotIn("error", calls)
        self.assertEqual(
            [call.args[1].rsplit("/", 1)[1] for call in fetch.call_args_list],
            ["101", "1", "102", "103"],
        )
        calls["market.pending_urgent_jobs"].assert_called_once()

    def test_current_linkedin_job_past_retry_window_is_described_and_alerted(
        self,
    ) -> None:
        config = _config()
        config["scraping"]["fetch_descriptions"] = True
        config["notifications"] = {"mode": "digest_urgent", "urgent_priority": 50}
        config["market_intelligence"] = {"enabled": True}
        profile = {"skills": ["python", "fastapi"], "roles": ["backend engineer"]}
        options = main._matching_options(config, profile)
        now = datetime.now(timezone.utc)
        job = {
            "title": "Software Engineer",
            "company": "Invented Old",
            "site": "linkedin",
            "job_url": "https://www.linkedin.com/jobs/view/777",
            "location": "Pune, India",
            "city": "Pune, India",
            "is_remote": False,
            "description": None,
            "date_posted": (now - timedelta(hours=80)).isoformat(),
        }
        old_evaluated = market.rank(
            matcher.evaluate_jobs(pd.DataFrame([job]), profile, **options)
        )
        market.persist_evaluated(old_evaluated, 1, now=now - timedelta(hours=80))
        job_id = dedupe.job_id_for(old_evaluated.iloc[0])
        current = pd.DataFrame([{**job, "date_posted": now.isoformat()}])
        description = "Python and FastAPI backend services. " * 4
        select_urgent = market.pending_urgent_jobs

        def urgent(*args, **kwargs):
            pending = select_urgent(*args, **kwargs)
            self.assertEqual(list(pending["job_id"]), [job_id])
            self.assertEqual(pending.iloc[0]["description"], description)
            return pending

        with patch.object(enrich.time, "sleep"), patch.object(
            enrich, "_linkedin", return_value=(description, None)
        ) as fetch:
            calls = self._deliver(pd.DataFrame(), [], **{
                "load_config": config,
                "_rejudge_stored": None,
                "resume_profile.load_or_refresh": profile,
                "scraper.run_all": scraper.ScrapeOutcome(
                    current, {"linkedin": {"status": "success"}}
                ),
                "matcher.evaluate_jobs": matcher.evaluate_jobs,
                "matcher.select_matches": matcher.select_matches,
                "dedupe.filter_new": dedupe.filter_new,
                "market.pending_urgent_jobs": urgent,
                "notifier.send_all": 0,
            })
        self.assertNotIn("error", calls)
        self.assertEqual(
            [call.args[1].rsplit("/", 1)[1] for call in fetch.call_args_list],
            ["777"],
        )
        calls["market.pending_urgent_jobs"].assert_called_once()

    def test_partial_telegram_failure_still_emails_delivered_jobs(self) -> None:
        def send_one_then_fail(_jobs, on_sent):
            on_sent("a")
            raise RuntimeError("Telegram unavailable")

        urgent = pd.DataFrame([{"job_id": "a"}, {"job_id": "b"}])
        calls = self._deliver(urgent, [], **{"notifier.send_all": send_one_then_fail})
        self.assertIn("error", calls)
        self.assertEqual(calls["emailer.send_jobs"].call_args.args[0], [{"job_id": "a"}])
        calls["dedupe.mark_notified"].assert_called_once_with("a")
        self.assertEqual(calls["scrape_state.record_search_success"].call_count, 1)

    def test_rejudge_failure_is_logged_and_run_continues(self) -> None:
        with self.assertLogs(level="ERROR") as logs:
            calls = self._deliver(
                pd.DataFrame(columns=["job_id"]), [],
                **{"_rejudge_stored": lambda *_args: (_ for _ in ()).throw(
                    RuntimeError("synthetic failure")
                )},
            )
        self.assertNotIn("error", calls)
        self.assertIn("rejudge=failed", "\n".join(logs.output))
        calls["scraper.run_all"].assert_called_once()
        calls["dedupe.filter_new"].assert_called_once()

    def test_combined_location_fills_a_missing_city(self) -> None:
        jobs = pd.DataFrame(
            [
                {"title": "A", "site": "linkedin", "location": "Pune, India"},
                {"title": "B", "site": "hirist", "city": "Delhi", "location": "India"},
            ]
        )
        outcome = scraper.ScrapeOutcome(jobs, {"linkedin": {"status": "success"}})
        calls = self._deliver(
            pd.DataFrame(columns=["job_id"]), [], **{"scraper.run_all": outcome}
        )
        scraped = calls["matcher.evaluate_jobs"].call_args_list[0].args[0]
        self.assertEqual(list(scraped["city"]), ["Pune, India", "Delhi"])

    def test_search_where_no_job_names_its_company_is_stored(self) -> None:
        config = _config()
        config["market_intelligence"] = {"enabled": True}
        now = datetime.now(timezone.utc).isoformat()
        jobs = pd.DataFrame([
            {
                "title": "Python FastAPI Backend Engineer", "company": None,
                "site": "indeed", "job_url": f"https://in.indeed.com/viewjob?jk={key}",
                "location": "Pune, India", "date_posted": now,
                "description": "Python and FastAPI backend services. " * 4,
            }
            for key in ("aaa1", "aaa2")
        ])
        calls = self._deliver(pd.DataFrame(), [], **{
            "load_config": config,
            "_rejudge_stored": None,
            "resume_profile.load_or_refresh": {
                "skills": ["python", "fastapi"], "roles": ["backend engineer"]
            },
            "scraper.run_all": scraper.ScrapeOutcome(
                jobs, {"indeed": {"status": "success"}}
            ),
            "matcher.evaluate_jobs": matcher.evaluate_jobs,
            "matcher.select_matches": matcher.select_matches,
            "dedupe.filter_new": dedupe.filter_new,
        })
        self.assertNotIn("error", calls)
        with dedupe._connect() as connection:
            stored = connection.execute("SELECT company FROM seen_jobs").fetchall()
        self.assertEqual([row[0] for row in stored], ["", ""])

    def test_search_is_not_checkpointed_when_storage_fails(self) -> None:
        def broken(_jobs):
            raise RuntimeError("disk full")

        external = scraper.ScrapeOutcome(
            pd.DataFrame(), {"mail_alerts": {"status": "success"}}
        )
        with patch.object(
            main.source_runner,
            "run_all",
            autospec=True,
            return_value=external,
        ), patch.object(
            main.mail_alerts, "commit_uids", autospec=True
        ) as commit_uids:
            calls = self._deliver(
                pd.DataFrame(), [], **{"dedupe.filter_new": broken}
            )
        self.assertIn("error", calls)
        calls["scrape_state.record_search_success"].assert_not_called()
        commit_uids.assert_not_called()

    def test_mail_uids_are_checkpointed_after_storage(self) -> None:
        external = scraper.ScrapeOutcome(
            pd.DataFrame(), {"mail_alerts": {"status": "partial_success"}}
        )
        with patch.object(
            main.source_runner,
            "run_all",
            autospec=True,
            return_value=external,
        ), patch.object(
            main.mail_alerts, "commit_uids", autospec=True
        ) as commit_uids:
            calls = self._deliver(pd.DataFrame(), [])

        self.assertNotIn("error", calls)
        calls["dedupe.filter_new"].assert_called_once()
        commit_uids.assert_called_once_with()

    def test_mail_position_waits_for_recorded_applications(self) -> None:
        external = scraper.ScrapeOutcome(
            pd.DataFrame(), {"mail_alerts": {"status": "success"}}
        )
        for error in (None, RuntimeError("Telegram"), sqlite3.OperationalError("busy")):
            with self.subTest(error=error), patch.object(
                main.source_runner, "run_all", autospec=True, return_value=external
            ), patch.object(
                main.mail_applications, "process", autospec=True, side_effect=error
            ) as process, patch.object(
                main.mail_alerts, "commit_uids", autospec=True
            ) as commit_uids:
                calls = self._deliver(pd.DataFrame(), [])
            self.assertNotIn("error", calls)
            process.assert_called_once_with([])
            self.assertEqual(commit_uids.call_count, int(error is None))

    def test_the_daily_pick_goes_out_with_buttons_and_is_remembered(self) -> None:
        picked = [
            {"job_id": str(number), "title": "Engineer", "company": "Acme"}
            for number in range(3)
        ]
        for emailed in (True, False):
            with self.subTest(emailed=emailed):
                order: list[str] = []

                def step(name: str, result: object = None):
                    return lambda *_args, **_kwargs: (order.append(name), result)[1]

                calls = self._deliver(
                    pd.DataFrame(columns=["job_id"]),
                    picked,
                    **{
                        "notifier.send_text": step("telegram"),
                        "market.mark_digest_sent": step("remember"),
                        "emailer.send_jobs": step("email", emailed),
                    },
                )
                # A crash while mailing must not send the message twice.
                # The first email step belongs to the immediate alerts.
                self.assertEqual(order[1:], ["telegram", "remember", "email"])
                self.assertNotIn("error", calls)
                calls["market.pick_daily_top"].assert_called_once_with(3)
                message = calls["notifier.send_text"].call_args
                self.assertIn("181 more", message.args[0])
                self.assertEqual(
                    len(message.kwargs["reply_markup"]["inline_keyboard"]), 3
                )
                self.assertEqual(calls["emailer.send_jobs"].call_args.args[0], picked)
                calls["market.mark_digest_sent"].assert_called_once_with(
                    "2026-08-22 09", ["0", "1", "2"]
                )
                self.assertEqual(calls["dedupe.mark_notified"].call_count, 3)

    def test_empty_evening_digest_is_skipped_but_an_empty_morning_one_is_sent(self) -> None:
        config = _config()
        config["notifications"] = {"mode": "digest_urgent", "digest_hours": [9, 18]}
        for slot, sent, marked in (
            ("2026-08-22 09", 1, ("2026-08-22 09", [])),
            ("2026-08-22 18", 0, ("2026-08-22 18",)),
        ):
            with self.subTest(slot=slot):
                calls = self._deliver(
                    pd.DataFrame(columns=["job_id"]), [],
                    **{"load_config": config, "market.digest_due": slot},
                )
                self.assertNotIn("error", calls)
                self.assertEqual(calls["notifier.send_text"].call_count, sent)
                calls["market.mark_digest_sent"].assert_called_once_with(*marked)
                self.assertEqual(
                    calls["market.digest_due"].call_args.kwargs["hours"], [9, 18]
                )

    def test_digest_failure_does_not_consume_the_daily_slot(self) -> None:
        config = _config()
        config["notifications"] = {
            "mode": "digest_urgent",
            "digest_hour": 9,
            "timezone": "Asia/Kolkata",
        }
        scraped = pd.DataFrame(
            [{"title": "Backend Engineer", "company": "Acme", "site": "linkedin"}]
        )
        evaluated = scraped.assign(match_score=9, matched=True)
        outcome = scraper.ScrapeOutcome(
            scraped, {"linkedin": {"status": "success", "results": 1}}
        )
        empty_urgent = pd.DataFrame(columns=["job_id"])

        with ExitStack() as stack:
            stack.enter_context(patch("job_radar.main.load_config", return_value=config))
            stack.enter_context(
                patch("job_radar.main.run_lock.single_instance", return_value=nullcontext())
            )
            stack.enter_context(patch("job_radar.main.notifier.validate_delivery_target"))
            stack.enter_context(
                patch("job_radar.main.application_tracker.run_automation", return_value=0)
            )
            stack.enter_context(
                patch(
                    "job_radar.main.resume_profile.load_or_refresh",
                    return_value={"skills": ["python"], "roles": ["backend engineer"]},
                )
            )
            stack.enter_context(
                patch("job_radar.main._selected_searches", return_value=config["searches"])
            )
            stack.enter_context(
                patch("job_radar.main.market.selected_market_searches", return_value=[])
            )
            stack.enter_context(patch("job_radar.main.scrape_state.start_run", return_value=8))
            stack.enter_context(patch("job_radar.main.scraper.run_all", return_value=outcome))
            stack.enter_context(patch("job_radar.main.dedupe.feedback_adjustments", return_value={}))
            stack.enter_context(patch("job_radar.main.matcher.evaluate_jobs", return_value=evaluated))
            stack.enter_context(patch("job_radar.main.matcher.select_matches", return_value=evaluated))
            stack.enter_context(patch("job_radar.main.dedupe.filter_new", return_value=evaluated))
            stack.enter_context(patch("job_radar.main.dedupe.expire_pending", return_value=0))
            stack.enter_context(
                patch("job_radar.main.dedupe.pending_notifications", return_value=pd.DataFrame())
            )
            stack.enter_context(
                patch("job_radar.main.market.pending_urgent_jobs", return_value=empty_urgent)
            )
            stack.enter_context(patch(
                "job_radar.main.market.digest_due", return_value="2026-08-22 09"
            ))
            pick = stack.enter_context(
                patch("job_radar.main.market.pick_daily_top", return_value=[])
            )
            stack.enter_context(patch("job_radar.main.market.inbox_count", return_value=0))
            stack.enter_context(
                patch(
                    "job_radar.main.notifier.send_text",
                    side_effect=RuntimeError("Telegram unavailable"),
                )
            )
            mark_digest = stack.enter_context(patch("job_radar.main.market.mark_digest_sent"))
            stack.enter_context(patch("job_radar.main.scrape_state.complete_run"))
            with self.assertRaisesRegex(RuntimeError, "Telegram unavailable"):
                main.run()

        pick.assert_called_once_with(3)
        mark_digest.assert_not_called()

    def test_urgent_delivery_passes_workflow_company_limit(self) -> None:
        config = _config()
        config["notifications"] = {"mode": "digest_urgent"}
        config["workflow"] = {"company_limit": 3}
        calls = self._deliver(
            pd.DataFrame(columns=["job_id"]), [], **{"load_config": config}
        )

        self.assertEqual(
            calls["market.pending_urgent_jobs"].call_args.kwargs["company_limit"],
            3,
        )

        default_calls = self._deliver(pd.DataFrame(columns=["job_id"]), [])
        self.assertEqual(
            default_calls["market.pending_urgent_jobs"].call_args.kwargs[
                "company_limit"
            ],
            2,
        )

    def test_alert_channels_in_both_modes(self) -> None:
        jobs = pd.DataFrame([{"job_id": str(index)} for index in range(3)])

        def sent(frame, on_sent):
            for job_id in frame["job_id"]:
                on_sent(job_id)
            return len(frame)

        for mode in ("digest_urgent", "realtime"):
            for telegram, email, configured in (
                (True, True, True), (True, False, True), (False, True, True),
                (False, False, True), (False, True, False),
            ):
                with self.subTest(mode=mode, channels=(telegram, email, configured)):
                    job_alerts.turn("telegram", telegram)
                    job_alerts.turn("email", email)
                    config = _config()
                    config["notifications"] = {"mode": mode}
                    config["matching"]["max_alerts_per_run"] = 2
                    calls = self._deliver(jobs, [], **{
                        "load_config": config,
                        "dedupe.pending_notifications": jobs,
                        "notifier.send_all": sent,
                        "emailer.configured": configured,
                    })
                    self.assertNotIn("error", calls)
                    active = telegram or email and configured
                    counts = calls["scrape_state.complete_run"].call_args.kwargs
                    self.assertEqual(counts["queued_count"], 2 if active else 0)
                    self.assertEqual(counts["deferred_count"], 1 if active else 3)
                    self.assertEqual(counts["sent_count"], 2 if active else 0)
                    self.assertEqual(
                        calls["notifier.send_all"].call_count, int(telegram)
                    )
                    self.assertEqual(calls["emailer.send_jobs"].call_count,
                                     int(email and active))
                    self.assertEqual(calls["dedupe.mark_notified"].call_count,
                                     2 if active else 0)
                    calls["market.mark_digest_sent"].assert_not_called()
                    calls["dedupe.filter_new"].assert_called_once()
                    calls["dedupe.expire_pending"].assert_called_once()
                    calls["automations.run_for_new_jobs"].assert_called_once()

    def test_email_only_failure_retries_in_both_modes(self) -> None:
        job_alerts.turn("telegram", False)
        mark_notified = dedupe.mark_notified
        for mode in ("digest_urgent", "realtime"):
            config = _config()
            config["notifications"] = {"mode": mode}
            dedupe.filter_new(pd.DataFrame([{
                "title": "Backend Engineer", "company": f"Invented Meadow {mode}",
                "site": "manual", "job_url": f"https://example.test/{mode}",
            }]))
            for accepted in (False, True):
                with self.subTest(mode=mode, accepted=accepted):
                    pending = dedupe.pending_notifications()
                    self.assertEqual(len(pending), 1)
                    calls = self._deliver(pending, [], **{
                        "load_config": config,
                        "dedupe.pending_notifications": pending,
                        "dedupe.mark_notified": mark_notified,
                        "emailer.configured": True,
                        "emailer.send_jobs": accepted,
                    })
                    self.assertNotIn("error", calls)
                    counts = calls["scrape_state.complete_run"].call_args.kwargs
                    self.assertEqual(counts["sent_count"], int(accepted))
                    self.assertEqual(counts["queued_count"], 1)
                    self.assertEqual(len(dedupe.pending_notifications()),
                                     0 if accepted else 1)

    def test_digest_channels_and_email_failure_retry(self) -> None:
        picked = [{"job_id": "digest", "title": "Engineer",
                   "company": "Invented Fern"}]
        for telegram, email, configured, accepted in (
            (True, True, True, True), (True, True, True, False),
            (True, False, True, True), (False, True, True, False),
            (False, True, True, True), (False, False, True, True),
            (False, True, False, True),
        ):
            with self.subTest(channels=(telegram, email, configured, accepted)):
                job_alerts.turn("telegram", telegram)
                job_alerts.turn("email", email)
                calls = self._deliver(pd.DataFrame(columns=["job_id"]), picked, **{
                    "emailer.configured": configured,
                    "emailer.send_jobs": accepted,
                })
                self.assertNotIn("error", calls)
                delivered = telegram or email and configured and accepted
                self.assertEqual(calls["notifier.send_text"].call_count, int(telegram))
                self.assertEqual(calls["dedupe.mark_notified"].call_count,
                                 int(delivered))
                self.assertEqual(calls["market.mark_digest_sent"].call_count,
                                 int(delivered))
                if delivered:
                    calls["market.mark_digest_sent"].assert_called_once_with(
                        "2026-08-22 09", ["digest"]
                    )
                self.assertEqual(
                    calls["scrape_state.complete_run"].call_args.kwargs["sent_count"],
                    int(delivered),
                )

    def test_empty_digest_only_closes_with_an_available_channel(self) -> None:
        for email, configured in ((True, True), (True, False), (False, True)):
            job_alerts.turn("telegram", False)
            job_alerts.turn("email", email)
            calls = self._deliver(pd.DataFrame(columns=["job_id"]), [], **{
                "market.digest_due": "2026-08-22 09",
                "emailer.configured": configured,
            })
            self.assertNotIn("error", calls)
            self.assertEqual(calls["market.mark_digest_sent"].call_count,
                             int(email and configured))
            calls["notifier.send_text"].assert_not_called()
            calls["emailer.send_jobs"].assert_not_called()
            calls["dedupe.mark_notified"].assert_not_called()

    def test_switch_read_failure_does_not_stop_search(self) -> None:
        jobs = pd.DataFrame([{"job_id": "a" * 64, "title": "Engineer"}])
        with patch.object(job_alerts, "_off", side_effect=sqlite3.OperationalError):
            calls = self._deliver(jobs, [], **{"notifier.send_all": 1})
        self.assertNotIn("error", calls)
        calls["notifier.send_all"].assert_not_called()
        calls["emailer.send_jobs"].assert_not_called()
        calls["dedupe.mark_notified"].assert_not_called()
        calls["market.mark_digest_sent"].assert_not_called()
        calls["scrape_state.complete_run"].assert_called_once()

    def test_resuming_alerts_keeps_urgent_age_and_count_limits(self) -> None:
        config = _config()
        config["notifications"] = {"mode": "digest_urgent"}
        config["matching"]["max_alerts_per_run"] = 2
        now = datetime.now(timezone.utc)
        jobs = pd.DataFrame([{
            "title": "Backend Engineer", "company": f"Invented Orchard {index}",
            "site": "manual", "job_url": f"https://example.test/resume-{index}",
            "country_eligible": True, "country_eligibility": "India",
            "matched": True, "match_score": 12, "action_priority": 90,
            "date_posted": (now - timedelta(hours=age)).isoformat(),
        } for index, age in enumerate((25, 2, 2, 2))])
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1)
        select_urgent = market.pending_urgent_jobs
        mark_notified = dedupe.mark_notified
        job_alerts.turn("telegram", False)
        job_alerts.turn("email", False)

        for on, expected in ((False, 0), (True, 2)):
            job_alerts.turn("email", on)
            calls = self._deliver(pd.DataFrame(), [], **{
                "load_config": config,
                "_rejudge_stored": None,
                "dedupe.pending_notifications": dedupe.pending_notifications(),
                "market.pending_urgent_jobs": select_urgent,
                "dedupe.mark_notified": mark_notified,
                "emailer.configured": True,
            })
            self.assertNotIn("error", calls)
            counts = calls["scrape_state.complete_run"].call_args.kwargs
            self.assertEqual(counts["sent_count"], expected)
        self.assertEqual(len(dedupe.pending_notifications()), 2)
        emailed = calls["emailer.send_jobs"].call_args.args[0]
        self.assertEqual(len(emailed), 2)
        self.assertNotIn(dedupe.job_id_for(jobs.iloc[0]),
                         [job["job_id"] for job in emailed])

    def test_email_digest_slot_stays_open_until_retry_succeeds(self) -> None:
        job_alerts.turn("telegram", False)
        picked = [{"job_id": "digest-retry", "title": "Engineer",
                   "company": "Invented Petal"}]
        now = datetime(2026, 8, 22, 10, tzinfo=timezone.utc)
        due = market.digest_due
        mark_sent = market.mark_digest_sent
        for accepted in (False, True):
            self.assertEqual(due(now=now), "2026-08-22 09")
            calls = self._deliver(pd.DataFrame(columns=["job_id"]), picked, **{
                "market.digest_due": lambda **kwargs: due(now=now, **kwargs),
                "market.mark_digest_sent": mark_sent,
                "emailer.configured": True,
                "emailer.send_jobs": accepted,
            })
            self.assertNotIn("error", calls)
            self.assertEqual(due(now=now), None if accepted else "2026-08-22 09")

    def test_paused_job_alerts_keep_employer_replies_and_health_checks(self) -> None:
        job_alerts.turn("telegram", False)
        job_alerts.turn("email", False)
        external = scraper.ScrapeOutcome(
            pd.DataFrame(), {"mail_alerts": {"status": "success"}}
        )
        with (
            patch.object(main.source_runner, "run_all", return_value=external),
            patch.object(main.mail_applications, "process"),
            patch.object(main.mail_alerts, "pending_events", return_value=[]),
            patch.object(main.mail_alerts, "format_replies", return_value=["A reply"]),
            patch.object(main.mail_alerts, "commit_uids"),
        ):
            calls = self._deliver(pd.DataFrame(columns=["job_id"]), [])
        self.assertNotIn("error", calls)
        calls["notifier.send_text"].assert_called_once_with("A reply")
        calls["application_tracker.run_automation"].assert_called_once()
        calls["_maybe_send_health_alert"].assert_called_once()
        calls["_maybe_send_provider_alert"].assert_called_once()

    def test_email_jobs_adds_outreach_to_copies_of_first_ten(self) -> None:
        jobs = [{"job_id": f"job-{index}"} for index in range(12)]

        def draft(job_id: str, skills: list[str]) -> dict:
            if job_id == "job-1":
                raise ValueError("not in market")
            if job_id == "job-2":
                raise sqlite3.OperationalError("locked")
            return {"short_message": f"Note {job_id}"}

        with patch(
            "job_radar.main.load_config",
            return_value={"resume": {"cache_path": "data/profile.json"}},
        ), patch(
            "job_radar.main.resume_profile.saved_skills", return_value=["python"]
        ) as saved_skills, patch(
            "job_radar.main.outreach.draft", side_effect=draft
        ) as draft_messages, patch(
            "job_radar.main.emailer.send_jobs", return_value=True
        ) as send_jobs:
            self.assertTrue(main._email_jobs(jobs, "New match"))

        sent = send_jobs.call_args.args[0]
        saved_skills.assert_called_once_with("data/profile.json")
        self.assertEqual(draft_messages.call_count, 10)
        self.assertEqual(
            draft_messages.call_args_list[0].args, ("job-0", ["python"])
        )
        for job in jobs:
            self.assertNotIn("outreach", job)
        self.assertEqual(sent[0]["outreach"], {"short_message": "Note job-0"})
        for index in (1, 2, 10, 11):
            self.assertNotIn("outreach", sent[index])
        self.assertIs(sent[10], jobs[10])

    def test_dry_run_does_not_validate_send_or_write_sqlite(self) -> None:
        config = _config()
        config["scraping"]["fetch_descriptions"] = True
        scraped = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "company": "Acme",
                    "site": "linkedin",
                    "job_url": "https://www.linkedin.com/jobs/view/1",
                }
            ]
        )
        outcome = scraper.ScrapeOutcome(
            scraped, {"google": {"status": "success", "results": 1}}
        )
        evaluated = scraped.assign(
            required_experience=None,
            country_eligible=True,
            country_eligibility="country not listed",
            exclusion_reason=None,
            match_score=9,
            match_reasons="backend",
            matched=True,
        )

        with patch("job_radar.main.load_config", return_value=config), patch(
            "job_radar.main.run_lock.single_instance", return_value=nullcontext()
        ), patch(
            "job_radar.main.notifier.validate_delivery_target"
        ) as validate, patch(
            "job_radar.main.resume_profile.load_or_refresh",
            return_value={"skills": ["python"], "roles": ["backend engineer"]},
        ) as load_profile, patch(
            "job_radar.main._selected_searches", return_value=config["searches"]
        ), patch(
            "job_radar.main.scraper.run_all", return_value=outcome
        ) as run_all, patch(
            "job_radar.main.dedupe.feedback_adjustments", return_value={}
        ), patch(
            "job_radar.main.matcher.evaluate_jobs", return_value=evaluated
        ), patch(
            "job_radar.main.matcher.select_matches", return_value=evaluated
        ), patch(
            "job_radar.main.dedupe.seen_status",
            return_value=pd.Series([False]),
        ), patch(
            "job_radar.main.scrape_state.start_run"
        ) as start_run, patch(
            "job_radar.main.dedupe.filter_new"
        ) as filter_new, patch(
            "job_radar.main.notifier.send_all"
        ) as send_all, patch(
            "job_radar.main.application_tracker.run_automation"
        ) as application_automation, patch.object(
            main, "_rejudge_stored", autospec=True
        ) as rejudge, patch.object(
            enrich, "_linkedin", return_value=("Python backend services. " * 5, None)
        ) as fetch, patch.object(enrich.time, "sleep"), patch.object(
            main, "_describe_stored"
        ) as describe:
            main.main(["--dry-run"])

        validate.assert_not_called()
        start_run.assert_not_called()
        filter_new.assert_not_called()
        send_all.assert_not_called()
        application_automation.assert_not_called()
        rejudge.assert_not_called()
        describe.assert_not_called()
        fetch.assert_called_once()
        self.assertFalse(dedupe.DATABASE_PATH.exists())
        self.assertFalse(run_all.call_args.kwargs["persist_state"])
        self.assertFalse(load_profile.call_args.kwargs["write_cache"])

    def test_external_jobs_join_jobspy_results_before_matching(self) -> None:
        config = _config()
        config["external_sources"] = {
            "enabled": True,
            "sources": {
                "cutshort": {"enabled": True, "interval_hours": 6}
            },
        }
        jobspy_jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "company": "JobSpy Co",
                    "site": "google",
                }
            ]
        )
        external_jobs = pd.DataFrame(
            [
                {
                    "title": "Python Engineer",
                    "company": "Cutshort Co",
                    "site": "cutshort",
                }
            ]
        )
        jobspy_outcome = scraper.ScrapeOutcome(
            jobspy_jobs, {"google": {"status": "success"}}
        )
        external_outcome = scraper.ScrapeOutcome(
            external_jobs, {"cutshort": {"status": "success"}}
        )

        def evaluate(jobs, *_args, **_kwargs):
            self.assertEqual(len(jobs), 2)
            return jobs.assign(
                required_experience=None,
                country_eligible=True,
                country_eligibility="country not listed",
                exclusion_reason=None,
                match_score=8,
                match_reasons="backend",
                matched=True,
            )

        with patch("job_radar.main.load_config", return_value=config), patch(
            "job_radar.main.run_lock.single_instance", return_value=nullcontext()
        ), patch(
            "job_radar.main.resume_profile.load_or_refresh",
            return_value={"skills": ["python"], "roles": ["backend engineer"]},
        ), patch(
            "job_radar.main._selected_searches", return_value=config["searches"]
        ), patch(
            "job_radar.main.scraper.run_all", return_value=jobspy_outcome
        ), patch(
            "job_radar.main.source_runner.run_all", return_value=external_outcome
        ), patch(
            "job_radar.main.dedupe.feedback_adjustments", return_value={}
        ), patch(
            "job_radar.main.matcher.evaluate_jobs", side_effect=evaluate
        ), patch(
            "job_radar.main.matcher.select_matches", return_value=pd.DataFrame()
        ), patch(
            "job_radar.main._print_explanations"
        ):
            main.main(["--dry-run"])


class RejudgeTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.enterContext(
            patch.object(dedupe, "DATABASE_PATH", Path(temporary.name) / "jobs.db")
        )
        self.config = _config()
        self.config["matching"]["other_stack_title_terms"] = ["java"]
        self.python = {"skills": ["python"], "primary_languages": ["python"]}
        self.java = {"skills": ["java"], "primary_languages": ["java"]}
        self.jobs = pd.DataFrame(
            [
                {
                    "title": f"{language} Backend Engineer",
                    "company": "Cloudfern",
                    "site": "ats:fixture",
                    "job_url": f"https://example.test/{language}",
                    "description": f"Required {language} engineering experience. " * 4,
                    "country": "India",
                    "is_remote": False,
                }
                for language in ("Java", "Python")
            ]
        )

    def _evaluate(self, jobs, profile):
        return market.add_action_scores(
            opportunity.score_jobs(
                matcher.evaluate_jobs(
                    jobs, profile, **main._matching_options(self.config, profile)
                )
            )
        )

    def _seed(self):
        evaluated = self._evaluate(self.jobs, self.python)
        market.persist_evaluated(evaluated, 1)
        dedupe.filter_new(evaluated[evaluated["matched"]])
        return evaluated

    def _rejudge(self, profile):
        main._rejudge_stored(
            profile, main._matching_options(self.config, profile), {}, 7
        )

    def _rows(self, sql, parameters=()):
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            return connection.execute(sql, parameters).fetchall()

    def test_rejudging_lets_a_waiting_save_in_between_small_batches(self):
        self._seed()
        writes = []

        def save(_seconds):
            with sqlite3.connect(dedupe.DATABASE_PATH, timeout=0) as connection:
                connection.execute(
                    "INSERT OR REPLACE INTO runtime_state(key, value) VALUES('x', '1')"
                )
            writes.append(1)

        batch = main._rejudge_batch
        with patch.object(main.time, "sleep", save), patch.object(
            main, "_rejudge_batch",
            lambda *args, limit: batch(*args, limit=1 if limit == 50 else limit),
        ):
            self._rejudge(self.java)
        self.assertEqual(len(writes), 2)

    def test_cv_switch_rejudges_both_ways_and_revives_only_unsent_alerts(self):
        self._seed()
        original = self._rows(
            "SELECT job_id, first_seen_at, last_seen_at, raw_payload "
            "FROM market_jobs ORDER BY job_id"
        )
        self._rejudge(self.python)
        with self.assertLogs(level="INFO") as logs:
            self._rejudge(self.java)
        self.assertIn("judged=2 gained=1 removed=0", "\n".join(logs.output))
        self.assertEqual(len(dedupe.pending_notifications()), 2)
        with self.assertLogs(level="INFO") as logs:
            self._rejudge(self.python)
        self.assertIn("gained=0 removed=1", "\n".join(logs.output))
        self.assertEqual(
            list(dedupe.pending_notifications()["title"]), ["Python Backend Engineer"]
        )
        self._rejudge(self.java)
        self.assertEqual(len(dedupe.pending_notifications()), 2)
        java_id = dedupe.job_id_for(self.jobs.iloc[0])
        dedupe.mark_notified(java_id)
        self._rejudge(self.python)
        self._rejudge(self.java)
        self.assertEqual(
            list(dedupe.pending_notifications()["title"]), ["Python Backend Engineer"]
        )
        self.assertEqual(
            self._rows(
                "SELECT job_id, first_seen_at, last_seen_at, raw_payload "
                "FROM market_jobs ORDER BY job_id"
            ),
            original,
        )
        fresh = self._evaluate(self.jobs, self.java)
        columns = [
            "match_score",
            "match_reasons",
            "required_experience",
            "country_eligible",
            "country_eligibility",
            "opportunity_score",
            "opportunity_reasons",
            "action_priority",
            "action_reasons",
            "exclusion_reason",
            "matched",
        ]
        for _, row in fresh.iterrows():
            stored = self._rows(
                f"SELECT {','.join(columns)} FROM market_jobs WHERE job_id = ?",
                (dedupe.job_id_for(row),),
            )[0]
            expected = tuple(market._json_value(row[key]) for key in columns)
            self.assertEqual(stored, expected)

    def test_same_fingerprint_does_no_scoring_or_extraction(self):
        self._seed()
        self._rejudge(self.python)
        with (
            patch.object(matcher, "evaluate_jobs", autospec=True) as evaluate,
            patch.object(market, "extract_requirements", autospec=True) as extract,
            patch.object(market, "_connection", wraps=market._connection) as connect,
        ):
            self._rejudge(self.python)
        evaluate.assert_not_called()
        extract.assert_not_called()
        connect.assert_called_once_with(read_only=True)

    def test_changed_feedback_rejudges_once_without_alerting_old_jobs(self):
        self.jobs = pd.concat(
            [
                self.jobs.iloc[[1]].assign(job_url=f"https://example.test/{label}")
                for label in ("old", "fresh")
            ],
            ignore_index=True,
        )
        self.config["matching"]["minimum_score"] = 10
        options = main._matching_options(self.config, self.python)
        penalty = {"preferred_skills": [], "penalized_companies": ["cloudfern"]}
        evaluated = market.add_action_scores(opportunity.score_jobs(
            matcher.evaluate_jobs(self.jobs, self.python, feedback=penalty, **options)
        ))
        self.assertFalse(evaluated["matched"].any())
        market.persist_evaluated(evaluated, 1)
        ids = [dedupe.job_id_for(row) for _, row in self.jobs.iterrows()]
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute(
                "UPDATE market_jobs SET first_seen_at = datetime('now', '-10 days') "
                "WHERE job_id = ?", (ids[0],),
            )
        main._rejudge_stored(self.python, options, penalty, 7)
        main._rejudge_stored(self.python, options, dedupe.feedback_adjustments(), 7)
        self.assertEqual(self._rows("SELECT DISTINCT matched FROM market_jobs"), [(1,)])
        self.assertEqual(list(dedupe.pending_notifications()["job_id"]), [ids[1]])
        # Rejudging must not change the feedback, or every run would rejudge again.
        dedupe.record_feedback(ids[1], "relevant")
        main._rejudge_stored(self.python, options, dedupe.feedback_adjustments(), 7)
        with patch.object(matcher, "evaluate_jobs", autospec=True) as evaluate:
            main._rejudge_stored(self.python, options, dedupe.feedback_adjustments(), 7)
        evaluate.assert_not_called()

    def test_changed_options_or_rule_bytes_trigger_rejudging_without_semantic_api(self):
        self._seed()
        with patch.object(
            main.semantic, "apply_semantic_scoring", autospec=True
        ) as api:
            self._rejudge(self.python)
            self.config["matching"]["minimum_score"] = 99
            with self.assertLogs(level="INFO") as logs:
                self._rejudge(self.python)
            self.assertIn("judged=2 gained=0 removed=1", "\n".join(logs.output))
            read_bytes = Path.read_bytes
            with (
                patch.object(
                    Path,
                    "read_bytes",
                    autospec=True,
                    side_effect=lambda path: read_bytes(path) + b"\n",
                ),
                patch.object(
                    matcher, "evaluate_jobs", wraps=matcher.evaluate_jobs
                ) as evaluate,
            ):
                self._rejudge(self.python)
            evaluate.assert_called_once()
        api.assert_not_called()

    def test_legacy_hn_matches_are_removed_even_after_thirty_days(self):
        jobs = pd.DataFrame(
            [
                {
                    "title": title,
                    "company": "Cloudfern",
                    "site": "hn_whos_hiring",
                    "job_url": f"https://example.test/hn/{index}",
                    "description": "Python",
                    "is_remote": True,
                    "matched": True,
                    "match_score": 10,
                }
                for index, title in enumerate(
                    (
                        "I'm Vexa, A Software Engineer focused on Python",
                        "Backend Engineer | ONSITE | no remote",
                        "Backend Engineer | REMOTE (EEA)",
                    )
                )
            ]
        )
        market.persist_evaluated(jobs, 1)
        dedupe.filter_new(jobs)
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute(
                "UPDATE market_jobs SET last_seen_at = datetime('now', '-40 days')"
            )
        self._rejudge(self.python)
        reasons = self._rows("SELECT exclusion_reason, matched FROM market_jobs")
        self.assertTrue(all(not matched for _, matched in reasons))
        self.assertTrue(any(reason == "job seeker post" for reason, _ in reasons))
        self.assertTrue(dedupe.pending_notifications().empty)

    def test_null_and_nan_inputs_keep_fresh_pipeline_decisions(self):
        self.jobs["country"] = [None, float("nan")]
        self.jobs["is_remote"] = [float("nan"), None]
        self.jobs["description"] = [None, float("nan")]
        self.jobs["date_posted"] = [None, float("nan")]
        self.jobs["required_experience"] = [float("nan"), None]
        expected = self._seed()
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute("UPDATE market_jobs SET match_score = -1, matched = 0")
        self._rejudge(self.python)
        fields = [
            "match_score",
            "match_reasons",
            "required_experience",
            "country_eligible",
            "country_eligibility",
            "opportunity_score",
            "action_priority",
            "exclusion_reason",
            "matched",
        ]
        for _, row in expected.iterrows():
            stored = self._rows(
                f"SELECT {','.join(fields)} FROM market_jobs WHERE job_id = ?",
                (dedupe.job_id_for(row),),
            )[0]
            self.assertEqual(
                stored, tuple(market._json_value(row[key]) for key in fields)
            )

    def test_stored_values_override_raw_and_requirements_are_rebuilt(self):
        self.jobs["description"] = None
        self.jobs["country"] = None
        self.jobs["is_remote"] = None
        self._seed()
        description = "Required Java and Kafka engineering experience. " * 4
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute(
                """UPDATE market_jobs SET description = ?, country = 'India',
                   is_remote = 1, date_posted = CURRENT_TIMESTAMP,
                   description_complete = 1, extractor_version = 0""",
                (description,),
            )
            connection.execute(
                """INSERT INTO job_requirements
                   (job_id, normalized_term, category, requirement_type,
                    confidence, evidence_excerpt, extractor_version)
                   SELECT job_id, 'obsolete', 'language', 'required', 1, 'old', 0
                   FROM market_jobs"""
            )
        self._rejudge(self.java)
        self.assertEqual(
            self._rows("SELECT DISTINCT extractor_version FROM market_jobs"),
            [(market.EXTRACTOR_VERSION,)],
        )
        self.assertEqual(
            self._rows(
                "SELECT DISTINCT normalized_term FROM job_requirements ORDER BY 1"
            ),
            [("java",), ("kafka",)],
        )
        self.assertEqual(
            self._rows("SELECT DISTINCT country_eligibility FROM market_jobs"),
            [("remote",)],
        )
        self.assertTrue(
            all(
                "remote +5" in row[0]
                for row in self._rows("SELECT opportunity_reasons FROM market_jobs")
            )
        )

    def test_old_gain_stays_in_inbox_and_reviewed_jobs_keep_their_state(self):
        self.jobs = pd.concat(
            [
                self.jobs.iloc[[0]].assign(job_url=f"https://example.test/{label}")
                for label in ("old", "triaged", "applied", "stale")
            ],
            ignore_index=True,
        )
        self._seed()
        ids = [dedupe.job_id_for(row) for _, row in self.jobs.iterrows()]
        market.set_triage(ids[1], "save", notes="Keep this decision")
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute(
                "UPDATE market_jobs SET first_seen_at = datetime('now', '-10 days') "
                "WHERE job_id = ?",
                (ids[0],),
            )
            connection.execute(
                "UPDATE market_jobs SET last_seen_at = datetime('now', '-31 days') "
                "WHERE job_id = ?",
                (ids[3],),
            )
        dedupe.filter_new(self.jobs.iloc[[2]])
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute(
                """INSERT INTO applications(job_id, applied_at, status, last_contact,
                   notes) VALUES (?, '2026-01-01', 'submitted', '2026-01-01', 'keep')""",
                (ids[2],),
            )
        triage = self._rows("SELECT * FROM job_triage")
        application = self._rows("SELECT * FROM applications")
        self._rejudge(self.java)
        self.assertEqual(self._rows("SELECT * FROM job_triage"), triage)
        self.assertEqual(self._rows("SELECT * FROM applications"), application)
        self.assertTrue(dedupe.pending_notifications().empty)
        self.assertEqual(
            self._rows("SELECT matched FROM market_jobs WHERE job_id = ?", (ids[3],)),
            [(0,)],
        )
        self.assertEqual(len(market.today()), 1)
        dedupe.filter_new(self._evaluate(self.jobs.iloc[:3], self.java))
        self.assertTrue(dedupe.pending_notifications().empty)

    def test_failure_in_later_batch_keeps_finished_batches_and_is_retried(self):
        self.jobs = pd.concat(
            [
                self.jobs.iloc[[0]].assign(
                    job_url=f"https://example.test/batch/{index}"
                )
                for index in range(201)
            ],
            ignore_index=True,
        )
        self._seed()
        self._rejudge(self.python)
        evaluate = matcher.evaluate_jobs
        calls = 0

        def fail_second(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("synthetic second batch failure")
            return evaluate(*args, **kwargs)

        with patch.object(matcher, "evaluate_jobs", side_effect=fail_second):
            with self.assertRaisesRegex(RuntimeError, "second batch"):
                self._rejudge(self.java)
        self.assertEqual(calls, 2)
        self.assertEqual(self._rows("SELECT SUM(matched) FROM market_jobs"), [(50,)])
        # The old CV counts as unjudged too, so switching back repairs the batch.
        self.assertNotIn("judged_with", dict(self._rows("SELECT * FROM runtime_state")))
        self._rejudge(self.python)
        self.assertEqual(self._rows("SELECT SUM(matched) FROM market_jobs"), [(0,)])
        self._rejudge(self.java)
        # No alert is lost for a batch that was saved before the failure.
        self.assertEqual(self._rows("SELECT COUNT(*) FROM seen_jobs"), [(201,)])
        self.assertEqual(self._rows("SELECT SUM(matched) FROM market_jobs"), [(201,)])
