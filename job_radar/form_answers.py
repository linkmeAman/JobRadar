"""The owner's saved answers and how they match an application form's questions."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import tempfile
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any

import yaml

from . import matcher
from .dedupe import normalize_company
from .skills import canonical_term, display_name, find_terms


@dataclass(frozen=True)
class Question:
    """One field on an application form, as the applicant reads it."""

    key: str  # the form's own field id, only meaningful on that form
    label: str
    kind: str  # text, textarea, select, multiselect, checkbox
    required: bool
    options: tuple[str, ...] = ()


@dataclass(frozen=True)
class Answer:
    """What to enter: a text, one option, several options, or a tick."""

    value: str | tuple[str, ...] | bool
    source: str  # the answers-file key or "saved" that supplied it


class AnswersError(ValueError):
    """The private answer files cannot safely be used."""


@dataclass(frozen=True)
class Answers:
    """Immutable profile values and question-specific saved overrides."""

    values: Mapping[str, Any]
    saved: Mapping[str, Any]

    @property
    def never_apply(self) -> tuple[str, ...]:
        return tuple(self.values.get("never_apply") or ())

    @property
    def resume_path(self) -> str | None:
        return self.values.get("resume_path") or None


class _AnswersLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        self.flatten_mapping(node)
        values = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, str) or key in values:
                raise AnswersError("Answers YAML keys must be unique text keys.")
            values[key] = self.construct_object(value_node, deep=deep)
        return values


_TEXT = set(
    """
legal_first_name legal_last_name preferred_name email phone address_line city state
postal_code country linkedin current_company current_title current_start citizenship
degree field_of_study college last_working_day github portfolio resume_path heard_from demographic
cover_letter
""".split()
)
_NUMBERS = set(
    """
total_years notice_period_days current_ctc expected_ctc expected_usd office_days
graduation_year study_start_year relevant_years
""".split()
)
_BOOLS = {
    "share_current_ctc",
    "shorten_notice",
    "relocate",
    "accept_privacy_notice",
    "marketing",
    "over_18",
    "serving_notice_period",
    "other_offers",
    "military_service",
    "relocate_anywhere_in_india",
    "relocate_abroad_with_help",
    "remote_work",
}
_LISTS = {
    "work_authorized_countries",
    "accepted_cities",
    "languages",
    "past_employers",
    "relatives_at",
    "applied_before_at",
    "known_people_at",
    "never_apply",
    "skills",
}
_REQUIRED = (_TEXT | _NUMBERS | _BOOLS | _LISTS) - {
    "relocate_anywhere_in_india",
    "relocate_abroad_with_help",
    "remote_work",
    "other_offers",
    "military_service",
    "relevant_years",
    "serving_notice_period",
    "last_working_day",
    "field_of_study",
    "study_start_year",
    "github",
    "portfolio",
    "resume_path",
    "heard_from",
    "demographic",
    "cover_letter",
    "accept_privacy_notice",
    "marketing",
    "languages",
    "past_employers",
    "relatives_at",
    "applied_before_at",
    "known_people_at",
    "never_apply",
    "skills",
}
_REQUIRED.add("skill_years")
_KINDS = {"text", "textarea", "select", "multiselect", "checkbox"}
# Greenhouse's education block; its bare labels ("Start date year") mislead.
_EDUCATION = re.compile(r"(school|degree|discipline|(?:start|end)-(?:month|year))--\d+")
_DEFAULTS = {
    "heard_from": "Company website",
    "demographic": "decline",
    "marketing": False,
}


def _normalise(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    # Skill punctuation must not merge saved answers for C, C++, and C#.
    text = re.sub(r"\bc\+\+", "cplusplus", text)
    text = re.sub(r"\b([cf])#", r"\1sharp", text)
    text = text.translate(
        {ord("₹"): " inr ", ord("$"): " dollar ", ord("€"): " eur ", ord("£"): " gbp "}
    )
    return " ".join(re.sub(r"[\W_]+", " ", text).split())


def _freeze(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze(item) for item in value)
    return value


def _empty(value: Any) -> bool:
    return value is None or value == "" or value == () or value == [] or value == {}


def _valid_template(value: str) -> bool:
    return not re.search(r"[{}]", re.sub(r"\{(?:company|role|skills)\}", "", value))


def _valid_field(key: str, value: Any) -> bool:
    if key in _BOOLS:
        return isinstance(value, bool)
    if key in _NUMBERS:
        if (
            type(value) not in (int, float)
            or value < 0
            or isinstance(value, float)
            and not math.isfinite(value)
        ):
            return False
        years = {"graduation_year", "study_start_year"}
        if key in {"notice_period_days", "office_days"} | years:
            if value != int(value):
                return False
        return (key != "office_days" or value <= 7) and (
            key not in years or 1900 <= value <= date.today().year + 10
        )
    if key in _LISTS:
        return isinstance(value, (list, tuple)) and all(
            isinstance(item, str) and item.strip() for item in value
        )
    if key in {"cover_letters", "written_answers"}:
        return isinstance(value, (list, tuple)) and all(
            isinstance(item, Mapping)
            and item.keys() - ({"title"} if key == "written_answers" else set())
            == {"for", "text"}
            and isinstance(item.get("title", ""), str)
            and (item.get("title", "x").strip() and len(item.get("title", "")) <= 60)
            and isinstance(item["for"], (list, tuple))
            and item["for"]
            and all(isinstance(word, str) and _normalise(word) for word in item["for"])
            and isinstance(item["text"], str)
            and item["text"].strip()
            and (
                _valid_template(item["text"]) if key == "cover_letters"
                else not re.search(r"[{}]", item["text"])
            )
            for item in value
        )
    if key == "skill_years":
        return isinstance(value, Mapping) and all(
            isinstance(skill, str)
            and skill.strip()
            and type(years) in (int, float)
            and (not isinstance(years, float) or math.isfinite(years))
            and years >= 0
            for skill, years in value.items()
        )
    if key not in _TEXT or not isinstance(value, str) or not value.strip():
        return False
    if key == "email":
        return bool(re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value))
    if key == "phone":
        return bool(re.fullmatch(r"\+[1-9][\d ()-]{6,20}", value)) and (
            7 <= sum(char.isdigit() for char in value) <= 15
        )
    if key in {"linkedin", "github", "portfolio"}:
        return bool(re.fullmatch(r"https?://[^\s/]+(?:/[^\s]*)?", value))
    if key in {"current_start", "last_working_day"}:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return False
        try:
            date.fromisoformat(value)
        except ValueError:
            return False
    return key != "cover_letter" or _valid_template(value)


def problems(answers: Answers) -> list[str]:
    issues = []
    for key in sorted(_REQUIRED | answers.values.keys()):
        value = answers.values.get(key)
        if value is not None and value != "" and not _valid_field(key, value):
            issues.append(f"Check {key.replace('_', ' ')}: invalid format or value.")
        elif _empty(value):
            if key in _REQUIRED:
                issues.append(f"Fill in {key.replace('_', ' ')}.")
    return issues


_COUNTRY_BOUND = re.compile(
    r"\b(?:authori[sz]\w*|sponsor\w*|visas?|right to work|"
    r"work (?:permission|permits?|eligib\w*)|"
    r"(?:permi\w*|eligib\w*|allowed|entitled) to work|"
    r"legally (?:\w+ )*work|work legally)\b"
)
_DECLARATION_REASON = (
    "The form requires a declaration about personal or unassisted use."
)
_OLD_BLOCK = re.compile(
    r"\b(no|not|without|never|haven t|hasn t|didn t)\b.*"
    r"\b(ai|artificial intelligence|llms?|large language models?|"
    r"automation|automated|bot|bots|assistance)\b|"
    r"\b(ai|artificial intelligence|llms?|large language models?|"
    r"automation|automated|bot|bots)\b.*"
    r"\b(not|wasn t|weren t|isn t|aren t|prohibited|forbidden|disallowed)\b|"
    r"\b(personally|myself|yourself|on my own|manually|independently)\b.*"
    r"\b(complet|fill|submit)|"
    r"\b(complet\w*|fill\w*|submit\w*)\b.*"
    r"\b(personally|myself|yourself|manually|independently)\b|"
    r"\b(complet\w*|fill\w*|submit\w*)\b.*\bby (?:me|you|the applicant)\b|"
    r"\b(?:solely|entirely) my own (?:work|answers)\b"
)
_AI = (
    r"(?:ai|artificial intelligence|llms?|(?:large )?language models?|generative|"
    r"genai|chatgpt|gpt\w*|claude|gemini|chat ?bots?|co ?pilots?|automation|"
    r"automated|bots?)"
)
_AID = re.compile(
    rf"\b(?:{_AI}|writing (?:assistants?|aids?)|paraphras\w*|live coaching|plagiarism|"
    r"(?:outside|external|third party) (?:help|assistance|tools?|resources?)|help "
    r"from (?:others|someone else|another person)|generated (?:content|text|answers?|"
    r"responses?|writing|motivation)|text generation|language generation|unaided|"
    r"human (?:written|made)|(?:machine|human) writ\w*|"
    r"machine (?:composed|supplied|generated|help)|"
    r"sole author|alone (?:have |has )?(?:wrote|written)|personally (?:write|wrote))\b"
)
_DET = r"(?:this|my|your|the|these|those|our|any|all|every|each|written|such|job)"
_WORK = re.compile(
    rf"\b(?:(?:{_DET}|(?:applicant|candidate) s|original|ai (?:assisted|generated)|"
    r"generated|submitted) (?:job )?applications?(?! of ai\b)|application (?:process|form|text|"
    r"questions?|answers?|responses?|materials?|essay|writing|submission)|(?:these|"
    rf"written) (?:questions?|prompts?)|{_DET} (?:own |original |written )?"
    r"(?:answers?|responses?|form|submissions?)|(?:cover|motivation|application) "
    r"letters?|(?:personal|supporting|motivation) (?:statement|response)|"
    r"statement of (?:purpose|interest)|narratives?|essays?|homework|written tests?|submissions?|or assessments?|take home"
    r"(?: assignments?)?(?! (?:pay|salary|amount|earnings|compensation))|(?:this|my|"
    r"your|the|written|coding|technical|take home|live|online|timed) (?:assessments?|"
    r"assignments?|exercises?|challenges?)|applications (?:written|drafted|prepared|"
    r"completed|created|generated|submitted))\b"
)
_INT = re.compile(r"\b(?:interviews?|interviewed|interviewing)\b")
_REC = re.compile(r"\b(?:record(?:ed|ing|ings)?|transcri(?:be|bed|bing|pts?|ption))\b")
_FAB = re.compile(r"\b(?:fabricat|misrepresent|falsif|invent|deceiv|lie|forge)\w*\b")
_EMP = re.compile(
    r"\b(?:review(?! (?:our|the|this) (?:\w+ ){0,2}policy\b)|screen|assess|evaluat|"
    r"rank|summari[sz]|transcrib|hiring|recruit|decision|selection|opt(?:ing)? out)\w*\b"
)
_NEG = re.compile(
    r"\b(?:no|not|never|without|against|n t|cannot|prohibit\w*|forbid\w*|disallow\w*|"
    r"ban(?:ned)?|reject\w*|disqualif\w*|omit\w*|exclud\w*|"
    r"(?:can|don|won|isn|aren|wasn|weren|mustn|shouldn|couldn|didn|haven|hasn) t)\b"
)
_AUTH = re.compile(r"\b(?:draft|write|written|compose|generated|complete|own)\b")
_SELF_Q = re.compile(
    r"\b(?:how many years|rate your|experience (?:using|with)|have you\b.*\bbefore|"
    r"your (?:overall )?(?:familiarity|experience|proficiency)|"
    r"do you have\b.*\bexperience)\b"
)
_EMP_LIMIT = re.compile(
    rf"\b{_AI} will not be used (?:for|in|to make) (?:evaluation|hiring decisions)"
    r"(?: or (?:for|in|to make) (?:evaluation|hiring decisions))*\b|"
    rf"\bno {_AI} will (?:evaluate|screen|rank|assess|review|make hiring decisions)\b"
)
_NO_AI_WILL = re.compile(rf"no {_AI} will be used(?: for .+)?")
_P = r"(?:my|your|their|the (?:applicant|candidate) s) (?:own(?: original)?|original)"
_OWN = re.compile(rf"\b{_P} (?:words|work|writing|answers?|responses?)\b")
_SOLO = re.compile(
    rf"\b(?:only|solely|entirely|strictly|completely) {_P}\b|\b(?:is|are|be|must be|"
    rf"was|were|use|using) (?:only )?{_P} (?:words|work|writing|answers?|responses?)\b|"
    r"\b(?:written|completed|prepared|authored|filled|submitted|created)\b.*\b"
    r"by (?:me|you|the applicant|myself|yourself) alone\b"
)
# Words for something the applicant prepared: such a ban is about the application.
_MADE = re.compile(
    r"\b(?:cv|resume|portfolio|presentation|documents?|profile|biography|examples|"
    r"attach\w*|statements?|slides?|decks?|handouts?|phrasing|"
    r"questionnaires?|sections?|prompts?|content|text|writing|written|wrote|"
    r"before|pre interview|prepar\w*|produc\w*|complet\w*|submit\w*|"
    r"(?:was|were|have|has|had|did|haven t|didn t) (?:not )?used?)\b"
)
# After an employer or interview sentence, this still points at the application.
_LIMIT = re.compile(
    r"\b(?:not (?:be )?(?:allowed|permitted|accepted|used)|prohibited|forbidden)\b"
)
_SPLIT = re.compile(r"(?<=[.!?])\s+|;\s*|\r?\n+")


def _ai_kind(text: str) -> str | None:
    parts: list[str] = []
    for raw in _SPLIT.split(text):
        if s := _normalise(raw):
            if parts and s.startswith("this includes"):
                parts[-1] += f" {s}"
            else:
                parts.append(s)
    rec = any(_INT.search(s) and _REC.search(s) and not _WORK.search(s) for s in parts)
    rest, asked = [], False
    for s in parts:
        ai, w, i, q = (
            re.search(rf"\b{_AI}\b", s), _WORK.search(s),
            _INT.search(s), _SELF_Q.search(s),
        )
        aid = _AID.search(s) or re.search(r"\b(?:own|unaided)\b", s)
        ask = (
            (i and not (w or q) and (_REC.search(s) or aid))
            or (ai and _FAB.search(s) and not (w or q))
            or (ai and _EMP.search(s) and not (_NEG.search(s) or _AUTH.search(s) or q))
            or (_EMP_LIMIT.search(s) and not w) or (rec and _NO_AI_WILL.fullmatch(s))
        )
        if _OLD_BLOCK.search(s) and _MADE.search(s):
            ask = False
        asked |= bool(ask)
        if not ask:
            rest.append(s)
    j = " ".join(rest)
    if (
        _OLD_BLOCK.search(j)
        or _SOLO.search(j)
        or _WORK.search(j)
        and (_AID.search(j) or _OWN.search(j) or asked and _LIMIT.search(j))
    ):
        return "block"
    return "ask" if asked else None


def employer_bound(question: Question) -> bool:
    """True when an answer applies only to the employer that asked it."""
    return not blocked(question) and _ai_kind(question.label) == "ask"


def _country_bound(question: Question) -> bool:
    return not employer_bound(question) and bool(
        _COUNTRY_BOUND.search(_normalise(question.label))
    )


def question_id(
    question: Question, country: str = "", company: str = "", job_id: str = ""
) -> str:
    identity = [_normalise(question.label), question.kind, question.options]
    if (country or job_id) and _country_bound(question):
        # Without a known country the answer belongs to the asking job alone.
        identity.append(
            _country(country) or _normalise(country) if country else ["job", job_id]
        )
    if company and employer_bound(question):
        norm_company = normalize_company(company)
        if norm_company:
            identity.append(norm_company)
    return hashlib.sha256(
        json.dumps(identity, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _valid_question(question: Question) -> bool:
    return (
        isinstance(question.label, str)
        and bool(_normalise(question.label))
        and isinstance(question.kind, str)
        and question.kind in _KINDS
        and isinstance(question.options, tuple)
        and all(isinstance(option, str) for option in question.options)
        and len(set(question.options)) == len(question.options)
    )


def _valid_value(question: Question, value: Any) -> bool:
    if question.kind == "checkbox":
        return isinstance(value, bool)
    if question.kind == "multiselect":
        return (
            isinstance(value, (list, tuple))
            and bool(value)
            and all(
                isinstance(item, str)
                and bool(item.strip())
                and item in question.options
                for item in value
            )
            and len(set(value)) == len(value)
        )
    return (
        isinstance(value, str)
        and bool(value.strip())
        and (question.kind != "select" or value in question.options)
        and (
            not re.fullmatch(r"(start|end)-year--\d+", question.key)
            or bool(re.fullmatch(r"(19|20)\d\d", value.strip()))
        )
    )


def about(question: Question) -> str:
    """What a form's bare label is about, when the label itself does not say."""
    return "Your education" if _EDUCATION.fullmatch(question.key) else ""


def _read_saved(path: Path) -> dict[str, Any]:
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except OSError, UnicodeError, ValueError:
        raise AnswersError("Saved answers file cannot be read as JSON.") from None
    if not isinstance(saved, dict):
        raise AnswersError("Saved answers must be a JSON object.")
    kept = {}
    for identity, record in saved.items():
        if (
            not isinstance(record, dict)
            or set(record) - {"country", "company", "job_id"}
            != {"label", "kind", "options", "value"}
            or not isinstance(record["options"], list)
            or not isinstance(record.get("country", ""), str)
            or not isinstance(record.get("company", ""), str)
            or not isinstance(record.get("job_id", ""), str)
        ):
            raise AnswersError("Saved answer has an invalid question record.")
        question = Question(
            "", record["label"], record["kind"], False, tuple(record["options"])
        )
        if not _valid_question(question):
            raise AnswersError("Saved answer does not match a valid question.")
        reason = blocked(question)
        if reason == _DECLARATION_REASON:
            continue
        if reason:
            raise AnswersError("Saved answer does not match a valid question.")
        company = record.get("company", "")
        company_bound = employer_bound(question)
        if company_bound and not normalize_company(company):
            continue
        if (
            question_id(
                question, record.get("country", ""), company, record.get("job_id", "")
            ) != identity
            or not _valid_value(question, record["value"])
            or "country" in record
            and (not _country(record["country"]) or not _country_bound(question))
            or "job_id" in record
            and (
                not record["job_id"]
                or "country" in record
                or not _country_bound(question)
            )
            or "company" in record
            and (not normalize_company(company) or not company_bound)
        ):
            raise AnswersError("Saved answer does not match a valid question.")
        kept[identity] = record
    return kept


def load(path: Path, saved_path: Path) -> Answers:
    try:
        values = yaml.load(path.read_text(encoding="utf-8"), Loader=_AnswersLoader)
    except FileNotFoundError:
        raise AnswersError(
            "Answers file is missing; copy docs/answers.example.yaml."
        ) from None
    except OSError, UnicodeError, yaml.YAMLError:
        raise AnswersError("Answers file cannot be read as YAML.") from None
    if not isinstance(values, dict):
        raise AnswersError("Answers file must contain a mapping of plain keys.")
    if values.keys() - (
        _TEXT | _NUMBERS | _BOOLS | _LISTS
        | {"skill_years", "cover_letters", "written_answers"}
    ):
        raise AnswersError("Answers file contains an unknown key.")
    values = {**_DEFAULTS, **values}
    for key, value in values.items():
        if isinstance(value, date) and key in {"current_start", "last_working_day"}:
            values[key] = value.isoformat()
        elif isinstance(value, str):
            values[key] = value.strip()
    answers = Answers(values, {})
    invalid = [issue for issue in problems(answers) if issue.startswith("Check ")]
    if invalid:
        raise AnswersError(" ".join(invalid))
    return Answers(_freeze(values), _freeze(_read_saved(saved_path)))


def blocked(question: Question) -> str | None:
    label = _normalise(question.label)
    if (
        re.search(
            r"\b(aadha+a?r|aadhar|pan (?:card|number|details|id)|"
            r"permanent account number|passport|bank (?:account|details|name|"
            r"information|branch|statement)|iban|swift|routing number|"
            r"account number|date of birth|birth date|"
            r"birthdate|dob|social security|ssn)\b",
            label,
        )
        or label in {"pan", "bank", "your pan", "your bank"}
        or re.search(r"\b(?:upload|provide|enter) (?:your )?pan\b", label)
    ):
        return "The form requests sensitive identity or financial details."
    if re.search(r"\b(password|passphrase)\b", label):
        return "The form requests a password."
    return _DECLARATION_REASON if _ai_kind(question.label) == "block" else None


def remember(
    saved_path: Path,
    question: Question,
    value: str | list[str] | bool,
    country: str = "",
    company: str = "",
    job_id: str = "",
) -> None:
    if (
        not _valid_question(question)
        or blocked(question)
        or not _valid_value(question, value)
    ):
        raise AnswersError("Answer is not valid for this question.")
    country_bound = _country_bound(question)
    if country_bound:
        if country is None or isinstance(country, str):
            country = _country(country or _named_country(question.label) or "")
        if not isinstance(country, str):
            country = ""
        if not country and not job_id:
            raise AnswersError(
                "This job does not say which country it is in, so this work "
                "permission answer cannot be saved."
            )
    company_bound = employer_bound(question)
    norm_company = normalize_company(company) if isinstance(company, str) else ""
    if company_bound and not norm_company:
        raise AnswersError(
            "A known company is required for employer-specific answers."
        )
    saved = _read_saved(saved_path)
    record = {
        "label": question.label,
        "kind": question.kind,
        "options": list(question.options),
        "value": value,
    }
    if country_bound and country:
        record["country"] = _country(country)
    elif country_bound:
        record["job_id"] = job_id
    if company_bound:
        record["company"] = norm_company
    saved[question_id(question, country, company, job_id)] = record
    staging = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=saved_path.parent, delete=False
        ) as file:
            staging = Path(file.name)
            os.fchmod(file.fileno(), 0o600)
            json.dump(saved, file, ensure_ascii=False, indent=2)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        os.replace(staging, saved_path)
    except OSError:
        raise AnswersError("Saved answers could not be written.") from None
    finally:
        if staging is not None:
            staging.unlink(missing_ok=True)


def _letter_template(values: Mapping[str, Any], job: Mapping[str, Any]) -> str | None:
    """The letter for this kind of role: by title, then by description."""
    letters = values.get("cover_letters") or ()

    def hits(letter: Mapping[str, Any], text: str) -> int:
        padded = f" {_normalise(text)} "
        return sum(f" {_normalise(word)} " in padded for word in letter["for"])

    for letter in letters:
        if hits(letter, str(job.get("title") or "")):
            return letter["text"]
    description = str(job.get("description") or "")
    best = max(letters, key=lambda item: hits(item, description), default=None)
    # Words like "cloud" are in most descriptions, so one or two say little.
    if best is not None and hits(best, description) >= 3:
        return best["text"]
    return values.get("cover_letter")


def _relevant_skills(values: Mapping[str, Any], job: dict[str, Any]) -> list[str]:
    asked = set(find_terms(f"{job.get('title') or ''}\n{job.get('description') or ''}"))
    named = dict.fromkeys(
        display_name(term)
        for name in values.get("skills") or ()
        if (term := canonical_term(name)) in asked
    )
    return list(named)[:5]


def cover_letter(answers: Answers, job: dict[str, Any]) -> str | None:
    from .application_packets import clean_title, join_names

    template = _letter_template(answers.values, job)
    if not template or not _valid_template(template):
        return None
    company = str(job.get("company") or "")
    role = clean_title(job.get("title"), company)
    if ("{company}" in template and not company) or ("{role}" in template and not role):
        return None
    skills = _relevant_skills(answers.values, job)
    paragraphs = [
        part for part in template.split("\n\n") if skills or "{skills}" not in part
    ]
    return "\n\n".join(paragraphs).format(
        company=company, role=role, skills=join_names(skills)
    )


_COUNTRIES = {
    "india": ("india", "in"),
    "united states": (
        "united states",
        "united states of america",
        "usa",
        "us",
        "u s",
        "u s a",
    ),
    "united kingdom": ("united kingdom", "uk", "u k", "great britain"),
    "canada": ("canada", "ca"),
    "australia": ("australia", "au"),
    "germany": ("germany", "de"),
    "france": ("france", "fr"),
    "singapore": ("singapore", "sg"),
    "netherlands": ("netherlands", "nl"),
    "ireland": ("ireland", "ie"),
    "new zealand": ("new zealand", "nz"),
    "united arab emirates": ("united arab emirates", "uae", "ae"),
}


def _country(value: str) -> str | None:
    value = _normalise(value)
    return next(
        (name for name, aliases in _COUNTRIES.items() if value in aliases), None
    )


def _named_country(label: str) -> str | None:
    """Return the country when the whole label only asks about working in it."""
    names = {
        alias: country for country, aliases in _COUNTRIES.items()
        for alias in aliases if len(alias) > 2 or alias == "uk"
    }
    place = "(" + "|".join(sorted(names, key=len, reverse=True)) + ")"
    # The whole label must match: any other clause could ask about a second place.
    asked = re.fullmatch(
        r"(?:(?:\w+ ){1,5}(?:currently )?(?:does|do) not (?:currently )?sponsor"
        r"(?: or transfer)? (?:work )?visas )?"
        r"(?:(?:are you|will you be) (?:currently )?(?:legally )?"
        r"(?:authori[sz]ed|eligible|permitted|allowed|entitled) to (?:legally )?work"
        r"(?: legally)?|"
        r"do you (?:currently )?have (?:a |the )?(?:valid |legal )?(?:right to work|"
        r"permission to work|work (?:authori[sz]ation|permit|visa))|"
        r"(?:do|will|would) you (?:now or (?:will you )?in (?:the )?future )?"
        r"(?:require|need) (?:(?:visa|employer|employment|company|immigration) )?"
        r"sponsorship(?: to work)?) "
        rf"(?:in|within) (?:the )?{place}(?: {place})?"
        r"(?: for (?:any employer|our company))?"
        r"(?: without (?:(?:any|company|employer|visa) )?(?:support|sponsorship))?",
        _normalise(label),
    )
    if asked is None or asked[2] and names[asked[2]] != names[asked[1]]:
        return None
    return names[asked[1]]


def _work_country(location: str | None, job: dict[str, Any]) -> str | None:
    if location is None or location in {
        "this country",
        "the country in which this job is located",
        "the country where this job is located",
        "the country where the job is located",
        "the country where this role is based",
        "the country where this role is posted",
        "the country in which the job you are applying for is located",
        "the country in which this role is based",
        "the country you are applying to",
        "the country you are applying to work in",
        "the country that this role is based",
        "the country in which this position is based",
        "the country where this opportunity is located",
    }:
        return _country(job.get("country", ""))
    location = re.sub(r"^the ", "", location)
    country = _country(location)
    if location in {"ca", "in", "de"} and country != _country(job.get("country", "")):
        return None
    return country


INDIAN_STATES = (
    "andhra pradesh|arunachal pradesh|assam|bihar|chhattisgarh|goa|"
    "gujarat|haryana|himachal pradesh|jharkhand|karnataka|kerala|"
    "madhya pradesh|maharashtra|manipur|meghalaya|mizoram|nagaland|"
    "odisha|punjab|rajasthan|sikkim|tamil nadu|telangana|tripura|"
    "uttar pradesh|uttarakhand|west bengal|andaman and nicobar islands|"
    "chandigarh|dadra and nagar haveli and daman and diu|delhi|"
    "jammu and kashmir|ladakh|lakshadweep|puducherry"
)


def _job_city(job: dict[str, Any]) -> str:
    """The one city a job is in; empty when it names none or several."""
    parts = re.split(r"[,;/|()]|\s[-–—]\s|\b(?:or|and)\b", str(job.get("city") or ""))
    cities = {_city(part) for part in parts if _normalise(part)}
    cities = {city for city in cities if _country(city) != "india"}
    named = cities - set(INDIAN_STATES.split("|"))
    cities = named or cities
    return cities.pop() if len(cities) == 1 else ""


def _job_country(job: dict[str, Any]) -> str | None:
    """The one country a job names in its country or place; None when unsure."""
    named = {
        found
        for part in (job.get("country"), *re.split(r"[,;/|()]", str(job.get("city") or "")))
        if part and (found := _country(part))
    }
    return named.pop() if len(named) == 1 else None


def _would_move(city: str, values: Mapping[str, Any], job: dict[str, Any]) -> bool:
    """Whether the owner accepts this city; empty means the job's own place."""
    here = _job_city(job)
    if (city or here) in {_city(item) for item in values.get("accepted_cities") or ()}:
        return True
    country = _job_country(job)
    india = country == "india"
    place = _normalise(str(job.get("city") or ""))
    # A place the job does not name may be in any country.
    if city and city != here and not re.search(rf"\b{re.escape(city)}\b", place):
        if not (india and matcher.is_indian_city(city)):
            return False
    if india:
        return values.get("relocate_anywhere_in_india") is True
    return (
        values.get("relocate_abroad_with_help") is True
        and country is not None
        and matcher.offers_relocation(job.get("description"))
    )


def _city(value: str) -> str:
    value = _normalise(value)
    return {
        "bangalore": "bengaluru",
        "gurgaon": "gurugram",
        "bombay": "mumbai",
        "madras": "chennai",
        "calcutta": "kolkata",
        "new delhi": "delhi",
        "delhi ncr": "ncr",
        "national capital region": "ncr",
    }.get(value, value)


def _without_region(company: str) -> str:
    return re.sub(
        r"(?: (?:apac|emea|india|us|uk|europe|global))+$",
        "",
        normalize_company(company),
    )


def _same_employer(name: str, company: str) -> bool:
    return bool(_without_region(name)) and (
        _without_region(name) == _without_region(company)
    )


def _range(option: str, years: float) -> bool:
    option = option.casefold().strip().replace("–", "-").replace("—", "-")
    option = re.sub(r"\s+years?(?: of experience)?\b", "", option).strip()
    number = r"(\d+(?:\.\d+)?)"
    if re.fullmatch(number, option):
        return float(option) == years
    match = re.fullmatch(number + r"\s*(?:-|to)\s*" + number, option)
    if match:
        return float(match[1]) <= years <= float(match[2])
    match = re.fullmatch(number + r"\s*(?:\+|or more|and above|and over)", option)
    if match:
        return years >= float(match[1])
    match = re.fullmatch(r"(?:less than|under|<)\s*" + number, option)
    if match:
        return years < float(match[1])
    match = re.fullmatch(r"(?:more than|over|>)\s*" + number, option)
    if match:
        return years > float(match[1])
    match = re.fullmatch(number + r"\s*or (?:less|fewer)", option)
    if match:
        return years <= float(match[1])
    return option == "no experience" and years == 0


def _format(question: Question, value: Any, source: str) -> Answer | None:
    if value is None or value == "" or value == ():
        return None
    if question.kind == "checkbox":
        return Answer(value, source) if isinstance(value, bool) else None
    if question.kind in {"text", "textarea"}:
        if isinstance(value, bool):
            value = "Yes" if value else "No"
        elif isinstance(value, (int, float)):
            value = str(int(value)) if value == int(value) else str(value)
        elif isinstance(value, (list, tuple)):
            value = ", ".join(value)
        return Answer(value, source)
    if question.kind not in {"select", "multiselect"}:
        return None
    choices = []
    for item in value if isinstance(value, (list, tuple)) else (value,):
        matches = []
        for option in question.options:
            norm = _normalise(option)
            if not norm:
                continue
            if isinstance(item, bool):
                match = norm in ({"yes", "true"} if item else {"no", "false"})
            elif item == "decline":
                match = norm in {
                    "decline",
                    "prefer not to say",
                    "prefer not to answer",
                    "i don t wish to answer",
                    "decline to self identify",
                    "i do not wish to answer",
                }
            elif type(item) in (int, float):
                if source in {"skill_years", "total_years"}:
                    match = _range(option, item)
                else:
                    number = option.casefold().strip()
                    if source in {"notice_period_days", "office_days"}:
                        number = re.sub(r"\s+days?(?: per week)?$", "", number)
                    match = bool(re.fullmatch(r"\d+(?:\.\d+)?", number)) and (
                        float(number) == item
                    )
            else:
                if source in {"city", "accepted_cities"}:
                    match = _city(option) == _city(item)
                elif source == "degree":
                    match = re.sub(r" degree$", "", norm) == re.sub(
                        r" degree$", "", _normalise(item)
                    )
                else:
                    match = norm == _normalise(item)
            if match:
                matches.append(option)
        if len(matches) != 1:
            return None
        choices.append(matches[0])
    if not choices or (question.kind == "select" and len(choices) != 1):
        return None
    return Answer(
        tuple(choices) if question.kind == "multiselect" else choices[0], source
    )


def _salary(
    question: Question, label: str, values: Mapping[str, Any], job: dict[str, Any]
) -> tuple[Any, str] | None:
    number_only = "only indicate number" in label
    label = re.sub(r"^please (?:share|disclose) (?:your )?", "", label)
    label = label.replace("last drawn current", "current")
    label = re.sub(r" please only indicate number in your answer$", "", label)
    label = label.replace("expected total ctc", "expected ctc")
    label = label.replace("indian rupees", "inr").replace("us dollars", "usd")
    if not re.fullmatch(
        r"(?:(?:current|present|last drawn|expected|desired) (?:annual |yearly )?"
        r"(?:salary|compensation|ctc|lpa)|(?:annual )?salary expectations)"
        r"(?: (?:in|per|a|an|inr|usd|eur|gbp|cad|aud|annual|annually|year|yearly|"
        r"annum|lakhs?|lacs?|lpa))*",
        label,
    ):
        return None
    current = bool(re.search(r"\b(current|present|last drawn)\b", label))
    expected = bool(re.search(r"\b(expected|desired|salary expectations)\b", label))
    if current == expected or (current and values.get("share_current_ctc") is not True):
        return None
    india = _country(job.get("country", "")) == "india"
    bare_salary = (
        india
        and not number_only
        and question.kind in {"text", "textarea"}
        and label in {
            "current salary", "expected salary",
            "current compensation", "expected compensation",
        }
    )
    if bare_salary:
        label += " inr per year"
    if (
        india
        and question.options
        and all(
            re.search(r"\b(lpa|lakhs?|lacs?)\b", _normalise(option))
            or re.search(r"\binr\b", _normalise(option))
            and re.search(r"\b(year|annum|annual|yearly)\b", _normalise(option))
            for option in question.options
        )
    ):
        label += " inr per year"
    currencies = set(re.findall(r"\b(inr|usd|eur|gbp|cad|aud)\b", label))
    india_ctc = india and bool(re.search(r"\b(ctc|lpa)\b", label))
    annual = bool(re.search(r"\b(annual|annually|year|yearly|annum)\b", label))
    if len(currencies) > 1 or not (currencies or india_ctc):
        return None
    currency = next(iter(currencies)) if currencies else "inr"
    if not annual and not (india_ctc and currency == "inr"):
        return None
    if re.search(r"\b(lpa|lakhs?|lacs?)\b", label) and currency != "inr":
        return None
    if re.search(r"\b(month|monthly|hour|hourly|week|weekly|day|daily)\b", label):
        return None
    source = (
        ("current_ctc" if current else "expected_ctc")
        if currency == "inr"
        else "expected_usd"
        if currency == "usd" and expected
        else ""
    )
    if not source or _empty(values.get(source)):
        return None
    value = values[source]
    if re.search(r"\b(lpa|lakhs?|lacs?)\b", label):
        value /= 100000
    if question.kind in {"select", "multiselect"}:
        matches = []
        for option in question.options:
            norm = _normalise(option).replace("rupees", "inr")
            norm = re.sub(r"\bdollars?\b", "usd", norm)
            option_currencies = set(re.findall(r"\b(inr|usd|eur|gbp|cad|aud)\b", norm))
            if re.search(r"(?<![a-z])a\s*\$", option, re.I):
                option_currencies.add("aud")
            if option_currencies - {currency}:
                return None
            option_lpa = re.search(r"\b(lpa|lakhs?|lacs?)\b", norm)
            label_lpa = re.search(r"\b(lpa|lakhs?|lacs?)\b", label)
            if not option_currencies and not option_lpa and not label_lpa:
                numbers = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", option)]
                # shortcut: reject bare sub-thousand bands, until descriptions are read.
                if not currencies or not numbers or any(0 < n < 1000 for n in numbers):
                    return None
            option_value = value
            if option_lpa:
                if currency != "inr":
                    return None
                if not label_lpa:
                    option_value /= 100000
            elif option_currencies and label_lpa:
                option_value = values[source]
            numeric = re.sub(
                (r"\b(?:inr|rupees)\b|" if currency == "inr" else "")
                + (r"\b(?:usd|dollars?)\b|" if currency == "usd" else "")
                + r"\b(?:per|a|an|annual|annually|year|yearly|annum|"
                r"lpa|lakhs?|lacs?)\b",
                "",
                option.casefold().replace("₹", " inr ").replace("$", " usd "),
            ).strip()
            if re.search(r"\b(years?|experience)\b", numeric):
                return None
            if _range(numeric, option_value):
                matches.append(option)
        return (matches[0], source) if len(matches) == 1 else None
    if bare_salary:
        amount = int(value) if value == int(value) else value
        return f"INR {amount} per year", source
    return value, source


_DIRECT = {
    "first name": "legal_first_name",
    "legal first name": "legal_first_name",
    "last name": "legal_last_name",
    "legal last name": "legal_last_name",
    "surname": "legal_last_name",
    "preferred name": "preferred_name",
    "preferred first name": "preferred_name",
    "email": "email",
    "email address": "email",
    "e mail address": "email",
    "phone": "phone",
    "phone number": "phone",
    "mobile number": "phone",
    "country": "country",
    "country of residence": "country",
    "current country": "country",
    "city": "city",
    "current city": "city",
    "location city": "city",
    "current location": "city",
    "current work location": "city",
    "present location": "city",
    "where are you located": "city",
    "where are you currently located": "city",
    "where do you currently reside": "city",
    "place of residence": "city",
    "current residence": "city",
    "location": "city",
    "address": "address_line",
    "address line 1": "address_line",
    "street address": "address_line",
    "state": "state",
    "state province": "state",
    "province": "state",
    "zip code": "postal_code",
    "postal code": "postal_code",
    "zip postal code": "postal_code",
    "pincode": "postal_code",
    "linkedin": "linkedin",
    "linkedin profile": "linkedin",
    "linkedin url": "linkedin",
    "linkedin profile url": "linkedin",
    "linkedin profile link": "linkedin",
    "linkedin profile n a if not available": "linkedin",
    "kindly share your linkedin profile with us": "linkedin",
    "github": "github",
    "github profile": "github",
    "github url": "github",
    "website": "portfolio",
    "personal website": "portfolio",
    "portfolio": "portfolio",
    "portfolio url": "portfolio",
    "current company": "current_company",
    "current employer": "current_company",
    "current employer name": "current_company",
    "the name of your current employer": "current_company",
    "what is the name of your current employer": "current_company",
    "who is your current employer": "current_company",
    "who is your current or most recent employer": "current_company",
    "who is your current or previous employer": "current_company",
    "current or most recent employer": "current_company",
    "most recent employer": "current_company",
    "current title": "current_title",
    "current job title": "current_title",
    "current employment start date": "current_start",
    "when did you start your current role": "current_start",
    "citizenship": "citizenship",
    "nationality": "citizenship",
    "degree": "degree",
    "highest degree": "degree",
    "highest qualification": "degree",
    "highest diploma qualification achieved": "degree",
    "highest educational qualification": "degree",
    "degree qualification": "degree",
    "discipline": "field_of_study",
    "field of study": "field_of_study",
    "major": "field_of_study",
    "college": "college",
    "university": "college",
    "school": "college",
    "school name": "college",
    "college university": "college",
    "graduation year": "graduation_year",
    "year of graduation": "graduation_year",
    "languages": "languages",
    "languages spoken": "languages",
    "last working day": "last_working_day",
    "when is your last working day": "last_working_day",
    "lwd if already serving notice": "last_working_day",
    "cover letter": "cover_letter",
}


def _notice(question: Question, label: str, days: int) -> tuple[Any, str] | None:
    units = re.findall(r"\b(days?|weeks?|months?)\b", label)
    if len(set(unit.rstrip("s") for unit in units)) > 1:
        return None
    unit = units[0].rstrip("s") if units else "day"

    def amount(unit: str) -> int | None:
        if unit == "week":
            return days // 7 if days % 7 == 0 else None
        # Calendar months have no fixed length; require a saved answer instead.
        if unit == "month":
            return 0 if days == 0 else None
        return days

    value = amount(unit)
    if question.kind in {"text", "textarea"}:
        if value is None:
            return None
        return (value if units else f"{days} days"), "notice_period_days"
    matches = []
    for option in question.options:
        if _normalise(option) in {
            "immediate",
            "immediate joiner",
            "immediate start",
            "immediately available",
        }:
            if days == 0:
                matches.append(option)
            continue
        option_units = {
            item.casefold().rstrip("s")
            for item in re.findall(r"(?<![a-z])(days?|weeks?|months?)\b", option, re.I)
        }
        if len(option_units) > 1 or not (option_units or units):
            return None
        value = amount(next(iter(option_units), unit))
        numeric = re.sub(r"\s*(?:days?|weeks?|months?)\b", "", option, flags=re.I)
        numeric = numeric.replace("&", "and")
        if value is not None and _range(numeric, value):
            matches.append(option)
    return (matches[0], "notice_period_days") if len(matches) == 1 else None


def _heard_from(
    question: Question, values: Mapping[str, Any], job: dict[str, Any]
) -> tuple[Any, str] | None:
    saved = values.get("heard_from")
    if saved and _format(question, saved, "heard_from") is not None:
        return saved, "heard_from"
    company = _normalise(job.get("company", ""))
    candidates = []
    for option in question.options:
        norm = _normalise(option)
        if (
            norm
            in {
                "company website",
                "company web site",
                "careers page",
                "career page",
                "careers site",
                "career site",
                "company careers page",
                "company careers site",
            }
            or company
            and norm
            in {
                f"{company} website",
                f"{company} careers page",
                f"{company} careers site",
                f"company website {company} careers",
            }
        ):
            candidates.append(option)
    if len(candidates) == 1:
        return candidates[0], "heard_from"
    other = [
        option
        for option in question.options
        if _normalise(option)
        in {"other no further details required", "other no follow up required"}
    ]
    if not candidates and len(other) == 1:
        return other[0], "heard_from"
    # shortcut: Question lacks follow-up fields; allow Other only with that metadata.
    return None


def _privacy(question: Question, label: str, values: Mapping[str, Any]) -> Any:
    # One bare word: only as a yes/no box, and not with a link to something else.
    bare = _normalise(label) == "privacy" and question.kind not in {"text", "textarea"}
    label = re.sub(r"https?://\S+", "", label)
    label = _normalise(label)
    word = (
        r"(?!(?:and|or|terms|arbitration|background|marketing|agreement|policy)\b)"
        r"[a-z0-9]+"
    )
    name = rf"{word}(?: {word}){{0,5}}"
    if (
        re.fullmatch(
            r"(?:i (?:accept|agree to)|do you (?:accept|agree to|consent to)|"
            r"please (?:review and agree to|review and acknowledge|agree to|"
            r"read and accept)) (?:the |our )?(?:candidate |applicant )?privacy "
            r"(?:notice|policy)(?: for "
            r"(?:this application|hiring applicants at this url))?"
            r"(?: linked below)?",
            label,
        )
        is None
        and re.fullmatch(
            rf"before submitting your application you must agree to {name} s "
            r"candidate privacy notice",
            label,
        )
        is None
        and re.fullmatch(
            r"(?:by selecting i agree i understand that the information i have "
            r"provided as part of this job application will be processed in "
            rf"accordance with {name} s applicant privacy statement|"
            rf"i confirm that i have read the {name} privacy notice for the handling "
            r"of my personal data in the application process|"
            r"candidate notice please read and accept the global personal data "
            r"privacy notice for candidates|"
            rf"please confirm that you have read and agree to {name} s recruitment "
            r"privacy notice and privacy policy|"
            rf"review {name} recruitment privacy policy|"
            rf"i hereby freely give {name} consent to use and process my personal "
            r"data relating to my job application|"
            r"i read and understood the privacy policy)",
            label,
        )
        is None
        and not bare
        and label
        not in {
            "privacy policy",
            "privacy statement",
            "applicant privacy policy",
            "applicant privacy notice",
            "data protection notice",
        }
    ):
        return None
    consent = values.get("accept_privacy_notice")
    if question.kind not in {"select", "multiselect"}:
        return consent
    if _format(question, consent, "accept_privacy_notice") is not None:
        return consent
    if consent is not True:
        return None
    matches = []
    for option in question.options:
        norm = _normalise(option)
        if norm in {
            "i agree",
            "i consent",
            "acknowledge confirm",
            "i acknowledge confirm",
            "i acknowledge receipt of the applicant privacy notice",
            "i confirm",
        } or re.fullmatch(
            r"i acknowledge that i have read and understood the terms of the "
            rf"{name} applicant and candidate privacy policy|"
            rf"{name} recruitment notice",
            norm,
        ):
            matches.append(option)
    return matches[0] if len(matches) == 1 else None


def _rule(
    question: Question, values: Mapping[str, Any], job: dict[str, Any]
) -> tuple[Any, str] | None:
    raw_label = re.sub(r"^\s*\d+\.\s*", "", question.label)
    label = _normalise(raw_label)
    label = re.sub(r" (?:please )?select (?:one|all that apply)$", "", label)
    label = re.sub(
        r"^(?:please (?:provide|enter|share|indicate|fill out)(?: your)?|"
        r"what is your|what s your|what are your|your) ",
        "",
        label,
    )
    consent = re.fullmatch(
        r"i hereby freely give (.+) consent to use and process my personal data "
        r"relating to my job application",
        _normalise(re.sub(r"https?://\S+", "", raw_label)),
    )
    if consent and not _same_employer(consent[1], job.get("company", "")):
        return None
    privacy = _privacy(question, raw_label, values)
    if privacy is not None:
        return privacy, "accept_privacy_notice"
    if label in {"location", "location city"} and question.kind == "text":
        # Greenhouse checks this against a list where a bare city can be ambiguous.
        fields = ("city", "state", "country")
        if all(values.get(key) for key in fields):
            return ", ".join(values[key] for key in fields), "+".join(fields)
        return None
    if year := re.fullmatch(r"(start|end)-year--\d+", question.key):
        source = "study_start_year" if year[1] == "start" else "graduation_year"
        return values.get(source), source
    if label in _DIRECT:
        source = _DIRECT[label]
        return values.get(source), source
    if label in {
        "preferred last name",
        "preferred last name if different from legal last name",
    } and question.kind == "text":
        return values.get("legal_last_name"), "legal_last_name"
    if label in {"full name", "legal name", "full legal name"}:
        if values.get("legal_first_name") and values.get("legal_last_name"):
            return (
                values["legal_first_name"] + " " + values["legal_last_name"],
                "legal_first_name+legal_last_name",
            )
        return None
    if (
        re.fullmatch(
            r"how did you (?:first )?(?:hear|learn) about (?:us|(?:this|the) "
            r"(?:job|position|opportunity|role))"
            r"(?: listed in alphabetical order)?",
            label,
        )
        or job.get("company")
        and re.fullmatch(
            r"how did you (?:first )?hear about "
            + re.escape(_normalise(job["company"])),
            label,
        )
        or label == "source"
    ):
        return _heard_from(question, values, job)
    if label in {
        "are at least 18 years or older",
        "are you 18 years or older",
        "are you at least 18 years of age",
        "are you at least 18 years old",
    }:
        return values.get("over_18"), "over_18"
    if label in {
        "preferred work location",
        "preferred work locations",
        "preferred location",
        "location preference",
    }:
        cities = values.get("accepted_cities")
        if not cities:
            return None
        if question.kind in {"select", "multiselect"}:
            accepted = {_city(city) for city in cities}
            india = _country(job.get("country", "")) == "india"
            choices = [
                option
                for option in question.options
                if _city(option) in accepted
                or india
                and _city(re.sub(r",\s*india$", "", option, flags=re.I)) in accepted
            ]
            if not choices or question.kind == "select" and len(choices) != 1:
                return None
            return (
                choices if question.kind == "multiselect" else choices[0]
            ), "accepted_cities"
        return cities, "accepted_cities"
    if label == "current residence address":
        fields = ("address_line", "city", "state", "postal_code", "country")
        if all(values.get(key) for key in fields):
            return ", ".join(values[key] for key in fields), "+".join(fields)
        return None
    conditional_move = re.fullmatch(
        r"are you (?:based|located) in ([a-z]+(?: [a-z]+){0,2}) "
        r"if not are you willing to relocate to ([a-z]+(?: [a-z]+){0,2})"
        r"(?: for this position)?",
        label,
    )
    if conditional_move:
        city = values.get("city")
        target = conditional_move[1]
        if (
            question.kind not in {"text", "textarea"}
            or not city
            or re.search(r"\b(and|or|not|without|unless)\b", target)
            or _city(target) != _city(conditional_move[2])
        ):
            return None
        if _city(city) == _city(target):
            return f"Currently based in {city}.", "city"
        relocate = values.get("relocate")
        if relocate is True and not _would_move(_city(target), values, job):
            return None
        if relocate is not None:
            willing = "willing" if relocate else "not willing"
            return (
                f"Currently based in {city}; {willing} to relocate "
                f"to {target.title()}.",
                "city+relocate",
            )
        return None
    if re.fullmatch(r"are you (?:currently )?serving (?:your )?notice period", label):
        return values.get("serving_notice_period"), "serving_notice_period"
    if label == (
        "are you currently serving notice period if yes when is your last working day"
    ):
        serving = values.get("serving_notice_period")
        if question.kind not in {"text", "textarea"} or serving is None:
            return None
        if serving is False:
            return False, "serving_notice_period"
        if values.get("last_working_day"):
            return (
                f"Yes; last working day: {values['last_working_day']}",
                "serving_notice_period+last_working_day",
            )
        return None
    if label == (
        "are you serving notice period if so what is your notice period "
        "if not please enter no"
    ):
        serving = values.get("serving_notice_period")
        if question.kind not in {"text", "textarea"} or serving is None:
            return None
        if serving is False:
            return False, "serving_notice_period"
        if values.get("notice_period_days") is not None:
            return (
                f"{values['notice_period_days']} days",
                "serving_notice_period+notice_period_days",
            )
        return None
    relocate = re.fullmatch(
        r"are you willing to relocate to ([a-z]+(?: [a-z]+){0,2})"
        r"(?: as this is a (\d) day a week in office role)?",
        label,
    )
    if relocate and not re.search(r"\b(and|or|no|not|without|unless)\b", relocate[1]):
        if relocate[2] and question.kind not in {"text", "textarea"}:
            return None
        if values.get("relocate") is False:
            return False, "relocate"
        if values.get("relocate") is not True or not _would_move(
            _city(relocate[1]), values, job
        ):
            return None
        if relocate[2] and (
            values.get("office_days") is None
            or int(relocate[2]) > values["office_days"]
        ):
            return None
        return True, "relocate"
    if label == "total years of experience in years months i e 5 years 5 months":
        years = values.get("total_years")
        if years is not None and question.kind in {"text", "textarea"}:
            months = years * 12
            if months == int(months):
                whole, remainder = divmod(int(months), 12)
                return f"{whole} Years & {remainder} Months", "total_years"
        return None
    if label in {
        "are you a u s citizen or national u s lawful permanent resident refugee "
        "as defined under 8 u s c 1157 or asylee as defined under 8 u s c 1158",
        "if no please identify your most recent country of citizenship or "
        "permanent residency if yes select n a",
    }:
        countries = values.get("work_authorized_countries")
        citizenship = _country(values.get("citizenship") or "")
        if (
            not countries
            or any(_country(item) is None for item in countries)
            or "united states" in {_country(item) for item in countries}
            or citizenship in {None, "united states"}
        ):
            return None
        if label.startswith("if no "):
            # Work rights elsewhere can mean a more recent residency there.
            if {_country(item) for item in countries} != {citizenship}:
                return None
            return values["citizenship"], "citizenship"
        return False, "work_authorized_countries+citizenship"
    if re.fullmatch(
        r"in which language s are you fluent (?:written|spoken) other than english",
        label,
    ):
        languages = [
            item for item in values.get("languages") or ()
            if _normalise(item) != "english"
        ]
        # "Hindi (basic)" or "English (UK)" says more than a language name.
        if not languages or any(
            re.search(r"[^\w\s-]|^english\b", item, re.I) for item in languages
        ):
            return None
        if question.kind in {"text", "textarea"}:
            return languages, "languages"
        names = {_normalise(item) for item in languages}
        matches = [
            option for option in question.options if _normalise(option) in names
        ]
        other = [
            option for option in question.options if _normalise(option) == "other"
        ]
        if question.kind == "select":
            choices = matches or other
            return (choices[0], "languages") if len(choices) == 1 else None
        if question.kind == "multiselect":
            if names - {_normalise(item) for item in matches}:
                if len(other) != 1:
                    return None
                matches += other
            return (matches, "languages") if matches else None
        return None
    support = re.fullmatch(
        r"do you now or will you in the future require employer support to obtain "
        r"or maintain the immigration and or work authorization required to work "
        r"in (.+)",
        label,
    )
    if support:
        label = f"do you require sponsorship in {support[1]}"
    group_employer = re.fullmatch(
        r"have you previously been employed by (.+?) or a (.+?) group company",
        label,
    )
    if group_employer:
        if (
            any(
                re.search(r"\b(and|or|not|without|unless)\b", name)
                for name in group_employer.groups()
            )
            or normalize_company(group_employer[1])
            != normalize_company(group_employer[2])
            or not _same_employer(group_employer[1], job.get("company", ""))
        ):
            return None
        label = f"have you previously been employed by {group_employer[1]}"
    known = re.fullmatch(
        r"do you know any current or former employee or consultant of (.+?) "
        r"or any of its affiliates",
        label,
    ) or re.fullmatch(
        r"do you (?:know anyone (?:who works|working|employed) (?:at|by)|"
        r"(?:personally )?know any (?:current(?: or former)? )?employees? "
        r"(?:of|at)) (.+)",
        label,
    )
    if known:
        label = f"do you know anyone working at {known[1]}"
    unsafe = (
        r"\b(unable|cannot|can t|don t|not|never|neither|except|unless|"
        r"without|or|and)\b"
    )
    label = label.replace(
        "employment authorizing status or visa", "employment visa status"
    )
    label = label.replace(
        "company sponsorship for a visa or work authorization", "company sponsorship"
    )
    if re.search(unsafe, label):
        time_phrases = (
            "now or in the future",
            "now or in future",
            "now or will you in future",
            "now or will you in the future",
            "now or will you ever",
            "now or will you at any time in the future",
        )
        if not any(phrase in label for phrase in time_phrases):
            return None
        for phrase in time_phrases:
            label = label.replace(phrase, "")
        if re.search(unsafe, label):
            return None
    label = _normalise(label)
    employer_sponsorship = re.fullmatch(
        r"((?:do you|will you|would you) (?:require|need) (?:visa )?sponsorship) "
        r"for employment at (.+)",
        label,
    )
    if employer_sponsorship:
        company = normalize_company(job.get("company", ""))
        if not company or normalize_company(employer_sponsorship[2]) != company:
            return None
        label = employer_sponsorship[1]
    permission = re.fullmatch(
        r"(?:(?:are you|will you be) (?:currently )?(?:legally )?"
        r"(?:authori[sz]ed|eligible|permitted) to work|"
        r"do you have (?:the )?(?:legal )?right to work)"
        r"(?: (?:in|within) (.+?))?(?: for any employer)?",
        label,
    )
    sponsorship = re.fullmatch(
        r"(?:do you|will you|would you) (?:require|need) "
        r"(?:any )?(?:(?:visa|employer|employment|company|immigration) )?sponsorship"
        r"(?: for (?:(?:an )?employment visa status(?: e g h ?1b visa status)?|"
        r"employment|a work visa|continued work authorization))?"
        r"(?: to work legally for our company)?"
        r"(?: (?:in|to work in|to continue working in|where) (.+))?",
        label,
    )
    if sponsorship is None:
        sponsorship = re.fullmatch(
            r"do you require a visa to legally work in (.+)", label
        )
    work = permission or sponsorship
    if work is not None:
        country = _work_country(work[1], job)
        countries = values.get("work_authorized_countries")
        if (
            not country
            or not countries
            or any(_country(item) is None for item in countries)
        ):
            return None
        permitted = country in {_country(item) for item in countries}
        return (
            not permitted if sponsorship else permitted
        ), "work_authorized_countries"
    if re.search(r"\b(salary|compensation|ctc|lpa)\b", label):
        return _salary(question, label, values, job)
    if re.fullmatch(
        r"(?:how long is your )?(?:current )?(?:official )?notice period"
        r"(?: (?:in )?(?:days?|weeks?|months?))?"
        r"(?: with (?:the current company|your employer))?",
        label,
    ):
        days = values.get("notice_period_days")
        return _notice(question, label, days) if days is not None else None
    if re.fullmatch(
        r"(?:can you shorten your notice period|"
        r"is your notice period negotiable)",
        label,
    ):
        return values.get("shorten_notice"), "shorten_notice"
    if label in {
        "how soon would you be available to start",
        "how soon would you be available to join",
        "how soon can you start with us",
        "how soon you can start with us",
        "how soon can you join",
    }:
        if question.kind not in {"text", "textarea"} or (
            # Someone already serving notice can join sooner than the full period.
            values.get("serving_notice_period") is True
            or values.get("last_working_day")
        ):
            return None
        days = values.get("notice_period_days")
        return _notice(question, label, days) if days is not None else None
    if label in {
        "earliest start date",
        "available start date",
        "preferred start date",
        "desired start date",
        "when can you start",
        "when are you available to start",
    }:
        if values.get("last_working_day"):
            last = date.fromisoformat(values["last_working_day"])
            if last == date.max:
                return None
            start = last + timedelta(days=1)
            if start < date.today():
                return None
            return start.isoformat(), "last_working_day"
        days = values.get("notice_period_days")
        today = date.today()
        if (
            values.get("serving_notice_period") is False
            and days is not None
            and days <= (date.max - today).days
        ):
            return (today + timedelta(days=days)).isoformat(), "notice_period_days"
        return None
    if re.fullmatch(
        r"(?:how many )?(?:total )?years of (?:professional |work )?"
        r"experience(?: (?:do )?you have)?(?: in total| overall)?|"
        r"total (?:work |professional )?experience(?: in years)?",
        label,
    ):
        return values.get("total_years"), "total_years"
    relevant = re.fullmatch(r"(?:total )?relevant experience in (years|months)", label)
    if relevant:
        years = values.get("relevant_years")
        if _empty(years):
            return None
        if relevant[1] == "months":
            months = years * 12
            return (
                (math.floor(months), "relevant_years")
                if math.isfinite(months) else None
            )
        return years, "relevant_years"
    if label in {
        "relevant skill related to the job",
        "relevant skills for this job",
        "relevant skills for this role",
    } and question.kind == "text":
        return _relevant_skills(values, job) or None, "skills"
    skill_match = re.fullmatch(
        r"(?:how many )?years (?:of )?experience (?:do you have )?"
        r"(?:working )?(?:with|in|using) "
        r"(.+?)(?: do you have)?",
        raw_label.strip().rstrip("?* "),
        re.I,
    )
    if skill_match is None:
        skill_match = re.fullmatch(
            r"(?:how many )?years (?:of )?(.+?) experience(?: do you have)?",
            raw_label.strip().rstrip("?* "),
            re.I,
        )
    if skill_match:
        skill = skill_match[1].strip().casefold()
        for name, years in values.get("skill_years", {}).items():
            if (canonical_term(name) or name.casefold()) == (
                canonical_term(skill) or skill
            ):
                return years, "skill_years"
        return None
    if label in {
        "are you willing to relocate",
        "willing to relocate",
        "would you relocate",
        "are you open to relocation",
    }:
        if values.get("relocate") is True and not _would_move("", values, job):
            return None
        return values.get("relocate"), "relocate"
    if label in {
        "do you need relocation assistance",
        "do you require relocation assistance",
        "will you need relocation assistance",
        "will you require relocation assistance",
        "would you need relocation assistance",
        "would you require relocation assistance",
        "will you need relocation assistance to work at this role s specified location",
    }:
        # Help is needed for a move abroad only; in India the owner moves without it.
        if _job_country(job) == "india":
            settled = values.get("relocate_anywhere_in_india") is True
            return (False, "relocate_anywhere_in_india") if settled else None
        if _would_move("", {**values, "accepted_cities": ()}, job):
            return True, "relocate_abroad_with_help"
        return None
    if label in {
        "are you open to remote work",
        "are you open to working remotely",
        "are you willing to work remotely",
        "are you comfortable working remotely",
        "are you comfortable with remote work",
        "are you comfortable working in a remote environment",
        "are you able to work remotely",
        "can you work remotely",
    }:
        return values.get("remote_work"), "remote_work"
    if label in {"preferred cities", "cities you are willing to work in"}:
        return values.get("accepted_cities"), "accepted_cities"
    if label in {
        "how many days per week can you work onsite",
        "how many days a week can you work from the office",
        "office days per week",
        "onsite days per week",
        "hybrid days per week",
        "how many days per week can you work in the office",
    }:
        return values.get("office_days"), "office_days"
    office = re.fullmatch(
        r"are you willing to work (\d) days (?:a|per) week "
        r"(?:onsite|from (?:the|our) office)",
        label,
    )
    required_days = int(office[1]) if office else None
    hybrid = re.fullmatch(
        r"open to hybrid mode of work (\d) days office (\d) days wfh", label
    )
    if hybrid:
        if int(hybrid[1]) + int(hybrid[2]) > 7:
            return None
        required_days = int(hybrid[1])
    if label == "are you open to hybrid work":
        required_days = 5
    if required_days is not None:
        city = _job_city(job)
        if not city or values.get("office_days") is None:
            return None
        if required_days <= values["office_days"] and _would_move(city, values, job):
            return True, "office_days"
        return None
    if label in {
        "have you worked here before",
        "have you previously worked here",
        "have you previously been employed by us",
    }:
        source = "past_employers"
    elif label in {
        "do you have relatives working here",
        "do you have relatives here",
        "do you have any relatives employed by us",
    }:
        source = "relatives_at"
    elif label in {
        "have you applied here before",
        "have you previously applied here",
    }:
        source = "applied_before_at"
    elif label == "do you know anyone who works here":
        source = "known_people_at"
    else:
        source = ""
    prior = re.fullmatch(
        r"have you (?:ever |previously )?(?:worked (?:at|for)|been employed by) "
        r"(.+?)(?: before)?",
        label,
    )
    relatives = re.fullmatch(
        r"do you have (?:any )?(?:first degree blood )?(?:relatives|family members) "
        r"(?:working at|employed by) (.+)",
        label,
    )
    applied = re.fullmatch(
        r"have you (?:ever |previously )?applied "
        r"(?:to work at|to|for a (?:job|position|role) at|with) "
        r"(.+?)(?: before| in the past)?",
        label,
    )
    employer = prior or relatives or applied or known
    if employer is not None and not source:
        if not _same_employer(employer[1], job.get("company", "")):
            return None
        source = (
            "past_employers" if prior else
            "relatives_at" if relatives else
            "applied_before_at" if applied else "known_people_at"
        )
    if source:
        company = job.get("company", "")
        if not company or source not in values or values[source] in (None, ""):
            return None
        names = [*values[source]]
        if source == "known_people_at":
            names.extend(values.get("relatives_at") or ())
            names.extend(values.get("past_employers") or ())
        if source in {"past_employers", "known_people_at"} and values.get(
            "current_company"
        ):
            names.append(values["current_company"])
        same = [item for item in names if _same_employer(item, company)]
        # Two regional companies of one group: only the owner knows what counts.
        for target in (company, employer[1]) if employer else (company,):
            if same and not any(
                normalize_company(item)
                in {normalize_company(target), _without_region(item)}
                or normalize_company(target) == _without_region(target)
                for item in same
            ):
                return None
        if source == "known_people_at" and not same and any(
            values.get(key) in (None, "") for key in ("relatives_at", "past_employers")
        ):
            return None
        if same and relatives and "first degree blood" in label:
            return None
        return bool(same), source
    if re.fullmatch(
        r"have you (?:ever )?served in the (?:military|armed forces)", label
    ):
        return values.get("military_service"), "military_service"
    if re.fullmatch(
        r"(?:do you hold any other offers|do you have any other (?:job )?offers"
        r"(?: in hand)?|are you holding any other offers)",
        label,
    ):
        return values.get("other_offers"), "other_offers"
    if label in {
        "gender",
        "gender identity",
        "race",
        "ethnicity",
        "race ethnicity",
        "veteran status",
        "disability status",
        "sexual orientation",
        "are you a veteran",
        "do you have a disability",
    }:
        return (
            ("decline", "demographic")
            if values.get("demographic") == "decline"
            else None
        )
    if label in {
        "i agree to receive marketing emails",
        "send me marketing emails",
        "i consent to receive marketing communications",
    }:
        return values.get("marketing"), "marketing"
    return None


def answer(question: Question, answers: Answers, job: dict[str, Any]) -> Answer | None:
    if not _valid_question(question) or blocked(question):
        return None
    label = _normalise(question.label)
    if (
        re.search(r"\b(current|present|last)\b", label)
        and re.search(
            r"\b(salary|compensation|ctc|lpa|pay|remuneration|wages?)\b", label
        )
        and answers.values.get("share_current_ctc") is not True
    ):
        return None
    country = _country(job.get("country") or _named_country(question.label) or "")
    company = str(job.get("company") or "")
    company_bound = employer_bound(question)
    if company_bound and not normalize_company(company):
        return None
    job_id = str(job.get("job_id") or "")
    saved = (
        answers.saved.get(question_id(question, country or "", company, job_id))
        if country or job_id or not _country_bound(question)
        else None
    )
    if saved and _valid_value(question, saved["value"]):
        value = saved["value"]
        return Answer(
            tuple(value) if isinstance(value, (list, tuple)) else value, "saved"
        )
    if company_bound:
        return None
    result = _rule(question, answers.values, job)
    if result is None:
        return None
    value, source = result
    if source == "cover_letter":
        value = cover_letter(answers, job)
    return _format(question, value, source)
