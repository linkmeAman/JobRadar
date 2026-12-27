"""Offline tests for verified-facts resume tailoring and its packet integration."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import yaml

from job_radar import application_packets, dedupe, market, playwright_backend
from job_radar import resume_builder as rb
from job_radar.web import server

JOB_DESCRIPTION = (
    "Requirements:\n- Strong Python and FastAPI experience\n- PostgreSQL\n"
    "Nice to have:\n- Kubernetes\n- Go\n"
    "You will build reliable payment APIs with a small, friendly platform team."
)


def facts_data(**overrides) -> dict:
    data = {
        "version": 1,
        "person": {
            "name": "Ada Lovelace",
            "email": "ada@example.test",
            "phone": "+91 90000 00000",
            "location": "Bengaluru, India",
        },
        "headline": "Backend Engineer",
        "summary": {"text": "Backend engineer with 2 years of experience.", "verified": True},
        "skills": ["Linux", "Docker", "Python", "FastAPI", "PostgreSQL", "Go"],
        "experience": [
            {
                "title": "Backend Engineer",
                "company": "Example Payments",
                "start": "2023-01",
                "end": "present",
                "bullets": [
                    {"text": "Ran Linux hosts for the ledger team.", "verified": True},
                    {"text": "Built FastAPI services in Python for reconciliation.", "verified": True},
                    {"text": "Tuned PostgreSQL queries for the ledger API.", "verified": True},
                    {"text": "Moved batch jobs to Go workers in Docker.", "verified": True},
                    {"text": "Wrote Python scripts for Python data checks in Python.", "verified": True},
                    {"text": "Led a Kubernetes migration.", "verified": False},
                ],
            }
        ],
        "projects": [
            {
                "name": "Job Radar",
                "bullets": [{"text": "Wrote a Python job-discovery service.", "verified": True}],
            }
        ],
        "education": [
            {"degree": "B.Tech, Computer Science", "school": "Example Institute", "start": "2018-08", "end": "2022-05"}
        ],
    }
    data.update(overrides)
    return data


class ResumeBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.facts_path = self.root / "facts.yaml"
        self.write_facts(facts_data())
        self.requirements = [
            (item["normalized_term"], item["requirement_type"])
            for item in market.extract_requirements(JOB_DESCRIPTION)
        ]

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def write_facts(self, data: dict) -> None:
        self.facts_path.write_text(yaml.safe_dump(data), encoding="utf-8")

    def facts(self) -> rb.Facts:
        return rb.load_facts(self.facts_path)

    def test_only_verified_lines_are_loaded(self) -> None:
        facts = self.facts()
        texts = [bullet.text for bullet in facts.experience[0].bullets]
        self.assertNotIn("Led a Kubernetes migration.", texts)
        self.assertEqual(facts.unverified, 1)

    def test_structural_problems_are_rejected(self) -> None:
        cases = {
            "version": facts_data(version=2),
            "email": facts_data(person={"name": "Ada", "email": "not-an-email"}),
            "future": facts_data(experience=[{"title": "Engineer", "start": "2999-01", "bullets": []}]),
            "order": facts_data(experience=[{"title": "Engineer", "start": "2024-05", "end": "2023-01", "bullets": []}]),
            "month": facts_data(experience=[{"title": "Engineer", "start": "2024-13", "bullets": []}]),
        }
        for label, data in cases.items():
            with self.subTest(label=label):
                self.write_facts(data)
                with self.assertRaises(rb.FactsError):
                    self.facts()

    def test_lint_blocks_hype_placeholders_and_inflated_years(self) -> None:
        data = facts_data(
            headline="World-class backend ninja",
            summary={"text": "Engineer with 9 years of experience.", "verified": True},
        )
        data["experience"][0]["bullets"].append(
            {"text": "Cut latency by XX% using Fastapi.", "verified": True}
        )
        self.write_facts(data)
        findings = rb.lint_facts(self.facts())
        errors = " | ".join(item.message for item in findings if item.severity == "error")
        warnings = " | ".join(item.message for item in findings if item.severity == "warning")

        self.assertIn("World-class", errors)
        self.assertIn("XX%", errors)
        self.assertIn("claims 9 years", errors)
        self.assertIn("write 'FastAPI', not 'Fastapi'", warnings)

    def test_skills_need_a_verified_bullet_or_their_own_verification(self) -> None:
        data = facts_data(skills=["Python", "Kafka", "Agile", {"name": "Linux", "verified": True}])
        data["experience"][0]["bullets"] = [
            {"text": "Built FastAPI services in Python.", "verified": True},
            {"text": "Ran Kafka consumers.", "verified": False},
        ]
        self.write_facts(data)
        facts = self.facts()

        self.assertEqual(rb.supported_skills(facts), (["Python", "Linux"], ["Kafka", "Agile"]))
        self.assertEqual(rb.tailor(facts, [], "").skills, ["Python", "Linux"])
        warnings = [item.message for item in rb.lint_facts(facts) if item.severity == "warning"]
        self.assertEqual(
            sum("left out because no verified bullet" in item for item in warnings), 1
        )
        self.assertTrue(any("Kafka, Agile" in item for item in warnings))

    def test_no_verified_bullets_blocks_and_hides_empty_roles(self) -> None:
        data = facts_data()
        for entry in data["experience"] + data["projects"]:
            for bullet in entry["bullets"]:
                bullet["verified"] = False
        self.write_facts(data)
        facts = self.facts()
        errors = [item.message for item in rb.lint_facts(facts) if item.severity == "error"]
        tailored = rb.tailor(facts, self.requirements, JOB_DESCRIPTION)

        self.assertTrue(any("no verified bullets yet" in item for item in errors))
        self.assertEqual(tailored.experience, [])
        self.assertEqual(tailored.projects, [])
        self.assertEqual(tailored.skills, [])

    def test_tailoring_selects_and_orders_but_never_adds_claims(self) -> None:
        tailored = rb.tailor(self.facts(), self.requirements, JOB_DESCRIPTION)
        text = rb.resume_text(tailored)

        self.assertEqual(tailored.skills[:3], ["Python", "FastAPI", "PostgreSQL"])
        self.assertNotIn("Kubernetes", text)
        self.assertEqual(tailored.coverage["not_in_facts"], ["Kubernetes"])
        self.assertIn("Python", tailored.coverage["shown"])
        bullets = [bullet.text for bullet in tailored.experience[0].bullets]
        self.assertEqual(bullets[0], "Built FastAPI services in Python for reconciliation.")
        self.assertLessEqual(len(bullets), rb.DEFAULTS["max_bullets_per_role"])
        verified = {bullet.text for entry in self.facts().experience for bullet in entry.bullets}
        self.assertTrue(set(bullets) <= verified)

    def test_keyword_cap_skips_stuffed_bullets_once_minimum_is_met(self) -> None:
        tailored = rb.tailor(
            self.facts(), self.requirements, JOB_DESCRIPTION,
            {"max_keyword_mentions": 2, "max_bullets_per_role": 5},
        )
        bullets = [bullet.text for bullet in tailored.experience[0].bullets]
        self.assertNotIn("Wrote Python scripts for Python data checks in Python.", bullets)
        self.assertGreaterEqual(len(bullets), rb.DEFAULTS["min_bullets_per_role"])

    def test_text_copied_from_the_job_ad_is_flagged(self) -> None:
        data = facts_data()
        data["experience"][0]["bullets"].append({
            "text": "Helped build reliable payment APIs with a small, friendly platform team.",
            "verified": True,
        })
        self.write_facts(data)
        tailored = rb.tailor(
            self.facts(), self.requirements, JOB_DESCRIPTION, {"max_bullets_per_role": 6}
        )
        self.assertTrue(any("word for word" in item.message for item in tailored.findings))

    def test_pdf_is_deterministic_and_survives_text_extraction(self) -> None:
        tailored = rb.tailor(self.facts(), self.requirements, JOB_DESCRIPTION)
        first, second = self.root / "one.pdf", self.root / "two.pdf"
        rb.render_pdf(tailored, first)
        rb.render_pdf(tailored, second)

        self.assertEqual(first.read_bytes(), second.read_bytes())
        self.assertEqual(rb.check_pdf(first, tailored, max_pages=2), [])
        self.assertEqual(stat.S_IMODE(first.stat().st_mode), 0o600)
        errors = [item.message for item in rb.check_pdf(first, tailored, max_pages=0)]
        self.assertTrue(any("limit is 0" in item for item in errors))

    def test_dates_read_naturally(self) -> None:
        text = rb.resume_text(rb.tailor(self.facts(), [], ""))
        self.assertIn("Jan 2023 - Present", text)
        self.assertIn("Aug 2018 - May 2022", text)

    def test_unsupported_characters_fail_instead_of_rendering_garbage(self) -> None:
        data = facts_data()
        data["experience"][0]["bullets"].append({"text": "Shipped ☃ tooling.", "verified": True})
        self.write_facts(data)
        tailored = rb.tailor(self.facts(), [], "", {"max_bullets_per_role": 10})
        with self.assertRaises(rb.FactsError):
            rb.render_pdf(tailored, self.root / "bad.pdf")


class TailoredPacketTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary_directory.name)
        self.original_path = dedupe.DATABASE_PATH
        dedupe.DATABASE_PATH = self.root / "jobs.db"
        job = market.add_action_scores(pd.DataFrame([{
            "title": "Backend Engineer (Remote)", "company": "Acme",
            "site": "ats:greenhouse", "job_url": "https://boards.greenhouse.io/acme/jobs/9",
            "description": JOB_DESCRIPTION, "country_eligible": True,
            "required_experience": 2, "match_score": 12, "matched": True,
        }]))
        dedupe.filter_new(job)
        market.persist_evaluated(job, 1)
        self.job_id = dedupe.job_id_for(job.iloc[0])
        self.facts_path = self.root / "facts.yaml"
        self.facts_path.write_text(yaml.safe_dump(facts_data()), encoding="utf-8")
        self.tailoring = {
            "enabled": True,
            "facts_path": str(self.facts_path),
            "output_path": str(self.root / "tailored"),
        }

    def tearDown(self) -> None:
        dedupe.DATABASE_PATH = self.original_path
        self.temporary_directory.cleanup()

    def packet(self) -> dict:
        with patch("job_radar.application_packets.document_library.active_keywords", return_value=[]):
            return application_packets.create_packet(
                self.job_id, [], tailoring=self.tailoring
            )

    def confirm(self, packet: dict) -> dict:
        items = [
            {**item, "confirmed": True}
            for item in packet["items"]
            if item["evidence_status"] == "supported"
        ]
        return application_packets.update_packet(packet["packet_id"], {"items": items})

    def test_packet_pins_the_tailored_resume_and_uses_it_as_evidence(self) -> None:
        packet = self.packet()
        path = Path(packet["resume_path"])
        items = {item["normalized_term"]: item for item in packet["items"]}

        self.assertTrue(path.is_relative_to(self.root / "tailored" / self.job_id))
        self.assertEqual(path.name, "Ada-Lovelace-Resume.pdf")
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), packet["resume_hash"])
        self.assertTrue(packet["resume_version"].startswith("tailored-"))
        self.assertEqual(items["python"]["evidence_status"], "supported")
        self.assertNotEqual(items["kubernetes"]["evidence_status"], "supported")
        self.assertEqual(packet["resume_checks"]["coverage"]["not_in_facts"], ["Kubernetes"])
        report = json.loads(path.with_name("report.json").read_text(encoding="utf-8"))
        self.assertEqual(report["resume_hash"], packet["resume_hash"])

    def test_unchanged_facts_reuse_the_same_file_and_packet(self) -> None:
        first = self.packet()
        second = self.packet()
        self.assertEqual(first["packet_id"], second["packet_id"])
        self.assertEqual(first["resume_hash"], second["resume_hash"])

    def test_evidence_cites_a_bullet_before_the_skills_line(self) -> None:
        items = {item["normalized_term"]: item for item in self.packet()["items"]}
        self.assertEqual(
            items["fastapi"]["evidence_excerpt"],
            "Built FastAPI services in Python for reconciliation.",
        )
        self.assertEqual(items["fastapi"]["display_name"], "FastAPI")

    def test_packet_reports_clean_title_and_approval_blockers(self) -> None:
        packet = self.packet()
        self.assertEqual(packet["display_title"], "Backend Engineer")
        self.assertTrue(
            any("confirm or downgrade" in item for item in packet["approval_problems"])
        )
        self.assertEqual(
            self.confirm(packet)["approval_problems"], [],
        )

    def test_failed_resume_checks_block_approval(self) -> None:
        self.tailoring["max_pages"] = 0
        packet = self.confirm(self.packet())
        with self.assertRaisesRegex(ValueError, "tailored resume check failed"):
            application_packets.approve_packet(packet["packet_id"], {})

    def test_missing_facts_file_is_an_explicit_error(self) -> None:
        self.facts_path.unlink()
        with self.assertRaisesRegex(ValueError, "facts file not found"):
            self.packet()

    def test_download_serves_only_the_pinned_file(self) -> None:
        packet = self.packet()
        config = {"resume": {"paths": []}, "resume_tailoring": self.tailoring}
        with patch.object(server.main, "load_config", return_value=config):
            name, content = server._packet_resume(packet["packet_id"])
            self.assertEqual(name, "Ada-Lovelace-Resume.pdf")
            self.assertEqual(hashlib.sha256(content).hexdigest(), packet["resume_hash"])

            Path(packet["resume_path"]).write_bytes(b"tampered")
            with self.assertRaisesRegex(ValueError, "changed"):
                server._packet_resume(packet["packet_id"])

            outside = self.root / "elsewhere.pdf"
            outside.write_bytes(b"other")
            connection = sqlite3.connect(dedupe.DATABASE_PATH)
            try:
                connection.execute(
                    "UPDATE application_packets SET resume_path=?", (str(outside),)
                )
                connection.commit()
            finally:
                connection.close()
            with self.assertRaisesRegex(ValueError, "outside the allowed"):
                server._packet_resume(packet["packet_id"])

    def test_browser_backend_uploads_the_pinned_tailored_file(self) -> None:
        packet = self.packet()
        candidate = {"resume": str(self.root / "default.pdf")}
        with patch.object(playwright_backend, "_candidate", return_value=candidate):
            settings = {"playwright": {"evidence_path": str(self.root / "evidence")}}
            item = {"job_id": self.job_id, "attempts": 1, "packet": packet}

            def stop_before_browser(*_args):
                raise RuntimeError("browser should not launch in this test")

            with patch.object(
                playwright_backend, "_attempt_paths", side_effect=stop_before_browser
            ):
                with self.assertRaisesRegex(RuntimeError, "browser should not launch"):
                    playwright_backend.submit_playwright(item, settings)
        self.assertEqual(candidate["resume"], packet["resume_path"])


SAMPLE_RESUME_TEXT = """Ada Lovelace
ada@example.test | +91 90000 00000 | github.com/ada-example
SUMMARY
Backend engineer building Python services.
EXPERIENCE
Backend Engineer Jan 2023 - Present
Example Payments, Bengaluru
• Built FastAPI services in Python for
reconciliation across teams.
• Tuned PostgreSQL queries.
Software Intern 06/2022 – 12/2022
Example Labs
- Wrote Go tooling.
PROJECTS
Job Radar
• Wrote a Python job-discovery service.
TECHNICAL SKILLS
Python, Go, FastAPI, PostgreSQL, Docker
EDUCATION
B.Tech, Computer Science 2018 - 2022
Example Institute
"""


class DraftFactsTests(unittest.TestCase):
    def test_draft_structures_text_and_marks_everything_unverified(self) -> None:
        data = rb.draft_facts(SAMPLE_RESUME_TEXT)

        self.assertEqual(data["person"]["name"], "Ada Lovelace")
        self.assertEqual(data["person"]["email"], "ada@example.test")
        self.assertEqual(data["person"]["links"], ["github.com/ada-example"])
        self.assertEqual(data["skills"], ["Python", "Go", "FastAPI", "PostgreSQL", "Docker"])
        first, second = data["experience"]
        self.assertEqual(
            (first["title"], first["company"], first["start"], first["end"]),
            ("Backend Engineer", "Example Payments, Bengaluru", "2023-01", "present"),
        )
        self.assertEqual(
            first["bullets"][0]["text"],
            "Built FastAPI services in Python for reconciliation across teams.",
        )
        self.assertEqual((second["start"], second["end"]), ("2022-06", "2022-12"))
        self.assertEqual(data["projects"][0]["name"], "Job Radar")
        self.assertEqual(data["education"][0]["school"], "Example Institute")
        bullets = [
            bullet
            for entry in data["experience"] + data["projects"]
            for bullet in entry.get("bullets", [])
        ]
        self.assertTrue(bullets)
        self.assertTrue(all(bullet["verified"] is False for bullet in bullets))
        self.assertFalse(data["summary"]["verified"])

    def test_written_draft_is_private_loadable_and_never_overwrites(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "private" / "facts.yaml"
            with patch(
                "job_radar.resume_profile._extract_text", return_value=SAMPLE_RESUME_TEXT
            ):
                counts = rb.write_draft(Path("resume.pdf"), destination)
                with self.assertRaisesRegex(rb.FactsError, "already exists"):
                    rb.write_draft(Path("resume.pdf"), destination)

            self.assertEqual(counts["experience_bullets"], 3)
            self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o600)
            facts = rb.load_facts(destination)
            self.assertEqual(facts.unverified, 6)  # 4 bullets, summary, education
            self.assertEqual(facts.education, ())
            self.assertTrue(all(not entry.bullets for entry in facts.experience))


    def test_latex_bullet_glyphs_and_wrapped_lines_are_grouped(self) -> None:
        text = (
            "Ada Lovelace\nada@example.test\nEXPERIENCE\n"
            "Backend Engineer Jan 2023 - Present\nExample Payments\n"
            "\x88Built FastAPI services in Python for the\n"
            "Ledger team and finance users.\n"
            "Tuned PostgreSQL queries for reports.\n"
            "\uf0b7 Moved batch jobs to\nGo workers.\n"
        )
        bullets = [
            item["text"] for item in rb.draft_facts(text)["experience"][0]["bullets"]
        ]
        self.assertEqual(bullets, [
            "Built FastAPI services in Python for the Ledger team and finance users.",
            "Tuned PostgreSQL queries for reports.",
            "Moved batch jobs to Go workers.",
        ])
