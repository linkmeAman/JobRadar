"""Tests for resume-driven job ranking."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from job_radar import matcher, resume_profile
from job_radar.sources.common import infer_remote_restriction, remote_restriction


class MatcherTests(unittest.TestCase):
    def test_profile_extracts_backend_skills_and_roles(self) -> None:
        profile = resume_profile.build_profile(
            "Backend engineer with Python, Go, FastAPI, AWS, Docker and Linux.",
            source_path=Path("resume.pdf"),
            source_hash="test",
        )
        self.assertIn("python", profile["skills"])
        self.assertIn("go", profile["skills"])
        self.assertIn("golang backend engineer", profile["roles"])

    def test_career_page_locations_decide_eligibility(self) -> None:
        cases = {
            ("San Francisco, CA", False): False,
            ("Bengaluru", False): True,
            ("Remote - Germany", True): False,
            ("Remote - India", True): True,
            ("Remote, APAC", True): True,
            ("Remote", True): True,
        }
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "location": location,
                    "is_remote": remote,
                    "remote_restriction": remote_restriction(location),
                }
                for location, remote in cases
            ]
        )
        evaluated = matcher.evaluate_jobs(
            jobs,
            {"skills": []},
            minimum_score=1,
            allowed_countries=["India"],
            allow_global_remote=True,
        )
        self.assertEqual(list(evaluated["country_eligible"]), list(cases.values()))

    def test_profile_does_not_read_the_verb_go_as_golang(self) -> None:
        profile = resume_profile.build_profile(
            "Python engineer. Led go-live and helped teams go above targets.",
            source_path=Path("resume.pdf"),
            source_hash="test",
        )
        self.assertNotIn("go", profile["skills"])
        self.assertNotIn("golang backend engineer", profile["roles"])

    def test_application_resume_prefers_override_then_first_existing_file(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            first = Path(directory) / "first.pdf"
            second = Path(directory) / "second.pdf"
            second.write_bytes(b"second")
            missing = str(Path(directory) / "missing.pdf")
            with patch.dict("os.environ", {resume_profile.APPLICATION_RESUME_ENV: ""}):
                self.assertEqual(
                    resume_profile.application_resume_path([missing, str(second)]),
                    second,
                )
            first.write_bytes(b"first")
            with patch.dict(
                "os.environ", {resume_profile.APPLICATION_RESUME_ENV: str(first)}
            ):
                self.assertEqual(
                    resume_profile.application_resume_path([str(second)]), first
                )
            with patch.dict("os.environ", {resume_profile.APPLICATION_RESUME_ENV: missing}):
                with self.assertRaises(RuntimeError):
                    resume_profile.application_resume_path([str(second)])

    def test_profile_normalizes_split_aws_text(self) -> None:
        profile = resume_profile.build_profile(
            "Backend engineer with A WS, Python and Docker.",
            source_path=Path("resume.pdf"),
            source_hash="test",
        )
        self.assertIn("aws", profile["skills"])
        self.assertEqual(profile["version"], resume_profile.PROFILE_VERSION)

    def test_profile_uses_the_shared_taxonomy_on_original_case_text(self) -> None:
        profile = resume_profile.build_profile(
            "Built PHP and Next.js apps behind Nginx with systemd units, "
            "WebSockets, RBAC, Pydantic models and Kubernetes.",
            source_path=Path("resume.pdf"),
            source_hash="test",
        )
        for term in (
            "php", "next.js", "nginx", "systemd", "websocket", "rbac",
            "pydantic", "kubernetes",
        ):
            self.assertIn(term, profile["skills"])
        self.assertNotIn("aws", profile["skills"])
        self.assertIn("platform engineer", profile["roles"])
        self.assertEqual(
            set(profile), {"version", "source_path", "source_hash", "updated_at",
                           "roles", "skills"},
        )

    def test_go_live_and_go_above_do_not_score_as_go(self) -> None:
        profile = {"skills": ["go"]}
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "description": "Own the go-live and go above and beyond.",
                },
                {
                    "title": "Backend Engineer",
                    "description": "Go-live readiness. Pokemon go fans welcome.",
                },
                {"title": "Backend Engineer", "description": "Services in Go."},
                {"title": "Backend Engineer", "description": "Golang services."},
                {"title": "Go Backend Engineer", "description": "APIs"},
            ]
        )
        evaluated = matcher.evaluate_jobs(jobs, profile, minimum_score=1)
        scores = evaluated["match_score"].tolist()

        self.assertEqual(scores[0], 8)
        self.assertEqual(scores[1], 8)
        self.assertEqual(scores[2], 9)
        self.assertEqual(scores[3], 9)
        self.assertEqual(scores[4], 11)
        self.assertNotIn("go", evaluated.iloc[0]["match_reasons"].split(", "))
        self.assertIn("go", evaluated.iloc[2]["match_reasons"].split(", "))

    def test_feedback_aliases_use_the_shared_taxonomy(self) -> None:
        jobs = pd.DataFrame(
            [
                {"title": "Backend Engineer", "description": "Python and Go"},
                {"title": "Backend Engineer", "description": "We go above targets"},
            ]
        )
        evaluated = matcher.evaluate_jobs(
            jobs,
            {"skills": ["python"]},
            minimum_score=1,
            feedback={"preferred_skills": ["golang", "event driven"]},
        )
        self.assertIn("feedback +1", evaluated.iloc[0]["match_reasons"])
        self.assertNotIn("feedback", evaluated.iloc[1]["match_reasons"])
        self.assertTrue(matcher._has_term("Event-driven, EVENT DRIVEN", "event driven"))

    def test_read_only_profile_refresh_does_not_write_cache(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            resume = Path(directory) / "resume.pdf"
            cache = Path(directory) / "profile.json"
            resume.write_bytes(b"placeholder")
            with patch(
                "job_radar.resume_profile._extract_text",
                return_value="Python backend engineer",
            ):
                profile = resume_profile.load_or_refresh(
                    str(resume), str(cache), write_cache=False
                )

            self.assertIn("python", profile["skills"])
            self.assertFalse(cache.exists())

    def test_backend_job_ranks_above_unrelated_job(self) -> None:
        profile = {"skills": ["python", "go", "fastapi", "aws", "docker"]}
        jobs = pd.DataFrame(
            [
                {
                    "title": "Python Backend Engineer",
                    "description": "FastAPI, AWS, Docker and Go services",
                    "is_remote": True,
                },
                {
                    "title": "Sales Associate",
                    "description": "Customer outreach and account management",
                    "is_remote": False,
                },
            ]
        )
        matched = matcher.filter_and_rank(jobs, profile, minimum_score=5)
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched.iloc[0]["title"], "Python Backend Engineer")
        self.assertIn("backend", matched.iloc[0]["match_reasons"])

    def test_excludes_mismatched_title_and_excessive_experience(self) -> None:
        profile = {"skills": ["python", "fastapi", "aws"]}
        jobs = pd.DataFrame(
            [
                {
                    "title": "Frontend Engineer",
                    "description": "Python and AWS",
                    "country": "India",
                },
                {
                    "title": "Backend Engineer",
                    "description": "Requires 8+ years of experience with Python",
                    "country": "India",
                },
                {
                    "title": "Backend Engineer",
                    "description": "3+ years of experience with Python and FastAPI",
                    "country": "India",
                },
            ]
        )
        matched = matcher.filter_and_rank(
            jobs,
            profile,
            minimum_score=6,
            excluded_title_terms=["frontend"],
            maximum_required_years=5,
            allowed_countries=["India"],
        )
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched.iloc[0]["title"], "Backend Engineer")

    def test_excludes_senior_title_even_with_strong_skill_overlap(self) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Senior Backend Engineer",
                    "description": "Python, FastAPI, AWS and Docker",
                    "country": "India",
                },
                {
                    "title": "Backend Engineer",
                    "description": "Python, FastAPI, AWS and Docker",
                    "country": "India",
                },
            ]
        )
        evaluated = matcher.evaluate_jobs(
            jobs,
            {"skills": ["python", "fastapi", "aws", "docker"]},
            minimum_score=1,
            allowed_countries=["India"],
            excluded_seniority_title_terms=["senior", "lead"],
        )
        self.assertEqual(
            evaluated.loc[0, "exclusion_reason"], "seniority title: senior"
        )
        self.assertTrue(bool(evaluated.loc[1, "matched"]))

    def test_parses_experience_ranges_in_titles_and_exp_variants(self) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Developer (8 to 11 Years)",
                    "description": "Python and FastAPI",
                },
                {
                    "title": "Backend Developer (3–5 Years)",
                    "description": "Python and FastAPI",
                },
                {
                    "title": "Backend Engineer",
                    "description": "Requires 4+ yrs exp with Python",
                },
            ]
        )
        evaluated = matcher.evaluate_jobs(
            jobs,
            {"skills": ["python", "fastapi"]},
            minimum_score=1,
            maximum_required_years=5,
        )
        self.assertEqual(evaluated.loc[0, "required_experience"], 11)
        self.assertEqual(evaluated.loc[1, "required_experience"], 5)
        self.assertEqual(evaluated.loc[2, "required_experience"], 4)
        self.assertFalse(bool(evaluated.loc[0, "matched"]))
        self.assertTrue(bool(evaluated.loc[1, "matched"]))
        self.assertTrue(bool(evaluated.loc[2, "matched"]))

    def test_excludes_non_remote_job_outside_allowed_country(self) -> None:
        profile = {"skills": ["python", "fastapi"]}
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "description": "Python and FastAPI",
                    "country": "United States",
                    "is_remote": False,
                }
            ]
        )
        matched = matcher.filter_and_rank(
            jobs,
            profile,
            minimum_score=1,
            allowed_countries=["India"],
        )
        self.assertTrue(matched.empty)

    def test_explain_fields_cover_score_experience_country_and_exclusion(self) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "description": "Requires 7 years of experience with Python",
                    "country": "United States",
                    "is_remote": False,
                }
            ]
        )
        evaluated = matcher.evaluate_jobs(
            jobs,
            {"skills": ["python"]},
            minimum_score=6,
            maximum_required_years=5,
            allowed_countries=["India"],
        )
        row = evaluated.iloc[0]
        self.assertEqual(row["required_experience"], 7)
        self.assertFalse(row["country_eligible"])
        self.assertEqual(row["exclusion_reason"], "requires 7 years")
        self.assertFalse(row["matched"])

    def test_feedback_adjusts_score_without_hard_filtering(self) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "company": "Acme",
                    "description": "Python and FastAPI",
                }
            ]
        )
        normal = matcher.evaluate_jobs(
            jobs, {"skills": ["python", "fastapi"]}, minimum_score=1
        )
        adjusted = matcher.evaluate_jobs(
            jobs,
            {"skills": ["python", "fastapi"]},
            minimum_score=1,
            feedback={
                "preferred_skills": ["python", "fastapi"],
                "penalized_companies": ["acme"],
            },
        )
        self.assertEqual(
            adjusted.iloc[0]["match_score"],
            normal.iloc[0]["match_score"] - 1,
        )
        self.assertIn("feedback", adjusted.iloc[0]["match_reasons"])

    def test_skill_matching_does_not_count_substrings(self) -> None:
        jobs = pd.DataFrame(
            [{"title": "Backend Engineer", "description": "NoSQL datastore"}]
        )
        evaluated = matcher.evaluate_jobs(
            jobs, {"skills": ["sql"]}, minimum_score=1
        )
        self.assertNotIn("sql", evaluated.iloc[0]["match_reasons"])

        profile = resume_profile.build_profile(
            "Built NoSQL services", Path("resume.pdf"), "test"
        )
        self.assertNotIn("sql", profile["skills"])

    def test_remote_region_restriction_is_country_checked(self) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "description": "Python and FastAPI",
                    "is_remote": True,
                    "remote_restriction": "United States",
                }
            ]
        )
        evaluated = matcher.evaluate_jobs(
            jobs,
            {"skills": ["python", "fastapi"]},
            minimum_score=1,
            allowed_countries=["India"],
        )
        self.assertFalse(evaluated.iloc[0]["country_eligible"])
        self.assertIn(
            "country not allowed",
            evaluated.iloc[0]["exclusion_reason"],
        )

    def test_global_remote_accepts_worldwide_restrictions_when_enabled(
        self,
    ) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "description": "Python and FastAPI",
                    "location": "Remote - Worldwide",
                    "is_remote": True,
                    "remote_restriction": "Worldwide",
                }
            ]
        )
        evaluated = matcher.evaluate_jobs(
            jobs,
            {"skills": ["python", "fastapi"]},
            minimum_score=1,
            allowed_countries=["India"],
            allow_global_remote=True,
        )
        row = evaluated.iloc[0]
        self.assertTrue(bool(row["country_eligible"]))
        self.assertEqual(row["country_eligibility"], "remote restriction: Worldwide")
        self.assertTrue(bool(row["matched"]))

    def test_global_remote_keeps_foreign_region_restrictions_ineligible(
        self,
    ) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "description": "Python and FastAPI",
                    "location": "Remote - United States",
                    "is_remote": True,
                    "remote_restriction": "United States",
                }
            ]
        )
        evaluated = matcher.evaluate_jobs(
            jobs,
            {"skills": ["python", "fastapi"]},
            minimum_score=1,
            allowed_countries=["India"],
            allow_global_remote=True,
        )
        row = evaluated.iloc[0]
        self.assertFalse(bool(row["country_eligible"]))
        self.assertIn("country not allowed", row["exclusion_reason"])

    def test_experience_describes_the_candidate_not_the_employer(self) -> None:
        for text, years in (
            ("Our company has 10 years of experience. You need 3 years of experience", 3),
            ("Requires 8 years of Python experience", 8),
            ("5+ years of professional software development experience", 5),
            ("2 yrs exp", 2),
            ("We have offices in 9 countries", None),
        ):
            with self.subTest(text=text):
                self.assertEqual(matcher._required_years(text), years)

    def test_refused_relocation_is_not_an_offer(self) -> None:
        for text, offered in (
            ("No visa sponsorship or relocation assistance is available", False),
            ("We are unable to provide visa sponsorship", False),
            ("Relocation is not provided", False),
            ("Visa sponsorship and relocation provided", True),
            ("No degree needed. Relocation support available", True),
        ):
            with self.subTest(text=text):
                row = pd.Series({"description": text})
                self.assertEqual(matcher._relocation_signal(row), offered)

    def test_relocation_signal_allows_foreign_hybrid_or_onsite_job(self) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer (Hybrid)",
                    "description": (
                        "Python and FastAPI. Visa sponsorship and relocation "
                        "assistance are available."
                    ),
                    "location": "New York, United States · Hybrid",
                    "is_remote": False,
                }
            ]
        )
        evaluated = matcher.evaluate_jobs(
            jobs,
            {"skills": ["python", "fastapi"]},
            minimum_score=1,
            allowed_countries=["India"],
            allow_relocation=True,
        )
        row = evaluated.iloc[0]
        self.assertTrue(bool(row["country_eligible"]))
        self.assertTrue(bool(row["matched"]))

    def test_foreign_hybrid_job_requires_relocation_signal(self) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer (Hybrid)",
                    "description": "Python and FastAPI",
                    "location": "New York, United States · Hybrid",
                    "is_remote": False,
                }
            ]
        )
        evaluated = matcher.evaluate_jobs(
            jobs,
            {"skills": ["python", "fastapi"]},
            minimum_score=1,
            allowed_countries=["India"],
            allow_relocation=True,
        )
        row = evaluated.iloc[0]
        self.assertFalse(bool(row["country_eligible"]))
        self.assertIn("country not allowed", row["exclusion_reason"])

    def test_india_hybrid_job_remains_eligible_without_relocation(self) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer (Hybrid)",
                    "description": "Python and FastAPI",
                    "location": "Bengaluru, India · Hybrid",
                    "is_remote": False,
                }
            ]
        )
        evaluated = matcher.evaluate_jobs(
            jobs,
            {"skills": ["python", "fastapi"]},
            minimum_score=1,
            allowed_countries=["India"],
            allow_relocation=True,
        )
        row = evaluated.iloc[0]
        self.assertTrue(bool(row["country_eligible"]))
        self.assertTrue(bool(row["matched"]))

    def test_remote_location_aliases_are_normalized(self) -> None:
        self.assertEqual(
            infer_remote_restriction("Remote (U.S.)"), "United States"
        )
        self.assertEqual(
            infer_remote_restriction("Remote - UK"), "United Kingdom"
        )

    def test_company_and_salary_preferences_exclude_jobs(self) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "company": "Blocked Technologies Ltd",
                    "description": "Python and FastAPI",
                    "max_amount": 90000,
                },
                {
                    "title": "Backend Engineer",
                    "company": "Allowed Labs",
                    "description": "Python and FastAPI",
                    "max_amount": 120000,
                },
            ]
        )
        evaluated = matcher.evaluate_jobs(
            jobs,
            {"skills": ["python", "fastapi"]},
            minimum_score=1,
            company_blacklist=["Blocked Technologies"],
            company_allowlist=["Allowed Labs"],
            minimum_salary=100000,
        )
        self.assertEqual(evaluated.iloc[0]["exclusion_reason"], "company blacklisted")
        self.assertTrue(bool(evaluated.iloc[1]["matched"]))
