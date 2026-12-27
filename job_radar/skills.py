"""The one skill taxonomy shared by resume profiling, matching, and market data.

Canonical terms are lowercase. Every consumer matches a term with
``term_pattern`` against the original-case text, so everyday words such as
"go" and "react" only count in their technical spelling.
"""

from __future__ import annotations

import re
from functools import lru_cache

# Canonical term -> (category, aliases). Keep the list explicit and versioned:
# changing it changes market requirement extraction (``market.EXTRACTOR_VERSION``)
# and resume profiles (``resume_profile.PROFILE_VERSION``).
TAXONOMY: dict[str, tuple[str, tuple[str, ...]]] = {
    "python": ("language", ("python",)),
    "go": ("language", ("golang",)),
    "javascript": ("language", ("javascript",)),
    "typescript": ("language", ("typescript",)),
    "java": ("language", ("java",)),
    "php": ("language", ("php",)),
    "fastapi": ("framework", ("fastapi",)),
    "django": ("framework", ("django",)),
    "flask": ("framework", ("flask",)),
    "react": ("framework", ("react.js", "reactjs")),
    "next.js": ("framework", ("next.js", "nextjs")),
    "pydantic": ("framework", ("pydantic",)),
    "postgresql": ("database", ("postgresql", "postgres")),
    "mysql": ("database", ("mysql",)),
    "mongodb": ("database", ("mongodb",)),
    "redis": ("database", ("redis",)),
    "sql": ("database", ("sql",)),
    "aws": ("cloud", ("aws", "amazon web services")),
    "azure": ("cloud", ("azure",)),
    "gcp": ("cloud", ("gcp", "google cloud platform")),
    "docker": ("infrastructure", ("docker",)),
    "kubernetes": ("infrastructure", ("kubernetes", "k8s")),
    "terraform": ("infrastructure", ("terraform",)),
    "linux": ("infrastructure", ("linux",)),
    "nginx": ("infrastructure", ("nginx",)),
    "systemd": ("infrastructure", ("systemd",)),
    "ci/cd": ("infrastructure", ("ci/cd", "continuous integration")),
    "kafka": ("messaging", ("kafka", "apache kafka")),
    "rabbitmq": ("messaging", ("rabbitmq",)),
    "grpc": ("architecture", ("grpc",)),
    "graphql": ("architecture", ("graphql",)),
    "rest api": (
        "architecture",
        ("rest api", "rest apis", "restful api", "restful apis", "restful services"),
    ),
    "websocket": ("architecture", ("websocket", "websockets")),
    "microservices": ("architecture", ("microservices", "micro-services")),
    "distributed systems": ("architecture", ("distributed systems",)),
    "system design": ("architecture", ("system design",)),
    "api design": ("architecture", ("api design",)),
    "pytest": ("testing", ("pytest",)),
    "unit testing": ("testing", ("unit testing", "unit tests")),
    "observability": ("observability", ("observability",)),
    "prometheus": ("observability", ("prometheus",)),
    "grafana": ("observability", ("grafana",)),
    "oauth": ("security", ("oauth", "oauth2")),
    "jwt": ("security", ("jwt", "json web token")),
    "rbac": (
        "security",
        ("rbac", "role-based access control", "role based access control"),
    ),
    "llm": ("ai", ("llm", "llms", "large language model", "large language models")),
    "machine learning": ("ai", ("machine learning",)),
}

# Terms that are also everyday English words count only in their technical
# casing, and not before words that make them a verb ("go above", "react to").
CASED_ALIASES: dict[str, tuple[str, str]] = {
    "go": ("Go", "to|above|beyond|ahead|live|back|through|over|out"),
    "react": ("React", "to|quickly|fast|swiftly|calmly"),
}

# Employer-facing spelling for canonical terms; unlisted terms read as-is.
DISPLAY_NAMES: dict[str, str] = {
    "python": "Python", "go": "Go", "javascript": "JavaScript",
    "typescript": "TypeScript", "java": "Java", "php": "PHP",
    "fastapi": "FastAPI", "django": "Django", "flask": "Flask", "react": "React",
    "next.js": "Next.js", "pydantic": "Pydantic",
    "postgresql": "PostgreSQL", "mysql": "MySQL", "mongodb": "MongoDB",
    "redis": "Redis", "sql": "SQL", "aws": "AWS", "azure": "Azure", "gcp": "GCP",
    "docker": "Docker", "kubernetes": "Kubernetes", "terraform": "Terraform",
    "linux": "Linux", "nginx": "Nginx", "systemd": "systemd", "ci/cd": "CI/CD",
    "kafka": "Kafka", "rabbitmq": "RabbitMQ", "grpc": "gRPC", "graphql": "GraphQL",
    "rest api": "REST APIs", "websocket": "WebSocket", "api design": "API design",
    "prometheus": "Prometheus", "grafana": "Grafana", "oauth": "OAuth",
    "jwt": "JWT", "rbac": "RBAC", "llm": "LLMs",
}

# Every accepted lowercase spelling (canonical term or alias) -> canonical term.
_SPELLINGS: dict[str, str] = {
    spelling: term
    for term, (_category, aliases) in TAXONOMY.items()
    for spelling in (term, *aliases)
}


@lru_cache(maxsize=256)
def term_pattern(term: str) -> re.Pattern[str]:
    """Return one token-aware pattern for every accepted spelling of a term.

    Match it against original-case text. Unknown terms match themselves,
    case-insensitively, on alphanumeric token boundaries.
    """
    aliases = TAXONOMY.get(term, ("", (term,)))[1]
    parts = [
        rf"(?i:(?<![A-Za-z0-9]){re.escape(alias)}(?![A-Za-z0-9]))"
        for alias in aliases
    ]
    if term in CASED_ALIASES:
        cased, verb_followers = CASED_ALIASES[term]
        parts.append(
            rf"(?<![A-Za-z0-9.\-]){re.escape(cased)}(?![A-Za-z0-9\-])"
            rf"(?!\s+(?i:{verb_followers})\b)"
        )
    return re.compile("|".join(parts))


def display_name(term: str) -> str:
    """Return the conventional spelling of a canonical term for employers."""
    return DISPLAY_NAMES.get(term, term)


def canonical_term(value: str) -> str | None:
    """Return the canonical term for a term or alias, or None if unknown."""
    return _SPELLINGS.get(str(value).strip().lower())


def category(term: str) -> str | None:
    """Return the taxonomy category of a canonical term, or None if unknown."""
    entry = TAXONOMY.get(term)
    return entry[0] if entry else None


def find_terms(text: str) -> list[str]:
    """Return canonical terms present in original-case text, in taxonomy order."""
    return [term for term in TAXONOMY if term_pattern(term).search(text)]
