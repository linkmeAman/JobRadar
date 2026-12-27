"""Tests for the languages, titles, and years read from a CV."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from job_radar import resume_profile

TODAY = date(2026, 12, 27)
# Pushes the tested line out of the CV header, where any own title counts.
BODY = "\n".join(f"Improved service number {index}." for index in range(12))


def profile(text: str) -> dict:
    return resume_profile.build_profile(text, Path("cv.pdf"), "hash", today=TODAY)


class ResumeProfileTests(unittest.TestCase):
    def test_other_people_and_data_ages_are_not_the_owner(self) -> None:
        text = (
            "Python developer\nPartnered with an experienced data scientist to build reports.\n"
            "Built reporting tools over 10+ years of financial transactions."
        )
        self.assertEqual(profile(text)["named_roles"], [])
        self.assertIsNone(profile(text)["years_of_experience"])

    def test_primary_languages_are_the_first_two_the_cv_names(self) -> None:
        self.assertEqual(
            profile("Go, Go, Go. Python and Python. Java.")["primary_languages"],
            ["go", "python"],
        )
        self.assertEqual(
            profile("Java and Python and Go")["primary_languages"], ["java", "python"]
        )
        self.assertEqual(profile("Docker")["primary_languages"], [])
        # One detailed side project does not outrank the headline.
        self.assertEqual(
            profile("Python, Go engineer. Rust, Rust, Rust. Python, Go.")["primary_languages"],
            ["python", "go"],
        )

    def test_years_of_experience(self) -> None:
        for text, years in {
            "Backend engineer with 3+ years at a company": 3,
            "5 years of experience": 5,
            "4 years’ experience in Java": 4,
            "6 years of professional backend experience": 6,
            "2 years building payment services": 2,
            "Apr 2023 – Present": 3,
            "04/2023 - Present": 3,
            "2021 – now": 5,
            "Jun 2024 - Current\nJan 2020 to Present": 6,
            "3+ years at a company\nJan 2015 - Present": 3,
            "99 years of experience\nApr 2023 - Present": 3,
            "Built tools for a bank with 20+ years in retail": None,
            "Cleaned 10+ years of sales data": None,
            "Jan 2019 - Dec 2021": None,
            "Backend engineer": None,
        }.items():
            with self.subTest(text=text):
                self.assertEqual(profile(text)["years_of_experience"], years)

    def test_named_roles_count_only_when_they_belong_to_the_owner(self) -> None:
        for text, roles in {
            "Ada Example\nSenior Data Engineer": ["data engineer"],
            "Ada Example\nCareful data scientist with 5 years": ["data scientist"],
            "Ada Example\nPartnered with a data scientist": [],
            f"{BODY}\nMachine Learning Engineer, Acme": ["machine learning engineer"],
            f"{BODY}\nAcme - Full-Stack Developer | Pune": ["full stack engineer"],
            f"{BODY}\nWorked as ML engineer at Acme, 2021 - 2022": ["ml engineer"],
            f"{BODY}\nworked with data engineers": [],
            f"{BODY}\nWorked with data engineer team in 2022": [],
            f"{BODY}\nautomated platform engineer onboarding": [],
            "Ada Example\nBackend Engineer": [],
        }.items():
            with self.subTest(text=text[-50:]):
                self.assertEqual(profile(text)["named_roles"], roles)

    def test_roles_start_with_named_titles_and_follow_the_main_language(self) -> None:
        self.assertEqual(
            profile("Python, Go, FastAPI, Docker")["roles"],
            ["backend engineer", "software engineer", "python backend engineer",
             "golang backend engineer", "api engineer", "platform engineer"],
        )
        self.assertEqual(
            profile("Platform Engineer\nJava and Docker")["roles"],
            ["platform engineer", "backend engineer", "software engineer",
             "java backend engineer"],
        )

    def test_a_cached_profile_is_rebuilt_monthly_so_years_keep_growing(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            resume, cache = Path(directory) / "cv.pdf", Path(directory) / "cv.json"
            resume.write_bytes(b"placeholder")
            with patch.object(
                resume_profile, "_extract_text", return_value="Python 2021 - Present"
            ) as extract:
                resume_profile.load_or_refresh(str(resume), str(cache))
                resume_profile.load_or_refresh(str(resume), str(cache))
                self.assertEqual(extract.call_count, 1)
                saved = json.loads(cache.read_text(encoding="utf-8"))
                saved["updated_at"] = "2020-01-01T00:00:00+00:00"
                cache.write_text(json.dumps(saved), encoding="utf-8")
                resume_profile.load_or_refresh(str(resume), str(cache))
                self.assertEqual(extract.call_count, 2)


if __name__ == "__main__":
    unittest.main()
