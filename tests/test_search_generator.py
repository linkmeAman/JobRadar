"""Tests for resume-driven query generation."""

from __future__ import annotations

import unittest

from job_radar import search_generator, skills


class SearchGeneratorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.configured = [
            {"name": "fallback", "site_name": ["google"]},
            {
                "name": "indeed",
                "always_run": True,
                "site_name": ["indeed"],
                "country_indeed": "India",
            },
        ]
        self.settings = {
            "enabled": True,
            "location": "India",
            "role_limit": 4,
        }

    def test_queries_follow_resume_roles_and_skills(self) -> None:
        profile = {
            "roles": ["python backend engineer", "platform engineer"],
            "skills": ["python", "fastapi", "aws", "docker"],
        }
        searches = search_generator.generate_searches(
            profile, self.settings, self.configured
        )
        rotating = [search for search in searches if not search.get("always_run")]
        self.assertEqual(len(rotating), 2)
        self.assertIn("fastapi", rotating[0]["search_term"])
        self.assertIn("aws docker", rotating[1]["search_term"])
        self.assertEqual(searches[-1]["name"], "indeed")
        self.assertIn("python OR fastapi", searches[-1]["search_term"])

    def test_full_taxonomy_profile_keeps_searches_bounded(self) -> None:
        profile = {
            "roles": [
                "backend engineer", "software engineer", "python backend engineer",
                "golang backend engineer", "api engineer", "platform engineer",
            ],
            "skills": list(skills.TAXONOMY),
        }
        searches = search_generator.generate_searches(
            profile, self.settings, self.configured
        )
        rotating = [search for search in searches if not search.get("always_run")]

        self.assertEqual(len(rotating), self.settings["role_limit"])
        for search in rotating:
            role_text = search["name"].removeprefix("resume_").replace("_", " ")
            extra_terms = search["search_term"].removeprefix(role_text).split()
            self.assertLessEqual(len(extra_terms), 4)
        self.assertEqual(
            searches[-1]["search_term"],
            "backend (python OR golang OR fastapi OR django OR aws)",
        )

    def _terms(self, profile: dict) -> list[str]:
        return [
            search["search_term"]
            for search in search_generator.generate_searches(
                profile, self.settings, self.configured
            )
        ]

    def test_python_and_go_searches_change_only_in_indeed_language_order(self) -> None:
        profile = {
            "roles": [
                "backend engineer", "software engineer", "python backend engineer",
                "golang backend engineer", "api engineer", "platform engineer",
                "full stack engineer",
            ],
            "skills": ["python", "go", "javascript", "fastapi", "mysql", "aws"],
        }
        before = self._terms(profile)
        after = self._terms(
            {**profile, "named_roles": [], "primary_languages": ["go", "python"]}
        )
        self.assertEqual(before[:-1], [
            "python backend engineer fastapi", "golang backend engineer aws",
            "api engineer mysql", "platform engineer aws",
        ])
        self.assertEqual(after[:-1], before[:-1])
        self.assertEqual(before[-1], "backend (python OR golang OR fastapi OR aws)")
        self.assertEqual(after[-1], "backend (golang OR python OR fastapi OR aws)")

    def test_named_roles_come_first_with_the_cv_languages_and_skills(self) -> None:
        self.assertEqual(
            self._terms({
                "roles": ["data engineer", "backend engineer", "software engineer",
                          "python backend engineer"],
                "named_roles": ["data engineer"],
                "primary_languages": ["python"],
                "skills": ["python", "java", "sql", "airflow", "spark"],
            })[0],
            "data engineer python sql airflow",
        )

    def test_another_main_language_replaces_the_python_and_go_defaults(self) -> None:
        terms = self._terms({
            "roles": ["backend engineer", "software engineer", "java backend engineer"],
            "named_roles": [],
            "primary_languages": ["java"],
            "skills": ["java", "spring boot"],
        })
        self.assertEqual(terms, [
            "java backend engineer spring boot", "backend engineer java",
            "software engineer java", "backend (java)",
        ])

    def test_disabled_generation_returns_configured_searches(self) -> None:
        searches = search_generator.generate_searches(
            {"roles": [], "skills": []},
            {"enabled": False},
            self.configured,
        )
        self.assertEqual(searches, self.configured)

    def test_dynamic_queries_use_at_most_three_document_keywords(self) -> None:
        searches = search_generator.generate_searches(
            {
                "roles": ["backend engineer"],
                "skills": ["python", "go", "aws", "kubernetes"],
                "document_keywords": [
                    "kubernetes",
                    "postgresql",
                    "event driven",
                    "observability",
                ],
            },
            self.settings,
            self.configured,
        )
        query = searches[0]["search_term"]
        self.assertIn("kubernetes postgresql event driven", query)
        self.assertNotIn("observability", query)

    def test_variants_generate_global_remote_and_hybrid_searches(self) -> None:
        searches = search_generator.generate_searches(
            {"roles": ["backend engineer"], "skills": ["python", "go"]},
            {
                **self.settings,
                "search_variants": [
                    {
                        "name": "global_remote",
                        "site_name": ["linkedin"],
                        "location": None,
                        "is_remote": True,
                        "query_suffix": "remote",
                    },
                    {
                        "name": "global_hybrid_relocation",
                        "site_name": ["linkedin"],
                        "location": None,
                        "is_remote": False,
                        "query_suffix": "hybrid OR relocation",
                    },
                ],
            },
            self.configured,
        )
        rotating = [search for search in searches if not search.get("always_run")]

        self.assertEqual(len(rotating), 2)
        self.assertEqual(rotating[0]["name"], "resume_backend_engineer_global_remote")
        self.assertTrue(rotating[0]["is_remote"])
        self.assertIsNone(rotating[0]["location"])
        self.assertIn("remote", rotating[0]["search_term"])
        self.assertFalse(rotating[1]["is_remote"])
        self.assertIn("hybrid OR relocation", rotating[1]["search_term"])
