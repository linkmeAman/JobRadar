"""Generate rotating JobSpy searches from the latest resume profile."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from . import skills as skill_taxonomy

_ROLE_SKILLS = {
    "python backend engineer": ("python", "fastapi", "django"),
    "golang backend engineer": ("go", "aws", "microservices"),
    "api engineer": ("rest api", "mysql", "redis"),
    "platform engineer": ("aws", "docker", "linux"),
    "backend engineer": ("python", "go", "aws"),
    "software engineer": ("python", "go", "sql"),
}


def _slug(value: str) -> str:
    spelled = value.lower().replace("#", "sharp").replace("+", "p")
    return re.sub(r"[^a-z0-9]+", "_", spelled).strip("_")


def _optional_text(value: Any) -> str | None:
    """Return an optional search value without converting null to ``"None"``."""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _variants(settings: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Return bounded generated-search variants, or the legacy single variant."""
    configured = settings.get("search_variants")
    if not isinstance(configured, Sequence) or isinstance(configured, str):
        return [settings]
    variants = [item for item in configured if isinstance(item, Mapping)]
    return variants or [settings]


def _ordered_roles(profile: Mapping[str, Any], primary: Sequence[str]) -> list[str]:
    """Put the CV's own titles first, then its other language, then known roles."""
    roles = [str(role).lower() for role in profile.get("roles", [])]
    named = [str(role).lower() for role in profile.get("named_roles", [])]
    languages = [f"{language} backend engineer" for language in primary]
    return list(dict.fromkeys([
        *named,
        *(role for role in languages if role in roles and role not in _ROLE_SKILLS),
        *(role for role in _ROLE_SKILLS if role in roles),
        *roles,
    ]))


def generate_searches(
    profile: Mapping[str, Any],
    settings: Mapping[str, Any],
    configured_searches: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Return resume-driven rotating searches plus configured always-run searches."""
    if not settings.get("enabled", True):
        return [dict(search) for search in configured_searches]

    profile_skills = [str(skill).lower() for skill in profile.get("skills", [])]
    primary = [str(term).lower() for term in profile.get("primary_languages") or []]
    # Languages the CV barely mentions would narrow a search to the wrong jobs.
    top_skills = [
        *primary,
        *(
            skill
            for skill in profile_skills
            if skill_taxonomy.category(skill) != "language"
        ),
    ]
    document_keywords = [
        str(keyword).strip().lower()
        for keyword in profile.get("document_keywords", [])
        if str(keyword).strip()
    ]
    always_run: list[dict[str, Any]] = []
    for configured in configured_searches:
        if not configured.get("always_run"):
            continue
        search = dict(configured)
        sites = search.get("site_name", [])
        if isinstance(sites, str):
            sites = [sites]
        if "indeed" in {str(site).lower() for site in sites}:
            strongest = [
                skill
                for skill in dict.fromkeys((
                    *primary,
                    "python",
                    "go",
                    "fastapi",
                    "django",
                    "aws",
                    "docker",
                    "microservices",
                ))
                if skill in profile_skills
            ][:5]
            if strongest:
                terms = ["golang" if skill == "go" else skill for skill in strongest]
                search["search_term"] = f"backend ({' OR '.join(terms)})"
        always_run.append(search)
    role_limit = max(1, int(settings.get("role_limit", 4)))
    selected_roles = _ordered_roles(profile, primary)[:role_limit]
    if not selected_roles:
        selected_roles = ["backend engineer", "software engineer"][:role_limit]

    results_wanted = int(settings.get("results_wanted", 20))
    hours_old = int(settings.get("hours_old", 6))
    generated: list[dict[str, Any]] = []
    # The role table assumes Python and Go; another main language goes first.
    lead = primary[:1] if primary and primary[0] not in {"python", "go"} else []

    for role in selected_roles:
        candidates = dict.fromkeys([*lead, *_ROLE_SKILLS.get(role, top_skills)])
        skills = [
            skill
            for skill in candidates
            if skill in profile_skills
            and skill not in role
            and not (skill == "go" and "golang" in role)
        ][:3]
        if not skills and role in _ROLE_SKILLS:
            skills = list(candidates)[:2]
        base_terms = [role, *skills]
        base_text = " ".join(base_terms).lower()
        supplemental: list[str] = []
        for keyword in document_keywords:
            if keyword in base_text or keyword in supplemental:
                continue
            supplemental.append(keyword)
            if len(supplemental) == 3:
                break
        base_search_term = " ".join([*base_terms, *supplemental])
        for variant in _variants(settings):
            configured_sites = variant.get(
                "site_name", settings.get("site_name", ["linkedin", "google"])
            )
            sites = (
                [configured_sites]
                if isinstance(configured_sites, str)
                else list(configured_sites)
            )
            suffix = _optional_text(variant.get("query_suffix"))
            search_term = " ".join(
                value for value in (base_search_term, suffix) if value
            )
            location = _optional_text(variant.get("location", settings.get("location")))
            variant_name = _slug(str(variant.get("name", "")))
            name_suffix = f"_{variant_name}" if variant_name else ""
            global_suffix = " ".join(
                value for value in ("jobs", location, suffix) if value
            )
            generated.append(
                {
                    "name": f"resume_{_slug(role)}{name_suffix}",
                    "site_name": sites,
                    "search_term": search_term,
                    "google_search_term": f"{base_search_term} {global_suffix}",
                    "location": location,
                    "is_remote": bool(
                        variant.get("is_remote", settings.get("is_remote", True))
                    ),
                    "job_type": str(
                        variant.get("job_type", settings.get("job_type", "fulltime"))
                    ),
                    "hours_old": int(variant.get("hours_old", hours_old)),
                    "results_wanted": int(
                        variant.get("results_wanted", results_wanted)
                    ),
                }
            )

    return generated + always_run
