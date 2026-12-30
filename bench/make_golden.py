"""Anonymize real Greenhouse HTML/JSON snapshots into offline golden forms."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

_TITLE = "Backend Engineer"
_KEEP_DATA_ATTRS = {"data-testid"}
_DROP_ATTRS = {
    "action",
    "description",
    "formaction",
    "href",
    "ping",
    "rel",
    "src",
    "srcset",
    "style",
    "target",
}
_DEFAULT_OPTIONS: dict[str, list[str]] = {
    "country": [
        "United States +1",
        "India +91",
        "United Kingdom +44",
        "Canada +1",
        "Germany +49",
    ],
    "candidate-location": [
        "Pune, Maharashtra, India",
        "Punta Arenas, Chile",
        "Pune, Limpopo, South Africa",
        "Bengaluru, Karnataka, India",
    ],
    "school--0": [
        "Example University",
        "National Institute of Technology",
        "Indian Institute of Technology",
    ],
    "degree--0": [
        "Bachelor's Degree",
        "Master's Degree",
        "Doctor of Philosophy (Ph.D.)",
    ],
    "discipline--0": [
        "Computer Science",
        "Software Engineering",
        "Mathematics",
    ],
    "start-month--0": [
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ],
    "end-month--0": [
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
    ],
    "hispanic_ethnicity": [
        "Yes",
        "No",
        "Decline To Self Identify",
    ],
}
_GENERIC_WORDS = {
    "ai",
    "analytics",
    "app",
    "bank",
    "capital",
    "cloud",
    "co",
    "company",
    "corp",
    "corporation",
    "data",
    "digital",
    "financial",
    "global",
    "group",
    "health",
    "holdings",
    "inc",
    "india",
    "international",
    "io",
    "labs",
    "limited",
    "llc",
    "ltd",
    "media",
    "network",
    "networks",
    "one",
    "payments",
    "platform",
    "pvt",
    "services",
    "software",
    "solutions",
    "studio",
    "systems",
    "tech",
    "technologies",
    "technology",
}
_URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"')]+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(
    r"(?<!\w)(?:\+\d{1,3}[\s().-]*)?(?:\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4})(?!\w)"
)
_DOMAIN_RE = re.compile(
    r"\b(?!example\.com\b)(?:[a-z0-9-]+\.)+"
    r"(?:com|io|ai|co|org|net|in|dev|app|tech|us|eu|uk|ca|de|fr)\b",
    re.IGNORECASE,
)
_CONTACT_NAME_RE = re.compile(
    r"\b(contact|reach out to|email)\s+([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,2})\b"
)


def _flex_pattern(term: str) -> re.Pattern[str] | None:
    compact = re.sub(r"[\s._-]+", "", term)
    if len(compact) < 2:
        return None
    parts = [re.escape(ch) for ch in compact]
    body = r"[\s._-]*".join(parts)
    # Use word boundaries for 2-char names so normal words are untouched.
    if len(compact) == 2:
        return re.compile(rf"\b{body}\b", re.IGNORECASE)
    return re.compile(body, re.IGNORECASE)


def _company_patterns(
    company: str, slug: str, also: list[str] | tuple[str, ...] = ()
) -> list[re.Pattern[str]]:
    patterns: list[re.Pattern[str]] = []
    seen: set[str] = set()
    candidates = [company.strip(), slug.strip(), *(str(w).strip() for w in also)]
    for raw in (company, slug):
        for word in re.split(r"[\s._/-]+", raw):
            if len(word) >= 4 and word.casefold() not in _GENERIC_WORDS:
                candidates.append(word)
        stripped = [
            w
            for w in re.split(r"[\s._/-]+", raw)
            if w and w.casefold() not in _GENERIC_WORDS
        ]
        if stripped:
            candidates.append(" ".join(stripped))
    # Sort longest first so full names replace before sub-tokens.
    for term in sorted(candidates, key=len, reverse=True):
        key = re.sub(r"[\s._-]+", "", term).casefold()
        if len(key) < 2 or key in seen:
            continue
        seen.add(key)
        pat = _flex_pattern(term)
        if pat is not None:
            patterns.append(pat)
    return patterns


def _scrub(text: str, patterns: list[re.Pattern[str]]) -> str:
    text = _URL_RE.sub("https://example.com", text)
    text = _EMAIL_RE.sub("contact@example.com", text)
    text = _PHONE_RE.sub("+1-555-0100", text)
    for pat in patterns:
        text = pat.sub("Acme", text)
    text = _DOMAIN_RE.sub("example.com", text)
    text = _CONTACT_NAME_RE.sub(r"\1 Jane Doe", text)
    return text


def _verify_clean(
    content: str,
    company: str,
    slug: str,
    patterns: list[re.Pattern[str]],
    where: str,
    also: list[str] | tuple[str, ...] = (),
) -> None:
    checks: list[re.Pattern[str]] = []
    for raw in (company, slug, *also):
        pat = _flex_pattern(raw)
        if pat is not None:
            checks.append(pat)
    checks.extend(patterns)
    for pat in checks:
        if pat.search(content):
            raise ValueError(f"Company name, slug, or alias leaked in {where}")


def _extract_options(data: dict[str, Any]) -> dict[str, list[str]]:
    options: dict[str, list[str]] = {}
    for section in ("questions", "location_questions"):
        for question in data.get(section) or []:
            if not isinstance(question, dict):
                continue
            for field in question.get("fields") or []:
                values = [
                    str(v["label"])
                    for v in field.get("values") or []
                    if isinstance(v, dict) and v.get("label") is not None
                ]
                if values and field.get("name"):
                    options[str(field["name"])] = values
    for comp in data.get("compliance") or []:
        if not isinstance(comp, dict):
            continue
        for question in comp.get("questions") or []:
            if not isinstance(question, dict):
                continue
            for field in question.get("fields") or []:
                values = [
                    str(v["label"])
                    for v in field.get("values") or []
                    if isinstance(v, dict) and v.get("label") is not None
                ]
                if values and field.get("name"):
                    options[str(field["name"])] = values
    demo = data.get("demographic_questions")
    if isinstance(demo, dict):
        for question in demo.get("questions") or []:
            if not isinstance(question, dict):
                continue
            values = [
                str(v["label"])
                for v in question.get("answer_options") or []
                if isinstance(v, dict) and v.get("label") is not None
            ]
            if values and question.get("id") is not None:
                options[str(question["id"])] = values
    return options


def _is_starred(element: Tag | None) -> bool:
    return bool(element and re.search(r"\*\s*$", element.get_text()))


def _required_keys(form: Tag) -> list[str]:
    required: set[str] = set()
    fieldsets = form.find_all("fieldset")
    for group in form.select(".file-upload"):
        label = group.select_one(".upload-label")
        if label is None:
            continue
        key = str(label.get("id") or "").removeprefix("upload-label-")
        if key and (group.get("aria-required") == "true" or _is_starred(label)):
            required.add(key)
    for control in form.select("input, textarea, select"):
        if (
            control.find_parent(class_="file-upload")
            or control.get("aria-hidden") == "true"
            or control.get("type") == "hidden"
            or control.has_attr("disabled")
        ):
            continue
        cid = str(control.get("id") or "")
        own = form.find("label", attrs={"for": cid}) if cid else None
        is_req = (
            control.has_attr("required")
            or control.get("aria-required") == "true"
            or _is_starred(own)
        )
        if control.get("type") == "checkbox":
            fieldset = control.find_parent("fieldset")
            if fieldset is not None:
                legend = fieldset.find("legend")
                key = str(fieldset.get("id") or f"fieldset-{fieldsets.index(fieldset)}")
                if (
                    is_req
                    or fieldset.get("aria-required") == "true"
                    or _is_starred(legend)
                ):
                    required.add(key)
                continue
        elif control.get("type") == "radio":
            fieldset = control.find_parent("fieldset")
            if fieldset is not None:
                legend = fieldset.find("legend")
                is_req = (
                    is_req
                    or fieldset.get("aria-required") == "true"
                    or _is_starred(legend)
                )
        if cid and is_req:
            required.add(cid)
    return sorted(required)


def _clean_form(form: Tag, patterns: list[re.Pattern[str]]) -> None:
    for node in list(form.find_all(["script", "svg", "style"])):
        node.decompose()
    for comment in list(form.find_all(string=lambda t: isinstance(t, Comment))):
        comment.extract()
    for tag in [form, *form.find_all(True)]:
        for attr in list(tag.attrs):
            low = attr.casefold()
            if (
                low in _DROP_ATTRS
                or low.startswith("on")
                or (low.startswith("data-") and low not in _KEEP_DATA_ATTRS)
            ):
                del tag.attrs[attr]
            elif isinstance(tag.attrs[attr], str):
                tag.attrs[attr] = _scrub(tag.attrs[attr], patterns)
            elif isinstance(tag.attrs[attr], list):
                tag.attrs[attr] = [_scrub(v, patterns) for v in tag.attrs[attr]]
    for text in list(form.find_all(string=True)):
        if isinstance(text, NavigableString) and not isinstance(text, Comment):
            cleaned = _scrub(str(text), patterns)
            if cleaned != str(text):
                text.replace_with(cleaned)


def convert_one(html_path: Path, json_path: Path, out_dir: Path) -> None:
    data = json.loads(json_path.read_text(encoding="utf-8"))
    company = str(data.get("company_name") or "")
    slug = str(data.get("slug") or "")
    also = [str(w) for w in (data.get("also") or []) if str(w).strip()]
    patterns = _company_patterns(company, slug, also)

    soup = BeautifulSoup(html_path.read_text(encoding="utf-8"), "html.parser")
    form = soup.find("form", id="application-form")
    if not isinstance(form, Tag):
        raise ValueError(f"No <form id='application-form'> in {html_path.name}")
    _clean_form(form, patterns)

    # Also scrub any extra domain tokens missed before extracting options.
    html_out = (
        "<!doctype html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        f"  <title>Job Application for {_TITLE} at Acme</title>\n"
        "</head>\n"
        "<body>\n"
        f"  <h1>{_TITLE}</h1>\n"
        f"  {form}\n"
        '  <script src="/shim.js"></script>\n'
        "</body>\n"
        "</html>\n"
    )
    _verify_clean(
        html_out, company, slug, patterns, f"{out_dir / html_path.name}", also
    )

    raw_options = _extract_options(data)
    form_soup = BeautifulSoup(html_out, "html.parser")
    clean_form = form_soup.find("form", id="application-form")
    assert isinstance(clean_form, Tag)
    shell_ids = [
        str(inp.get("id"))
        for shell in clean_form.select(".select-shell")
        if (inp := shell.select_one('input[role="combobox"]')) and inp.get("id")
    ]
    options: dict[str, list[str]] = {}
    for key, labels in raw_options.items():
        if key in shell_ids:
            options[key] = [_scrub(label, patterns) for label in labels]
    for key in shell_ids:
        if key not in options and key in _DEFAULT_OPTIONS:
            options[key] = list(_DEFAULT_OPTIONS[key])

    meta = {
        "options": options,
        "required": _required_keys(clean_form),
    }
    json_out = json.dumps(meta, indent=2, ensure_ascii=False) + "\n"
    _verify_clean(
        json_out, company, slug, patterns, f"{out_dir / json_path.name}", also
    )

    (out_dir / html_path.name).write_text(html_out, encoding="utf-8")
    (out_dir / json_path.name).write_text(json_out, encoding="utf-8")


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(f"Usage: {argv[0]} RAW_DIR OUT_DIR", file=sys.stderr)
        return 2
    raw_dir = Path(argv[1])
    out_dir = Path(argv[2])
    out_dir.mkdir(parents=True, exist_ok=True)
    html_files = sorted(raw_dir.glob("*.html"))
    if not html_files:
        raise SystemExit(f"No .html files in {raw_dir}")
    for html_path in html_files:
        json_path = html_path.with_suffix(".json")
        if not json_path.exists():
            raise SystemExit(f"Missing paired JSON for {html_path.name}")
        convert_one(html_path, json_path, out_dir)
    print(f"Wrote {len(html_files)} golden forms to {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
