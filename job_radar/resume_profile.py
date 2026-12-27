"""Build and cache a Job Radar search profile from the current resume PDF."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from . import skills as skill_taxonomy

PROFILE_VERSION = 5
APPLICATION_RESUME_ENV = "JOB_RADAR_APPLICATION_RESUME_PATH"


def _source_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def file_hash(path: str | Path) -> str:
    """Return the SHA-256 of one resume file, used to pin what gets uploaded."""
    return _source_hash(Path(path).expanduser())


def application_resume_path(configured: str | list[str] | None) -> Path:
    """Return the one resume file that applications upload and cite as evidence.

    The environment override wins; otherwise the first existing configured path.
    """
    override = os.environ.get(APPLICATION_RESUME_ENV, "").strip()
    if override:
        candidates = [override]
    elif isinstance(configured, str):
        candidates = [configured]
    else:
        candidates = [str(value) for value in configured or []]
    for value in candidates:
        path = Path(value).expanduser()
        if path.is_file():
            return path
    raise RuntimeError("an existing application resume file is required")


# PDF extraction sometimes splits short acronyms ("A WS" for "AWS").
_SPLIT_AWS = re.compile(r"(?<![A-Za-z0-9])([Aa]) ([Ww][Ss])(?![A-Za-z0-9])")


def _repair_text(text: str) -> str:
    """Repair common PDF text-extraction splits, preserving the original case."""
    return _SPLIT_AWS.sub(r"\1\2", text)


def _extract_text(path: Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise RuntimeError("Install project requirements to read the resume PDF") from exc

    reader = PdfReader(path)
    return "\n".join(page.extract_text() or "" for page in reader.pages)


# Job titles that only count when the CV gives them to its owner. "Developer" is
# read as "engineer", and spaces and hyphens are optional.
_NAMED_ROLES = (
    "data engineer", "data scientist", "data analyst", "machine learning engineer",
    "ml engineer", "mlops engineer", "ai engineer", "devops engineer",
    "site reliability engineer", "platform engineer", "cloud engineer",
    "full stack engineer", "frontend engineer", "mobile engineer",
    "android engineer", "ios engineer", "embedded engineer", "security engineer",
)
_ROLE_PATTERNS = {
    role: re.compile(
        r"(?<![a-z])"
        + role.replace("frontend", "front end")
        .replace("engineer", "(?:engineer|developer)")
        .replace(" ", r"[\s\-]*")
        + r"(?![a-z])",
        re.I,
    )
    for role in _NAMED_ROLES
}
_OTHER_PERSON_BEFORE = re.compile(
    r"\b(?:with|for|to|by|alongside|support(?:ed|ing)?|help(?:ed|ing)?|"
    r"mentor(?:ed|ing)|manag(?:ed|ing)|hir(?:ed|ing))\s+"
    r"(?:(?:a|an|the|our|their|other|another|one|two|senior|lead|junior)\s+"
    r"(?:[a-z-]+\s+){0,2})*$",
    re.I,
)
_LOWERCASE_WORD = re.compile(r"\b(?!(?:and|of|the)\b)[a-z]{2,}")
_AFTER_HEADING_TITLE = re.compile(r"\s*(?:$|[^\sa-z]|(?:at|with|in|for|and)\s)")
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_HEADER_LINES = 10
_MAX_HEADING = 80


def _named_roles(text: str) -> list[str]:
    """Return the listed job titles that the CV gives to its owner, in CV order."""
    found: list[str] = []
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    for index, line in enumerate(lines):
        matches = sorted(
            (match.start(), role, match)
            for role, pattern in _ROLE_PATTERNS.items()
            for match in pattern.finditer(line)
        )
        for start, role, match in matches:
            before, after = line[:start], line[match.end() :]
            heading = (
                len(line) <= _MAX_HEADING
                and not _LOWERCASE_WORD.search(before)
                and _AFTER_HEADING_TITLE.match(after)
            )
            own = index < _HEADER_LINES or _YEAR.search(line) or heading
            if (
                own
                and role not in found
                and not _OTHER_PERSON_BEFORE.search(before)
                and not re.match(r"\s+teams?\b", after, re.I)
            ):
                found.append(role)
    return found


def _primary_languages(text: str, skills: list[str]) -> list[str]:
    """Return the two languages the CV names first, single mentions last."""
    mentions = {
        term: [match.start() for match in skill_taxonomy.term_pattern(term).finditer(text)]
        for term in skills
        if skill_taxonomy.category(term) == "language"
    }
    # Counting alone lets one detailed side project outrank the CV's own headline.
    return sorted(mentions, key=lambda term: (len(mentions[term]) < 2, mentions[term][0]))[:2]


_MAX_YEARS = 40
_STATED_YEARS = re.compile(
    r"(?<![\d.])(\d{1,2})(?:\.\d+)?(?:\s*[-–]\s*\d{1,2})?"
    r"(?:\s*\+\s*(?:years?|yrs?)\b(?!\s+(?:old|warranty))"
    r"(?!\s+of\s+(?:[\w-]+\s+){0,2}(?:data|records?|history|logs?|transactions?|events?|reports?|documents?)\b)"
    r"|\s*(?:years?|yrs?)\b['’]?\s+"
    r"(?:(?:of\s+)?(?:[\w/+#.-]+\s+){0,4}?experience\b"
    r"|(?:at|in|as|with|building|developing|designing|writing|shipping|working|"
    r"delivering|leading|running|creating|maintaining|engineering)\b))",
    re.I,
)
# "for a bank with 20+ years in retail" is the employer's age.
_EMPLOYER_BEFORE = re.compile(
    r"\b(?:company|firm|bank|startup|team|client|customer|business|"
    r"organi[sz]ation|platform|system|product)\s+(?:with|of|having|has|for)\s+"
    r"(?:over\s+|about\s+|nearly\s+|more than\s+)?$",
    re.I,
)
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_CURRENT_RANGE = re.compile(
    rf"(?:\b({'|'.join(_MONTHS)})[a-z]*\.?,?\s*|(?<!\d)(0?[1-9]|1[0-2])\s*[/.]\s*)?"
    r"\b((?:19|20)\d{2})\s*(?:-|–|—|\bto\b|\btill\b|\buntil\b)\s*"
    r"(?:present|current|now|today|ongoing|till date)\b",
    re.I,
)


def _years_of_experience(text: str, today: date) -> int | None:
    """Return stated years, else whole years since the oldest still-current range."""
    for match in _STATED_YEARS.finditer(text):
        years = int(match.group(1))
        if years <= _MAX_YEARS and not _EMPLOYER_BEFORE.search(
            text[: match.start()][-80:]
        ):
            return years
    worked = []
    for match in _CURRENT_RANGE.finditer(text):
        name, number, year = match.groups()
        month = _MONTHS.index(name.lower()) + 1 if name else int(number or 1)
        worked.append(((today.year - int(year)) * 12 + today.month - month) // 12)
    return max((years for years in worked if 0 <= years <= _MAX_YEARS), default=None)


def _roles_for(
    skills: list[str],
    text: str,
    named_roles: list[str],
    primary_languages: list[str],
) -> list[str]:
    roles = ["backend engineer", "software engineer"]
    if "python" in skills:
        roles.append("python backend engineer")
    if "go" in skills:
        roles.append("golang backend engineer")
    roles.extend(
        f"{language} backend engineer"
        for language in primary_languages
        if language not in {"python", "go"}
    )
    if "fastapi" in skills or "django" in skills:
        roles.append("api engineer")
    if "aws" in skills or "docker" in skills or "systemd" in skills:
        roles.append("platform engineer")
    if "full-stack" in text or "full stack" in text:
        roles.append("full stack engineer")
    return list(dict.fromkeys([*named_roles, *roles]))


def build_profile(
    text: str, source_path: Path, source_hash: str, *, today: date | None = None
) -> dict[str, Any]:
    """Create a focused role and skills profile from extracted resume text."""
    repaired = _repair_text(text)
    skills = skill_taxonomy.find_terms(repaired)
    normalized = repaired.lower()
    primary_languages = _primary_languages(repaired, skills)
    named_roles = _named_roles(repaired)
    return {
        "version": PROFILE_VERSION,
        "source_path": str(source_path),
        "source_hash": source_hash,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "roles": _roles_for(skills, normalized, named_roles, primary_languages),
        "skills": skills,
        "primary_languages": primary_languages,
        "named_roles": named_roles,
        "years_of_experience": _years_of_experience(repaired, today or date.today()),
    }


def _cached_profile(cache: Path) -> dict[str, Any] | None:
    try:
        cached = json.loads(cache.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    return cached if cached.get("version") == PROFILE_VERSION else None


def saved_skills(cache_path: str | Path) -> list[str]:
    """Return the last saved resume skills without rereading the PDF."""
    return list((_cached_profile(Path(cache_path)) or {}).get("skills", []))


def load_or_refresh(
    resume_paths: str | list[str],
    cache_path: str,
    *,
    write_cache: bool = True,
) -> dict[str, Any]:
    """Return a profile, optionally persisting a rebuild to the cache."""
    configured_paths = [resume_paths] if isinstance(resume_paths, str) else resume_paths
    sources = [Path(path).expanduser() for path in configured_paths]
    cache = Path(cache_path)
    missing = [str(path) for path in sources if not path.is_file()]
    if missing:
        cached = _cached_profile(cache)
        if cached:
            # A renamed PDF must not stop job alerts; keep the last good profile.
            logging.error("resume_missing=%s using=cached_profile", missing)
            return {**cached, "missing_resumes": missing}
        raise RuntimeError(f"Configured resume PDF was not found: {', '.join(missing)}")

    source_hashes = {str(path): _source_hash(path) for path in sources}
    source_hash = hashlib.sha256(
        json.dumps(source_hashes, sort_keys=True).encode("utf-8")
    ).hexdigest()
    cached = _cached_profile(cache)
    # Years counted up to "Present" keep growing, so rebuild once a month.
    month = datetime.now(timezone.utc).isoformat()[:7]
    if (
        cached
        and cached.get("source_hash") == source_hash
        and str(cached.get("updated_at"))[:7] == month
    ):
        return cached

    text = "\n".join(_extract_text(source) for source in sources)
    profile = build_profile(text, sources[0], source_hash)
    profile["source_files"] = [str(source) for source in sources]
    if write_cache:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(profile, indent=2) + "\n", encoding="utf-8")
    return profile
