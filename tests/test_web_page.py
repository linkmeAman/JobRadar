"""Checks the dashboard page in a real browser; skipped where none is installed."""

from __future__ import annotations

import json
import unittest
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import Error, Route, sync_playwright

from job_radar.web import server

ORIGIN = "http://page.test"
JOB = {
    "job_id": "a1", "title": "Backend <img src=x onerror=boom()>",
    "company": "Example Labs", "site": "manual", "city": "Pune",
    "is_remote": False, "match_score": 12, "match_reasons": "python",
    "description": "Python and Kafka", "job_url": "javascript:boom()",
    "first_seen_at": "2026-01-01T00:00:00+00:00", "skills": ["Python", "Kafka"],
    "min_amount": 1800000, "max_amount": 2500000, "currency": "INR",
}
IMPORT = {
    "import_id": "i1", "original_name": "post.png", "origin": "web",
    "status": "added", "fields": {"title": JOB["title"]}, "job_id": "a1",
    "match_score": 12, "warning": "requires 8 years", "prepared": False,
}
ANSWERS = {
    "/health": {"last_completed_at": None},
    "/api/unfinished": {"items": [], "total": 0},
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
    def setUp(self) -> None:
        playwright = sync_playwright().start()
        self.addCleanup(playwright.stop)
        try:
            browser = playwright.chromium.launch()
        except Error:
            self.skipTest("Chromium is not installed")
        self.addCleanup(browser.close)
        self.requests: list[tuple[str, str, dict, str | None]] = []
        self.page = browser.new_page(viewport={"width": 1280, "height": 900})
        self.page.set_default_timeout(5000)
        self.page.route("**/*", self.answer)

    def answer(self, route: Route) -> None:
        request, url = route.request, urlsplit(route.request.url)
        if url.path == "/":
            page = (server.STATIC_DIR / "index.html").read_text(encoding="utf-8")
            route.fulfill(content_type="text/html", body=page)
            return
        query = parse_qs(url.query)
        self.requests.append((request.method, url.path, query, request.post_data))
        body = ANSWERS.get(url.path)
        if url.path == "/api/today":
            items = [] if query.get("q") == ["cobol"] else [JOB]
            body = {"items": items, "limit": 50, "total": len(items)}
        route.fulfill(
            status=200 if body is not None else 404,
            content_type="application/json",
            body=json.dumps(body if body is not None else {"error": "not found"}),
        )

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
