"""Shared test setup."""

import pytest

from job_radar import question_matcher


@pytest.fixture(autouse=True)
def no_installed_question_matcher(monkeypatch, tmp_path_factory):
    """Results must not depend on the model that this computer may have."""
    monkeypatch.setattr(
        question_matcher, "_MODEL", tmp_path_factory.getbasetemp() / "no-model"
    )
