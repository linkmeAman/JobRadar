"""HTML job-alert email over the user's own SMTP account."""

from __future__ import annotations

import os
import smtplib
import ssl
from email.message import EmailMessage
from html import escape
from typing import Any
from urllib.parse import quote

from . import contacts, opportunity
from .environment import load_env_file
from .notifier import _is_present, _posted_age, _source_name, place

DEFAULT_HOST = "smtp.gmail.com"


def configured() -> bool:
    """Whether the user has supplied an email account."""
    load_env_file()
    return bool(
        os.environ.get("JOB_RADAR_SMTP_USER", "").strip()
        and os.environ.get("JOB_RADAR_SMTP_PASSWORD", "").strip()
    )


def _text(job: dict[str, Any], key: str, fallback: str = "") -> str:
    value = job.get(key)
    return " ".join(str(value).split()) if _is_present(value) else fallback


def _facts(job: dict[str, Any]) -> list[str]:
    remote = _is_present(job.get("is_remote")) and bool(job.get("is_remote"))
    facts = ["Remote" if remote else place(job.get("city")) or "Location not listed"]
    age = _posted_age(job.get("date_posted"))
    if age:
        facts.append(f"posted {age}")
    if _text(job, "applicants"):
        facts.append(f"{_text(job, 'applicants')} applicants")
    if _text(job, "required_experience"):
        facts.append(f"{float(job['required_experience']):g}+ years")
    if _text(job, "max_amount"):
        facts.append(
            f"{_text(job, 'currency')} {_text(job, 'min_amount')}"
            f"–{_text(job, 'max_amount')}".strip()
        )
    facts.append(_source_name(job.get("site")))
    facts.extend(
        f"⚠️ {warning}" for warning in opportunity.warnings(job.get("opportunity_reasons"))
    )
    return facts


def _known_text(job: dict[str, Any]) -> str:
    line = contacts.line(job.get("company"))
    return f"\n{line}" if line else ""


def _known_block(job: dict[str, Any]) -> str:
    line = contacts.line(job.get("company"))
    return (
        '<div style="font-size:13px;font-weight:600;color:#1f6f54;margin:4px 0 8px">'
        f"{escape(line)}</div>"
        if line
        else ""
    )


def _outreach_text(job: dict[str, Any]) -> str:
    outreach = job.get("outreach")
    if not isinstance(outreach, dict) or not outreach:
        return ""
    lines = [
        "Message to the hiring team:",
        _text(outreach, "short_message"),
    ]
    people = outreach.get("people_search_url")
    if _is_present(people) and str(people):
        lines.append(
            f"Find people at {_text(job, 'company', 'Unknown company')}: {people}"
        )
    return "\n\n" + "\n".join(lines)


def _outreach_block(job: dict[str, Any]) -> str:
    outreach = job.get("outreach")
    if not isinstance(outreach, dict) or not outreach:
        return ""
    company = _text(job, "company", "Unknown company")
    short = _text(outreach, "short_message")
    links = []
    people = outreach.get("people_search_url")
    if _is_present(people) and str(people):
        links.append(
            f'<a href="{escape(str(people), quote=True)}" '
            'style="color:#1f6f54">'
            f"Find people at {escape(company)}</a>"
        )
    subject = _text(outreach, "subject")
    for contact in outreach.get("contacts") or []:
        if not _is_present(contact):
            continue
        address = str(contact)
        href = f"mailto:{quote(address)}?subject={quote(subject)}"
        links.append(
            f'<a href="{escape(href, quote=True)}" '
            'style="color:#1f6f54">'
            f"{escape(address)}</a>"
        )
    link_row = (
        '<div style="margin-top:6px">' + " · ".join(links) + "</div>"
        if links
        else ""
    )
    return (
        '<div style="margin-top:14px;padding-top:12px;border-top:1px solid #e3e6e1;'
        'font-size:13px;color:#5b645f">'
        '<div style="font-weight:600;color:#1c211e;margin-bottom:4px">'
        "Message to the hiring team</div>"
        f'<div style="margin-bottom:4px">{escape(short)}</div>'
        f"{link_row}</div>"
    )


def _card(job: dict[str, Any]) -> str:
    url = _text(job, "job_url")
    link = escape(url, quote=True) if url.startswith(("https://", "http://")) else ""
    button = (
        f'<a href="{link}" style="display:inline-block;background:#1f6f54;color:#fff;'
        'text-decoration:none;font-weight:600;padding:10px 18px;border-radius:6px">'
        "View and apply</a>"
        if link
        else ""
    )
    return (
        '<div style="border:1px solid #dcdfd9;border-radius:8px;padding:18px;'
        'margin:0 0 14px;background:#fff">'
        f'<div style="font-size:17px;font-weight:650;color:#1c211e">'
        f"{escape(_text(job, 'title', 'Untitled role'))}</div>"
        f'<div style="margin:2px 0 8px;color:#1c211e">'
        f"{escape(_text(job, 'company', 'Unknown company'))}</div>"
        f'<div style="font-size:13px;color:#5b645f;margin-bottom:6px">'
        f"{escape(' · '.join(_facts(job)))}</div>"
        f'<div style="font-size:13px;color:#5b645f;margin-bottom:14px">'
        f"Why it matched: {escape(_text(job, 'match_reasons', 'title'))}</div>"
        f"{_known_block(job)}{button}{_outreach_block(job)}</div>"
    )


def _compact_row(job: dict[str, Any]) -> str:
    url = _text(job, "job_url")
    link = escape(url, quote=True) if url.startswith(("https://", "http://")) else ""
    title = escape(_text(job, "title", "Untitled role"))
    title_html = (
        f'<a href="{link}" style="color:#1f6f54;font-weight:600;text-decoration:none">'
        f"{title}</a>"
        if link
        else f'<span style="font-weight:600">{title}</span>'
    )
    details = escape(
        " · ".join([_text(job, "company", "Unknown company"), *_facts(job)])
    )
    return (
        f'<div style="margin:0 0 10px">{title_html}'
        f'<div style="font-size:13px;color:#5b645f">{details}</div>'
        f"{_known_block(job)}</div>"
    )


def build_message(
    jobs: list[dict[str, Any]], heading: str, *, sender: str, recipient: str
) -> EmailMessage:
    """Build a plain-text and HTML message; all listing text is escaped."""
    message = EmailMessage()
    first = jobs[0]
    lead = f"{_text(first, 'title', 'Job')} at {_text(first, 'company', 'Unknown')}"
    if heading == "Today's best jobs" and len(jobs) > 1:
        subject = f"{heading}: {len(jobs)} matches, top: {lead[:90]}"
    else:
        more = f" +{len(jobs) - 1} more" if len(jobs) > 1 else ""
        subject = f"{heading}: {lead[:90]}{more}"
    message["Subject"] = subject
    message["From"] = f"Job Radar <{sender}>"
    message["To"] = recipient
    message.set_content(
        "\n\n".join(
            f"{_text(job, 'title')} at {_text(job, 'company')}\n"
            f"{' · '.join(_facts(job))}\n{_text(job, 'job_url')}"
            f"{_known_text(job)}{_outreach_text(job)}"
            for job in jobs
        )
    )
    more_matches = (
        '<h2 style="font-size:16px;color:#1c211e;margin:18px 0 10px">More matches</h2>'
        + "".join(map(_compact_row, jobs[10:]))
        if len(jobs) > 10
        else ""
    )
    message.add_alternative(
        '<div style="background:#f3f5f1;padding:24px 12px;font-family:-apple-system,'
        'Segoe UI,Roboto,sans-serif"><div style="max-width:600px;margin:0 auto">'
        f'<h1 style="font-size:20px;color:#1c211e;margin:0 0 16px">{escape(heading)}'
        f"</h1>{''.join(map(_card, jobs[:10]))}{more_matches}</div></div>",
        subtype="html",
    )
    return message


def _send(message: EmailMessage) -> None:
    host = os.environ.get("JOB_RADAR_SMTP_HOST", "").strip() or DEFAULT_HOST
    # Google shows app passwords in groups separated by spaces.
    password = os.environ["JOB_RADAR_SMTP_PASSWORD"].replace(" ", "")
    with smtplib.SMTP_SSL(
        host, 465, context=ssl.create_default_context(), timeout=30
    ) as server:
        server.login(os.environ["JOB_RADAR_SMTP_USER"].strip(), password)
        server.send_message(message)


def _addresses() -> tuple[str, str]:
    sender = os.environ["JOB_RADAR_SMTP_USER"].strip()
    return sender, os.environ.get("JOB_RADAR_EMAIL_TO", "").strip() or sender


def send_jobs(jobs: list[dict[str, Any]], heading: str) -> bool:
    """Send one email for these jobs; return False when email is not set up."""
    if not jobs or not configured():
        return False
    sender, recipient = _addresses()
    _send(build_message(jobs, heading, sender=sender, recipient=recipient))
    return True


def send_text(subject: str, body: str) -> bool:
    """Send one plain operational email; return False when email is not set up."""
    if not configured():
        return False
    message = EmailMessage()
    message["Subject"] = subject
    message["From"], message["To"] = _addresses()
    message.set_content(body)
    _send(message)
    return True


if __name__ == "__main__":
    if not send_text("Job Radar email works", "Job alerts will arrive here."):
        raise SystemExit("Set JOB_RADAR_SMTP_USER and JOB_RADAR_SMTP_PASSWORD in .env")
    print("email=sent")
