"""Tests for resume-driven job ranking."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import yaml

from job_radar import main, matcher, resume_profile
from job_radar.sources.common import infer_remote_restriction, remote_restriction


class MatcherTests(unittest.TestCase):
    def test_hn_job_seeker_exclusion_covers_stored_titles(self) -> None:
        titles = [
            "I'm Vexa, A Software Engineer focused on Python services",
            "Location: Riverton Remote: Yes Willing to relocate: Yes Technologies: Go",
            "SEEKING WORK | Backend Engineer | Python",
            "I am the founder of Orbitnest, we are hiring Backend Engineers",
            "We're Orbitnest | Backend Engineer | REMOTE",
        ]
        jobs = pd.DataFrame([
            {"title": title, "description": "Python", "site": "hn_whos_hiring"}
            for title in titles
        ])
        evaluated = matcher.evaluate_jobs(jobs, {"skills": ["python"]}, 1)
        self.assertEqual(
            list(evaluated["exclusion_reason"][:3]), ["job seeker post"] * 3
        )
        self.assertFalse(
            evaluated["exclusion_reason"][3:].eq("job seeker post").any()
        )
        other_site = jobs.iloc[:1].assign(site="linkedin", is_remote=True)
        self.assertTrue(
            matcher.evaluate_jobs(other_site, {"skills": ["python"]}, 1)
            ["matched"].all()
        )

    def test_ordinary_words_are_not_hn_places(self) -> None:
        for body in ("REMOTE. Contact us at Orbitnest", "You can work remote, join us"):
            self.assertEqual(
                matcher.hn_remote_status("Orbitnest | Backend Engineer", body), (True, None)
            )

    def test_title_with_a_primary_language_scores_as_a_developer_role(self) -> None:
        jobs = pd.DataFrame([
            {"title": "Orbitnest - Java/Kafka Developer", "site": "linkedin"},
            {"title": "Java Evangelist", "site": "linkedin"},
        ])
        profile = {"skills": ["java"], "primary_languages": ["java"]}
        self.assertEqual(
            list(matcher.evaluate_jobs(jobs, profile, 6)["match_score"]), [9, 3]
        )

    def test_hn_places_and_headline_work_mode_override_old_remote_flag(self) -> None:
        cases = [
            ("ONSITE | no remote", "Python services", False, False),
            ("Not remote", "Python services", False, False),
            ("ONSITE", "Python remote collaboration", False, False),
            ("HYBRID", "Python services", False, False),
            ("ONSITE | Bengaluru", "Python services", False, True),
            ("ONSITE", "Python services in India", False, True),
            ("ONSITE", "Python services; visa sponsorship available", False, True),
            ("ONSITE", "Python services; no relocation", False, False),
            ("REMOTE (EEA)", "Python services", True, False),
            ("Remote (Japan)", "Python services", True, False),
            ("Remote (US)", "Python services", True, False),
            ("REMOTE US/CAN", "Python services", True, False),
            ("Remote within Europe", "Python services", True, False),
            ("Switzerland, EU (Remote)", "Python services", True, False),
            ("100% Remote (Global)", "Python services", True, True),
            ("Remote (worldwide)", "Python services", True, True),
            ("REMOTE", "Python services", True, True),
            ("Remote (India)", "Python services", True, True),
            ("Remote (Full-time)", "Python services", True, True),
            ("Backend Engineer", "Remote within Europe", True, False),
            ("REMOTE | USA only", "Python services", True, False),
            ("Remote (US, India)", "Python services", True, True),
            ("REMOTE | Full-time only", "Python services", True, True),
            ("Backend Engineer", "REMOTE", True, True),
        ]
        jobs = pd.DataFrame([
            {"title": f"Orbitnest | Backend Engineer | {mode}",
             "description": body, "site": "hn_whos_hiring", "is_remote": True,
             "country": float("nan"), "remote_restriction": "Worldwide"}
            for mode, body, _, _ in cases
        ])
        evaluated = matcher.evaluate_jobs(
            jobs, {"skills": ["python"]}, 1, allowed_countries=["India"],
            allow_global_remote=True, allow_relocation=True,
        )
        self.assertEqual(list(evaluated["is_remote"]), [c[2] for c in cases])
        self.assertEqual(list(evaluated["country_eligible"]), [c[3] for c in cases])
        self.assertEqual(list(evaluated["matched"]), [c[3] for c in cases])

    def test_primary_languages_control_other_stack_titles(self) -> None:
        jobs = pd.DataFrame([
            {"title": title} for title in (
                "Java Backend Engineer", "Python Backend Engineer",
                "Java/Go Backend Engineer", "JavaScript Backend Engineer",
            )
        ])
        options = {"minimum_score": 1, "other_stack_title_terms": ["java", "python"]}
        java = matcher.evaluate_jobs(
            jobs, {"skills": ["python", "java", "go"],
                   "primary_languages": ["java"]}, **options,
        )
        self.assertEqual(list(java["matched"]), [True, False, True, True])
        python = matcher.evaluate_jobs(
            jobs, {"skills": ["python", "java", "go"],
                   "primary_languages": ["python"]}, **options,
        )
        self.assertEqual(list(python["matched"]), [False, True, False, True])
        empty = matcher.evaluate_jobs(
            jobs.iloc[:1], {"skills": ["java"], "primary_languages": []}, **options,
        )
        self.assertEqual(empty.loc[0, "exclusion_reason"], "other stack: java")

    def test_hn_normalizes_numeric_and_missing_remote_without_changing_other_sites(
        self,
    ) -> None:
        for stored_remote in (1, 1.0, None, float("nan")):
            with self.subTest(stored_remote=stored_remote):
                jobs = pd.DataFrame([
                    {"title": "Backend Engineer | ONSITE", "site": "hn_whos_hiring",
                     "is_remote": stored_remote},
                    {"title": "Backend Engineer | REMOTE", "site": "hn_whos_hiring",
                     "is_remote": stored_remote},
                    {"title": "Backend Engineer | ONSITE", "site": "linkedin",
                     "is_remote": stored_remote},
                ])
                evaluated = matcher.evaluate_jobs(jobs, {"skills": []}, 1)
                self.assertEqual(list(evaluated["is_remote"][:2]), [False, True])
                if pd.isna(stored_remote):
                    self.assertTrue(pd.isna(evaluated.loc[2, "is_remote"]))
                else:
                    self.assertEqual(evaluated.loc[2, "is_remote"], stored_remote)
                self.assertEqual(list(evaluated["match_score"][:2]), [8, 9])

    def test_named_roles_score_eight_and_keep_hard_exclusions(self) -> None:
        jobs = pd.DataFrame([
            {"title": title} for title in (
                "Data Developer", "Full-stack Engineer", "Senior Data Engineer",
                "Data Engineer Trainer", "Metadata Developer",
            )
        ])
        evaluated = matcher.evaluate_jobs(
            jobs, {"skills": [], "named_roles": ["data engineer", "full stack developer"]},
            minimum_score=8, excluded_title_terms=["trainer"],
        )
        self.assertEqual(list(evaluated["matched"]), [True, True, False, False, False])
        self.assertEqual(list(evaluated["match_score"][:2]), [8, 8])
        self.assertEqual(evaluated.loc[0, "match_reasons"], "data engineer")
        self.assertEqual(evaluated.loc[2, "exclusion_reason"], "seniority title: senior")
        self.assertEqual(evaluated.loc[3, "exclusion_reason"], "excluded title: trainer")
        self.assertEqual(evaluated.loc[4, "exclusion_reason"], "off-target title")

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
                           "roles", "skills", "primary_languages", "named_roles",
                           "years_of_experience"},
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
        self.assertEqual(evaluated.loc[0, "required_experience"], 8)
        self.assertEqual(evaluated.loc[1, "required_experience"], 3)
        self.assertEqual(evaluated.loc[2, "required_experience"], 4)
        self.assertFalse(bool(evaluated.loc[0, "matched"]))
        self.assertTrue(bool(evaluated.loc[1, "matched"]))
        self.assertTrue(bool(evaluated.loc[2, "matched"]))

    def test_experience_ranges_use_the_lower_number(self) -> None:
        for text, required in (
            ("3-6 years experience", 3),
            ("3 to 8 yrs", 3),
            ("4-7 years", 4),
            ("6-9 years", 6),
            ("3-6 years experience; 2-8 years experience", 3),
            ("3-6 years experience; 4-5 years experience", 4),
            ("3-6 years experience; 6 years experience", 6),
            ("6 years experience; 3-6 years experience", 6),
        ):
            with self.subTest(text=text):
                self.assertEqual(matcher._required_years(text), required)

    def test_experience_above_the_owners_years_is_labelled_a_stretch(self) -> None:
        texts = {
            "Needs 3-6 years": (True, False),
            "Needs 4-7 years": (True, True),
            "Needs 4+ years of experience": (True, True),
            "Needs 6-9 years": (False, True),
        }
        evaluated = matcher.evaluate_jobs(
            pd.DataFrame([{"title": "Backend Engineer", "description": t} for t in texts]),
            {"skills": ["python"]}, minimum_score=1,
            maximum_required_years=5, years_of_experience=3,
        )
        for text, (_, row) in zip(texts, evaluated.iterrows(), strict=True):
            with self.subTest(text=text):
                self.assertEqual(
                    (bool(row["matched"]), "years stretch" in row["match_reasons"]),
                    texts[text],
                )
        self.assertIn("4+ years stretch", evaluated.loc[1, "match_reasons"])
        self.assertEqual(evaluated.loc[3, "exclusion_reason"], "requires 6 years")

    def test_member_of_technical_staff_is_a_software_engineer(self) -> None:
        titles = {
            "Member of Technical Staff": True,
            "Member of the Technical Staff, Backend": True,
            "MTS - Python": True,
            "MTS II": True,
            "Senior Member of Technical Staff": False,
            "Principal MTS": False,
            "Staff Engineer": False,
            "Staff Software Engineer": False,
            "Chief of Staff": False,
            "Member of Technical Staff, Sales": False,
        }
        evaluated = matcher.evaluate_jobs(
            pd.DataFrame([{"title": title, "description": ""} for title in titles]),
            {"skills": ["python"]}, minimum_score=5,
            excluded_title_terms=["staff engineer", "sales"],
        )
        self.assertEqual(
            dict(zip(evaluated["title"], evaluated["matched"].map(bool))), titles
        )
        self.assertEqual(evaluated.loc[0, "match_reasons"], "software engineer")

    def test_owner_experience_controls_exclusions_and_ranking(self) -> None:
        cases = (
            ("3-6 years experience", 3, True),
            ("3 to 8 yrs", 3, True),
            ("6-9 years", 6, False),
            ("3-6 years experience; 6 years experience", 6, False),
        )
        jobs = pd.DataFrame(
            [
                {"title": "Backend Engineer", "description": text}
                for text, _, _ in cases
            ]
        )
        profile = {"skills": ["python"]}
        evaluated = matcher.evaluate_jobs(
            jobs, profile, minimum_score=1,
            maximum_required_years=5, years_of_experience=3,
        )
        for position, (text, required, matched) in enumerate(cases):
            with self.subTest(text=text):
                row = evaluated.iloc[position]
                self.assertEqual(row["required_experience"], required)
                self.assertEqual(bool(row["matched"]), matched)
                if matched:
                    self.assertTrue(pd.isna(row["exclusion_reason"]))
                else:
                    self.assertEqual(row["exclusion_reason"], f"requires {required} years")
        ranked = matcher.filter_and_rank(
            jobs, profile, minimum_score=1,
            maximum_required_years=5, years_of_experience=3,
        )
        self.assertEqual(ranked["description"].tolist(), [case[0] for case in cases[:2]])
        self.assertEqual(ranked["required_experience"].tolist(), [3, 3])

    def test_owner_experience_preserves_history_and_twenty_year_filter(self) -> None:
        for text, required in (
            ("Our company has 10 years of experience. Need 3-6 years experience", 3),
            ("Our company has 10 years of experience", None),
            ("Building on 30 years of investing experience", None),
            ("20+ years of software experience", 20),
            ("21 years of software experience", None),
            ("20-21 years", 20),
            ("19-20 years", 19),
        ):
            with self.subTest(text=text):
                self.assertEqual(matcher._required_years(text), required)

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
            ("Minimum 6 years", 6),
            ("6+ yrs", 6),
            ("We welcome applicants with up to 10 years of experience", None),
            ("We are a software company with ten years of experience", None),
            ("Two to six years of experience", 2),
            ("No more than five years of experience", 5),
            ("Six years of commercial Python experience", 6),
            ("Required experience: 6 years building services", 6),
            ("More than 5 years of professional experience", 6),
            ("5–8+ years in product work", 5),
            ("At least seven years in backend work", 7),
            ("8 or more years of experience", 8),
            ("Trusted by banks for 10+ years", None),
            ("You must be at least 18 years old", None),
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
            ("We offer visa and relocation support", True),
            ("We will help you relocate to Berlin", True),
            ("We sponsor work visas", True),
            ("Based in Berlin or willing to relocate for on-site work", False),
            ("Reliably commute or planning to relocate before starting work", False),
            ("You must hold a valid work visa", False),
            ("Relocation assistance isn't available", False),
            ("Relocation assistance cannot be provided", False),
            ("Relocation assistance may be available for some candidates", False),
            ("Relocation assistance is available only to people in Germany", False),
            ("Relocation assistance is not included in this role", False),
            ("No degree needed, but we offer relocation assistance", True),
            ("We'll reimburse your relocation costs", True),
            ("We will pay for your move to Germany", True),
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

    def test_remote_job_that_demands_foreign_status_is_not_eligible(self) -> None:
        for text, location, eligible in (
            ("Applicants must be authorized to work in the United States.", "Remote", False),
            ("You\u2019ll need to be based in North America.", "Remote", False),
            ("You must be based in Bentonville, AR.", "Remote", False),
            ("U.S. citizenship is required.", "Anywhere", False),
            ("An Active TS security clearance is required for this role.", "Remote", False),
            ("You must be based in India or Singapore.", "Remote", True),
            ("You must be located in a time zone near UTC+5.", "Remote", True),
            ("A security clearance is a plus.", "Remote", True),
            ("For US roles: must be authorized to work in the US.", "Pune, India", True),
            ("Authorized to work in the UK. We offer visa sponsorship.", "Remote", True),
            ("U.S. citizenship is required. Relocation provided.", "Remote", False),
            ("US citizenship required, Python a plus.", "Remote", False),
            ("US-based candidates only.", "Remote", False),
            ("You may apply only if authorized to work in the US.", "Remote", False),
            ("You need US work authorization; we cannot sponsor.", "Remote", False),
            ("- You must hold active US security clearance.", "Remote", False),
            ("US work authorization required. Relocation provided.", "Remote", False),
            ("This role is open only to Canadian citizens.", "Remote", False),
            ("You must be legally entitled to work in the UK.", "Remote", False),
            ("You must possess valid German work authorization.", "Remote", False),
            ("Candidates must be based in Lucknow.", "Remote", True),
            ("You must be based in the IST time zone.", "Remote", True),
            ("You need not be authorized to work in the US.", "Remote", True),
        ):
            with self.subTest(text=text):
                row = matcher.evaluate_jobs(
                    pd.DataFrame([{
                        "title": "Backend Engineer", "location": location,
                        "description": f"Python and FastAPI.\n{text}",
                        "is_remote": location != "Pune, India",
                    }]),
                    {"skills": ["python", "fastapi"]},
                    minimum_score=1,
                    allowed_countries=["India"],
                    allow_global_remote=True,
                    allow_relocation=True,
                ).iloc[0]
                self.assertEqual(bool(row["country_eligible"]), eligible)
                if not eligible:
                    self.assertIn("country not allowed: needs", row["exclusion_reason"])

    def test_indeed_state_codes_are_indian_places(self) -> None:
        self.assertTrue(matcher._country_matches("KA, IN", ["India"]))
        self.assertFalse(matcher._country_matches("Indianapolis, IN", ["India"]))
        self.assertFalse(matcher._country_matches("United States IN, IN", ["India"]))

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

    def test_linkedin_remote_uses_company_location_not_candidate_country(self) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "description": "Python and FastAPI",
                    "site": "linkedin",
                    "is_remote": True,
                    "location": "United States",
                },
                {
                    "title": "Backend Engineer",
                    "description": "Python and FastAPI",
                    "site": "linkedin",
                    "is_remote": True,
                    "location": "India",
                },
                {
                    "title": "Backend Engineer",
                    "description": "Python and FastAPI",
                    "site": "himalayas",
                    "is_remote": True,
                    "location": "United States",
                },
                {
                    "title": "Backend Engineer",
                    "description": "Python and FastAPI",
                    "site": "linkedin",
                    "is_remote": True,
                    "location": "",
                },
            ]
        )
        evaluated = matcher.evaluate_jobs(
            jobs,
            {"skills": ["python", "fastapi"]},
            minimum_score=1,
            allowed_countries=["India"],
            allow_global_remote=True,
        )
        self.assertFalse(bool(evaluated.loc[0, "country_eligible"]))
        self.assertIn(
            "remote restriction: United States",
            evaluated.loc[0, "country_eligibility"],
        )
        self.assertTrue(bool(evaluated.loc[1, "country_eligible"]))
        # Non-linkedin keeps today's behavior (region pattern still applies).
        self.assertFalse(bool(evaluated.loc[2, "country_eligible"]))
        self.assertTrue(bool(evaluated.loc[3, "country_eligible"]))  # empty location

    def test_nan_country_does_not_become_literal_nan(self) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Backend Engineer",
                    "description": "Python and FastAPI",
                    "country": float("nan"),
                    "location": "Bengaluru, India",
                    "is_remote": False,
                }
            ]
        )
        evaluated = matcher.evaluate_jobs(
            jobs,
            {"skills": ["python", "fastapi"]},
            minimum_score=1,
            allowed_countries=["India"],
        )
        row = evaluated.iloc[0]
        self.assertTrue(bool(row["country_eligible"]))
        self.assertEqual(row["country_eligibility"], "Bengaluru, India")
        self.assertNotIn("nan", str(row["exclusion_reason"]))

    def test_other_stack_title_excluded_unless_profile_has_matching_stack(self) -> None:
        jobs = pd.DataFrame(
            [
                {"title": "Java Backend Engineer", "description": "Backend APIs"},
                {"title": "Backend Engineer (Java/Go)", "description": "Backend APIs"},
                {"title": "C# Developer", "description": "Backend services"},
                {"title": "C++ Platform Engineer", "description": "Systems"},
                {"title": ".NET Backend Engineer", "description": "Services"},
                {"title": "JavaScript Backend Engineer", "description": "Node APIs"},
                {"title": "Backend Test Engineer", "description": "Python automation"},
            ]
        )
        evaluated = matcher.evaluate_jobs(
            jobs,
            {"skills": ["python", "go", "fastapi"]},
            minimum_score=1,
            allowed_countries=[],
            other_stack_title_terms=[
                "java", ".net", "c#", "c++", "node", "test", "qa",
            ],
        )
        reasons = list(evaluated["exclusion_reason"])
        self.assertEqual(reasons[0], "other stack: java")
        self.assertTrue(pd.isna(reasons[1]))  # Java/Go stays when profile has go
        self.assertEqual(reasons[2], "other stack: c#")
        self.assertEqual(reasons[3], "other stack: c++")
        self.assertEqual(reasons[4], "other stack: .net")
        self.assertTrue(pd.isna(reasons[5]))  # JavaScript must not match java
        self.assertEqual(reasons[6], "other stack: test")

    def test_production_title_rules(self) -> None:
        options = main._matching_options(
            yaml.safe_load(Path("config.yaml").read_text(encoding="utf-8"))
        )
        skills = ["python", "go", "fastapi", "aws", "docker", "sql"]
        text = "Python, Go, FastAPI, AWS and Docker"
        expected = {
            "Python Trainer": False,
            "Golang Course Instructor": False,
            "Python Test Engineer": False,
            "Java Developer": False,
            "Site Reliability Engineer": True,
            "Golang Engineer": True,
            "Python Developer": True,
        }
        jobs = pd.DataFrame(
            [
                {"title": title, "description": text, "site": "linkedin",
                 "is_remote": True, "location": "Remote"}
                for title in expected
            ]
        )
        evaluated = matcher.evaluate_jobs(jobs, {"skills": skills}, **options)
        self.assertEqual(
            dict(zip(evaluated["title"], evaluated["matched"].map(bool))), expected
        )

    def test_employer_age_is_not_an_experience_requirement(self) -> None:
        self.assertIsNone(
            matcher._required_years("building on more than 30 years of investing experience")
        )
        self.assertEqual(matcher._required_years("20+ years of software experience"), 20)

    def test_python_developer_title_scores_like_golang(self) -> None:
        jobs = pd.DataFrame([{"title": "Python Developer", "description": ""}])
        evaluated = matcher.evaluate_jobs(jobs, {"skills": ["python"]}, minimum_score=6)
        self.assertTrue(bool(evaluated.loc[0, "matched"]))

    def test_off_target_title_not_matched_by_skills_alone(self) -> None:
        jobs = pd.DataFrame(
            [
                {
                    "title": "Technical Trainer",
                    "description": "Teach Python, FastAPI and AWS to students.",
                },
                {
                    "title": "AI Implementation Specialist",
                    "description": "Use Python and APIs to implement solutions.",
                },
                {
                    "title": "Application & Integration Developer",
                    "description": "Build Python FastAPI integrations on AWS.",
                },
            ]
        )
        evaluated = matcher.evaluate_jobs(
            jobs,
            {"skills": ["python", "fastapi", "aws", "docker"]},
            minimum_score=1,
            allowed_countries=[],
        )
        self.assertTrue((evaluated["exclusion_reason"] == "off-target title").all())
        self.assertFalse(evaluated["matched"].any())

    def test_target_role_titles_still_match(self) -> None:
        jobs = pd.DataFrame(
            [
                {"title": "Golang Software Engineer II", "description": "Go APIs"},
                {"title": "SDE II - Backend", "description": "Python services"},
                {"title": "Fresher Back End Developer", "description": "Python Django"},
                {"title": "Applied AI Engineer", "description": "Python LLM APIs"},
                {
                    "title": "AI Full-stack developer (Python - React)",
                    "description": "Python backend",
                },
                {
                    "title": "Python Developer - AI/ML & Agentic AI",
                    "description": "Python FastAPI",
                },
                {"title": "Platform Engineer I", "description": "Docker AWS Linux"},
            ]
        )
        evaluated = matcher.evaluate_jobs(
            jobs,
            {"skills": ["python", "go", "fastapi", "django", "docker", "aws", "linux", "llm"]},
            minimum_score=1,
            allowed_countries=[],
            other_stack_title_terms=["java"],
        )
        self.assertTrue(evaluated["exclusion_reason"].isna().all())
        self.assertTrue(evaluated["matched"].all())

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
