"""Tailor one resume per job from verified facts only, then check it before use.

Tailoring never writes new sentences. It selects and orders bullets that the
candidate marked ``verified: true`` in a private facts file, lists only skills
from that file, renders a plain single-column PDF, and re-reads the PDF to prove
that what an applicant tracking system extracts is what was intended.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Sequence

import yaml

from . import (
    dedupe,
    document_library,
    environment,
    market,
    resume_profile,
    skills,
    storage,
)

FACTS_VERSION = 1
BUILDER_VERSION = 1
FACTS_ENV = "JOB_RADAR_RESUME_FACTS_PATH"
DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "facts_path": "resumes/facts.yaml",
    "output_path": "data/tailored-resumes",
    "page_size": "A4",
    "max_pages": 2,
    "min_bullets_per_role": 2,
    "max_bullets_per_role": 4,
    "max_projects": 2,
    "max_skills": 14,
    "max_keyword_mentions": 3,
}
_WEIGHTS = {"required": 3, "preferred": 2, "mentioned": 1}
_FIXED_CREATION_DATE = datetime(2000, 1, 1, tzinfo=timezone.utc)

PLACEHOLDER = re.compile(
    r"\{[^{}]*\}|\[(?:company|role|title|name)\]|\b(?:TODO|TBD|lorem ipsum)\b"
    r"|\bXX+%?",
    re.I,
)
# Claims recruiters discount or that cannot be evidenced; they block a build.
_BANNED = re.compile(
    r"\b(world[- ]class|rock ?star|ninja|guru|wizard|best[- ]in[- ]class|"
    r"visionary|thought leader|game[- ]changer|synergy|10x|unparalleled|"
    r"unmatched)\b",
    re.I,
)
# Cliches and self-ratings that are allowed but worth a second look.
_WEAK = re.compile(
    r"\b(expert|passionate|results[- ]driven|go[- ]getter|self[- ]starter|"
    r"hard[- ]?working|cutting[- ]edge|dynamic)\b",
    re.I,
)
_YEARS_CLAIM = re.compile(r"\b(\d{1,2})\s*\+?\s*(?:years?|yrs?)\b", re.I)
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
_MONTH = re.compile(r"^(\d{4})(?:-(\d{2}))?$")
_PUNCTUATION = str.maketrans({
    "‘": "'", "’": "'", "“": '"', "”": '"',
    "–": "-", "—": "-", "…": "...", " ": " ", "•": "-",
})


class FactsError(ValueError):
    """The facts file cannot be used safely."""


@dataclass(frozen=True)
class Bullet:
    text: str
    tags: tuple[str, ...] = ()


@dataclass(frozen=True)
class Entry:
    title: str
    organization: str = ""
    location: str = ""
    start: str = ""
    end: str = ""
    link: str = ""
    bullets: tuple[Bullet, ...] = ()


@dataclass(frozen=True)
class Facts:
    name: str
    email: str
    phone: str = ""
    location: str = ""
    links: tuple[str, ...] = ()
    headline: str = ""
    summary: str = ""
    skills: tuple[str, ...] = ()
    verified_skills: tuple[str, ...] = ()
    experience: tuple[Entry, ...] = ()
    projects: tuple[Entry, ...] = ()
    education: tuple[Entry, ...] = ()
    certifications: tuple[str, ...] = ()
    unverified: int = 0
    source_hash: str = ""


@dataclass
class Finding:
    severity: str
    message: str


@dataclass
class Tailored:
    facts: Facts
    skills: list[str]
    experience: list[Entry]
    projects: list[Entry]
    coverage: dict[str, list[str]] = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)


def settings_with_defaults(settings: dict[str, Any] | None) -> dict[str, Any]:
    merged = {**DEFAULTS, **(settings or {})}
    override = os.environ.get(FACTS_ENV, "").strip()
    if override:
        merged["facts_path"] = override
    return merged


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _month(value: Any, label: str) -> tuple[int, int] | None:
    text = _text(value).lower()
    if not text or text == "present":
        return None
    match = _MONTH.match(text)
    if not match or not 1 <= int(match.group(2) or 1) <= 12:
        raise FactsError(f"{label} must be YYYY-MM, YYYY, or present")
    return int(match.group(1)), int(match.group(2) or 1)


def _verified_bullets(raw: Any, label: str) -> tuple[tuple[Bullet, ...], int]:
    bullets: list[Bullet] = []
    unverified = 0
    for index, item in enumerate(raw or []):
        if not isinstance(item, dict) or not _text(item.get("text")):
            raise FactsError(f"{label} bullet {index + 1} needs text and verified")
        if item.get("verified") is not True:
            unverified += 1
            continue
        tags = tuple(_text(tag) for tag in item.get("skills") or [] if _text(tag))
        bullets.append(Bullet(_text(item["text"]), tags))
    return tuple(bullets), unverified


def _entries(raw: Any, label: str, title_key: str) -> tuple[tuple[Entry, ...], int]:
    entries: list[Entry] = []
    unverified = 0
    for index, item in enumerate(raw or []):
        if not isinstance(item, dict) or not _text(item.get(title_key)):
            raise FactsError(f"{label} {index + 1} needs {title_key}")
        name = f"{label} {index + 1}"
        if item.get("verified") is False:
            unverified += 1
            continue
        start = _month(item.get("start"), f"{name} start")
        end = _month(item.get("end"), f"{name} end")
        if start and end and start > end:
            raise FactsError(f"{name} ends before it starts")
        today = date.today()
        for value in (start, end):
            if value and value > (today.year, today.month):
                raise FactsError(f"{name} has a date in the future")
        bullets, skipped = _verified_bullets(item.get("bullets"), name)
        unverified += skipped
        entries.append(Entry(
            title=_text(item.get(title_key)),
            organization=_text(item.get("company") or item.get("school")),
            location=_text(item.get("location")),
            start=_text(item.get("start")),
            end=_text(item.get("end")),
            link=_text(item.get("link")),
            bullets=bullets,
        ))
    return tuple(entries), unverified


def load_facts(path: str | Path) -> Facts:
    """Parse and structurally validate the private facts file."""
    source = Path(path).expanduser()
    if not source.is_file():
        raise FactsError(f"resume facts file not found: {source.name}")
    raw_bytes = source.read_bytes()
    try:
        data = yaml.safe_load(raw_bytes) or {}
    except yaml.YAMLError as exc:
        raise FactsError("resume facts file is not valid YAML") from exc
    if not isinstance(data, dict) or data.get("version") != FACTS_VERSION:
        raise FactsError(f"resume facts file must declare version: {FACTS_VERSION}")
    person = data.get("person") or {}
    name, email = _text(person.get("name")), _text(person.get("email"))
    if not name or not _EMAIL.match(email):
        raise FactsError("person.name and a valid person.email are required")
    summary = data.get("summary") or {}
    if summary and not isinstance(summary, dict):
        raise FactsError("summary must be a mapping with text and verified")
    experience, skipped_experience = _entries(data.get("experience"), "experience", "title")
    projects, skipped_projects = _entries(data.get("projects"), "project", "name")
    education, skipped_education = _entries(data.get("education"), "education", "degree")
    listed_skills: list[str] = []
    verified_skills: list[str] = []
    for item in data.get("skills") or []:
        label = _text(item.get("name") if isinstance(item, dict) else item)
        if not label:
            continue
        listed_skills.append(label)
        if isinstance(item, dict) and item.get("verified") is True:
            verified_skills.append(label)
    return Facts(
        name=name,
        email=email,
        phone=_text(person.get("phone")),
        location=_text(person.get("location")),
        links=tuple(_text(link) for link in person.get("links") or [] if _text(link)),
        headline=_text(data.get("headline")),
        summary=_text(summary.get("text")) if summary.get("verified") is True else "",
        skills=tuple(listed_skills),
        verified_skills=tuple(verified_skills),
        experience=experience,
        projects=projects,
        education=education,
        certifications=tuple(
            _text(item) for item in data.get("certifications") or [] if _text(item)
        ),
        unverified=skipped_experience + skipped_projects + skipped_education
        + int(bool(summary) and summary.get("verified") is not True),
        source_hash=hashlib.sha256(raw_bytes).hexdigest(),
    )


def _terms(text: str) -> set[str]:
    return set(skills.find_terms(text))


def _canonical(label: str) -> str | None:
    return skills.canonical_term(label)


def _evidence_text(facts: Facts) -> str:
    """Verified bullets and summary: the only text that can back a listed skill."""
    lines = [facts.summary] + [
        bullet.text
        for entry in (*facts.experience, *facts.projects)
        for bullet in entry.bullets
    ]
    return "\n".join(line for line in lines if line)


def _skill_shown_by(skill: str, text: str) -> bool:
    term = _canonical(skill)
    if term:
        return market.term_pattern(term).search(text) is not None
    pattern = rf"(?<![A-Za-z0-9]){re.escape(skill)}(?![A-Za-z0-9])"
    return re.search(pattern, text, re.I) is not None


def supported_skills(facts: Facts) -> tuple[list[str], list[str]]:
    """Split listed skills into (shown, left out) by verified evidence.

    A skill is listed only when a verified bullet or the verified summary shows
    it, or when the candidate marked that skill itself ``verified: true``.
    """
    evidence = _evidence_text(facts)
    explicit = {skill.lower() for skill in facts.verified_skills}
    shown, left_out = [], []
    for skill in facts.skills:
        if skill.lower() in explicit or _skill_shown_by(skill, evidence):
            shown.append(skill)
        else:
            left_out.append(skill)
    return shown, left_out


def _experience_months(facts: Facts) -> int:
    today = date.today()
    spans: list[tuple[int, int]] = []
    for entry in facts.experience:
        start = _month(entry.start, entry.title)
        if not start:
            continue
        end = _month(entry.end, entry.title) or (today.year, today.month)
        spans.append((start[0] * 12 + start[1], end[0] * 12 + end[1] + 1))
    total, current_end = 0, 0
    for start_index, end_index in sorted(spans):
        start_index = max(start_index, current_end)
        if end_index > start_index:
            total += end_index - start_index
            current_end = end_index
    return total


def _all_texts(facts: Facts) -> list[str]:
    texts = [facts.headline, facts.summary, *facts.skills, *facts.certifications]
    for entry in (*facts.experience, *facts.projects, *facts.education):
        texts.extend([entry.title, entry.organization])
        texts.extend(bullet.text for bullet in entry.bullets)
    return [text for text in texts if text]


def lint_facts(facts: Facts) -> list[Finding]:
    """Find overselling, placeholders, inconsistent claims, and sloppy spelling."""
    findings: list[Finding] = []
    texts = _all_texts(facts)
    seen: set[str] = set()
    for text in texts:
        if banned := _BANNED.search(text):
            findings.append(Finding("error", f"remove unverifiable hype: '{banned.group(0)}'"))
        if weak := _WEAK.search(text):
            findings.append(Finding("warning", f"self-rating or cliche: '{weak.group(0)}'"))
        if placeholder := PLACEHOLDER.search(text):
            findings.append(Finding("error", f"placeholder left in: '{placeholder.group(0)}'"))
        for term in _terms(text):
            written = market.term_pattern(term).search(text)
            display = market.display_name(term)
            if (
                written
                and written.group(0).lower() == display.lower()
                and written.group(0) != display
                and any(character.isupper() for character in display)
            ):
                findings.append(
                    Finding("warning", f"write '{display}', not '{written.group(0)}'")
                )
        key = text.lower()
        if key in seen and len(text) > 30:
            findings.append(Finding("error", f"duplicate text: '{text[:60]}'"))
        seen.add(key)
    years = _experience_months(facts) // 12
    for text in [facts.headline, facts.summary] + [
        bullet.text for entry in facts.experience for bullet in entry.bullets
    ]:
        for claim in _YEARS_CLAIM.finditer(text):
            if int(claim.group(1)) > years:
                findings.append(Finding(
                    "error",
                    f"claims {claim.group(0)} but dated experience is {years} years",
                ))
    _shown, left_out = supported_skills(facts)
    if left_out:
        findings.append(Finding(
            "warning",
            f"{len(left_out)} listed skill(s) left out because no verified bullet "
            "shows them (add a true bullet, or mark the skill verified: true): "
            + ", ".join(left_out),
        ))
    if facts.unverified:
        findings.append(Finding(
            "warning", f"{facts.unverified} unverified item(s) are excluded"
        ))
    if not any(entry.bullets for entry in (*facts.experience, *facts.projects)):
        findings.append(Finding(
            "error",
            "no verified bullets yet: review the facts file and mark true lines "
            "verified: true",
        ))
    return findings


def _score(bullet: Bullet, weights: dict[str, int]) -> int:
    terms = _terms(bullet.text) | {
        term for tag in bullet.tags if (term := _canonical(tag))
    }
    return sum(weights.get(term, 0) for term in terms)


def _pick(
    bullets: Sequence[Bullet],
    weights: dict[str, int],
    counts: dict[str, int],
    settings: dict[str, Any],
) -> tuple[Bullet, ...]:
    ranked = sorted(
        enumerate(bullets), key=lambda pair: (-_score(pair[1], weights), pair[0])
    )
    cap = int(settings["max_keyword_mentions"])
    chosen: list[Bullet] = []
    for _index, bullet in ranked:
        if len(chosen) >= int(settings["max_bullets_per_role"]):
            break
        mentioned = [term for term in _terms(bullet.text) if term in weights]
        stuffed = any(counts.get(term, 0) >= cap for term in mentioned)
        if stuffed and len(chosen) >= int(settings["min_bullets_per_role"]):
            continue
        chosen.append(bullet)
        for term in mentioned:
            counts[term] = counts.get(term, 0) + 1
    return tuple(chosen)


def _shingles(text: str, size: int = 8) -> set[str]:
    words = re.findall(r"[a-z0-9+#./]+", text.lower())
    return {" ".join(words[index:index + size]) for index in range(len(words) - size + 1)}


def tailor(
    facts: Facts,
    requirements: Iterable[tuple[str, str]],
    description: str,
    settings: dict[str, Any] | None = None,
) -> Tailored:
    """Select verified content for one job; never add a claim that is not in facts."""
    config = settings_with_defaults(settings)
    weights: dict[str, int] = {}
    for term, kind in requirements:
        weights[term] = max(weights.get(term, 0), _WEIGHTS.get(kind, 1))
    supported, _left_out = supported_skills(facts)
    skills = sorted(
        enumerate(supported),
        key=lambda pair: (-weights.get(_canonical(pair[1]) or "", 0), pair[0]),
    )
    shown_skills = [skill for _index, skill in skills[: int(config["max_skills"])]]
    counts: dict[str, int] = {}
    for skill in shown_skills:
        listed = _canonical(skill)
        if listed is not None and listed in weights:
            counts[listed] = counts.get(listed, 0) + 1
    # A role or project appears only with at least one verified bullet.
    experience = [
        Entry(**{**asdict(entry), "bullets": _pick(entry.bullets, weights, counts, config)})
        for entry in facts.experience
        if entry.bullets
    ]
    ranked_projects = sorted(
        enumerate(facts.projects),
        key=lambda pair: (
            -sum(_score(bullet, weights) for bullet in pair[1].bullets), pair[0]
        ),
    )
    projects = [
        Entry(**{**asdict(entry), "bullets": _pick(entry.bullets, weights, counts, config)})
        for _index, entry in ranked_projects
        if entry.bullets
    ][: int(config["max_projects"])]
    result = Tailored(facts, shown_skills, experience, projects)
    shown = resume_text(result)
    facts_text = " ".join(_all_texts(facts))
    coverage: dict[str, list[str]] = {"shown": [], "not_selected": [], "not_in_facts": []}
    for term, weight in sorted(weights.items(), key=lambda pair: (-pair[1], pair[0])):
        if weight < _WEIGHTS["preferred"]:
            continue
        label = market.display_name(term)
        if market.term_pattern(term).search(shown):
            coverage["shown"].append(label)
        elif market.term_pattern(term).search(facts_text):
            coverage["not_selected"].append(label)
        else:
            coverage["not_in_facts"].append(label)
    result.coverage = coverage
    copied = _shingles(shown) & _shingles(description)
    if copied:
        result.findings.append(Finding(
            "warning",
            f"{len(copied)} eight-word run(s) match the job ad word for word",
        ))
    for term, count in counts.items():
        if count > int(config["max_keyword_mentions"]):
            result.findings.append(Finding(
                "warning",
                f"'{market.display_name(term)}' appears {count} times",
            ))
    return result


_MONTH_NAMES = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)


def _display_month(value: str) -> str:
    match = _MONTH.match(value.strip())
    if not match:
        return "Present" if value.strip().lower() == "present" else value
    if not match.group(2):
        return match.group(1)
    return f"{_MONTH_NAMES[int(match.group(2)) - 1]} {match.group(1)}"


def tailored_facts(tailored: Tailored) -> Facts:
    """Return facts restricted to what the tailored resume actually shows."""
    return Facts(
        name=tailored.facts.name,
        email=tailored.facts.email,
        summary=tailored.facts.summary,
        experience=tuple(tailored.experience),
        projects=tuple(tailored.projects),
    )


def _dates(entry: Entry) -> str:
    if not entry.start:
        return _display_month(entry.end) if entry.end else ""
    return f"{_display_month(entry.start)} - {_display_month(entry.end or 'present')}"


def _lines(tailored: Tailored) -> list[tuple[str, str]]:
    """Return (kind, text) lines in reading order; the PDF renders exactly these."""
    facts = tailored.facts
    contact = (facts.email, facts.phone, facts.location, *facts.links)
    lines = [("name", facts.name), ("contact", " | ".join(v for v in contact if v))]
    if facts.headline:
        lines.append(("text", facts.headline))
    if facts.summary:
        lines += [("heading", "SUMMARY"), ("text", facts.summary)]
    if tailored.skills:
        lines += [("heading", "SKILLS"), ("text", ", ".join(tailored.skills))]
    sections = (("EXPERIENCE", tailored.experience), ("PROJECTS", tailored.projects))
    for heading, entries in sections:
        if entries:
            lines.append(("heading", heading))
        for entry in entries:
            parts = (entry.title, entry.organization, entry.location, _dates(entry))
            lines.append(("entry", " | ".join(value for value in parts if value)))
            if entry.link:
                lines.append(("text", entry.link))
            lines.extend(("bullet", f"- {bullet.text}") for bullet in entry.bullets)
    if facts.education:
        lines.append(("heading", "EDUCATION"))
        for entry in facts.education:
            school = (entry.title, entry.organization, _dates(entry))
            lines.append(("entry", " | ".join(value for value in school if value)))
    if facts.certifications:
        lines.append(("heading", "CERTIFICATIONS"))
        lines.extend(("text", item) for item in facts.certifications)
    return lines


def resume_text(tailored: Tailored) -> str:
    """Return the exact text content that the PDF renders, in reading order."""
    return "\n".join(text for _kind, text in _lines(tailored))


def _latin1(text: str) -> str:
    cleaned = text.translate(_PUNCTUATION)
    try:
        cleaned.encode("latin-1")
    except UnicodeEncodeError as exc:
        raise FactsError(
            f"unsupported character {cleaned[exc.start]!r}; use plain text"
        ) from exc
    return cleaned


def render_pdf(tailored: Tailored, path: Path, page_size: str = "A4") -> None:
    """Render a single-column, text-based PDF that parses cleanly."""
    from fpdf import FPDF

    pdf = FPDF(format=page_size, unit="mm")
    pdf.set_creation_date(_FIXED_CREATION_DATE)
    pdf.set_title(_latin1(f"{tailored.facts.name} - Resume"))
    pdf.set_author(_latin1(tailored.facts.name))
    pdf.set_margins(16, 14, 16)
    pdf.set_auto_page_break(True, margin=14)
    pdf.add_page()
    width = pdf.epw
    styles = {
        "name": ("B", 16, 8), "contact": ("", 9.5, 5), "heading": ("B", 11, 6),
        "entry": ("B", 10, 5), "bullet": ("", 10, 5), "text": ("", 10, 5),
    }
    for kind, line in _lines(tailored):
        style, size, height = styles[kind]
        if kind == "heading":
            pdf.ln(2.5)
        elif kind == "entry":
            pdf.ln(1)
        pdf.set_font("Helvetica", style, size)
        indent = 3 if kind == "bullet" else 0
        pdf.set_x(pdf.l_margin + indent)
        pdf.multi_cell(
            width - indent, height, _latin1(line), new_x="LMARGIN", new_y="NEXT"
        )
        if kind == "heading":
            pdf.line(pdf.l_margin, pdf.get_y(), pdf.l_margin + width, pdf.get_y())
            pdf.ln(1)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_bytes(bytes(pdf.output()))
    os.chmod(path, 0o600)


def check_pdf(path: Path, tailored: Tailored, max_pages: int) -> list[Finding]:
    """Re-read the PDF the way an ATS would and confirm nothing was lost."""
    from pypdf import PdfReader

    reader = PdfReader(path)
    findings: list[Finding] = []
    if len(reader.pages) > max_pages:
        findings.append(Finding("error", f"resume is {len(reader.pages)} pages; limit is {max_pages}"))
    extracted = " ".join(" ".join(page.extract_text() or "" for page in reader.pages).split())
    for value, label in ((tailored.facts.name, "name"), (tailored.facts.email, "email")):
        if _latin1(value) not in extracted:
            findings.append(Finding("error", f"{label} does not survive text extraction"))
    for skill in tailored.skills:
        term = _canonical(skill)
        found = (
            market.term_pattern(term).search(extracted)
            if term else _latin1(skill) in extracted
        )
        if not found:
            findings.append(Finding("error", f"skill '{skill}' does not survive text extraction"))
    return findings


def _safe_name(name: str) -> str:
    return "-".join(re.findall(r"[A-Za-z0-9]+", name)) or "Resume"


def _job(job_id: str) -> tuple[str, str, str, list[tuple[str, str]]]:
    connection = storage.connect(dedupe.DATABASE_PATH)
    try:
        row = connection.execute(
            "SELECT title,company,description FROM market_jobs WHERE job_id=?", (job_id,)
        ).fetchone()
        if not row:
            raise ValueError("unknown market job")
        stored = connection.execute(
            "SELECT normalized_term,requirement_type FROM job_requirements WHERE job_id=?",
            (job_id,),
        ).fetchall()
    finally:
        connection.close()
    description = str(row[2] or "")
    extracted = market.extract_requirements(description)
    requirements = (
        [(str(item["normalized_term"]), str(item["requirement_type"])) for item in extracted]
        if extracted else [(str(term), str(kind)) for term, kind in stored]
    )
    return str(row[0] or ""), str(row[1] or ""), description, requirements


def build_for_job(job_id: str, settings: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build, check, and store one tailored resume; output is content-addressed."""
    config = settings_with_defaults(settings)
    facts = load_facts(config["facts_path"])
    _title, _company, description, requirements = _job(job_id)
    tailored = tailor(facts, requirements, description, config)
    findings = lint_facts(facts) + tailored.findings
    root = Path(str(config["output_path"])).expanduser()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    staging = root / job_id / ".staging.pdf"
    render_pdf(tailored, staging, str(config["page_size"]))
    findings += check_pdf(staging, tailored, int(config["max_pages"]))
    digest = hashlib.sha256(staging.read_bytes()).hexdigest()
    final = root / job_id / digest[:16] / f"{_safe_name(facts.name)}-Resume.pdf"
    final.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.replace(staging, final)
    report = {
        "builder_version": BUILDER_VERSION,
        "facts_hash": facts.source_hash,
        "resume_hash": digest,
        "coverage": tailored.coverage,
        "errors": [item.message for item in findings if item.severity == "error"],
        "warnings": [item.message for item in findings if item.severity == "warning"],
    }
    report_path = final.with_name("report.json")
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    os.chmod(report_path, 0o600)
    return {
        **report,
        "path": str(final),
        "version": f"tailored-{digest[:8]}",
        "text": resume_text(tailored),
        "evidence": "\n".join([
            _evidence_text(tailored_facts(tailored)), ", ".join(tailored.skills)
        ]),
    }


_SECTION_NAMES = {
    "summary": r"(professional )?summary|profile|about( me)?|objective",
    "experience": r"(professional |work )?experience|employment( history)?|work history",
    "projects": r"(personal |key |selected )?projects",
    "skills": r"(technical |core |key )?skills|technologies|tech stack|skills (and|&) tools",
    "education": r"education|academics?",
    "certifications": r"certifications?|licen[cs]es?( (and|&) certifications)?|achievements",
}
_SECTION = {
    name: re.compile(rf"^\s*(?:{pattern})\s*:?\s*$", re.I)
    for name, pattern in _SECTION_NAMES.items()
}
# Bullet glyphs, including control and private-use characters that LaTeX and
# Word PDFs emit for "•" after text extraction.
_BULLET = re.compile(
    r"^\s*(?:[•▪●◦‣⁃∙\x80-\x9f]\s*"
    r"|[*–\-]\s+)"
)
_MONTHS = {name: index for index, name in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1
)}
_DATE = r"(?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{4}|\d{1,2}/\d{4}|\d{4})"
_RANGE = re.compile(
    rf"({_DATE})\s*(?:-|–|—|to)\s*({_DATE}|present|current|now|till date|ongoing)",
    re.I,
)
_PHONE = re.compile(r"\+?\d[\d ()\-]{8,}\d")
_LINK = re.compile(r"(?:https?://)?(?:www\.)?(?:github\.com|linkedin\.com|gitlab\.com)/\S+", re.I)


def _draft_month(value: str) -> str:
    text = value.strip().lower()
    if text in {"present", "current", "now", "till date", "ongoing"}:
        return "present"
    if match := re.match(r"(\d{1,2})/(\d{4})$", text):
        return f"{match.group(2)}-{int(match.group(1)):02d}"
    if match := re.match(r"([a-z]{3})[a-z]*\.?\s+(\d{4})$", text):
        return f"{match.group(2)}-{_MONTHS.get(match.group(1), 1):02d}"
    return text


def _draft_entries(lines: list[str], title_key: str) -> list[dict[str, Any]]:
    """Group a section into entries: header lines followed by bullet lines."""
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for line in lines:
        bullet = _BULLET.match(line)
        if bullet and current is not None:
            current["bullets"].append({"text": line[bullet.end():].strip(), "verified": False})
            continue
        if current is not None and current["bullets"] and not _RANGE.search(line):
            previous = current["bullets"][-1]
            if previous["text"].endswith(".") and line[:1].isupper():
                # A finished sentence followed by a capitalised line usually
                # starts a bullet whose glyph was lost in extraction.
                previous = {"text": "", "verified": False}
                current["bullets"].append(previous)
            # Otherwise PDF extraction wrapped a long bullet onto a new line.
            previous["text"] = f"{previous['text']} {line.strip()}".strip()
            continue
        dates = _RANGE.search(line)
        header = _RANGE.sub("", line).strip(" |,-–—\t")
        if current is None or current["bullets"] or dates and current.get("start"):
            current = {title_key: header, "bullets": []}
            entries.append(current)
        elif header:
            key = "school" if title_key == "degree" else "company"
            if current.get(key):
                current[key] += " " + header
            else:
                current[key] = header
        if dates:
            current["start"] = _draft_month(dates.group(1))
            current["end"] = _draft_month(dates.group(2))
    for entry in entries:
        if not entry["bullets"]:
            entry.pop("bullets")
    return [entry for entry in entries if entry.get(title_key)]


def draft_facts(text: str) -> dict[str, Any]:
    """Draft a facts mapping from resume text; every line starts unverified.

    This is a best-effort starting point. Each line still needs a human to
    correct its section, dates, and wording and then mark it verified.
    """
    lines = [" ".join(line.split()) for line in text.splitlines() if line.strip()]
    email = next((match.group(0) for line in lines if (match := re.search(r"[^@\s|,]+@[^@\s|,]+\.[A-Za-z]{2,}", line))), "")
    phone = next((match.group(0).strip() for line in lines[:8] if (match := _PHONE.search(line))), "")
    links = [match.group(0) for line in lines[:8] for match in _LINK.finditer(line)]
    sections: dict[str, list[str]] = {name: [] for name in _SECTION}
    preamble: list[str] = []
    current: str | None = None
    for line in lines:
        heading = next((name for name, pattern in _SECTION.items() if pattern.match(line)), None)
        if heading:
            current = heading
            continue
        (sections[current] if current else preamble).append(line)
    name = next(
        (line for line in preamble if "@" not in line and not _PHONE.search(line) and len(line.split()) <= 5),
        "",
    )
    skill_text = " ".join(sections["skills"])
    listed = [
        part.strip(" .")
        for part in re.split(r"[,|•;]|\s{2,}|:\s", skill_text)
        if 0 < len(part.strip(" .")) <= 30
    ]
    skills_found = [
        skills.display_name(term) for term in skills.find_terms(skill_text or text)
    ]
    summary = " ".join(sections["summary"])
    return {
        "version": FACTS_VERSION,
        "person": {
            "name": name,
            "email": email,
            "phone": phone,
            "location": "",
            "links": links,
        },
        "headline": "",
        "summary": {"text": summary, "verified": False} if summary else None,
        "skills": skills_found or listed,
        "experience": _draft_entries(sections["experience"], "title"),
        "projects": _draft_entries(sections["projects"], "name"),
        "education": [
            {**entry, "verified": False}
            for entry in _draft_entries(sections["education"], "degree")
        ],
        "certifications": [_BULLET.sub("", line) for line in sections["certifications"]],
    }


_DRAFT_HEADER = """\
# DRAFT generated from {source} by job_radar.resume_builder --draft-from.
# Nothing here is used until you review it:
#   1. Fix sections, titles, companies, and dates (YYYY-MM or present).
#   2. Delete anything untrue, vague, or that you cannot explain in an interview.
#   3. Change `verified: false` to `verified: true` line by line. Skills are
#      listed only when a verified bullet shows them (or as
#      `- {{name: Linux, verified: true}}`).
#   4. Run: .venv/bin/python -m job_radar.resume_builder --lint
# See docs/resume-facts.example.yaml for the full format.
"""


def write_draft(source: Path, destination: Path) -> dict[str, int]:
    """Write a private draft facts file and return only counts, never content."""
    from .resume_profile import _extract_text

    if destination.exists():
        raise FactsError(f"{destination.name} already exists; move it before drafting")
    data = draft_facts(_extract_text(source))
    if data["summary"] is None:
        data.pop("summary")
    destination.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    body = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)
    destination.write_text(_DRAFT_HEADER.format(source=source.name) + body, encoding="utf-8")
    os.chmod(destination, 0o600)
    return {
        "name_found": int(bool(data["person"]["name"])),
        "email_found": int(bool(data["person"]["email"])),
        "skills": len(data["skills"]),
        "experience_entries": len(data["experience"]),
        "experience_bullets": sum(len(entry.get("bullets", [])) for entry in data["experience"]),
        "project_entries": len(data["projects"]),
        "education_entries": len(data["education"]),
    }


def _main(argv: Sequence[str] | None = None) -> int:
    from . import main as app

    parser = argparse.ArgumentParser(description="Check facts or build a tailored resume.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--lint", action="store_true", help="check the facts file only")
    group.add_argument("--job", help="build a tailored resume for a job id or prefix")
    group.add_argument(
        "--draft-from",
        metavar="PDF",
        nargs="?",
        const="",
        help="draft an unverified facts file from a resume PDF (default: the "
        "application resume); prints counts only",
    )
    args = parser.parse_args(argv)
    environment.load_env_file()
    loaded = app.load_config()
    config = settings_with_defaults(loaded.get("resume_tailoring"))
    if args.draft_from is not None:
        source = (
            Path(args.draft_from).expanduser()
            if args.draft_from
            else resume_profile.application_resume_path(
                document_library.resume_paths(loaded.get("resume") or {})
            )
        )
        counts = write_draft(source, Path(str(config["facts_path"])).expanduser())
        for key, value in counts.items():
            print(f"{key}: {value}")
        print(f"wrote draft {config['facts_path']} from {source.name}; review it next")
        return 0
    if args.lint:
        facts = load_facts(config["facts_path"])
        findings = lint_facts(facts)
        for finding in findings:
            print(f"{finding.severity}: {finding.message}")
        print(f"{len(_all_texts(facts))} verified items checked")
        return 1 if any(item.severity == "error" for item in findings) else 0
    result = build_for_job(market.resolve_market_job_id(args.job), config)
    for message in result["errors"]:
        print(f"error: {message}")
    for message in result["warnings"]:
        print(f"warning: {message}")
    print(json.dumps(result["coverage"], indent=2))
    print(f"wrote {result['path']}")
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(_main())
