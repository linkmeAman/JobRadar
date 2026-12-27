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
            "backend engineer (python OR golang OR fastapi OR django OR aws)"
            " fulltime remote",
        )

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
