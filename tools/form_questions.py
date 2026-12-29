"""Read public Greenhouse questions, or summarise a saved JSON file offline.

Run from the repository root: python -m tools.form_questions --help
"""

from __future__ import annotations

import argparse
import json
import re
import tempfile
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import requests

from job_radar import form_answers, greenhouse_form
from job_radar.form_answers import Question
from job_radar.skills import find_terms
from job_radar.sources.ats_apis import BOARDS_PATH, fetch_greenhouse
from job_radar.sources.common import bounded_json, validate_slug

ROOT = Path(__file__).resolve().parents[1]
GROUPS = {
    "name and contact": (
        r"\b(first name|last name|full name|legal name|preferred name|middle name|"
        r"e-?mail|phone|telephone)\b|^(?:your |candidate )?name[?*]?$"
    ),
    "links": r"\b(linkedin|github|portfolio|website|url|links?)\b",
    "work permission": (
        r"\b(authori[sz]\w*|sponsor\w*|visas?|citizen\w*|nationality|"
        r"right to work|work (?:permit|permission|eligib)\w*)\b"
    ),
    "notice period": (
        r"\b(notice period|notice buyout|serving notice|joining date|date of joining|"
        r"start date|availability|available to start|"
        r"(?:when|how soon)\b[^?]*\b(?:join|start))\b"
    ),
    "salary": r"\b(salary|salaries|ctc|lpa|compensation|remuneration|pay|wages?)\b",
    "location and relocation": (
        r"\b(locat\w*|relocat\w*|city|state|country|address|postal|zip|"
        r"residen\w*|based|commut\w*|office|onsite|on-site|hybrid)\b"
    ),
    "experience with a skill": (
        r"\b(experience|proficien\w*|familiar\w*|knowledge|hands.on|"
        r"worked (?:with|on)|skills?)\b"
    ),
    "general experience": None,
    "how did you hear": r"\b(hear|heard|source|referred|referral)\b",
    "consent": r"\b(consent|agree|acknowledge|privacy|certify|certification)\b",
    "voluntary questions": (
        r"\b(gender|race|racial|ethnic\w*|veteran|disabilit\w*|"
        r"sexual orientation|pronouns)\b"
    ),
    "free text": None,
    "attachments": r"\b(resume|cv|cover letter|upload|attachment)\b",
    "other": None,
}
KINDS = {
    "input_text": "text",
    "textarea": "textarea",
    "multi_value_single_select": "select",
    "multi_value_multi_select": "multiselect",
    "input_file": "file",
}


class PoliteSession(requests.Session):
    """Sequential reads: one in flight, with a gap after each response."""

    def __init__(self):
        super().__init__()
        self.headers["User-Agent"] = "JobRadar-FormQuestions/1.0 (public form research)"
        self.last_finished = None
        self.last_status = None

    def get(self, url, **kwargs):
        if self.last_status in (401, 403, 429):
            raise RuntimeError(f"Stopped after HTTP {self.last_status}.")
        if self.last_finished is not None:
            time.sleep(max(0, 1 - (time.monotonic() - self.last_finished)))
        try:
            response = super().get(
                url, **{**kwargs, "timeout": 10, "allow_redirects": False}
            )
            self.last_status = response.status_code
            if self.last_status in (401, 403, 429):
                print(f"Stopped on HTTP {self.last_status}: {response.reason}")
                if "Retry-After" in response.headers:
                    print(f"Retry-After: {response.headers['Retry-After']}")
            if 300 <= response.status_code < 400:
                raise ValueError("Redirect refused.")
            if self.last_status != 404:
                response.raise_for_status()
            return response
        finally:
            self.last_finished = time.monotonic()


def collect(place: re.Pattern, title: re.Pattern, limit: int) -> tuple[list, Counter]:
    rows, counts = [], Counter()
    seen = set()
    with PoliteSession() as session:
        for provider, slug, company in json.loads(BOARDS_PATH.read_text("utf-8")):
            company = company or slug
            if provider != "greenhouse" or company.casefold() in seen:
                continue
            seen.add(company.casefold())
            counts["boards tried"] += 1
            try:
                jobs = fetch_greenhouse(slug, session, timeout=10, max_age_days=365000)
                if session.last_status == 404:
                    counts["boards not found"] += 1
                    continue
                job = next(
                    (job for job in jobs if title.search(job["title"])
                     and place.search(job.get("location") or "")),
                    None,
                )
                if job is None:
                    continue
                response = session.get(job["detail_url"], params={"questions": "true"})
                response.raise_for_status()
                data = bounded_json(response)
                row = {
                    "slug": validate_slug(slug), "company_name": company,
                    "title": job["title"], "place": job.get("location") or "",
                    "collected_on": datetime.now(timezone.utc).date().isoformat(),
                    **{key: data.get(key) for key in (
                        "questions", "location_questions", "compliance",
                        "demographic_questions",
                    )},
                }
                list(questions(row))
                rows.append(row)
            except (requests.RequestException, RuntimeError, ValueError, KeyError,
                    TypeError, AttributeError):
                counts["failed boards or forms"] += 1
            if session.last_status in (401, 403, 429):
                counts[f"stopped on {session.last_status}"] = 1
                break
            if len(rows) >= limit:
                break
    return rows, counts


def questions(row: dict):
    """Yield visible question objects once, including compliance sections."""
    if not isinstance(row, dict) or not isinstance(row.get("questions"), list):
        raise ValueError("Each form needs a questions list.")
    sections = [(False, row["questions"]), (False, row.get("location_questions"))]
    compliance = row.get("compliance") or []
    demographic = row.get("demographic_questions") or {}
    if not isinstance(compliance, list) or not isinstance(demographic, dict):
        raise ValueError("Invalid compliance or demographic section.")
    sections.extend((True, block["questions"]) for block in compliance)
    sections.append((True, demographic.get("questions")))
    for voluntary, items in sections:
        if items is None:
            continue
        if not isinstance(items, list):
            raise ValueError("Question sections must be lists.")
        for item in items:
            if (not isinstance(item, dict) or not isinstance(item.get("label"), str)
                    or not item["label"].strip()
                    or type(item.get("required")) is not bool):
                raise ValueError("Invalid question label or required flag.")
            fields = item.get("fields")
            if fields is None:
                fields = [{"name": str(item["id"]), "type": item["type"],
                           "values": item.get("answer_options")}]
            if not isinstance(fields, list) or not fields:
                raise ValueError("Each question needs fields.")
            visible = []
            for field in fields:
                if field["type"] == "input_hidden":
                    continue
                options = tuple(option["label"] for option in field.get("values") or [])
                if not all(isinstance(option, str) for option in options):
                    raise ValueError("Option labels must be text.")
                visible.append(Question(
                    str(field["name"]), item["label"],
                    KINDS.get(field["type"], "unknown"), item["required"], options,
                ))
            if visible:
                yield voluntary, visible


def groups(voluntary: bool, fields: list[Question]) -> set[str]:
    label = re.sub(r"https?://\S+", "", fields[0].label)
    label = re.sub(r"\b(e-?mail)\s+address\b", r"\1", label, flags=re.I)
    result = {
        group for group, pattern in GROUPS.items()
        if pattern and re.search(pattern, label, re.I)
    }
    if voluntary:
        result.add("voluntary questions")
    if "experience with a skill" in result and not (
        find_terms(label)
        or re.search(r"\b(skill|technolog|programming|coding)", label, re.I)
    ):
        result.remove("experience with a skill")
        result.add("general experience")
    if any(field.kind == "file" for field in fields):
        result.add("attachments")
    if "attachments" not in result and (
        any(field.kind == "textarea" for field in fields)
        or not result and any(field.kind == "text" for field in fields)
    ):
        result.add("free text")
    return result or {"other"}


def summarise(rows: list, answers: form_answers.Answers) -> dict[str, Counter]:
    if not isinstance(rows, list):
        raise ValueError("Input must be a JSON list of forms.")
    totals = {group: Counter() for group in GROUPS}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("Each form must be a JSON object.")
        job = {**row, "company": row.get("company") or row.get("company_name", "")}
        letter = form_answers.cover_letter(answers, job)
        present, required = set(), set()
        for voluntary, fields in questions(row):
            matched = groups(voluntary, fields)
            resolved = None
            blocked = any(form_answers.blocked(field) for field in fields)
            if not blocked:
                for field in fields:
                    try:
                        greenhouse_form._check_supported(
                            {"key": field.key, "kind": field.kind,
                             "required": field.required, "label": field.label},
                            letter,
                        )
                    except greenhouse_form.Skip:
                        continue
                    result = form_answers.answer(field, answers, job)
                    if result and greenhouse_form._fits(field, result.value, -1):
                        resolved = result.source
                        break
            present.update(matched)
            if fields[0].required:
                required.update(matched)
            for group in matched:
                totals[group]["questions"] += 1
                totals[group]["required questions"] += fields[0].required
                totals[group]["blocked questions"] += bool(blocked)
                if resolved:
                    totals[group]["answered"] += 1
                    totals[group][f"key:{resolved}"] += 1
        for group in present:
            totals[group]["forms"] += 1
        for group in required:
            totals[group]["required forms"] += 1
    return totals


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="Saved JSON; no network reads")
    parser.add_argument("--place", default=".", help="Location regex, case insensitive")
    parser.add_argument("--title", default="engineer|developer", help="Title regex")
    parser.add_argument("--limit", type=int, default=100, help="Maximum saved forms")
    parser.add_argument("--output", type=Path, help="New JSON file; never overwritten")
    parser.add_argument(
        "--answers", type=Path, default=ROOT / "docs/answers.example.yaml"
    )
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error("--limit must be positive")
    if not args.input and not args.output:
        parser.error("Use --output for a live collection, or --input for offline use.")
    try:
        place, title = re.compile(args.place, re.I), re.compile(args.title, re.I)
    except re.error:
        parser.error("Invalid --place or --title regular expression.")
    if args.output and args.output.exists():
        parser.error("Output already exists; choose a new file.")
    if args.output and not args.output.parent.is_dir():
        parser.error("Output folder does not exist; choose an existing folder.")
    try:
        # An empty saved-answer path keeps this check limited to the given YAML.
        with tempfile.TemporaryDirectory() as folder:
            answers = form_answers.load(args.answers, Path(folder) / "unused.json")
        counts = Counter()
        if args.input:
            rows = json.loads(args.input.read_text("utf-8"))
        else:
            rows, counts = collect(place, title, args.limit)
        totals = summarise(rows, answers)
        if args.output:
            with args.output.open("x", encoding="utf-8") as output:
                json.dump(rows, output, ensure_ascii=False, indent=2)
                output.write("\n")
    except (OSError, UnicodeError, ValueError, KeyError, TypeError, AttributeError):
        parser.exit(1, "Cannot read valid forms or answers, or save output. "
                    "Check file format, answer keys, and file permissions.\n")
    print(f"Forms: {len(rows)}")
    for key, value in counts.items():
        print(f"{key}: {value}")
    print("Group | forms (%) | required forms | questions | rule answers | answer keys")
    for group, values in totals.items():
        share = 100 * values["forms"] / len(rows) if rows else 0
        keys = ", ".join(sorted(key[4:] for key in values if key.startswith("key:")))
        print(f"{group} | {values['forms']} ({share:.1f}%) | "
              f"{values['required forms']} | {values['questions']} | "
              f"{values['answered']} | {keys or 'none'}")
    print("Groups overlap; required forms have at least one required question.")
    print("Rule answers are estimates. Uploads, live widgets, verification, and "
          "submission were not checked. No answer values are printed or saved.")
    return 1 if counts["failed boards or forms"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
