"""Rank scraped jobs against the current resume profile."""

from __future__ import annotations

import re
from typing import Any

import pandas as pd

from . import skills
from .dedupe import normalize_company

_ROLE_WEIGHTS = (
    ("backend", 8),
    ("back end", 8),
    ("back-end", 8),
    ("platform", 6),
    ("golang", 6),
    ("python developer", 6),
    ("python engineer", 6),
    ("software engineer", 5),
    ("software developer", 5),
    ("sde", 5),
    ("software development engineer", 5),
    ("api", 4),
    ("ai engineer", 4),
    ("llm", 4),
    ("full stack", 2),
    ("full-stack", 2),
    # Accepted titles that must earn their score from skills.
    ("site reliability", 0),
    ("sre", 0),
    ("devops", 0),
)

_NUMBER_WORDS = {
    word: number
    for number, word in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve".split()
    )
}
_NUMBER = r"(?:\d{1,2}|" + "|".join(_NUMBER_WORDS) + ")"
_EXPERIENCE_RANGE_PATTERN = re.compile(
    rf"\b({_NUMBER})\s*(?:-|–|—|to)\s*({_NUMBER})\s*\+?\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)
_EXPERIENCE_SINGLE_PATTERN = re.compile(
    rf"\b({_NUMBER})\+?\s*(?:years?|yrs?)['’]?\s+(?:of\s+)?"
    r"(?:[\w+#./&-]+\s+){0,3}?(?:experience|exp)\b",
    re.IGNORECASE,
)
# A stated minimum also counts without the word experience: "at least 6 years in backend".
_EXPERIENCE_MINIMUM_PATTERN = re.compile(
    rf"\b(?:(?:at least|minimum(?: of)?|min\.?|experience\s*:)\s*(?P<a>{_NUMBER})\+?|"
    rf"(?P<b>{_NUMBER})\s*(?:\+|or more|plus))\s*(?:years?|yrs?)\b"
    r"(?!\s+(?:old|of age|ago))",
    re.IGNORECASE,
)
# "Our company has 10 years of experience" describes the employer.
_EMPLOYER_HISTORY_PATTERN = re.compile(
    r"\b(?:we|company|team|firm|founders?|organi[sz]ation)(?:\s+(?:has|have|brings?|with)"
    r"|['’]ve)\b[^.;\n]{0,40}$",
    re.IGNORECASE,
)
_UPPER_LIMIT = re.compile(r"\bup to\s*$", re.IGNORECASE)
_TECHNICAL_STAFF = re.compile(
    r"\b(?i:members? of (?:the )?technical staff)\b|\bMTS\b"
)
_DEFAULT_SENIORITY_TITLE_TERMS = (
    "senior",
    "sr",
    "lead",
    "principal",
    "staff",
    "manager",
    "director",
    "head",
    "vp",
    "vice president",
    "architect",
)

_COUNTRY_ALIASES = {
    "united states": ("united states", "usa", "u.s.", "us"),
    "united kingdom": ("united kingdom", "uk", "u.k."),
    "india": (
        "india", "ind", "bengaluru", "bangalore", "hyderabad", "pune", "mumbai",
        "gurgaon", "gurugram", "noida", "chennai", "delhi", "kolkata", "ahmedabad",
        "kochi", "jaipur", "indore", "coimbatore", "trivandrum",
        "thiruvananthapuram", "chandigarh", "thane", "lucknow", "bhubaneswar",
        "nagpur", "surat", "vadodara", "visakhapatnam", "vizag", "mysuru", "mysore",
        "mangaluru", "mangalore", "nashik", "bhopal", "patna", "mohali", "faridabad",
        "ghaziabad", "madurai", "goa", "dehradun", "guwahati", "raipur", "ranchi",
        "kozhikode", "vijayawada", "rajkot", "secunderabad", "karnataka",
        "maharashtra", "tamil nadu", "telangana", "kerala", "gujarat",
        "uttar pradesh", "haryana", "west bengal", "rajasthan", "andhra pradesh",
        "madhya pradesh", "odisha",
    ),
    "canada": ("canada",),
    "australia": ("australia",),
}
_GLOBAL_REMOTE_TERMS = ("worldwide", "global", "anywhere", "apac", "asia")
_REMOTE_REGION_PATTERN = re.compile(
    r"\b(?:united states|u\.s\.|usa|us|united kingdom|u\.k\.|uk|canada|"
    r"india|europe|eu|americas?|apac|emea|worldwide|global|anywhere)\b",
    re.IGNORECASE,
)
# Help from the employer; "willing to relocate" asks the applicant and offers nothing.
_RELOCATION_PATTERN = re.compile(
    r"\b(?:relocation (?:assistance|support|package|help|bonus|stipend|allowance|"
    r"budget|benefits?|reimbursement)"
    r"|relocation(?: (?!not\b)\w+){0,3} (?:available|provided|offered|covered|paid)"
    r"|(?:offer|provide|cover|support|assist|help)(?:s|ing)?(?: (?:you|with|your|full|"
    r"candidates|employees|and|visa|to)){0,4} relocat(?:e|ion|ing)"
    r"|(?:reimburse|cover|pay)(?:s|ing)?(?: for)? (?:your |the |all )?"
    r"(?:relocation|move\b)"
    r"|visa sponsorship|sponsorship (?:is )?available|sponsor(?:s|ing)? (?:\w+ )?visas?"
    r"|immigration support)\b",
    re.IGNORECASE,
)
_FOREIGN_PLACE = (
    r"(?:the )?(?:united states|u\.?s\.?a?\b|united kingdom|u\.?k\b|canada|australia|"
    r"new zealand|singapore|germany|philippines|ireland|europe|european union|eu\b|"
    r"(?:north|latin|south) america)"
)
_FOREIGN_ADJECTIVE = (
    r"(?:u\.?s\.?|american|uk|british|canadian|eu|european|german|australian|irish)"
)
_FOREIGN_WORK = re.compile(
    r"\b(?:(?:authori[sz]ed|authori[sz]ation|eligible|entitled|permitted|right) to "
    rf"(?:legally )?work in {_FOREIGN_PLACE}|"
    rf"{_FOREIGN_ADJECTIVE} work authori[sz]ation (?:is )?(?:required|needed)|"
    r"(?:need|require|(?:must|need to) (?:already )?(?:have|hold|possess)) "
    rf"(?:an? |valid )*{_FOREIGN_ADJECTIVE} work authori[sz]ation)",
    re.IGNORECASE,
)
_FOREIGN_HOME = re.compile(
    r"\b(?:(?:must|need to|required to) (?:currently )?(?:be (?:physically )?"
    r"(?:based|located|living|residing)|reside|live) in "
    r"(?!an?\b|one\b)(?![^.;\n]{0,40}\btime ?zones?\b)|"
    r"(?:u\.?s\.?|uk|canada|eu)[- ]based (?:candidates|applicants) only)",
    re.IGNORECASE,
)
_FOREIGN_CITIZEN = re.compile(
    r"\bcitizenship (?:is )?required\b|"
    r"\bonly (?:open )?to (?:u\.?s\.?|american|canadian|uk|british|eu) citizens\b|"
    r"\b(?:must|need to) be an? (?:u\.?s\.?|american|canadian|uk|british|eu)\b"
    r"[^.;\n]{0,20}\b(?:citizen|person|national)|"
    r"\bclearance (?:is )?required\b|"
    r"\b(?:must|need to|required to) (?:hold|have|possess|maintain)\b"
    r"[^.;\n]{0,40}\bclearance\b|"
    r"\b(?:active|current)\b[^.;\n]{0,40}\bclearance\b[^.;\n]{0,30}\brequired\b",
    re.IGNORECASE,
)
_OPTIONAL = re.compile(
    r"\b(?:prefer\w*|plus|nice to have|bonus|may (?:also )?(?:be |require)|"
    r"(?:need|required?|have)(?:n['’]t| not)|(?:not|no|n['’]t) (?:need|require)\w*)\b",
    re.I,
)
_SPONSORSHIP = re.compile(r"sponsor|immigration", re.I)

_REFUSAL_BEFORE = re.compile(
    r"(?:\b(?:no|not|cannot|unable|without|never)|n['’]t)\b"
    r"(?:(?!\bbut\b)[^.;\n])*$"
)
_REFUSAL_AFTER = re.compile(
    r"[^.;\n]{0,40}?(?:(?:\b(?:can)?not|n['’]t) (?:\w+ ){0,2}"
    r"(?:available|provided|offered|supported|included|possible)"
    r"|\bunavailable|\b(?:may|might) be|\bonly)\b"
)


def is_job_seeker_post(text: str) -> bool:
    """Recognize candidate introductions in HN hiring comments and stored titles."""
    intro = text[:180].lower().strip()
    return bool(
        re.match(r"seeking\s+work\b", intro)
        or (
            re.match(r"(?:hi[,!. ]+)?(?:i['’]m|i am|my name is)\b", intro)
            and not re.search(r"\bhiring\b", intro)
        )
        or (
            re.match(r"location\s*:", intro)
            and re.search(r"\b(?:willing to relocate|technologies)\s*:", intro)
        )
    )


def hn_remote_status(title: str, description: str) -> tuple[bool, str | None]:
    """Read HN work mode from the headline before falling back to body text."""
    mode = re.compile(
        r"\b(?:(?:no|not)\s+remote|remote\s*:\s*no|on[ -]?site|hybrid|remote)\b",
        re.I,
    )
    headline_mode = mode.search(title)
    text = title if headline_mode else description
    match = headline_mode or mode.search(text)
    if not match or match.group().lower() != "remote":
        return False, None
    regions = (
        # Case matters: "contact us" and "you can" are not places.
        (r"united states|u\.s\.|usa|(?-i:US)", "United States"),
        (r"united kingdom|u\.k\.|uk", "United Kingdom"),
        (r"canada|(?-i:CAN)", "Canada"),
        (r"india", "India"),
        (r"europe|eu|eea|switzerland", "Europe"),
        (r"americas?", "Americas"),
        (r"worldwide|global|anywhere", "Worldwide"),
        (r"apac|asia", "APAC"),
        (r"emea", "EMEA"),
        (r"germany", "Germany"),
        (r"australia", "Australia"),
    )
    for scope in (text, description if headline_mode else ""):
        for segment in re.split(r"[|\n]", scope):
            if not re.search(
                r"\bremote\b|\bmust be (?:based|located) in\b|\bonly\b", segment, re.I
            ):
                continue
            places = [
                label
                for pattern, label in regions
                if re.search(rf"(?<!\w)(?:{pattern})(?!\w)", segment, re.I)
            ]
            if places:
                return True, ", ".join(places)
            if not re.search(r"\bremote\b", segment, re.I):
                continue
            parenthetical = re.search(r"\bremote\s*\(([^)]+)\)", segment, re.I)
            if parenthetical and not re.fullmatch(
                r"(?:full[ -]?time|part[ -]?time|contract|permanent)",
                parenthetical.group(1).strip(), re.I,
            ):
                return True, parenthetical.group(1).strip()
    return True, None


def _primary_languages(profile: dict[str, Any]) -> list[str]:
    languages = profile.get("primary_languages")
    if languages is None:
        known = {str(skill).strip().lower() for skill in profile.get("skills", [])}
        languages = [term for term in ("python", "go") if term in known]
    return list(languages)


def _named_role(title: str, profile: dict[str, Any]) -> str | None:
    def normalize(value: str) -> str:
        return re.sub(r"\bdeveloper\b", "engineer", value.lower()).replace(
            "full-stack", "full stack"
        )

    return next(
        (role for role in profile.get("named_roles", [])
         if _title_has_term(normalize(title), normalize(role))),
        None,
    )


def _original_text(row: pd.Series, fields: tuple[str, ...]) -> str:
    values = [row.get(field) for field in fields]
    return " ".join(str(value) for value in values if pd.notna(value))


def _text(row: pd.Series, fields: tuple[str, ...]) -> str:
    return _original_text(row, fields).lower()


def _has_term(text: str, term: str) -> bool:
    """Match one term against ORIGINAL-case text.

    Taxonomy terms and their aliases use the shared skill pattern, so everyday
    words ("go-live", "go above and beyond") never count as technologies.
    Other terms match case-insensitively on word boundaries.
    """
    normalized = str(term).strip().lower()
    if not normalized:
        return False
    canonical = skills.canonical_term(normalized)
    if canonical is not None:
        return skills.term_pattern(canonical).search(text) is not None
    return (
        re.search(rf"(?<!\w){re.escape(normalized)}(?!\w)", text, re.IGNORECASE)
        is not None
    )


def _title_has_term(title: str, term: str) -> bool:
    """Match a title term without treating it as an arbitrary substring."""
    normalized_term = str(term).strip().lower()
    if not normalized_term:
        return False
    return bool(
        re.search(
            rf"(?<!\w){re.escape(normalized_term)}(?!\w)",
            title.lower(),
        )
    )


def role_title(title: str) -> str:
    """Read "Member of Technical Staff" as the engineer title it is, not as staff level."""
    return _TECHNICAL_STAFF.sub("software engineer", title)


# Indeed writes Indian places as "KA, IN".
_INDEED_INDIA = re.compile(
    r"(?:^|, )(?:an|ap|ar|as|br|cg|ch|ct|dd|dl|dn|ga|gj|hp|hr|jh|jk|ka|kl|la|ld|mh|ml|"
    r"mn|mp|mz|nl|od|or|pb|py|rj|sk|tg|tn|tr|ts|uk|up|ut|wb), in$"
)


def _years(value: str, before: str) -> int:
    number = int(value) if value.isdigit() else _NUMBER_WORDS[value.lower()]
    # "More than 5 years" asks for a sixth.
    return number + bool(re.search(r"(?<!\bno )\bmore than\s*$", before, re.IGNORECASE))


def _required_years(text: str) -> int | None:
    """Return the highest minimum: "4-7 years" asks for 4, like "4+ years"."""
    ranges = list(_EXPERIENCE_RANGE_PATTERN.finditer(text))
    requirements = [_years(match.group(1), "") for match in ranges]
    range_tails = {match.start(2) for match in ranges}
    requirements.extend(
        _years(match.group(1), text[: match.start()][-20:])
        for match in _EXPERIENCE_SINGLE_PATTERN.finditer(text)
        if match.start() not in range_tails
        and not _UPPER_LIMIT.search(text[: match.start()][-20:])
        and not _EMPLOYER_HISTORY_PATTERN.search(text[: match.start()][-80:])
    )
    requirements.extend(
        _years(match["a"] or match["b"], text[: match.start()][-20:])
        for match in _EXPERIENCE_MINIMUM_PATTERN.finditer(text)
        if match.start("b") not in range_tails
        and not _UPPER_LIMIT.search(text[: match.start()][-20:])
        and not _EMPLOYER_HISTORY_PATTERN.search(text[: match.start()][-80:])
        and not re.search(r"\b(?:for|over|past|last)\s*(?:the )?$", text[: match.start()])
    )
    # "Building on 30 years of experience" is the employer's age, not a requirement.
    requirements = [years for years in requirements if years <= 20]
    return max(requirements) if requirements else None


def _country_matches(text: str, countries: list[str]) -> bool:
    """Whether a raw country or JobSpy location mentions an allowed country."""
    normalized = text.lower()
    for country in {value.strip().lower() for value in countries}:
        if country == "india" and _INDEED_INDIA.search(normalized.strip()):
            return True
        for alias in _COUNTRY_ALIASES.get(country, (country,)):
            if re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", normalized):
                return True
    return False


def _offers(text: str) -> list[str]:
    return [
        match[0]
        for match in _RELOCATION_PATTERN.finditer(text)
        if not _REFUSAL_BEFORE.search(text[: match.start()][-80:])
        and not _REFUSAL_AFTER.match(text[match.end() :])
    ]


def _relocation_signal(row: pd.Series) -> bool:
    return bool(_offers(_text(row, ("title", "description", "location"))))


def offers_relocation(description: Any) -> bool:
    return bool(_offers(str(description or "").lower()))


def is_indian_city(place: str) -> bool:
    return place in _COUNTRY_ALIASES["india"]


def _foreign_status(row: pd.Series, allowed_countries: list[str]) -> str | None:
    """The foreign residence, work right, or clearance the text demands, if any."""
    offers = _offers(_text(row, ("title", "description", "location")))
    sponsored = any(_SPONSORSHIP.search(offer) for offer in offers)
    text = _original_text(row, ("description",))
    for sentence in re.split(r"(?<=[a-z)][.!?])\s+|[\n;,]+", text):
        if _OPTIONAL.search(sentence) or _country_matches(sentence, allowed_countries):
            continue
        if _FOREIGN_CITIZEN.search(sentence):
            return "needs foreign citizenship or clearance"
        # A paid move gives a home there, but only sponsorship gives the right to work.
        if (
            not sponsored
            and _FOREIGN_WORK.search(sentence)
            or not offers
            and _FOREIGN_HOME.search(sentence)
        ):
            return "needs the right to live or work abroad"
    return None


def _place_label(row: pd.Series) -> str:
    """Return the best human-readable place label (NaN is not a place)."""
    for field in ("country", "location"):
        value = row.get(field)
        if pd.notna(value) and str(value).strip():
            return str(value)
    return ""


def _country_eligibility(
    row: pd.Series,
    allowed_countries: list[str],
    *,
    allow_global_remote: bool,
    allow_relocation: bool,
) -> tuple[bool, str]:
    hn = _text(row, ("site",)) == "hn_whos_hiring"
    is_remote = row.get("is_remote")
    location_text = _text(row, ("location",))
    remote = pd.notna(is_remote) and bool(is_remote)
    hn_restriction = None
    if hn:
        remote, hn_restriction = hn_remote_status(
            _original_text(row, ("title",)), _original_text(row, ("description",))
        )
    if not hn and not remote and allow_global_remote:
        remote = bool(re.search(r"\b(remote|distributed|work from home)\b", location_text))
    country_text = _text(row, ("country", "location"))
    place = _place_label(row)
    allowed = {value.strip().lower() for value in allowed_countries}
    if allowed and not _country_matches(country_text, allowed_countries):
        if status := _foreign_status(row, allowed_countries):
            return False, status
    if remote:
        restriction = hn_restriction if hn else row.get("remote_restriction")
        location_label = _original_text(row, ("location",)).strip()
        if (
            (pd.isna(restriction) or not str(restriction).strip())
            and _REMOTE_REGION_PATTERN.search(location_text)
        ):
            restriction = location_label or location_text
        site = str(row.get("site") or "").strip().lower()
        # LinkedIn's location is where the employer hires, even for remote jobs.
        if (
            (pd.isna(restriction) or not str(restriction).strip())
            and location_text not in {"", "remote"}
            and site == "linkedin"
        ):
            restriction = location_label or location_text
        if pd.notna(restriction) and str(restriction).strip():
            restriction_text = str(restriction).strip()
            normalized_restriction = restriction_text.lower()
            eligible = (
                not allowed
                or _country_matches(normalized_restriction, allowed_countries)
                or (
                    allow_global_remote
                    and any(term in normalized_restriction for term in _GLOBAL_REMOTE_TERMS)
                )
            )
            return eligible, f"remote restriction: {restriction_text}"
        return True, "remote"
    if hn:
        if not allowed or _country_matches(
            _text(row, ("title", "description")), allowed_countries
        ):
            return True, place or "allowed place in post"
        if allow_relocation and _relocation_signal(row):
            return True, f"relocation offered: {place}"
        return False, place or "country not listed"
    if not country_text:
        return True, "country not listed"

    if not allowed or _country_matches(country_text, allowed_countries):
        return True, place
    if allow_relocation and _relocation_signal(row):
        return True, f"relocation offered: {place}"
    return False, place


def _exclusion_reason(
    row: pd.Series,
    excluded_title_terms: list[str],
    excluded_seniority_title_terms: list[str],
    maximum_required_years: int,
    country_eligible: bool,
    company_blacklist: list[str],
    company_allowlist: list[str],
    minimum_salary: float,
    other_stack_title_terms: list[str],
    profile: dict[str, Any],
) -> str | None:
    title_original = role_title(_original_text(row, ("title",)))
    title = title_original.lower()
    if (
        _text(row, ("site",)) == "hn_whos_hiring"
        and is_job_seeker_post(title_original)
    ):
        return "job seeker post"
    for term in excluded_seniority_title_terms:
        if _title_has_term(title, term):
            return f"seniority title: {term}"
    for term in excluded_title_terms:
        if _title_has_term(title, term):
            return f"excluded title: {term}"

    primary = _primary_languages(profile)
    for term in other_stack_title_terms:
        if not _title_has_term(title, term):
            continue
        if (skills.canonical_term(term) or term.lower()) in primary or any(
            _has_term(title_original, language) for language in primary
        ):
            continue
        return f"other stack: {term}"

    target = _named_role(title_original, profile) or any(
        _has_term(title_original, role) for role, _ in _ROLE_WEIGHTS
    ) or any(
        _has_term(title_original, skill) for skill in profile.get("skills", [])
    )
    if not target:
        return "off-target title"

    details = _text(
        row,
        (
            "title",
            "description",
            "experience",
            "experience_level",
            "min_experience",
            "max_experience",
            "required_experience",
        ),
    )
    required_years = _required_years(details)
    if required_years is not None and required_years > maximum_required_years:
        return f"requires {required_years} years"

    if not country_eligible:
        reason = str(row.get("country_eligibility") or "")
        place = reason if reason.startswith("needs ") else _place_label(row)
        return f"country not allowed: {place}"

    company = normalize_company(row.get("company"))
    blacklist = {normalize_company(value) for value in company_blacklist}
    allowlist = {normalize_company(value) for value in company_allowlist}
    if company and company in blacklist:
        return "company blacklisted"
    if allowlist and company not in allowlist:
        return "company not allowlisted"

    if minimum_salary > 0:
        maximum_salary = row.get("max_amount")
        if pd.notna(maximum_salary) and float(maximum_salary) < minimum_salary:
            return f"salary below minimum: {maximum_salary}"
    return None


def _score(
    row: pd.Series,
    profile: dict[str, Any],
    seniority_penalty_terms: list[str],
    feedback: dict[str, Any] | None = None,
    years_of_experience: int = 0,
) -> tuple[int, list[str]]:
    title = role_title(_original_text(row, ("title",)))
    details = _original_text(row, ("title", "description"))
    score = 0
    reasons: list[str] = []

    named_role = _named_role(title, profile)
    if named_role:
        score += 8
        reasons.append(named_role)
    else:
        role, weight = next(
            ((role, weight) for role, weight in _ROLE_WEIGHTS if _has_term(title, role)),
            ("", 0),
        )
        # "Python/Django Developer" is as good a title as "Python Developer".
        if weight < 6 and re.search(r"\b(?:engineer|developer|programmer)s?\b", title, re.I):
            language = next(
                (term for term in _primary_languages(profile) if _has_term(title, term)), ""
            )
            if language:
                role, weight = f"{language} developer", 6
        if role:
            score += weight
            reasons.append(role)

    for term in seniority_penalty_terms:
        if _title_has_term(title, term):
            score -= 2
            reasons.append(f"{term} stretch")
            break
    required_years = row.get("required_experience")
    if years_of_experience and pd.notna(required_years) and (
        required_years > years_of_experience
    ):
        reasons.append(f"{int(required_years)}+ years stretch")

    matched_skills = [
        skill for skill in profile.get("skills", []) if _has_term(details, skill)
    ]
    title_skills = [skill for skill in matched_skills if _has_term(title, skill)]
    score += min(len(matched_skills), 5)
    score += min(len(title_skills) * 2, 4)
    reasons.extend(title_skills[:2] or matched_skills[:2])

    is_remote = row.get("is_remote")
    if pd.notna(is_remote) and bool(is_remote):
        score += 1
        reasons.append("remote")

    feedback = feedback or {}
    preferred_skills = [
        str(skill).lower() for skill in feedback.get("preferred_skills", [])
    ]
    feedback_matches = [
        skill for skill in preferred_skills if _has_term(details, skill)
    ]
    if feedback_matches:
        bonus = min(len(feedback_matches), 3)
        score += bonus
        reasons.append(f"feedback +{bonus}")

    company = normalize_company(row.get("company"))
    penalized_companies = {
        normalize_company(value)
        for value in feedback.get("penalized_companies", [])
    }
    if company and company in penalized_companies:
        score -= 3
        reasons.append("feedback -3")
    return score, reasons


def evaluate_jobs(
    df: pd.DataFrame,
    profile: dict[str, Any],
    minimum_score: int,
    excluded_title_terms: list[str] | None = None,
    seniority_penalty_terms: list[str] | None = None,
    maximum_required_years: int = 5,
    allowed_countries: list[str] | None = None,
    feedback: dict[str, Any] | None = None,
    company_blacklist: list[str] | None = None,
    company_allowlist: list[str] | None = None,
    minimum_salary: float = 0,
    excluded_seniority_title_terms: list[str] | None = None,
    allow_global_remote: bool = False,
    allow_relocation: bool = False,
    other_stack_title_terms: list[str] | None = None,
    years_of_experience: int = 0,
) -> pd.DataFrame:
    """Explain every scraped row and flag jobs that pass deterministic matching."""
    if df.empty:
        empty = df.copy()
        for column in (
            "required_experience",
            "country_eligible",
            "country_eligibility",
            "exclusion_reason",
            "match_score",
            "match_reasons",
            "matched",
        ):
            empty[column] = pd.Series(dtype="object")
        return empty

    excluded_title_terms = excluded_title_terms or []
    seniority_penalty_terms = seniority_penalty_terms or []
    allowed_countries = allowed_countries or []
    company_blacklist = company_blacklist or []
    company_allowlist = company_allowlist or []
    other_stack_title_terms = other_stack_title_terms or []
    if excluded_seniority_title_terms is None:
        excluded_seniority_title_terms = list(_DEFAULT_SENIORITY_TITLE_TERMS)

    ranked = df.copy()
    if "site" in ranked.columns and ranked["site"].eq("hn_whos_hiring").any():
        ranked["is_remote"] = [
            hn_remote_status(
                _original_text(row, ("title",)),
                _original_text(row, ("description",)),
            )[0] if row.get("site") == "hn_whos_hiring" else row.get("is_remote")
            for _, row in ranked.iterrows()
        ]
    requirements = [
        _required_years(
            _text(
                row,
                (
                    "title",
                    "description",
                    "experience",
                    "experience_level",
                    "min_experience",
                    "max_experience",
                    "required_experience",
                ),
            )
        )
        for _, row in ranked.iterrows()
    ]
    eligibility = [
        _country_eligibility(
            row,
            allowed_countries,
            allow_global_remote=allow_global_remote,
            allow_relocation=allow_relocation,
        )
        for _, row in ranked.iterrows()
    ]
    ranked["required_experience"] = requirements
    ranked["country_eligible"] = [eligible for eligible, _ in eligibility]
    ranked["country_eligibility"] = [reason for _, reason in eligibility]
    exclusion_reasons = [
        _exclusion_reason(
            row,
            excluded_title_terms,
            excluded_seniority_title_terms,
            maximum_required_years,
            bool(ranked.iloc[position]["country_eligible"]),
            company_blacklist,
            company_allowlist,
            minimum_salary,
            other_stack_title_terms,
            profile,
        )
        for position, (_, row) in enumerate(ranked.iterrows())
    ]
    ranked["exclusion_reason"] = exclusion_reasons
    scores_and_reasons = [
        _score(row, profile, seniority_penalty_terms, feedback, years_of_experience)
        for _, row in ranked.iterrows()
    ]
    ranked["match_score"] = [score for score, _ in scores_and_reasons]
    ranked["match_reasons"] = [", ".join(reasons) for _, reasons in scores_and_reasons]
    ranked["matched"] = ranked["exclusion_reason"].isna() & (
        ranked["match_score"] >= minimum_score
    )
    return ranked.reset_index(drop=True)


def select_matches(df: pd.DataFrame, minimum_score: int) -> pd.DataFrame:
    """Select and rank jobs after deterministic or optional semantic scoring."""
    if df.empty:
        return df.copy()
    selected = df[
        df["exclusion_reason"].isna() & (df["match_score"] >= minimum_score)
    ].copy()
    selected["matched"] = True
    sort_columns = (
        ["opportunity_score", "match_score"]
        if "opportunity_score" in selected.columns
        else ["match_score"]
    )
    return selected.sort_values(
        sort_columns, ascending=False, kind="stable"
    ).reset_index(drop=True)


def filter_and_rank(
    df: pd.DataFrame,
    profile: dict[str, Any],
    minimum_score: int,
    excluded_title_terms: list[str] | None = None,
    seniority_penalty_terms: list[str] | None = None,
    maximum_required_years: int = 5,
    allowed_countries: list[str] | None = None,
    feedback: dict[str, Any] | None = None,
    company_blacklist: list[str] | None = None,
    company_allowlist: list[str] | None = None,
    minimum_salary: float = 0,
    excluded_seniority_title_terms: list[str] | None = None,
    allow_global_remote: bool = False,
    allow_relocation: bool = False,
    other_stack_title_terms: list[str] | None = None,
    years_of_experience: int = 0,
) -> pd.DataFrame:
    """Keep resume-matched jobs, ordered from strongest to weakest fit."""
    evaluated = evaluate_jobs(
        df,
        profile,
        minimum_score,
        excluded_title_terms,
        seniority_penalty_terms,
        maximum_required_years,
        allowed_countries,
        feedback,
        company_blacklist,
        company_allowlist,
        minimum_salary,
        excluded_seniority_title_terms,
        allow_global_remote,
        allow_relocation,
        other_stack_title_terms,
        years_of_experience,
    )
    return select_matches(evaluated, minimum_score)
