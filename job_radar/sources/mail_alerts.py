"""Read job-alert messages from the owner's mailbox without changing them."""

from __future__ import annotations

import hashlib
import imaplib
import json
import os
import re
from calendar import month_abbr
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

import pandas as pd
import requests
from bs4 import BeautifulSoup

from .. import scrape_state
from .common import frame, remote_restriction

DEFAULT_HOST = "imap.gmail.com"
MAX_MESSAGES = 100
MAX_MESSAGE_BYTES = 2 * 1024 * 1024

_DOMAINS = {
    "linkedin.com": "linkedin",
    "naukri.com": "naukri",
    "indeed.com": "indeed",
    "instahyre.com": "instahyre",
    "cutshort.io": "cutshort",
    "hirist.tech": "hirist",
    "foundit.in": "foundit",
    "wellfound.com": "wellfound",
}
_INDIA_SITES = {"naukri", "instahyre", "hirist", "cutshort", "foundit"}
_BOILERPLATE = {
    "apply",
    "apply now",
    "see all jobs",
    "see job",
    "view details",
    "view job",
    "view this job",
}
_pending_state: tuple[str, str] | None = None


def _provider(host: str | None) -> str | None:
    normalized = str(host or "").lower().rstrip(".")
    for domain, site in _DOMAINS.items():
        if normalized == domain or normalized.endswith(f".{domain}"):
            return site
    return None


def _state_key(host: str, user: str) -> str:
    mailbox = hashlib.sha256(
        f"{host.lower()}\0{user.lower()}".encode()
    ).hexdigest()[:24]
    return f"mail_alerts_uid:{mailbox}"


def _search_criteria(days: int, now: datetime | None = None) -> str:
    since = (now or datetime.now(timezone.utc)) - timedelta(days=max(0, days))
    date = f"{since.day:02d}-{month_abbr[since.month]}-{since.year}"
    senders = [f'FROM "{domain}"' for domain in _DOMAINS]
    expression = senders[-1]
    for sender in reversed(senders[:-1]):
        expression = f"OR {sender} {expression}"
    return f"(SINCE {date} {expression})"


def _require_ok(status: Any, operation: str) -> None:
    if str(status).upper() != "OK":
        raise RuntimeError(f"IMAP {operation} failed")


def _uidvalidity(mailbox: Any) -> str:
    _code, values = mailbox.response("UIDVALIDITY")
    match = re.search(rb"\d+", b" ".join(values or []))
    if not match:
        raise RuntimeError("IMAP UIDVALIDITY was unavailable")
    return match.group().decode("ascii")


def _saved_state(key: str) -> tuple[str | None, int]:
    try:
        saved = json.loads(scrape_state.get_runtime_value(key) or "{}")
        return str(saved.get("uidvalidity") or "") or None, max(
            0, int(saved.get("uid") or 0)
        )
    except (TypeError, ValueError, json.JSONDecodeError):
        return None, 0


def _message_size(mailbox: Any, uid: int) -> int:
    status, values = mailbox.uid("fetch", str(uid), "(RFC822.SIZE)")
    _require_ok(status, "size check")
    joined = b" ".join(value for value in values or [] if isinstance(value, bytes))
    match = re.search(rb"RFC822\.SIZE\s+(\d+)", joined, re.IGNORECASE)
    if not match:
        raise RuntimeError("IMAP message size was unavailable")
    return int(match.group(1))


def _message_bytes(mailbox: Any, uid: int) -> bytes:
    status, values = mailbox.uid("fetch", str(uid), "(BODY.PEEK[])")
    _require_ok(status, "message fetch")
    for value in values or []:
        if isinstance(value, tuple) and len(value) > 1 and isinstance(value[1], bytes):
            return value[1]
    raise RuntimeError("IMAP message body was unavailable")


def _html_part(message: Any) -> str | None:
    parts = message.walk() if message.is_multipart() else (message,)
    for part in parts:
        if (
            part.get_content_type() == "text/html"
            and part.get_content_disposition() != "attachment"
        ):
            content = part.get_content()
            return content if isinstance(content, str) else None
    return None


def _canonical_url(value: str) -> tuple[str, str] | None:
    try:
        parsed = urlsplit(value)
        if parsed.scheme.lower() != "https" or parsed.username or parsed.password:
            return None
        host = parsed.hostname
        site = _provider(host)
        if not site or (parsed.port not in (None, 443)):
            return None
    except ValueError:
        return None

    path = re.sub(r"/{2,}", "/", parsed.path)
    lowered = path.lower()
    normalized_host = str(host).lower().rstrip(".")
    if site == "linkedin":
        match = re.search(r"/(?:comm/)?jobs/view/(\d+)(?:/|$)", lowered)
        if not match:
            return None
        return f"https://www.linkedin.com/jobs/view/{match.group(1)}", site
    if site == "naukri":
        if not lowered.startswith("/job-listings-"):
            return None
    elif site == "indeed":
        if lowered.rstrip("/") not in {"/viewjob", "/rc/clk", "/pagead/clk"}:
            return None
        job_key = next(
            (item for key, item in parse_qsl(parsed.query) if key.lower() == "jk"),
            "",
        ).strip()
        if not job_key:
            return None
        return (
            f"https://{normalized_host}/viewjob?{urlencode({'jk': job_key})}",
            site,
        )
    elif "/job" not in lowered:
        return None
    return urlunsplit(("https", normalized_host, path, "", "")), site


def _job_url(href: str) -> tuple[str, str] | None:
    try:
        outer = urlsplit(href)
        if outer.scheme.lower() != "https" or not _provider(outer.hostname):
            return None
    except ValueError:
        return None

    candidates = [href]
    for _key, value in parse_qsl(outer.query, keep_blank_values=True):
        decoded = value
        for _ in range(3):
            if decoded.lower().startswith("https://"):
                candidates.append(decoded)
            unwrapped = unquote(decoded)
            if unwrapped == decoded:
                break
            decoded = unwrapped
    for candidate in candidates:
        canonical = _canonical_url(candidate)
        if canonical:
            return canonical
    return None


def _text(value: Any) -> str:
    return " ".join(str(value or "").split())


def _usable_title(value: str) -> bool:
    return bool(value) and value.casefold().strip(" .:→-") not in _BOILERPLATE


def _context(anchor: Any, title: str) -> tuple[str, str | None]:
    for container in (anchor.find_parent("td"), anchor.find_parent("tr")):
        if container is None:
            continue
        anchor_texts = {
            _text(item.get_text(" ", strip=True)).casefold()
            for item in container.find_all("a")
        }
        values: list[str] = []
        for string in container.stripped_strings:
            for candidate in re.split(r"\s*[|·•]\s*", _text(string)):
                lowered = candidate.casefold()
                if (
                    candidate
                    and lowered not in anchor_texts
                    and lowered != title.casefold()
                    and lowered not in _BOILERPLATE
                    and candidate not in values
                ):
                    values.append(candidate)
        company = next(
            (value.partition(":")[2].strip() for value in values if value.lower().startswith("company:") and value.partition(":")[2].strip()),
            None,
        )
        location = next(
            (value.partition(":")[2].strip() for value in values if value.lower().startswith("location:") and value.partition(":")[2].strip()),
            None,
        )
        unlabeled = [
            value
            for value in values
            if not value.lower().startswith(("company:", "location:"))
        ]
        if company or location or unlabeled:
            company_value = company or (unlabeled[0] if unlabeled else "Unknown company")
            return company_value, location or next(
                (value for value in unlabeled if value != company_value),
                None,
            )
    return "Unknown company", None


def _posted_at(message: Any) -> str | None:
    try:
        posted = parsedate_to_datetime(message.get("Date", ""))
        if posted.tzinfo is None:
            posted = posted.replace(tzinfo=timezone.utc)
        return posted.astimezone(timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError):
        return None


def _rows(message: Any) -> list[dict[str, Any]]:
    sender = parseaddr(message.get("From", ""))[1]
    sender_domain = sender.rpartition("@")[2]
    if not _provider(sender_domain):
        return []
    html = _html_part(message)
    if not html:
        return []

    posted = _posted_at(message)
    jobs: dict[str, dict[str, Any]] = {}
    for anchor in BeautifulSoup(html, "lxml").find_all("a", href=True):
        found = _job_url(str(anchor.get("href") or ""))
        title = _text(anchor.get_text(" ", strip=True))
        if not found or not _usable_title(title):
            continue
        job_url, site = found
        company, location = _context(anchor, title)
        row = jobs.get(job_url)
        if row is None or len(title) > len(str(row["title"])):
            jobs[job_url] = {
                "title": title,
                "company": company,
                "city": location,
                "country": "India" if site in _INDIA_SITES else None,
                "location": location,
                "job_url": job_url,
                "is_remote": bool(
                    re.search(r"\bremote\b", f"{title} {location or ''}", re.I)
                ),
                "remote_restriction": remote_restriction(location),
                "site": site,
                "date_posted": posted,
            }
        elif posted and (not row.get("date_posted") or posted > row["date_posted"]):
            row["date_posted"] = posted
    return list(jobs.values())


def scrape(
    settings: dict[str, Any],
    _session: requests.Session,
    timeout: int,
) -> pd.DataFrame:
    """Read fresh allowlisted alert messages and stage their UID checkpoint."""
    global _pending_state
    _pending_state = None
    user = os.environ.get("JOB_RADAR_SMTP_USER", "").strip()
    password = os.environ.get("JOB_RADAR_SMTP_PASSWORD", "").replace(" ", "")
    if not user or not password:
        raise RuntimeError("IMAP credentials are not configured")
    host = os.environ.get("JOB_RADAR_IMAP_HOST", "").strip() or DEFAULT_HOST
    state_key = _state_key(host, user)
    saved_validity, saved_uid = _saved_state(state_key)

    mailbox = imaplib.IMAP4_SSL(host, 993, timeout=timeout)
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    checked = 0
    try:
        try:
            status, _data = mailbox.login(user, password)
        except Exception:
            raise RuntimeError("IMAP login failed") from None
        _require_ok(status, "login")
        status, _data = mailbox.select("INBOX", readonly=True)
        _require_ok(status, "mailbox selection")
        validity = _uidvalidity(mailbox)
        last_uid = saved_uid if validity == saved_validity else 0
        status, values = mailbox.uid(
            "search",
            None,
            _search_criteria(int(settings.get("max_posting_age_days", 14))),
        )
        _require_ok(status, "search")
        uids = sorted(
            int(value)
            for value in b" ".join(values or []).split()
            if value.isdigit() and int(value) > last_uid
        )[:MAX_MESSAGES]
        processed_uid = last_uid
        for uid in uids:
            try:
                size = _message_size(mailbox, uid)
                if size > MAX_MESSAGE_BYTES:
                    checked += 1
                    processed_uid = uid
                    errors.append(f"UID {uid} exceeded the message size limit")
                    continue
                raw_message = _message_bytes(mailbox, uid)
            except Exception as exc:
                errors.append(f"UID {uid} fetch failed: {type(exc).__name__}")
                break
            checked += 1
            if len(raw_message) > MAX_MESSAGE_BYTES:
                processed_uid = uid
                errors.append(f"UID {uid} exceeded the message size limit")
                continue
            try:
                message = BytesParser(policy=policy.default).parsebytes(raw_message)
                rows.extend(_rows(message))
            except Exception as exc:
                errors.append(f"UID {uid} parse failed: {type(exc).__name__}")
            processed_uid = uid

        if errors and checked == 0:
            raise RuntimeError(errors[-1])
        _pending_state = (
            state_key,
            json.dumps({"uidvalidity": validity, "uid": processed_uid}),
        )
    finally:
        try:
            mailbox.logout()
        except Exception:
            pass

    unique: dict[str, dict[str, Any]] = {}
    for row in rows:
        current = unique.get(row["job_url"])
        if current is None or len(row["title"]) > len(current["title"]):
            unique[row["job_url"]] = row
    result = frame(list(unique.values()))
    result.attrs["source_errors"] = errors
    # An empty mailbox is normal and must not look like a blocked source.
    result.attrs["checked"] = max(1, checked)
    return result


def commit_uids() -> None:
    """Persist the staged mailbox checkpoint after returned jobs are stored."""
    global _pending_state
    if _pending_state:
        scrape_state.set_runtime_value(*_pending_state)
        _pending_state = None
