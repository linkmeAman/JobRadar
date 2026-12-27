"""Shared source-adapter helpers."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from typing import Any

import pandas as pd

# Fix Scrapling 0.4.12 hardcoded Chromium version 149 exceeding browserforge header dataset bounds (141)
try:
    import scrapling.engines.toolbelt.fingerprints as _scrapling_fp

    _scrapling_fp.chromium_version = 141
    _scrapling_fp.chrome_version = 141
except (ImportError, AttributeError):
    pass


# ATS board slugs are short public identifiers; anything else coming from
# search results or configuration must be rejected before URL construction.
SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]{0,80}$")

# Hard ceiling for any single HTTP response body an adapter will parse.
MAX_RESPONSE_BYTES = 5 * 1024 * 1024


def validate_slug(slug: str) -> str:
    """Return a normalized slug or raise ValueError for unsafe values."""
    normalized = str(slug).strip().lower()
    if not SLUG_PATTERN.fullmatch(normalized):
        raise ValueError(f"invalid ATS slug: {slug!r}")
    return normalized


def bounded_text(response: Any, *, max_bytes: int = MAX_RESPONSE_BYTES) -> str:
    """Return response.text while refusing oversized bodies early when possible."""
    headers = getattr(response, "headers", None)
    if headers is not None:
        try:
            declared = int(headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            declared = 0
        if declared > max_bytes:
            raise ValueError("response exceeds the download size limit")
    text = str(response.text)
    if len(text.encode("utf-8", "ignore")) > max_bytes:
        raise ValueError("response exceeds the download size limit")
    return text


def bounded_json(response: Any, *, max_bytes: int = MAX_RESPONSE_BYTES) -> Any:
    """Parse response.json() while refusing oversized payloads."""
    content = getattr(response, "content", None)
    if isinstance(content, bytes):
        if len(content) > max_bytes:
            raise ValueError("response exceeds the download size limit")
        return response.json()
    data = response.json()
    serialized = json.dumps(data, default=str).encode("utf-8")
    if len(serialized) > max_bytes:
        raise ValueError("response exceeds the download size limit")
    return data


JOB_COLUMNS = (
    "title",
    "company",
    "city",
    "state",
    "country",
    "location",
    "job_url",
    "description",
    "is_remote",
    "remote_restriction",
    "site",
    "date_posted",
    "min_amount",
    "max_amount",
    "currency",
)


def frame(rows: list[dict[str, Any]]) -> pd.DataFrame:
    """Return rows with the common JobSpy-compatible columns present."""
    result = pd.DataFrame(rows)
    for column in JOB_COLUMNS:
        if column not in result.columns:
            result[column] = None
    return result


def collect(items: Any, fetch: Any) -> tuple[list[Any], list[str]]:
    """Fetch each item, keeping earlier results when a later one fails.

    Raises when nothing was fetched, and stops early when rate limited.
    """
    rows: list[Any] = []
    errors: list[Exception] = []
    succeeded = False
    for item in items:
        try:
            rows.extend(fetch(item))
            succeeded = True
        except Exception as exc:
            errors.append(exc)
            if getattr(getattr(exc, "response", None), "status_code", None) == 429:
                break
    if errors and not succeeded:
        raise errors[-1]
    return rows, [f"{type(error).__name__}: {error}" for error in errors]


def slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def utc_from_milliseconds(value: Any) -> str | None:
    try:
        return datetime.fromtimestamp(
            float(value) / 1000, tz=timezone.utc
        ).isoformat()
    except (TypeError, ValueError, OSError):
        return None


_LOCATION_FILLER = re.compile(
    r"\b(remote|hybrid|distributed|home|based|office|work|from|fully|first|only|"
    r"friendly|position|role|or|and|in|flexible)\b|[^a-z]"
)


def remote_restriction(location: Any) -> str | None:
    """Return the region a remote job is limited to, or None when unrestricted."""
    text = str(location or "").strip()
    if not _LOCATION_FILLER.sub(" ", text.lower()).strip():
        return None
    # An unrecognized place is still a restriction ("Remote - Germany").
    return infer_remote_restriction(text) or text


def infer_remote_restriction(location: Any) -> str | None:
    """Extract a conservative region restriction from a remote location label."""
    text = " ".join(str(location or "").lower().split())
    if not text or not re.search(r"\b(remote|distributed|work from home)\b", text):
        return None
    patterns = (
        (
            r"(?<!\w)(united states|u\.s\.|usa|us)(?!\w)",
            "United States",
        ),
        (
            r"(?<!\w)(united kingdom|u\.k\.|uk)(?!\w)",
            "United Kingdom",
        ),
        (r"\bcanada\b", "Canada"),
        (r"\bindia\b", "India"),
        (r"\b(eu|europe)\b", "Europe"),
        (r"\bamericas?\b", "Americas"),
        (r"\b(worldwide|global|anywhere)\b", "Worldwide"),
    )
    for pattern, label in patterns:
        if re.search(pattern, text):
            return label
    return None
