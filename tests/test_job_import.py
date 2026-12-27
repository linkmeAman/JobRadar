"""Tests for adding a job from an image, document, text, or Telegram message."""

from __future__ import annotations

import io
import json
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pandas as pd
import requests
from PIL import Image, ImageDraw, ImageFont

from job_radar import (
    application_tracker,
    automations,
    dedupe,
    document_library,
    job_import,
    main,
    market,
    notifier,
    run_lock,
    storage,
)

PROFILE = {
    "skills": ["python", "fastapi", "docker"],
    "primary_languages": ["python"],
    "named_roles": [],
    "years_of_experience": 3,
}
CONFIG = {
    "searches": [],
    "scraping": {},
    "resume": {"paths": ["cv.pdf"], "cache_path": "profile.json"},
    "matching": {"minimum_score": 6, "allowed_countries": ["India"]},
}
POST = (
    "Acme Labs is hiring a Python Backend Engineer in Pune.\n"
    "Build FastAPI services with Docker. 3 years of experience needed.\n"
    "Apply: https://acmelabs.example/jobs/42?utm_source=wa"
)
DOCX_XML = (
    '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
    "<w:body><w:p><w:r><w:t>Backend </w:t></w:r><w:r><w:t>Engineer</w:t></w:r></w:p>"
    "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Company</w:t></w:r></w:p></w:tc>"
    "<w:tc><w:p><w:r><w:t>Acme Labs</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
    "<w:p><w:r><w:t>Location: Pune</w:t></w:r></w:p></w:body></w:document>"
)


def _png(size: tuple[int, int] = (40, 30)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, "white").save(buffer, "PNG")
    return buffer.getvalue()


def _docx(xml: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", xml)
    return buffer.getvalue()


class JobImportTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.files = Path(directory.name) / "imports"
        for patcher in (
            patch.object(dedupe, "DATABASE_PATH", Path(directory.name) / "jobs.db"),
            patch.dict("os.environ", {
                "JOB_RADAR_IMPORTS_PATH": str(self.files),
                "JOB_RADAR_LOCK_PATH": str(Path(directory.name) / "run.lock"),
            }),
            patch.object(job_import.time, "sleep"),
            patch.object(main, "load_config", return_value=CONFIG),
            patch.object(
                job_import.resume_profile, "load_or_refresh", return_value=PROFILE
            ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _add(self, text: str = POST, **options) -> dict:
        item = job_import.create_text_import(text, **options)
        self.assertEqual(item["status"], "queued")
        job_import.process_import(item["import_id"])
        return job_import.get_import(item["import_id"])

    def _add_file(self, name: str, content: bytes) -> list[dict]:
        item = job_import.create_file_import(name, content)
        return [
            job_import.get_import(value)
            for value in job_import.process_import(item["import_id"])
        ]

    def _rows(self, sql: str, parameters=()) -> list[tuple]:
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            return connection.execute(sql, parameters).fetchall()

    def _scrape(self, **values) -> str:
        job = {
            "title": "Python Backend Engineer", "company": "Acme Labs Pvt Ltd",
            "site": "linkedin", "job_url": "https://jobs.example/9", "matched": True,
            "country_eligible": True, "match_score": 9, "exclusion_reason": None,
            "description": "Python and FastAPI services. " * 5, **values,
        }
        market.persist_evaluated(pd.DataFrame([job]), 1)
        return dedupe.job_id_for(pd.Series(job))

    def test_added_job_is_in_the_inbox_and_never_alerts_back(self) -> None:
        with patch.object(automations, "run_for_new_jobs", return_value=0) as run:
            item = self._add()
        self.assertEqual((item["status"], item["error"]), ("added", None))
        self.assertIsNone(item["warning"])
        self.assertEqual(item["fields"]["required_experience"], 3)
        self.assertGreater(item["match_score"], 6)
        self.assertEqual([job["job_id"] for job in market.today()], [item["job_id"]])
        self.assertTrue(dedupe.pending_notifications().empty)
        self.assertEqual(self._rows("SELECT site FROM market_jobs"), [("manual",)])
        run.assert_called_once_with(CONFIG)

    def test_failed_automations_leave_the_job_added(self) -> None:
        with (
            patch.object(automations, "run_for_new_jobs", side_effect=OSError("x")),
            self.assertLogs(level="ERROR"),
        ):
            self.assertEqual(self._add()["status"], "added")

    def _rule(self, *actions: str) -> None:
        automations.create({
            "name": "Python roles", "filters": {"q": "python"}, "actions": list(actions),
        })

    def test_automations_wait_for_a_running_search_and_lose_nothing(self) -> None:
        self._rule("save")
        with run_lock.single_instance():
            item = self._add()
            self.assertEqual(item["status"], "added")
            self.assertEqual(self._rows("SELECT * FROM job_triage"), [])
            # What the search itself does later, or the next one.
            self.assertEqual(automations.run_for_new_jobs(CONFIG), 1)
        self.assertEqual(
            self._rows("SELECT job_id, decision FROM job_triage"), [(item["job_id"], "save")]
        )

    def test_hide_automations_leave_the_owners_jobs_alone(self) -> None:
        self._rule("hide")
        linked = self._scrape()
        other = self._scrape(title="Python Developer", job_url="https://jobs.example/10")
        shown = {self._add()["job_id"], self._add(POST.replace("Acme", "Zeta"))["job_id"]}
        self.assertIn(linked, shown)
        self.assertEqual(len(shown), 2)
        self.assertEqual({job["job_id"] for job in market.today()}, shown)
        self.assertEqual(self._rows("SELECT job_id FROM job_triage"), [(other,)])

    def test_rules_warn_but_never_hide_an_owner_added_job(self) -> None:
        excluded = self._add(
            "Role: Python Developer\nCompany: Bluefin\nLocation: Berlin, Germany\n"
            "Experience: 8+ years\nApply: https://bluefin.example/jobs/1"
        )
        self.assertEqual(excluded["warning"], "requires 8 years")
        weak = self._add("Role: Software Engineer\nCompany: Fernwood\nLocation: Pune")
        self.assertEqual(weak["warning"], "fit 5 is below your minimum of 6")
        abroad = self._add("Role: Python Developer\nCompany: Orchid\nLocation: Berlin")
        self.assertEqual(abroad["warning"], "country not allowed: Berlin")
        shown = {excluded["job_id"], weak["job_id"], abroad["job_id"]}
        self.assertEqual({job["job_id"] for job in market.today()}, shown)

        java = {**PROFILE, "skills": ["java"], "primary_languages": ["java"]}
        main._rejudge_stored(java, main._matching_options(CONFIG, java), {}, 7)
        self.assertEqual({job["job_id"] for job in market.today()}, shown)
        self.assertTrue(dedupe.pending_notifications().empty)

        again = self._scrape(
            job_url="https://bluefin.example/jobs/1", matched=False,
            country_eligible=False, title="Python Developer", company="Bluefin",
        )
        self.assertEqual(again, excluded["job_id"])
        self.assertIn(again, {job["job_id"] for job in market.today()})

    def test_known_jobs_are_linked_instead_of_copied(self) -> None:
        same_role = self._scrape()
        item = self._add()
        self.assertEqual(item["job_id"], same_role)
        same_link = self._scrape(
            title="Office Assistant", company="Other", matched=False, country_eligible=False,
            job_url="https://acmelabs.example/jobs/77", exclusion_reason="off",
        )
        linked = self._add(POST.replace("jobs/42", "jobs/77").replace("Acme", "Zeta"))
        self.assertEqual(linked["job_id"], same_link)
        self.assertEqual(
            self._rows("SELECT job_id, site, matched FROM market_jobs ORDER BY site"),
            [(same_role, "linkedin", 1), (same_link, "linkedin", 1)],
        )
        self.assertEqual(len(market.today()), 2)

        # Neither a new CV nor a later search may hide them again.
        java = {**PROFILE, "skills": ["java"], "primary_languages": ["java"]}
        main._rejudge_stored(java, main._matching_options(CONFIG, java), {}, 7)
        self._scrape(matched=False, country_eligible=False)
        self.assertEqual(
            {job["job_id"] for job in market.today()}, {same_role, same_link}
        )
        job_import.delete_import(linked["import_id"])
        self._scrape(
            title="Office Assistant", company="Other", matched=False,
            job_url="https://acmelabs.example/jobs/77",
        )
        self.assertEqual([job["job_id"] for job in market.today()], [same_role])
        market.set_triage(same_role, "reject", reason="stack")
        self.assertIn("you already skipped this job", self._add()["warning"])

    def test_titles_in_other_scripts_stay_different_jobs(self) -> None:
        first = self._add("Role: \u540e\u7aef Engineer\nCompany: Acme Labs")
        second = self._add("Role: \u6570\u636e Engineer\nCompany: Acme Labs")
        self.assertEqual((first["status"], second["status"]), ("added", "added"))
        self.assertNotEqual(first["job_id"], second["job_id"])
        key = dedupe.normalize_title
        self.assertEqual(key("\u2699\ufe0f Senior C++ / Caf\u00e9_Lead"), "senior c++ caf\u00e9 lead")
        # Hindi words that differ only in their vowel signs.
        self.assertNotEqual(key("\u0915\u093f\u0932"), key("\u0915\u0941\u0932"))

    def test_a_search_storing_the_job_meanwhile_cannot_hide_it(self) -> None:
        persist = job_import.market.persist_evaluated

        def persist_then_search(frame, run_id):
            persist(frame, run_id)
            persist(frame.assign(matched=False, country_eligible=False), 7)

        with patch.object(job_import.market, "persist_evaluated", persist_then_search):
            self._add(POST)
        self.assertEqual(
            self._rows("SELECT matched, country_eligible FROM market_jobs"), [(1, 1)]
        )

    def test_published_details_of_a_linked_job_are_not_corrected(self) -> None:
        job_id = self._scrape(job_url="https://acmelabs.example/jobs/42", city="Pune")
        item = self._add()
        self.assertEqual(item["job_id"], job_id)
        for change in (
            {"title": "Staff Engineer"}, {"company": "Acme"}, {"location": "Delhi"},
            {"url": "https://acmelabs.example/jobs/43"},
        ):
            with self.subTest(change=change), self.assertRaisesRegex(
                ValueError, "already found on LinkedIn, so its details stay as published"
            ):
                job_import.update_import(item["import_id"], change)
        same = job_import.update_import(
            item["import_id"], {"company": "Acme Labs Pvt Ltd", "location": "pune"}
        )
        self.assertEqual((same["status"], same["job_id"]), ("added", job_id))

        other = self._scrape(title="Data Engineer", company="Bluefin")
        moved = job_import.update_import(
            item["import_id"], {"title": "Data Engineer", "company": "Bluefin"}
        )
        self.assertEqual(moved["job_id"], other)
        self.assertEqual(moved["fields"]["url"], "https://jobs.example/9")
        new = job_import.update_import(
            item["import_id"],
            {"title": "Go Engineer", "url": "https://bluefin.example/jobs/8"},
        )
        self.assertNotIn(new["job_id"], {job_id, other})
        self.assertEqual(self._rows("SELECT COUNT(*) FROM market_jobs"), [(3,)])

    def test_missing_details_can_be_completed_and_corrected(self) -> None:
        item = self._add("Hiring Backend Engineer at Pune. Python and FastAPI.")
        self.assertEqual((item["status"], item["job_id"]), ("needs_details", None))
        self.assertEqual(self._rows("SELECT COUNT(*) FROM market_jobs"), [(0,)])
        for bad in (
            {}, {"title": 5}, {"url": "javascript:alert(1)"}, {"title": "x" * 201},
        ):
            with self.assertRaises(ValueError):
                job_import.update_import(item["import_id"], bad)

        added = job_import.update_import(item["import_id"], {"company": "Acme Lbas"})
        self.assertEqual(added["status"], "added")
        fixed = job_import.update_import(
            item["import_id"],
            {"company": "Acme Labs", "location": "", "url": "acmelabs.example/jobs/3"},
        )
        self.assertEqual(fixed["job_id"], added["job_id"])
        self.assertEqual(
            self._rows("SELECT company, city, job_url, normalized_company FROM market_jobs"),
            [("Acme Labs", None, "https://acmelabs.example/jobs/3", "acme labs")],
        )
        payload = json.loads(self._rows("SELECT notification_payload FROM seen_jobs")[0][0])
        self.assertEqual(payload["company"], "Acme Labs")
        with self.assertRaisesRegex(ValueError, "must not be empty"):
            job_import.update_import(item["import_id"], {"title": ""})

        known = self._scrape(title="Data Engineer", company="Bluefin")
        moved = job_import.update_import(
            item["import_id"], {"title": "Data Engineer", "company": "Bluefin", "url": ""}
        )
        self.assertEqual(moved["job_id"], known)
        self.assertEqual([job["job_id"] for job in market.today()], [known])

    def test_one_file_can_hold_several_jobs_that_share_a_link(self) -> None:
        text = "".join(
            f"## Python Developer {number}\nCompany: Acme Labs\nLocation: Pune\n"
            "Apply: https://acmelabs.example/careers\n\n"
            for number in range(1, 23)
        )
        items = self._add_file("jobs.md", text.encode())
        self.assertEqual(len(items), 20)
        self.assertEqual({item["status"] for item in items}, {"added"})
        self.assertEqual(len({item["job_id"] for item in items}), 20)
        self.assertEqual(items[0]["warning"], "only the first 20 jobs were added")
        self.assertEqual(len(job_import.list_imports()), 20)

    def test_prepare_matches_the_button_and_can_be_tried_again(self) -> None:
        with patch.object(
            job_import.application_packets, "create_packet",
            side_effect=[ValueError("no CV text"), {"packet_id": "p"}],
        ) as create:
            item = self._add(prepare=True)
            self.assertEqual((item["status"], item["prepared"]), ("added", False))
            self.assertIn("not prepared: no CV text", item["error"])
            job_import.retry_import(item["import_id"])
            job_import.process_import(item["import_id"])
        item = job_import.get_import(item["import_id"])
        self.assertEqual((item["prepared"], item["error"]), (True, None))
        self.assertEqual(create.call_args.args[0], item["job_id"])
        self.assertEqual(self._rows("SELECT decision FROM job_triage"), [("apply",)])
        with self.assertRaisesRegex(ValueError, "nothing to try again"):
            job_import.retry_import(item["import_id"])

    def test_unreadable_cv_fails_clearly_and_retry_keeps_the_details(self) -> None:
        item = self._add("Hiring Backend Engineer at Pune. Python and FastAPI.")
        with patch.object(
            job_import.resume_profile, "load_or_refresh", side_effect=RuntimeError("/x")
        ):
            failed = job_import.update_import(item["import_id"], {"company": "Acme"})
        self.assertEqual(failed["error"], job_import.ERROR_NO_CV)
        job_import.retry_import(item["import_id"])
        job_import.process_import(item["import_id"])
        self.assertEqual(job_import.get_import(item["import_id"])["status"], "added")

    def test_a_file_that_keeps_stopping_the_program_is_given_up(self) -> None:
        for origin, recover in (
            ("web", job_import.pending_import_ids),
            ("telegram", job_import.recover_telegram),
        ):
            with self.subTest(origin=origin):
                import_id = job_import.create_text_import(POST, origin=origin)["import_id"]
                statuses = []
                for _ in range(job_import.MAX_INTERRUPTIONS):
                    job_import._claim(import_id, ("queued",))
                    recover()
                    statuses.append(job_import.get_import(import_id)["status"])
                self.assertEqual(statuses, ["queued", "queued", "failed"])
                item = job_import.get_import(import_id)
                self.assertEqual(item["error"], job_import.ERROR_INTERRUPTED)
                job_import.retry_import(import_id)
                job_import._claim(import_id, ("queued",))
                recover()
                self.assertEqual(job_import.get_import(import_id)["status"], "queued")

    def test_server_resumes_its_own_imports_and_leaves_telegram_ones(self) -> None:
        web = job_import.create_text_import(POST)["import_id"]
        fresh = job_import.create_text_import(POST, origin="telegram")["import_id"]
        stale = job_import.create_text_import(POST, origin="telegram")["import_id"]
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute("UPDATE job_imports SET status = 'processing'")
            connection.execute(
                "UPDATE job_imports SET updated_at = '2026-01-01' WHERE import_id = ?",
                (stale,),
            )
        self.assertEqual(job_import.pending_import_ids(), [web])
        self.assertEqual(job_import.get_import(stale)["status"], "processing")
        self.assertEqual(job_import.get_import(fresh)["status"], "processing")
        with self.assertRaisesRegex(ValueError, "nothing to try again"):
            job_import.retry_import(fresh)
        with self.assertRaisesRegex(ValueError, "still being processed"):
            job_import.update_import(fresh, {"title": "x"})

    def test_files_are_private_and_deleted_with_the_record(self) -> None:
        item = self._add_file("job.docx", _docx(DOCX_XML.encode()))[0]
        self.assertEqual(
            (item["fields"]["title"], item["fields"]["company"], item["status"]),
            ("Backend Engineer", "Acme Labs", "added"),
        )
        stored = next(self.files.glob("*.docx"))
        self.assertEqual(stat.S_IMODE(stored.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.files.stat().st_mode), 0o700)
        job_import.delete_import(item["import_id"])
        self.assertFalse(stored.exists())
        self.assertEqual(job_import.list_imports(), [])
        self.assertEqual(len(market.today()), 1)
        with self.assertRaisesRegex(ValueError, "import not found"):
            job_import.delete_import(item["import_id"])

    def test_docx_nested_tables_are_read_once(self) -> None:
        inner = "<w:p><w:r><w:t>Backend Engineer</w:t></w:r></w:p>"
        for _ in range(30):
            inner = f"<w:tbl><w:tr><w:tc>{inner}</w:tc><w:tc/></w:tr></w:tbl>"
        body = DOCX_XML.replace("<w:tbl>", f"{inner}<w:tbl>", 1)
        root = job_import.ElementTree.fromstring(body)
        self.assertEqual(
            job_import._docx_blocks(root),
            ["Backend Engineer", "Backend Engineer", "Company | Acme Labs", "Location: Pune"],
        )

    def test_docx_with_a_dtd_is_refused(self) -> None:
        xml = '<!DOCTYPE d [<!ENTITY a "aaaa">]>' + DOCX_XML
        for content in (
            xml.encode(),
            f'<?xml version="1.0" encoding="UTF-16"?>{xml}'.encode("utf-16"),
        ):
            item = self._add_file("job.docx", _docx(content))[0]
            self.assertEqual(item["status"], "failed")
            self.assertIn("not a normal Word file", item["error"])

    def test_bad_uploads_are_refused(self) -> None:
        for name, content, message in (
            ("a.png", b"not an image", "not a valid PNG"),
            ("a.heic", b"x", "screenshot or a JPG"),
            ("a.jpg", b"\0\0\0\x18ftypheic", "screenshot or a JPG"),
            ("a.exe", b"x", "Use a PNG"),
            ("a.pdf", b"x", "not a valid PDF"),
            ("a.txt", b"", "empty"),
        ):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, message):
                job_import.create_file_import(name, content)
        with (
            patch.object(job_import, "MAX_IMAGE_PIXELS", 100),
            self.assertRaisesRegex(ValueError, "megapixel"),
        ):
            job_import.create_file_import("a.png", _png())
        for text in (" \n", "x" * 50_001):
            with self.assertRaises(ValueError):
                job_import.create_text_import(text)
        self.assertFalse(self.files.exists())

    def test_image_is_read_by_a_bounded_local_command(self) -> None:
        with (
            patch.object(document_library, "_tesseract_command", return_value="/x/ocr"),
            patch.object(
                job_import.subprocess, "run",
                return_value=SimpleNamespace(stdout=POST.encode()),
            ) as run,
        ):
            item = self._add_file("shot.png", _png())[0]
        self.assertEqual(item["fields"]["company"], "Acme Labs")
        self.assertEqual(run.call_args.args[0][:3], ["/x/ocr", "stdin", "stdout"])
        self.assertEqual(run.call_args.kwargs["timeout"], 60)

        with patch.object(document_library, "_tesseract_command", return_value=None):
            missing = self._add_file("shot.png", _png())[0]
        self.assertEqual(missing["error"], job_import.ERROR_NO_TESSERACT)
        with (
            patch.object(document_library, "_tesseract_command", return_value="/x/ocr"),
            patch.object(
                job_import.subprocess, "run",
                side_effect=subprocess.TimeoutExpired("ocr", 60),
            ),
        ):
            slow = self._add_file("shot.png", _png())[0]
        self.assertIn("took too long", slow["error"])
        completed = job_import.update_import(
            slow["import_id"], {"title": "Python Developer", "company": "Bluefin"}
        )
        self.assertEqual(completed["status"], "added")

    @unittest.skipUnless(
        shutil.which("tesseract") or Path("/opt/homebrew/bin/tesseract").exists(),
        "Tesseract is not installed",
    )
    def test_real_screenshots_in_light_and_dark_mode(self) -> None:
        lines = (
            "Acme Labs", "Backend Engineer",
            "Pune, Maharashtra, India - 2 days ago - 40 applicants", "About the job",
            "Python and Docker. 3 years of experience.",
        )
        for paper, ink in (("white", "black"), ("#1b1f23", "#ebebeb")):
            image = Image.new("RGB", (700, 260), paper)
            draw = ImageDraw.Draw(image)
            for index, line in enumerate(lines):
                draw.text(
                    (24, 20 + index * 44), line, fill=ink,
                    font=ImageFont.load_default(size=18),
                )
            buffer = io.BytesIO()
            image.save(buffer, "PNG")
            fields = self._add_file("shot.png", buffer.getvalue())[0]["fields"]
            self.assertEqual(
                (fields["title"], fields["company"], fields["required_experience"]),
                ("Backend Engineer", "Acme Labs", 3),
            )

    def test_schema_adds_the_table_to_an_older_database(self) -> None:
        connection = storage.connect(dedupe.DATABASE_PATH)
        connection.execute("DROP TABLE job_imports")
        connection.execute("DELETE FROM schema_version")
        connection.commit()
        connection.close()
        self.assertEqual(job_import.list_imports(), [])

    # Telegram -------------------------------------------------------------

    def _telegram(self, *messages: dict, **patches) -> list[tuple[str, dict]]:
        sent: list[tuple[str, dict]] = []
        updates = [
            {"update_id": 10 + index, "message": {"chat": {"id": 111}, **message}}
            for index, message in enumerate(messages)
        ]
        options = {
            "get_credentials": MagicMock(return_value=("123:token", "111")),
            "fetch_updates": MagicMock(return_value=updates),
            "send_text": MagicMock(
                side_effect=lambda text, **options: sent.append((text, options))
            ),
            **patches,
        }
        with patch.multiple(notifier, **options):
            application_tracker.process_telegram_commands()
            # Polling only stores the messages, so buttons never wait.
            self.assertEqual(sent, [])
            options.get("download_file", MagicMock()).assert_not_called()
            while job_import.telegram_step():
                pass
        return sent

    def test_telegram_photo_document_and_text_become_jobs(self) -> None:
        def download(file_id: str) -> bytes:
            return _png() if file_id == "large" else POST.replace("42", "43").encode()

        with patch.object(job_import, "_image_text", return_value="Python Developer"):
            sent = self._telegram(
                {
                    "photo": [
                        {"file_id": "large", "width": 900, "height": 900},
                        {"file_id": "small", "width": 90, "height": 90},
                    ],
                    "caption": "Company: Bluefin\nLocation: Pune",
                },
                {"document": {"file_id": "doc", "file_name": "job.txt"}},
                {
                    "text": "Join Orchid Cloud as a Python Engineer. " + "Details. " * 30,
                    "entities": [
                        {"type": "text_link", "url": "https://orchid.example/jobs/5"},
                    ],
                },
                {"text": "thanks"},
                download_file=MagicMock(side_effect=download),
            )
        self.assertEqual(
            [text.split(", fit")[0] for text, _ in sent],
            [
                "Added: Python Developer at Bluefin",
                "Added: Python Backend Engineer at Acme Labs",
                "Added: Python Engineer at Orchid Cloud",
            ],
        )
        keyboard = sent[2][1]["reply_markup"]["inline_keyboard"]
        self.assertTrue(keyboard[0][0]["callback_data"].startswith("jr:apply:"))
        self.assertEqual(keyboard[1][1]["url"], "https://orchid.example/jobs/5")
        self.assertEqual({item["origin"] for item in job_import.list_imports()}, {"telegram"})

    def test_telegram_ignores_other_chats_and_survives_bad_updates(self) -> None:
        sent = self._telegram(
            {"chat": {"id": 222}, "photo": [{"file_id": "x"}]},
            {"document": {"file_id": "x", "file_name": "a.heic"}},
            {"document": {"file_id": "x", "file_name": "a.pdf", "file_size": 21 << 20}},
            {"photo": [{"file_id": "x"}]},
            {"text": "Hiring Backend Engineer at Pune. " + "Python work. " * 20},
            download_file=(download := MagicMock(side_effect=RuntimeError("down"))),
        )
        self.assertEqual(download.call_count, 4)
        self.assertEqual(
            [call.args[0] for call in job_import.time.sleep.call_args_list], [5, 30, 120]
        )
        self.assertEqual(len(sent), 4)
        for (text, _), expected in zip(
            sent,
            ("screenshot or a JPG instead. You can", "over 20 MB", "send it again. You",
             "could not find the company for Backend Engineer. Complete it in the dashboard"),
        ):
            self.assertIn(expected, text)
        self.assertEqual(application_tracker.update_offset(), 15)

    def test_failed_telegram_reply_does_not_block_the_next_update(self) -> None:
        reply = MagicMock(side_effect=RuntimeError("down"))
        with self.assertLogs(level="ERROR"):
            self._telegram({"text": POST + " " * 5 + "x" * 60}, {"text": POST * 2},
                           send_text=reply)
        self.assertEqual(reply.call_count, 2 * 4)
        self.assertEqual(application_tracker.update_offset(), 12)

    def test_telegram_import_survives_crashes_without_a_second_job(self) -> None:
        class Crash(BaseException):
            """Like a killed process: no handler may tidy up."""

        update = {
            "update_id": 5, "message": {
                "chat": {"id": 111}, "caption": "Notes",
                "document": {"file_id": "doc", "file_name": "jobs.md"},
            },
        }
        jobs = "".join(
            f"## Python Developer {number}\nCompany: Acme Labs\nLocation: Pune\n\n"
            for number in range(1, 4)
        ).encode()
        with patch.multiple(
            notifier,
            get_credentials=MagicMock(return_value=("123:token", "111")),
            fetch_updates=MagicMock(return_value=[update]),
            send_text=MagicMock(), download_file=MagicMock(),
        ):
            # Killed between storing the message and its offset: sent again, stored once.
            with patch.object(application_tracker, "_record_update", side_effect=Crash):
                with self.assertRaises(Crash):
                    application_tracker.process_telegram_commands()
            application_tracker.process_telegram_commands()
            self.assertEqual(len(job_import.list_imports()), 1)

            # Killed during the download, then while adding the second job.
            notifier.download_file.side_effect = [Crash, jobs]
            with self.assertRaises(Crash):
                job_import.telegram_step()
            self.assertFalse(job_import.telegram_step())
            job_import.recover_telegram()
            add = job_import._add_job

            def add_then_crash(item: dict, fields: dict) -> tuple:
                result = add(item, fields)
                if item["part"] == 1:
                    raise Crash
                return result

            with patch.object(job_import, "_add_job", side_effect=add_then_crash):
                with self.assertRaises(Crash):
                    job_import.telegram_step()
            notifier.send_text.assert_not_called()

            job_import.recover_telegram()
            # Killed right after the answer: it may come twice, the jobs may not.
            notifier.send_text.side_effect = [Crash, None]
            job_import.telegram_step()
            with self.assertRaises(Crash):
                job_import.telegram_step()
            job_import.telegram_step()
            job_import.telegram_step()
            self.assertEqual(notifier.send_text.call_count, 2)
            self.assertEqual(notifier.send_text.call_args.args[0].count("Added: "), 3)
        self.assertEqual(self._rows("SELECT COUNT(*) FROM market_jobs"), [(3,)])
        self.assertEqual(
            self._rows("SELECT part, status, replied FROM job_imports ORDER BY part"),
            [(0, "added", 1), (1, "added", 1), (2, "added", 1)],
        )

    def test_import_thread_recovers_its_rows_and_outlives_errors(self) -> None:
        class Stop(BaseException):
            pass

        job_import.queue_telegram(5, {"text": POST})
        with sqlite3.connect(dedupe.DATABASE_PATH) as connection:
            connection.execute("UPDATE job_imports SET status = 'processing'")
        job_import.time.sleep.side_effect = [None, Stop]
        real = job_import.telegram_step
        failures = [sqlite3.OperationalError("locked")]

        def step() -> bool:
            if failures:
                raise failures.pop()
            return real()

        with (
            patch.object(notifier, "send_text") as send,
            patch.object(job_import, "telegram_step", side_effect=step),
            self.assertLogs(level="ERROR"),
            self.assertRaises(Stop),
        ):
            job_import.run_telegram_imports()
        send.assert_called_once()
        self.assertEqual(job_import.list_imports()[0]["status"], "added")

    def test_dashboard_can_retry_a_failed_telegram_file(self) -> None:
        message = {"document": {"file_id": "doc", "file_name": "job.txt"}}
        sent = self._telegram(
            message, download_file=MagicMock(side_effect=RuntimeError("down"))
        )
        self.assertIn("did not hand over", sent[0][0])
        import_id = job_import.list_imports()[0]["import_id"]
        job_import.retry_import(import_id)
        with patch.multiple(
            notifier, download_file=MagicMock(return_value=POST.encode()),
            send_text=MagicMock(),
        ):
            job_import.process_import(import_id)
            self.assertFalse(job_import.telegram_step())
            notifier.send_text.assert_not_called()
        self.assertEqual(job_import.get_import(import_id)["status"], "added")
        stored = next(self.files.glob("*.txt"))
        self.assertEqual(stat.S_IMODE(stored.stat().st_mode), 0o600)


    def test_telegram_download_is_bounded_and_hides_the_token(self) -> None:
        info = MagicMock(json=lambda: {"ok": True, "result": {"file_path": "photos/a.jpg"}})
        file = MagicMock(status_code=200, iter_content=lambda _size: [b"abc", b"def"])
        file.__enter__.return_value = file
        with patch.object(
            notifier, "get_credentials", return_value=("123:secret", "111")
        ):
            with patch.object(notifier.requests, "get", side_effect=[info, file]) as get:
                self.assertEqual(notifier.download_file("id"), b"abcdef")
            self.assertEqual(
                get.call_args.args[0],
                "https://api.telegram.org/file/bot123:secret/photos/a.jpg",
            )
            self.assertFalse(get.call_args.kwargs["allow_redirects"])
            moved = MagicMock(status_code=302)
            moved.__enter__.return_value = moved
            escape = MagicMock(json=lambda: {"result": {"file_path": "../a"}})
            error = requests.ConnectionError("https://api.telegram.org/bot123:secret/")
            for responses, limit in (
                ([info, file], 5), ([info, moved], 99), ([escape], 99), ([error], 99),
            ):
                with (
                    patch.object(notifier.requests, "get", side_effect=responses),
                    patch.object(notifier, "MAX_DOWNLOAD_BYTES", limit),
                    self.assertRaises(RuntimeError) as failure,
                ):
                    notifier.download_file("id")
                self.assertNotIn("secret", str(failure.exception))


if __name__ == "__main__":
    unittest.main()
