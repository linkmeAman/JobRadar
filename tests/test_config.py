"""Tests for production configuration invariants."""

from __future__ import annotations

import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
import yaml

from job_radar import main


class ConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.config = yaml.safe_load(
            Path("config.yaml").read_text(encoding="utf-8")
        )

    def test_thirty_minute_timer_expression(self) -> None:
        timer = Path("deploy/job-radar.timer").read_text(encoding="utf-8")
        self.assertIn("OnUnitActiveSec=30min", timer)
        self.assertIn("RandomizedDelaySec=300", timer)

    def test_docker_runtime_files_and_cadence(self) -> None:
        self.assertTrue(Path("Dockerfile").is_file())
        compose = Path("docker-compose.yml").read_text(encoding="utf-8")
        self.assertIn("scheduler:", compose)
        self.assertIn("ui:", compose)
        self.assertIn("JOB_RADAR_INTERVAL_SECONDS", compose)
        self.assertIn("127.0.0.1:8765:8765", compose)

    def test_rotation_and_cooldown_settings(self) -> None:
        scraping = self.config["scraping"]
        self.assertLessEqual(scraping["searches_per_run"], 4)
        self.assertGreaterEqual(scraping["cooldown_minutes"], 30)
        self.assertGreaterEqual(
            scraping["max_cooldown_minutes"],
            scraping["cooldown_minutes"],
        )

    def test_indeed_filter_constraints(self) -> None:
        indeed_searches = [
            search
            for search in self.config["searches"]
            if "indeed" in search["site_name"]
        ]
        self.assertTrue(indeed_searches)
        for search in indeed_searches:
            self.assertIn("country_indeed", search)
            # Combining these makes Indeed return nothing.
            self.assertNotIn("job_type", search)
            self.assertNotIn("is_remote", search)

    def test_rotating_searches_use_small_fresh_batches(self) -> None:
        rotating = [
            search
            for search in self.config["searches"]
            if not search.get("always_run")
        ]
        self.assertEqual(len(rotating), 4)
        for search in rotating:
            self.assertLessEqual(search["hours_old"], 72)
            self.assertLessEqual(search["results_wanted"], 20)

    def test_backend_hardening_defaults_are_safe(self) -> None:
        self.assertTrue(self.config["dynamic_searches"]["enabled"])
        self.assertEqual(self.config["matching"]["pending_expiry_days"], 7)
        self.assertIn(
            "senior",
            self.config["matching"]["excluded_seniority_title_terms"],
        )
        self.assertIn(
            "lead",
            self.config["matching"]["excluded_seniority_title_terms"],
        )
        self.assertGreaterEqual(
            self.config["monitoring"]["all_provider_failure_alert_runs"], 2
        )
        self.assertFalse(self.config["semantic"]["enabled"])

    def test_matching_uses_the_owners_experience(self) -> None:
        self.assertEqual(self.config["matching"]["years_of_experience"], 3)
        self.assertEqual(main._matching_options(self.config)["years_of_experience"], 3)

    def test_matching_experience_defaults_to_zero(self) -> None:
        options = main._matching_options({"matching": {}})
        self.assertEqual(options["years_of_experience"], 0)

    def test_external_sources_are_low_frequency_and_bounded(self) -> None:
        external = self.config["external_sources"]
        self.assertTrue(external["enabled"])
        for name, source in external["sources"].items():
            self.assertGreaterEqual(source["interval_hours"], 0.4, name)
        self.assertLessEqual(
            external["sources"]["hn_whos_hiring"]["max_comments"], 500
        )
        self.assertEqual(
            external["sources"]["mail_alerts"],
            {"enabled": True, "interval_hours": 0.4},
        )
        workable = external["sources"]["workable"]
        self.assertTrue(workable["enabled"])
        self.assertEqual(workable["interval_hours"], 1)
        self.assertEqual(workable["country"], "india")
        self.assertEqual(
            workable["pages"],
            [
                "backend-engineer",
                "backend-developer",
                "software-engineer",
                "software-developer",
                "python",
                "golang",
                "devops-engineer",
                "full-stack-developer",
                "ai-engineer",
            ],
        )

    def test_application_followup_defaults_are_daily(self) -> None:
        applications = self.config["applications"]
        self.assertTrue(applications["enabled"])
        self.assertEqual(applications["stale_after_days"], 7)
        self.assertGreaterEqual(
            applications["reminder_interval_hours"], 24
        )

    def test_old_submission_config_loads_without_effect(self) -> None:
        config = {
            "resume": {}, "scraping": {}, "matching": {}, "searches": [],
            "applications": {
                "submission_mode": "obsolete-value",
                "autonomous": {"enabled": True},
                "playwright": {"allowed_hosts": ["forms.example.test"]},
            },
        }
        with (
            TemporaryDirectory() as directory,
            patch.dict("os.environ", {}, clear=True),
        ):
            path = Path(directory) / "config.yaml"
            path.write_text(yaml.safe_dump(config), encoding="utf-8")
            self.assertEqual(main.load_config(path), config)


@pytest.fixture
def config_path(tmp_path, monkeypatch):
    monkeypatch.delenv("JOB_RADAR_RESUME_PATHS", raising=False)
    path = tmp_path / "settings.yaml"
    path.write_text(
        yaml.safe_dump({
            "searches": [], "resume": {}, "scraping": {}, "matching": {},
        }),
        encoding="utf-8",
    )
    return path


def test_local_config_merges_mappings_and_replaces_other_values(config_path):
    base = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    base.update({
        "matching": {"minimum_score": 6, "allowed_countries": ["India"]},
        "auto_apply": {"max_per_day": 10, "headless": False},
        "nested": {"settings": {"keep": True, "replace": 1}},
        "mapping_to_scalar": {"old": True},
        "scalar_to_mapping": 1,
    })
    config_path.write_text(yaml.safe_dump(base), encoding="utf-8")
    config_path.with_name("settings.local.yaml").write_text(
        yaml.safe_dump({
            "matching": {"allowed_countries": ["Canada"]},
            "auto_apply": {"max_per_day": 3},
            "searches": [{"name": "example"}],
            "nested": {"settings": {"replace": None}},
            "mapping_to_scalar": False,
            "scalar_to_mapping": {"new": True},
        }),
        encoding="utf-8",
    )

    assert main.load_config(config_path) == {
        **base,
        "matching": {"minimum_score": 6, "allowed_countries": ["Canada"]},
        "auto_apply": {"max_per_day": 3, "headless": False},
        "searches": [{"name": "example"}],
        "nested": {"settings": {"keep": True, "replace": None}},
        "mapping_to_scalar": False,
        "scalar_to_mapping": {"new": True},
    }


@pytest.mark.parametrize("contents", [None, "", "# Private settings\n"])
def test_absent_or_empty_local_config_changes_nothing(config_path, contents):
    if contents is not None:
        config_path.with_name("settings.local.yaml").write_text(
            contents, encoding="utf-8"
        )
    assert main.load_config(config_path) == yaml.safe_load(
        config_path.read_text(encoding="utf-8")
    )


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize("contents", ["[asha@example.com", "[asha@example.com]",
                                      "false", "0", "null", "date: 2026-13-40"])
def test_bad_config_names_file_without_contents(config_path, local, contents):
    path = config_path.with_name("settings.local.yaml") if local else config_path
    path.write_text(contents, encoding="utf-8")

    with pytest.raises(ValueError) as error:
        main.load_config(config_path)

    assert str(path) in str(error.value)
    assert str(error.value) in {
        f"Invalid YAML in {path}", f"{path} must contain a mapping",
    }
    assert error.value.__suppress_context__ or not error.value.__context__


@pytest.mark.parametrize("override", [
    {"searches": None}, {"resume": []}, {"scraping": False}, {"matching": 1},
    {"notifications": {"digest_hours": [24]}},
])
def test_local_config_is_validated_after_merging(config_path, override):
    config_path.with_name("settings.local.yaml").write_text(
        yaml.safe_dump(override), encoding="utf-8"
    )
    with pytest.raises(ValueError):
        main.load_config(config_path)


def test_resume_environment_override_wins_over_local_config(config_path, monkeypatch):
    config_path.with_name("settings.local.yaml").write_text(
        "resume:\n  paths: [local.pdf]\n", encoding="utf-8"
    )
    monkeypatch.setenv("JOB_RADAR_RESUME_PATHS", "one.pdf, two.pdf")
    assert main.load_config(config_path)["resume"]["paths"] == ["one.pdf", "two.pdf"]


def test_local_config_does_not_change_yaml_aliases(config_path):
    text = config_path.read_text(encoding="utf-8")
    config_path.write_text(
        text + "\nfirst: &same {enabled: true}\nsecond: *same\n", encoding="utf-8"
    )
    local = config_path.with_name("settings.local.yaml")
    local.write_text("first: {enabled: false}", encoding="utf-8")
    config = main.load_config(config_path)
    assert (config["first"], config["second"]) == (
        {"enabled": False}, {"enabled": True}
    )
    local.unlink()
    local.symlink_to(config_path.with_name("missing.yaml"))
    with pytest.raises(FileNotFoundError):
        main.load_config(config_path)
