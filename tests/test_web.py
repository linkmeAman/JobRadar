"""Tests for the framework-free local web state layer."""

from __future__ import annotations

import http.client
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pandas as pd
from fpdf import FPDF

import job_radar
from job_radar import (
    application_packets,
    dedupe,
    document_library,
    market,
    resume_profile,
    storage,
)
from job_radar.web import server


class ImmediateExecutor:
    def submit(self, function, *args, **kwargs):
        function(*args, **kwargs)


def offline_get(path, headers=None):
    return offline_request(path, headers)


def offline_request(path, headers=None, *, method="GET", body=b""):
    request = f"{method} {path} HTTP/1.1\r\n"
    fields = {"Host": "localhost", "Content-Length": str(len(body)), **(headers or {})}
    request += "".join(f"{key}: {value}\r\n" for key, value in fields.items())
    connection = Mock()
    connection.makefile.return_value = io.BytesIO(
        (request + "\r\n").encode() + body
    )
    output = io.BytesIO()
    connection.sendall.side_effect = output.write
    server.RequestHandler(
        connection, ("127.0.0.1", 0), SimpleNamespace(allowed_hosts={"localhost"})
    )
    connection.makefile.return_value = io.BytesIO(output.getvalue())
    response = http.client.HTTPResponse(connection)
    response.begin()
    return response


class WebStateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.original_database_path = dedupe.DATABASE_PATH
        self.original_documents_dir = document_library.DOCUMENTS_DIR
        self.original_ui_token = os.environ.pop("JOB_RADAR_UI_TOKEN", None)
        dedupe.DATABASE_PATH = Path(self.temporary_directory.name) / "jobs.db"
        document_library.DOCUMENTS_DIR = (
            Path(self.temporary_directory.name) / "documents"
        )
        dedupe.filter_new(
            pd.DataFrame(
                [
                    {
                        "title": "Backend Engineer",
                        "company": "Acme",
                        "site": "google",
                        "job_url": "https://example.test/1",
                        "match_score": 10,
                        "match_reasons": "backend, python",
                        "opportunity_score": 74,
                        "opportunity_reasons": "fit 43/65, direct board +7",
                        "description": "Build Python services and reliable APIs.",
                    }
                ]
            )
        )

    def tearDown(self) -> None:
        dedupe.DATABASE_PATH = self.original_database_path
        document_library.DOCUMENTS_DIR = self.original_documents_dir
        if self.original_ui_token is not None:
            os.environ["JOB_RADAR_UI_TOKEN"] = self.original_ui_token
        else:
            os.environ.pop("JOB_RADAR_UI_TOKEN", None)
        self.temporary_directory.cleanup()

    def test_summary_and_active_filter_share_sqlite_state(self) -> None:
        job = server.jobs()[0]
        self.assertEqual(server.summary()["pending"], 1)
        self.assertTrue(job["is_active"])

        dedupe.set_active(job["job_id"], False)

        self.assertEqual(server.summary()["active"], 0)
        self.assertEqual(server.summary()["pending"], 0)
        self.assertEqual(server.jobs(status="inactive")[0]["status"], "inactive")

    def test_auto_apply_routes_and_audit_omit_answer_values(self) -> None:
        core = Mock()
        overview = {"on": False, "problems": [], "runs": [], "questions": []}
        core.overview.return_value = overview
        core.flow.return_value = {"days": 3, "steps": []}
        config = {"auto_apply": {"minimum_priority": 50}}
        with (
            patch.object(job_radar, "auto_apply", core, create=True),
            patch.object(server.main, "load_config", return_value=config),
        ):
            response = offline_get("/api/auto-apply")
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertEqual(
                json.load(response), overview | {"flow": {"days": 3, "steps": []}}
            )
            core.overview.assert_called_once_with(config)
            for on in (True, False):
                response = offline_request(
                    "/api/auto-apply", method="POST",
                    body=json.dumps({"on": on}).encode(),
                )
                self.assertEqual(response.status, 200)
                self.assertEqual(json.load(response), {"ok": True})
                core.turn.assert_called_with(config, on)
            for value in ("asha@example.com", ["One", "Two"], False):
                response = offline_request(
                    "/api/auto-apply/answers", method="POST",
                    body=json.dumps({"question_id": "q1", "value": value}).encode(),
                )
                self.assertEqual(response.status, 200)
                response.read()
                core.save_answer.assert_called_with(config, "q1", value)
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            rows = connection.execute(
                "SELECT action, details FROM audit_log ORDER BY rowid"
            ).fetchall()
        self.assertEqual(rows, [
            ("auto_apply_turned", '{"on": true}'),
            ("auto_apply_turned", '{"on": false}'),
            *[("auto_apply_answer_saved", '{"question_id": "q1"}')] * 3,
        ])

    def test_a_saved_answer_is_not_called_failed_when_its_log_is_locked(self) -> None:
        core = Mock()
        body = json.dumps({"question_id": "q1", "value": "yes"}).encode()
        with (
            patch.object(job_radar, "auto_apply", core, create=True),
            patch.object(server.main, "load_config", return_value={}),
            patch.object(server, "_audit",
                         side_effect=sqlite3.OperationalError("database is locked")),
            self.assertLogs(level="WARNING"),
        ):
            response = offline_request(
                "/api/auto-apply/answers", method="POST", body=body
            )
        self.assertEqual(response.status, 200)
        core.save_answer.assert_called_once()

    def test_auto_apply_rejects_bad_bodies_and_core_value_errors(self) -> None:
        core = Mock()
        with (
            patch.object(job_radar, "auto_apply", core, create=True),
            patch.object(server.main, "load_config", return_value={}),
            patch.object(server, "_audit") as audit,
        ):
            invalid = [
                ("/api/auto-apply", body) for body in
                ({}, {"on": 1}, {"on": "true"}, {"on": True, "extra": 1})
            ] + [
                ("/api/auto-apply/answers", body) for body in
                ({}, {"question_id": "q1"}, {"question_id": 1, "value": "yes"},
                 {"question_id": "", "value": "yes"},
                 {"question_id": "q1", "value": None},
                 {"question_id": "q1", "value": 1},
                 {"question_id": "q1", "value": [True]},
                 {"question_id": "q1", "value": {}, "extra": 1})
            ]
            for path, body in invalid:
                with self.subTest(path=path, body=body):
                    response = offline_request(
                        path, method="POST", body=json.dumps(body).encode()
                    )
                    self.assertEqual(response.status, 400)
                    self.assertIn("error", json.load(response))
            core.assert_not_called()
            core.turn.assert_not_called()
            core.save_answer.assert_not_called()
            for path, payload, function in (
                ("/api/auto-apply", {"on": True}, core.turn),
                ("/api/auto-apply/answers",
                 {"question_id": "unknown", "value": "yes"}, core.save_answer),
                ("/api/auto-apply", None, core.overview),
            ):
                function.side_effect = ValueError("Missing required details")
                response = offline_request(
                    path, method="GET" if payload is None else "POST",
                    body=b"" if payload is None else json.dumps(payload).encode(),
                )
                self.assertEqual(response.status, 400)
                self.assertEqual(json.load(response), {
                    "error": "Missing required details",
                })
            audit.assert_not_called()

    def test_auto_apply_guards_and_body_limit_run_before_core(self) -> None:
        core = Mock()
        with (
            patch.object(job_radar, "auto_apply", core, create=True),
            patch.object(server.main, "load_config") as load_config,
            patch.object(server, "_audit") as audit,
            patch.dict(os.environ, {"JOB_RADAR_UI_TOKEN": "example-token"}),
        ):
            auth = {"Authorization": "Bearer example-token"}
            for path, method, body in (
                ("/api/auto-apply", "GET", b""),
                ("/api/auto-apply", "POST", b'{"on":true}'),
                ("/api/auto-apply/answers", "POST",
                 b'{"question_id":"q1","value":"Asha Example"}'),
            ):
                cases = [({}, 401), ({**auth, "Host": "evil.test"}, 403)]
                if method == "POST":
                    cases += [({**auth, "Origin": "https://evil.test"}, 403),
                              ({**auth, "Content-Length": "10001"}, 400)]
                for headers, expected in cases:
                    response = offline_request(
                        path, headers, method=method, body=body
                    )
                    self.assertEqual(response.status, expected)
                    response.read()
            load_config.assert_not_called()
            self.assertEqual(core.mock_calls, [])
            audit.assert_not_called()

    def test_trigger_history_records_successful_ui_run(self) -> None:
        with patch(
            "job_radar.web.server.main.run",
            return_value={"run_id": 77},
        ):
            trigger_id = server.queue_trigger(ImmediateExecutor())

        history = server.trigger_history()
        self.assertEqual(trigger_id, history[0]["trigger_id"])
        self.assertEqual(history[0]["status"], "completed")
        self.assertEqual(history[0]["run_id"], 77)

    def test_outreach_draft_endpoint(self) -> None:
        job = {
            "title": "Backend Engineer",
            "company": "Acme",
            "site": "google",
            "job_url": "https://example.test/1",
            "description": "Python experience is required for this backend role. " * 3,
            "match_score": 9,
            "matched": True,
        }
        market.persist_evaluated(pd.DataFrame([job]), 1)
        cache = Path(self.temporary_directory.name) / "profile.json"
        cache.write_text(
            json.dumps(
                {"version": resume_profile.PROFILE_VERSION, "skills": ["python"]}
            ),
            encoding="utf-8",
        )
        try:
            web_server = server.JobRadarServer(("127.0.0.1", 0))
        except PermissionError:
            self.skipTest("local TCP sockets are unavailable in this sandbox")
        thread = Thread(target=web_server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{web_server.server_address[1]}/api/jobs"
        job_id = dedupe.job_id_for(pd.Series(job))
        try:
            with patch.object(
                server.main,
                "load_config",
                return_value={"resume": {"cache_path": str(cache)}},
            ):
                with urlopen(f"{base_url}/{job_id}/outreach") as response:
                    self.assertIn("Python", json.load(response)["message"])
                with self.assertRaises(HTTPError) as unknown:
                    urlopen(f"{base_url}/ffffffff/outreach")
            self.assertEqual(unknown.exception.code, 400)
            unknown.exception.close()
        finally:
            web_server.shutdown()
            web_server.server_close()
            thread.join(timeout=2)

    def test_http_report_and_active_toggle_endpoints(self) -> None:
        try:
            web_server = server.JobRadarServer(("127.0.0.1", 0))
        except PermissionError:
            self.skipTest("local TCP sockets are unavailable in this sandbox")
        thread = Thread(target=web_server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{web_server.server_address[1]}"
        try:
            with urlopen(f"{base_url}/api/summary") as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["Content-Type"].split(";")[0], "application/json")
            job_id = server.jobs()[0]["job_id"]
            request = Request(
                f"{base_url}/api/jobs/{job_id}",
                data=b'{"active": false}',
                method="PATCH",
                headers={"Content-Type": "application/json"},
            )
            with urlopen(request) as response:
                self.assertEqual(response.status, 200)
            request = Request(
                f"{base_url}/api/jobs/{job_id}",
                data=b'{"application_status": "applied"}',
                method="PATCH",
                headers={"Content-Type": "application/json"},
            )
            with urlopen(request) as response:
                self.assertEqual(response.status, 200)
            request = Request(
                f"{base_url}/api/jobs/{job_id}",
                data=b'{"application_status": "screening"}',
                method="PATCH",
                headers={"Content-Type": "application/json"},
            )
            with urlopen(request) as response:
                self.assertEqual(response.status, 200)
            request = Request(
                f"{base_url}/api/jobs/{job_id}",
                data=b'{"contacted": true}',
                method="PATCH",
                headers={"Content-Type": "application/json"},
            )
            with urlopen(request) as response:
                self.assertEqual(response.status, 200)
            updated = server.jobs()[0]
            self.assertEqual(updated["application_status"], "recruiter_screen")
            self.assertIsNotNone(updated["last_contact"])
            self.assertIsNone(updated["last_reply_at"])
            request = Request(
                f"{base_url}/api/jobs/{job_id}",
                data=b'{"replied": true}',
                method="PATCH",
                headers={"Content-Type": "application/json"},
            )
            with urlopen(request) as response:
                self.assertEqual(response.status, 200)
            updated = server.jobs()[0]
            self.assertEqual(updated["last_reply_at"], updated["last_contact"])
            with urlopen(f"{base_url}/") as response:
                self.assertIn(b"Check for new jobs", response.read())
        finally:
            web_server.shutdown()
            web_server.server_close()
            thread.join(timeout=2)

    def test_unfinished_lists_undone_decisions_until_applied(self) -> None:
        rows = market.add_action_scores(pd.DataFrame([
            {
                "title": f"Backend Engineer {number}", "company": f"Firm {number}",
                "site": "ats:lever", "job_url": f"https://example.test/u/{number}",
                "description": "Required Python and PostgreSQL. " * 5,
                "country_eligible": True, "matched": True, "match_score": 12,
            }
            for number in range(7)
        ]))
        dedupe.filter_new(rows)
        market.persist_evaluated(rows, 1)
        ids = [dedupe.job_id_for(row) for _, row in rows.iterrows()]
        saved, prepared, draft_only, rejected, removed, _untouched, oldest = ids
        market.set_triage(oldest, "network_first")
        market.set_triage(saved, "save")
        market.set_triage(prepared, "apply")
        resume = Path(self.temporary_directory.name) / "resume.md"
        resume.write_text("Python", encoding="utf-8")
        with (
            patch.object(application_packets, "_resume_text", return_value="Python"),
            patch.object(
                resume_profile, "application_resume_path", return_value=resume
            ),
        ):
            for job_id in (prepared, draft_only, rejected):
                application_packets.create_packet(job_id, str(resume))
        market.set_triage(rejected, "reject", reason="stack")
        market.set_triage(removed, "save")
        dedupe.set_active(removed, False)

        try:
            web_server = server.JobRadarServer(("127.0.0.1", 0))
        except PermissionError:
            self.skipTest("local TCP sockets are unavailable in this sandbox")
        thread = Thread(target=web_server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://{web_server.server_address[0]}:{web_server.server_address[1]}"

        def listed(query: str = "") -> dict:
            with urlopen(f"{base_url}/api/unfinished{query}") as response:
                return json.loads(response.read())

        try:
            self.assertEqual(len(listed("?limit=500")["items"]), 4)
            page = listed()
            self.assertEqual(page["total"], 4)
            self.assertEqual(
                [item["job_id"] for item in page["items"]],
                [draft_only, prepared, saved],
            )
            self.assertTrue(page["items"][1]["packet_id"])
            self.assertIsNone(page["items"][2]["packet_id"])

            request = Request(
                f"{base_url}/api/jobs/{prepared}/submitted",
                data=b'{"channel": "cold"}',
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            with urlopen(request) as response:
                self.assertEqual(response.status, 201)
            page = listed()
            self.assertEqual(page["total"], 3)
            self.assertEqual(
                [item["job_id"] for item in page["items"]],
                [draft_only, saved, oldest],
            )

            os.environ["JOB_RADAR_UI_TOKEN"] = "secret"
            with self.assertRaises(HTTPError) as context:
                listed()
            self.assertEqual(context.exception.code, 401)
        finally:
            web_server.shutdown()
            web_server.server_close()
            thread.join(timeout=2)

    def test_unfinished_keeps_approved_packets_until_manually_submitted(self) -> None:
        frame = pd.DataFrame([{
            "title": "Platform Engineer", "company": "Example Labs",
            "site": "manual", "job_url": "https://example.test/approved",
            "description": "Build services.",
        }])
        dedupe.filter_new(frame)
        market.persist_evaluated(frame, 1)
        job_id = dedupe.job_id_for(frame.iloc[0])
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute(
                """INSERT INTO application_packets
                   (packet_id,job_id,status,extractor_version,created_at,updated_at)
                   VALUES ('approved-packet',?,'approved',1,CURRENT_TIMESTAMP,
                           CURRENT_TIMESTAMP)""", (job_id,),
            )
        page = json.load(offline_get("/api/unfinished"))
        self.assertEqual(page["total"], 1)
        self.assertEqual(page["items"][0]["packet_id"], "approved-packet")
        self.assertEqual(page["items"][0]["job_url"], frame.iloc[0]["job_url"])
        application_packets.mark_manually_submitted(job_id)
        self.assertEqual(json.load(offline_get("/api/unfinished"))["total"], 0)

    def test_static_ui_exposes_preparation_controls(self) -> None:
        html = (server.STATIC_DIR / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("window.prompt(", html)
        self.assertNotIn("window.confirm(", html)
        self.assertIn("Prepare application", html)
        self.assertIn('>Approve</button>', html)
        self.assertIn("Approve, open the posting, send it yourself", html)
        self.assertIn("Job description", html)
        self.assertIn("What Job Radar reads from your CV", html)
        self.assertIn('id="useAsCv" type="checkbox" checked', html)
        for view in (
            "inbox", "jobs", "applications", "automations",
            "add", "market", "documents", "history",
        ):
            self.assertIn(f'data-view="{view}"', html)
            self.assertIn(f'id="{view}View"', html)
        for endpoint in (
            "/api/filter-options", "/api/automations/preview", "/api/job-imports",
        ):
            self.assertIn(endpoint, html)
        self.assertIn("Auto-apply", html)
        self.assertIn("/api/auto-apply", html)

    def test_static_ui_loads_nothing_from_outside(self) -> None:
        html = (server.STATIC_DIR / "index.html").read_text(encoding="utf-8")
        self.assertNotRegex(html, r'<(?:link|img|iframe|script)\b[^>]*(?:src|href)=')
        self.assertNotRegex(html, r'@import|url\((?!"data:)')

    def test_written_suggestion_prefills_an_editable_draft_without_saving(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is unavailable for the offline editor check")
        html = (server.STATIC_DIR / "index.html").read_text(encoding="utf-8")
        escape = re.search(r"^    const esc = .*;$", html, re.MULTILINE).group()
        start = html.index("    function autoQuestionHtml(")
        end = html.index("    function flowHtml(", start)
        question = {
            "question_id": "example-written", "label": "Describe a project",
            "kind": "textarea", "jobs": 1,
            "suggestion": {
                "type": "Your written answer", "value": "Example <project> & answer.",
            },
        }
        script = (
            escape + "\nconst autoDrafts = new Map(), autoSaving = new Set();\n"
            + html[start:end] + "\nconst question = " + json.dumps(question) + ";\n"
            + "const first = autoQuestionHtml(question);\n"
            + "autoDrafts.set(question.question_id, 'Edited example answer.');\n"
            + "const edited = autoQuestionHtml(question);\n"
            + "autoDrafts.set(question.question_id, '');\n"
            + "console.log(JSON.stringify([first, edited, autoQuestionHtml(question),"
            + "autoQuestionHtml({...question, question_id: 'other', kind: 'text'})]));"
        )
        result = subprocess.run(
            [node, "--input-type=commonjs"], input=script, text=True,
            capture_output=True, check=True, timeout=10,
        )
        first, edited, cleared, other = json.loads(result.stdout)
        self.assertIn("Example &lt;project&gt; &amp; answer.</textarea>", first)
        self.assertIn("Edited example answer.</textarea>", edited)
        self.assertIn('required></textarea>', cleared)
        self.assertIn('value="" required>', other)
        self.assertIn("Yes, use this", first)
        self.assertIn('type="submit">Save</button>', first)
        self.assertIn('name="answer"', first)

    def test_static_etag_and_new_read_routes(self) -> None:
        response = offline_get("/")
        self.assertEqual(response.status, 200)
        self.assertTrue(response.read())
        self.assertEqual(response.headers["Cache-Control"], "no-cache")
        etag = response.headers["ETag"]
        security = {name: response.headers[name] for name in (
            "Content-Security-Policy", "X-Content-Type-Options",
        )}
        for validator in (etag, f'"other", W/{etag}', "*"):
            response = offline_get("/", {"If-None-Match": validator})
            self.assertEqual(response.status, 304)
            self.assertEqual(response.read(), b"")
            self.assertEqual(response.headers["ETag"], etag)
            self.assertEqual(response.headers["Cache-Control"], "no-cache")
            for name, value in security.items():
                self.assertEqual(response.headers[name], value)
        with patch.object(Path, "read_bytes", return_value=b"changed page"):
            response = offline_get("/", {"If-None-Match": etag})
            self.assertEqual(response.status, 200)
            self.assertNotEqual(response.headers["ETag"], etag)
            self.assertEqual(response.read(), b"changed page")
        job_id = server.jobs()[0]["job_id"]
        for path, expected in ((f"/api/jobs/{job_id}", 200),
                               ("/api/jobs/unknown", 404),
                               ("/api/inbox-count", 200)):
            response = offline_get(path)
            self.assertEqual(response.status, expected)
            content = json.loads(response.read())
            if expected == 404:
                self.assertEqual(set(content), {"error"})
            with patch.dict(os.environ, {"JOB_RADAR_UI_TOKEN": "example-token"}):
                response = offline_get(path)
                self.assertEqual(response.status, 401)
                response.read()

    def test_jobs_include_stored_description_for_the_dashboard(self) -> None:
        job = server.jobs()[0]

        self.assertEqual(
            job["description"], "Build Python services and reliable APIs."
        )

    def test_jobs_page_supports_server_side_search_and_pagination(self) -> None:
        page = server.jobs_page(query="backend", limit=1, offset=0)
        self.assertEqual(page["total"], 1)
        self.assertEqual(page["limit"], 1)
        self.assertEqual(len(page["items"]), 1)

        empty = server.jobs_page(query="frontend", limit=1, offset=0)
        self.assertEqual(empty["total"], 0)
        self.assertEqual(empty["items"], [])

    def test_lists_and_details_show_the_score_judged_last(self) -> None:
        job_id = server.jobs()[0]["job_id"]
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute(
                "UPDATE seen_jobs SET notification_payload=json_set("
                "notification_payload,'$.match_score',3,'$.is_remote',json('false'))"
            )
            connection.execute(
                "INSERT INTO market_jobs(job_id,title,company,normalized_company,site,"
                "first_seen_at,last_seen_at,match_score,is_remote,required_experience,"
                "extractor_version) "
                "SELECT job_id,title,company,'example',site,first_seen_at,first_seen_at,"
                "14,1,3,'test' FROM seen_jobs WHERE job_id=?", (job_id,),
            )
        for job in (server.jobs_page()["items"][0], server.job_detail(job_id)):
            self.assertEqual(job["match_score"], 14)
            self.assertIs(job["is_remote"], True)
            self.assertEqual(job["required_experience"], 3)

    def test_list_and_detail_contract(self) -> None:
        job_id = server.jobs()[0]["job_id"]
        item = server.jobs_page()["items"][0]
        self.assertNotIn("description", item)
        self.assertIs(item["has_description"], True)
        detail = server.job_detail(job_id)
        self.assertEqual(detail["description"], "Build Python services and reliable APIs.")
        self.assertTrue(set(item) <= set(detail))
        self.assertEqual(detail["skills"], [])
        self.assertIsNone(detail["packet_id"])
        self.assertIsNone(server.job_detail("unknown"))
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute(
                "UPDATE seen_jobs SET description=NULL, notification_payload=?",
                (json.dumps({"description": "Legacy description"}),),
            )
        self.assertIs(server.jobs_page()["items"][0]["has_description"], True)
        self.assertEqual(server.job_detail(job_id)["description"], "Legacy description")
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute(
                "UPDATE seen_jobs SET description=?, notification_payload='{}'",
                (" \t\r\n",),
            )
        self.assertIs(server.jobs_page()["items"][0]["has_description"], False)

    def test_filter_options_cache_expires_within_sixty_seconds(self) -> None:
        market.persist_evaluated(pd.DataFrame([{
            "title": "Python Backend Engineer", "company": "Cedar Example",
            "site": "cache-source", "job_url": "https://example.test/cache",
            "description": "Required: Python. " * 10, "matched": True,
            "country_eligible": True,
        }]), 1)
        with patch("job_radar.market.time.monotonic", return_value=100):
            initial = market.filter_options()
        self.assertEqual(initial["sources"][0]["value"], "cache-source")
        other = Path(self.temporary_directory.name) / "other.db"
        connection = storage.connect(other)
        connection.close()
        with patch.object(dedupe, "DATABASE_PATH", other), patch(
            "job_radar.market.time.monotonic", return_value=100
        ):
            self.assertEqual(market.filter_options(), {"sources": [], "skills": []})
        with patch("job_radar.market.time.monotonic", return_value=100):
            initial = market.filter_options()
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute("DELETE FROM job_requirements")
            connection.execute("DELETE FROM market_jobs")
        with patch("job_radar.market.time.monotonic", return_value=159):
            self.assertEqual(market.filter_options(), initial)
        with patch("job_radar.market.time.monotonic", return_value=160):
            self.assertEqual(market.filter_options(), {"sources": [], "skills": []})

    def test_market_skills_combine_requirement_types(self) -> None:
        jobs = []
        for index, description in enumerate((
            "Required: Python. Preferred: Kubernetes. Built with Kafka. ",
            "Preferred: Python. Kubernetes powers services. Built with Kafka. ",
            "Python powers services. Kubernetes powers services. Built with Kafka. ",
            "Required: Python. Built with Kafka. ",
        )):
            jobs.append({
                "title": "Python Backend Engineer",
                "company": "Cedar Example" if index < 3 else "Finch Example",
                "site": "ats:greenhouse",
                "job_url": f"https://example.test/skills/{index}",
                "description": description + "We build dependable services. " * 4,
                "country_eligible": True, "required_experience": 3,
            })
        market.persist_evaluated(pd.DataFrame(jobs), 1)
        result = market.skills(30, "python_backend")
        items = {item["term"]: item for item in result["items"]}
        self.assertEqual(len(result["items"]), len(items))
        for term, postings, companies, kind in (
            ("python", 4, 2, "required"),
            ("kubernetes", 3, 1, "preferred"),
            ("kafka", 4, 2, "mentioned"),
        ):
            with self.subTest(term=term):
                self.assertEqual(items[term]["postings"], postings)
                self.assertEqual(items[term]["companies"], companies)
                self.assertEqual(items[term]["requirement_type"], kind)
                self.assertEqual(items[term]["posting_frequency"], postings / 4)

    def test_today_summary_preserves_digest_descriptions(self) -> None:
        market.persist_evaluated(pd.DataFrame([{
            "title": "Python Backend Engineer", "company": "Cedar Example",
            "site": "google", "job_url": "https://example.test/today",
            "description": "Required: Python. " * 10, "matched": True,
            "country_eligible": True,
        }]), 1)
        full = market.today_page()["items"][0]
        page = market.today_page(include_description=False, filters={"days": 7})
        self.assertEqual(set(page), {"items", "total", "limit"})
        item = page["items"][0]
        self.assertNotIn("description", item)
        self.assertIs(item["has_description"], True)
        self.assertEqual(item["skills"], ["Python"])
        self.assertEqual(market.inbox_count(), page["total"])
        self.assertEqual(market.today()[0]["description"], full["description"])
        detail = server.job_detail(item["job_id"])
        self.assertEqual(detail["description"], full["description"])
        self.assertEqual(detail["skills"], item["skills"])
        self.assertTrue(set(server.jobs_page()["items"][0]) <= set(detail))
        response = offline_get("/api/today?limit=1&days=7")
        self.assertEqual(response.status, 200)
        http_page = json.load(response)
        self.assertEqual(http_page["total"], page["total"])
        self.assertEqual(set(http_page), {"items", "limit", "total"})
        self.assertIs(http_page["items"][0]["has_description"], True)
        self.assertNotIn("description", http_page["items"][0])
        self.assertEqual(json.load(offline_get("/api/inbox-count")),
                         {"total": page["total"]})
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute(
                """INSERT INTO application_packets
                   (packet_id,job_id,status,extractor_version,created_at,updated_at)
                   VALUES ('example-packet',?,'draft',1,CURRENT_TIMESTAMP,
                           CURRENT_TIMESTAMP)""", (item["job_id"],),
            )
        self.assertEqual(server.job_detail(item["job_id"])["packet_id"], "example-packet")

    def test_legacy_database_gets_inbox_index_without_changing_jobs(self) -> None:
        connection = server._connection()
        try:
            before = connection.execute("SELECT * FROM seen_jobs").fetchall()
            with connection:
                connection.execute("DROP INDEX IF EXISTS idx_market_jobs_inbox")
                connection.execute("DELETE FROM schema_version")
                connection.execute(
                    "INSERT INTO schema_version(version,applied_at) "
                    "VALUES (14,CURRENT_TIMESTAMP)"
                )
            storage.migrate(connection)
            self.assertIn("idx_market_jobs_inbox", {
                row[1] for row in connection.execute("PRAGMA index_list(market_jobs)")
            })
            self.assertGreater(storage.SCHEMA_VERSION, 14)
            self.assertEqual(connection.execute("SELECT * FROM seen_jobs").fetchall(), before)
            storage.migrate(connection)
        finally:
            connection.close()

    def test_today_keeps_company_caps(self) -> None:
        jobs = pd.DataFrame([{
            "title": "Python Backend Engineer", "company": "Cedar Example",
            "site": "google", "job_url": f"https://example.test/digest/{index}",
            "description": "Required: Python. " * 10, "matched": True,
            "country_eligible": True, "action_priority": 90 - index,
        } for index in range(4)])
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1)
        self.assertEqual(market.today_page()["total"], 4)
        self.assertEqual(len(market.today()), 2)
        self.assertEqual(len(market.today(filters={"q": "Cedar"})), 4)
        job_id = dedupe.job_id_for(jobs.iloc[0])
        dedupe.mark_notified(job_id)
        self.assertEqual(market.today()[0]["job_id"], job_id)
        market.set_triage(job_id, "save")
        self.assertEqual(market.inbox_count(), 3)
        self.assertEqual(market.today_page(filters={"days": 7})["total"], 3)

    def test_the_daily_pick_leads_the_inbox_only_when_asked(self) -> None:
        jobs = pd.DataFrame([{
            "title": "Python Backend Engineer", "company": f"Example {index}",
            "site": "google", "job_url": f"https://example.test/top/{index}",
            "description": "Required: Python. " * 10, "matched": True,
            "country_eligible": True, "action_priority": 90 - index,
        } for index in range(5)])
        dedupe.filter_new(jobs)
        market.persist_evaluated(jobs, 1)
        ids = [dedupe.job_id_for(row) for _, row in jobs.iterrows()]
        market.mark_digest_sent("2026-08-22 09", [ids[3], ids[4]])

        def listed(path: str) -> tuple[int | None, list[tuple[str, bool]]]:
            page = json.load(offline_get(path))
            return page.get("top"), [
                (job["job_id"], job.get("top", False)) for job in page["items"]
            ]

        rest = [(job_id, False) for job_id in ids[:3]]
        self.assertEqual(
            listed("/api/today?limit=50&top=1"),
            (2, [(ids[3], True), (ids[4], True), *rest]),
        )
        self.assertEqual(
            listed("/api/today?limit=50"), (None, [(job_id, False) for job_id in ids])
        )
        market.set_triage(ids[3], "save")
        self.assertEqual(
            listed("/api/today?limit=50&top=1"), (2, [(ids[4], True), *rest])
        )

    def test_document_upload_and_review_endpoints(self) -> None:
        boundary = "----job-radar-test"
        body = (
            f"--{boundary}\r\n"
            'Content-Disposition: form-data; name="document"; '
            'filename="skills.txt"\r\n'
            "Content-Type: text/plain\r\n\r\n"
            "Python backend Kubernetes\r\n"
            f"--{boundary}--\r\n"
        ).encode("utf-8")
        with patch(
            "job_radar.web.server.document_library.process_document"
        ):
            try:
                web_server = server.JobRadarServer(("127.0.0.1", 0))
            except PermissionError:
                self.skipTest("local TCP sockets are unavailable in this sandbox")
            thread = Thread(target=web_server.serve_forever, daemon=True)
            thread.start()
            base_url = f"http://127.0.0.1:{web_server.server_address[1]}"
            try:
                request = Request(
                    f"{base_url}/api/documents",
                    data=body,
                    method="POST",
                    headers={
                        "Content-Type": f"multipart/form-data; boundary={boundary}"
                    },
                )
                with urlopen(request) as response:
                    self.assertEqual(response.status, 202)
                    document = json.loads(response.read())
                document_id = document["document_id"]

                request = Request(
                    f"{base_url}/api/documents/{document_id}/keywords",
                    data=b'{"keyword":"Kubernetes","enabled":true}',
                    method="POST",
                    headers={"Content-Type": "application/json"},
                )
                with urlopen(request) as response:
                    self.assertEqual(response.status, 201)
                    keyword = json.loads(response.read())

                request = Request(
                    f"{base_url}/api/documents/{document_id}/keywords/"
                    f"{keyword['keyword_id']}",
                    data=b'{"keyword":"Kubernetes platform","enabled":true}',
                    method="PATCH",
                    headers={"Content-Type": "application/json"},
                )
                with urlopen(request) as response:
                    updated = json.loads(response.read())
                self.assertEqual(updated["keyword"], "kubernetes platform")

                with urlopen(f"{base_url}/api/documents") as response:
                    documents = json.loads(response.read())
                self.assertEqual(documents[0]["original_name"], "skills.txt")
            finally:
                web_server.shutdown()
                web_server.server_close()
                thread.join(timeout=2)

    def test_job_import_endpoints(self) -> None:
        root = Path(self.temporary_directory.name)
        config = {
            "resume": {"paths": ["cv.pdf"], "cache_path": str(root / "p.json")},
            "matching": {},
        }
        try:
            web_server = server.JobRadarServer(("127.0.0.1", 0))
        except PermissionError:
            self.skipTest("local TCP sockets are unavailable in this sandbox")
        thread = Thread(target=web_server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{web_server.server_address[1]}/api/job-imports"

        def call(path="", method="GET", data=None, **headers):
            if isinstance(data, dict):
                data = json.dumps(data).encode()
            request = Request(base_url + path, method=method, data=data, headers=headers)
            try:
                with urlopen(request) as response:
                    return response.status, json.loads(response.read())
            except HTTPError as error:
                with error:
                    return error.code, json.loads(error.read())

        try:
            with (
                patch.object(server.main, "load_config", return_value=config),
                patch.object(
                    resume_profile, "load_or_refresh", return_value={"skills": ["python"]}
                ),
                patch.object(
                    web_server.document_executor, "submit", ImmediateExecutor().submit
                ),
                patch.dict(os.environ, {
                    "JOB_RADAR_IMPORTS_PATH": str(root / "files"),
                    "JOB_RADAR_LOCK_PATH": str(root / "run.lock"),
                }),
            ):
                status, item = call(
                    method="POST", data={"text": "Hiring Python Developer " + "\U0001f600" * 49000}
                )
                self.assertEqual((status, item["status"]), (202, "queued"))
                path = f"/{item['import_id']}"
                _, listed = call()
                self.assertEqual(listed["items"][0]["status"], "needs_details")
                self.assertEqual(len(listed["items"][0]["text"]), 4000)
                status, item = call(path, "PATCH", {"company": "Bluefin"})
                self.assertEqual((status, item["status"]), (200, "added"))
                self.assertEqual(call(f"{path}/retry", "POST")[0], 409)
                self.assertEqual(call(path, "PATCH", {"url": "ftp://x"})[0], 400)

                boundary = b"--import\r\nContent-Disposition: form-data; name="
                status, item = call(
                    method="POST",
                    data=boundary + b'"document"; filename="job.txt"\r\n\r\n'
                    b"Role: Python Developer\nCompany: Orchid\r\n"
                    + boundary + b'"prepare"\r\n\r\ntrue\r\n--import--\r\n',
                    **{"Content-Type": "multipart/form-data; boundary=import"},
                )
                self.assertEqual((status, item["original_name"]), (202, "job.txt"))
                item = call()[1]["items"][0]
                self.assertEqual((item["status"], item["prepared"]), ("added", False))
                self.assertIn("application was not prepared", item["error"])

                for data in ({}, {"text": 5}, {"text": "x", "prepare": "yes"}, {"text": ""}):
                    self.assertEqual(call(method="POST", data=data)[0], 400)
                self.assertEqual(
                    call(method="POST", data={"text": "x"}, Origin="http://evil.test")[0],
                    403,
                )
                self.assertEqual(call(path, "DELETE")[0], 200)
                self.assertEqual(call(path, "DELETE")[0], 404)
                self.assertEqual(call(f"{path}/retry", "POST")[0], 404)
                self.assertEqual(call(path, "PATCH", {"title": "x"})[0], 404)
                with patch.dict(os.environ, {"JOB_RADAR_UI_TOKEN": "secret"}):
                    self.assertEqual(call()[0], 401)
        finally:
            web_server.shutdown()
            web_server.server_close()
            thread.join(timeout=2)
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            actions = {row[0] for row in connection.execute("SELECT action FROM audit_log")}
        self.assertEqual(
            actions, {"job_import_created", "job_import_updated", "job_import_deleted"}
        )

    @staticmethod
    def _cv_pdf(text: str) -> bytes:
        pdf = FPDF()
        pdf.add_page()
        pdf.set_font("Helvetica", size=10)
        pdf.multi_cell(0, 5, text)
        return bytes(pdf.output())

    def test_uploaded_cv_drives_the_profile_and_applications(self) -> None:
        root = Path(self.temporary_directory.name)
        configured = root / "configured.pdf"
        configured.write_bytes(self._cv_pdf("Backend Engineer. Python and Docker. " * 8))
        config = {
            "resume": {"paths": [str(configured)], "cache_path": str(root / "p.json")},
        }
        cv = self._cv_pdf(
            "Data Engineer with 4+ years at a company. Java, Java, Airflow, Spark. "
            + "Built pipelines for reports. " * 8
        )
        job = pd.DataFrame([{
            "title": "Data Engineer", "company": "Acme", "site": "google",
            "job_url": "https://example.test/cv", "matched": True, "match_score": 9,
            "description": "Required: Java and Airflow for this data role. " * 3,
        }])
        market.persist_evaluated(job, 1)
        job_id = dedupe.job_id_for(job.iloc[0])
        try:
            web_server = server.JobRadarServer(("127.0.0.1", 0))
        except PermissionError:
            self.skipTest("local TCP sockets are unavailable in this sandbox")
        thread = Thread(target=web_server.serve_forever, daemon=True)
        thread.start()
        base_url = f"http://127.0.0.1:{web_server.server_address[1]}"

        def call(path: str, method: str = "GET", body: dict | None = None):
            request = Request(
                f"{base_url}{path}", method=method,
                data=json.dumps(body).encode() if body is not None else None,
                headers={"Content-Type": "application/json"},
            )
            with urlopen(request) as response:
                return json.loads(response.read())

        def upload(name: str, content: bytes, use_as_cv: str) -> dict:
            mark = b"--cv-test"
            request = Request(
                f"{base_url}/api/documents", method="POST",
                headers={"Content-Type": "multipart/form-data; boundary=cv-test"},
                data=(
                    mark + b"\r\nContent-Disposition: form-data; name=\"document\"; "
                    b'filename="' + name.encode() + b'"\r\n\r\n' + content + b"\r\n"
                    + mark + b'\r\nContent-Disposition: form-data; name="use_as_cv"'
                    b"\r\n\r\n" + use_as_cv.encode() + b"\r\n" + mark + b"--\r\n"
                ),
            )
            with urlopen(request) as response:
                return json.loads(response.read())

        try:
            with (
                patch.object(server.main, "load_config", return_value=config),
                patch.object(document_library, "_model_candidates", return_value=[]),
                patch.object(
                    web_server.document_executor, "submit", ImmediateExecutor().submit
                ),
                patch.dict(os.environ, {resume_profile.APPLICATION_RESUME_ENV: ""}),
            ):
                before = call("/api/profile")
                self.assertEqual(before["source"], "configured")
                self.assertEqual(before["file_name"], "configured.pdf")
                self.assertEqual(before["primary_languages"], ["Python"])

                for name, content, choice, message in (
                    ("cv.txt", b"Python", "true", "must be a PDF"),
                    ("cv.pdf", cv, "maybe", "use_as_cv must be"),
                ):
                    with self.assertRaises(HTTPError) as refused:
                        upload(name, content, choice)
                    self.assertEqual(refused.exception.code, 400)
                    self.assertIn(message, refused.exception.read().decode())
                    refused.exception.close()

                document_id = upload("Ada CV.pdf", cv, "true")["document_id"]
                self.assertTrue(call("/api/documents")[0]["is_current_cv"])
                profile = call("/api/profile")
                self.assertEqual(set(profile), {
                    "source", "file_name", "updated_at", "skills", "roles",
                    "primary_languages", "years_of_experience",
                })
                self.assertEqual(profile["source"], "uploaded")
                self.assertEqual(profile["file_name"], "Ada CV.pdf")
                self.assertEqual(profile["skills"], ["Java", "Airflow", "Spark"])
                self.assertEqual(profile["roles"][0], "data engineer")
                self.assertEqual(profile["years_of_experience"], 4)
                self.assertNotIn(str(root), json.dumps(profile))

                packet = call(f"/api/jobs/{job_id}/application-packet", "POST", {})
                self.assertEqual(packet["resume_version"], "Ada CV.pdf")
                patched = call(
                    f"/api/documents/{document_id}", "PATCH", {"use_as_cv": False}
                )
                self.assertFalse(patched["is_current_cv"])
                self.assertEqual(call("/api/profile")["source"], "configured")
                # The packet still pins the CV it was prepared with.
                with urlopen(
                    f"{base_url}/api/application-packets/{packet['packet_id']}/resume"
                ) as response:
                    self.assertIn(
                        'filename="Ada CV.pdf"', response.headers["Content-Disposition"]
                    )
                    self.assertEqual(response.read(), cv)

                configured.unlink()
                with self.assertLogs(level="WARNING"):
                    self.assertIsNone(call("/api/profile")["file_name"])
                with patch.dict(os.environ, {"JOB_RADAR_UI_TOKEN": "secret"}):
                    with self.assertRaises(HTTPError) as locked:
                        call("/api/profile")
                    self.assertEqual(locked.exception.code, 401)
                    locked.exception.close()
        finally:
            web_server.shutdown()
            web_server.server_close()
            thread.join(timeout=2)

    def test_failed_document_can_be_retried_but_others_cannot(self) -> None:
        document = document_library.create_document("notes.txt", b"Python backend")
        document_id = document["document_id"]
        connection = sqlite3.connect(dedupe.DATABASE_PATH)
        try:
            connection.execute(
                "UPDATE documents SET status='failed', error='broken' WHERE document_id=?",
                (document_id,),
            )
            connection.commit()
        finally:
            connection.close()
        with patch(
            "job_radar.web.server.document_library.process_document"
        ) as process:
            try:
                web_server = server.JobRadarServer(("127.0.0.1", 0))
            except PermissionError:
                self.skipTest("local TCP sockets are unavailable in this sandbox")
            thread = Thread(target=web_server.serve_forever, daemon=True)
            thread.start()
            base_url = f"http://127.0.0.1:{web_server.server_address[1]}"

            def post(path: str) -> int:
                request = Request(
                    f"{base_url}{path}", data=b"{}", method="POST",
                    headers={"Content-Type": "application/json"},
                )
                try:
                    with urlopen(request) as response:
                        return response.status
                except HTTPError as error:
                    return error.code

            try:
                self.assertEqual(post(f"/api/documents/{document_id}/retry"), 202)
                self.assertEqual(post(f"/api/documents/{document_id}/retry"), 409)
                self.assertEqual(post("/api/documents/unknown/retry"), 404)
            finally:
                web_server.shutdown()
                web_server.server_close()
                thread.join(timeout=2)
        process.assert_any_call(document_id)
        self.assertEqual(document_library.get_document(document_id)["status"], "queued")

    def test_health_reports_database_failure(self) -> None:
        with patch(
            "job_radar.web.server._connection",
            side_effect=sqlite3.OperationalError("unavailable"),
        ):
            health = server._health()
        self.assertFalse(health["ok"])
        self.assertIn("unavailable", health["database"])

    def test_nonlocal_bind_requires_ui_token(self) -> None:
        with patch(
            "job_radar.web.server.environment.load_env_file"
        ), patch.dict(
            os.environ,
            {"JOB_RADAR_ALLOW_NONLOCAL_UI": "1"},
            clear=True,
        ), self.assertRaisesRegex(ValueError, "JOB_RADAR_UI_TOKEN"):
            server.run_server("0.0.0.0", 8765)

    def test_mutations_reject_rebound_host_on_loopback_bind(self) -> None:
        """A matching attacker Origin/Host pair must not pass the origin check."""
        try:
            web_server = server.JobRadarServer(("127.0.0.1", 0))
        except PermissionError:
            self.skipTest("local TCP sockets are unavailable in this sandbox")
        thread = Thread(target=web_server.serve_forever, daemon=True)
        thread.start()
        port = web_server.server_address[1]
        job_id = server.jobs()[0]["job_id"]
        try:
            connection = http.client.HTTPConnection("127.0.0.1", port)
            try:
                # DNS-rebinding shape: Origin matches the presented Host, but
                # the Host is not a loopback name.
                connection.request(
                    "PATCH",
                    f"/api/jobs/{job_id}",
                    body=b'{"active": false}',
                    headers={
                        "Host": f"rebound.example:{port}",
                        "Origin": f"http://rebound.example:{port}",
                        "Content-Type": "application/json",
                    },
                )
                response = connection.getresponse()
                self.assertEqual(response.status, 403)
                response.read()

                # Reads carry private data too, and send no Origin.
                connection.request(
                    "GET", "/api/summary", headers={"Host": f"rebound.example:{port}"}
                )
                response = connection.getresponse()
                self.assertEqual(response.status, 403)
                response.read()

                # Legitimate local browser traffic keeps working.
                connection.request(
                    "PATCH",
                    f"/api/jobs/{job_id}",
                    body=b'{"active": true}',
                    headers={
                        "Host": f"127.0.0.1:{port}",
                        "Origin": f"http://127.0.0.1:{port}",
                        "Content-Type": "application/json",
                    },
                )
                response = connection.getresponse()
                self.assertEqual(response.status, 200)
                response.read()
            finally:
                connection.close()
        finally:
            web_server.shutdown()
            web_server.server_close()
            thread.join(timeout=2)
