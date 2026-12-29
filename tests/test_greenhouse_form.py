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

    def test_browser_that_dies_on_the_click_is_unsure(self) -> None:
        page = mock.MagicMock(url=URL)
        page.locator.return_value.locator.return_value.click.side_effect = Error("gone")
        result = greenhouse_form._submit(page, lambda: None)
        self.assertEqual(result.status, "unsure")


class ApplyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        with sync_playwright() as playwright:
            try:
                playwright.chromium.launch(channel="chrome").close()
            except Error:
                raise unittest.SkipTest("Chrome is not installed") from None

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.resume = self.folder / "Asha Example.pdf"
        self.resume.write_bytes(b"%PDF-1.4 made up")
        self.answers = dict(ANSWERS)
        self.page = PAGE
        self.page_status = 200
        self.replies: list[tuple[int, dict[str, Any]] | None] = [(200, {})]
        self.upload_works = True
        self.uploads = 0
        self.posts: list[dict[str, Any]] = []
        self.calls: list[str] = []
        self.unexpected: list[str] = []
        launch = greenhouse_form._launch

        def offline(*args: Any) -> BrowserContext:
            context = launch(*args)
            context.route("**/*", self.serve)
            return context

        for name, value in {
            "_launch": offline, "_UPLOAD_SECONDS": 1, "_RESULT_SECONDS": 2,
        }.items():
            patch = mock.patch.object(greenhouse_form, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def serve(self, route: Route) -> None:
        request = route.request
        headers = {"access-control-allow-origin": "*"}
        if request.url == URL:
            route.fulfill(
                status=self.page_status, content_type="text/html", body=self.page
            )
        elif request.url == f"{URL}/confirmation":
            route.fulfill(content_type="text/html", body="<h1>Received</h1>")
        elif request.url == "https://upload.example/":
            self.uploads += 1
            if self.upload_works:
                route.fulfill(headers=headers, body="")
            else:
                route.abort()
        elif request.method == "POST" and "/example/jobs/123" in request.url:
            self.posts.append(json.loads(request.post_data or "{}"))
            reply = self.replies.pop(0)
            if reply is not None:  # None: the site never answers
                status, body = reply
                route.fulfill(status=status, headers=headers, body=json.dumps(body))
        else:
            self.unexpected.append(request.url)
            route.abort()

    def resolve(self, question: Question) -> Answer | None:
        value = self.answers.get(question.label)
        return None if value is None else Answer(value, "test")

    def apply(self, **changes: Any) -> greenhouse_form.Result:
        options: dict[str, Any] = {
            "title": "Backend engineer - Python", "company": "Example Labs",
            "resolve": self.resolve, "resume": self.resume,
            "cover_letter": "Dear team,\n\nHello.",
            "before_submit": lambda: self.calls.append("before"),
            "email_code": lambda: self.calls.append("code") or "AB12cd34",
            "profile_dir": self.folder / "profile",
            "evidence_dir": self.folder / "evidence", "headless": True,
        }
        result = greenhouse_form.apply(URL, **{**options, **changes})
        self.assertEqual(self.unexpected, [])
        return result

    def assert_not_sent(self, result: greenhouse_form.Result, reason: str) -> None:
        self.assertEqual((result.status, result.reason), ("skipped", reason))
        self.assertEqual((self.posts, self.calls, result.sent), ([], [], ()))

    def test_fills_everything_and_submits_once(self) -> None:
        result = self.apply()

        self.assertEqual((result.status, result.reason), ("confirmed", ""))
        self.assertEqual(self.calls, ["before"])
        self.assertEqual(len(self.posts), 1)
        sent = self.posts[0]
        self.assertEqual(sent["first_name"], "Asha")
        self.assertEqual(sent["cover_letter_text"], "Dear team,\n\nHello.")
        self.assertTrue(sent["question_3[]_1"] and sent["gdpr_consent_given_1"])
        self.assertEqual(sent["question_4"], "")
        shown = dict(result.sent)
        self.assertEqual(shown["Resume/CV"], "Asha Example.pdf")
        self.assertEqual(shown["Location (City)"], "Pune, Maharashtra, India")
        self.assertEqual(shown["Do you need sponsorship?"], "No")
        evidence = self.folder / "evidence"
        self.assertEqual(stat.S_IMODE(evidence.stat().st_mode), 0o700)
        for name in ("before-submit.png", "after-submit.png"):
            self.assertEqual(stat.S_IMODE((evidence / name).stat().st_mode), 0o600)

    def test_optional_list_without_a_match_stays_empty(self) -> None:
        self.page = PAGE.replace(
            'data-label="Location (City)" data-required="true"',
            'data-label="Location (City)" data-required="false"',
        )
        self.assertNotEqual(self.page, PAGE)
        self.answers["Location (City)"] = "Atlantis"
        with mock.patch.object(greenhouse_form, "_STEP_SECONDS", 3):
            result = self.apply()
        self.assertEqual(result.status, "confirmed")
        self.assertNotIn("Location (City)", dict(result.sent))

    def test_reports_every_required_question_without_a_usable_answer(self) -> None:
        del self.answers["First Name"], self.answers["Notice period"]
        self.answers["Do you need sponsorship?"] = "Maybe"
        result = self.apply()

        self.assert_not_sent(result, "required questions have no answer")
        self.assertEqual(
            [question.label for question in result.unanswered],
            ["First Name", "Notice period", "Do you need sponsorship?"],
        )
        self.assertEqual(result.unanswered[2].options, ("Yes", "No"))
        self.assertEqual(self.uploads, 0)

    def test_reads_questions_that_an_answer_reveals(self) -> None:
        self.answers["Do you need sponsorship?"] = "Yes"
        result = self.apply()

        self.assert_not_sent(result, "required questions have no answer")
        self.assertEqual([q.label for q in result.unanswered], ["Which visa?"])
        self.assertEqual(self.uploads, 0)

        self.answers["Which visa?"] = "H-1B"
        self.assertEqual(self.apply().status, "confirmed")
        self.assertEqual(self.posts[0]["question_5"], "H-1B")

    def test_national_phone_number_asks_for_the_country(self) -> None:
        self.answers |= {"Phone": "98123 45678", "Country": "India +91"}
        result = self.apply()

        self.assertEqual(result.status, "confirmed")
        self.assertEqual(dict(result.sent)["Country"], "+91")

    def test_skips_before_the_click(self) -> None:
        def blocked(question: Question) -> None:
            raise greenhouse_form.Skip("asks for a national id")

        file_question = (
            '<div class="file-upload" aria-required="true"><div class="upload-label"'
            ' id="upload-label-question_9">Transcript</div></div><div id="code">'
        )
        cases: dict[str, tuple[str, dict[str, Any]]] = {
            "different job": (PAGE, {"title": "Backend Engineer"}),
            "asks for a national id": (PAGE, {"resolve": blocked}),
            "job is closed": ("<p>This job is no longer open.</p>", {}),
            "the site wants a login": ("<input type=password>", {}),
            "the form needs something the tool cannot fill: Transcript": (
                PAGE.replace('<div id="code">', file_question), {},
            ),
            "the site shows a CAPTCHA": (
                PAGE + '<iframe src="about:blank?/bframe"></iframe>', {},
            ),
            "the form did not keep the answer to: Website": (
                PAGE + "<script>byId('phone').onblur = () =>"
                " { byId('question_4').value = 'x'; }</script>", {},
            ),
            "the form's list has no single match for: Location (City)": (
                PAGE.replace("Limpopo, South Africa", "Goa, India"), {},
            ),
        }
        with mock.patch.object(greenhouse_form, "_STEP_SECONDS", 1):
            for reason, (page, changes) in cases.items():
                with self.subTest(reason):
                    self.page = page
                    self.assert_not_sent(self.apply(**changes), reason)

    def test_closed_job_and_broken_site(self) -> None:
        self.page_status = 404
        self.assert_not_sent(self.apply(), "job is closed")
        self.page_status = 503
        self.assertEqual(self.apply().status, "retry")
        self.assertEqual(self.calls, [])

    def test_failed_upload_is_not_submitted(self) -> None:
        self.upload_works = False
        self.assert_not_sent(
            self.apply(), "the upload did not finish: Asha Example.pdf"
        )

    def test_error_in_before_submit_prevents_the_click(self) -> None:
        def refuse() -> None:
            raise RuntimeError("daily limit")

        with self.assertRaisesRegex(RuntimeError, "daily limit"):
            self.apply(before_submit=refuse)
        self.assertEqual(self.posts, [])

    def test_types_the_emailed_code_and_submits_once_more(self) -> None:
        self.replies = [ASK_CODE, (200, {})]
        self.assertEqual(self.apply().status, "confirmed")
        self.assertEqual(self.calls, ["before", "code"])
        self.assertEqual([post["code"] for post in self.posts], ["", "AB12cd34"])

    def test_unsure_when_the_code_is_missing_or_asked_twice(self) -> None:
        self.replies = [ASK_CODE]
        result = self.apply(email_code=lambda: None)
        self.assertEqual(result.status, "unsure")
        self.assertIn("did not arrive", result.reason)
        self.assertEqual(len(self.posts), 1)

        self.replies = [ASK_CODE, ASK_CODE]
        self.assertEqual(self.apply().status, "unsure")
        self.assertEqual(self.calls.count("code"), 1)

    def test_reactions_after_the_click(self) -> None:
        refused = {"code": "x", "field": "email", "message": "Enter a valid email."}
        cases = [
            ((428, {"code": "captcha-retry"}), "unsure", "There was an error"),
            ((422, refused), "skipped", "Email: Enter a valid email."),
            (None, "unsure", "no confirmation after Submit"),
        ]
        for reply, status, reason in cases:
            with self.subTest(reason):
                self.posts.clear()
                self.replies = [reply]
                result = self.apply()
                self.assertEqual(result.status, status)
                self.assertTrue(result.reason.startswith(reason), result.reason)
                self.assertEqual(len(self.posts), 1)
                self.assertTrue(result.sent)


if __name__ == "__main__":
    unittest.main()
