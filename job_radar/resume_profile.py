"""Build and cache a Job Radar search profile from the current resume PDF."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import skills as skill_taxonomy

PROFILE_VERSION = 4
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


def _roles_for(skills: list[str], text: str) -> list[str]:
    roles = ["backend engineer", "software engineer"]
    if "python" in skills:
        roles.append("python backend engineer")
    if "go" in skills:
        roles.append("golang backend engineer")
    if "fastapi" in skills or "django" in skills:
        roles.append("api engineer")
    if "aws" in skills or "docker" in skills or "systemd" in skills:
        roles.append("platform engineer")
    if "full-stack" in text or "full stack" in text:
        roles.append("full stack engineer")
    return roles


def build_profile(text: str, source_path: Path, source_hash: str) -> dict[str, Any]:
    """Create a focused role and skills profile from extracted resume text."""
    repaired = _repair_text(text)
    skills = skill_taxonomy.find_terms(repaired)
    normalized = repaired.lower()
    return {
        "version": PROFILE_VERSION,
        "source_path": str(source_path),
        "source_hash": source_hash,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "roles": _roles_for(skills, normalized),
        "skills": skills,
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
    if cached and cached.get("source_hash") == source_hash:
        return cached

    text = "\n".join(_extract_text(source) for source in sources)
    profile = build_profile(text, sources[0], source_hash)
    profile["source_files"] = [str(source) for source in sources]
    if write_cache:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(profile, indent=2) + "\n", encoding="utf-8")
    return profile
