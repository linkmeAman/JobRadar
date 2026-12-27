"""Add a job from a screenshot, document, or pasted text, read on this Mac only."""

from __future__ import annotations

import io
import json
import logging
import os
import re
import sqlite3
import subprocess
import time
import unicodedata
import uuid
import zipfile
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit
from xml.etree import ElementTree

import pandas as pd

from . import (
    application_packets,
    automations,
    dedupe,
    document_library,
    main,
    market,
    matcher,
    notifier,
    opportunity,
    outreach,
    resume_profile,
    run_lock,
    skills,
    storage,
)

LOGGER = logging.getLogger(__name__)

SITE = "manual"
IMAGE_TYPES = {".png": "PNG", ".jpg": "JPEG", ".jpeg": "JPEG", ".webp": "WEBP"}
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
MAX_TEXT_CHARS = 50_000
MAX_LINE_CHARS = 3000
MAX_JOBS_PER_FILE = 20
MAX_DOCX_XML_BYTES = 20 * 1024 * 1024
OCR_TIMEOUT_SECONDS = 60
TELEGRAM_RETRY_PAUSES = (5, 30, 120)
MAX_INTERRUPTIONS = 3
_FIELDS: dict[str, Any] = {
    "title": "",
    "company": "",
    "location": "",
    "url": "",
    "emails": [],
    "required_experience": None,
    "skills": [],
}

ERROR_TYPE = (
    "Use a PNG, JPG, or WebP image, a PDF, DOCX, MD, or TXT file, or paste the text."
)
ERROR_HEIC = "HEIC photos cannot be read. Send a screenshot or a JPG instead."
ERROR_NO_TESSERACT = (
    "Reading images needs Tesseract. Install it (brew install tesseract) and try "
    "again, or paste the text."
)
ERROR_NO_TEXT = (
    "No text could be read from this file. Send a sharper image, or paste the text."
)
ERROR_DOWNLOAD = "Telegram did not hand over the file. Please send it again."
ERROR_INTERRUPTED = (
    "Reading this file stopped Job Radar more than once. Send a smaller file, "
    "or paste the text."
)
ERROR_NOT_KEPT = "This file was not kept. Upload it here, or paste the text."
ERROR_NO_CV = (
    "Job Radar could not read your CV, so it cannot rate this job. Add your CV, "
    "then try again."
)
ERROR_GENERIC = "This job could not be added. Try again, or paste the text."


class ImportProblem(RuntimeError):
    """A failure whose message is safe to show to the owner."""


# --- Reading the fields -----------------------------------------------------

_ROLE = re.compile(
    r"\b(?:engineer|developer|programmer|architect|scientist|sre|sde|sdet|devops|"
    r"analyst|designer|manager|lead|intern|consultant|specialist|administrator|"
    r"tester|qa)s?\d?\b",
    re.I,
)
# A post shows its author's own title, which is not the job on offer.
_RECRUITER = re.compile(
    r"\b(?:hr|human resources?|talent|recruit\w*|founder|ceo|cto|hiring manager)\b",
    re.I,
)
_LABELS = {
    "title": r"(?:job |open )?(?:role|position|title|designation|profile|vacancy|"
    r"opening)s?(?: name| title)?|job|post",
    "company": r"(?:hiring )?(?:company|organi[sz]ation|employer|client)(?: name)?",
    "location": r"(?:job |work |base |office )?(?:locations?|location\(s\)|place|city)"
    r"|based (?:in|at)",
    "experience": r"(?:work |total |relevant |required )?(?:experience|exp)"
    r"(?: required| needed| level)?",
    "url": r"(?:how to |to )?apply(?: here| now| link| at| online| via)?"
    r"|(?:application |job |registration )?(?:link|url)",
}
_LABEL_LINES = {
    name: re.compile(rf"^(?:{words})\s*(?:[:;=|]|\s[-–—]\s)\s*(?P<value>.*)$", re.I)
    for name, words in _LABELS.items()
}
_ANY_LABEL = "|".join(_LABELS.values())
# "Role: X | Location: Y" and "Role: X Location: Y" hold one label per line after this.
_LABEL_BREAK = re.compile(
    rf"(?:\s*[,;|•·]\s*|(?<!\babout)(?<!\bhiring)(?<!\bjob)(?<!\bwork)(?<!\bopen)"
    rf"(?<!\bto)(?<!\bthe)(?<!\byour)(?<!\bour)\s+)(?=(?:{_ANY_LABEL})\s*:)",
    re.I,
)
_ICONS = {"📍": "Location: ", "🏢": "Company: ", "🔗": "Apply: "}
_CHAT_PREFIX = re.compile(
    r"^\[?\d{1,2}/\d{1,2}/\d{2,4},?\s+\d{1,2}:\d{2}(?::\d{2})?\s*(?:[ap]m)?\]?"
    r"\s*(?:-\s*)?[^:]{1,40}:\s*",
    re.I,
)
_LINE_PREFIX = re.compile(
    r"^(?:[\s>#•●▪◦‣|~+-]+|\d{1,2}[.)]\s+|(?:subject|re|fwd?|job description|jd)\s*:\s*)+",
    re.I,
)
_NAME = (
    r"[A-Z][\w&.'’+-]{0,40}"
    r"(?:\s+(?:(?:of|and|the)\s+)?[A-Z0-9&][\w&.'’+-]{0,40}){0,6}"
)
_HIRING = (
    r"(?:hiring|looking\s+(?:for|to\s+hire)|seeking|recruiting|searching\s+for)"
)
_COMPANY_HIRING = re.compile(
    rf"(?P<company>{_NAME})\s+(?i:(?:is|are)\s+"
    rf"(?:(?:now|currently|actively|urgently|also)\s+)*{_HIRING})\b(?P<rest>.*)"
)
_JOIN = re.compile(rf"(?i:\bjoin)\s+(?P<company>{_NAME})\s+(?i:as)\s+(?P<rest>.*)")
_HIRING_FOR = re.compile(
    rf"\b(?:{_HIRING}|(?:opening|vacancy|requirement|opportunity|position)s?\s+(?:for|of)"
    r"|job\s+(?:opening|alert|opportunity)|(?:urgent|immediate)\s+(?:requirement|opening))"
    r"s?\b(?P<rest>.*)",
    re.I,
)
_ROLE_LEAD = re.compile(
    r"^[\s:;!.,#–—-]*(?:(?:for|to|hire|an?|our|the|multiple|several|new|role|position|"
    r"post|of|now|talented|passionate|experienced|skilled|\d+)\b[\s:]*)*",
    re.I,
)
_ROLE_END = re.compile(
    r"[!|;,•\[]|\.(?=\s|$)|\s[-–—]\s|\s*@|\s*\([^)]*\d"
    r"|\s+(?:in|at|for|with|to|who|based|from|on|having|across|as)\b",
    re.I,
)
_TITLE_AT = re.compile(rf"^(?P<title>[^!?:]{{3,90}}?)\s+(?:(?i:at)\s|@)\s*(?P<company>{_NAME})")
_AT_COMPANY = re.compile(rf"(?:\b(?i:at|join)\s|@)\s*(?P<company>{_NAME})")
_TITLE_TAIL = re.compile(r"\s+(?:role|position|opening|job|opportunity|vacancy)s?$", re.I)
# Words that mark a sentence rather than a title.
_PROSE = re.compile(
    r"\b(?:i|we|you|he|she|they|my|our|your|the|this|with|by|from|is|are|was|will|who|that"
    r"|as|skills?)\b",
    re.I,
)
_NOT_COMPANY = re.compile(
    r"^(?:we|us|our|my|i|you|they|he|she|who|this|that|it|team|client|company|startup|"
    r"everyone|someone|anyone|hi|hello|dear|hey|urgent|urgently|now|immediate|job|"
    r"confidential|undisclosed|n/?a|the (?:company|team|client))\b(?!\w)",
    re.I,
)
_PLACE = re.compile(
    r"\b(?:"
    + "|".join(
        re.escape(alias)
        for aliases in matcher._COUNTRY_ALIASES.values()
        for alias in aliases
        if len(alias) > 3
    )
    + r"|remote|worldwide|anywhere|work from home|europe|singapore|dubai)\b"
    r"|\b(?-i:US|USA|UK|UAE|NCR|WFH)\b",
    re.I,
)
_IN_PLACE = re.compile(
    rf"\b(?:in|at|from|out of)\s+(?P<place>{_PLACE.pattern})", re.I
)
_AGE = re.compile(r"\b(\d+|an?|one)\s*(minute|hour|day|week|month)s?\s+ago\b", re.I)
_LISTING_META = re.compile(rf"{_AGE.pattern}|\bapplicants\b|\bclicked apply\b", re.I)
_SEGMENTS = re.compile(r"\s+[-–—·•|:«»“”]\s+|\s+[-–—·•|]$")
# Screen reading glues an icon to the word: "OHybrid".
_WORK_MODE = re.compile(r"(remote|hybrid|on-?site)\b", re.I)
_ABOUT_JOB = re.compile(r"^about the (?:job|role)\b", re.I)
_SCREEN_WORDS = re.compile(
    r"^(?:jobs?|home|search|back|apply|easy apply|save|saved|share|follow|menu|"
    r"messaging|notifications|my network|linkedin|promoted)\b",
    re.I,
)
_URL = re.compile(r"https?://[^\s<>()\"'\]]+", re.I)
_BARE_URL = re.compile(
    r"(?<![\w@./-])(?:[a-z0-9-]+\.)+[a-z]{2,}/[^\s<>()\"'\]]+", re.I
)
_HOST = re.compile(r"(?:[a-z0-9-]+\.)+[a-z]{2,}", re.I)
_NOT_JOB_LINK = re.compile(
    r"//(?:[\w-]+\.)*(?:whatsapp\.com|wa\.me|t\.me|telegram\.me|instagram\.com|"
    r"youtube\.com|youtu\.be|facebook\.com|twitter\.com|x\.com)(?:/|$)"
    r"|unsubscribe|privacy",
    re.I,
)
_JOB_LINK = re.compile(r"job|career|apply|opening|vacanc|greenhouse|lever|ashby|form", re.I)
_LINKEDIN_JOB = re.compile(
    r"^https?://(?:[\w-]+\.)?linkedin\.com/(?:comm/)?jobs/"
    r"(?:view/(?:[^/?#]*-)?(\d{6,})|.*[?&]currentJobId=(\d{6,}))",
    re.I,
)
# One careers page or form often serves many roles, so it cannot identify one.
_SHARED_PATH = re.compile(
    r"^/?$|/(?:careers?|jobs?|openings?|current-openings|vacancies|join|join-us|apply|"
    r"hiring|contact|contact-us|about|about-us)/?$",
    re.I,
)
_SHARED_HOST = re.compile(r"(?:^|\.)(?:forms\.gle|forms\.office\.com|linktr\.ee)$", re.I)


def tidy_text(text: str) -> str:
    """Normalize styled letters, line ends, and invisible characters."""
    text = unicodedata.normalize("NFKC", str(text)).replace("\r\n", "\n")
    text = "".join(
        char
        for char in re.sub(r"[\r\f]", "\n", text)
        if char in "\n\t"
        or (
            char not in "\ufe0e\ufe0f"
            and unicodedata.category(char) not in {"Cc", "Cf", "Cs"}
        )
    )
    text = "\n".join(line.rstrip() for line in text.split("\n"))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _lines(text: str) -> list[str]:
    result: list[str] = []
    for raw in text.split("\n"):
        # Cut first: some patterns are slow on endless runs of one character.
        line = _CHAT_PREFIX.sub("", " ".join(raw.split())[:MAX_LINE_CHARS])
        for icon, label in _ICONS.items():
            if line.startswith(icon):
                rest = line[len(icon) :].strip()
                line = rest if re.match(rf"(?:{_ANY_LABEL})\s*:", rest, re.I) else label + rest
        line = re.sub(r"\[([^\[\]]{1,200})\]\((https?://[^)\s]+)\)", r"\1 \2", line)
        line = re.sub(r"[*`]+|__|(?<!\w)_|_(?!\w)", "", line)
        line = "".join(
            " " if unicodedata.category(char) in {"So", "Sk"} else char for char in line
        )
        line = " ".join(line.split())
        for part in _LABEL_BREAK.sub("\n", line).split("\n"):
            part = " ".join(_LINE_PREFIX.sub("", part).split()).rstrip(" |")
            if part:
                result.append(part)
    return result


def _is_title(value: str, *, words: int = 8) -> bool:
    return bool(_ROLE.search(value)) and len(value.split()) <= words


def _is_headline(line: str) -> bool:
    """Whether a line on its own reads as a job title."""
    return (
        _is_title(line)
        and (line[0].isupper() or line[0].isdigit() or line[0] == ".")
        and line[-1] not in ".?:"
        and not _PROSE.search(line)
        and not _RECRUITER.search(line)
        and not re.search(r"\bat\b|@|://", line)
    )


def _company(value: str) -> str:
    """Return a clean company name, or nothing when the text does not name one."""
    name = re.split(r"\s+[|•·]\s+|\s[-–—]\s|\s*\(", value.strip())[0].strip(" .,;:!'\"")
    if (
        not name
        or len(name.split()) > 7
        or len(name) > 80
        or _NOT_COMPANY.match(name)
        or _PLACE.search(name)
        or "://" in name
        or "@" in name
    ):
        return ""
    return name


def _role_after(rest: str) -> tuple[str, str]:
    """Split "a Backend Engineer at Acme in Pune" into the title and what follows."""
    rest = _ROLE_LEAD.sub("", rest)
    end = _ROLE_END.search(rest)
    title = rest[: end.start()] if end else rest
    title = _TITLE_TAIL.sub("", title.strip())
    return (title, rest[end.start() :] if end else "") if _is_title(title) else ("", "")


def _labelled(lines: list[str]) -> dict[str, str]:
    found: dict[str, str] = {}
    for position, line in enumerate(lines):
        for name, pattern in _LABEL_LINES.items():
            match = pattern.match(line)
            if name in found or not match:
                continue
            value = match.group("value").strip(" |")
            below = not value
            if below and position + 1 < len(lines):
                value = lines[position + 1]
                if any(other.match(value) for other in _LABEL_LINES.values()):
                    continue
            if name == "title":
                short = len(value.split()) <= 5 and not below and value[-1:] != "."
                if not _is_title(value, words=12) and not short:
                    continue
                if application_packets._NOISE_PART.search(value) and not _is_title(value):
                    continue
                if _URL.search(value):
                    continue
                at = _AT_COMPANY.search(value)
                if at and _company(at["company"]):
                    found.setdefault("company", _company(at["company"]))
                    value = value[: at.start()].strip()
            elif name == "company":
                value = _company(value)
            elif below and len(value.split()) > 8:
                continue
            if value:
                found[name] = value
            break
    return found


def _listing_page(lines: list[str]) -> dict[str, str]:
    """Read the header of a job page: company, title, "Pune · 2 days ago"."""
    end = next(
        (index for index, line in enumerate(lines) if _ABOUT_JOB.match(line)),
        min(len(lines), 15),
    )
    for meta in range(end - 1, 0, -1):
        if not _LISTING_META.search(lines[meta]):
            continue
        title = next(
            (index for index in range(meta - 1, max(-1, meta - 4), -1)
             if _is_headline(lines[index])),
            None,
        )
        if title is None:
            continue
        below = [part.strip() for part in _SEGMENTS.split(lines[title + 1]) if part.strip()]
        company = location = ""
        if len(below) > 1 and _PLACE.search(below[1]) and not _AGE.search(below[1]):
            company, location = below[0], below[1]
        elif _PLACE.search(below[0]):
            location = below[0]
            above = lines[title - 1] if title else ""
            if len(above.split()) <= 6 and not re.search(r"\d[:%]|^\W", above):
                company = above
        elif title + 2 < len(lines) and _PLACE.search(lines[title + 2]):
            company, location = lines[title + 1], _SEGMENTS.split(lines[title + 2])[0]
        if _SCREEN_WORDS.match(company) or _ROLE.search(company):
            company = ""
        mode = _WORK_MODE.search(" ".join(lines[title + 1 : min(end, title + 6)]))
        if location and mode and not _WORK_MODE.search(location):
            location += f" ({mode.group(1).capitalize()})"
        return {
            "title": lines[title], "company": _company(company), "location": location,
        }
    return {}


def _hiring_sentence(lines: list[str]) -> dict[str, str]:
    """Read "Acme is hiring a Backend Engineer" and its common variants."""
    for index, line in enumerate(lines):
        # Screens and posters wrap a sentence, so also try it with the next line.
        for text in (line, " ".join(lines[index : index + 2])):
            for pattern in (_COMPANY_HIRING, _JOIN, _HIRING_FOR):
                match = pattern.search(text)
                if not match:
                    continue
                title, tail = _role_after(match["rest"])
                if not title:
                    continue
                company = _company(match.groupdict().get("company") or "")
                at = _AT_COMPANY.search(tail)
                place = _PLACE.search(tail)
                return {
                    "title": title,
                    "company": company or (_company(at["company"]) if at else ""),
                    "location": place.group() if place else "",
                }
            match = _TITLE_AT.match(text) if text == line else None
            if match:
                title = _TITLE_TAIL.sub("", match["title"].strip())
                if _is_headline(title) and _company(match["company"]):
                    return {"title": title, "company": _company(match["company"])}
    return {}


def clean_url(value: str) -> str:
    """Return a safe http(s) job link, or an empty string."""
    url = value.strip().rstrip(".,;:!?*'\"")
    if url and "://" not in url:
        url = f"https://{url}"
    try:
        parsed = urlsplit(url)
        host = parsed.hostname or ""
    except ValueError:
        return ""
    if (
        parsed.scheme.lower() not in {"http", "https"}
        or "@" in parsed.netloc
        or not _HOST.fullmatch(host)
        or len(url) > 2000
        or re.search(r"\s", url)
    ):
        return ""
    if match := _LINKEDIN_JOB.match(url):
        # The scraped form, so a shared link finds the job Job Radar already has.
        return f"https://www.linkedin.com/jobs/view/{match[1] or match[2]}"
    return url


def _job_url(text: str, labelled: str) -> str:
    if "@" not in labelled:
        words = _URL.findall(labelled) or [
            word for word in labelled.split() if _HOST.match(word)
        ]
        if words and (url := clean_url(words[0])):
            return url
    urls = [
        url
        for value in [*_URL.findall(text), *_BARE_URL.findall(text)]
        if (url := clean_url(value)) and not _NOT_JOB_LINK.search(url)
    ]
    return next((url for url in urls if _JOB_LINK.search(url)), urls[0] if urls else "")


def _experience_phrase(labelled: str) -> str:
    """Word "Experience: 3+ years" the way the matcher recognizes it."""
    match = re.search(
        r"(?<!\d)(\d{1,2})(?!\d)\s*(?:(?:-|–|—|to)\s*(\d{1,2})(?!\d))?", labelled
    )
    if not match or re.search(r"\bmonths?\b", labelled, re.I):
        return ""
    years = f"{match[1]}-{match[2]}" if match[2] else match[1]
    return f"{years} years experience"


def read_fields(text: str) -> dict[str, Any]:
    """Return what the text states about the job; an unknown company stays empty."""
    lines = _lines(text)
    labels = _labelled(lines)
    found = {**_hiring_sentence(lines), **{
        key: value for key, value in _listing_page(lines).items() if value
    }}
    title = labels.get("title") or found.get("title") or next(
        (line for line in lines[:12] if _is_headline(line)), ""
    )
    company = labels.get("company") or found.get("company", "")
    location = labels.get("location") or found.get("location") or next(
        (
            part.rsplit(":", 1)[-1].strip()
            for line in lines[:15]
            for part in _SEGMENTS.split(line)
            if part and _PLACE.search(part) and len(part.split()) <= 5
            and not _ROLE.search(part) and "://" not in part and "@" not in part
        ),
        "",
    )
    joined = "\n".join(lines)
    if not location and (place := _IN_PLACE.search(joined)):
        location = place["place"]
    return {
        "title": application_packets.clean_title(title, company),
        "company": company,
        "location": location.strip(" .,;")[:120],
        "url": _job_url(joined, labels.get("url", "")),
        "emails": list(
            dict.fromkeys(value.lower() for value in outreach._EMAIL.findall(joined))
        )[:5],
        "required_experience": matcher._required_years(
            f"{text}\n{_experience_phrase(labels.get('experience', ''))}"
        ),
        "skills": skills.find_terms(text),
    }


_MARKED_HEADING = re.compile(r"^\s{0,3}(?:#{1,6}\s+|\d{1,2}[.)]\s+|\*\*.+\*\*:?\s*$)")
_LABELLED_HEADING = re.compile(r"^\W*(?:job |open )?(?:role|position|title)\W*:", re.I)


def split_jobs(text: str) -> list[str]:
    """Return one text per job when several headings each describe a full job."""
    lines = text.split("\n")
    for heading in (_MARKED_HEADING, _LABELLED_HEADING):
        starts = [
            index
            for index, line in enumerate(lines)
            if heading.match(line) and _is_title(line, words=14)
            and not line.rstrip().endswith(".")
        ]
        sections: list[str] = []
        for start, end in zip(starts, [*starts[1:], len(lines)]):
            section = "\n".join(lines[start:end]).strip()
            fields = read_fields(section)
            details = (
                fields["company"], fields["location"], fields["url"] or fields["emails"]
            )
            if sum(map(bool, details)) >= 2:
                sections.append(section)
            elif sections:
                sections[-1] += f"\n{section}"
        if len(sections) > 1:
            return sections
    return [text]


def posted_date(text: str, today: date) -> date:
    """Return the stated posting date, else today."""
    lines = _lines(text)
    for line in lines:
        match = re.match(r"(?:date\s+)?posted(?:\s+on|\s+date)?\s*:?\s*(.+)$", line, re.I)
        if not match:
            continue
        value = " ".join(match[1].replace(",", " ").split()[:3])
        for pattern in (
            "%Y-%m-%d", "%d/%m/%Y", "%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y",
        ):
            for words in (value, value.split(" ")[0]):
                try:
                    return min(datetime.strptime(words, pattern).date(), today)
                except ValueError:
                    continue
    age = _AGE.search("\n".join(lines[:15]))
    if not age:
        return today
    count = int(age[1]) if age[1].isdigit() else 1
    days = {"day": 1, "week": 7, "month": 30}.get(age[2].lower(), 0) * min(count, 100)
    return today - timedelta(days=days)


# --- Reading the file -------------------------------------------------------


def _imports_dir() -> Path:
    return Path(os.environ.get("JOB_RADAR_IMPORTS_PATH", "data/job-imports"))


def _open_image(content: bytes) -> Any:
    # Pillow comes with fpdf2; loaded late because only images need it.
    from PIL import Image

    try:
        image = Image.open(io.BytesIO(content), formats=sorted(set(IMAGE_TYPES.values())))
    except Exception as exc:  # noqa: BLE001 - any decoder error means a bad file
        raise ValueError("this file is not a valid PNG, JPG, or WebP image") from exc
    if image.width * image.height > MAX_IMAGE_PIXELS:
        raise ValueError("image exceeds the 40 megapixel limit")
    return image


def _validate_file(filename: str, content: bytes) -> tuple[str, str]:
    name = Path(filename).name.strip()
    suffix = Path(name).suffix.lower()
    if suffix in {".heic", ".heif"} or (
        content[4:8] == b"ftyp" and content[8:11] in {b"hei", b"hev", b"mif", b"msf"}
    ):
        raise ValueError(ERROR_HEIC)
    if suffix in IMAGE_TYPES:
        if len(content) > MAX_IMAGE_BYTES:
            raise ValueError("image exceeds the 15 MiB limit")
        _open_image(content)
        return name, suffix
    if suffix not in document_library.ALLOWED_TYPES:
        raise ValueError(ERROR_TYPE)
    return document_library._validate_document(name, content)


def _repair_ocr(text: str) -> str:
    """Drop the stray mark a logo or icon leaves, and rejoin a link cut by the edge."""
    text = re.sub(r"^(?:[^\w\s(#]{1,2}|[a-z0-9])[ \t]+(?=[A-Z])", "", text, flags=re.M)
    return re.sub(r"(https?://\S+[-/_])[ \t]*\n+(?=[\w./?=&%-]+[ \t]*(?:\n|$))", r"\1", text)


def _image_text(path: Path) -> str:
    command = document_library._tesseract_command()
    if command is None:
        raise ImportProblem(ERROR_NO_TESSERACT)
    from PIL import Image, ImageOps, ImageStat

    image = ImageOps.exif_transpose(_open_image(path.read_bytes())).convert("L")
    # Measured on sample screenshots: small text and dark mode read better this way.
    if image.width * image.height < 2_000_000:
        image = image.resize((image.width * 2, image.height * 2), Image.Resampling.LANCZOS)
    if ImageStat.Stat(image).mean[0] < 128:
        image = ImageOps.invert(image)
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    try:
        result = subprocess.run(
            [command, "stdin", "stdout", "-l", "eng"],
            input=buffer.getvalue(),
            capture_output=True,
            timeout=OCR_TIMEOUT_SECONDS,
            check=True,
        )
    except subprocess.TimeoutExpired as exc:
        raise ImportProblem(
            "Reading this image took too long. Crop it to the job, then try again."
        ) from exc
    except (OSError, subprocess.CalledProcessError) as exc:
        raise ImportProblem(ERROR_NO_TEXT) from exc
    return _repair_ocr(result.stdout.decode("utf-8", "replace"))


class _NoDoctype(ElementTree.TreeBuilder):
    """Word files never carry a DTD; refusing one blocks entity tricks."""

    def doctype(self, *_args: Any) -> None:
        raise ImportProblem("This DOCX is not a normal Word file. Paste the text instead.")


_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx_blocks(parent: Any) -> list[str]:
    blocks: list[str] = []
    for item in parent:
        if item.tag == f"{_W}p":
            blocks.append(
                "".join(
                    (node.text or "") if node.tag == f"{_W}t"
                    else "\n" if node.tag in {f"{_W}br", f"{_W}cr"}
                    else "\t" if node.tag == f"{_W}tab" else ""
                    for node in item.iter()
                )
            )
        elif item.tag == f"{_W}tr":
            # Direct children only: a nested table is read once, inside its own cell.
            cells = [" ".join(_docx_blocks([cell])).strip() for cell in item]
            blocks.append(" | ".join(cell for cell in cells if cell))
        else:
            blocks.extend(_docx_blocks(item))
    return blocks


def _docx_text(path: Path) -> str:
    try:
        with zipfile.ZipFile(path) as archive:
            with archive.open("word/document.xml") as document:
                content = document.read(MAX_DOCX_XML_BYTES + 1)
        if len(content) > MAX_DOCX_XML_BYTES:
            raise ImportProblem("This DOCX is too large. Paste the text instead.")
        root = ElementTree.fromstring(
            content, parser=ElementTree.XMLParser(target=_NoDoctype())
        )
    except (zipfile.BadZipFile, KeyError, ElementTree.ParseError) as exc:
        raise ImportProblem(
            "This DOCX could not be opened. Save it again, or paste the text."
        ) from exc
    return "\n".join(_docx_blocks(root))


def _file_text(path: Path) -> str:
    """Read one file; the dashboard and the Telegram worker take turns."""
    deadline = time.monotonic() + 300
    with ExitStack() as turn:
        while True:
            try:
                turn.enter_context(run_lock.single_instance(path.with_name(".reading.lock")))
                break
            except run_lock.AlreadyRunningError as exc:
                if time.monotonic() > deadline:
                    raise ImportProblem(
                        "Another file is still being read. Try again in a minute."
                    ) from exc
                time.sleep(0.5)
        if path.suffix in IMAGE_TYPES:
            return _image_text(path)
        if path.suffix == ".docx":
            return _docx_text(path)
        if path.suffix == ".pdf":
            return document_library._convert_document(path)
        return path.read_text(encoding="utf-8-sig")


# --- Import records ---------------------------------------------------------


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _connection() -> sqlite3.Connection:
    connection = storage.connect(dedupe.DATABASE_PATH)
    connection.row_factory = sqlite3.Row
    return connection


def _update(import_id: str, **values: Any) -> bool:
    """Save columns of one import; False means the owner deleted it."""
    values["updated_at"] = _now()
    connection = _connection()
    try:
        with connection:
            return connection.execute(
                f"UPDATE job_imports SET {', '.join(f'{key} = ?' for key in values)} "
                "WHERE import_id = ?",
                (*values.values(), import_id),
            ).rowcount == 1
    finally:
        connection.close()


def _insert(connection: sqlite3.Connection, **values: Any) -> str:
    import_id = values.setdefault("import_id", uuid.uuid4().hex)
    values["created_at"] = values["updated_at"] = _now()
    connection.execute(
        f"INSERT INTO job_imports ({', '.join(values)}) "
        f"VALUES ({', '.join('?' * len(values))})",
        tuple(values.values()),
    )
    return import_id


def create_text_import(
    text: str, *, origin: str = "web", prepare: bool = False
) -> dict[str, Any]:
    """Queue pasted text as one import."""
    if len(text) > MAX_TEXT_CHARS:
        raise ValueError("text exceeds the 50,000 character limit")
    text = tidy_text(text)
    if not text:
        raise ValueError("text is empty")
    connection = _connection()
    try:
        with connection:
            import_id = _insert(
                connection, original_name="Pasted text", origin=origin, text=text,
                prepare=int(prepare),
            )
    finally:
        connection.close()
    return get_import(import_id)


def _store_file(name: str, content: bytes) -> None:
    """Write one import file for its owner only."""
    directory = _imports_dir()
    directory.mkdir(parents=True, exist_ok=True)
    directory.chmod(0o700)
    target = directory / name
    # A download cut off by a restart is written again.
    target.unlink(missing_ok=True)
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stored:
        stored.write(content)


def create_file_import(
    filename: str,
    content: bytes,
    *,
    origin: str = "web",
    prepare: bool = False,
    caption: str = "",
) -> dict[str, Any]:
    """Store one validated file for its owner only and queue it."""
    name, suffix = _validate_file(filename, content)
    import_id = uuid.uuid4().hex
    stored_name = f"{import_id}{suffix}"
    try:
        _store_file(stored_name, content)
        connection = _connection()
        try:
            with connection:
                _insert(
                    connection, import_id=import_id, original_name=name[-200:],
                    stored_name=stored_name, origin=origin, prepare=int(prepare),
                    caption=tidy_text(caption),
                )
        finally:
            connection.close()
    except Exception:
        (_imports_dir() / stored_name).unlink(missing_ok=True)
        raise
    return get_import(import_id)


_SELECT = """
    SELECT i.*, m.match_score, m.exclusion_reason
    FROM job_imports i LEFT JOIN market_jobs m ON m.job_id = i.job_id
"""


def _public(row: sqlite3.Row) -> dict[str, Any]:
    # The reason is read live, so it follows a new CV or changed rules.
    notes = [row[key] for key in ("warning", "note", "exclusion_reason") if row[key]]
    return {
        **{
            key: row[key]
            for key in (
                "import_id", "original_name", "origin", "status", "error", "job_id",
                "match_score", "created_at",
            )
        },
        "fields": {**_FIELDS, **json.loads(row["fields"] or "{}")},
        "text": (row["text"] or "")[:4000],
        "warning": "; ".join(notes) or None,
        "prepared": bool(row["prepared"]),
    }


def get_import(import_id: str) -> dict[str, Any]:
    connection = _connection()
    try:
        row = connection.execute(
            f"{_SELECT} WHERE i.import_id = ?", (import_id,)
        ).fetchone()
    finally:
        connection.close()
    if not row:
        raise ValueError("import not found")
    return _public(row)


def list_imports() -> list[dict[str, Any]]:
    connection = _connection()
    try:
        return [
            _public(row)
            for row in connection.execute(
                f"{_SELECT} ORDER BY i.created_at DESC, i.rowid DESC LIMIT 50"
            )
        ]
    finally:
        connection.close()


def _stale() -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()


def _requeue_interrupted(connection: sqlite3.Connection, origin: str) -> None:
    """Queue again what was being read at a stop, but give up on a file that causes it."""
    connection.execute(
        """UPDATE job_imports SET interruptions = interruptions + 1,
               status = CASE WHEN interruptions + 1 >= ? THEN 'failed' ELSE 'queued' END,
               error = CASE WHEN interruptions + 1 >= ? THEN ? ELSE error END
           WHERE origin = ? AND status = 'processing'""",
        (MAX_INTERRUPTIONS, MAX_INTERRUPTIONS, ERROR_INTERRUPTED, origin),
    )


def pending_import_ids() -> list[str]:
    """Return unfinished imports the server must pick up when it starts."""
    connection = _connection()
    try:
        with connection:
            # The application worker recovers the Telegram ones itself.
            _requeue_interrupted(connection, "web")
            return [
                str(row[0])
                for row in connection.execute(
                    "SELECT import_id FROM job_imports WHERE origin = 'web' "
                    "AND status = 'queued' ORDER BY created_at, rowid"
                )
            ]
    finally:
        connection.close()


def retry_import(import_id: str) -> dict[str, Any]:
    """Queue an import again; the caller schedules the work."""
    connection = _connection()
    try:
        with connection:
            changed = connection.execute(
                """UPDATE job_imports SET
                       fields = CASE WHEN status = 'needs_details' THEN NULL
                                     ELSE fields END,
                       status = 'queued', error = NULL, interruptions = 0,
                       updated_at = ?
                   WHERE import_id = ? AND (status IN ('failed', 'needs_details')
                       OR (status = 'added' AND prepare = 1 AND prepared = 0)
                       OR (status IN ('queued', 'processing') AND updated_at < ?))""",
                (_now(), import_id, _stale()),
            ).rowcount
    finally:
        connection.close()
    item = get_import(import_id)
    if not changed:
        raise ValueError("this import has nothing to try again")
    return item


def delete_import(import_id: str) -> None:
    """Remove the record and its file; the job stays."""
    connection = _connection()
    try:
        with connection:
            row = connection.execute(
                "DELETE FROM job_imports WHERE import_id = ? RETURNING stored_name",
                (import_id,),
            ).fetchone()
    finally:
        connection.close()
    if not row:
        raise ValueError("import not found")
    if row[0]:
        (_imports_dir() / str(row[0])).unlink(missing_ok=True)


# --- Adding the job ---------------------------------------------------------


def _title_key(value: Any) -> str:
    # U+FE0F only styles the emoji before it.
    text = unicodedata.normalize("NFKC", str(value or "")).casefold().replace("\ufe0f", "")
    return " ".join(
        "".join(
            char if char in "+#" or unicodedata.category(char)[0] in "LMN" else " "
            for char in text
        ).split()
    )


def _shared_link(url: str) -> bool:
    parsed = urlsplit(url)
    return bool(
        _SHARED_HOST.search(parsed.hostname or "")
        or (not parsed.query and _SHARED_PATH.search(parsed.path))
    )


def _known_jobs(
    connection: sqlite3.Connection, title: str, company: str, url: str
) -> list[str]:
    """Return stored jobs with the same link, then the same title and company."""
    known: list[str] = []
    if url and not _shared_link(url):
        known = [
            row[0]
            for row in connection.execute(
                "SELECT job_id FROM market_jobs WHERE job_id = ? OR job_url = ?",
                (dedupe.job_id_for(pd.Series({"job_url": url})), url),
            )
        ]
    return known + [
        row["job_id"]
        for row in connection.execute(
            """SELECT job_id, title FROM market_jobs WHERE normalized_company = ?
                   AND (normalized_company != '' OR LOWER(company) = LOWER(?))
               ORDER BY first_seen_at DESC""",
            (dedupe.normalize_company(company), company),
        )
        if _title_key(row["title"]) == _title_key(title)
    ]


def _new_row(fields: dict[str, Any], text: str, posted: date) -> dict[str, Any]:
    location = fields["location"] or None
    remote, restriction = matcher.hn_remote_status(
        f"{fields['title']} {location or ''}", "" if location else text
    )
    url = fields["url"] or None
    return {
        "title": fields["title"],
        "company": fields["company"],
        "site": SITE,
        "job_url": url,
        "description": text or None,
        "city": location,
        "location": location,
        "is_remote": True if remote else False if location else None,
        "remote_restriction": restriction,
        "experience": _experience_phrase(_labelled(_lines(text)).get("experience", "")),
        "date_posted": posted.isoformat(),
        "_job_id": dedupe._job_id(fields["title"], fields["company"], SITE)
        if url and _shared_link(url) else None,
    }


def _stored_row(stored: sqlite3.Row, text: str) -> dict[str, Any]:
    row = json.loads(stored["raw_payload"] or "{}")
    for key in ("title", "company", "site", "job_url", "description", "country",
                "city", "is_remote", "date_posted"):
        if market._present(stored[key]):
            row[key] = stored[key]
    if not stored["description_complete"] and text:
        row["description"] = text
    return {**row, "_job_id": stored["job_id"]}


def _add_job(
    item: dict[str, Any], fields: dict[str, Any]
) -> tuple[str, str | None, int | None]:
    """Rate and store the job like a scraped one; return its ID, note, and years."""
    config = main.load_config()
    resume = config["resume"]
    try:
        profile = main._add_document_keywords(
            resume_profile.load_or_refresh(
                document_library.resume_paths(resume),
                resume.get("cache_path", "data/resume_profile.json"),
                write_cache=False,
            )
        )
    except RuntimeError as exc:
        raise ImportProblem(ERROR_NO_CV) from exc
    options = main._matching_options(config, profile)

    text = item["text"] or ""
    current = item["job_id"]
    posted = posted_date(text, datetime.fromisoformat(item["created_at"]).date())
    row = _new_row(fields, text, posted)
    connection = _connection()
    try:
        known = _known_jobs(connection, fields["title"], fields["company"], fields["url"])
        own = connection.execute(
            "SELECT job_id FROM market_jobs WHERE job_id = ? AND site = ?",
            (current, SITE),
        ).fetchone()
        if known and not (own and current in known):
            row = _stored_row(
                connection.execute(
                    "SELECT * FROM market_jobs WHERE job_id = ?", (known[0],)
                ).fetchone(),
                text,
            )
            if own:
                with connection:
                    connection.execute(
                        """INSERT OR IGNORE INTO job_triage
                               (job_id, decision, reason, actor, decided_at, updated_at)
                           SELECT ?, 'reject', 'duplicate', 'import', ?, ?
                           WHERE NOT EXISTS (SELECT 1 FROM job_imports
                                             WHERE job_id = ? AND import_id != ?)""",
                        (current, _now(), _now(), current, item["import_id"]),
                    )
        elif own:
            row["_job_id"] = current
            with connection:
                # The upsert keeps old values when the owner clears a field.
                connection.execute(
                    "UPDATE market_jobs SET job_url = NULL, city = NULL, "
                    "is_remote = NULL WHERE job_id = ?",
                    (current,),
                )
    finally:
        connection.close()

    frame = matcher.evaluate_jobs(
        pd.DataFrame([row]), profile, feedback=dedupe.feedback_adjustments(), **options
    )
    frame = market.add_action_scores(opportunity.score_jobs(frame))
    rated = frame.iloc[0]
    note = None
    if not rated["matched"] or not rated["country_eligible"]:
        # The Inbox keeps the owner's jobs whatever the rules say.
        frame["matched"] = frame["country_eligible"] = True
        if not market._present(rated["exclusion_reason"]):
            note = (
                f"fit {rated['match_score']} is below your minimum of "
                f"{options['minimum_score']}"
            )
    job_id = dedupe.job_id_for(frame.iloc[0])
    market.persist_evaluated(frame, 0)

    stored = frame.iloc[0]
    connection = _connection()
    try:
        # One transaction: a running search must never alert or hide the owner's own job.
        with connection:
            connection.execute(
                "UPDATE job_imports SET job_id = ? WHERE import_id = ?",
                (job_id, item["import_id"]),
            )
            connection.execute(
                "UPDATE market_jobs SET matched = 1, country_eligible = 1 WHERE job_id = ?",
                (job_id,),
            )
            dedupe.filter_new(frame, connection=connection)
            connection.execute(
                """UPDATE seen_jobs SET title = ?, company = ?, normalized_company = ?,
                       notification_payload = ?, is_active = 1, expired_at = NULL,
                       notified_at = COALESCE(notified_at, CURRENT_TIMESTAMP)
                   WHERE job_id = ?""",
                (
                    stored["title"], stored["company"],
                    dedupe.normalize_company(stored["company"]),
                    dedupe._notification_payload(stored), job_id,
                ),
            )
        decided = connection.execute(
            """SELECT CASE WHEN a.job_id IS NOT NULL THEN 'applied to'
                           WHEN t.decision = 'save' THEN 'saved'
                           WHEN t.decision IN ('reject', 'ineligible') THEN 'skipped'
                           ELSE 'started on' END
               FROM market_jobs m
               LEFT JOIN applications a ON a.job_id = m.job_id
               LEFT JOIN job_triage t ON t.job_id = m.job_id
               WHERE m.job_id = ? AND COALESCE(a.job_id, t.job_id) IS NOT NULL""",
            (job_id,),
        ).fetchone()
    finally:
        connection.close()
    if decided:
        note = f"you already {decided[0]} this job, so it is not in the Inbox"
    years = rated["required_experience"]
    return job_id, note, int(years) if market._present(years) else None


def _prepare(job_id: str) -> str | None:
    """Do what the dashboard's Prepare button does; return a problem, if any."""
    try:
        config = main.load_config()
        market.set_triage(job_id, "apply")
        application_packets.create_packet(
            job_id,
            document_library.resume_paths(config["resume"]),
            tailoring=config.get("resume_tailoring") or {},
        )
    except Exception as exc:  # noqa: BLE001 - the job itself is already added
        LOGGER.warning("job_import prepare failed: %s", type(exc).__name__)
        reason = str(exc) if isinstance(exc, (ValueError, RuntimeError)) else "try again"
        return f"The job was added, but the application was not prepared: {reason}"[:500]
    return None


def _run_automations() -> None:
    try:
        # A running search sends alerts too, and runs the automations itself after
        # storing its jobs; one that is already past that step leaves this job to the next.
        with run_lock.single_instance():
            automations.run_for_new_jobs(main.load_config())
    except run_lock.AlreadyRunningError:
        LOGGER.info("job_import automations left to the running search")
    except Exception:  # noqa: BLE001 - the job itself is already added
        LOGGER.exception("job_import automations failed")


def _finish(row: dict[str, Any], fields: dict[str, Any]) -> None:
    """Add or correct the job of a claimed import and record the outcome."""
    import_id = row["import_id"]
    if not _update(import_id, fields=json.dumps(fields)):
        return
    if not fields["title"] or not fields["company"]:
        _update(import_id, status="needs_details")
        return
    job_id, note, years = _add_job(row, fields)
    if years is not None:
        fields["required_experience"] = years
    _update(import_id, job_id=job_id, fields=json.dumps(fields), note=note)
    error = None
    prepared = bool(row["prepared"])
    if row["prepare"] and not prepared:
        error = _prepare(job_id)
        prepared = error is None
    _update(import_id, status="added", error=error, prepared=int(prepared))
    if row["job_id"] is None:
        _run_automations()


def _claim(import_id: str, statuses: tuple[str, ...]) -> dict[str, Any] | None:
    connection = _connection()
    try:
        with connection:
            row = connection.execute(
                f"""UPDATE job_imports SET status = 'processing', error = NULL,
                        updated_at = ?
                    WHERE import_id = ? AND status IN ({','.join('?' * len(statuses))})
                    RETURNING *""",
                (_now(), import_id, *statuses),
            ).fetchone()
        return dict(row) if row else None
    finally:
        connection.close()


def _fail(import_id: str, exc: Exception) -> None:
    safe = isinstance(exc, (ImportProblem, document_library.DocumentProcessingError))
    LOGGER.warning(
        "job_import %s failed: %s", import_id, type(exc).__name__, exc_info=not safe
    )
    _update(import_id, status="failed", error=str(exc)[:500] if safe else ERROR_GENERIC)


def _patiently(call: Callable[[], Any]) -> Any:
    """Try a Telegram request a few times before giving up."""
    for pause in TELEGRAM_RETRY_PAUSES:
        try:
            return call()
        except RuntimeError:
            time.sleep(pause)
    return call()


def _download(row: dict[str, Any]) -> None:
    try:
        content = _patiently(lambda: notifier.download_file(row["file_id"]))
        _validate_file(row["original_name"], content)
    except ValueError as exc:
        raise ImportProblem(str(exc)) from exc
    except RuntimeError as exc:
        raise ImportProblem(ERROR_DOWNLOAD) from exc
    _store_file(row["stored_name"], content)
    if not _update(row["import_id"], file_id=None):
        (_imports_dir() / row["stored_name"]).unlink(missing_ok=True)
        raise ImportProblem("This import was deleted.")


def _read(row: dict[str, Any]) -> list[str]:
    """Extract and save the text; return the IDs of further jobs in the same file."""
    text = row["text"]
    split = row["stored_name"] is None
    if text is None:
        if split:
            raise ImportProblem(ERROR_NOT_KEPT)
        if row["file_id"]:
            _download(row)
        path = _imports_dir() / row["stored_name"]
        split = path.suffix in {".md", ".txt"}
        text = tidy_text(f"{_file_text(path)}\n{row['caption']}")
        if len(re.findall(r"[^\W\d_]{2,}", text)) < 3:
            raise ImportProblem(ERROR_NO_TEXT)
    elif row["fields"] or not split:
        return []
    parts = split_jobs(text) if split else [text]
    if len(parts) > MAX_JOBS_PER_FILE:
        row["warning"] = f"only the first {MAX_JOBS_PER_FILE} jobs were added"
        parts = parts[:MAX_JOBS_PER_FILE]
    parts = [part[:MAX_TEXT_CHARS] for part in parts]
    row["text"] = parts[0]
    connection = _connection()
    try:
        with connection:
            if not connection.execute(
                "UPDATE job_imports SET text = ?, warning = ? WHERE import_id = ?",
                (parts[0], row["warning"], row["import_id"]),
            ).rowcount:
                return []
            return [
                _insert(
                    connection, original_name=row["original_name"], text=part,
                    origin=row["origin"], prepare=row["prepare"],
                    update_id=row["update_id"], part=number,
                )
                for number, part in enumerate(parts[1:], 1)
            ]
    finally:
        connection.close()


def process_import(import_id: str) -> list[str]:
    """Read one queued import and add its jobs; return every import ID it made."""
    row = _claim(import_id, ("queued",))
    if row is None:
        return []
    more: list[str] = []
    try:
        more = _read(row)
        fields = json.loads(row["fields"]) if row["fields"] else read_fields(row["text"])
        _finish(row, fields)
    except Exception as exc:  # noqa: BLE001 - shown on the import, never raised
        _fail(import_id, exc)
    return [import_id, *(done for extra in more for done in process_import(extra))]


def _check_linked(item: dict[str, Any], fields: dict[str, Any]) -> None:
    """Refuse to correct a job that was found on a job site, unless the change re-links."""
    old = item["fields"]
    changed = [key for key in ("title", "company", "location", "url") if fields[key] != old[key]]
    connection = _connection()
    try:
        job = connection.execute(
            "SELECT * FROM market_jobs WHERE job_id = ? AND site != ?",
            (item["job_id"], SITE),
        ).fetchone()
        if job is None:
            return
        relink = "url" in changed
        known = _known_jobs(
            connection, fields["title"], fields["company"], fields["url"] if relink else ""
        )
        if known and job["job_id"] not in known and not relink:
            # The old link belongs to the old job and would win over the new title.
            fields["url"] = connection.execute(
                "SELECT job_url FROM market_jobs WHERE job_id = ?", (known[0],)
            ).fetchone()[0] or ""
            return
    finally:
        connection.close()
    if relink and known[:1] != [job["job_id"]]:
        return
    stored = _stored_row(job, "")
    published = {
        "title": [job["title"]], "company": [job["company"]], "url": [job["job_url"]],
        "location": [job["city"], stored.get("location")],
    }
    if any(
        fields[key].casefold()
        not in {" ".join(str(value or "").split()).casefold() for value in published[key]}
        for key in changed
    ):
        raise ValueError(
            f"This job was already found on {notifier._source_name(job['site'])}, "
            "so its details stay as published."
        )


def update_import(import_id: str, changes: dict[str, Any]) -> dict[str, Any]:
    """Complete or correct the details, then add or update the job."""
    names = ("title", "company", "location", "url")
    values: dict[str, str] = {}
    for name in names:
        if name not in changes:
            continue
        value = changes[name]
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{name} must be text")
        values[name] = " ".join((value or "").split())
        if len(values[name]) > (2000 if name == "url" else 200):
            raise ValueError(f"{name} is too long")
    if not values:
        raise ValueError("provide title, company, location, or url")
    if values.get("url"):
        values["url"] = clean_url(values["url"])
        if not values["url"]:
            raise ValueError("url must be a full http or https link")
    item = get_import(import_id)
    fields = {**item["fields"], **values}
    if item["job_id"] and not (fields["title"] and fields["company"]):
        raise ValueError("title and company must not be empty")
    if item["job_id"]:
        _check_linked(item, fields)
    row = _claim(import_id, ("needs_details", "failed", "added"))
    if row is None:
        raise ValueError("this import is still being processed; try again in a moment")
    try:
        _finish(row, fields)
    except Exception as exc:  # noqa: BLE001 - shown on the import
        _fail(import_id, exc)
    return get_import(import_id)


# --- Telegram ---------------------------------------------------------------


def queue_telegram(update_id: int, message: dict[str, Any]) -> None:
    """Store one owner message as an import; nothing is downloaded or read here."""
    caption = str(message.get("text") or message.get("caption") or "")
    # Forwarded posts hide the link behind words such as "Apply here".
    for entity in message.get("entities") or message.get("caption_entities") or []:
        if entity.get("type") == "text_link":
            caption += f"\n{entity.get('url')}"
    import_id = uuid.uuid4().hex
    values: dict[str, Any] = {"original_name": "Pasted text"}
    photos = message.get("photo") or []
    file = message.get("document") or max(
        photos, key=lambda size: size.get("width", 0) * size.get("height", 0), default=None
    )
    if file is None:
        values["text"] = tidy_text(caption)
    else:
        name = "photo.jpg" if photos else Path(str(file.get("file_name") or "file")).name
        suffix = Path(name).suffix.lower()
        error = None
        if suffix in {".heic", ".heif"}:
            error = ERROR_HEIC
        elif suffix not in {*IMAGE_TYPES, *document_library.ALLOWED_TYPES}:
            error = ERROR_TYPE
        elif int(file.get("file_size") or 0) > notifier.MAX_DOWNLOAD_BYTES:
            error = "Files over 20 MB must be uploaded in the dashboard."
        values = {"original_name": name[-200:], "caption": tidy_text(caption)}
        if error:
            values |= {"status": "failed", "error": error}
        else:
            values |= {
                "file_id": str(file.get("file_id")), "stored_name": f"{import_id}{suffix}",
            }
    connection = _connection()
    try:
        with connection:
            # Telegram repeats an update when its offset could not be saved.
            if not connection.execute(
                "SELECT 1 FROM job_imports WHERE update_id = ?", (update_id,)
            ).fetchone():
                _insert(
                    connection, import_id=import_id, origin="telegram",
                    update_id=update_id, **values,
                )
    finally:
        connection.close()


def _reply_line(item: dict[str, Any]) -> str:
    fields = item["fields"]
    if item["status"] == "added":
        line = f"Added: {fields['title']} at {fields['company']}, fit {item['match_score']:g}"
        return "\n".join(
            [line, *(f"Note: {value}" for value in (item["warning"], item["error"]) if value)]
        )
    if item["status"] == "failed":
        return f"Not added: {item['error'].rstrip('.')}. You can also fill it in on the dashboard."
    missing = " and ".join(name for name in ("title", "company") if not fields[name])
    found = f" for {fields['title']}" if fields["title"] else ""
    return f"Not added yet: I could not find the {missing}{found}. Complete it in the dashboard."



def _reply(update_id: int) -> None:
    """Send the one answer to a message, covering every job found in it."""
    connection = _connection()
    try:
        items = [
            _public(row)
            for row in connection.execute(
                f"{_SELECT} WHERE i.update_id = ? ORDER BY i.part", (update_id,)
            )
        ]
    finally:
        connection.close()
    markup = None
    if len(items) == 1 and items[0]["job_id"]:
        markup = notifier.job_reply_markup(
            pd.Series(
                {"job_id": items[0]["job_id"], "job_url": items[0]["fields"]["url"] or None}
            )
        )
    text = "\n".join(_reply_line(item) for item in items)[:4000]
    try:
        _patiently(lambda: notifier.send_text(text, reply_markup=markup))
    except RuntimeError as exc:
        LOGGER.error("telegram_import_reply=failed error=%s", type(exc).__name__)
    connection = _connection()
    try:
        with connection:
            connection.execute(
                "UPDATE job_imports SET replied = 1 WHERE update_id = ?", (update_id,)
            )
    finally:
        connection.close()


def telegram_step() -> bool:
    """Read the oldest waiting message, then answer every finished one."""
    connection = _connection()
    try:
        waiting = connection.execute(
            """SELECT import_id FROM job_imports
               WHERE origin = 'telegram' AND status = 'queued'
               ORDER BY created_at, rowid LIMIT 1"""
        ).fetchone()
    finally:
        connection.close()
    if waiting:
        process_import(waiting[0])
    connection = _connection()
    try:
        finished = [
            row[0]
            for row in connection.execute(
                """SELECT update_id FROM job_imports WHERE update_id IS NOT NULL
                   GROUP BY update_id
                   HAVING MAX(replied) = 0
                       AND SUM(status IN ('queued', 'processing')) = 0
                   ORDER BY update_id"""
            )
        ]
    finally:
        connection.close()
    for update_id in finished:
        _reply(update_id)
    return waiting is not None


def recover_telegram() -> None:
    """Queue again what the application worker was reading when it stopped."""
    connection = _connection()
    try:
        with connection:
            _requeue_interrupted(connection, "telegram")
    finally:
        connection.close()


def run_telegram_imports() -> None:
    """Import Telegram messages one at a time, for as long as the worker lives."""
    recovered = False
    while True:
        busy = False
        try:
            if not recovered:
                recover_telegram()
                recovered = True
            busy = telegram_step()
        except Exception:  # noqa: BLE001 - the next message must still run
            LOGGER.exception("telegram_imports=failed")
        if not busy:
            time.sleep(5)
