"""Tell from one mail whether an application was sent, rejected, or moved on.

Everything here errs towards "unsure": a wrong record is worse than a question.
"""

from __future__ import annotations

import re
from typing import Any

from bs4 import BeautifulSoup, NavigableString

from .. import application_packets, dedupe

_MAX_TEXT = 6000
_BLOCKS = [
    "p", "div", "td", "tr", "table", "li", "ul", "h1", "h2", "h3", "h4", "h5", "h6",
]
# Job recommendations and quoted mail say nothing about this application.
_TAIL = re.compile(
    r"\n[^\n]{0,40}\b(?:similar jobs|recommended (?:jobs|for you)|more jobs|"
    r"jobs you (?:may|might)|people also viewed)\b"
    r"|\n(?:On [^\n]{5,200} wrote:|-+ ?(?:Original|Forwarded) message)",
    re.IGNORECASE,
)
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")

_IF = r"\b(?:if|should|unless|whether|in case|when|once|until|may|might)\b"
_MAYBE_REJECTED = re.compile(_IF, re.IGNORECASE)
# "If you are not selected, ..." is ordinary receipt text; other hedges are not clear.
_ORDINARY = re.compile(r"\b(?:if|should|unless|whether|in case|until)\b", re.IGNORECASE)
_MAYBE_INTERVIEW = re.compile(
    rf"{_IF}|\b(?:will|could|can|before|after|typically|usually)\b|['’]ll\b",
    re.IGNORECASE,
)
_NOT = r"(?:\bnot|n['’]t|\bcannot|\bunable to)\s+(?:be\s+|to\s+be\s+|to\s+|been\s+)?"
_REJECTED = re.compile(
    rf"{_NOT}(?:mov\w+\s+(?:you\w*\s+|your application\s+)?(?:forward|ahead|on)"
    r"|go\w*\s+(?:forward|ahead)|proceed\w*\s+(?:with|further|to)|progress\w*"
    r"|continu\w*\s+with|advanc\w*|pursu\w*|selected|shortlisted|successful)"
    r"|\bwith\s+(?:other|another|different)\s+(?:\w+\s+)?(?:candidate|applicant)"
    r"|\b(?:pursue|selected|chosen|chose)\s+(?:other|another)\s+"
    r"(?:candidate|applicant)"
    r"|\bno longer\s+(?:being\s+|be\s+)?(?:consider|under consider|in consider|moving)"
    r"|\b(?:position|role|job|vacancy)\s+(?:has\s+(?:now\s+|already\s+)?been|is|is now)"
    r"\s+(?:filled|closed)"
    r"|\bregret to inform\b|\bunsuccessful\b"
    r"|\bnot\s+(?:the right|a)\s+(?:good\s+|right\s+|strong\s+)?(?:fit|match)\b",
    re.IGNORECASE,
)
_DOUBT = re.compile(
    r"\bunfortunately\b|\bregret\b|\bother (?:candidates|applicants)\b"
    r"|\b(?:finish|complete|continue|resume) (?:your|the) (?:job )?application\b"
    r"|\bincomplete\b|\bnot (?:yet )?(?:been )?submitted\b|\bwithdr[ae]w",
    re.IGNORECASE,
)
_EVENT = r"(?:interview|call|chat|conversation|assessment|coding \w+|take[- ]home)"
_INTERVIEW = re.compile(
    r"(?:\bwould|['’]d)\s+(?:like|love)\s+to\s+(?:invite|schedule|set up|arrange|speak"
    r"|chat|meet|talk|move\s+(?:you\s+)?forward)"
    rf"|\binvit(?:e|ed|ing)\s+you\s+(?:to|for)\s+(?:\w+\s+){{0,5}}{_EVENT}"
    rf"|\b(?:schedule|book|confirm)\s+(?:a|an|your|the)\s+(?:\w+\s+){{0,3}}{_EVENT}"
    r"|\binterview\s+(?:is\s+|has been\s+)?(?:confirmed|scheduled|invitation)"
    r"|\binvitation\s+(?:to|for)\s+(?:an?\s+)?(?:\w+\s+){0,2}interview"
    r"|\bcomplete\s+(?:the|this|an?|your)\s+(?:\w+\s+){0,3}(?:assessment|coding \w+)"
    r"|(?<!not )(?<!not been )\bshortlisted\b",
    re.IGNORECASE,
)
_CONFIRMED = re.compile(
    r"\bthank(?:s| you)(?: so much| very much)?,? for (?:applying|(?:submitting )?your "
    r"(?:recent )?application|submitting)"
    r"|\bapplication\s+(?:(?:was|has been|is|were)\s+)?(?:successfully\s+)?"
    r"(?:sent|submitted|received)\b"
    r"|\breceived your (?:job )?application\b|\bsuccessfully applied\b"
    r"|\byou(?:['’]ve| have)? applied (?:to|for)\b|^Indeed Application:",
    re.IGNORECASE | re.MULTILINE,
)
_STAGES = (
    ("assessment", r"\bassessment\b|\bcoding (?:test|challenge|exercise)|\btake[- ]home"),
    ("final_interview", r"\bfinal (?:round|interview)"),
    ("technical_interview", r"\btechnical (?:round|interview|screen)"),
)

_UPPER = r"(?-i:[A-Z0-9])"
_TITLE = rf"(?P<title>{_UPPER}[^\n;?!]{{1,90}}?)"
_COMPANY = rf"(?P<company>{_UPPER}[^\n;?!:,|]{{0,60}}?)"
_LOWER_NEXT = r"\s+(?-i:[a-z])"
_END = (
    r"(?=\s*(?:$|[\n!,;:|(]|\.(?:\s|$)|\s[-–—]\s)"
    r"|\s+(?:via|through|on|today|recently)\b"
    rf"|\s+(?:and|for|has|have|was|is|as|with|at|in|we|to){_LOWER_NEXT})"
)
_JOB = r"(?:role|position|opening|vacancy|opportunity|job|post)"
_NAMES = tuple(
    # Overlapping, so one long wrong match cannot hide the right one inside it.
    re.compile(rf"(?={pattern})", re.IGNORECASE | re.MULTILINE)
    for pattern in (
        rf"\b(?:appl(?:y|ying|ied)|application|interest|candidacy)\s+(?:for|to|in)\s+"
        rf"(?:the\s+|our\s+|an?\s+)?{_TITLE}(?:\s+{_JOB})?\s+(?:at|with)\s+"
        rf"{_COMPANY}{_END}",
        rf"\b(?:for|to|in)\s+(?:the|our|an?)\s+{_TITLE}\s+{_JOB}\b",
        rf"\b{_JOB}\s+(?:of|as)\s+(?:an?\s+|the\s+)?{_TITLE}"
        rf"(?:\s+(?:at|with)\s+{_COMPANY}{_END}|\s+(?:at|with)\s|{_END})",
        rf"^Indeed Application:\s*{_TITLE}$",
        rf"\bapplication\s+for\s+(?:the\s+)?{_TITLE}{_END}",
        r"\b(?:apply|applying|applied|application|interest)\s+"
        r"(?:(?:was|has been|is)\s+(?:successfully\s+)?(?:sent|submitted)\s+)?"
        rf"(?:to|at|with|in)\s+(?:joining\s+)?{_COMPANY}{_END}",
        rf"\bsent\s+to\s+{_COMPANY}{_END}",
        rf"\b{_JOB}\s+(?:at|with)\s+{_COMPANY}{_END}",
    )
)
_NOT_A_NAME = re.compile(
    r"\b(?:appl(?:y|ying|ied|ication)|for|your|our|we|us|you|this|role|roles|position|"
    r"positions|job|jobs|interest|thank|team|has|have|been|was|were|is|are|will|"
    r"received|submitted)\b|\.\s",
    re.IGNORECASE,
)


def body_text(html: str | None, plain: str | None) -> str:
    """Return readable text with one line per block, without what follows the mail."""
    if html:
        soup = BeautifulSoup(html, "lxml")
        for tag in soup(["style", "script", "head"]):
            tag.decompose()
        for string in soup.find_all(string=lambda value: type(value) is NavigableString):
            string.replace_with(re.sub(r"\s+", " ", string))
        for tag in soup.find_all("br"):
            tag.replace_with("\n")
        for tag in soup.find_all(_BLOCKS):
            tag.insert_before("\n")
            tag.append("\n")
        text = soup.get_text()
    else:
        # A single line break in plain text only wraps the sentence.
        text = re.sub(r"(?<!\n)\r?\n(?!\r?\n)", " ", plain or "")
    lines = (" ".join(line.split()) for line in text.splitlines())
    joined = "\n" + "\n".join(line for line in lines if line)
    return _TAIL.split(joined, maxsplit=1)[0][:_MAX_TEXT].strip()


def _firm(pattern: re.Pattern[str], hedge: re.Pattern[str], sentences: list[str]) -> bool:
    """Whether a sentence states it, not "if you are not selected, ..."."""
    return any(
        (match := pattern.search(sentence)) and not hedge.search(sentence[: match.start()])
        for sentence in sentences
    )


def classify(subject: str, text: str) -> tuple[str | None, bool]:
    """Return confirmation, rejection, interview, or None, and whether to ask."""
    sentences = [subject, *_SENTENCE.split(text)]
    rejected = _firm(_REJECTED, _MAYBE_REJECTED, sentences)
    interview = _firm(_INTERVIEW, _MAYBE_INTERVIEW, sentences)
    if rejected or interview:
        if rejected and interview:
            return None, False
        return ("rejection" if rejected else "interview"), False
    if not _CONFIRMED.search(f"{subject}\n{text}"):
        return None, False
    doubt = any(
        (_DOUBT.search(sentence) or _REJECTED.search(sentence))
        and not _ORDINARY.search(sentence)
        for sentence in sentences
    )
    return "confirmation", doubt


def stage(subject: str, text: str) -> str:
    """Name the hiring stage an interview mail is about."""
    for name, pattern in _STAGES:
        if re.search(pattern, f"{subject}\n{text}", re.IGNORECASE):
            return name
    return "recruiter_screen"


def names(subject: str, text: str) -> tuple[str | None, str | None]:
    """Return the company and title only when the mail names exactly one of each."""
    companies: dict[str, str] = {}
    titles: dict[str, str] = {}
    for pattern in _NAMES:
        for source in (subject, text):
            for match in pattern.finditer(source):
                found: dict[str, Any] = match.groupdict()
                company = (found.get("company") or "").strip(" .\"'“”")
                key = dedupe.normalize_company(company)
                if (
                    key
                    and not _NOT_A_NAME.search(company)
                    and not application_packets._ROLE_WORD.search(company)
                ):
                    companies.setdefault(key, company)
                title = (found.get("title") or "").strip(" .\"'“”")
                if (
                    application_packets._ROLE_WORD.search(title)
                    and not _NOT_A_NAME.search(title)
                    and not re.search(r"\s(?:at|with)\s", title)
                ):
                    titles.setdefault(title.casefold(), title)
    return (
        next(iter(companies.values())) if len(companies) == 1 else None,
        next(iter(titles.values())) if len(titles) == 1 else None,
    )
