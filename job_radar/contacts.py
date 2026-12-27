"""People the owner knows at companies, from a private local CSV."""

from __future__ import annotations

import csv
import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from . import dedupe

DEFAULT_PATH = "resumes/contacts.csv"
_SHOWN = 3


@lru_cache(maxsize=1)
def _load(path: str, _modified_ns: int) -> dict[str, list[dict[str, str]]]:
    people: dict[str, list[dict[str, str]]] = {}
    skipped = 0
    try:
        with open(path, encoding="utf-8-sig", newline="") as file:
            for row in csv.DictReader(file):
                name, relation = (
                    " ".join(str(row.get(key) or "").split())[:80]
                    for key in ("name", "relation")
                )
                company = dedupe.normalize_company(row.get("company"))
                # None holds the extra cells of a row with too many commas.
                if not name or not company or None in row:
                    skipped += 1
                    continue
                people.setdefault(company, []).append(
                    {"name": name, "relation": relation}
                )
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        logging.warning("contacts=unreadable error=%s", type(exc).__name__)
        return {}
    logging.info(
        "contacts=loaded people=%d skipped=%d", sum(map(len, people.values())), skipped
    )
    return people


def at(company: Any) -> list[dict[str, str]]:
    """Return known people at exactly this company; no file means nobody."""
    path = Path(
        os.environ.get("JOB_RADAR_CONTACTS_PATH", "").strip() or DEFAULT_PATH
    ).expanduser()
    try:
        modified = path.stat().st_mtime_ns
    except OSError:
        return []
    name = dedupe.normalize_company(company)
    return _load(str(path), modified).get(name, []) if name else []


def line(company: Any) -> str:
    """Say who the owner knows there, or return an empty string."""
    people = at(company)
    if not people:
        return ""
    shown = ", ".join(
        person["name"] + (f" ({person['relation']})" if person["relation"] else "")
        for person in people[:_SHOWN]
    )
    more = f" and {len(people) - _SHOWN} more" if len(people) > _SHOWN else ""
    noun = "person" if len(people) == 1 else "people"
    return f"You know {len(people)} {noun} here: {shown}{more}"
