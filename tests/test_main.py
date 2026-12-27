"""Integration-style tests for Job Radar orchestration."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from contextlib import ExitStack, nullcontext
from pathlib import Path
from unittest.mock import patch

import pandas as pd

jobspy_stub = types.ModuleType("jobspy")
jobspy_stub.scrape_jobs = lambda **_params: pd.DataFrame()
sys.modules.setdefault("jobspy", jobspy_stub)

from job_radar import main, resume_profile, scraper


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
        "searches": [{"name": "one"}, {"name": "two"}],
    }


class MainTests(unittest.TestCase):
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
        with patch.dict(
            os.environ,
            {
                "JOB_RADAR_RESUME_PATHS":
                "/app/resumes/one.pdf,/app/resumes/two.pdf"
            },
            clear=False,
        ):
            config = main.load_config()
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
            "auto_apply.enqueue_eligible": [],
            "dedupe.expire_pending": 0,
            "dedupe.pending_notifications": pd.DataFrame(),
            "dedupe.mark_notified": None,
            "market.pending_urgent_jobs": urgent,
            "market.digest_due": bool(waiting),
            "market.today": waiting,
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

    def test_digest_marks_only_what_was_really_sent(self) -> None:
        waiting = [
            {"job_id": str(number), "title": "Engineer", "company": "Acme"}
            for number in range(20)
        ]
        for emailed, marked in ((True, 20), (False, 8)):
            with self.subTest(emailed=emailed):
                calls = self._deliver(
                    pd.DataFrame(columns=["job_id"]),
                    waiting,
                    **{"emailer.send_jobs": emailed},
                )
                self.assertNotIn("error", calls)
                self.assertEqual(calls["dedupe.mark_notified"].call_count, marked)
                self.assertIn("12 more", calls["notifier.send_text"].call_args.args[0])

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
            stack.enter_context(patch("job_radar.main.auto_apply.enqueue_eligible", return_value=[]))
            stack.enter_context(patch("job_radar.main.dedupe.expire_pending", return_value=0))
            stack.enter_context(
                patch("job_radar.main.dedupe.pending_notifications", return_value=pd.DataFrame())
            )
            stack.enter_context(
                patch("job_radar.main.market.pending_urgent_jobs", return_value=empty_urgent)
            )
            stack.enter_context(patch("job_radar.main.market.digest_due", return_value=True))
            today = stack.enter_context(patch("job_radar.main.market.today", return_value=[]))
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

        today.assert_called_once_with(50, 2, pending_only=True)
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
        scraped = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "company": "Acme",
                    "site": "google",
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
        ) as application_automation:
            main.main(["--dry-run"])

        validate.assert_not_called()
        start_run.assert_not_called()
        filter_new.assert_not_called()
        send_all.assert_not_called()
        application_automation.assert_not_called()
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
