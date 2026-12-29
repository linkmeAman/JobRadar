"""The owner's saved answers and how they match an application form's questions."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Question:
    """One field on an application form, as the applicant reads it."""

    key: str  # the form's own field id, only meaningful on that form
    label: str
    kind: str  # text, textarea, select, multiselect, checkbox
    required: bool
    options: tuple[str, ...] = ()


@dataclass(frozen=True)
class Answer:
    """What to enter: a text, one option, several options, or a tick."""

    value: str | tuple[str, ...] | bool
    source: str  # the answers-file key or "saved" that supplied it
