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
    def test_direct_address_keeps_its_own_board_and_authority_is_checked(self) -> None:
        embed = "https://boards.greenhouse.io/embed/job_app?for=Example&token=123"
        cases = [
            (URL, "other", URL),
            (embed, "other", embed),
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
            ("degree--0", "Bachelor's", ("Bachelor's Degree", "Master's Degree"),
             "Bachelor's Degree"),
            ("discipline--0", "Information Technology",
             ("Information Systems", "Information Science"), "Information Systems"),
            ("discipline--0", "Information Technology",
             ("Information Systems", "Information Technology"), "Information Technology"),
            ("discipline--0", "Information Technology", ("Computer Science",), None),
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
                        greenhouse_form.time, "monotonic", side_effect=[0, 0, 31]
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

    def test_a_number_box_refuses_other_text_with_a_clear_reason(self) -> None:
        page = mock.MagicMock()
        box = page.locator.return_value
        box.evaluate.return_value = False
        box.get_attribute.return_value = "number"
        field = {"key": "start-year--0", "label": "Start date year", "kind": "text"}
        with self.assertRaisesRegex(greenhouse_form.Skip, "a number for: Start date"):
            greenhouse_form._enter(page, field, "2027-01-30")
        box.fill.assert_not_called()
        self.assertEqual(greenhouse_form._enter(page, field, "2020"), "2020")

    def test_page_address_is_checked_on_open_and_confirmation(self) -> None:
        for url in (
            URL.replace("https:", "http:"),
            URL.replace("//", "//asha:password@"),
            URL.replace(".io/", ".io:444/"),
            URL.replace(".io/", ".io:invalid/"),
            URL.replace("greenhouse.io", "example.com"),
        ):
            with self.subTest(url=url):
                page = mock.MagicMock(url=url)
                page.goto.return_value.status = 200
                page.locator.return_value.all_inner_texts.return_value = ["Engineer"]
                with self.assertRaisesRegex(
                    greenhouse_form.Skip, "^the page left the application form$"
                ):
                    greenhouse_form._open(page, URL, "Engineer", "Example")
                page.url = f"{url}/confirmation"
                result = greenhouse_form._outcome(page, URL, code_sent=False)
                self.assertEqual(
                    result,
                    greenhouse_form.Result(
                        "unsure", "the page left the application form"
                    ),
                )

    def test_page_address_is_checked_before_upload(self) -> None:
        page = mock.MagicMock(url="https://example.com/")
        fields = [{"key": "resume", "label": "Resume/CV", "kind": "file",
                   "required": True}]
        with tempfile.TemporaryDirectory() as folder:
            resume = Path(folder) / "Asha Example.pdf"
            resume.write_bytes(b"made up")
            with (
                mock.patch.object(greenhouse_form, "_fields", return_value=fields),
                mock.patch.object(greenhouse_form, "_upload") as upload,
                mock.patch.object(greenhouse_form, "_check_entries"),
                self.assertRaisesRegex(
                    greenhouse_form.Skip, "^the page left the application form$"
                ),
            ):
                greenhouse_form._fill_form(page, lambda question: None, resume, None)
            upload.assert_not_called()

    def test_page_address_is_checked_before_submit_callback(self) -> None:
        page = mock.MagicMock(url=URL)
        context = mock.MagicMock(pages=[page])
        before = mock.Mock()

        def moved(*args: Any) -> None:
            page.url = "https://example.com/"

        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch.object(greenhouse_form, "_launch", return_value=context),
            mock.patch.object(greenhouse_form, "_open"),
            mock.patch.object(greenhouse_form, "_fill_form", return_value=()),
            mock.patch.object(greenhouse_form, "_wait_until_ready"),
            mock.patch.object(greenhouse_form, "_screenshot", side_effect=moved),
            mock.patch.object(greenhouse_form, "_submit") as submit,
        ):
            result = greenhouse_form.apply(
                URL, title="Engineer", company="Example",
                resolve=lambda question: None,
                resume="unused", cover_letter=None, before_submit=before,
                email_code=lambda: None, profile_dir=Path(folder) / "profile",
                evidence_dir=Path(folder) / "evidence", headless=True,
            )
        self.assertEqual(
            result,
            greenhouse_form.Result("skipped", "the page left the application form"),
        )
        before.assert_not_called()
        submit.assert_not_called()

    def test_page_address_is_checked_before_code_and_second_submit(self) -> None:
        for stage in ("code", "second submit"):
            with self.subTest(stage=stage):
                page = mock.MagicMock(url=URL)

                def code() -> str:
                    if stage == "code":
                        page.url = "https://example.com/"
                    return "AB12cd34"

                def entered(*args: Any) -> None:
                    page.url = "https://example.com/"

                with (
                    mock.patch.object(greenhouse_form, "_outcome", side_effect=[
                        None, greenhouse_form.Result("confirmed"),
                    ]),
                    mock.patch.object(greenhouse_form, "_input") as field,
                    mock.patch.object(greenhouse_form, "_button") as button,
                ):
                    if stage == "second submit":
                        field.return_value.fill.side_effect = entered
                    result = greenhouse_form._submit(page, code)
                self.assertEqual(result, greenhouse_form.Result(
                    "unsure", "the page left the application form"
                ))
                self.assertEqual(button.return_value.click.call_count, 1)
                if stage == "code":
                    field.assert_not_called()

    def test_upload_errors_never_include_answers(self) -> None:
        for timed_out in (False, True):
            with self.subTest(timed_out=timed_out):
                page = mock.MagicMock()
                state = page.locator.return_value.locator.return_value
                state.count.return_value = 1
                state.first.inner_text.return_value = "asha@example.com"
                if timed_out:
                    state.or_.return_value.first.wait_for.side_effect = (
                        PlaywrightTimeout("asha@example.com")
                    )
                with self.assertRaisesRegex(
                    greenhouse_form.Skip, "^the resume upload failed$"
                ):
                    greenhouse_form._upload(page, "resume", "Asha Example.pdf", b"fake")

    def test_submit_error_never_includes_answers(self) -> None:
        page = mock.MagicMock(url=URL)
        page.locator.return_value.count.return_value = 0
        page.locator.return_value.is_visible.side_effect = [False, True]
        page.locator.return_value.inner_text.return_value = "asha@example.com"
        with (
            mock.patch.object(greenhouse_form, "_fields", return_value=[]),
            mock.patch.object(greenhouse_form, "_form") as form,
        ):
            form.return_value.count.return_value = 1
            form.return_value.evaluate.return_value = []
            result = greenhouse_form._outcome(page, URL, code_sent=False)
        self.assertEqual(result, greenhouse_form.Result(
            "unsure", "the site reported an error after Submit"
        ))

    def test_browser_that_dies_on_the_click_is_unsure(self) -> None:
        page = mock.MagicMock(url=URL)
        page.locator.return_value.locator.return_value.click.side_effect = Error("gone")
        result = greenhouse_form._submit(page, lambda: None)
        self.assertEqual(result.status, "unsure")

    def test_required_field_empty_and_blank_cover_letter_skip(self) -> None:
        page = mock.MagicMock(url=URL)
        fields = [
            {"key": "resume", "label": "Resume/CV", "kind": "file",
             "required": True, "value": "cv.pdf"},
            {"key": "question_5", "label": "Which visa?", "kind": "text",
             "required": True, "value": ""},
        ]
        with (
            mock.patch.object(greenhouse_form, "_fields", return_value=fields),
            self.assertRaisesRegex(greenhouse_form.Skip, "Which visa\\?"),
        ):
            greenhouse_form._check_entries(
                page,
                {field["key"]: field for field in fields},
                {"resume": "cv.pdf"},
            )

        cover = [
            {"key": "resume", "label": "Resume/CV", "kind": "file",
             "required": True, "value": ""},
            {"key": "cover_letter", "label": "Cover Letter", "kind": "file",
             "required": True, "value": ""},
        ]
        with (
            mock.patch.object(greenhouse_form, "_fields", return_value=cover),
            mock.patch.object(greenhouse_form, "_write_cover_letter") as write_letter,
            self.assertRaisesRegex(
                greenhouse_form.Skip, "^the form needs a cover letter$"
            ),
        ):
            greenhouse_form._fill_form(
                page, lambda question: None, Path("unused.pdf"), "   "
            )
        write_letter.assert_not_called()

    def test_embed_confirmation_urls_require_matching_board(self) -> None:
        start = "https://boards.greenhouse.io/embed/job_app?for=example&token=123"
        cases = [
            ("/embed/job_app/confirmation?for=Example&token=123", "confirmed"),
            ("/embed/job_app/confirmation?for=other&token=123", "unsure"),
            ("/embed/job_app/confirmation?for=other", "unsure"),
            ("/embed/job_app/confirmation?for=", "unsure"),
            ("/embed/job_app/confirmation?for=example&for=other", "unsure"),
        ]
        for path, status in cases:
            with self.subTest(path=path):
                page = mock.MagicMock(url=f"https://boards.greenhouse.io{path}")
                page.locator.return_value.count.return_value = 0
                with mock.patch.object(
                    greenhouse_form.time, "monotonic", side_effect=[0, 0, 121]
                ):
                    result = greenhouse_form._outcome(page, start, code_sent=True)
                self.assertEqual(result.status, status)

    def test_lookup_preserves_duplicate_place_parts_and_empty_parts(self) -> None:
        cases = [
            ("New York, New York", ("New York, Lincolnshire, United Kingdom",), None),
            (
                "New York, New York",
                ("New York, New York, United States",),
                "New York, New York, United States",
            ),
            (",,,", ("Pune, Maharashtra, India",), None),
        ]
        for wanted, texts, expected in cases:
            with self.subTest(wanted=wanted, texts=texts):
                page = mock.MagicMock()
                options = mock.MagicMock()
                options.all_inner_texts.return_value = texts
                with (
                    mock.patch.object(greenhouse_form, "_menu", return_value=options),
                    mock.patch.object(
                        greenhouse_form.time, "monotonic", side_effect=[0, 0, 31]
                    ),
                ):
                    result = greenhouse_form._look_up(
                        page,
                        {"key": "candidate-location", "label": "Location (City)",
                         "required": False},
                        wanted,
                    )
                self.assertEqual(result, expected)
                if expected is None:
                    options.nth.assert_not_called()
                else:
                    options.nth.assert_called_once_with(texts.index(expected))
                    options.nth.return_value.click.assert_called_once_with()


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
            "_STEP_SECONDS": 15,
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

    def test_slow_pages_are_tried_again_and_never_sent(self) -> None:
        with mock.patch.object(greenhouse_form, "_STEP_SECONDS", 1):
            self.page = "<p>Loading</p>"
            result = self.apply()
            self.assertEqual(
                (result.status, result.reason),
                ("retry", "the application form did not appear"),
            )
        self.page = PAGE
        with mock.patch.object(
            greenhouse_form, "_fill_form", side_effect=PlaywrightTimeout("slow"),
        ):
            result = self.apply()
        self.assertEqual(
            (result.status, result.reason), ("retry", "the form was too slow")
        )
        self.assertEqual((self.posts, self.calls), ([], []))

    def test_failed_upload_is_not_submitted(self) -> None:
        self.upload_works = False
        self.assert_not_sent(
            self.apply(), "the resume upload failed"
        )

    def test_field_errors_before_submit_never_include_answers(self) -> None:
        errors = (
            '<p id="email-error" class="helper-text--error">asha@example.com</p>'
            '<p id="phone-error" class="helper-text--error">+919812345678</p>'
        )
        self.page = PAGE.replace('<div id="code">', errors + '<div id="code">')
        self.assert_not_sent(
            self.apply(), "Email was not accepted; Phone was not accepted"
        )

    def test_unlabelled_field_error_never_includes_answers(self) -> None:
        errors = '<p class="helper-text--error">asha@example.com</p>'
        self.page = PAGE.replace('<div id="code">', errors + '<div id="code">')
        self.assert_not_sent(self.apply(), "a field was not accepted")

    def test_upload_error_never_includes_answers(self) -> None:
        self.page = PAGE.replace(
            "await fetch('https://upload.example/', "
            "{method: 'POST', body: input.files[0]});",
            "box.innerHTML = '<p class=helper-text--error>asha@example.com</p>'; "
            "return;",
        )
        self.assertNotEqual(self.page, PAGE)
        self.assert_not_sent(self.apply(), "the resume upload failed")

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
        self.page = PAGE.replace(
            "There was an error processing your application.", "asha@example.com"
        )
        refused = {"code": "x", "field": "email", "message": "asha@example.com"}
        cases = [
            ((428, {"code": "captcha-retry"}), "unsure",
             "the site reported an error after Submit"),
            ((422, refused), "skipped", "Email was not accepted"),
            (None, "unsure", "no confirmation after Submit"),
        ]
        for reply, status, reason in cases:
            with self.subTest(reason):
                self.posts.clear()
                self.replies = [reply]
                result = self.apply()
                self.assertEqual(result.status, status)
                self.assertEqual(result.reason, reason)
                self.assertEqual(len(self.posts), 1)
                self.assertTrue(result.sent)

    def test_required_fieldset_radio_checkbox_and_unid_fieldsets_skip(self) -> None:
        radio = (
            '<fieldset id="question_9" aria-required="true">'
            '<legend>Authorized?<span class="required">*</span></legend>'
            '<input type="radio" id="question_9_1" name="question_9">'
            '<label for="question_9_1">Yes</label></fieldset><div id="code">'
        )
        checkbox_in_fieldset = (
            '<fieldset id="question_10"><legend>Confirm</legend>'
            '<input type="checkbox" id="question_10_1" required aria-required="true">'
            '<label for="question_10_1">I confirm*</label></fieldset><div id="code">'
        )
        unid_fieldsets = (
            '<fieldset><legend>Group A</legend>'
            '<input type="checkbox" id="ga_1"><label for="ga_1">A1</label></fieldset>'
            '<fieldset aria-required="true"><legend>Group B*</legend>'
            '<input type="checkbox" id="gb_1"><label for="gb_1">B1</label></fieldset>'
            '<div id="code">'
        )
        cases = [
            (radio, "the form needs something the tool cannot fill: Authorized?", None),
            (checkbox_in_fieldset, "required questions have no answer", ["Confirm"]),
            (unid_fieldsets, "required questions have no answer", ["Group B"]),
        ]
        for snippet, reason, missing in cases:
            with self.subTest(reason=reason, missing=missing):
                self.page = PAGE.replace('<div id="code">', snippet)
                result = self.apply()
                self.assert_not_sent(result, reason)
                if missing is not None:
                    self.assertEqual([q.label for q in result.unanswered], missing)

    def test_hidden_text_fields_and_real_controls(self) -> None:
        self.answers["Website"] = "https://example.com/asha"
        self.answers["Below fold"] = "visible"
        trap = (
            '<label for="trap_website">Website</label>'
            '<input id="trap_website" type="text"{attrs}>'
        )
        req_trap = (
            '<label for="trap_req">Hidden trap*</label>'
            '<input id="trap_req" type="text" required{attrs}>'
        )
        cases: list[tuple[str, str, str, str, str | None]] = [
            # (name, snippet, expected status, expected reason, expected trap value)
            (
                "input opacity",
                trap.format(attrs=' style="opacity:0"'),
                "confirmed", "", "",
            ),
            (
                "wrapper opacity",
                f'<div style="opacity:0">{trap.format(attrs="")}</div>',
                "confirmed", "", "",
            ),
            (
                "input visibility",
                trap.format(attrs=' style="visibility:hidden"'),
                "confirmed", "", "",
            ),
            (
                "wrapper visibility",
                f'<div style="visibility:hidden">{trap.format(attrs="")}</div>',
                "confirmed", "", "",
            ),
            (
                "input zero size",
                trap.format(
                    attrs=' style="width:0;height:0;padding:0;border:0;overflow:hidden"'
                ),
                "confirmed", "", "",
            ),
            (
                "wrapper zero size overflow hidden",
                '<div style="width:0;height:0;overflow:hidden">'
                f'{trap.format(attrs="")}</div>',
                "confirmed", "", "",
            ),
            (
                "input offscreen",
                trap.format(
                    attrs=' style="position:absolute;left:-9999px;top:-9999px"'
                ),
                "confirmed", "", "",
            ),
            (
                "wrapper offscreen",
                '<div style="position:absolute;left:-9999px;top:-9999px">'
                f'{trap.format(attrs="")}</div>',
                "confirmed", "", "",
            ),
            (
                "textarea opacity",
                '<label for="trap_website">Website</label>'
                '<textarea id="trap_website" style="opacity:0"></textarea>',
                "confirmed", "", "",
            ),
            (
                "wrapper visibility textarea",
                '<div style="visibility:hidden">'
                '<label for="trap_website">Website</label>'
                '<textarea id="trap_website"></textarea></div>',
                "confirmed", "", "",
            ),
            (
                "required opacity",
                req_trap.format(attrs=' style="opacity:0"'),
                "retry", "a required field is hidden", None,
            ),
            (
                "required wrapper opacity",
                f'<div style="opacity:0">{req_trap.format(attrs="")}</div>',
                "retry", "a required field is hidden", None,
            ),
            (
                "required visibility",
                req_trap.format(attrs=' style="visibility:hidden"'),
                "retry", "a required field is hidden", None,
            ),
            (
                "required zero size",
                req_trap.format(
                    attrs=' style="width:0;height:0;padding:0;border:0;overflow:hidden"'
                ),
                "retry", "a required field is hidden", None,
            ),
            (
                "required wrapper zero size",
                '<div style="width:0;height:0;overflow:hidden">'
                f'{req_trap.format(attrs="")}</div>',
                "retry", "a required field is hidden", None,
            ),
            (
                "required offscreen",
                req_trap.format(
                    attrs=' style="position:absolute;left:-9999px;top:-9999px"'
                ),
                "retry", "a required field is hidden", None,
            ),
            (
                "optional hidden after fill",
                "<script>byId('question_4').onblur = () =>"
                " { byId('question_4').style.opacity = '0'; };</script>",
                "skipped", "the form changed while it was filled", None,
            ),
            (
                "required hidden after fill",
                "<script>byId('question_4').onblur = () =>"
                " { byId('first_name').style.visibility = 'hidden'; };</script>",
                "skipped", "the form changed while it was filled", None,
            ),
            (
                "below fold and 2px transparent combobox",
                '<div style="margin-top:3000px">'
                '<label for="trap_website">Below fold</label>'
                '<input id="trap_website" type="text"></div>'
                "<script>const cb = byId('question_2');"
                " cb.style.width = '2px'; cb.style.opacity = '0';"
                " window.scrollTo(0, 500);</script>",
                "confirmed", "", "visible",
            ),
        ]
        for name, snippet, status, reason, trap_value in cases:
            with self.subTest(name):
                self.posts.clear()
                self.calls.clear()
                self.replies = [(200, {})]
                html, sep, script = snippet.partition("<script>")
                self.page = PAGE.replace('<div id="code">', html + '<div id="code">')
                if sep:
                    self.page += sep + script
                result = self.apply()
                if status == "skipped":
                    self.assert_not_sent(result, reason)
                elif status == "retry":
                    self.assertEqual((result.status, result.reason), (status, reason))
                    self.assertEqual((self.posts, self.calls, result.sent), ([], [], ()))
                else:
                    self.assertEqual((result.status, result.reason), (status, reason))
                    self.assertEqual(len(self.posts), 1)
                    self.assertEqual(
                        self.posts[0]["question_4"], "https://example.com/asha"
                    )
                    self.assertEqual(self.posts[0]["trap_website"], trap_value)

    def test_field_hidden_on_first_input_gets_no_input_event(self) -> None:
        self.answers["Website"] = "https://example.com/asha"
        self.answers["Notes"] = "Should not be typed"
        cases = [
            ("text", "", "question_4"),
            (
                "textarea",
                '<label for="notes">Notes</label><textarea id="notes"></textarea>',
                "notes",
            ),
        ]
        for name, extra, target in cases:
            with self.subTest(name):
                self.posts.clear()
                self.calls.clear()
                self.page = (
                    PAGE.replace('<div id="code">', extra + '<div id="code">')
                    + "<script>"
                    "window.__trapEvents = [];"
                    f"const target = byId('{target}');"
                    "target.addEventListener('input', () =>"
                    " window.__trapEvents.push('input'));"
                    "byId('first_name').addEventListener('input', () => {"
                    " target.style.opacity = '0'; });"
                    "</script>"
                )
                captured: dict[str, Any] = {}
                launch = greenhouse_form._launch

                def spy_launch(*args: Any) -> BrowserContext:
                    context = launch(*args)
                    close = context.close

                    def spy_close() -> None:
                        page = context.pages[0]
                        captured["events"] = page.evaluate("() => window.__trapEvents")
                        captured["value"] = page.evaluate(
                            f"() => document.getElementById('{target}').value"
                        )
                        close()

                    context.close = spy_close  # type: ignore[method-assign]
                    return context

                with mock.patch.object(greenhouse_form, "_launch", spy_launch):
                    result = self.apply()
                self.assert_not_sent(result, "the form changed while it was filled")
                self.assertEqual(captured, {"events": [], "value": ""})

    def test_fading_in_form_fills_required_and_optional_fields(self) -> None:
        self.answers["Website"] = "https://example.com/asha"
        self.answers["Later"] = "arrived"
        self.page = (
            PAGE.replace(
                '<form id="application-form" novalidate>',
                '<form id="application-form" novalidate style="opacity:0">',
            ).replace(
                '<div id="code">',
                '<label for="later_opt">Later</label>'
                '<input id="later_opt" type="text" style="opacity:0">'
                '<div id="code">',
            )
            + "<script>"
            "setTimeout(() => { form.style.opacity = '1'; }, 700);"
            "byId('first_name').addEventListener('input', () => {"
            " byId('later_opt').style.opacity = '1'; });"
            "</script>"
        )
        result = self.apply()
        self.assertEqual((result.status, result.reason), ("confirmed", ""))
        self.assertEqual(len(self.posts), 1)
        self.assertEqual(self.posts[0]["first_name"], "Asha")
        self.assertEqual(self.posts[0]["email"], "asha@example.com")
        self.assertEqual(self.posts[0]["question_4"], "https://example.com/asha")
        self.assertEqual(self.posts[0]["later_opt"], "arrived")


if __name__ == "__main__":
    unittest.main()
