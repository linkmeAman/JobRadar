"""The Greenhouse form filler against a small local page; no request leaves the Mac."""

from __future__ import annotations

import json
import stat
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from playwright.sync_api import BrowserContext, Error, Route, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from job_radar import greenhouse_form
from job_radar.form_answers import Answer, Question

URL = "https://job-boards.greenhouse.io/example/jobs/123"
PAGE = (Path(__file__).parent / "fixtures/greenhouse_form.html").read_text("utf-8")
CONSENT = "I agree to the privacy notice"
ANSWERS: dict[str, Any] = {
    "First Name": "Asha",
    "Email": "asha@example.com",
    "Phone": "+919812345678",
    "Location (City)": "Pune, India",
    "Notice period": "30 days",
    "Do you need sponsorship?": "No",
    "Languages": ("Python", "Go"),
    CONSENT: True,
}
ASK_CODE = (428, {"code": "captcha-failed", "security_code_recipient": "a"})


class FormUrlTests(unittest.TestCase):
    def test_hosted_board_and_url_authority_must_match(self) -> None:
        embed = "https://boards.greenhouse.io/embed/job_app?for=Example&token=123"
        cases = [
            (URL, "other", None),
            (URL, "EXAMPLE", URL),
            (embed, "other", None),
            (embed, "example", embed),
            ("https://boards.greenhouse.io/embed/job_app?token=123", "example", None),
        ]
        for authority in (
            "asha@example.com@job-boards.greenhouse.io",
            "asha:password@job-boards.greenhouse.io",
            "@job-boards.greenhouse.io",
            "job-boards.greenhouse.io:80",
            "job-boards.greenhouse.io:invalid",
        ):
            cases.append((f"https://{authority}/example/jobs/123", None, None))
        secure_port = URL.replace(".io/", ".io:443/")
        cases.append((secure_port, "example", secure_port))
        for url, board, expected in cases:
            with self.subTest(url=url, board=board):
                self.assertEqual(greenhouse_form.form_url(url, board), expected)

    def test_greenhouse_pages_open_directly_and_others_need_a_board(self) -> None:
        embed = "https://job-boards.greenhouse.io/embed/job_app?for=acme&token=12"
        cases = {
            (URL, None): URL,
            ("https://boards.eu.greenhouse.io/acme/jobs/12?gh_src=x", None):
                "https://boards.eu.greenhouse.io/acme/jobs/12?gh_src=x",
            (embed, None): embed,
            ("https://acme.example/careers?gh_jid=12", "acme"): embed,
            ("https://acme.example/careers?gh_jid=12", None): None,
            ("https://acme.example/careers?gh_jid=12", "a&b=c"): None,
            ("https://acme.example/careers?gh_jid=12x", "acme"): None,
            ("https://acme.example/careers", "acme"): None,
            ("https://job-boards.greenhouse.io/acme", "acme"): None,
            ("https://job-boards.greenhouse.io.evil.example/a/jobs/1", None): None,
            ("http://job-boards.greenhouse.io/acme/jobs/12", None): None,
            ("https://[bad", "acme"): None,
        }
        for (url, board), expected in cases.items():
            with self.subTest(url=url, board=board):
                self.assertEqual(greenhouse_form.form_url(url, board), expected)


class SubmitTests(unittest.TestCase):
    def test_chrome_start_failure_is_not_a_job_result(self) -> None:
        for stage in ("driver", "chrome"):
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as folder:
                with mock.patch.object(
                    greenhouse_form, "sync_playwright"
                ) as driver, mock.patch.object(greenhouse_form, "_launch") as launch:
                    if stage == "driver":
                        driver.return_value.__enter__.side_effect = Error("no driver")
                    else:
                        launch.side_effect = Error("cannot start")
                    with self.assertRaises(greenhouse_form.BrowserUnavailable):
                        greenhouse_form.apply(
                            URL, title="Backend Engineer", company="Example Labs",
                            resolve=lambda question: None,
                            resume=Path(folder) / "cv.pdf", cover_letter=None,
                            before_submit=lambda: None, email_code=lambda: None,
                            profile_dir=Path(folder) / "chrome",
                            evidence_dir=Path(folder) / "evidence",
                        )

    def test_required_country_without_a_phone_answer(self) -> None:
        page = mock.MagicMock()
        country = {"key": "country", "label": "Country", "kind": "select",
                   "required": True, "value": ""}
        fields = [country, {"key": "phone", "label": "Phone", "kind": "text",
                            "required": False, "value": ""}]
        with mock.patch.object(
            greenhouse_form, "_options", return_value=("India +91",)
        ):
            resolve = mock.Mock(side_effect=lambda question: (
                Answer("India +91", "test") if question.key == "country" else None
            ))
            self.assertEqual(
                greenhouse_form._answers(page, fields, resolve),
                {"country": "India +91"},
            )
            with self.assertRaises(greenhouse_form.Skip) as stopped:
                greenhouse_form._answers(page, fields, lambda question: None)
            self.assertEqual([q.key for q in stopped.exception.unanswered], ["country"])
        for expected in ({}, {"phone": "+919812345678"}, {"country": ""}):
            with self.subTest(expected=expected):
                fields[1]["value"] = expected.get("phone", "")
                with (
                    mock.patch.object(greenhouse_form, "_fields", return_value=fields),
                    self.assertRaisesRegex(greenhouse_form.Skip, "Country"),
                ):
                    greenhouse_form._check_entries(
                        page, {field["key"]: field for field in fields},
                        expected,
                    )

    def test_embed_confirmation_urls_require_the_same_job_or_no_id(self) -> None:
        start = "https://boards.greenhouse.io/embed/job_app?for=example&token=123"
        cases = [
            ("/embed/job_app/confirmation", "confirmed"),
            ("/embed/job_app/confirmation?for=example", "confirmed"),
            ("/embed/job_app/confirmation?token=123", "confirmed"),
            ("/example/jobs/123/confirmation", "confirmed"),
            ("/embed/job_app/confirmation?token=456", "unsure"),
            ("/embed/job_app/confirmation?gh_jid=456", "unsure"),
            ("/embed/job_app/confirmation?token=invalid", "unsure"),
            ("/embed/job_app/confirmation?token=", "unsure"),
            ("/example/jobs/456/confirmation", "unsure"),
            ("/example/jobs/confirmation", "unsure"),
            ("/other/jobs/123/confirmation", "unsure"),
        ]
        urls = [(f"https://boards.greenhouse.io{path}", status)
                for path, status in cases]
        urls += [
            ("https://job-boards.eu.greenhouse.io/example/jobs/123/confirmation",
             "confirmed"),
            ("http://boards.greenhouse.io/embed/job_app/confirmation", "unsure"),
            ("https://example.com/embed/job_app/confirmation", "unsure"),
        ]
        for url, status in urls:
            with self.subTest(url=url):
                page = mock.MagicMock(url=url)
                page.locator.return_value.count.return_value = 0
                with mock.patch.object(
                    greenhouse_form.time, "monotonic", side_effect=[0, 0, 121]
                ):
                    result = greenhouse_form._outcome(page, start, code_sent=True)
                self.assertEqual(result.status, status)

    def test_lookup_preserves_plus_and_hash_in_names(self) -> None:
        cases = [
            ("discipline--0", "C++", ("C",), None),
            ("discipline--0", "C#", ("C",), None),
            ("discipline--0", "C++", ("C", "C++", "C#"), "C++"),
            ("discipline--0", "C#", ("C", "C++", "C#"), "C#"),
            ("school--0", "Example-University", ("Example University",),
             "Example University"),
            ("candidate-location", "Pune, India", ("Pune, Maharashtra, India",),
             "Pune, Maharashtra, India"),
        ]
        for key, wanted, texts, expected in cases:
            with self.subTest(key=key, wanted=wanted, texts=texts):
                page = mock.MagicMock()
                options = mock.MagicMock()
                options.all_inner_texts.return_value = texts
                with (
                    mock.patch.object(greenhouse_form, "_menu", return_value=options),
                    mock.patch.object(
                        greenhouse_form.time, "monotonic", side_effect=[0, 0, 16]
                    ),
                ):
                    result = greenhouse_form._look_up(
                        page, {"key": key, "label": "Subject", "required": False},
                        wanted,
                    )
                self.assertEqual(result, expected)
                if expected is None:
                    options.nth.assert_not_called()
                else:
                    options.nth.assert_called_once_with(texts.index(expected))
                    options.nth.return_value.click.assert_called_once_with()

