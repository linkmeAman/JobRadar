"""Tests for Telegram retry behavior."""

from __future__ import annotations

import os
import unittest
from unittest.mock import patch

import pandas as pd
import requests

from job_radar import notifier


class FakeResponse:
    def __init__(self, status_code: int, payload: dict, headers: dict | None = None):
        self.status_code = status_code
        self.payload = payload
        self.headers = headers or {}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            error = requests.HTTPError(f"HTTP {self.status_code}")
            error.response = self
            raise error

    def json(self) -> dict:
        return self.payload


class NotifierTests(unittest.TestCase):
    def setUp(self) -> None:
        self.environment = patch.dict(
            os.environ,
            {
                "TELEGRAM_BOT_TOKEN": "123456789:example_secret",
                "TELEGRAM_CHAT_ID": "987654321",
            },
            clear=False,
        )
        self.environment.start()
        self.job = pd.DataFrame(
            [
                {
                    "job_id": "job-1",
                    "title": "Backend Engineer",
                    "company": "Acme",
                    "is_remote": True,
                    "job_url": "https://example.test/job-1",
                }
            ]
        )

    def tearDown(self) -> None:
        self.environment.stop()

    def test_rate_limit_is_retried_using_telegram_delay(self) -> None:
        responses = [
            FakeResponse(429, {"ok": False, "parameters": {"retry_after": 2}}),
            FakeResponse(200, {"ok": True}),
        ]
        delivered: list[str] = []

        with patch("job_radar.notifier.requests.post", side_effect=responses) as post, patch(
            "job_radar.notifier.time.sleep"
        ) as sleep:
            sent = notifier.send_all(self.job, on_sent=delivered.append)

        self.assertEqual(sent, 1)
        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once_with(2.0)
        self.assertEqual(delivered, ["job-1"])

    def test_document_upload_hides_the_token_when_it_fails(self) -> None:
        with patch(
            "job_radar.notifier.requests.post",
            return_value=FakeResponse(200, {"ok": True}),
        ) as post:
            notifier.send_document("Dana CV.pdf", b"%PDF")
        self.assertTrue(post.call_args.args[0].endswith("/sendDocument"))
        self.assertEqual(
            post.call_args.kwargs["files"]["document"],
            ("Dana CV.pdf", b"%PDF", "application/pdf"),
        )
        for answer in (
            {"side_effect": requests.ConnectionError("bot123456789:example_secret")},
            {"return_value": FakeResponse(200, {"ok": False})},
        ):
            with patch(
                "job_radar.notifier.requests.post", **answer
            ), self.assertRaises(RuntimeError) as raised:
                notifier.send_document("Dana CV.pdf", b"%PDF")
            self.assertNotIn("secret", str(raised.exception))

    def test_forbidden_response_is_not_retried(self) -> None:
        with patch(
            "job_radar.notifier.requests.post",
            return_value=FakeResponse(403, {"ok": False}),
        ) as post, self.assertRaisesRegex(RuntimeError, "HTTP 403"):
            notifier.send_all(self.job)

        self.assertEqual(post.call_count, 1)

    def test_job_message_includes_feedback_identifier(self) -> None:
        message = notifier.format_job_message(self.job.iloc[0])
        self.assertIn("🆔 job-1", message)

    def test_job_message_explains_fit_and_action_context(self) -> None:
        job = self.job.iloc[0].copy()
        job["match_score"] = 11
        job["match_reasons"] = "api, python, django"
        job["action_priority"] = 59
        job["required_experience"] = 4
        job["site"] = "linkedin"

        message = notifier.format_job_message(job)

        self.assertIn("🎯 Fit score: 11", message)
        self.assertIn("🧩 Match: api, python, django", message)
        self.assertIn("⚡ Action priority: 59/100", message)
        self.assertIn("🔎 LinkedIn", message)
        self.assertIn("💼 Experience: 4+ years", message)

    def test_job_message_shows_warnings_but_not_other_labels(self) -> None:
        job = self.job.iloc[0].copy()
        job["opportunity_reasons"] = (
            "fit 40/65, reposted -10, warning: asks for a fee or deposit -20"
        )
        message = notifier.format_job_message(job)
        self.assertIn("⚠️ Check first: asks for a fee or deposit\n", message)
        self.assertNotIn("reposted", message)

    def test_send_all_adds_inline_job_actions(self) -> None:
        with patch(
            "job_radar.notifier.requests.post",
            return_value=FakeResponse(200, {"ok": True}),
        ) as post:
            notifier.send_all(self.job)

        payload = post.call_args.kwargs["json"]
        self.assertEqual(
            payload["reply_markup"]["inline_keyboard"][0][0]["callback_data"],
            "jr:apply:job-1",
        )
        self.assertEqual(
            payload["reply_markup"]["inline_keyboard"][1][1]["url"],
            "https://example.test/job-1",
        )
        self.assertEqual(
            payload["reply_markup"]["inline_keyboard"][0][2]["callback_data"],
            "jr:skip:job-1",
        )
        self.assertEqual(
            payload["reply_markup"]["inline_keyboard"][1][0]["callback_data"],
            "jr:network:job-1",
        )
        self.assertTrue(payload["disable_web_page_preview"])

    def test_health_alert_uses_same_bot_api(self) -> None:
        with patch(
            "job_radar.notifier.requests.post",
            return_value=FakeResponse(200, {"ok": True}),
        ) as post:
            notifier.send_health_alert("All providers failed")
        self.assertIn(
            "Job Radar health alert",
            post.call_args.kwargs["json"]["text"],
        )

    def test_a_text_too_long_for_telegram_is_cut_not_refused(self) -> None:
        with patch.object(
            notifier, "get_credentials", return_value=("token", "1")
        ), patch.object(notifier, "_send_message") as send:
            notifier.send_text("📡 " + "x" * 9000)
            notifier.send_text("short")
        sent = send.call_args_list[0].args[2]
        self.assertLessEqual(len(sent.encode("utf-16-le")) // 2, 4096)
        self.assertTrue(sent.endswith("…"))
        self.assertEqual(send.call_args_list[1].args[2], "short")

    def test_fetch_updates_uses_persisted_offset(self) -> None:
        response = FakeResponse(
            200,
            {"ok": True, "result": [{"update_id": 42}]},
        )
        with patch(
            "job_radar.notifier.requests.get", return_value=response
        ) as get:
            updates = notifier.fetch_updates(offset=42)

        self.assertEqual(updates, [{"update_id": 42}])
        self.assertEqual(get.call_args.kwargs["params"]["offset"], 42)
        self.assertEqual(get.call_args.kwargs["params"]["timeout"], 0)
        self.assertIn(
            "callback_query",
            get.call_args.kwargs["params"]["allowed_updates"],
        )

    def test_answer_callback_query_acknowledges_button_press(self) -> None:
        with patch(
            "job_radar.notifier.requests.post",
            return_value=FakeResponse(200, {"ok": True}),
        ) as post:
            notifier.answer_callback_query("callback-1", "Saved")

        self.assertEqual(
            post.call_args.kwargs["json"],
            {"callback_query_id": "callback-1", "text": "Saved"},
        )

    def test_provider_degradation_and_recovery_alerts(self) -> None:
        with patch(
            "job_radar.notifier.requests.post",
            return_value=FakeResponse(200, {"ok": True}),
        ) as post:
            notifier.send_provider_degradation_alert("linkedin (3 runs, failure)")
            self.assertIn(
                "Provider degradation: linkedin (3 runs, failure)",
                post.call_args.kwargs["json"]["text"],
            )

            notifier.send_provider_recovery_alert(["linkedin"])
            self.assertIn(
                "Provider recovered: linkedin",
                post.call_args.kwargs["json"]["text"],
            )

    def test_place_summarizes_long_country_lists(self) -> None:
        self.assertEqual(notifier.place("  Pune,\n  India  "), "Pune, India")
        self.assertEqual(notifier.place("A, B, C, D"), "A, B, C, D")
        self.assertEqual(
            notifier.place("Pune, Mumbai, Delhi, india, Kolkata, Chennai"),
            "India + 5 more places",
        )
        self.assertEqual(
            notifier.place("Pune, Mumbai, Delhi, Kolkata, Chennai"),
            "Pune + 4 more places",
        )
        self.assertEqual(notifier.place(None), "")

    def test_job_message_summarizes_long_locations(self) -> None:
        job = self.job.iloc[0].copy()
        job["is_remote"] = False
        job["city"] = "Pune, Mumbai, Delhi, India, Kolkata, Chennai"

        message = notifier.format_job_message(job)

        self.assertIn("📍 India + 5 more places", message)
        self.assertNotIn("Chennai", message)
