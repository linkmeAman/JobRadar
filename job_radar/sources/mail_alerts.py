"""Read job-alert messages from the owner's mailbox without changing them."""

from __future__ import annotations

import hashlib
import imaplib
import json
import os
import re
import ssl
import time
from calendar import month_abbr
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr, parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qsl, quote, unquote, urlencode, urlsplit, urlunsplit

import pandas as pd
import requests
from bs4 import BeautifulSoup

from .. import dedupe, scrape_state
from . import application_mail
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
# Hiring systems: they only report on applications, so they never add job rows.
_HIRING_DOMAINS = {
    "greenhouse-mail.io": "greenhouse",
    "greenhouse.io": "greenhouse",
    "ashbyhq.com": "ashby",
    "lever.co": "lever",
    "myworkday.com": "workday",
    "smartrecruiters.com": "smartrecruiters",
}
HIRING_SYSTEMS = set(_HIRING_DOMAINS.values())
# Job boards also send digests, whose job texts can sound like an application.
_APPLICATION_WORDS = (
    "application", "applied", "applying", "interview", "shortlisted", "assessment",
)
_JOB_LINK = re.compile(
    r"/(?:jobs?|careers?)/|//jobs\.|//[\w.]*(?:lever\.co|ashbyhq\.com)/", re.IGNORECASE
)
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
# Subjects that mean a person or an application moved, on any allowlisted sender.
_REPLY = re.compile(
    r"^re:|shortlist|questionnaire|interview (?:invit|schedul)"
    r"|(?:new|sent you an?) message",
    re.IGNORECASE,
)
_INVITE = re.compile(r"\bjob\s*\|\s*(?P<title>.+)\s+in\s+(?P<city>.+)$", re.IGNORECASE)
_INVITE_LEAD = "invited to apply to this job"
_INVITE_END = "block this recruiter"
_pending_state: tuple[str, str] | None = None
_pending_replies: list[dict[str, str]] = []
_pending_events: list[dict[str, Any]] = []


def _provider(
    host: str | None, domains: dict[str, str] = _DOMAINS
) -> str | None:
    normalized = str(host or "").lower().rstrip(".")
    for domain, site in domains.items():
        if normalized == domain or normalized.endswith(f".{domain}"):
            return site
    return None


def _state_key(host: str, user: str) -> str:
    mailbox = hashlib.sha256(
        f"{host.lower()}\0{user.lower()}".encode()
    ).hexdigest()[:24]
    return f"mail_alerts_uid:{mailbox}"


def _any(keys: list[str]) -> str:
    expression = keys[-1]
    for key in reversed(keys[:-1]):
        expression = f"OR {key} {expression}"
    return expression


def _search_criteria(
    days: int, now: datetime | None = None, *, applications_only: bool = False
) -> str:
    since = (now or datetime.now(timezone.utc)) - timedelta(days=max(0, days))
    date = f"{since.day:02d}-{month_abbr[since.month]}-{since.year}"
    boards = [f'FROM "{domain}"' for domain in _DOMAINS]
    if applications_only:
        subjects = _any([f'SUBJECT "{word}"' for word in _APPLICATION_WORDS])
        boards = [f"({_any(boards)} {subjects})"]
    senders = [*boards, *(f'FROM "{domain}"' for domain in _HIRING_DOMAINS)]
    return f"(SINCE {date} {_any(senders)})"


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
    own_url = _job_url(str(anchor.get("href") or ""))
    for container in list(anchor.parents)[:8]:
        links = {
            _job_url(str(item.get("href") or ""))
            for item in container.find_all("a", href=True)
        }
        if links - {own_url, None}:
            break  # The next level already mixes in another job.
        anchor_texts = {
            _text(item.get_text(" ", strip=True)).casefold()
            for item in container.find_all("a")
        }
        values: list[str] = []
        for string in container.stripped_strings:
            if _text(string).casefold() in {*anchor_texts, title.casefold()}:
                continue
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


def _authentic(message: Any, host: str) -> bool:
    """Whether Gmail itself confirmed the sender's domain; From alone can be forged."""
    if host != DEFAULT_HOST:
        return True
    # Gmail adds its own result on top; anything lower came with the message.
    result = _text((message.get_all("Authentication-Results") or [""])[0]).lower()
    domain = parseaddr(message.get("From", ""))[1].rpartition("@")[2].lower()
    signed = re.search(r"\bdmarc=pass\b[^;]*?\bheader\.from=([\w.-]+)", result)
    return bool(
        result.startswith("mx.google.com;")
        and signed
        and (domain == signed[1] or domain.endswith(f".{signed[1]}"))
    )


def _mail_link(message: Any, host: str, identity: str = "") -> str:
    """Link to the message in Gmail; links inside it can sign the owner in."""
    message_id = _text(message.get("Message-ID", "")).strip("<>")
    if host != DEFAULT_HOST or not message_id or len(message_id) > 300:
        return ""
    # Job identity ignores the fragment, so the job number goes in the query.
    query = f"?{urlencode({'job': identity})}" if identity else ""
    return (
        f"https://mail.google.com/mail/u/0/{query}"
        f"#search/{quote(f'rfc822msgid:{message_id}', safe='')}"
    )


def _invite_rows(message: Any, html: str, host: str) -> list[dict[str, Any]]:
    """Read a Naukri invite, where a recruiter sends one full job to the owner."""
    match = _INVITE.search(_text(message.get("Subject", "")))
    soup = BeautifulSoup(html, "lxml")
    strings = [
        text
        for value in soup.stripped_strings
        if "://" not in (text := _text(value))  # Such links can sign the owner in.
    ]
    start = next(
        (index for index, value in enumerate(strings) if _INVITE_LEAD in value.lower()),
        None,
    )
    if not match or start is None or start + 1 >= len(strings):
        return []
    details = strings[start + 1 :]
    end = next(
        (index for index, value in enumerate(details) if _INVITE_END in value.lower()),
        len(details),
    )
    identity = next(
        (
            value
            for anchor in soup.find_all("a", href=True)
            if urlsplit(str(anchor["href"])).hostname == "my.naukri.com"
            for key, value in parse_qsl(urlsplit(str(anchor["href"])).query)
            if key == "f" and value.isdigit()
        ),
        "",
    ) or hashlib.sha256(_text(message.get("Message-ID", "")).encode()).hexdigest()[:16]
    link = _mail_link(message, host, identity)
    if not link:
        return []
    city = match["city"].strip()
    return [
        {
            "title": match["title"].strip(),
            "company": details[0],
            "city": city,
            "country": "India",
            "location": city,
            "job_url": link,
            "description": "\n".join(details[:end])[:12000],
            "is_remote": bool(re.search(r"\bremote\b", city, re.I)),
            "remote_restriction": None,
            "site": "naukri",
            "date_posted": _posted_at(message),
        }
    ]


def _reply(message: Any, host: str) -> dict[str, str] | None:
    sender = parseaddr(message.get("From", ""))[1]
    subject = _text(message.get("Subject", ""))
    if not _provider(
        sender.rpartition("@")[2], _DOMAINS | _HIRING_DOMAINS
    ) or not _REPLY.search(subject):
        return None
    return {"subject": subject[:160], "link": _mail_link(message, host)}


def _application_event(
    message: Any, host: str, rows: list[dict[str, Any]]
) -> dict[str, Any] | None:
    """Describe a mail about one of the owner's applications, else None."""
    sender_name, sender = parseaddr(message.get("From", ""))
    domain = sender.rpartition("@")[2]
    board = _provider(domain)
    provider = board or _provider(domain, _HIRING_DOMAINS)
    subject = _text(message.get("Subject", ""))
    if not provider or (
        board and not any(word in subject.lower() for word in _APPLICATION_WORDS)
    ):
        return None
    html = _html_part(message)
    plain = None if html else message.get_body(preferencelist=("plain",))
    text = application_mail.body_text(html, plain.get_content() if plain else None)
    kind, unsure = application_mail.classify(subject, text)
    if kind is None or (kind == "confirmation" and _REPLY.search(subject)):
        return None  # A person's answer must be shown, not filed as a receipt.
    company, title = application_mail.names(subject, text)
    links: set[str] = set()
    job_links: set[str] = set()
    for anchor in BeautifulSoup(html or "", "lxml").find_all("a", href=True):
        href = str(anchor["href"])
        known = _job_url(href)
        url = dedupe.normalize_job_url(known[0] if known else href)
        if not url.startswith("https://"):
            continue
        bare = url.partition("?")[0]
        links |= {url} if known else {url, bare}
        if known or _JOB_LINK.search(url):
            job_links.add(url if known else bare)
    if company and not title:
        # LinkedIn names the company in the subject and shows the job as a card.
        name = dedupe.normalize_company(company)
        cards = [
            row for row in rows if dedupe.normalize_company(row["company"]) == name
        ]
        if len(cards) == 1:
            title = cards[0]["title"]
            job_links = links = {dedupe.normalize_job_url(cards[0]["job_url"])}
    identity = _text(message.get("Message-ID", "")) or "\0".join(
        [sender, _text(message.get("Date", "")), subject]
    )
    return {
        "key": hashlib.sha256(identity.encode()).hexdigest()[:24],
        "provider": provider,
        "kind": kind,
        "unsure": unsure,
        "stage": application_mail.stage(subject, text),
        "company": company,
        "title": title,
        "sender": sender_name,
        "links": sorted(links)[:200],
        "job_links": sorted(job_links),
        "at": _posted_at(message),
        "subject": subject[:160],
        "link": _mail_link(message, host),
    }


def _rows(message: Any, host: str = DEFAULT_HOST) -> list[dict[str, Any]]:
    sender = parseaddr(message.get("From", ""))[1]
    sender_domain = sender.rpartition("@")[2]
    if not _provider(sender_domain):
        return []
    html = _html_part(message)
    if not html:
        return []
    if _provider(sender_domain) == "naukri":
        invite = _invite_rows(message, html, host)
        if invite:
            return invite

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


@contextmanager
def _mailbox(timeout: int) -> Iterator[tuple[Any, str, str]]:
    """Open INBOX readonly and yield it with its host and state key."""
    user = os.environ.get("JOB_RADAR_SMTP_USER", "").strip()
    password = os.environ.get("JOB_RADAR_SMTP_PASSWORD", "").replace(" ", "")
    if not user or not password:
        raise RuntimeError("IMAP credentials are not configured")
    host = os.environ.get("JOB_RADAR_IMAP_HOST", "").strip() or DEFAULT_HOST
    # imaplib does not verify the server's certificate unless told to.
    mailbox = imaplib.IMAP4_SSL(
        host, 993, ssl_context=ssl.create_default_context(), timeout=timeout
    )
    try:
        try:
            status, _data = mailbox.login(user, password)
        except Exception:
            raise RuntimeError("IMAP login failed") from None
        _require_ok(status, "login")
        status, _data = mailbox.select("INBOX", readonly=True)
        _require_ok(status, "mailbox selection")
        yield mailbox, host, _state_key(host, user)
    finally:
        try:
            mailbox.logout()
        except Exception:
            pass


def _search(mailbox: Any, criteria: str) -> list[int]:
    status, values = mailbox.uid("search", None, criteria)
    _require_ok(status, "search")
    return sorted(
        int(value) for value in b" ".join(values or []).split() if value.isdigit()
    )


def _parse(raw_message: bytes) -> Any:
    return BytesParser(policy=policy.default).parsebytes(raw_message)


def greenhouse_code(after: datetime) -> str | None:
    """Poll readonly for a fresh Greenhouse verification code, without a checkpoint."""
    deadline = time.monotonic() + 90
    checked: set[int] = set()
    since = after - timedelta(days=1)
    date = f"{since.day:02d}-{month_abbr[since.month]}-{since.year}"
    criteria = f'(SINCE {date} OR FROM "greenhouse.io" FROM "greenhouse-mail.io")'
    try:
        with _mailbox(10) as (mailbox, host, _state):
            host = host.strip().lower().rstrip(".")
            if host != DEFAULT_HOST:
                return None

            def limit() -> None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError
                mailbox.sock.settimeout(min(10, remaining))

            try:
                while time.monotonic() < deadline:
                    limit()
                    for uid in reversed(_search(mailbox, criteria)):
                        if time.monotonic() >= deadline:
                            return None
                        if uid in checked:
                            continue
                        checked.add(uid)
                        limit()
                        if _message_size(mailbox, uid) > MAX_MESSAGE_BYTES:
                            continue
                        limit()
                        status, values = mailbox.uid(
                            "fetch", str(uid), "(INTERNALDATE BODY.PEEK[])"
                        )
                        _require_ok(status, "code fetch")
                        for value in values or []:
                            if not isinstance(value, tuple) or len(value) < 2:
                                continue
                            stamp = re.search(rb'INTERNALDATE "([^"]+)"', value[0])
                            if not stamp or len(value[1]) > MAX_MESSAGE_BYTES:
                                continue
                            received = datetime.strptime(
                                stamp[1].decode("ascii"), "%d-%b-%Y %H:%M:%S %z"
                            )
                            if received < after.replace(microsecond=0):
                                continue
                            message = _parse(value[1])
                            sender = parseaddr(message.get("From", ""))[1]
                            domain = sender.rpartition("@")[2]
                            if _provider(domain, _HIRING_DOMAINS) != "greenhouse":
                                continue
                            if not _authentic(message, host):
                                continue
                            plain = message.get_body(preferencelist=("plain",))
                            text = " ".join([
                                _text(message.get("Subject", "")),
                                application_mail.body_text(
                                    _html_part(message),
                                    plain.get_content() if plain else None,
                                ),
                            ])
                            label = re.search(r"\bcode\b", text, re.I)
                            if not label:
                                continue
                            codes = [
                                token
                                for token in re.findall(
                                    r"\b[A-Za-z0-9]{8}\b", text[label.end():]
                                )
                                if re.search(r"[0-9]|(?<=[A-Za-z0-9])[A-Z]", token)
                            ]
                            if len(codes) == 1:
                                return codes.pop()
                    remaining = deadline - time.monotonic()
                    if remaining > 0:
                        time.sleep(min(3, remaining))
            finally:
                mailbox.sock.settimeout(
                    max(0.001, min(10, deadline - time.monotonic()))
                )
    except Exception:
        return None
    return None


def application_events(days: int) -> tuple[list[dict[str, Any]], int]:
    """Read older application mails; the normal mail position stays untouched.

    Returns the events, oldest first, and how many mails could not be read.
    """
    events: list[dict[str, Any]] = []
    unread = 0
    with _mailbox(60) as (mailbox, host, _state):
        for uid in _search(mailbox, _search_criteria(days, applications_only=True)):
            if _message_size(mailbox, uid) > MAX_MESSAGE_BYTES:
                unread += 1
                continue
            raw_message = _message_bytes(mailbox, uid)
            try:
                message = _parse(raw_message)
                if _authentic(message, host):
                    event = _application_event(message, host, _rows(message, host))
                    if event:
                        events.append(event)
            except Exception:  # noqa: BLE001 - one odd mail must not stop the rest
                unread += 1
    return sorted(events, key=lambda event: event["at"] or ""), unread


def scrape(
    settings: dict[str, Any],
    _session: requests.Session,
    timeout: int,
) -> pd.DataFrame:
    """Read fresh allowlisted alert messages and stage their UID checkpoint."""
    global _pending_state
    _pending_state = None
    _pending_replies.clear()
    _pending_events.clear()
    rows: list[dict[str, Any]] = []
    errors: list[str] = []
    checked = 0
    with _mailbox(timeout) as (mailbox, host, state_key):
        saved_validity, saved_uid = _saved_state(state_key)
        validity = _uidvalidity(mailbox)
        last_uid = saved_uid if validity == saved_validity else 0
        criteria = _search_criteria(int(settings.get("max_posting_age_days", 14)))
        uids = [uid for uid in _search(mailbox, criteria) if uid > last_uid]
        processed_uid = last_uid
        for uid in uids[:MAX_MESSAGES]:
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
                message = _parse(raw_message)
                if not _authentic(message, host):
                    processed_uid = uid
                    continue
                found = _rows(message, host)
                rows.extend(found)
                event = _application_event(message, host, found)
                reply = _reply(message, host)
                if event:
                    _pending_events.append(event)
                elif reply:
                    _pending_replies.append(reply)
            except Exception as exc:
                errors.append(f"UID {uid} parse failed: {type(exc).__name__}")
            processed_uid = uid

        if errors and checked == 0:
            raise RuntimeError(errors[-1])
        _pending_state = (
            state_key,
            json.dumps({"uidvalidity": validity, "uid": processed_uid}),
        )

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


def pending_events() -> list[dict[str, Any]]:
    """Return the application mails read since the last commit, oldest first."""
    return list(_pending_events)


def add_reply(event: dict[str, Any]) -> None:
    """List a mail that matched no recorded application with the other replies."""
    _pending_replies.append({"subject": event["subject"], "link": event["link"]})


def format_replies() -> list[str]:
    """Describe new recruiter replies, newest first, within Telegram's size limit."""
    newest = list(reversed(_pending_replies))
    messages = []
    for start in range(0, len(newest), 6):
        lines = [f"💬 Replies to your applications: {len(newest)}"]
        for reply in newest[start : start + 6]:
            lines.append(f"\n• {reply['subject']}")
            if reply["link"]:
                lines.append(reply["link"])
        messages.append("\n".join(lines))
    return messages


def commit_uids() -> None:
    """Persist the staged mailbox checkpoint after returned jobs are stored."""
    global _pending_state
    _pending_replies.clear()
    _pending_events.clear()
    if _pending_state:
        scrape_state.set_runtime_value(*_pending_state)
        _pending_state = None
