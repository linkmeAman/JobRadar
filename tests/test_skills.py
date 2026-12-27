"""Tests for the shared skill taxonomy."""

from __future__ import annotations

import unittest

from job_radar import market, skills

_CATEGORIES = {
    "language", "framework", "database", "cloud", "infrastructure", "messaging",
    "architecture", "testing", "observability", "security", "ai",
}


class SkillTaxonomyTests(unittest.TestCase):
    def test_market_re_exports_the_shared_taxonomy(self) -> None:
        self.assertIs(market.TAXONOMY, skills.TAXONOMY)
        self.assertIs(market.DISPLAY_NAMES, skills.DISPLAY_NAMES)
        self.assertIs(market.term_pattern, skills.term_pattern)
        self.assertIs(market.display_name, skills.display_name)

    def test_taxonomy_entries_are_canonical_and_categorised(self) -> None:
        for term, (category, aliases) in skills.TAXONOMY.items():
            with self.subTest(term=term):
                self.assertEqual(term, term.strip().lower())
                self.assertIn(category, _CATEGORIES)
                self.assertTrue(aliases)
                self.assertEqual(skills.category(term), category)
        for term in skills.DISPLAY_NAMES:
            self.assertIn(term, skills.TAXONOMY)

    def test_every_spelling_matches_and_resolves_to_its_term(self) -> None:
        for term, (_category, aliases) in skills.TAXONOMY.items():
            for alias in aliases:
                with self.subTest(term=term, alias=alias):
                    self.assertIsNotNone(
                        skills.term_pattern(term).search(f"We use {alias} daily.")
                    )
                    self.assertEqual(skills.canonical_term(alias.upper()), term)
            self.assertEqual(skills.canonical_term(term), term)
        self.assertIsNone(skills.canonical_term("event driven"))

    def test_resume_only_terms_are_part_of_the_taxonomy(self) -> None:
        expected = {
            "php": ("language", "PHP"),
            "nginx": ("infrastructure", "Nginx"),
            "systemd": ("infrastructure", "systemd"),
            "websocket": ("architecture", "WebSocket"),
            "rbac": ("security", "RBAC"),
            "pydantic": ("framework", "Pydantic"),
            "next.js": ("framework", "Next.js"),
        }
        for term, (category, display) in expected.items():
            with self.subTest(term=term):
                self.assertEqual(skills.category(term), category)
                self.assertEqual(skills.display_name(term), display)
        self.assertEqual(
            skills.find_terms("NextJS UI over WebSockets with role-based access control"),
            ["next.js", "websocket", "rbac"],
        )

    def test_everyday_words_need_technical_casing(self) -> None:
        for text in (
            "Own the go-live", "We go above and beyond", "Pokemon go",
            "Go-live checklist", "Go to market", "react to alerts", "React quickly",
        ):
            with self.subTest(text=text):
                self.assertEqual(skills.find_terms(text), [])
        self.assertEqual(skills.find_terms("Services in Go and React"), ["go", "react"])
        self.assertEqual(skills.find_terms("GOLANG and React.js"), ["go", "react"])

    def test_terms_respect_token_boundaries(self) -> None:
        self.assertEqual(skills.find_terms("NoSQL stores and JavaScript"), ["javascript"])
        self.assertEqual(skills.find_terms("ci/cd with Next.js"), ["next.js", "ci/cd"])

    def test_patterns_are_cached_and_unknown_terms_match_themselves(self) -> None:
        self.assertIs(skills.term_pattern("python"), skills.term_pattern("python"))
        pattern = skills.term_pattern("event driven")
        self.assertIsNotNone(pattern.search("Event Driven systems"))
        self.assertIsNone(pattern.search("eventdriven"))
        self.assertEqual(skills.display_name("event driven"), "event driven")


if __name__ == "__main__":
    unittest.main()
