"""Local question classification; only fixed rules and saved facts supply values.

A type the model is unsure of is only suggested on the dashboard. `certain` answers
a form by itself, when the model is very sure and the whole sentence is known.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
from dataclasses import replace
from pathlib import Path
from time import monotonic

from .skills import canonical_term, find_terms

_ROOT = Path(__file__).resolve().parent.parent
_PYTHON = _ROOT / "data/question-matcher/venv/bin/python"
_PREDICT = _ROOT / "tools/question_matcher/predict.py"
_MODEL = _ROOT / "data/question-matcher/model"
try:
    _TYPES = json.loads(
        (_ROOT / "tools/question_matcher/types.json").read_text(encoding="utf-8")
    )
except OSError, ValueError:
    _TYPES = {}

_TIMEOUT = 20
# Below this the model is guessing: 5 of 201 suggestions were wrong at 0.6 on test.tsv.
_SURE = 0.6
# Automatic answers require a complete known sentence as well as this confidence.
_CERTAIN = 0.85
_REQUEST = r"(?:please )?(?:provide|enter|add|share|paste|insert|include)"
_PROFILE = r"(?:your )?linked ?in(?: profile)?(?: (?:url|link))?"
_INSTITUTION = r"(?:university|college|school|institute|institution)"
_JOB_PLACE = (
    r"(?: in (?:the country (?:(?:where|in which) (?:this|the) "
    r"(?:job|role|position) is (?:based|located)|"
    r"(?:to|for|in) which you (?:are|re) applying(?: for)?)|"
    r"(?:the )?(?P<country>\w+(?: \w+)*?)"
    r"(?: the country in which this job is (?:based|located))?))?"
)
_EMPLOYER = (
    r"(?:here|(?:for|by|at|with) (?:us|this (?:company|organi[sz]ation)|"
    r"(?P<employer>\w+(?: \w+)*?)))"
)
_PAST_WORK = r"have you (?P<past>ever |previously )?(?:worked|been employed)"
_NEED = (
    r"(?:do you(?: (?:currently|now))?(?: or will you(?: in the future)?)?|"
    r"will you(?: now or in the future)?) (?:require|need)"
)
_SPONSORSHIP = (
    r"(?:(?:visa |employer )?sponsorship(?: for employment visa status)?"
    r"(?: to work)?|employer sponsorship or other immigration related support "
    r"to obtain maintain or extend your legal right to work|"
    r"the company to sponsor petition for or otherwise take immigration related "
    r"action on your behalf in order for you to begin or continue employment"
    r"(?: with the company)?)"
)
_SENTENCES = {
    "linkedin": re.compile(
        rf"(?:{_REQUEST} (?:(?:a )?link to )?|what is )?{_PROFILE}"
        r"(?: or write n a if you don t have one|"
        r" if you don t post your url here we will not be able to review "
        r"your application)?"
    ),
    "work_permission": re.compile(
        r"are you (?:currently )?(?:legally )?authori[sz]ed to work" + _JOB_PLACE
    ),
    "needs_sponsorship": re.compile(rf"{_NEED} {_SPONSORSHIP}{_JOB_PLACE}"),
    "worked_here_before": re.compile(
        rf"{_PAST_WORK} {_EMPLOYER}(?(past)(?: before)?| before)"
    ),
    "relatives_here": re.compile(
        r"do you have (?:any )?(?:relatives|family members) "
        r"(?:(?:who are |are )?(?:currently )?(?:employed|working)|(?:who )?work) "
        + _EMPLOYER
    ),
    "college": re.compile(
        rf"(?:(?:{_REQUEST} )?(?:the )?name of (?:your )?{_INSTITUTION}|"
        rf"(?:your )?{_INSTITUTION}(?: name)?|"
        rf"(?:what|which) (?:is (?:the name of )?your {_INSTITUTION}|"
        rf"{_INSTITUTION} (?:did you attend|is your degree from)))"
    ),
}
# A place named in the question; the rules would answer for the job's country.
_PLACE = re.compile(
    r"\b(?:[Ii]n|[Ww]ithin) (?:the )?([A-Z][\w.]*(?: [A-Z][\w.]*)*"
    r"(?:(?:\s*,\s*(?:(?:and|or)\s+)?|\s*/\s*|\s+(?:and|or|\((?:and|or))\s+)"
    r"(?:the )?[A-Z][\w.]*(?: [A-Z][\w.]*)*)*)|"
    r"\b(U\.?S\.?A?|U\.?K\.?|EU)\b|"
    r"(?i:(?<![A-Za-z0-9])("
    r"india|united states(?: of america)?|united kingdom|great britain|"
    r"canada|australia|germany|france|singapore|netherlands|ireland|"
    r"new zealand|united arab emirates|usa|uk|uae|u\.s\.a?|u\.k\."
    r")(?![A-Za-z0-9]))"
)
# Boolean rules cannot preserve negation or exclusion from the original wording.
_NEGATED = re.compile(
    r"\b(?:not|never|neither|nor|cannot|can t|couldn t|don t|didn t|doesn t|"
    r"won t|wouldn t|isn t|aren t|wasn t|weren t|haven t|hasn t|"
    r"unable|without|lack|lacks|lacking|except|unless)\b|"
    r"\bno (?:longer|experience|relatives?|offers?|work|authori[sz]ation|"
    r"sponsorship|visas?|permits?|need)\b"
)
_BOOL_KINDS = frozenset({
    "work_permission",
    "needs_sponsorship",
    "worked_here_before",
    "relatives_here",
    "knows_someone_here",
    "applied_before",
    "has_skill",
    "other_offers",
    "over_18",
    "relocate",
    "office_days",
})
_CACHE_SIZE = 256
_cache: dict[str, tuple[tuple[str, float], ...]] = {}
_lock = threading.Lock()
_retry_after = 0.0
_logged = False


def installed() -> bool:
    """Inspect installation paths without starting the model."""
    return bool(
        _TYPES and _PYTHON.is_file() and _PREDICT.is_file() and _MODEL.is_dir()
    )


def kinds(labels, sure=_SURE) -> dict[str, tuple[str, ...]]:
    """The likely types of each label; none when the best is below `sure`."""
    return {
        label: tuple(
            kind for kind, _ in candidates if candidates[0][1] >= sure
        )
        for label, candidates in _classify(labels).items()
    }


def _classify(labels):
    """Classify uncached labels in one serialized, isolated child process."""
    global _retry_after, _logged

    labels = list(dict.fromkeys(labels))
    with _lock:
        found = {label: _cache[label] for label in labels if label in _cache}
        missing = [label for label in labels if label not in found]
        if not missing or monotonic() < _retry_after:
            return found
        try:
            if not installed():
                raise FileNotFoundError
            result = subprocess.run(
                [
                    "/usr/bin/nice", "-n", "10", str(_PYTHON), "-I",
                    str(_PREDICT), str(_MODEL),
                ],
                input=json.dumps(missing),
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                env={
                    key: os.environ[key] for key in ("PATH", "HOME", "LANG")
                    if key in os.environ
                },
                cwd=_ROOT,
                timeout=_TIMEOUT,
                check=True,
            )
            predictions = json.loads(result.stdout)
            if not isinstance(predictions, list) or len(predictions) != len(missing):
                raise ValueError
            for candidates in predictions:
                if not isinstance(candidates, list) or len(candidates) > 3:
                    raise ValueError
                for candidate in candidates:
                    if (
                        not isinstance(candidate, list)
                        or len(candidate) != 2
                        or not isinstance(candidate[0], str)
                        or candidate[0] not in _TYPES
                        or type(candidate[1]) not in (int, float)
                        or not 0 <= candidate[1] <= 1
                    ):
                        raise ValueError
            found.update(
                (label, tuple(map(tuple, candidates)))
                for label, candidates in zip(missing, predictions)
            )
            _cache.update(found)
            while len(_cache) > _CACHE_SIZE:
                del _cache[next(iter(_cache))]
        except OSError, ValueError, RecursionError, subprocess.SubprocessError:
            _retry_after = monotonic() + 600
            if not _logged:
                logging.getLogger(__name__).info("Question suggestions unavailable")
                _logged = True
        return found


def suggest(question, types, answers, job, saved):
    """Use only the first predicted type, and validate against the original field."""
    from . import form_answers

    candidates = types.get(question.label, ())
    if not candidates or candidates[0] not in _TYPES:
        return None
    if (
        not form_answers._valid_question(question)
        or form_answers.blocked(question)
        or form_answers.employer_bound(question)
    ):
        return None
    kind = candidates[0]
    normalized = form_answers._normalise(question.label)
    if kind in _BOOL_KINDS and (
        _NEGATED.search(normalized)
        or re.search(r"^(?:which|what|when)\b|\bhow (?:many|much|often|long)\b", normalized)
    ):
        return None
    if kind in {"work_permission", "needs_sponsorship"} and any(
        form_answers._country(next(place for place in match if place))
        != form_answers._country(job.get("country") or "")
        for match in _PLACE.findall(question.label)
    ):
        return None
    if kind in {
        "current_salary",
        "expected_salary",
        "notice_period",
        "total_years",
        "relevant_years",
        "skill_years",
    }:
        if kind in {"current_salary", "expected_salary"} and (
            re.search(
                r"\b(?:usd|dollars?|eur|euros?|gbp|pounds?|cad|aud|sgd|"
                r"nzd|aed|dirhams?|chf|francs?|jpy|yen|cny|rmb|yuan|hkd|"
                r"krw|pln|sek|nok|dkk|zar|brl|mxn|myr|thb|idr|php|sar|"
                r"qar|ils|twd|rub|"
                r"thousands?|millions?|crores?|cr|lpm|"
                r"month|monthly|mo|mos|p m|hour|hourly|per hr|"
                r"week|weekly|wk|wks|day|daily|biweekly|fortnightly)\b",
                normalized,
            )
            or answers.values.get("share_current_ctc") is not True
            and re.search(r"\b(?:current|present|last)\b", normalized)
            and re.search(
                r"\b(?:salary|compensation|ctc|lpa|pay|remuneration|wages?)\b",
                normalized,
            )
        ):
            return None
        if kind == "notice_period" and re.search(r"\b(?:weeks?|wks?|months?|mos?)\b", normalized):
            return None
        if (
            kind in {"total_years", "relevant_years", "skill_years"}
            and re.search(r"\bmonths?\b", normalized)
        ):
            return None
    definition = _TYPES[kind]
    result = None
    if ask := definition["ask"]:
        if kind in {"current_salary", "expected_salary"} and re.search(
            r"\b(?:lakhs?|lacs?|lpa)\b", normalized
        ):
            ask += " in LPA"
        if "{country}" in ask:
            if not job.get("country"):
                return None
            ask = ask.replace("{country}", job["country"])
        if "{skill}" in ask:
            terms = find_terms(question.label)
            if len(terms) != 1:
                return None
            ask = ask.replace("{skill}", terms[0])
        result = form_answers.answer(replace(question, label=ask), answers, job)
    elif kind == "has_skill":
        terms = find_terms(question.label)
        if len(terms) != 1 or not any(
            (canonical_term(name) or name.casefold()) == terms[0] and years > 0
            for name, years in answers.values.get("skill_years", {}).items()
        ):
            return None
        result = form_answers._format(question, True, "skill_years")
    elif kind == "citizenship" and answers.values.get("citizenship"):
        result = form_answers._format(
            question, answers.values["citizenship"], "citizenship"
        )
    elif kind in {"citizenship", "english_level", "languages", "work_hours", "travel"}:
        values = [
            record["value"] for record in saved.values()
            if record["kind"] == question.kind
            and types.get(record["label"], ())[:1] == (kind,)
        ]
        if not values or any(value != values[0] for value in values[1:]):
            return None
        result = form_answers.Answer(values[0], "saved")
    if result is None or not form_answers._valid_value(question, result.value):
        return None
    return {"type": definition["name"], "value": result.value}


def certain(question, answers, job):
    """An answer from saved facts that needs no confirmation, or None."""
    from . import form_answers

    if question.kind == "checkbox" or "<" in question.label or ">" in question.label:
        return None
    kind = kinds([question.label], _CERTAIN).get(question.label, ())[:1]
    if not kind or kind[0] not in _SENTENCES:
        return None
    match = _SENTENCES[kind[0]].fullmatch(form_answers._normalise(question.label))
    if match is None:
        return None
    if country := match.groupdict().get("country"):
        country = form_answers._country(country)
        if not country or country != form_answers._country(job.get("country") or ""):
            return None
    if employer := match.groupdict().get("employer"):
        # Some board titles append this listing suffix to the employer's name.
        company = re.sub(
            r" international jobs$", "",
            form_answers._normalise(job.get("company") or ""),
        )
        if not form_answers._same_employer(employer, company):
            return None
    if kind[0] in {"worked_here_before", "relatives_here"} and not job.get("company"):
        return None
    found = suggest(question, {question.label: kind}, answers, job, {})
    return form_answers.Answer(found["value"], f"model:{kind[0]}") if found else None
