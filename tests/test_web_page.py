"""Checks the dashboard page in a real browser; skipped where none is installed."""

from __future__ import annotations

import contextlib
import json
import unittest
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Browser, Error, Route, expect, sync_playwright

from job_radar.web import server

ORIGIN = "http://page.test"
JOB = {
    "job_id": "a1", "title": "Backend <img src=x onerror=boom()>",
    "company": "Example Labs", "site": "manual", "city": "Pune",
    "is_remote": False, "match_score": 12, "match_reasons": "python",
    "has_description": True, "job_url": "javascript:boom()",
    "first_seen_at": "2026-01-01T00:00:00+00:00", "skills": ["Python", "Kafka"],
    "min_amount": 1800000, "max_amount": 2500000, "currency": "INR",
    # The server always sends a decision, also when there is none yet.
    "triage_status": "unreviewed", "is_active": True,
}
PACKET = {
    "packet_id": "p1", "job_id": "b2", "title": "Role b2", "status": "draft",
    "company": "Example Labs", "introduction": "Hello", "items": [],
}


def job(job_id: str, **fields: Any) -> dict[str, Any]:
    return {
        **JOB, "job_id": job_id, "title": f"Role {job_id}", "site": "linkedin",
        "status": "pending", **fields,
    }


MANY = [job(f"{letter}{n}") for n in range(1, 6) for letter in "abcdefghijkl"]
IMPORT = {
    "import_id": "i1", "original_name": "post.png", "origin": "web",
    "status": "added", "fields": {"title": JOB["title"]}, "job_id": "a1",
    "match_score": 12, "warning": "requires 8 years", "prepared": False,
}
ANSWERS = {
    "/health": {"last_completed_at": None},
    "/api/inbox-count": {"total": 7},
    "/api/unfinished": {"items": [], "total": 0},
    "/api/applications/funnel": {},
    "/api/auto-apply": {"on": False, "problems": [], "questions": [], "runs": []},
    "/api/auto-apply/answers": {"ok": True},
    "/api/job-alerts": {
        "telegram": True, "email": True, "email_configured": True,
    },
    "/api/market/skills": {"items": [], "jobs": 4},
    "/api/documents": [], "/api/runs": [], "/api/triggers": [], "/api/sources": [],
    "/api/application-packets/p1": PACKET,
    "/api/profile": {"skills": ["Python"]},
    "/api/filter-options": {
        "sources": [{"value": "ats", "label": "Company boards", "count": 1}],
        "skills": [{"value": "kafka", "label": "Kafka", "count": 1}],
    },
    "/api/job-imports": {"items": [IMPORT]},
    "/api/automations": {"items": [{
        "automation_id": "r1", "name": "No pay", "enabled": True, "actions": ["hide"],
        "filters": {"work": "remote", "has_salary": False}, "runs": [],
    }]},
    "/api/automations/r1": {},
    "/api/automations/preview": {"count": 1, "items": [JOB]},
}


class DashboardPageTests(unittest.TestCase):
    browser: Browser

    @classmethod
    def setUpClass(cls) -> None:
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        try:
            cls.browser = playwright.chromium.launch()
        except Error:
            raise unittest.SkipTest("Chromium is not installed") from None
        cls.addClassCleanup(cls.browser.close)

    def setUp(self) -> None:
        self.requests: list[tuple[str, str, dict, str | None]] = []
        self.answers: dict[str, Any] = dict(ANSWERS)
        self.jobs = [JOB]
        # Hold a path for all methods, or a (method, path) pair, until `release`.
        self.hold: set[str | tuple[str, str]] = set()
        self.held: list[Route] = []
        self.code = ""  # The access code the server wants; empty: none.
        self.page = self.browser.new_page(viewport={"width": 1280, "height": 900})
        self.page.set_default_timeout(15000)
        errors: list[str] = []
        self.page.on("pageerror", lambda error: errors.append(str(error)))
        self.page.route("**/*", self.answer)
        self.addCleanup(lambda: self.assertEqual(errors, []))
        self.addCleanup(self.page.close)

    def answer(self, route: Route) -> None:
        url = urlsplit(route.request.url)
        if url.path == "/":
            page = (server.STATIC_DIR / "index.html").read_text(encoding="utf-8")
            route.fulfill(content_type="text/html", body=page)
            return
        query = parse_qs(url.query)
        self.requests.append(
            (route.request.method, url.path, query, route.request.post_data)
        )
        sent = route.request.headers.get("authorization")
        if self.code and sent != f"Bearer {self.code}":
            route.fulfill(status=401, json={"error": "authentication required"})
        elif (
            url.path in self.hold
            or (route.request.method, url.path) in self.hold
        ):
            self.held.append(route)
        else:
            self.fulfill(route)

    def fulfill(self, route: Route) -> None:
        url = urlsplit(route.request.url)
        query = parse_qs(url.query)
        body = self.answers.get(url.path)
        if body is None and url.path in ("/api/today", "/api/jobs"):
            items = [] if query.get("q") == ["cobol"] else self.jobs
            start = int(query.get("offset", ["0"])[0])
            limit = int(query["limit"][0])
            body = {"items": items[start:start + limit], "total": len(items)}
        elif body is None and url.path.startswith("/api/jobs/"):
            found = [j for j in self.jobs if url.path == f"/api/jobs/{j['job_id']}"]
            text = "Python and Kafka\n" * 200
            body = {**found[0], "description": text} if found else None
        route.fulfill(
            status=200 if body is not None else 404,
            content_type="application/json",
            body=json.dumps(body if body is not None else {"error": "not found"}),
        )

    def release(self) -> None:
        self.hold.clear()
        while self.held:
            # The page may have given up on the request already.
            with contextlib.suppress(Error):
                self.fulfill(self.held.pop(0))

    def asked(self, path: str) -> int:
        return sum(asked == path for _, asked, _, _ in self.requests)

    def sent(self, method: str, path: str) -> Any:
        """The body of the last such request."""
        return json.loads(next(
            body or "null" for asked, where, _, body in reversed(self.requests)
            if (asked, where) == (method, path)
        ))

    def wait_held(self, path: str) -> None:
        for _ in range(100):
            if any(urlsplit(r.request.url).path == path for r in self.held):
                return
            self.page.wait_for_timeout(50)
        self.fail(f"{path} was not asked")

    def test_job_alert_switches_save_with_keyboard_and_survive_reload(self) -> None:
        page = self.page
        page.set_viewport_size({"width": 390, "height": 844})
        page.goto(f"{ORIGIN}/#automations")
        telegram = page.get_by_role("switch", name="Telegram", exact=True)
        email = page.get_by_role("switch", name="Email", exact=True)
        expect(telegram).to_be_enabled()
        expect(telegram).to_have_attribute("aria-checked", "true")
        expect(email).to_have_attribute("aria-checked", "true")
        self.assertTrue(page.evaluate("""() => Boolean(
            $('jobAlertsPanel').compareDocumentPosition($('automationsTabs')) & 4)
        """))
        self.hold.add("/api/job-alerts")
        telegram.focus()
        page.keyboard.press("Space")
        self.wait_held("/api/job-alerts")
        expect(telegram).to_be_disabled()
        expect(email).to_be_disabled()
        expect(page.locator("#jobAlertsPanel")).to_have_attribute("aria-busy", "true")
        self.assertEqual(self.sent("POST", "/api/job-alerts"), {
            "channel": "telegram", "on": False,
        })
        self.answers["/api/job-alerts"] = {
            "telegram": False, "email": True, "email_configured": True,
        }
        self.release()
        expect(telegram).to_be_enabled()
        expect(telegram).to_have_attribute("aria-checked", "false")
        self.answers["/api/job-alerts"] = {
            "telegram": False, "email": False, "email_configured": True,
        }
        email.focus()
        page.keyboard.press("Enter")
        expect(email).to_have_attribute("aria-checked", "false")
        self.assertEqual(self.sent("POST", "/api/job-alerts"), {
            "channel": "email", "on": False,
        })
        expect(page.locator("#jobAlertsOff")).to_contain_text(
            "No job alerts are being sent."
        )
        page.reload()
        expect(telegram).to_have_attribute("aria-checked", "false")
        expect(email).to_have_attribute("aria-checked", "false")
        page.get_by_role("tab", name="New rule", exact=True).click()
        heading = page.get_by_role("heading", name="Job alerts", exact=True)
        expect(heading).to_be_visible()
        expect(page.locator("#jobAlertsPanel")).to_contain_text(
            "still come when these are off."
        )

    def test_job_alert_switch_error_keeps_old_state_and_allows_retry(self) -> None:
        page = self.page
        page.goto(f"{ORIGIN}/#automations")
        telegram = page.get_by_role("switch", name="Telegram", exact=True)
        expect(telegram).to_be_enabled()

        def refuse(route):
            if route.request.method == "POST":
                route.fulfill(status=400, json={"error": "Could not save alerts"})
            else:
                route.fallback()

        page.route("**/api/job-alerts", refuse)
        telegram.click()
        expect(page.locator("#messageText")).to_have_text("Could not save alerts")
        expect(telegram).to_be_enabled()
        expect(telegram).to_have_attribute("aria-checked", "true")
        expect(page.locator("#jobAlertsPanel")).to_have_attribute("aria-busy", "false")

    def test_job_alert_save_ignores_get_started_before_save(self) -> None:
        page = self.page
        path = "/api/job-alerts"
        page.goto(f"{ORIGIN}/#automations")
        telegram = page.get_by_role("switch", name="Telegram", exact=True)
        expect(telegram).to_be_enabled()
        self.hold.add(("GET", path))
        page.evaluate("void refresh(true)")
        self.wait_held(path)
        self.answers[path] = {
            "telegram": False, "email": True, "email_configured": True,
        }
        telegram.click()
        expect(telegram).to_be_enabled()
        expect(telegram).to_have_attribute("aria-checked", "false")
        self.answers[path] = ANSWERS[path]
        self.release()
        page.wait_for_function("loading === null")
        expect(telegram).to_have_attribute("aria-checked", "false")
        self.assertFalse(page.evaluate("kept.get('/api/job-alerts').telegram"))

    def test_job_alert_save_ignores_get_started_during_save(self) -> None:
        page = self.page
        path = "/api/job-alerts"
        page.goto(f"{ORIGIN}/#automations")
        telegram = page.get_by_role("switch", name="Telegram", exact=True)
        expect(telegram).to_be_enabled()
        self.hold.add(("POST", path))
        telegram.click()
        self.wait_held(path)
        post = self.held.pop()
        self.hold.add(("GET", path))
        page.evaluate("void refresh(true)")
        self.wait_held(path)
        self.answers[path] = {
            "telegram": False, "email": True, "email_configured": True,
        }
        self.fulfill(post)
        expect(telegram).to_be_enabled()
        expect(telegram).to_have_attribute("aria-checked", "false")
        self.answers[path] = ANSWERS[path]
        self.release()
        page.wait_for_function("loading === null")
        expect(telegram).to_have_attribute("aria-checked", "false")
        self.assertFalse(page.evaluate("kept.get('/api/job-alerts').telegram"))

    def test_job_alert_email_setup_and_sources_switched_off_state(self) -> None:
        page = self.page
        self.answers["/api/job-alerts"] = {
            "telegram": False, "email": True, "email_configured": False,
        }
        page.goto(f"{ORIGIN}/#automations")
        email = page.get_by_role("switch", name="Email", exact=True)
        expect(email).to_be_disabled()
        expect(email).to_have_attribute("aria-checked", "false")
        expect(page.locator("#jobAlertsOff")).to_be_visible()
        expect(page.locator("#emailAlertsSetup")).to_have_text(
            "Email is not set up. The README explains how."
        )
        self.answers["/api/job-alerts"] = {
            "telegram": True, "email": False, "email_configured": True,
        }
        page.goto(f"{ORIGIN}/#history")
        expect(page.locator("#emailState")).to_have_text(
            "Email alerts are off. Turn them on in Automations."
        )
        self.answers["/api/job-alerts"] = {
            "telegram": True, "email": True, "email_configured": True,
        }
        page.evaluate("refresh(true)")
        expect(page.locator("#emailState")).to_have_text("Email alerts are on.")

    def test_access_code_is_asked_on_the_page_and_remembered(self) -> None:
        self.code = "example-code"
        page = self.page
        # Browsers built into other apps have no prompt().
        page.add_init_script("window.prompt = () => { throw Error('not supported') }")
        page.goto(f"{ORIGIN}/#inbox")
        box, field = page.locator("#codeDialog"), page.get_by_role("textbox", name="Access code")
        expect(field).to_be_focused()
        field.fill("wrong")
        field.press("Enter")
        expect(box.get_by_role("alert")).to_contain_text("not right")
        self.assertIsNone(page.evaluate("localStorage.getItem('jobRadarToken')"))
        field.fill(" example-code ")
        box.get_by_role("button", name="Open Job Radar").click()
        expect(box).not_to_be_visible()
        expect(page.locator("#inboxList .job-row")).to_have_count(1)
        page.reload()
        expect(page.locator("#inboxList .job-row")).to_have_count(1)
        expect(box).not_to_be_visible()

    def test_access_code_box_can_be_closed_and_opened_again(self) -> None:
        self.code = "example-code"
        page = self.page
        page.goto(f"{ORIGIN}/#inbox")
        box = page.locator("#codeDialog")
        box.get_by_role("button", name="Not now").click()
        expect(box).not_to_be_visible()
        again = page.locator("#inboxList").get_by_role("button", name="Try again")
        again.wait_for()
        page.wait_for_timeout(3100)
        again.click()
        expect(box).to_be_visible()

    def test_applied_for_you_escapes_results_and_saves_each_question_kind(self) -> None:
        page = self.page
        unsafe = '<img src=x onerror=boom()> & "answer"'
        kinds = ["text", "textarea", "select", "multiselect", "checkbox"]
        self.answers["/api/auto-apply"] = {
            "on": False, "problems": [],
            "questions": [
                {"question_id": f"q{i}", "label": f"Question {i} {unsafe}",
                 "kind": kind, "options": [unsafe, "Another option"], "jobs": 3}
                for i, kind in enumerate(kinds)
            ],
            "runs": [
                {"job_id": f"j{i}", "title": f"Role {unsafe}", "company": unsafe,
                 "status": status, "reason": f"Reason {unsafe}",
                 "job_url": "javascript:boom()" if i else "https://example.com/0",
                 "created_at": "2026-12-29T00:50:00+00:00",
                 "sent_at": "2026-12-29T00:59:00+00:00",
                 "updated_at": "2026-12-29T01:00:00+00:00",
                 "left_empty": [f"Empty {unsafe}"],
                 "sent": [{"label": unsafe, "value": "asha@example.com"}]}
                for i, status in enumerate(("confirmed", "skipped", "unsure", "retry"))
            ],
        }
        page.goto(f"{ORIGIN}/#applications?tab=auto")
        page.get_by_role("switch", name="Apply automatically").wait_for()
        self.assertEqual(page.locator("#applicationsTabs [aria-selected=true]").inner_text(),
                         "Auto-apply")
        self.assertEqual(page.locator(".auto-apply .chip").all_inner_texts(),
                         ["Skipped", "Working"])
        self.assertEqual(page.locator(".auto-apply img").count(), 0)
        self.assertIn(unsafe, page.inner_text(".auto-apply"))
        page.get_by_role("tab", name="Sent for you 2").click()
        page.locator("#auto-sent-j0 summary").wait_for()
        self.assertEqual(page.locator(".auto-apply .chip").all_inner_texts(),
                         ["Sent", "Not sure"])
        self.assertEqual(page.locator(".auto-apply img").count(), 0)
        self.assertEqual(page.locator(".auto-apply h2 a").evaluate_all(
            "links => links.map(link => link.href)"), ["https://example.com/0"])
        self.assertEqual(page.locator(".auto-apply details[open]").count(), 0)
        page.locator("#auto-sent-j0 summary").click()
        page.get_by_text("asha@example.com").first.wait_for()
        page.locator("#auto-empty-j0 summary").click()
        page.get_by_text(f"Empty {unsafe}").first.wait_for()
        self.assertNotIn("asha@example.com", page.evaluate(
            "saveSession(), JSON.stringify(sessionStorage)"
        ))
        page.get_by_role("tab", name="Auto-apply").click()
        self.assertEqual(page.locator("#auto-answer-q2").input_value(), "")
        self.assertEqual(page.locator("#auto-answer-q3 option:checked").count(), 0)
        self.assertFalse(page.is_checked("#auto-answer-q4"))
        values = ["Asha Example", "First line\nSecond line", unsafe,
                  [unsafe, "Another option"], True]
        for i, (kind, value) in enumerate(zip(kinds, values)):
            field = page.locator(f"#auto-answer-q{i}")
            if kind == "checkbox":
                field.check()
            elif kind in ("select", "multiselect"):
                field.select_option(value)
            else:
                field.fill(value)
            field.locator("xpath=ancestor::form").get_by_role("button", name="Save").click()
            page.wait_for_function("() => !autoSaving.size && !loading")
            self.assertEqual(self.sent("POST", "/api/auto-apply/answers"), {
                "question_id": f"q{i}", "value": value,
            })
        self.assertEqual(page.locator(".auto-apply img").count(), 0)
        page.reload()
        page.get_by_role("switch").wait_for()
        self.assertEqual(page.evaluate("location.hash"), "#applications?tab=auto")

    def test_auto_apply_suggestion_saves_only_when_accepted(self) -> None:
        page = self.page
        unsafe = '<img src=x onerror=boom()> & "answer"'
        values = [unsafe, [unsafe, "Another option"], True]
        self.answers["/api/auto-apply"] = {
            "on": False, "problems": [], "runs": [], "questions": [
                {"question_id": f"q{i}", "label": f"Question {i}", "kind": kind,
                 "options": [unsafe, "Another option"], "jobs": 1,
                 "suggestion": {"type": unsafe, "value": value}}
                for i, (kind, value) in enumerate(zip(
                    ["text", "multiselect", "checkbox"], values
                ))
            ] + [{"question_id": "q3", "label": "Unknown", "kind": "text",
                  "options": [], "jobs": 1, "suggestion": None}],
        }
        page.set_viewport_size({"width": 390, "height": 800})
        page.goto(f"{ORIGIN}/#applications?tab=auto")
        buttons = page.get_by_role("button", name="Yes, use this", exact=True)
        expect(buttons).to_have_count(3)
        self.assertEqual(page.input_value("#auto-answer-q0"), "")
        self.assertEqual(page.locator("#auto-answer-q1 option:checked").count(), 0)
        self.assertFalse(page.is_checked("#auto-answer-q2"))
        self.assertFalse(any(method == "POST" for method, *_ in self.requests))
        expect(page.locator("#auto-answer-q1-suggestion")).to_have_text(
            f"Looks like: {unsafe}. Suggested answer: {unsafe}, Another option"
        )
        self.assertEqual(page.locator(".auto-apply img").count(), 0)
        for i, value in enumerate(values):
            button = page.locator(f"#auto-answer-q{i}-suggest")
            expect(button).to_have_attribute(
                "aria-describedby",
                f"auto-answer-q{i}-label auto-answer-q{i}-suggestion",
            )
            button.focus()
            before = page.locator(f"#auto-answer-q{i}").bounding_box()
            self.hold.add("/api/auto-apply/answers")
            page.keyboard.press("Enter")
            self.wait_held("/api/auto-apply/answers")
            expect(button).to_be_disabled()
            self.assertEqual(page.locator(f"#auto-answer-q{i}").bounding_box(), before)
            self.release()
            page.wait_for_function("() => !autoSaving.size && !loading")
            self.assertEqual(self.sent("POST", "/api/auto-apply/answers"), {
                "question_id": f"q{i}", "value": value,
            })
        page.fill("#auto-answer-q0", "My own answer")
        page.click("#auto-answer-q0-save")
        page.wait_for_function("() => !autoSaving.size && !loading")
        self.assertEqual(self.sent("POST", "/api/auto-apply/answers"), {
            "question_id": "q0", "value": "My own answer",
        })
        self.assertTrue(page.evaluate(
            "document.documentElement.scrollWidth <= innerWidth"
        ))

    def test_auto_apply_projects_are_used_alone_or_together(self) -> None:
        page = self.page
        first, second = "First <b>text</b> & more.", "Second text.\nNew line."
        self.answers["/api/auto-apply"] = {
            "on": False, "problems": [], "runs": [], "questions": [{
                "question_id": "q0", "label": "Describe a project",
                "kind": "textarea", "options": [], "jobs": 1,
                "suggestion": {"type": "Your written answers", "choices": [
                    {"title": "Tracker <b>", "text": first},
                    {"title": "Planner", "text": second},
                    {"title": "Third", "text": "Third text."},
                ]},
            }],
        }
        page.set_viewport_size({"width": 390, "height": 800})
        page.goto(f"{ORIGIN}/#applications?tab=auto")
        page.get_by_role("group", name="Your projects: pick one or more").wait_for()
        box = page.locator("#auto-answer-q0")
        tracker = page.get_by_role("checkbox", name="Tracker <b>", exact=True)
        planner = page.get_by_role("checkbox", name="Planner", exact=True)
        expect(box).to_have_value("")
        self.assertEqual(page.locator(".auto-apply input:checked").count(), 0)
        self.assertEqual(page.locator(".auto-apply b").count(), 0)
        self.assertEqual(
            page.get_by_role("button", name="Yes, use this", exact=True).count(), 0
        )
        page.click("#auto-answer-q0-save")  # Empty, so the browser refuses it.
        self.assertFalse(any(method == "POST" for method, *_ in self.requests))

        planner.focus()
        page.keyboard.press("Space")
        expect(planner).to_be_focused()
        expect(box).to_have_value(second)
        tracker.check()
        expect(box).to_have_value(f"{second}\n\n{first}")
        expect(page.locator("[data-auto-length]")).to_have_text(
            f"{len(second) + 2 + len(first)} characters"
        )
        page.evaluate("refresh(true)")
        page.wait_for_function("() => !loading")
        expect(box).to_have_value(f"{second}\n\n{first}")
        expect(tracker).to_be_checked()
        expect(planner).to_be_checked()
        planner.uncheck()
        expect(box).to_have_value(first)

        box.fill(f"My start. {first} My end.")
        expect(tracker).to_be_checked()
        box.fill("My own words about the tracker.")
        expect(tracker).not_to_be_checked()
        planner.check()
        joined = f"My own words about the tracker.\n\n{second}"
        expect(box).to_have_value(joined)
        self.assertFalse(any(method == "POST" for method, *_ in self.requests))
        page.click("#auto-answer-q0-save")
        page.wait_for_function("() => !autoSaving.size && !loading")
        self.assertEqual(self.sent("POST", "/api/auto-apply/answers"), {
            "question_id": "q0", "value": joined,
        })
        self.assertTrue(page.evaluate(
            "document.documentElement.scrollWidth <= innerWidth"
        ))

    def test_auto_apply_flow_opens_and_a_used_answer_can_be_corrected(self) -> None:
        page = self.page
        unsafe = "<img src=x onerror=boom()>"
        jobs = [
            {"job_id": "j1", "title": f"Role {unsafe}", "company": unsafe,
             "job_url": "https://example.com/1", "detail": unsafe},
            {"job_id": "j2", "title": "Bad link", "company": "Example Labs",
             "job_url": "javascript:boom()", "detail": ""},
        ]
        self.answers["/api/auto-apply"] = {
            "on": True, "problems": [], "runs": [], "questions": [],
            "answers": [
                {"question_id": "q1", "label": f"City {unsafe}", "kind": "text",
                 "options": [], "value": "Pune"},
                {"question_id": "q2", "label": "Website", "kind": "text",
                 "options": [], "value": None},
            ],
            "flow": {"days": 3, "answer_wait_days": 14, "steps": [
                {"key": "found", "name": "New jobs found", "help": "", "count": 13,
                 "stopped": []},
                {"key": "form", "name": "On a form the tool can fill", "count": 0,
                 "help": "Apply yourself.", "stopped": [
                     {"reason": f"On {unsafe}", "count": 13, "jobs": jobs}]},
            ]},
        }
        page.set_viewport_size({"width": 390, "height": 800})
        page.goto(f"{ORIGIN}/#applications?tab=auto")
        page.get_by_text(
            "New jobs from the last 3 days, plus jobs tried within 14 days.",
            exact=False,
        ).wait_for()
        page.locator("#flow-form summary").click()
        page.get_by_text("Showing the best 2 of 13.").wait_for()
        self.assertEqual(page.locator(".flow a").evaluate_all(
            "links => links.map(link => link.href)"), ["https://example.com/1"])
        self.assertEqual(page.locator(".auto-apply img").count(), 0)
        page.get_by_text("Left empty").wait_for()
        page.locator("#auto-used-q1 summary").click()
        self.assertEqual(page.input_value("#auto-answer-q1"), "Pune")
        page.fill("#auto-answer-q1", "Delhi")
        page.evaluate("refresh(true)")
        self.assertEqual(page.input_value("#auto-answer-q1"), "Delhi")
        page.click("#auto-answer-q1-save")
        page.wait_for_function("() => !autoSaving.size && !loading")
        self.assertEqual(self.sent("POST", "/api/auto-apply/answers"),
                         {"question_id": "q1", "value": "Delhi"})
        self.assertTrue(page.evaluate(
            "document.documentElement.scrollWidth <= innerWidth"
        ))

    def test_auto_apply_switch_missing_details_errors_and_keyboard_on_phone(self) -> None:
        page = self.page
        overview = {"on": False, "problems": ["Add your resume."],
                    "questions": [], "runs": []}
        self.answers["/api/auto-apply"] = overview
        page.set_viewport_size({"width": 390, "height": 800})
        page.goto(f"{ORIGIN}/#applications?tab=results")
        page.get_by_role("tab", name="Results").focus()
        page.keyboard.press("End")
        switch = page.get_by_role("switch", name="Apply automatically")
        expect(switch).to_be_disabled()
        self.assertEqual(page.inner_text("#autoApplyState"),
                         "Cannot switch on: Add your resume.")
        overview["problems"] = []
        page.evaluate("refresh(true)")
        expect(switch).to_be_enabled()
        page.route("**/api/auto-apply", lambda route: route.fulfill(
            status=400, json={"error": "Missing required details"}
        ) if route.request.method == "POST" else self.answer(route))
        switch.click()
        page.get_by_text("Missing required details", exact=True).first.wait_for()
        expect(switch).to_have_attribute("aria-checked", "false")
        page.unroute("**/api/auto-apply")
        overview["on"] = True
        switch.click()
        expect(switch).to_have_attribute("aria-checked", "true")
        self.assertEqual(self.sent("POST", "/api/auto-apply"), {"on": True})
        overview["problems"] = ["Add your resume."]
        page.evaluate("refresh(true)")
        page.get_by_text("On, but cannot apply: Add your resume.").wait_for()
        expect(switch).to_be_enabled()
        overview["on"] = False
        switch.click()
        expect(switch).to_have_attribute("aria-checked", "false")
        self.assertEqual(self.sent("POST", "/api/auto-apply"), {"on": False})
        self.assertTrue(page.evaluate(
            "document.documentElement.scrollWidth <= innerWidth"
        ))

    def test_auto_apply_question_drafts_survive_refresh_and_failed_save(self) -> None:
        page = self.page
        overview = {"on": False, "problems": [], "runs": [], "questions": [
            {"question_id": "q1", "label": "About you", "kind": "textarea",
             "options": [], "jobs": 2},
        ]}
        self.answers["/api/auto-apply"] = overview
        page.goto(f"{ORIGIN}/#applications?tab=auto")
        page.fill("#auto-answer-q1", "Asha Example")
        overview["questions"][0]["jobs"] = 3
        page.evaluate("refresh(true)")
        self.assertEqual(page.input_value("#auto-answer-q1"), "Asha Example")
        page.route("**/api/auto-apply/answers", lambda route: route.fulfill(
            status=400, json={"error": "Unknown question"}
        ))
        page.locator(".auto-apply form button").click()
        page.get_by_text("Unknown question", exact=True).first.wait_for()
        self.assertEqual(page.input_value("#auto-answer-q1"), "Asha Example")
        self.assertNotIn("Asha Example", page.evaluate(
            "saveSession(), JSON.stringify(sessionStorage)"
        ))
        page.unroute("**/api/auto-apply/answers")
        page.locator(".auto-apply form button").click()
        page.get_by_text("Answer saved.", exact=True).first.wait_for()
        page.wait_for_function("() => !autoSaving.size && !loading")
        self.assertEqual(self.sent("POST", "/api/auto-apply/answers"), {
            "question_id": "q1", "value": "Asha Example",
        })

    def test_reload_keeps_filters_sort_page_tab_and_scroll(self) -> None:
        page, self.jobs = self.page, MANY
        page.goto(f"{ORIGIN}/#jobs?q=role")
        page.select_option("#jobSort", "company")
        page.select_option("#jobState", "pending")
        page.evaluate("setTab('later')")
        page.click("#jobsPager [data-page=next]")
        page.get_by_text("Page 2 of 3").wait_for()
        page.get_by_text("Role b3", exact=True).wait_for()
        page.wait_for_function("() => !loading")
        page.evaluate("$('main').scrollTop = 400")
        address = page.evaluate("location.hash")
        self.assertEqual(
            address, "#jobs?q=role&sort=company&state=pending&page=2&tab=later"
        )
        page.reload()
        page.get_by_text("Role b3", exact=True).wait_for()
        page.wait_for_function("() => !loading")
        self.assertEqual(page.evaluate("location.hash"), address)
        self.assertEqual(page.evaluate("[state.view, state.tab]"), ["jobs", "later"])
        self.assertEqual(page.input_value("#search"), "role")
        self.assertEqual(page.input_value("#jobSort"), "company")
        self.assertEqual(page.input_value("#jobState"), "pending")
        self.assertEqual(page.evaluate("$('main').scrollTop"), 400)
        sent = [q for _, path, q, _ in self.requests if path == "/api/jobs"][-1]
        self.assertEqual((sent["offset"], sent["sort"]), (["25"], ["company"]))
        page.go_back()
        page.get_by_text("Page 1 of 3").wait_for()

        page.goto(f"{ORIGIN}/#applications?tab=results")
        page.get_by_text("Nothing to count yet").wait_for()
        page.reload()
        page.get_by_text("Nothing to count yet").wait_for()
        chosen = page.locator("#applicationsTabs [aria-selected=true]")
        self.assertEqual(chosen.inner_text(), "Results")
        page.goto(f"{ORIGIN}/#market?window=90&role=api")
        page.wait_for_selector("#marketCards .card")
        sent = next(q for _, path, q, _ in self.requests if path == "/api/market/skills")
        self.assertEqual(sent, {"window": ["90"], "role_family": ["api"]})

    def test_panel_reload_back_close_and_focus(self) -> None:
        page, self.jobs = self.page, MANY
        dialog = page.locator("#detailsDialog")
        focused = "document.activeElement.dataset.id"
        page.goto(f"{ORIGIN}/#jobs?q=role")
        page.get_by_text("Page 1 of 3").wait_for()
        depth = page.evaluate("history.length")
        # The whole row opens the job.
        page.locator("#jobsTable tr", has_text="Role b1").locator("td").nth(1).click()
        page.click("#tab-description")
        dialog.get_by_text("Python and Kafka").first.wait_for()
        self.assertEqual(
            page.evaluate("location.hash"), "#jobs?q=role&job=b1&part=description"
        )
        page.reload()
        dialog.get_by_text("Python and Kafka").first.wait_for()
        page.go_back()
        expect(dialog).not_to_be_visible()
        self.assertEqual(page.evaluate("location.hash"), "#jobs?q=role")
        self.assertEqual(page.evaluate(focused), "b1")
        page.go_forward()
        dialog.get_by_text("Python and Kafka").first.wait_for()

        # Closing goes the same step back, so the next Back is not swallowed.
        page.keyboard.press("Escape")
        page.wait_for_function("() => location.hash === '#jobs?q=role' && !closing")
        self.assertEqual(page.evaluate("history.length"), depth + 1)
        page.locator("[data-action=details][data-id=c1]").click()
        page.mouse.click(300, 500)
        expect(dialog).not_to_be_visible()
        page.wait_for_function("() => !closing")
        self.assertEqual(page.evaluate(focused), "c1")
        page.click("#side [data-view=market]")
        page.wait_for_selector("#marketCards .card")
        page.go_back()
        page.wait_for_function("() => location.hash === '#jobs?q=role'")

        # A copied address has no step to go back to.
        page.goto("about:blank")
        page.goto(f"{ORIGIN}/#jobs?job=b1")
        page.locator("#detailsTitle", has_text="Role b1").wait_for()
        page.click("#closeDetails")
        page.wait_for_function("() => location.hash === '#jobs'")
        page.goto(f"{ORIGIN}/#jobs?job=unknown")
        page.locator("#messageText").get_by_text("not found").wait_for()
        self.assertEqual(page.evaluate("location.hash"), "#jobs")

    def test_previous_and_next_follow_the_list(self) -> None:
        page, self.jobs = self.page, MANY[:3]
        page.goto(f"{ORIGIN}/#jobs")
        page.locator("[data-action=details][data-id=a1]").click()
        expect(page.locator("#panelPrevious")).to_be_disabled()
        for name in ("b1", "c1"):
            page.click("#panelNext")
            expect(page.locator("#detailsTitle")).to_have_text(f"Role {name}")
        expect(page.locator("#panelNext")).to_be_disabled()
        page.click("#panelPrevious")
        expect(page.locator("#detailsTitle")).to_have_text("Role b1")
        self.assertEqual(page.evaluate("location.hash"), "#jobs?job=b1")
        page.click("#closeDetails")
        page.wait_for_function("() => location.hash === '#jobs'")
        page.wait_for_function("() => document.activeElement.dataset.id === 'b1'")

    def test_skip_in_the_panel_asks_for_the_reason_in_place(self) -> None:
        page, self.jobs = self.page, MANY[:3]
        self.answers["/api/jobs/b1/triage"] = {}
        page.goto(f"{ORIGIN}/#jobs?job=b1")
        page.locator("#detailsBar [data-action=inbox-skip]").click()
        page.get_by_role("button", name="Wrong stack").click()
        page.locator("#messageText").get_by_text("Skipped.").wait_for()
        self.assertEqual(
            self.sent("PATCH", "/api/jobs/b1/triage"),
            {"decision": "reject", "reason": "stack"},
        )

    def test_application_answers_are_saved_and_unsaved_ones_are_kept(self) -> None:
        page, self.jobs = self.page, MANY[:3]
        items = [
            {"item_id": n, "normalized_term": f"skill {n}", "requirement_type": "required",
             "evidence_status": status, "evidence_excerpt": proof, "confirmed": False}
            for n, status, proof in (
                (1, "supported", "Built it"), (2, "supported", "Used it"),
                (3, "missing", ""), (4, "supported", "Maybe"),
            )
        ]
        packet = {**PACKET, "items": items}
        self.answers["/api/application-packets/p1"] = packet
        self.answers["/api/unfinished"] = {
            "items": [job("b1", packet_id="p1")], "total": 1,
        }
        page.goto(f"{ORIGIN}/#applications")
        page.locator("[data-action=open-packet]").click()
        page.get_by_text("1 of 4 answered.").wait_for()
        expect(page.locator("#approveButton")).to_be_disabled()
        page.locator("[data-packet-item='1'] label", has_text="Yes").click()
        page.locator("[data-packet-item='2'] label", has_text="Related only").click()
        page.fill("#packetIntroduction", "My own words")

        # Neither a refresh nor a reload loses them.
        page.evaluate("refresh(true)")
        page.reload()
        page.get_by_text("3 of 4 answered.").wait_for()
        self.assertEqual(page.input_value("#packetIntroduction"), "My own words")

        # Closing and Back ask first.
        page.keyboard.press("Escape")
        page.click("[data-action=ask-stay]")
        page.go_back()
        page.locator("#detailsAsk").wait_for()
        self.assertEqual(page.input_value("#packetIntroduction"), "My own words")
        self.assertIn("packet=p1", page.evaluate("location.hash"))
        page.click("[data-action=ask-save]")
        expect(page.locator("#detailsDialog")).not_to_be_visible()
        self.assertEqual(
            self.sent("PATCH", "/api/application-packets/p1"),
            {"introduction": "My own words", "items": [
                {"item_id": 1, "evidence_status": "supported",
                 "evidence_excerpt": "Built it", "confirmed": True},
                {"item_id": 2, "evidence_status": "related",
                 "evidence_excerpt": "Used it", "confirmed": False},
                {"item_id": 3, "evidence_status": "missing",
                 "evidence_excerpt": "", "confirmed": False},
                {"item_id": 4, "evidence_status": "supported",
                 "evidence_excerpt": "Maybe", "confirmed": False},
            ]},
        )

        # "Do not save" really forgets them.
        page.wait_for_function("() => !closing")
        page.locator("[data-action=open-packet]").click()
        page.fill("#packetIntroduction", "Forget me")
        page.click("#closeDetails")
        page.click("[data-action=ask-drop]")
        page.wait_for_function("() => !closing")
        page.locator("[data-action=open-packet]").click()
        self.assertEqual(page.input_value("#packetIntroduction"), "Hello")

        self.answers["/api/jobs/b2/submitted"] = {}
        page.click("[data-action=ask-channel]")
        page.get_by_role("button", name="Through someone I know").click()
        page.locator("#messageText").get_by_text("Marked as applied").wait_for()
        self.assertEqual(
            self.sent("POST", "/api/jobs/b2/submitted"), {"channel": "referral"}
        )

    def test_a_late_save_never_touches_the_panel_that_is_open_now(self) -> None:
        page = self.page
        self.answers["/api/application-packets/p2"] = {
            **PACKET, "packet_id": "p2", "job_id": "c2", "title": "Role c2",
            "introduction": "Second",
        }
        self.answers["/api/unfinished"] = {"total": 2, "items": [
            job("b2", packet_id="p1"), job("c2", packet_id="p2"),
        ]}
        first, second = (
            page.locator(f"[data-action=open-packet][data-packet={name}]")
            for name in ("p1", "p2")
        )
        page.goto(f"{ORIGIN}/#applications?tab=finish")
        for reopened, title, text in (
            (second, "Role c2", "Second"), (first, "Role b2", "Hello"),
        ):
            first.click()
            page.fill("#packetIntroduction", "For the first")
            self.hold = {"/api/application-packets/p1"}
            page.click("[data-action=save-packet]")
            self.wait_held("/api/application-packets/p1")
            page.click("#closeDetails")
            page.click("[data-action=ask-drop]")
            page.wait_for_function("() => !closing")
            self.hold.clear()
            reopened.click()
            expect(page.locator("#packetIntroduction")).to_have_value(text)
            page.fill("#packetIntroduction", "Typed now")
            self.release()
            page.locator("#messageText").get_by_text("Saved.").wait_for()
            self.assertEqual(page.input_value("#packetIntroduction"), "Typed now")
            self.assertEqual(page.inner_text("#detailsTitle"), title)
            self.assertTrue(page.evaluate("edited"))
            page.click("#closeDetails")
            page.click("[data-action=ask-drop]")
            page.wait_for_function("() => !closing")
            page.evaluate("message('')")

    def test_other_actions_keep_unsaved_notes(self) -> None:
        page = self.page
        old = "2026-01-02T10:00:00+00:00"
        self.jobs = [job(
            "b1", application_status="submitted", applied_at=old, last_contact=old,
            packet_id="p1", is_active=False,
        )]
        self.answers["/api/jobs/b1/outreach"] = {
            "message": "Hi", "short_message": "Hi", "subject": "Hi", "contacts": [],
            "follow_up": "I applied for Role b1.",
        }
        page.route(
            "**/api/jobs/b1",
            lambda route: route.fulfill(json={})
            if route.request.method == "PATCH" else route.fallback(),
        )
        page.goto(f"{ORIGIN}/#jobs?job=b1&part=application")
        page.wait_for_function("() => fullJobs.get('b1')?.job")
        page.fill("#detailNotes", "My notes")
        page.click("#detailsBar [data-action=follow-up]")
        page.click("#detailsBar [data-action=copy-message]")
        self.jobs[0] = {**self.jobs[0], "application_status": "recruiter_screen"}
        page.click("#detailsBar [data-action=sent]")
        page.locator("#messageText").get_by_text("Noted.").wait_for()
        # The rest of the panel is up to date.
        expect(page.locator("#detailStatus")).to_have_value("recruiter_screen")
        self.assertIn("Recruiter call", page.inner_text("#detailsSub"))
        self.assertEqual(page.input_value("#detailNotes"), "My notes")

        page.click("#tab-overview")
        self.jobs[0] = {**self.jobs[0], "is_active": True}
        page.click("[data-action=activate]")
        expect(page.locator("[data-action=activate]")).to_have_count(0)
        page.click("#tab-application")
        self.assertEqual(page.input_value("#detailNotes"), "My notes")

        page.click("#detailsBar [data-action=open-packet]")
        page.click("[data-action=ask-stay]")
        self.assertEqual(page.input_value("#detailNotes"), "My notes")
        page.click("#detailsBar [data-action=open-packet]")
        page.click("[data-action=ask-drop]")
        expect(page.locator("#packetIntroduction")).to_have_value("Hello")

    def test_text_typed_while_saving_survives(self) -> None:
        page = self.page
        old = "2026-01-02T10:00:00+00:00"
        self.jobs = [job("b1", application_status="submitted", applied_at=old,
                         last_contact=old, notes="")]
        page.goto(f"{ORIGIN}/#jobs?job=b1&part=application")
        page.wait_for_function("() => fullJobs.get('b1')?.job")
        save = page.locator("#applicationForm button")
        page.fill("#detailNotes", "One")
        self.hold = {"/api/jobs/b1"}
        save.click()
        expect(save).to_be_disabled()
        page.fill("#detailNotes", "One two")
        self.jobs[0]["notes"] = "One"
        self.release()
        page.locator("#messageText").get_by_text("not saved yet").wait_for()
        page.wait_for_function("() => !loading && fullJobs.get('b1')?.job")
        self.assertEqual(page.input_value("#detailNotes"), "One two")
        self.assertTrue(page.evaluate("edited"))
        expect(save).to_be_enabled()

        page.goto("about:blank")
        self.answers["/api/application-packets/p1/approve"] = {
            **PACKET, "status": "approved",
        }
        self.answers["/api/unfinished"] = {
            "items": [job("b2", packet_id="p1")], "total": 1,
        }
        path = "/api/application-packets/p1"
        page.goto(f"{ORIGIN}/#applications?tab=finish")
        page.click("[data-packet=p1]")
        page.fill("#packetIntroduction", "One")
        before = self.asked(path)
        self.hold = {path}
        page.locator("#approveButton").dblclick()
        self.wait_held(path)
        page.fill("#packetIntroduction", "One two")
        for button in ("#approveButton", "[data-action=save-packet]"):
            expect(page.locator(button)).to_be_disabled()
        self.release()
        page.locator("#messageText").get_by_text("not saved yet").wait_for()
        self.assertEqual(page.input_value("#packetIntroduction"), "One two")
        self.assertTrue(page.evaluate("edited"))
        self.assertEqual((self.asked(path), self.asked(f"{path}/approve")), (before + 1, 0))

        self.answers[path] = {**PACKET, "introduction": "One two"}
        self.hold = {f"{path}/approve"}
        page.click("#approveButton")
        self.wait_held(f"{path}/approve")
        expect(page.locator("#approveButton")).to_be_disabled()
        self.release()
        page.locator("#detailsSub").get_by_text("Approved", exact=True).wait_for()
        self.assertEqual(self.asked(f"{path}/approve"), 1)

    def test_approved_packet_keeps_manual_submission_actions(self) -> None:
        page = self.page
        posting = "https://jobs.example.test/role"
        self.answers["/api/unfinished"] = {
            "items": [job("b2", packet_id="p1", job_url=posting)], "total": 1,
        }
        self.answers["/api/application-packets/p1"] = {
            **PACKET, "status": "approved", "job_url": posting,
        }
        page.goto(f"{ORIGIN}/#applications?tab=finish")
        row = page.locator(".app-row", has_text="Role b2")
        expect(row.get_by_role("button", name="I applied", exact=False)).to_be_visible()
        row.locator("summary").click()
        expect(row.get_by_role("link", name="Open posting", exact=False)).to_be_visible()
        row.get_by_role("button", name="View application", exact=False).click()
        expect(page.locator("#detailsSub")).to_contain_text("Approved")
        expect(page.locator("#detailsBody")).to_contain_text("send it yourself")
        footer = page.locator("#detailsFoot")
        expect(footer.get_by_role("link", name="Open posting")).to_have_attribute(
            "href", posting
        )
        expect(footer.get_by_role("button", name="I applied")).to_be_visible()
        expect(footer.get_by_role("button", name="Approve", exact=True)).to_have_count(0)
        # The way forward when the resume file was replaced after approving.
        expect(page.get_by_role("button", name="Build again from my resume")).to_be_visible()

    def test_build_again_locks_the_screen_and_shows_the_new_text(self) -> None:
        page = self.page
        self.answers["/api/unfinished"] = {
            "items": [job("b2", packet_id="p1")], "total": 1,
        }
        path = f"/api/jobs/{PACKET['job_id']}/application-packet"
        self.answers[path] = {**PACKET, "introduction": "Built again"}
        page.goto(f"{ORIGIN}/#applications?tab=finish")
        page.click("[data-packet=p1]")
        page.click("[data-action=rebuild-packet]")
        self.hold = {path}
        page.click("[data-action=rebuild-packet][data-sure]")
        self.wait_held(path)
        save = page.locator("[data-action=save-packet]")
        expect(save).to_be_disabled()
        self.release()
        expect(page.locator("#packetIntroduction")).to_have_value("Built again")
        expect(save).to_be_enabled()

    def test_back_without_saving_goes_where_the_person_wanted(self) -> None:
        page = self.page
        old = "2026-01-02T10:00:00+00:00"
        self.jobs = [job("b1", application_status="submitted", applied_at=old,
                         last_contact=old), job("c1")]
        page.goto(f"{ORIGIN}/#market")
        page.wait_for_function("() => !loading")
        page.evaluate("location.hash = '#jobs?job=b1&part=application'")
        page.fill("#detailNotes", "Forget me")
        page.go_back()
        page.click("[data-action=ask-drop]")
        page.wait_for_function("() => location.hash === '#market' && !closing")
        self.assertEqual(page.evaluate("state.view"), "market")
        expect(page.locator("#marketView")).to_be_visible()
        expect(page.locator("#detailsDialog")).not_to_be_visible()

    def test_applications_are_sorted_into_tabs_with_counts(self) -> None:
        page = self.page
        ago = lambda days: (  # noqa: E731
            datetime.now(timezone.utc) - timedelta(days=days, hours=1)
        ).isoformat()
        tracked = lambda name, status, days, **more: job(  # noqa: E731
            name, application_status=status, applied_at=ago(days),
            last_contact=ago(days), **more,
        )
        self.answers["/api/jobs"] = {"total": 7, "items": [
            tracked("late", "submitted", 24), tracked("fresh", "submitted", 2),
            tracked("planned-for-later", "submitted", 9, next_follow_up_at=ago(-3)),
            tracked("talking", "technical_interview", 1), tracked("won", "offer", 30),
            tracked("no", "rejected", 5), tracked("silent", "ghosted", 40),
            tracked("someday", "planned", 9),
        ]}
        self.answers["/api/unfinished"] = {
            "items": [job("saved"), job("ready", packet_id="p1")], "total": 2,
        }
        page.goto(f"{ORIGIN}/#applications")
        page.get_by_text("Applied 24 days ago, no reply").wait_for()
        page.wait_for_function("() => !loading")
        expect(page.locator("#tab-follow")).to_have_attribute("aria-selected", "true")
        expected = {
            "finish": ["saved", "ready", "someday"], "follow": ["late"],
            "waiting": ["fresh", "planned-for-later"], "interviews": ["talking", "won"],
            "closed": ["no", "silent"],
        }
        for tab, ids in expected.items():
            page.click(f"#tab-{tab}")
            rows = page.locator("#applicationsTable .row-title")
            self.assertEqual(
                rows.all_inner_texts(), [f"Role {name}" for name in ids], tab
            )
            self.assertEqual(
                page.locator(f"#tab-{tab} .n").inner_text(), str(len(ids)), tab
            )
            self.assertEqual(page.evaluate("location.hash"), f"#applications?tab={tab}")
            text = page.inner_text("#applicationsView")
            self.assertNotRegex(text, r"\w_\w|HTTP")
            for row in page.locator(".app-row").all():
                self.assertLessEqual(row.locator(".buttons > :not(details)").count(), 2)
        # Planned is not applied: nothing to follow up, but still to be sent.
        page.click("#tab-finish")
        planned = page.locator(".app-row", has_text="Role someday")
        self.assertIn("Planned, not sent yet", planned.inner_text())
        self.assertEqual(planned.locator("[data-action=inbox-applied]").count(), 1)
        self.assertEqual(planned.locator("[data-action=follow-up]").count(), 0)
        page.click("#tab-closed")
        page.keyboard.press("ArrowRight")
        page.get_by_text("Nothing to count yet").wait_for()
        self.assertEqual(page.evaluate("document.activeElement.id"), "tab-results")
        page.go_back()
        page.locator("#tab-closed[aria-selected=true]").wait_for()

        # Nothing to follow up: the first tab with something to do opens instead.
        self.answers["/api/jobs"] = {"total": 0, "items": []}
        page.goto("about:blank")
        page.goto(f"{ORIGIN}/#applications")
        page.locator("#tab-finish[aria-selected=true]").wait_for()

    def test_results_hide_percentages_of_few_applications(self) -> None:
        self.answers["/api/applications/funnel"] = {
            "applications": 12, "replies": 6, "screens": 3, "offers": 0,
            "by_source": [
                {"value": "ats:acme", "applications": 6, "replies": 4},
                {"value": "ats:other", "applications": 4, "replies": 1},
                {"value": "linkedin", "applications": 2, "replies": 1},
            ],
            "cohorts": [{"week": "2026-12-14", "applications": 9, "replies": 6}],
        }
        self.page.goto(f"{ORIGIN}/#applications?tab=results")
        rows = self.page.locator("#applicationsTable tbody tr")
        rows.first.wait_for()
        self.assertEqual(
            [row.split() for row in rows.all_inner_texts()][:2],
            [["Company", "career", "pages", "10", "5", "50%"], ["LinkedIn", "2", "1"]],
        )
        self.assertNotIn("%", rows.last.inner_text())

    def test_follow_up_text_is_copied_and_recorded(self) -> None:
        page = self.page
        old = "2026-01-02T10:00:00+00:00"
        self.jobs = [job("b1", application_status="submitted", applied_at=old,
                         last_contact=old)]
        self.answers["/api/jobs/b1/outreach"] = {
            "message": "Hi", "short_message": "Hi", "subject": "Hi", "contacts": [],
            "follow_up": "I applied for Role b1.",
        }
        page.goto(f"{ORIGIN}/#applications")
        page.locator(".app-row [data-action=follow-up]").first.click()
        self.assertEqual(page.input_value(".box textarea"), "I applied for Role b1.")
        self.assertFalse(page.locator("[data-action=sent]").is_visible())
        page.click("[data-action=copy-message]")
        self.answers["/api/jobs/b1"] = {}
        page.click("[data-action=sent]")
        page.locator("#messageText").get_by_text("Noted.").wait_for()
        self.assertEqual(self.sent("PATCH", "/api/jobs/b1"), {"contacted": True})

        page.locator("[data-action=ask-reply]").click()
        page.get_by_role("button", name="Rejected").click()
        page.locator("#messageText").get_by_text("Moved to").wait_for()
        self.assertEqual(
            self.sent("PATCH", "/api/jobs/b1"), {"application_status": "rejected"}
        )

    def test_a_reply_and_a_date_set_by_hand_are_told_truly(self) -> None:
        page = self.page
        now = datetime.now(timezone.utc)
        ago = lambda **time: (now - timedelta(**time)).isoformat()  # noqa: E731
        self.jobs = [
            job("wrote", application_status="submitted", applied_at=ago(hours=5),
                last_contact=ago(hours=1), last_reply_at=ago(hours=1)),
            job("old", application_status="submitted", applied_at=ago(days=20),
                last_contact=ago(days=20), next_follow_up_at=ago(days=12)),
            job("later", application_status="submitted", applied_at=ago(days=2),
                last_contact=ago(days=2), next_follow_up_at=ago(days=-30)),
        ]
        for item in self.jobs:
            self.answers[f"/api/jobs/{item['job_id']}"] = {}
        page.goto(f"{ORIGIN}/#applications?tab=waiting")
        row = page.locator(".app-row", has_text="Role wrote")
        self.assertIn("Applied today. They wrote today", row.inner_text())
        self.assertNotIn("no reply", row.inner_text())
        row.locator("[data-action=ask-reply]").click()
        page.get_by_role("button", name="They asked something").click()
        page.locator("#messageText").get_by_text("after 7 days").wait_for()
        self.assertEqual(self.sent("PATCH", "/api/jobs/wrote"), {"replied": True})

        page.evaluate("setStage('later', 'contacted')")
        date = page.evaluate(
            "new Date(Date.now() + 30 * day).toLocaleDateString([], { dateStyle:'medium' })"
        )
        page.locator("#messageText").get_by_text(date).wait_for()
        self.assertEqual(self.sent("PATCH", "/api/jobs/later"), {"contacted": True})
        page.evaluate("setStage('old', 'contacted')")
        page.locator("#messageText").get_by_text("after 7 days").wait_for()
        self.assertEqual(
            self.sent("PATCH", "/api/jobs/old"),
            {"contacted": True, "next_follow_up_at": None},
        )

    def test_only_long_silent_applications_are_closed_together(self) -> None:
        page = self.page
        ago = lambda days: (  # noqa: E731
            datetime.now(timezone.utc) - timedelta(days=days)
        ).isoformat()
        silent = lambda name, days, status="submitted", **more: job(  # noqa: E731
            name, application_status=status, applied_at=ago(days),
            last_contact=ago(days), **more,
        )
        self.jobs = [
            silent("x1", 50), silent("x2", 60), silent("x3", 70), silent("young", 40),
            silent("talking", 90, "recruiter_screen"), silent("planned", 90, "planned"),
            silent("dated", 42, next_follow_up_at=ago(41)),
            silent("answered", 80, last_reply_at=ago(80)),
        ]
        for name in ("x1", "x3"):
            self.answers[f"/api/jobs/{name}"] = {}
        page.route("**/api/jobs/x2", lambda route: route.fulfill(
            status=500, json={"error": "Database is busy"}
        ))
        changed = lambda: [  # noqa: E731
            (path, body) for method, path, _, body in self.requests if method == "PATCH"
        ]
        page.goto(f"{ORIGIN}/#applications?tab=follow")
        page.get_by_text("3 applications have had no answer for over 45 days").wait_for()
        page.click("[data-action=close-silent]")
        page.locator(".box").get_by_text("Close them as never answered?").wait_for()
        self.assertEqual(changed(), [])
        page.locator(".box [data-sure]").click()
        page.locator("#messageText").get_by_text("Moved 1 of 3. Database is busy").wait_for()
        ghosted = '{"application_status":"ghosted"}'
        self.assertEqual(changed(), [("/api/jobs/x1", ghosted)])

        page.unroute("**/api/jobs/x2")
        self.answers["/api/jobs/x2"] = {}
        page.click("[data-action=close-silent]")
        page.locator(".box:visible [data-sure]").click()
        page.locator("#messageText").get_by_text("Moved 3 to Closed.").wait_for()
        self.assertEqual(
            changed()[1:], [(f"/api/jobs/{name}", ghosted) for name in ("x1", "x2", "x3")]
        )

    def test_dates_do_not_move_when_an_application_is_saved(self) -> None:
        page = self.browser.new_page(timezone_id="Asia/Kolkata")
        self.addCleanup(page.close)
        page.set_default_timeout(15000)
        page.route("**/*", self.answer)
        self.jobs = [job(
            "b1", application_status="submitted", applied_at="2026-01-02T10:00:00+00:00",
            last_contact="2026-01-02T10:00:00+00:00",
            next_follow_up_at="2026-01-05T09:30", interview_at="2026-01-06T04:30:00+00:00",
        )]
        page.goto(f"{ORIGIN}/#jobs?job=b1&part=application")
        self.assertEqual(page.input_value("#detailFollowUp"), "2026-01-05T09:30")
        self.assertEqual(page.input_value("#detailInterview"), "2026-01-06T10:00")
        page.wait_for_function("() => fullJobs.get('b1')?.job")
        page.fill("#detailNotes", "Called")
        page.fill("#detailInterview", "2026-01-06T11:00")
        page.locator("#applicationForm button").click()
        page.locator("#messageText").get_by_text("Saved.").wait_for()
        self.assertEqual(self.sent("PATCH", "/api/jobs/b1"), {
            "notes": "Called", "interview_at": "2026-01-06T05:30:00.000Z",
        })

    def test_deleting_asks_in_the_page(self) -> None:
        page = self.page
        page.goto(f"{ORIGIN}/#automations")
        page.get_by_role("button", name="Delete rule: No pay").click()
        page.locator(".box [data-action=box-close]").click()
        self.assertEqual(page.locator(".box:visible").count(), 0)
        page.get_by_role("button", name="Delete rule: No pay").click()
        page.locator(".box [data-sure]").click()
        page.locator("#messageText").get_by_text("Rule deleted.").wait_for()
        deleted = [path for method, path, _, _ in self.requests if method == "DELETE"]
        self.assertEqual(deleted, ["/api/automations/r1"])

    def test_no_view_is_wider_than_the_screen(self) -> None:
        page = self.page
        long = "Backend-and-Platform/Infrastructure (Kubernetes, PostgreSQL) " * 3
        self.jobs = [
            {**item, "title": long, "city": "Thiruvananthapuram, Kerala, India",
             "application_status": "submitted", "applied_at": item["first_seen_at"],
             "last_contact": item["first_seen_at"]} for item in MANY[:3]
        ]
        self.answers["/api/market/skills"] = {"items": [{
            "term": "kafka", "label": "Kafka", "searchable": True, "postings": 4,
            "requirement_type": "required", "companies": 3, "posting_frequency": 0.5,
        }]}
        self.answers["/api/runs"] = [{
            "run_id": 1, "started_at": "2026-01-01T00:00:00+00:00", "status": "failed",
            "mode": "normal", "scraped_count": 1000, "matched_count": 20,
            "new_count": 3, "sent_count": 2, "error": "x" * 200,
        }]
        self.answers["/api/sources"] = [{
            "provider": "linkedin", "updated_at": "2026-01-01T00:00:00+00:00",
        }]
        addresses = [
            "inbox", "jobs", "jobs?job=a1", "add", "market", "automations",
            "automations?tab=edit", "documents", "documents?tab=files", "history",
            "history?tab=runs", "jobs?packet=p1", "applications?tab=results",
            "applications?tab=finish", "applications?tab=follow",
        ]
        for width in (1200, 1024, 390):
            page.set_viewport_size({"width": width, "height": 800})
            for address in addresses:
                page.goto(f"{ORIGIN}/#{address}")
                page.wait_for_function("() => !loading")
                wide = page.evaluate(
                    "[document.documentElement, $('main'), $('detailsDialog'),"
                    " $('detailsBody'), ...document.querySelectorAll('.panel')]"
                    ".filter(e => e.scrollWidth > e.clientWidth + 1).map(e => e.id)"
                )
                self.assertEqual(wide, [], f"{address} at {width}")

    def test_a_skill_in_demand_opens_its_jobs(self) -> None:
        self.answers["/api/market/skills"] = {"items": [
            {"term": "kafka", "label": "Kafka", "searchable": True,
             "requirement_type": "required", "posting_frequency": 0.5},
        ]}
        self.page.goto(f"{ORIGIN}/#market")
        self.page.get_by_role("link", name="Kafka").click()
        self.page.wait_for_selector(".jobs-table")
        self.assertEqual(self.page.evaluate("location.hash"), "#jobs?skill=kafka")

    def test_inbox_keeps_the_selected_job_and_its_scroll(self) -> None:
        page, self.jobs = self.page, MANY
        self.answers["/api/unfinished"] = {"items": [job("z1")], "total": 1}
        chosen = page.locator(".job-row[aria-current=true]")
        places = "['inboxList', 'jobPane'].map(id => $(id).scrollTop)"
        page.goto(f"{ORIGIN}/#inbox")
        page.click("#unfinishedCount")
        page.locator("#row-d3").click()
        page.locator("#jobText").get_by_text("Python and Kafka").first.wait_for()
        page.wait_for_function("() => !loading")
        page.evaluate("$('inboxList').scrollTop = 1500; $('jobPane').scrollTop = 220")
        self.assertEqual(page.evaluate("location.hash"), "#inbox?job=d3")

        page.reload()
        page.locator("#jobText").get_by_text("Python and Kafka").first.wait_for()
        page.wait_for_function("() => !loading && !place")
        self.assertEqual(chosen.get_attribute("data-id"), "d3")
        self.assertEqual(page.evaluate(places), [1500, 220])
        self.assertTrue(page.evaluate("$('unfinished').open"))
        self.assertFalse(page.evaluate("$('detailsDialog').open"))

        page.click("#side [data-view=market]")
        page.wait_for_selector("#marketCards .card")
        page.click("#side [data-view=inbox]")
        page.wait_for_function("() => !loading && !place")
        self.assertEqual(chosen.get_attribute("data-id"), "d3")
        self.assertEqual(page.evaluate(places), [1500, 220])

    def test_the_daily_pick_stands_above_the_other_jobs(self) -> None:
        page, self.jobs = self.page, MANY[:5]
        heads = page.locator(".list-head")

        def answer(*top: str) -> None:
            self.answers["/api/today"] = {
                "items": [{**j, "top": True} for j in MANY[:5] if j["job_id"] in top]
                + [j for j in MANY[:5] if j["job_id"] not in top],
                "total": 5, "top": 3,
            }

        answer("d1", "e1")
        page.goto(f"{ORIGIN}/#inbox")
        page.wait_for_function("() => !loading")
        self.assertEqual(
            heads.all_text_contents(), ["Daily top 3 · 2 left", "More matches"]
        )
        rows = "[...document.querySelectorAll('.job-row')].map(row => row.dataset.id)"
        self.assertEqual(page.evaluate(rows), ["d1", "e1", "a1", "b1", "c1"])
        # J goes from the pick on to the other jobs, in the order on screen.
        page.keyboard.press("j")
        page.keyboard.press("j")
        self.assertEqual(page.evaluate("state.selected"), "a1")

        page.evaluate("forgetJob('d1'); renderInbox()")
        self.assertEqual(
            heads.all_text_contents(), ["Daily top 3 · 1 left", "More matches"]
        )

        answer()
        page.evaluate("refresh(true)")
        self.assertEqual(
            heads.all_text_contents(), ["Daily top 3 decided. More matches"]
        )

        def asked_top() -> Any:
            return [q for _, path, q, _ in self.requests if path == "/api/today"][-1].get("top")

        self.assertEqual(asked_top(), ["1"])

        # A search shows its own results only.
        del self.answers["/api/today"]
        page.goto(f"{ORIGIN}/#inbox?q=kafka")
        page.wait_for_function(
            "() => !loading && (state.loaded.today || '').includes('q=kafka')"
        )
        self.assertEqual(heads.count(), 0)
        self.assertIsNone(asked_top())

    def test_a_job_that_is_gone_gives_way_to_the_next_one(self) -> None:
        page, self.jobs = self.page, MANY[:5]
        chosen = page.locator(".job-row[aria-current=true]")
        page.goto(f"{ORIGIN}/#inbox?job=c1")
        page.wait_for_function("() => !loading")
        self.assertEqual(chosen.get_attribute("data-id"), "c1")
        self.jobs = [j for j in MANY[:5] if j["job_id"] != "c1"]
        page.reload()
        page.wait_for_function("() => location.hash === '#inbox?job=d1'")
        self.assertEqual(chosen.get_attribute("data-id"), "d1")

        # Still undecided, but newer jobs pushed it off the list: it stays.
        self.answers["/api/today"] = {"items": MANY[:2], "total": 9}
        page.evaluate("refresh(true)")
        self.assertEqual(chosen.get_attribute("data-id"), "d1")
        self.assertEqual(page.locator(".job-row").count(), 3)
        # Only what the server said is kept for the next visit.
        self.assertEqual(page.evaluate("kept.get(todayPath()).items.length"), 2)

    def test_an_opened_posting_leaves_once_it_is_decided_elsewhere(self) -> None:
        page = self.page
        self.jobs = [job(name, job_url="https://jobs.test/x") for name in ("a1", "b1")]
        chosen = page.locator(".job-row[aria-current=true]")
        page.goto(f"{ORIGIN}/#inbox?job=b1")
        page.wait_for_function("() => !loading")
        page.evaluate("$('jobPane').addEventListener('click', e => e.preventDefault())")
        page.click("#openJob")
        self.answers["/api/today"] = {"items": self.jobs[:1], "total": 1}
        page.evaluate("refresh(true)")
        self.assertEqual(chosen.get_attribute("data-id"), "b1")
        self.jobs[1]["triage_status"] = "save"
        page.evaluate("refresh(true)")
        self.assertEqual(chosen.get_attribute("data-id"), "a1")
        self.assertEqual(page.locator(".job-row").count(), 1)

    def test_plain_address_opens_the_last_one(self) -> None:
        page = self.page
        page.goto(f"{ORIGIN}/#jobs?q=kafka&sort=score")
        page.wait_for_selector(".jobs-table")
        page.goto("about:blank")
        page.goto(ORIGIN)
        page.wait_for_selector(".jobs-table")
        self.assertEqual(page.evaluate("location.hash"), "#jobs?q=kafka&sort=score")

    def test_unknown_address_values_are_ignored(self) -> None:
        page, self.jobs = self.page, MANY
        page.goto(f"{ORIGIN}/#jobs?sort=evil&state=no&page=-2&tab=%3Cb%3E&job=")
        page.get_by_text("Page 1 of 3").wait_for()
        self.assertEqual(page.evaluate("location.hash"), "#jobs")
        page.goto(f"{ORIGIN}/#jobs?page=99")
        page.get_by_text("Page 3 of 3").wait_for()
        page.get_by_text("Role l5", exact=True).wait_for()
        self.assertEqual(page.evaluate("location.hash"), "#jobs?page=3")
        page.goto(f"{ORIGIN}/#nonsense?page=2")
        page.wait_for_selector(".job-row")
        self.assertEqual(page.evaluate("location.hash"), "#inbox")

    def test_kept_data_is_drawn_at_once_and_then_updated(self) -> None:
        page, self.jobs = self.page, MANY[:3]
        page.goto(f"{ORIGIN}/#inbox")
        page.wait_for_function("() => !loading")
        page.click("#side [data-view=jobs]")
        page.wait_for_selector(".jobs-table")
        self.assertNotIn(
            "Python and Kafka",
            page.evaluate("saveSession(), JSON.stringify(sessionStorage)"),
        )
        self.hold = {"/api/today"}
        self.jobs = [job("n1"), *MANY[:3]]
        for change in (lambda: page.click("#side [data-view=inbox]"), page.reload):
            change()
            self.wait_held("/api/today")
            self.assertEqual(page.locator(".job-row").count(), 3)
            self.assertEqual(page.inner_text("#resultCount"), "3 jobs")
            self.held.clear()
        page.evaluate("void refresh(true)")
        self.wait_held("/api/today")
        self.release()
        page.wait_for_selector("#row-n1")

    def test_a_damaged_memory_does_not_stop_the_page(self) -> None:
        page = self.page
        page.goto(ORIGIN)
        page.wait_for_selector(".job-row")
        page.add_init_script(
            "sessionStorage.setItem('jobRadarKept', '{broken');"
            "sessionStorage.setItem('jobRadarPlaces', 'null');"
        )
        page.reload()
        page.wait_for_selector(".job-row")

    def test_a_slow_request_does_not_block_the_rest(self) -> None:
        page = self.page
        self.hold = {
            "/health", "/api/unfinished", "/api/filter-options", "/api/profile",
            "/api/jobs/a1",
        }
        applied = "2026-01-02T00:00:00+00:00"
        self.jobs = [{**JOB, "application_status": "submitted", "applied_at": applied}]
        page.goto(ORIGIN)
        page.wait_for_selector(".job-row")
        page.locator("#jobPane h2").wait_for()
        self.assertEqual(page.get_attribute("#jobText", "aria-busy"), "true")
        self.assertEqual(page.inner_text("#pulse"), "")
        page.click("#side [data-view=applications]")
        page.wait_for_selector("#applicationsTable .rows")
        self.release()
        page.wait_for_function("() => !loading")

    def test_an_answer_for_a_view_or_search_that_was_left_never_draws(self) -> None:
        page = self.page
        stopped: list[str] = []
        page.on("requestfailed", lambda r: stopped.append(urlsplit(r.url).path))
        self.hold = {"/api/today"}
        page.goto(ORIGIN)
        self.wait_held("/api/today")
        page.click("#side [data-view=market]")
        page.wait_for_selector("#marketCards .card")
        self.assertIn("/api/today", stopped)
        self.release()
        page.wait_for_timeout(100)
        self.assertEqual(page.evaluate("[state.view, state.today]"), ["market", []])

        self.hold = {"/api/today"}
        page.goto(f"{ORIGIN}/#inbox?q=first")
        self.wait_held("/api/today")
        slow, self.held, self.hold = self.held, [], set()
        page.evaluate("applyFilters({ q:'cobol' })")
        page.get_by_text("No jobs match this search").wait_for()
        self.held = slow
        self.release()
        page.wait_for_timeout(100)
        self.assertEqual(page.locator(".job-row").count(), 0)

    def test_automatic_refresh_does_not_disturb(self) -> None:
        page = self.page
        unclear = {
            **IMPORT, "import_id": "i2", "status": "needs_details",
            "job_id": None, "fields": {}, "text": "Raw text",
        }
        self.answers["/api/job-imports"] = {"items": [unclear]}
        page.goto(f"{ORIGIN}/#add")
        page.click("#import-text-i2 summary")
        page.fill("#import-title-i2", "Go developer")
        page.evaluate("$('import-title-i2').setSelectionRange(2, 2)")
        self.answers["/api/job-imports"] = {"items": [IMPORT, unclear]}
        page.evaluate("refresh(true)")
        self.assertEqual(
            page.evaluate(
                "[document.activeElement.id, document.activeElement.value,"
                " document.activeElement.selectionStart, $('import-text-i2').open]"
            ),
            ["import-title-i2", "Go developer", 2, True],
        )
        # Once the field is left, the next refresh shows the news and keeps the text.
        page.focus("#importText")
        page.evaluate("refresh(true)")
        page.wait_for_selector("#import-correct-i1")
        self.assertEqual(page.input_value("#import-title-i2"), "Go developer")
        self.assertTrue(page.evaluate("$('import-text-i2').open"))

        self.jobs = [job("a1", application_status="submitted"), job("b1")]
        page.goto(f"{ORIGIN}/#jobs")
        page.wait_for_function("() => !loading")
        page.click("#jobs-sources")
        page.evaluate("$('jobsTable').querySelector('table').same = true")
        page.evaluate("refresh(true)")
        self.assertTrue(page.evaluate("$('jobsTable').querySelector('table').same"))
        self.answers["/api/filter-options"] = {"sources": [], "skills": []}
        page.evaluate("delete askedAt['/api/filter-options'], refresh(true)")
        self.assertEqual(page.locator("#filterFields details[open] input").count(), 1)
        page.keyboard.press("Escape")

        self.jobs = [job("c1"), *self.jobs]
        page.focus("[data-action=details][data-id=b1]")
        page.evaluate("refresh(true)")
        self.assertEqual(page.locator("#jobsTable tbody tr").count(), 3)
        self.assertEqual(
            page.evaluate("Object.values(document.activeElement.dataset)"),
            ["details", "b1"],
        )

    def test_an_edited_message_stays_and_a_decided_job_leaves_at_once(self) -> None:
        page, self.jobs = self.page, MANY[:3]
        self.answers["/api/jobs/a1/outreach"] = {
            "message": "Hi", "short_message": "Hi", "subject": "Hi", "contacts": [],
        }
        self.answers["/api/jobs/a1/submitted"] = {}
        page.goto(f"{ORIGIN}/#inbox?job=a1")
        page.wait_for_function("() => !loading")
        page.keyboard.press("m")
        page.fill(".box textarea", "Edited by me")
        page.focus("#row-b1")
        self.jobs = [{**MANY[0], "match_score": 20}, *MANY[1:3]]
        page.evaluate("refresh(true)")
        self.assertEqual(page.input_value(".box textarea"), "Edited by me")

        self.hold = {"/api/today"}
        page.keyboard.press("a")
        self.wait_held("/api/today")
        self.assertEqual(page.locator(".job-row").count(), 2)
        self.assertEqual(page.evaluate("location.hash"), "#inbox?job=b1")
        page.locator("#jobPane h2").get_by_text("Role b1").wait_for()
        page.reload()
        page.wait_for_selector(".job-row")
        self.assertEqual(page.locator(".job-row").count(), 2)

    def test_a_failed_refresh_keeps_the_old_data(self) -> None:
        page = self.page
        page.goto(ORIGIN)
        page.wait_for_function("() => !loading")
        page.route(
            "**/api/today*",
            lambda route: route.fulfill(status=500, json={"error": "Database is busy"}),
        )
        page.evaluate("refresh(true)")
        self.assertEqual(page.inner_text("#messageText"), "Database is busy")
        self.assertEqual(page.locator(".job-row").count(), 1)
        self.assertEqual(page.inner_text("#resultCount"), "1 job")

        page.evaluate("applyFilters({ min_fit:12 })")
        page.get_by_text("Could not load jobs").wait_for()
        page.goto("about:blank")
        page.goto(f"{ORIGIN}/#inbox?min_fit=14")
        page.get_by_text("This could not be loaded").wait_for()
        page.unroute("**/api/today*")
        page.locator("#inboxList [data-action=refresh]").click()
        page.wait_for_selector(".job-row")

    def test_first_load_shows_grey_rows_not_empty_boxes(self) -> None:
        page = self.page
        hosts = {
            "inbox": ["inboxList"], "jobs": ["jobsTable"],
            "applications": ["applicationsTable"],
            "automations": ["ruleList"], "add": ["importList"],
            "market": ["marketCards", "marketSkills"], "documents": ["documentsList"],
            "history": ["sourcesTable", "runsTable"],
        }
        self.hold = {
            "/api/today", "/api/jobs", "/api/automations",
            "/api/applications/funnel", "/api/job-imports", "/api/market/skills",
            "/api/documents", "/api/profile", "/api/runs", "/api/triggers",
            "/api/sources",
        }
        page.goto(ORIGIN)
        for view, ids in hosts.items():
            page.evaluate("view => setView(view)", view)
            for host in ids:
                self.assertEqual(page.locator(f"#{host} .wait").count(), 1, host)
                self.assertEqual(page.get_attribute(f"#{host}", "aria-busy"), "true")
            self.assertEqual(page.locator(f"#{view}View .empty").count(), 0)
        self.release()
        page.get_by_text("No source has been checked yet").wait_for()
        self.assertEqual(page.get_attribute("#runsTable", "aria-busy"), "false")

    def test_shared_answers_and_descriptions_are_asked_once(self) -> None:
        page, self.jobs = self.page, MANY[:3]
        self.jobs[2] = {**self.jobs[2], "has_description": False}
        page.goto(f"{ORIGIN}/#inbox")
        page.locator("#jobText").get_by_text("Python and Kafka").first.wait_for()
        for _ in range(100):
            if self.asked("/api/jobs/b1"):
                break
            page.wait_for_timeout(50)
        for view in ("jobs", "market", "inbox", "jobs", "inbox"):
            page.click(f"#side [data-view={view}]")
            page.wait_for_function("() => !loading")
        self.assertEqual(page.inner_text("#side [data-inbox-count]"), "3")
        page.locator("#row-b1").click()
        page.locator("#jobText").get_by_text("Python and Kafka").first.wait_for()
        page.locator("#row-c1").click()
        page.get_by_text("This source did not provide a description").wait_for()
        for path, times in {
            "/health": 1, "/api/filter-options": 1, "/api/inbox-count": 1,
            "/api/jobs/a1": 1, "/api/jobs/b1": 1, "/api/jobs/c1": 0,
        }.items():
            self.assertEqual(self.asked(path), times, path)

    def test_a_failed_shared_request_is_tried_again_at_once(self) -> None:
        page = self.page
        page.route(
            "**/api/inbox-count", lambda route: route.fulfill(status=500, json={}), times=1
        )
        page.goto(f"{ORIGIN}/#market")
        page.wait_for_function("() => !loading && !askedAt['/api/inbox-count']")
        page.evaluate("refresh(true)")
        expect(page.locator("#side [data-inbox-count]")).to_have_text("7")

    def test_a_late_description_leaves_other_views_alone(self) -> None:
        page, self.jobs = self.page, MANY
        page.goto(f"{ORIGIN}/#jobs")
        page.wait_for_function("() => !loading")
        page.evaluate("$('main').scrollTop = 300")
        self.hold = {"/api/jobs/a1", "/api/jobs"}
        page.click("#side [data-view=inbox]")
        self.wait_held("/api/jobs/a1")
        page.click("#side [data-view=jobs]")
        self.wait_held("/api/jobs")
        # Scrolled while the list is still being asked for.
        page.evaluate("$('main').scrollTop = 500")
        late = next(r for r in self.held if urlsplit(r.request.url).path == "/api/jobs/a1")
        self.held.remove(late)
        self.fulfill(late)
        page.wait_for_function("() => fullJobs.get('a1')?.job")
        page.wait_for_timeout(50)
        self.assertEqual(page.evaluate("$('main').scrollTop"), 500)
        self.release()

    def test_phone_opens_the_job_in_the_address_and_goes_back_to_the_list(self) -> None:
        page, self.jobs = self.page, MANY[:5]
        page.set_viewport_size({"width": 390, "height": 800})
        page.goto(f"{ORIGIN}/#inbox")
        page.locator("#row-b1").click()
        page.reload()
        page.locator("#jobPane h2").get_by_text("Role b1").wait_for()
        page.locator("#jobPane .back").click()
        page.locator("#row-b1").wait_for()
        self.assertEqual(page.evaluate("location.hash"), "#inbox")
        page.goto("about:blank")
        page.goto(f"{ORIGIN}/#inbox?job=c1")
        page.locator("#jobPane .back").click()
        page.locator("#row-c1").wait_for()
        self.assertEqual(page.evaluate("location.hash"), "#inbox")

    def test_filters_live_in_the_address_and_become_a_rule(self) -> None:
        page = self.page
        page.goto(f"{ORIGIN}/#inbox?source=ats&min_fit=12&days=7&work=nonsense")
        page.wait_for_selector(".job-row")
        self.assertEqual(page.locator("#filterChips button").count(), 2)
        sent = next(q for _, path, q, _ in self.requests if path == "/api/today")
        self.assertEqual((sent["source"], sent["min_fit"]), (["ats"], ["12"]))
        self.assertEqual(sent["days"], ["7"])

        page.keyboard.press("/")
        page.keyboard.type("cobol")
        page.get_by_text("No jobs match this search").wait_for()
        self.assertIn("q=cobol", page.evaluate("location.hash"))
        page.go_back()
        page.wait_for_selector(".job-row")
        self.assertEqual(page.input_value("#search"), "")

        page.click("#automateButton")
        page.get_by_text("1 current job matches").wait_for()
        page.check("#ruleActions input[value=hide]")
        page.click("#ruleSubmit")
        page.get_by_text("Rule is on.").first.wait_for(state="attached")
        rule = json.loads(next(
            body for method, path, _, body in self.requests
            if (method, path) == ("POST", "/api/automations")
        ))
        self.assertEqual(rule["filters"], {"sources": ["ats"], "min_fit": 12})
        self.assertEqual(rule["actions"], ["hide"])

    def test_job_text_is_shown_as_text_and_owner_jobs_keep_their_warning(self) -> None:
        self.page.goto(ORIGIN)
        pane = self.page.locator("#jobPane")
        pane.get_by_text("requires 8 years").wait_for()
        pane.get_by_text("Missing:").wait_for()
        self.assertEqual(pane.locator(".chip.good").all_inner_texts(), ["Python"])
        self.assertEqual(pane.locator(".chip.gap").all_inner_texts(), ["Kafka"])
        pane.get_by_text("₹18,00,000 – ₹25,00,000").wait_for()
        self.assertEqual(pane.locator("h2").inner_text(), JOB["title"])
        self.assertEqual(self.page.locator("img").count(), 0)
        self.assertIn("Added by you", pane.inner_text())
        self.assertEqual(pane.locator("#openJob").count(), 0)

    def test_editing_a_rule_keeps_conditions_the_form_cannot_show(self) -> None:
        self.page.goto(f"{ORIGIN}/#automations")
        self.page.get_by_role("button", name="Edit rule: No pay").click()
        self.page.fill("#ruleName", "Renamed")
        self.page.click("#ruleSubmit")
        self.page.get_by_text("Rule saved.").first.wait_for(state="attached")
        body = json.loads(next(b for m, _, _, b in self.requests if m == "PATCH"))
        self.assertEqual(body["filters"], {"work": "remote", "has_salary": False})

    def test_text_typed_while_a_post_is_sent_is_kept(self) -> None:
        self.page.goto(f"{ORIGIN}/#add")
        self.page.get_by_text("1 item").wait_for()
        held: list[Route] = []
        self.page.route("**/api/job-imports", lambda route: held.append(route))
        self.page.fill("#importText", "First post")
        self.page.click("#addButton")
        self.page.wait_for_timeout(200)
        self.page.fill("#importText", "Second post")
        self.page.unroute("**/api/job-imports")
        self.answer(held[0])
        self.page.wait_for_function("() => !document.querySelector('#addButton').disabled")
        self.assertEqual(self.page.input_value("#importText"), "Second post")


if __name__ == "__main__":
    unittest.main()
