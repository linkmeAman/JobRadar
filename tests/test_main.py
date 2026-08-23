"""Integration-style tests for Job Radar orchestration."""

from __future__ import annotations

import os
import sys
import types
import unittest
from contextlib import ExitStack, nullcontext
from unittest.mock import patch

import pandas as pd

jobspy_stub = types.ModuleType("jobspy")
jobspy_stub.scrape_jobs = lambda **_params: pd.DataFrame()
sys.modules.setdefault("jobspy", jobspy_stub)

from job_radar import main, scraper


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
            return_value=(1, 2),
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
                patch("job_radar.main.application_tracker.run_automation", return_value=(0, 0))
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
            stack.enter_context(patch("job_radar.main.market.claim_urgent", return_value=set()))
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

        today.assert_called_once_with(8, 2, pending_only=True)
        mark_digest.assert_not_called()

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
