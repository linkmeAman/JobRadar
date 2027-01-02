"""Offline answer rules; all applicant details are invented."""

import json
from dataclasses import FrozenInstanceError
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
import yaml

from job_radar import form_answers as forms

JOB = {
    "company": "Example Labs",
    "title": "Backend Engineer",
    "country": "India",
    "city": "Pune",
    "site": "greenhouse",
}
WORK_PERMISSION = (
    "Example Labs currently does not sponsor or transfer visas. Are you legally "
    "authorized to work in the United States without company support?"
)


@pytest.fixture
def details():
    return {
        "legal_first_name": "Asha",
        "legal_last_name": "Example",
        "preferred_name": "Asha",
        "email": "asha@example.com",
        "phone": "+919000000000",
        "address_line": "1 Example Lane",
        "city": "Pune",
        "state": "Maharashtra",
        "postal_code": "012345",
        "country": "India",
        "linkedin": "https://linkedin.example/asha",
        "current_company": "Example Co",
        "current_title": "Software Engineer",
        "current_start": "2021-01-02",
        "total_years": 4,
        "notice_period_days": 30,
        "shorten_notice": False,
        "current_ctc": 1200000,
        "share_current_ctc": True,
        "expected_ctc": 2400000,
        "expected_usd": 80000,
        "citizenship": "India",
        "work_authorized_countries": ["India", "Canada"],
        "accepted_cities": ["Pune", "Bengaluru"],
        "relocate": True,
        "over_18": True,
        "office_days": 3,
        "degree": "BSc",
        "college": "Example College",
        "graduation_year": 2021,
        "skill_years": {"Python": 3, "Rust": 0, "C++": 1.5},
        "github": "https://github.example/asha",
        "portfolio": "https://portfolio.example/asha",
        "languages": ["English"],
        "past_employers": [],
        "relatives_at": ["Example Labs"],
        "applied_before_at": [],
        "known_people_at": [],
        "accept_privacy_notice": True,
    }


@pytest.fixture
def paths(tmp_path):
    return tmp_path / "answers.yaml", tmp_path / "saved.json"


def write_answers(paths, details):
    path, saved = paths
    path.write_text(yaml.safe_dump(details), encoding="utf-8")
    return forms.load(path, saved)


@pytest.fixture
def answers(paths, details):
    return write_answers(paths, details)


# label, kind, exact form options, expected value (None means leave unknown).
CASES = [
    ("First Name *", "text", (), "Asha"),
    ("Legal first name", "text", (), "Asha"),
    ("Please enter your last name", "text", (), "Example"),
    ("Legal last name", "text", (), "Example"),
    ("Surname", "text", (), "Example"),
    ("Preferred name", "text", (), "Asha"),
    ("Preferred first name", "text", (), "Asha"),
    ("Full legal name", "text", (), "Asha Example"),
    ("Email address", "text", (), "asha@example.com"),
    ("Phone number", "text", (), "+919000000000"),
    ("Mobile number", "text", (), "+919000000000"),
    ("Country of residence", "select", ("Canada", "India"), "India"),
    ("Country", "text", (), "India"),
    ("Location (City)", "text", (), "Pune, Maharashtra, India"),
    ("Current location", "text", (), "Pune"),
    ("Street address", "text", (), "1 Example Lane"),
    ("Address line 1", "text", (), "1 Example Lane"),
    ("State / Province", "text", (), "Maharashtra"),
    ("Zip / Postal Code", "text", (), "012345"),
    ("Pincode", "text", (), "012345"),
    ("LinkedIn Profile URL", "text", (), "https://linkedin.example/asha"),
    ("GitHub", "text", (), "https://github.example/asha"),
    ("Personal website", "text", (), "https://portfolio.example/asha"),
    (
        "How did you hear about this job?",
        "select",
        ("LinkedIn", "Company Website", "Referral"),
        "Company Website",
    ),
    ("How did you hear about this role?", "text", (), "Company website"),
    ("Current company", "text", (), "Example Co"),
    ("Current job title", "text", (), "Software Engineer"),
    ("Current employment start date", "text", (), "2021-01-02"),
    ("Are you legally authorized to work in India?", "select", ("Yes", "No"), "Yes"),
    ("Are you authorised to work in Canada?", "checkbox", (), True),
    ("Do you have the right to work in the United States?", "text", (), "No"),
    (
        "Are you eligible to work in the country in which this job is located?",
        "select",
        ("Yes", "No"),
        "Yes",
    ),
    (
        "Will you now or in the future require sponsorship for employment visa status?",
        "select",
        ("Yes", "No"),
        "No",
    ),
    ("Do you need sponsorship in the United States?", "checkbox", (), True),
    ("Are you authorized to work in the UK?", "text", (), "No"),
    ("Are you legally authorized to work in Brazil?", "text", (), None),
    ("Are you unable to work in India?", "select", ("Yes", "No"), None),
    ("Do you not require sponsorship?", "select", ("Yes", "No"), None),
    ("Are you authorized to work and willing to travel?", "text", (), None),
    ("Are you authorized to work or eligible for sponsorship?", "text", (), None),
    ("Are you authorized to work in India or Canada?", "text", (), None),
    ("Are you authorized to work without sponsorship?", "text", (), None),
    ("Current CTC", "text", (), "1200000"),
    ("Expected CTC (LPA)", "text", (), "24"),
    ("Current CTC in LPA", "text", (), "12"),
    ("Expected annual salary (INR)", "text", (), "2400000"),
    ("What is your desired annual compensation in USD?", "text", (), "80000"),
    ("Expected salary in INR lakhs per annum", "text", (), "24"),
    ("Expected salary", "text", (), "INR 2400000 per year"),
    ("Current annual salary", "text", (), None),
    ("Expected salary in INR", "text", (), None),
    ("Expected monthly salary in INR", "text", (), None),
    ("Expected hourly salary in USD", "text", (), None),
    ("Expected annual compensation in EUR", "text", (), None),
    ("Expected annual salary in CAD", "text", (), None),
    ("Expected annual salary in ₹", "text", (), "2400000"),
    ("Expected annual salary in US dollars", "text", (), "80000"),
    ("Current annual salary in USD", "text", (), None),
    ("Expected annual salary INR / USD", "text", (), None),
    ("Current and expected CTC", "text", (), None),
    ("Expected annual base salary and bonus in USD", "text", (), None),
    ("Expected annual salary ($)", "text", (), None),
    ("Expected LPA in USD per year", "text", (), None),
    ("What percentage increase over your current CTC do you expect?", "text", (), None),
    ("Expected annual salary in INR after tax", "text", (), None),
    ("Are you authorized to work in India on a student visa?", "text", (), None),
    ("Are you authorised to work in the U.S.?", "checkbox", (), False),
    ("What is your notice period in days?", "text", (), "30"),
    ("Notice period (days)", "text", (), "30"),
    ("Notice period in days", "select", ("15 days", "30 days", "60 days"), "30 days"),
    ("Notice period in weeks", "text", (), None),
    ("Can you shorten your notice period?", "select", ("Yes", "No"), "No"),
    ("Is your notice period negotiable?", "checkbox", (), False),
    ("When can you start?", "text", (), None),
    ("Last working day", "text", (), None),
    ("How many total years of experience do you have?", "text", (), "4"),
    (
        "Years of professional experience",
        "select",
        ("0-2 years", "3-5 years", "6+ years"),
        "3-5 years",
    ),
    ("Total experience in years", "select", ("Under 1 year", "1-2 years", "3+"), "3+"),
    ("How many years of experience do you have with Python?", "text", (), "3"),
    ("Years of experience in Python", "select", ("0-1", "2-4", "5+"), "2-4"),
    ("How many years of Python experience do you have?", "text", (), "3"),
    (
        "Years of experience with Rust",
        "select",
        ("No experience", "1-3"),
        "No experience",
    ),
    ("Years of experience with Rust", "text", (), "0"),
    ("Years of experience with C++", "text", (), "1.5"),
    ("Years of experience with C", "text", (), None),
    ("Years of experience with C#", "text", (), None),
    ("Years of experience with Java", "text", (), None),
    ("Years of experience with Python or Java", "text", (), None),
    ("Years of experience with Python and SQL", "text", (), None),
    ("Have you used Python professionally?", "text", (), None),
    ("Are you willing to relocate?", "select", ("YES", "NO"), "YES"),
    ("Are you willing to relocate to Bengaluru?", "checkbox", (), True),
    ("Are you willing to relocate to Berlin?", "checkbox", (), None),
    ("Are you unwilling to relocate?", "text", (), None),
    ("Are you willing to relocate or work remotely?", "text", (), None),
    (
        "Preferred cities",
        "multiselect",
        ("Bengaluru", "Pune", "Delhi"),
        ("Pune", "Bengaluru"),
    ),
    ("Office days per week", "text", (), "3"),
    ("How many days per week can you work onsite?", "text", (), "3"),
    ("Are you willing to work 3 days a week from our office?", "checkbox", (), True),
    ("Are you willing to work 5 days a week onsite?", "checkbox", (), None),
    ("Have you worked here before?", "select", ("Yes", "No"), "No"),
    ("Have you previously been employed by us?", "checkbox", (), False),
    ("Have you previously worked at Example Labs?", "checkbox", (), False),
    ("What's your notice period?", "text", (), "30 days"),
    ("Have you ever worked at Example Labs before?", "select", ("Yes", "No"), "No"),
    ("Have you ever worked at Other Company before?", "select", ("Yes", "No"), None),
    ("Have you interviewed here before?", "text", (), None),
    (
        "Gender Identity (Select one)",
        "select",
        ("Female", "Male", "I don't wish to answer"),
        "I don't wish to answer",
    ),
    ("Do you have relatives working here?", "checkbox", (), True),
    ("Do you have any relatives employed by us?", "select", ("Yes", "No"), "Yes"),
    ("Do you have any family members working at Example Labs?", "checkbox", (), True),
    ("Do you know anyone here?", "text", (), None),
    ("Highest degree", "select", ("BSc", "MSc"), "BSc"),
    ("College / University", "text", (), "Example College"),
    ("Graduation year", "text", (), "2021"),
    ("Field of study", "text", (), None),
    ("Citizenship", "text", (), "India"),
    ("Languages spoken", "multiselect", ("Hindi", "English"), ("English",)),
    ("Gender", "select", ("Woman", "Man", "Prefer not to say"), "Prefer not to say"),
    (
        "Race / Ethnicity",
        "select",
        ("Asian", "I don't wish to answer"),
        "I don't wish to answer",
    ),
    (
        "Veteran status",
        "select",
        ("Veteran", "Decline to self-identify"),
        "Decline to self-identify",
    ),
    ("Disability status", "select", ("Yes", "No"), None),
    ("Gender identity", "checkbox", (), None),
    ("I accept the privacy notice", "checkbox", (), True),
    ("Do you accept our privacy notice?", "select", ("Yes", "No"), "Yes"),
    ("I agree to receive marketing emails", "checkbox", (), False),
    ("I consent to receive marketing communications", "select", ("Yes", "No"), "No"),
    ("I agree to privacy terms and marketing emails", "checkbox", (), None),
    ("I agree to the employment contract", "checkbox", (), None),
    ("Why would you like to join us?", "textarea", (), None),
    ("Please confirm that all the above is accurate", "checkbox", (), None),
]


@pytest.mark.parametrize("label,kind,options,expected", CASES)
def test_real_sounding_questions(answers, label, kind, options, expected):
    question = forms.Question("field1", label, kind, True, options)
    result = forms.answer(question, answers, JOB)
    if expected is None:
        assert result is None
    else:
        assert result is not None
        assert result.value == expected
        assert result.source
        if kind in {"select", "multiselect"}:
            for choice in (
                result.value if isinstance(result.value, tuple) else (result.value,)
            ):
                assert choice in options


def test_table_has_at_least_sixty_distinct_labels():
    assert len({row[0] for row in CASES}) >= 60


REAL_WORDINGS = [
    ("What is your current notice period?", "text", (), "30 days"),
    ("Official Notice Period", "text", (), "30 days"),
    ("Please fill out your current Notice Period", "textarea", (), "30 days"),
    ("What is your Notice period with the current company?", "text", (), "30 days"),
    ("How long is your notice period?", "text", (), "30 days"),
    (
        "What is your current notice period with your employer?",
        "select",
        ("Immediate", "30 days", "60 days", "90 days"),
        "30 days",
    ),
    (
        "What is your notice period?",
        "select",
        ("0-15Days", "16-30 Days", "31-45 Days", "45 days & Above"),
        "16-30 Days",
    ),
    (
        "How did you hear about this position?",
        "select",
        ("LinkedIn", "Indeed", "Employee Referral", "Careers Page"),
        "Careers Page",
    ),
    (
        "How did you first hear about this position? (Listed in alphabetical order)",
        "select",
        ("LinkedIn", "Example Labs Website", "Other"),
        "Example Labs Website",
    ),
    (
        "How did you hear about this job?",
        "select",
        ("Careers Site", "Social Media", "AI Search", "Referral"),
        "Careers Site",
    ),
    (
        "How many years of experience you have in total?",
        "multiselect",
        ("0-4 years", "4-8 years", "8-12 years", "12+ years"),
        None,
    ),
    ("What is your total years of experience?", "text", (), "4"),
    ("What is your total experience?", "text", (), "4"),
    ("What is your total work experience?", "text", (), "4"),
    ("How many years of experience do you have overall?", "text", (), "4"),
    (
        "Total Years of Experience (in Years & Months i.e. 5 Years & 5 Months)",
        "text",
        (),
        "4 Years & 0 Months",
    ),
    ("Current work location", "textarea", (), "Pune"),
    ("Where are you located?", "text", (), "Pune"),
    ("What is your present location?", "text", (), "Pune"),
    ("Preferred Work Location", "select", ("Bangalore", "Mumbai"), "Bangalore"),
    (
        "What is your last drawn/current salary per annum? "
        "(Please only indicate number in your answer).",
        "text",
        (),
        None,
    ),
    (
        "What is your expected salary per annum? "
        "(Please only indicate number in your answer).",
        "text",
        (),
        None,
    ),
    (
        "Please share your expected total CTC in INR (Lakhs per annum).",
        "text",
        (),
        "24",
    ),
    (
        "Do you now, or will you in the future, require employer sponsorship "
        "to work in India?",
        "select",
        ("Yes", "No"),
        "No",
    ),
    (
        "Do you now or will you in future require sponsorship for continued "
        "work authorization?",
        "select",
        ("Yes", "No"),
        "No",
    ),
    (
        "2. Do you require a visa to legally work in India?",
        "select",
        ("Yes", "No"),
        "No",
    ),
    ("LinkedIn Profile link?", "text", (), "https://linkedin.example/asha"),
    (
        "Kindly share your LinkedIn profile with us!",
        "text",
        (),
        "https://linkedin.example/asha",
    ),
    ("Are at least 18 years or older?", "select", ("Yes", "No"), "Yes"),
    ("Are you at least 18 years of age?", "select", ("Yes", "No"), "Yes"),
    ("Highest Diploma/qualification achieved", "select", ("BSc", "MSc"), "BSc"),
    ("What is the name of your current employer?", "text", (), "Example Co"),
    ("Who is your current (or most recent) employer?", "text", (), "Example Co"),
    ("How many years of experience do you have working in Python?", "text", (), "3"),
    ("How many years of experience do you have in Rust?", "text", (), "0"),
    (
        "Are you willing to relocate to Bangalore, as this is a "
        "3-day-a-week in-office role.",
        "text",
        (),
        "Yes",
    ),
    (
        "Before submitting your application, you must agree to Example Labs's "
        "Candidate Privacy Notice.",
        "select",
        ("I Acknowledge/Confirm",),
        "I Acknowledge/Confirm",
    ),
    (
        "Please review and agree to our privacy policy for Hiring applicants at "
        "this URL. https://example.com/privacy",
        "multiselect",
        ("I agree",),
        ("I agree",),
    ),
    (
        "By selecting 'I agree', I understand that the information I have provided "
        "as part of this job application will be processed in accordance with "
        "Example Labs's Applicant Privacy Statement.",
        "select",
        ("I agree",),
        "I agree",
    ),
    ("How would you rate your proficiency with Node.js?", "text", (), None),
    ("How would you rate your proficiency with React.js or Vue.js?", "text", (), None),
    ("How would you rate your proficiency with SQL/NoSQL DB?", "text", (), None),
    ("Please list your certifications.", "textarea", (), None),
    (
        "Are you subject to any deferred compensation or potential claw back?",
        "text",
        (),
        None,
    ),
    ("Non-Compete", "text", (), None),
    (
        "Are you willing to work 4 days from office and 1 day remote- 12pm to 9pm?",
        "select",
        ("Yes", "No"),
        None,
    ),
    (
        "This role requires working hours that overlap with U.S. business hours "
        "on a regular basis. Are you able and willing to work these hours "
        "consistently?",
        "select",
        ("Yes", "No"),
        None,
    ),
    (
        "As part of our hiring process, we ask all candidates to undergo a "
        "background check. Are you willing to undergo this background check?",
        "select",
        ("Yes", "No"),
        None,
    ),
    (
        "I confirm that, upon accepting an offer with Example Labs, this role "
        "will be my sole employment.",
        "select",
        ("I agree", "I do not agree"),
        None,
    ),
    (
        "Do you have over 3 years of experience in Node, Express and Postgre?",
        "select",
        ("Yes", "No"),
        None,
    ),
    (
        "How many years of experience do you have with FluxCD",
        "select",
        ("0-1 Year", "1-2 Years", "2-4 Years", "4 Years and above"),
        None,
    ),
    (
        "Current CTC (Kindly split Fixed Component and Variable Component)",
        "textarea",
        (),
        None,
    ),
    ("Expected Fixed Salary", "text", (), None),
    (
        "What is your current Compensation (Base, Bonus, RSU)? "
        "And what is your notice period?",
        "textarea",
        (),
        None,
    ),
    (
        "Please mention your current location & Work location in India. "
        "(Please mention both)",
        "text",
        (),
        None,
    ),
    (
        "Are you local to the Example City area (or open to relocation) and are "
        "willing to come into the office 2 days a week?",
        "select",
        ("Yes", "No"),
        None,
    ),
    (
        "Please explain any employment gaps in your work history. If none, say N/A.",
        "textarea",
        (),
        None,
    ),
    (
        "What is your official notice period? If you are serving notice, please "
        "mention official last working day.",
        "text",
        (),
        None,
    ),
    ("LinkedIn URL (must be verified to be considered)", "text", (), None),
]


@pytest.mark.parametrize("label,kind,options,expected", REAL_WORDINGS)
def test_cached_form_wordings(answers, label, kind, options, expected):
    question = forms.Question("field", label, kind, True, options)
    result = forms.answer(question, answers, JOB)
    assert (result.value if result else None) == expected


def test_real_wording_coverage():
    assert len(REAL_WORDINGS) >= 40
    assert sum(row[3] is None for row in REAL_WORDINGS) >= 15


@pytest.mark.parametrize(
    "saved,city",
    [
        ("Bengaluru", "Bangalore"),
        ("Gurugram", "Gurgaon"),
        ("Mumbai", "Bombay"),
        ("Chennai", "Madras"),
        ("Kolkata", "Calcutta"),
        ("Delhi", "New Delhi"),
        ("Delhi NCR", "NCR"),
    ],
)
def test_city_aliases_work_in_both_directions(details, saved, city):
    for one, other in ((saved, city), (city, saved)):
        answers = forms.Answers({**details, "accepted_cities": [one]}, {})
        q = forms.Question(
            "id",
            f"Are you willing to relocate to {other}?",
            "select",
            True,
            ("Yes", "No"),
        )
        assert forms.answer(q, answers, JOB).value == "Yes"
        q = forms.Question("id", "Preferred Work Location", "select", True, (other,))
        assert forms.answer(q, answers, JOB).value == other


@pytest.mark.parametrize("city", ["Berlin", "NCR", "Gurgaon", "Delhi NCR"])
def test_unlisted_city_never_means_unwilling(details, city):
    answers = forms.Answers({**details, "accepted_cities": ["Delhi"]}, {})
    q = forms.Question("id", f"Are you willing to relocate to {city}?", "text", True)
    assert forms.answer(q, answers, JOB) is None
    answers = forms.Answers({**answers.values, "relocate": False}, {})
    assert forms.answer(q, answers, JOB).value == "No"


@pytest.mark.parametrize("city,days", [("Berlin", 3), ("Pune", 2), ("Pune", 0)])
def test_office_limits_never_invent_a_willingness_no(details, city, days):
    answers = forms.Answers({**details, "office_days": days}, {})
    q = forms.Question(
        "id", "Are you willing to work 3 days a week onsite?", "text", True
    )
    assert forms.answer(q, answers, {**JOB, "city": city}) is None


@pytest.mark.parametrize(
    "days,relocate,kind,expected",
    [
        (3, True, "text", "Yes"),
        (2, True, "text", None),
        (3, False, "text", "No"),
        (3, None, "text", None),
        (None, True, "text", None),
        (3, True, "checkbox", None),
    ],
)
def test_relocation_checks_every_saved_fact(details, days, relocate, kind, expected):
    answers = forms.Answers({**details, "office_days": days, "relocate": relocate}, {})
    q = forms.Question(
        "id",
        "Are you willing to relocate to Bangalore, as this "
        "is a 3-day-a-week in-office role.",
        kind,
        True,
    )
    result = forms.answer(q, answers, JOB)
    assert (result.value if result else None) == expected


@pytest.mark.parametrize(
    "label",
    [
        "Are you willing to relocate to Bangalore and work night shifts?",
        "Are you willing to relocate to Bangalore or Chennai?",
        "Are you willing to relocate to Bangalore without relocation assistance?",
    ],
)
def test_relocate_no_does_not_answer_several_facts(details, label):
    answers = forms.Answers({**details, "relocate": False}, {})
    assert forms.answer(forms.Question("id", label, "text", True), answers, JOB) is None


@pytest.mark.parametrize(
    "days,label,options,expected",
    [
        (28, "Notice period in weeks", (), "4"),
        (30, "Notice period in weeks", (), None),
        (30, "Notice period in months", (), None),
        (0, "Notice period in months", (), "0"),
        (28, "Notice period", ("2 weeks", "4 weeks", "6 weeks"), "4 weeks"),
        (30, "Notice period", ("1 month", "2 months"), None),
        (0, "Notice period", ("Immediate Joiner", "30 Days"), "Immediate Joiner"),
        (30, "Notice period", ("0-30 days", "30-60 days"), None),
    ],
)
def test_notice_units_are_exact(details, days, label, options, expected):
    answers = forms.Answers({**details, "notice_period_days": days}, {})
    q = forms.Question("id", label, "select" if options else "text", True, options)
    result = forms.answer(q, answers, JOB)
    assert (result.value if result else None) == expected


@pytest.mark.parametrize(
    "serving,last,expected",
    [
        (None, "2099-05-01", None),
        (False, None, "No"),
        (True, None, None),
        (True, "2099-05-01", "Yes; last working day: 2099-05-01"),
    ],
)
def test_serving_notice_needs_saved_facts(details, serving, last, expected):
    answers = forms.Answers(
        {**details, "serving_notice_period": serving, "last_working_day": last}, {}
    )
    q = forms.Question(
        "id",
        "Are you currently serving notice period? If yes, "
        "when is your last working day",
        "text",
        True,
    )
    result = forms.answer(q, answers, JOB)
    assert (result.value if result else None) == expected
    q = forms.Question(
        "id",
        "Are you currently serving your notice period?",
        "select",
        True,
        ("Yes", "No"),
    )
    result = forms.answer(q, answers, JOB)
    assert (result.value if result else None) == (
        None if serving is None else "Yes" if serving else "No"
    )


def test_age_eligibility_is_required_and_explicit(paths, details):
    del details["over_18"]
    answers = write_answers(paths, details)
    assert "Fill in over 18." in forms.problems(answers)
    q = forms.Question(
        "id", "Are you 18 years or older?", "select", True, ("Yes", "No")
    )
    assert forms.answer(q, answers, JOB) is None
    details["over_18"] = False
    assert forms.answer(q, write_answers(paths, details), JOB).value == "No"
    details["over_18"] = "yes"
    with pytest.raises(forms.AnswersError):
        write_answers(paths, details)


def test_heard_from_prefers_saved_value_then_company_site(details):
    q = forms.Question(
        "id",
        "How did you hear about us?",
        "select",
        True,
        ("LinkedIn", "Careers Page", "Other"),
    )
    answers = forms.Answers({**details, "heard_from": "LinkedIn"}, {})
    assert forms.answer(q, answers, JOB).value == "LinkedIn"
    answers = forms.Answers({**details, "heard_from": "Not listed"}, {})
    assert forms.answer(q, answers, JOB).value == "Careers Page"
    q = forms.Question(
        "id",
        q.label,
        "select",
        True,
        ("LinkedIn", "Other (no further details required)"),
    )
    assert forms.answer(q, answers, JOB).value == "Other (no further details required)"
    for options in (
        ("Other",),
        ("Other (please specify)",),
        ("Unrelated Company Website", "Other"),
    ):
        q = forms.Question("id", q.label, "select", True, options)
        assert forms.answer(q, answers, JOB) is None


def test_preferred_location_does_not_rank_accepted_cities(answers):
    q = forms.Question(
        "id", "Preferred Work Location", "select", True, ("Pune", "Bangalore", "Delhi")
    )
    assert forms.answer(q, answers, JOB) is None
    q = forms.Question("id", q.label, "multiselect", True, q.options)
    assert forms.answer(q, answers, JOB).value == ("Pune", "Bangalore")


@pytest.mark.parametrize(
    "label,options,expected",
    [
        (
            "What is your last drawn/current salary per annum? "
            "(Please only indicate number in your answer).",
            ("INR 1200000 per year", "INR 2400000 per year"),
            "INR 1200000 per year",
        ),
        ("Expected Salary", ("10-20 LPA", "21-30 LPA"), "21-30 LPA"),
        (
            "Expected Salary",
            ("INR 1000000 per year", "INR 2400000 per year"),
            "INR 2400000 per year",
        ),
        ("Expected Salary", ("1000000", "2400000"), None),
        ("Expected Salary", ("INR 2400000 monthly",), None),
        ("Expected CTC", ("No experience",), None),
        ("Expected CTC in LPA", ("24 LPA", "25 LPA"), "24 LPA"),
    ],
)
def test_salary_options_must_supply_annual_inr_units(answers, label, options, expected):
    q = forms.Question("id", label, "select", True, options)
    result = forms.answer(q, answers, JOB)
    assert (result.value if result else None) == expected


def test_last_drawn_salary_needs_explicit_currency(answers):
    q = forms.Question(
        "id",
        "What is your last drawn/current salary per annum "
        "in INR? (Please only indicate number in your answer).",
        "text",
        True,
    )
    assert forms.answer(q, answers, JOB).value == "1200000"


@pytest.mark.parametrize(
    "label",
    [
        "What is your last drawn/current salary per annum? "
        "(Please only indicate number in your answer).",
        "Current annual salary",
    ],
)
def test_annual_salary_needs_country_and_sharing_consent(details, label):
    q = forms.Question("id", label, "text", True)
    answers = forms.Answers(details, {})
    for country in ("", "Canada"):
        assert forms.answer(q, answers, {**JOB, "country": country}) is None
    answers = forms.Answers({**details, "share_current_ctc": False}, {})
    assert forms.answer(q, answers, JOB) is None


@pytest.mark.parametrize(
    "label",
    [
        "I agree to our privacy notice and marketing emails",
        "I agree to our privacy policy and joining the talent pool",
        "I agree to the privacy notice and optional data use",
        "I agree to the privacy policy under penalty of law",
        "By submitting this application I declare under penalty of law that "
        "everything provided is true and accurate",
        "I consent to the processing of my personal data",
    ],
)
def test_privacy_consent_does_not_extend_to_other_declarations(answers, label):
    q = forms.Question("id", label, "select", True, ("I agree",))
    assert forms.answer(q, answers, JOB) is None


def test_zero_skills_never_imply_proficiency_or_unknown_experience(details):
    answers = forms.Answers({**details, "skill_years": {"Python": 0}}, {})
    for label, expected in (
        ("Years of experience with Python", "0"),
        ("Years of experience with Java", None),
        ("Rate your proficiency with Python", None),
    ):
        result = forms.answer(forms.Question("id", label, "text", True), answers, JOB)
        assert (result.value if result else None) == expected


@pytest.mark.parametrize(
    "label,expected",
    [
        ("How did you first hear about Example Labs?", "Company website"),
        ("How did you hear about Another Company?", None),
        (
            "Will you now or in the future require sponsorship for an "
            "employment-authorizing status or visa?",
            "No",
        ),
        ("Do you now or will you at any time in the future require sponsorship?", "No"),
    ],
)
def test_additional_plain_wordings(answers, label, expected):
    q = forms.Question("id", label, "text", True)
    result = forms.answer(q, answers, JOB)
    assert (result.value if result else None) == expected


@pytest.mark.parametrize(
    "city,relocate,kind,expected",
    [
        (
            "Pune",
            True,
            "text",
            "Currently based in Pune; willing to relocate to Bangalore.",
        ),
        (
            "Pune",
            False,
            "text",
            "Currently based in Pune; not willing to relocate to Bangalore.",
        ),
        ("Bengaluru", False, "text", "Currently based in Bengaluru."),
        (None, True, "text", None),
        ("Pune", None, "text", None),
        ("Pune", True, "select", None),
    ],
)
def test_conditional_relocation_requires_all_facts_and_free_text(
    details, city, relocate, kind, expected
):
    q = forms.Question(
        "id",
        "Are you based in Bangalore? If not, are you willing "
        "to relocate to Bangalore for this position?",
        kind,
        True,
    )
    answers = forms.Answers({**details, "city": city, "relocate": relocate}, {})
    result = forms.answer(q, answers, JOB)
    assert (result.value if result else None) == expected
    if city == "Pune" and relocate:
        answers = forms.Answers({**answers.values, "accepted_cities": ["Pune"]}, {})
        assert forms.answer(q, answers, JOB) is None


@pytest.mark.parametrize(
    "serving,expected",
    [
        (None, None),
        (False, "No"),
        (True, "30 days"),
    ],
)
def test_serving_notice_with_requested_format(details, serving, expected):
    q = forms.Question(
        "id",
        "Are you serving notice period? If so, what is your "
        'notice period? If not, please enter "No".',
        "text",
        True,
    )
    answers = forms.Answers({**details, "serving_notice_period": serving}, {})
    result = forms.answer(q, answers, JOB)
    assert (result.value if result else None) == expected


@pytest.mark.parametrize(
    "label,option",
    [
        (
            "Review Example Labs Recruitment Privacy Policy",
            "Example Labs Recruitment Notice",
        ),
        (
            "Please review and acknowledge our Candidate Privacy Policy linked below:",
            "I acknowledge that I have read and understood the terms of the "
            "Example Labs Applicant and Candidate Privacy Policy.",
        ),
        (
            "Candidate Notice: Please read and accept the Global Personal Data Privacy "
            "Notice for Candidates.",
            "Acknowledge/Confirm",
        ),
        (
            "I confirm, that I have read the Example Labs Privacy Notice for the "
            "handling of my personal data in the application process.",
            "I confirm",
        ),
        (
            "Please confirm that you have read and agree to Example Labs's Recruitment "
            "Privacy Notice and Privacy Policy.",
            "Acknowledge/Confirm",
        ),
    ],
)
def test_privacy_wordings_need_explicit_consent(details, label, option):
    q = forms.Question("id", label, "select", True, (option,))
    for consent in (True, False, None):
        answers = forms.Answers({**details, "accept_privacy_notice": consent}, {})
        result = forms.answer(q, answers, JOB)
        assert (result.value if result else None) == (option if consent else None)


def test_load_valid_and_frozen(answers):
    assert forms.problems(answers) == []
    with pytest.raises(FrozenInstanceError):
        answers.values = {}
    with pytest.raises(TypeError):
        answers.values["email"] = "other@example.com"
    with pytest.raises(TypeError):
        answers.values["skill_years"]["Python"] = 99
    assert answers.values["work_authorized_countries"] == ("India", "Canada")


def test_example_is_blank_and_reports_required_details(tmp_path):
    example = Path(__file__).resolve().parents[1] / "docs" / "answers.example.yaml"
    answers = forms.load(example, tmp_path / "missing.json")
    issues = forms.problems(answers)
    assert len(issues) >= 30
    for field in ("legal first name", "email", "skill years", "expected usd"):
        assert any(field in issue for issue in issues)
    assert answers.values["marketing"] is False
    assert answers.values["heard_from"] == "Company website"


@pytest.mark.parametrize("contents", ["[oops]", "[", "email: [", "", "unknown: x"])
def test_bad_yaml_is_private_error(paths, contents):
    path, saved = paths
    path.write_text(contents, encoding="utf-8")
    with pytest.raises(forms.AnswersError):
        forms.load(path, saved)


@pytest.mark.parametrize(
    "contents",
    [
        "share_current_ctc: no\nshare_current_ctc: yes\n",
        "skill_years:\n  Python: 0\n  Python: 3\n",
        "skill_years:\n  true: 1\n",
        "skill_years: &skills\n  Python: *skills\n",
    ],
)
def test_ambiguous_or_recursive_yaml_is_rejected(paths, contents):
    paths[0].write_text(contents, encoding="utf-8")
    with pytest.raises(forms.AnswersError):
        forms.load(*paths)


def test_missing_yaml(paths):
    with pytest.raises(forms.AnswersError, match="missing"):
        forms.load(*paths)


@pytest.mark.parametrize(
    "key,value",
    [
        ("email", "private-invalid-address"),
        ("phone", "9000000000"),
        ("total_years", -1),
        ("total_years", float("nan")),
        ("expected_ctc", "24 LPA"),
        ("office_days", 8),
        ("notice_period_days", 1.5),
        ("graduation_year", 20),
        ("share_current_ctc", "yes"),
        ("relocate", 1),
        ("country", []),
        ("phone", {}),
        ("linkedin", "not-a-url"),
        ("current_start", "2021-99-02"),
        ("work_authorized_countries", "India"),
        ("skill_years", {"Python": -1}),
        ("skill_years", {"Python": True}),
        ("skill_years", {"": 3}),
        ("cover_letter", "My private {name} wants {role}"),
        ("cover_letter", "Hello {company!r}"),
        ("cover_letter", "Hello {{company}}"),
        ("cover_letter", "Hello {company.__class__}"),
        ("cover_letter", "Hello {"),
    ],
)
def test_invalid_details_never_echo_values(paths, details, key, value):
    details[key] = value
    with pytest.raises(forms.AnswersError) as caught:
        write_answers(paths, details)
    assert (
        str(caught.value) == f"Check {key.replace('_', ' ')}: invalid format or value."
    )
    assert "Asha" not in str(caught.value)


def test_zero_and_false_are_filled(paths, details):
    details.update(
        total_years=0,
        notice_period_days=0,
        office_days=0,
        share_current_ctc=False,
        relocate=False,
        skill_years={"Rust": 0},
    )
    assert forms.problems(write_answers(paths, details)) == []


def test_yaml_dates_are_iso_strings(paths, details):
    details["current_start"] = date(2021, 1, 2)
    assert write_answers(paths, details).values["current_start"] == "2021-01-02"


@pytest.mark.parametrize(
    "label",
    [
        "Aadhaar number",
        "Upload your Aadhar card",
        "PAN card",
        "PAN number",
        "Passport number",
        "Do you have a valid passport?",
        "Bank account details",
        "Routing number",
        "IBAN",
        "Date of birth",
        "Birth date",
        "DOB",
        "Social Security Number",
        "SSN",
        "Choose a password",
        "Confirm password",
        "I confirm no AI was used to complete this application",
        "I have not used artificial intelligence in this application",
        "I completed the form without automation",
        "I confirm I completed this application personally",
        "I confirm that I personally filled in this form",
        "I completed this application myself",
        "I confirm the application was completed by me",
        "I confirm these are entirely my own answers",
        "Automated submissions are prohibited",
        "I certify that AI tools weren't used in this application",
        "I confirm no large language models were used",
        "I confirm this form was completed independently",
        "I certify the form was completed by the applicant",
    ],
)
def test_blocked_questions(answers, label, paths):
    question = forms.Question("id", label, "text", False)
    assert forms.blocked(question)
    assert forms.answer(question, answers, JOB) is None
    with pytest.raises(forms.AnswersError):
        forms.remember(paths[1], question, "private")
    assert not paths[1].exists()


@pytest.mark.parametrize(
    "label",
    [
        "Years of experience with AI",
        "Have you worked in banking?",
        "Portfolio URL",
        "Do you require visa sponsorship?",
    ],
)
def test_ordinary_questions_are_not_blocked(label):
    assert forms.blocked(forms.Question("id", label, "text", True)) is None


def test_bank_industry_and_pan_india_are_not_financial_details():
    for label in ("Have you worked at a bank?", "Are you willing to travel pan India?"):
        assert forms.blocked(forms.Question("id", label, "text", True)) is None


@pytest.mark.parametrize("country", ["", "Atlantis", "India / United States"])
def test_unknown_job_country_never_guesses_permission(answers, country):
    for label in ("Are you authorized to work?", "Will you require sponsorship?"):
        question = forms.Question("id", label, "select", True, ("Yes", "No"))
        assert forms.answer(question, answers, {**JOB, "country": country}) is None


def test_named_country_wins_over_job(answers):
    q = forms.Question("id", "Are you authorized to work in India?", "checkbox", True)
    assert forms.answer(q, answers, {**JOB, "country": "United States"}).value is True
    assert forms.answer(q, answers, {**JOB, "country": ""}).value is True


def test_ctc_needs_india_or_explicit_units(answers):
    for label in ("Expected CTC", "Expected CTC in INR", "Expected LPA"):
        q = forms.Question("id", label, "text", True)
        assert forms.answer(q, answers, {**JOB, "country": "Canada"}) is None
    q = forms.Question("id", "Expected CTC in INR per year", "text", True)
    assert forms.answer(q, answers, {**JOB, "country": "Canada"}).value == "2400000"


@pytest.mark.parametrize(
    "label",
    [
        "When can you start?",
        "Preferred start date",
        "What is your desired start date?",
    ],
)
def test_start_date_uses_last_working_day(paths, details, label):
    last = date.today() + timedelta(days=30)
    details["last_working_day"] = last.isoformat()
    details["serving_notice_period"] = False
    answers = write_answers(paths, details)
    q = forms.Question("id", label, "text", True)
    assert forms.answer(q, answers, JOB).value == (last + timedelta(days=1)).isoformat()
    details["last_working_day"] = "2000-01-01"
    assert forms.answer(q, write_answers(paths, details), JOB) is None


@pytest.mark.parametrize(
    "label",
    [
        "Earliest start date",
        "Preferred start date",
        "What is your desired start date?",
        "Preferred start date and salary",
    ],
)
@pytest.mark.parametrize(
    "serving,days,expected_days",
    [
        (False, 30, 30),
        (False, 0, 0),
        (False, None, None),
        (False, 10**10, None),
        (None, 30, None),
        (True, 30, None),
    ],
)
def test_start_date_without_resignation(details, label, serving, days, expected_days):
    answers = forms.Answers(
        {
            **details,
            "serving_notice_period": serving,
            "last_working_day": "",
            "notice_period_days": days,
        },
        {},
    )
    result = forms.answer(forms.Question("id", label, "text", True), answers, JOB)
    expected = (
        (date.today() + timedelta(days=expected_days)).isoformat()
        if expected_days is not None and label != "Preferred start date and salary"
        else None
    )
    assert (result.value if result else None) == expected


@pytest.mark.parametrize(
    "label",
    [
        "How soon would you be available to start?",
        "How soon would you be available to join?",
        "How soon can you start with us?",
        "How soon you can start with us?",
        "How soon can you join?",
        "How soon can you join and relocate?",
    ],
)
@pytest.mark.parametrize("kind", ["text", "textarea", "select", "multiselect"])
@pytest.mark.parametrize(
    "serving,last,days,expected",
    [
        (None, "", 30, "30 days"),
        (False, "", 0, "0 days"),
        (True, "", 30, None),
        (True, "2099-05-01", 30, None),
        (False, "", None, None),
    ],
)
def test_how_soon_uses_notice_words(
    details, label, kind, serving, last, days, expected
):
    answers = forms.Answers(
        {
            **details,
            "serving_notice_period": serving,
            "last_working_day": last,
            "notice_period_days": days,
        },
        {},
    )
    question = forms.Question("id", label, kind, True, ("0 days", "30 days"))
    result = forms.answer(question, answers, JOB)
    if (
        kind not in {"text", "textarea"}
        or label == "How soon can you join and relocate?"
    ):
        expected = None
    assert (result.value if result else None) == expected


@pytest.mark.parametrize(
    "options,expected",
    [
        (("Less than 1 year", "1-2 years", "3+ years"), "3+ years"),
        (("0-4", "4-5"), None),
        (("1-2", "5+"), None),
        (("4 years", "5 years"), "4 years"),
        (("4", "4 years"), None),
    ],
)
def test_year_ranges_are_unambiguous(answers, options, expected):
    q = forms.Question("id", "Years of experience", "select", True, options)
    result = forms.answer(q, answers, JOB)
    assert (result.value if result else None) == expected


def test_fractional_years_do_not_match_punctuation_as_digits(answers):
    q = forms.Question(
        "id", "Years of experience with C++", "select", True, ("1-5", "1.5")
    )
    assert forms.answer(q, answers, JOB) is None


def test_no_select_match_and_no_partial_multiselect(answers):
    for q in (
        forms.Question("id", "Country", "select", True, ("United States", "Canada")),
        forms.Question("id", "Preferred cities", "multiselect", True, ("Pune",)),
        forms.Question("id", "Preferred cities", "select", True, ("Pune", "Bengaluru")),
        forms.Question(
            "id",
            "Are you willing to relocate?",
            "select",
            True,
            ("Yes, only with assistance", "No"),
        ),
    ):
        assert forms.answer(q, answers, JOB) is None


def test_missing_optional_employer_lists_are_unknown(paths, details):
    del details["past_employers"]
    del details["relatives_at"]
    del details["applied_before_at"]
    del details["known_people_at"]
    answers = write_answers(paths, details)
    for label in (
        "Have you worked here before?",
        "Do you have relatives here?",
        "Have you applied here before?",
        "Do you know anyone who works here?",
    ):
        assert (
            forms.answer(forms.Question("id", label, "text", True), answers, JOB)
            is None
        )


def test_privacy_is_never_assumed(paths, details):
    del details["accept_privacy_notice"]
    answers = write_answers(paths, details)
    q = forms.Question("id", "I accept the privacy notice", "checkbox", True)
    assert forms.answer(q, answers, JOB) is None


def test_cover_letter_only_substitutes_allowed_fields(paths, details):
    details["cover_letter"] = "Hello {company}, I am applying for {role}."
    answers = write_answers(paths, details)
    expected = "Hello Example Labs, I am applying for Backend Engineer."
    assert forms.cover_letter(answers, JOB) == expected
    q = forms.Question("id", "Cover letter", "textarea", False)
    assert forms.answer(q, answers, JOB).value == expected
    assert forms.cover_letter(answers, {**JOB, "title": ""}) is None
    assert forms.cover_letter(answers, {**JOB, "company": "{role}"}) == (
        "Hello {role}, I am applying for Backend Engineer."
    )


def test_question_identity_ignores_key_required_case_and_punctuation():
    q = forms.Question("one", " First Name * ", "text", True)
    same = forms.Question("two", "first name", "text", False)
    assert forms.question_id(q) == forms.question_id(same)
    for different in (
        forms.Question("one", "Last name", "text", True),
        forms.Question("one", "First Name", "textarea", True),
        forms.Question("one", "First Name", "text", True, ("Asha",)),
    ):
        assert forms.question_id(q) != forms.question_id(different)


def test_meaningful_symbols_do_not_collide_in_saved_identity():
    for labels in (
        (
            "Years of experience with C",
            "Years of experience with C++",
            "Years of experience with C#",
        ),
        (
            "Expected salary ₹ per year",
            "Expected salary $ per year",
            "Expected salary per year",
        ),
    ):
        assert len(
            {
                forms.question_id(forms.Question("id", label, "text", True))
                for label in labels
            }
        ) == len(labels)


def test_saved_answers_win_but_only_same_question(paths, details):
    q = forms.Question("one", "Preferred Name", "select", True, ("Asha", "A. Example"))
    forms.remember(paths[1], q, "A. Example")
    answers = write_answers(paths, details)
    assert forms.answer(q, answers, JOB) == forms.Answer("A. Example", "saved")
    same = forms.Question("two", "preferred name *", "select", False, q.options)
    assert forms.answer(same, answers, JOB).source == "saved"
    for options in (("Asha",), ("A. Example", "Asha"), ("asha", "A. Example")):
        changed = forms.Question("one", q.label, "select", True, options)
        result = forms.answer(changed, answers, JOB)
        assert result is None or result.source != "saved"


def test_saved_answers_preserve_other_entries_and_mode(paths, details):
    q = forms.Question("one", "Name pronunciation", "text", True)
    multi = forms.Question(
        "two", "Contact methods", "multiselect", False, ("Email", "Phone")
    )
    forms.remember(paths[1], q, "AH-sha")
    forms.remember(paths[1], multi, ["Email", "Phone"])
    answers = write_answers(paths, details)
    assert forms.answer(q, answers, JOB).value == "AH-sha"
    assert forms.answer(multi, answers, JOB).value == ("Email", "Phone")
    assert paths[1].stat().st_mode & 0o777 == 0o600
    assert len(answers.saved) == 2


def test_saved_false_is_used(paths, details):
    q = forms.Question("id", "I accept the privacy notice", "checkbox", True)
    forms.remember(paths[1], q, False)
    assert forms.answer(q, write_answers(paths, details), JOB) == forms.Answer(
        False, "saved"
    )


def test_current_salary_opt_out_overrides_saved_answers(paths, details):
    q = forms.Question("id", "Current CTC in LPA", "text", True)
    forms.remember(paths[1], q, "12")
    details["share_current_ctc"] = False
    assert forms.answer(q, write_answers(paths, details), JOB) is None


@pytest.mark.parametrize(
    "label", ["Last CTC", "Current annual pay (INR)", "Current remuneration"]
)
def test_current_pay_aliases_cannot_bypass_opt_out(paths, details, label):
    q = forms.Question("id", label, "text", True)
    forms.remember(paths[1], q, "1200000")
    details["share_current_ctc"] = False
    assert forms.answer(q, write_answers(paths, details), JOB) is None


def test_numeric_fields_do_not_use_year_options(paths, details):
    details["expected_ctc"] = 0
    answers = write_answers(paths, details)
    q = forms.Question("id", "Expected CTC", "select", True, ("No experience", "0-1"))
    assert forms.answer(q, answers, JOB) is None


@pytest.mark.parametrize(
    "kind,options,value",
    [
        ("select", ("Yes", "No"), "yes"),
        ("checkbox", (), "yes"),
        ("text", (), True),
        ("text", (), ""),
        ("unknown", (), "x"),
        ("multiselect", ("A", "B"), ["A", "C"]),
        ("multiselect", ("A", "B"), ["A", "A"]),
        ("multiselect", ("A", "B"), []),
    ],
)
def test_remember_rejects_invalid_values(paths, kind, options, value):
    with pytest.raises(forms.AnswersError):
        forms.remember(
            paths[1], forms.Question("id", "Question", kind, True, options), value
        )
    assert not paths[1].exists()


@pytest.mark.parametrize(
    "contents", ["{", "[]", '{"bad": {}}', '{"bad": {"label": "private"}}']
)
def test_invalid_saved_file_fails_closed(paths, details, contents):
    paths[1].write_text(contents, encoding="utf-8")
    with pytest.raises(forms.AnswersError, match="Saved answer"):
        write_answers(paths, details)
    assert paths[1].read_text(encoding="utf-8") == contents


def test_atomic_write_failure_keeps_original_and_removes_staging(paths):
    q = forms.Question("id", "Example question", "text", True)
    forms.remember(paths[1], q, "original")
    original = paths[1].read_bytes()
    with patch.object(forms.os, "replace", side_effect=OSError("private path")):
        with pytest.raises(forms.AnswersError, match="could not be written"):
            forms.remember(paths[1], q, "replacement")
    assert paths[1].read_bytes() == original
    assert list(paths[1].parent.iterdir()) == [paths[1]]


def test_settings_the_runner_reads(paths, details):
    details.update(never_apply=["Example Labs"], resume_path="/tmp/asha.pdf")
    answers = write_answers(paths, details)
    assert answers.never_apply == ("Example Labs",)
    assert answers.resume_path == "/tmp/asha.pdf"
    del details["never_apply"], details["resume_path"]
    answers = write_answers(paths, details)
    assert (answers.never_apply, answers.resume_path) == ((), None)


@pytest.mark.parametrize(
    "source,company,label",
    [
        ("past_employers", "Acme Corp", "Have you previously worked here?"),
        ("relatives_at", "Acme, Inc.", "Do you have relatives working here?"),
        ("past_employers", "Acme Corp", "Have you worked at Acme, Inc.?"),
        ("current_company", "Acme Corp", "Have you ever worked at Acme before?"),
        ("relatives_at", "Acme, Inc.", "Do you have relatives working at Acme Corp?"),
    ],
)
def test_employer_attestations_ignore_legal_suffixes(details, source, company, label):
    value = company if source == "current_company" else (company,)
    answers = forms.Answers({**details, source: value}, {})
    question = forms.Question("id", label, "select", True, ("Yes", "No"))
    assert forms.answer(question, answers, {**JOB, "company": "Acme"}).value == "Yes"


@pytest.mark.parametrize(
    "name",
    [
        "Acme's Terms of Use, arbitration clause, and Acme",
        "Acme or Acme",
        "Acme background agreement",
        "Acme marketing policy",
        "Acme terms",
    ],
)
def test_privacy_notice_rejects_bundled_clauses(answers, name):
    question = forms.Question(
        "id",
        f"Before submitting your application, you must agree to {name}'s "
        "candidate privacy notice",
        "checkbox",
        True,
    )
    assert forms.answer(question, answers, JOB) is None


@pytest.mark.parametrize("kind", ["select", "multiselect"])
@pytest.mark.parametrize(
    "label,country,options,expected",
    [
        ("Expected CTC", "India", ("0-5", "5-10", "10-15", "15-20", "20+"), None),
        (
            "Expected annual salary in USD",
            "United States",
            ("Under 60", "60-100", "100-150", "150+"),
            None,
        ),
        (
            "Expected annual salary in USD",
            "United States",
            ("Under 60000", "60000-100000", "100000-150000", "150+"),
            None,
        ),
        (
            "Expected CTC in LPA",
            "India",
            ("0-5", "5-10", "10-15", "15-20", "20+"),
            "5-10",
        ),
        (
            "Expected annual salary in USD",
            "United States",
            ("Under 60000", "60000-100000", "100000-150000", "150000+"),
            "60000-100000",
        ),
        (
            "Expected CTC",
            "India",
            ("0-5 LPA", "5-10 LPA", "10-15 LPA", "15-20 LPA", "20+ LPA"),
            "5-10 LPA",
        ),
    ],
)
def test_salary_bands_require_explicit_or_matching_scale(
    details, kind, label, country, options, expected
):
    answers = forms.Answers(
        {**details, "expected_ctc": 800000, "expected_usd": 85000}, {}
    )
    question = forms.Question("id", label, kind, True, options)
    result = forms.answer(question, answers, {**JOB, "country": country})
    if kind == "multiselect" and expected is not None:
        expected = (expected,)
    assert (result.value if result else None) == expected


@pytest.mark.parametrize("country", ["India", "United States"])
@pytest.mark.parametrize("kind", ["select", "multiselect"])
@pytest.mark.parametrize("currency", ["INR", "rupees", "₹", "EUR", "€", "GBP", "£"])
def test_salary_options_reject_conflicting_currency(details, country, kind, currency):
    answers = forms.Answers({**details, "expected_usd": 120000}, {})
    question = forms.Question(
        "id",
        "Expected annual salary in USD",
        kind,
        True,
        tuple(
            f"{currency} {band}"
            for band in ("50000-100000", "100000-150000", "150000+")
        ),
    )
    assert forms.answer(question, answers, {**JOB, "country": country}) is None


@pytest.mark.parametrize("kind", ["select", "multiselect"])
@pytest.mark.parametrize(
    "days,options",
    [
        (70, ("Immediate", "2 weeks - 30 days", "30-60 days", "90+ days")),
        (35, ("Immediate", "1 week - 30 days", "60 days", "90 days")),
    ],
)
def test_notice_bands_reject_mixed_endpoint_units(details, kind, days, options):
    question = forms.Question("id", "Notice period", kind, True, options)
    answers = forms.Answers({**details, "notice_period_days": days}, {})
    assert forms.answer(question, answers, JOB) is None


@pytest.mark.parametrize("kind", ["select", "multiselect"])
def test_notice_bands_require_a_unit(answers, kind):
    question = forms.Question(
        "id", "Notice period", kind, True, ("0-1", "1-2", "2-3", "3+")
    )
    assert forms.answer(question, answers, JOB) is None
    question = forms.Question(
        "id", "Notice period in days", kind, True, question.options
    )
    result = forms.answer(question, answers, JOB)
    assert result.value == (("3+",) if kind == "multiselect" else "3+")


@pytest.mark.parametrize(
    "code,country", [("CA", "Canada"), ("IN", "India"), ("DE", "Germany")]
)
def test_work_country_codes_must_agree_with_job(details, code, country):
    answers = forms.Answers({**details, "work_authorized_countries": (country,)}, {})
    for label, expected in (
        (f"Are you legally authorized to work in {code}?", "Yes"),
        (f"Do you require sponsorship to work in {code}?", "No"),
    ):
        question = forms.Question("id", label, "select", True, ("Yes", "No"))
        for job_country in ("United States", ""):
            assert (
                forms.answer(question, answers, {**JOB, "country": job_country}) is None
            )
        assert (
            forms.answer(question, answers, {**JOB, "country": country}).value
            == expected
        )


@pytest.mark.parametrize("city", ["Hyderabad", ""])
def test_generic_relocation_requires_an_accepted_job_city(answers, city):
    question = forms.Question(
        "id", "Are you willing to relocate?", "select", True, ("Yes", "No")
    )
    assert forms.answer(question, answers, {**JOB, "city": city}) is None
    assert forms.answer(question, answers, {**JOB, "city": "Bangalore"}).value == "Yes"
    unwilling = forms.Answers({**answers.values, "relocate": False}, {})
    assert forms.answer(question, unwilling, {**JOB, "city": city}).value == "No"


@pytest.mark.parametrize(
    "label",
    [
        "Are you legally authorized to work in the country where this job is located?",
        "Work permission details",
        "Right to work details",
        "Visa details",
        "Sponsorship details",
        "Work permit details",
        "Are you eligible to work?",
        "Are you permitted to work?",
        "Are you allowed to work?",
        "Are you entitled to work?",
        "Can you legally work?",
        "Can you work legally?",
        "Work eligibility details",
    ],
)
def test_saved_work_permission_is_country_bound(paths, details, label):
    details["work_authorized_countries"] = []
    question = forms.Question("id", label, "select", True, ("Yes", "No"))
    forms.remember(paths[1], question, "Yes", country="India")
    ordinary = forms.Question("name", "Name pronunciation", "text", True)
    forms.remember(paths[1], ordinary, "AH-sha", country="India")
    answers = write_answers(paths, details)
    assert forms.question_id(question, "India") == forms.question_id(question, "IN")
    assert forms.question_id(ordinary, "India") == forms.question_id(ordinary, "Canada")
    assert forms.answer(question, answers, JOB) == forms.Answer("Yes", "saved")
    for country in ("Canada", "", "Atlantis"):
        job = {**JOB, "country": country}
        assert forms.answer(question, answers, job) is None
        assert forms.answer(ordinary, answers, job) == forms.Answer("AH-sha", "saved")
    forms.remember(paths[1], question, "No", country="Canada")
    answers = write_answers(paths, details)
    assert forms.answer(question, answers, {**JOB, "country": "Canada"}).value == "No"
    assert forms.answer(question, answers, JOB).value == "Yes"
    saved = json.loads(paths[1].read_text())
    invalid = json.loads(paths[1].read_text())
    invalid[forms.question_id(question, "India")]["country"] = "Canada"
    paths[1].write_text(json.dumps(invalid))
    with pytest.raises(forms.AnswersError):
        write_answers(paths, details)
    record = dict(saved.pop(forms.question_id(question, "India")))
    record.pop("country")
    saved[forms.question_id(question)] = record
    paths[1].write_text(json.dumps(saved))
    assert forms.answer(question, write_answers(paths, details), JOB) is None
    with pytest.raises(forms.AnswersError, match="country"):
        forms.remember(paths[1], question, "Yes")


@pytest.mark.parametrize("spelling,country", [
    ("India", "india"),
    ("United States", "united states"),
    ("United States of America", "united states"),
    ("USA", "united states"),
    ("U.S.", "united states"),
    ("U S A", "united states"),
    ("United States (USA)", "united states"),
    ("United Kingdom", "united kingdom"),
    ("Great Britain", "united kingdom"),
    ("UK", "united kingdom"),
    ("U.K.", "united kingdom"),
    ("Canada", "canada"),
    ("Australia", "australia"),
    ("Germany", "germany"),
    ("France", "france"),
    ("Singapore", "singapore"),
    ("Netherlands", "netherlands"),
    ("Ireland", "ireland"),
    ("New Zealand", "new zealand"),
    ("United Arab Emirates", "united arab emirates"),
    ("UAE", "united arab emirates"),
])
def test_named_country_uses_only_clear_spellings(spelling, country):
    assert forms._named_country(f"Are you authorized to work in {spelling}?") == country


@pytest.mark.parametrize("label", [
    "Are you authorized to work in the United States or Canada?",
    "Please tell us about your work authorization.",
    *[f"Work permission in {code}?" for code in (
        "US", "IN", "CA", "DE", "AU", "FR", "SG", "NL", "IE", "NZ", "AE",
    )],
    "Work permission details",
    "Are you authorized to work in Canadian offices?",
    "Are you authorized to work in the United States or in the country "
    "where this role is based?",
    "For our USA office, are you authorized to work in this country?",
    "Work permission in the UK or another country?",
    "For our USA office, are you authorized to work where this role is based?",
    "Work permission in the USA or a country where this role is based?",
    "Work permission in the USA and your current location?",
    "Work permission in the USA and the role's country?",
    "Work permission in the USA or another jurisdiction?",
    "We are headquartered in the United States. Will you now or in the future "
    "require visa sponsorship for employment?",
    "Are you legally authorized to work outside the United States?",
    "Are you authorized to work in the United States or Brazil?",
    "Are you authorized to work in the United States, Brazil and Chile?",
    "Our United States team is hiring. Do you have the right to work?",
    "Do you hold a visa for travel to the United States?",
    "Are you authorized to work in the United States Virgin Islands?",
    "Are you authorized to work for our United States customers?",
    "Are you eligible to work in the U.S. without sponsorship now or in Mexico?",
    "Are you authorized to work in the United States for our Brazil office?",
    "Are you authorized to work where you will be based, and are you authorized to "
    "work in the United States?",
    "Are you authorized to work at the hiring office and, if applicable, "
    "authorized to work in the United States?",
    "Are you authorized to work in Canada or the US?",
    "Are you authorized to work in the United States or elsewhere?",
    "Are you authorized to work in the United States and where you currently live?",
    "Are you authorized to work in the United States Canada?",
])
def test_unknown_country_refuses_ambiguous_labels(paths, details, label):
    question = forms.Question("authorization", label, "text", True)
    assert forms._named_country(label) is None
    with pytest.raises(forms.AnswersError) as error:
        forms.remember(paths[1], question, "Yes")
    assert str(error.value) == (
        "This job does not say which country it is in, so this work permission "
        "answer cannot be saved."
    )
    assert not paths[1].exists()
    assert forms.answer(
        question, write_answers(paths, details),
        {**JOB, "country": None, "city": "Remote"},
    ) is None


def test_permission_answer_for_one_job_is_never_reused(paths, details):
    details["work_authorized_countries"] = []
    question = forms.Question("id", "Do you require sponsorship?", "text", True)
    job = {**JOB, "country": "", "city": "Remote", "job_id": "one"}
    forms.remember(paths[1], question, "Yes", country="Atlantis", job_id="one")
    answers = write_answers(paths, details)
    for country in ("", "Atlantis"):
        assert forms.answer(question, answers, {**job, "country": country}) == (
            forms.Answer("Yes", "saved")
        )
    for other in ({"job_id": "two"}, {"job_id": None}, {"country": "India"}):
        assert forms.answer(question, answers, {**job, **other}) is None
    # A known country still wins, and an ordinary question ignores the job.
    forms.remember(paths[1], question, "No", country="India", job_id="one")
    answers = write_answers(paths, details)
    assert forms.answer(question, answers, JOB).value == "No"
    assert forms.answer(question, answers, job).value == "Yes"
    ordinary = forms.Question("name", "Name pronunciation", "text", True)
    assert forms.question_id(ordinary, job_id="one") == forms.question_id(ordinary)


@pytest.mark.parametrize("change", [
    {"job_id": "two"}, {"job_id": ""}, {"job_id": 1}, {"country": "india"},
])
def test_changed_one_job_record_is_rejected(paths, details, change):
    question = forms.Question("id", "Do you require sponsorship?", "text", True)
    forms.remember(paths[1], question, "Yes", job_id="one")
    saved = json.loads(paths[1].read_text())
    saved[forms.question_id(question, job_id="one")].update(change)
    paths[1].write_text(json.dumps(saved))
    with pytest.raises(forms.AnswersError):
        write_answers(paths, details)


@pytest.mark.parametrize("country", [None, ""])
def test_saved_permission_uses_named_country_when_job_country_unknown(
    paths, details, country,
):
    question = forms.Question("authorization", WORK_PERMISSION, "text", True)
    forms.remember(paths[1], question, "Yes", country=country)
    identity = forms.question_id(question, "United States")
    assert json.loads(paths[1].read_text())[identity]["country"] == "united states"
    answers = write_answers(paths, details)
    for job_country in (None, "", "United States"):
        assert forms.answer(
            question, answers, {**JOB, "country": job_country, "city": "Remote"}
        ) == forms.Answer("Yes", "saved")
    # Brazil is not in the country table: known, so it must not borrow an answer.
    for job_country in ("Canada", "Brazil"):
        assert forms.answer(
            question, answers, {**JOB, "country": job_country}
        ) is None
    with pytest.raises(forms.AnswersError):
        forms.remember(paths[1], question, "No", country="Brazil")
    forms.remember(paths[1], question, "No", country="Canada")
    assert forms.answer(
        question, write_answers(paths, details), {**JOB, "country": "Canada"}
    ) == forms.Answer("No", "saved")
    assert len(json.loads(paths[1].read_text())) == 2


@pytest.mark.parametrize("country", [False, 1, ["USA"]])
def test_named_country_does_not_accept_an_invalid_country_type(paths, country):
    question = forms.Question("authorization", WORK_PERMISSION, "text", True)
    with pytest.raises(forms.AnswersError, match="country"):
        forms.remember(paths[1], question, "Yes", country=country)
    assert not paths[1].exists()


def test_named_country_preserves_legacy_ids_and_saved_records(paths, details):
    question = forms.Question("authorization", WORK_PERMISSION, "text", True)
    identity = "58c5db67512fa50d99fa6d56b143789be2e165155eb967a5f54a81846d8c8301"
    unbound = "76307cba51ff3d7c9f8cd6f05dcbc744342afb3ca976125c033e8784dc67ae2e"
    record = {
        "label": question.label, "kind": "text", "options": [], "value": "No",
    }
    saved = {identity: {**record, "country": "canada"}, unbound: record}
    paths[1].write_text(json.dumps(saved))
    original = paths[1].read_bytes()
    assert forms.question_id(question, "Canada") == identity
    assert forms.question_id(question) == unbound
    answers = write_answers(paths, details)
    assert set(answers.saved) == set(saved)
    assert forms.answer(question, answers, {**JOB, "country": "Canada"}) == (
        forms.Answer("No", "saved")
    )
    assert forms.answer(question, answers, {**JOB, "country": ""}) is None
    assert paths[1].read_bytes() == original
    forms.remember(paths[1], question, "No", country="CA")
    assert json.loads(paths[1].read_text()) == saved


@pytest.mark.parametrize(
    "label,expected",
    [
        *[
            (f"Are you legally authorized to work in {location}?", "Yes")
            for location in (
                "the country in which the job you are applying for is located",
                "the country in which this role is based",
                "the country you are applying to",
                "the country you are applying to work in",
                "the country that this role is based",
                "the country in which this position is based",
            )
        ],
        ("Are you authorized to work in India for any employer?", "Yes"),
        ("Are you authorised to work in India?", "Yes"),
        ("Are you currently authorized to work in India?", "Yes"),
        ("Are you currently legally authorized to work in India?", "Yes"),
        (
            "Will you now or in the future require visa sponsorship for employment "
            "at Example Labs, Inc.?",
            "No",
        ),
        (
            "Will you now or in the future require sponsorship for employment "
            "visa status to work legally for our company?",
            "No",
        ),
        *[
            (
                f"Will you now or in the future require {qualifier}sponsorship to "
                f"work in the country where this {role} is located?",
                "No",
            )
            for qualifier in ("", "any ")
            for role in ("job", "opportunity")
        ],
        (
            "Will you now or in the future require company sponsorship for a visa "
            "or work authorization to work in the country where this role is based?",
            "No",
        ),
        (
            "Will you now or in the future require visa sponsorship for employment "
            "at Another Company?",
            None,
        ),
        (
            "Are you authorized to work in India and do you require sponsorship?",
            None,
        ),
        (
            "Are you authorized to work in India or will you now or in the future "
            "require sponsorship?",
            None,
        ),
        ("Preferred Last Name", "Example"),
    ],
)
def test_more_work_permission_wordings(answers, label, expected):
    question = forms.Question("id", label, "text", True)
    result = forms.answer(question, answers, JOB)
    assert (result.value if result else None) == expected
    if expected in {"Yes", "No"}:
        unauthorized = forms.Answers(
            {**answers.values, "work_authorized_countries": ("United States",)}, {}
        )
        assert forms.answer(question, unauthorized, JOB).value == (
            "No" if expected == "Yes" else "Yes"
        )
    if label == "Preferred Last Name":
        for kind in ("select", "multiselect", "checkbox", "textarea"):
            question = forms.Question("id", label, kind, True, ("Example",))
            assert forms.answer(question, answers, JOB) is None


@pytest.mark.parametrize(
    "text,city",
    [
        ("India - Pune", "pune"),
        ("Pune, Maharashtra, India", "pune"),
        ("Gurgaon, India ", "gurugram"),
        ("New Delhi, India", "delhi"),
        ("Pune, Hyderabad", ""),
        ("Pune or Hyderabad", ""),
        ("Remote - India", "remote"),
        ("India", ""),
        ("", ""),
        (None, ""),
    ],
)
def test_job_city_is_read_only_when_there_is_one(text, city):
    assert forms._job_city({"city": text}) == city


LETTERS = [
    {"for": ["payments", "fintech"], "text": "Payments letter for {company}."},
    {
        "for": ["ai", "llm", "rag"],
        "text": "AI letter for {role}.\n\nYou ask for {skills}.\n\nAsha",
    },
]


@pytest.mark.parametrize(
    "job,expected",
    [
        ({"title": "Backend Engineer, Payments"}, "Payments letter for Example Labs."),
        ({"title": "AI Engineer"}, "AI letter for AI Engineer.\n\nAsha"),
        ({"description": "You will build AI, LLM and RAG features."},
         "AI letter for Backend Engineer.\n\nYou ask for RAG.\n\nAsha"),
        ({"description": "We email customers. Some AI or LLM use."}, "Default letter."),
        ({"title": "Maintenance Engineer"}, "Default letter."),
        ({"title": "AI Engineer | Remote | Full-time",
          "description": "Python, golang and Postgres. Kafka. Ready to go live."},
         "AI letter for AI Engineer.\n\nYou ask for Python, Go, and PostgreSQL."
         "\n\nAsha"),
        ({"title": "AI Engineer", "description": "Ready to go live."},
         "AI letter for AI Engineer.\n\nAsha"),
    ],
)
def test_cover_letter_fits_the_role_and_names_only_own_skills(
    paths, details, job, expected
):
    details["cover_letter"] = "Default letter."
    details["cover_letters"] = LETTERS
    details["skills"] = ["Python", "Go", "PostgreSQL", "RAG"]
    answers = write_answers(paths, details)
    assert forms.cover_letter(answers, {**JOB, **job}) == expected
    q = forms.Question("id", "Cover letter", "textarea", False)
    assert forms.answer(q, answers, {**JOB, **job}).value == expected


@pytest.mark.parametrize(
    "letters",
    ["text", [{"text": "Hello"}], [{"for": [], "text": "Hello"}],
     [{"for": ["ai"], "text": "Hello", "title": "Letter"}],
     [{"for": ["ai"], "text": "Hello {name}"}], [{"for": "ai", "text": "Hello"}]],
)
def test_cover_letters_are_validated(paths, details, letters):
    details["cover_letters"] = letters
    with pytest.raises(forms.AnswersError, match="cover letters"):
        write_answers(paths, details)


@pytest.mark.parametrize("entries", [
    "text", {}, ["text"], [{"text": "Example answer."}],
    [{"for": [], "text": "Example answer."}],
    [{"for": "project", "text": "Example answer."}],
    [{"for": ["!!!"], "text": "Example answer."}],
    [{"for": [None], "text": "Example answer."}],
    [{"for": ["project"], "text": "   "}],
    [{"for": ["project"], "text": 123}],
    [{"for": ["project"], "text": "Example {company}."}],
    [{"for": ["project"], "text": "Example {role}."}],
    [{"for": ["project"], "text": "Example {skills}."}],
    [{"for": ["project"], "text": "Example {unknown}."}],
    [{"for": ["project"], "text": "Example }"}],
    [{"for": ["project"], "text": "Example answer.", "extra": True}],
    [{"for": ["project"], "text": "Example answer.", "title": " "}],
    [{"for": ["project"], "text": "Example answer.", "title": None}],
    [{"for": ["project"], "text": "Example answer.", "title": "x" * 61}],
    [{"title": "Example", "text": "Example answer."}],
])
def test_written_answers_are_validated(paths, details, entries):
    details["written_answers"] = entries
    with pytest.raises(forms.AnswersError, match="written answers"):
        write_answers(paths, details)


@pytest.mark.parametrize("entries", [None, "", [], [
    {"for": ["describe a project"], "text": "Example project answer.\nSecond line."},
], [
    {"title": "x" * 60, "for": ["describe a project"], "text": "Example."},
]])
def test_written_answers_are_optional_and_never_resolve_a_form(paths, details, entries):
    details["written_answers"] = entries
    answers = write_answers(paths, details)
    assert forms.problems(answers) == []
    question = forms.Question("q", "Describe a project", "textarea", True)
    assert forms.answer(question, answers, JOB) is None
    if entries:
        assert answers.values["written_answers"][0]["for"] == ("describe a project",)
        with pytest.raises(TypeError):
            answers.values["written_answers"][0]["text"] = "Changed"


def test_skill_years_accept_other_spellings(paths, details):
    details["skill_years"] = {"PostgreSQL": 1.5}
    answers = write_answers(paths, details)
    q = forms.Question("id", "How many years of Postgres experience do you have?",
                       "text", True)
    assert forms.answer(q, answers, JOB).value == "1.5"


def test_bare_start_date_is_not_answered_from_the_notice_period(paths, details):
    details.update(serving_notice_period=False, notice_period_days=30)
    details.pop("last_working_day", None)
    answers = write_answers(paths, details)
    bare = forms.Question("id", "Start date", "text", True)
    assert forms.answer(bare, answers, JOB) is None
    clear = forms.Question("id", "Earliest start date", "text", True)
    expected = (date.today() + timedelta(days=30)).isoformat()
    assert forms.answer(clear, answers, JOB).value == expected


US_STATUS = (
    "Are you a U.S. citizen or national, U.S. lawful permanent resident, refugee "
    "(as defined under 8 U.S.C. § 1157), or asylee "
    "(as defined under 8 U.S.C. § 1158)?"
)
US_FOLLOWUP = (
    "If no, please identify your most recent country of citizenship or permanent "
    "residency. If yes, select 'N/A'."
)
IMMIGRATION_SUPPORT = (
    "Do you now or will you in the future require employer support to obtain or "
    "maintain the immigration and/or work authorization required to work in India?"
)
GROUP_EMPLOYER = (
    "Have you previously been employed by CoreWeave or a CoreWeave group company?"
)
APPLICATION_CONSENT = (
    "I hereby freely give CoreWeave consent to use and process my personal data "
    "relating to my job application."
)
HYBRID = "Open to hybrid mode of work? (2 days office, 3 days WFH)"
LANGUAGE = "In which language(s) are you fluent (written) other than English?"
YES_NO = ("Yes", "No")


@pytest.mark.parametrize(
    "label,kind,options,changes,job_changes,expected",
    [
        ("Preferred Last Name (if different from legal last name)",
         "text", (), {}, {}, "Example"),
        ("Preferred Last Name (if different from legal last name)",
         "text", (), {"legal_last_name": None}, {}, None),
        (IMMIGRATION_SUPPORT, "select", YES_NO, {}, {}, "No"),
        (IMMIGRATION_SUPPORT, "select", YES_NO,
         {"work_authorized_countries": ["Canada"]}, {}, "Yes"),
        (IMMIGRATION_SUPPORT, "select", YES_NO,
         {}, {"country": "United States"}, "No"),
        (IMMIGRATION_SUPPORT, "select", YES_NO,
         {"work_authorized_countries": None}, {}, None),
        ("Will you now or in the future require sponsorship for employment visa "
         "status (e.g. H1B visa status)?", "select", YES_NO, {}, {}, "No"),
        ("Will you now or in the future require sponsorship for employment visa "
         "status (e.g. H-1B visa status)?", "select", YES_NO, {}, {}, "No"),
        (GROUP_EMPLOYER, "select", YES_NO,
         {"past_employers": ["CoreWeave"]}, {"company": "CoreWeave APAC"}, "Yes"),
        (GROUP_EMPLOYER, "select", YES_NO,
         {"past_employers": []}, {"company": "CoreWeave APAC"}, "No"),
        (GROUP_EMPLOYER, "select", YES_NO,
         {"past_employers": None}, {"company": "CoreWeave APAC"}, None),
        (GROUP_EMPLOYER, "select", YES_NO,
         {"past_employers": ["CoreWeave India"]}, {"company": "CoreWeave"}, "Yes"),
        (GROUP_EMPLOYER, "select", YES_NO,
         {"past_employers": ["CoreWeave India"]}, {"company": "CoreWeave APAC"}, None),
        ("Have you worked here before?", "select", YES_NO,
         {"current_company": "Example Labs India"}, {}, "Yes"),
        ("Expected salary? Please only indicate number in your answer.",
         "text", (), {}, {}, None),
        ("Relevant skills for this job", "text", (),
         {"skills": ["Postgres", "PostgreSQL", "Python"]}, {}, "PostgreSQL, Python"),
        (GROUP_EMPLOYER, "select", YES_NO, {}, {}, None),
        (GROUP_EMPLOYER.replace("a CoreWeave", "a Example Labs"),
         "select", YES_NO, {}, {"company": "CoreWeave APAC"}, None),
        (GROUP_EMPLOYER.replace("a CoreWeave", "a CoreWeave India"),
         "select", YES_NO, {}, {"company": "CoreWeave APAC"}, None),
        ("Have you previously worked at Example Labs?", "checkbox", (),
         {"past_employers": ["Example Labs"]}, {"company": "Example Labs EMEA"}, True),
        ("Have you worked here before?", "checkbox", (),
         {"past_employers": ["Example Labs APAC"]},
         {"company": "Example Labs APAC"}, True),
        ("Have you worked here before?", "checkbox", (),
         {"past_employers": ["Research and Design"]},
         {"company": "Research and Design"}, True),
        ("Have you previously worked at Example Labs?", "checkbox", (),
         {"past_employers": ["Example Labs"]},
         {"company": "Example Labs EMEA, Inc."}, True),
        ("Have you worked here before?", "checkbox", (),
         {"past_employers": ""}, {}, None),
        ("Do you have any first degree/blood relatives working at NICE?",
         "select", YES_NO, {"relatives_at": ["NICE"]}, {"company": "NICE India"},
         None),
        ("Do you have any first degree/blood relatives working at NICE?",
         "select", YES_NO, {"relatives_at": []}, {"company": "NICE India"}, "No"),
        ("Do you have any first degree/blood relatives working at NICE?",
         "select", YES_NO, {"relatives_at": None}, {"company": "NICE India"}, None),
        ("Do you know any current or former employee or consultant of Example Labs "
         "or any of its affiliates?", "select", YES_NO, {}, {}, "Yes"),
        ("Have you previously applied to work at Example Labs?",
         "select", YES_NO, {}, {}, "No"),
        (APPLICATION_CONSENT, "select", YES_NO, {}, {"company": "CoreWeave APAC"}, "Yes"),
        (APPLICATION_CONSENT, "checkbox", (), {}, {"company": "CoreWeave APAC"}, True),
        (APPLICATION_CONSENT, "checkbox", (),
         {"accept_privacy_notice": False}, {"company": "CoreWeave APAC"}, False),
        (APPLICATION_CONSENT, "checkbox", (),
         {"accept_privacy_notice": None}, {"company": "CoreWeave APAC"}, None),
        (APPLICATION_CONSENT, "checkbox", (), {}, {}, None),
        (APPLICATION_CONSENT.replace("CoreWeave", "any third party"),
         "checkbox", (), {}, {"company": "CoreWeave APAC"}, None),
        (APPLICATION_CONSENT.replace("CoreWeave", "Example Labs or Example Co"),
         "checkbox", (), {}, {}, None),
        (APPLICATION_CONSENT.replace("job application", "job application and marketing"),
         "checkbox", (), {}, {}, None),
        ("Privacy", "checkbox", (), {}, {}, True),
        (US_STATUS, "select", YES_NO, {}, {}, "No"),
        (US_STATUS, "checkbox", (), {}, {}, False),
        (US_FOLLOWUP, "text", (),
         {"work_authorized_countries": ["India"]}, {}, "India"),
        (US_FOLLOWUP, "select", ("India", "N/A"),
         {"work_authorized_countries": ["India"]}, {}, "India"),
        (US_FOLLOWUP, "text", (), {}, {}, None),
        (US_STATUS, "select", YES_NO, {"citizenship": "United States"}, {}, None),
        (US_STATUS, "select", YES_NO,
         {"work_authorized_countries": ["United States"]}, {}, None),
        (US_STATUS, "select", YES_NO, {"work_authorized_countries": []}, {}, None),
        (US_STATUS, "select", YES_NO, {"citizenship": None}, {}, None),
        (US_STATUS, "select", YES_NO, {"citizenship": "Unknown"}, {}, None),
        (US_FOLLOWUP, "text", (), {"citizenship": "United States"}, {}, None),
        (US_FOLLOWUP, "text", (),
         {"work_authorized_countries": ["United States"]}, {}, None),
        (US_FOLLOWUP, "text", (), {"work_authorized_countries": None}, {}, None),
        (US_STATUS.replace("Are you a", "Are you not a"),
         "select", YES_NO, {}, {}, None),
        *[(label, "select", YES_NO, {}, {}, "Yes") for label in (
            "Have you served in the military?",
            "Have you ever served in the military?",
            "Have you served in the armed forces?",
            "Have you ever served in the armed forces?",
        )],
        ("Have you served in the military?", "checkbox", (),
         {"military_service": False}, {}, False),
        ("Have you served in the military?", "checkbox", (),
         {"military_service": None}, {}, None),
        ("Veteran status", "select", ("Yes", "No", "Prefer not to say"),
         {}, {}, "Prefer not to say"),
        *[(label, "select", YES_NO, {}, {}, "No") for label in (
            "Do you hold any other offers?",
            "Do you have any other offers?",
            "Do you have any other job offers?",
            "Do you have any other offers in hand?",
            "Do you have any other job offers in hand?",
            "Are you holding any other offers?",
        )],
        ("Do you hold any other offers?", "checkbox", (),
         {"other_offers": True}, {}, True),
        ("Do you hold any other offers?", "checkbox", (),
         {"other_offers": None}, {}, None),
        *[(label, kind, (), {"current_ctc": 500000, "expected_ctc": 500000}, {},
           "INR 500000 per year")
          for label in (
              "Current Salary", "Current Compensation", "Expected Compensation"
          )
          for kind in ("text", "textarea")],
        ("Current Compensation", "text", (),
         {"share_current_ctc": False}, {}, None),
        ("Expected Compensation", "text", (), {"expected_ctc": None}, {}, None),
        ("Expected Compensation", "text", (), {"expected_ctc": ""}, {}, None),
        ("Expected Compensation", "text", (), {}, {"country": "Canada"}, None),
        ("Expected Compensation", "select", ("500000", "2400000"), {}, {}, None),
        ("Current CTC", "text", (), {}, {}, "1200000"),
        ("Expected CTC", "text", (), {}, {}, "2400000"),
        *[(label, "text", (), {}, {}, None) for label in (
            "Current Compensation per month",
            "Expected monthly salary in INR",
            "Expected salary per month",
            "Expected Compensation in EUR",
            "Expected Compensation in USD",
            "Expected salary in INR",
        )],
        ("Total relevant experience (in Months)", "text", (), {}, {}, "29"),
        ("Total relevant experience (in Years)", "text", (), {}, {}, "2.49"),
        ("Relevant experience in years", "text", (), {}, {}, "2.49"),
        ("Relevant experience in months", "text", (), {}, {}, "29"),
        ("Relevant experience in years", "select", ("1", "2.49", "4"),
         {}, {}, "2.49"),
        ("Relevant experience in months", "select", ("29 years",), {}, {}, None),
        ("Relevant experience in months", "select", ("29", "30"), {}, {}, "29"),
        ("Relevant experience in months", "text", (), {"relevant_years": 0}, {}, "0"),
        ("Relevant experience in years", "text", (),
         {"relevant_years": None}, {}, None),
        ("Relevant experience in months", "text", (),
         {"relevant_years": ""}, {}, None),
        ("Relevant experience in months", "text", (),
         {"relevant_years": 1e308}, {}, None),
        *[(label, "text", (), {}, {}, "Python, Go, PostgreSQL, RAG, Docker")
          for label in (
              "Relevant Skill related to the Job?",
              "Relevant skills (for this job)",
              "Relevant skills (for this role)",
          )],
        ("Relevant Skill related to the Job?", "text", (), {"skills": []}, {}, None),
        ("Relevant Skill related to the Job?", "text", (), {},
         {"description": "Ready to go live."}, None),
        ("Relevant Skill related to the Job?", "textarea", (), {}, {}, None),
        (HYBRID, "checkbox", (), {}, {}, True),
        (HYBRID, "checkbox", (), {"office_days": 1}, {}, None),
        (HYBRID, "checkbox", (), {"office_days": None}, {}, None),
        (HYBRID, "checkbox", (), {"accepted_cities": []}, {}, None),
        (HYBRID, "checkbox", (), {}, {"city": "Pune or Bengaluru"}, None),
        (HYBRID, "checkbox", (), {}, {"city": "Mumbai"}, None),
        ("Are you open to hybrid work?", "checkbox", (), {}, {}, None),
        ("Are you open to hybrid work?", "checkbox", (), {"office_days": 5}, {}, True),
        ("Are you open to hybrid work?", "checkbox", (), {"office_days": 4}, {}, None),
        *[(f"How did you learn about this {noun}", "select",
           ("Company Website", "Referral"), {}, {}, "Company Website")
          for noun in ("position", "job", "role", "opportunity")],
        ("What is your preferred work location?", "select",
         ("New York", "Bengaluru, India", "Open to All"), {}, {}, "Bengaluru, India"),
        ("What is your preferred work location?", "select",
         ("Pune, India", "Bengaluru, India", "Open to All"), {}, {}, None),
        ("What is your preferred work location?", "select",
         ("Bengaluru, Canada", "Open to All"), {}, {}, None),
        ("What is your preferred work location?", "select",
         ("Bengaluru, India", "Open to All"), {"accepted_cities": []}, {}, None),
        ("What is your preferred work location?", "select",
         ("Bengaluru, India", "Portland"), {}, {"country": "United States"}, None),
        ("What is your preferred work location?", "select",
         ("Bengaluru, India", "Mumbai, India"),
         {"accepted_cities": ["Bengaluru, India"]}, {}, "Bengaluru, India"),
        (LANGUAGE, "text", (), {}, {}, "Hindi, French"),
        (LANGUAGE.replace("written", "spoken"), "text", (), {}, {}, "Hindi, French"),
        (LANGUAGE, "select", ("English", "Hindi", "Other"), {}, {}, "Hindi"),
        (LANGUAGE, "select", ("English", "Hindustani", "Other"), {}, {}, "Other"),
        (LANGUAGE, "select", ("Hindi", "French", "Other"), {}, {}, None),
        (LANGUAGE, "select", ("English", "Other"), {}, {}, "Other"),
        (LANGUAGE, "select", ("English", "Hindustani"), {}, {}, None),
        (LANGUAGE, "multiselect", ("English", "Hindi", "Other"),
         {}, {}, ("Hindi", "Other")),
        (LANGUAGE, "multiselect", ("English", "Hindi", "French", "Other"),
         {}, {}, ("Hindi", "French")),
        (LANGUAGE, "multiselect", ("English", "Hindi"), {}, {}, None),
        (LANGUAGE, "multiselect", ("Other",), {}, {}, ("Other",)),
        (LANGUAGE, "text", (), {"languages": ["English"]}, {}, None),
        *[(LANGUAGE, "select", ("English", "Hindi", "Other"),
           {"languages": saved}, {}, None)
          for saved in (["English (UK)"], ["English", "Hindi (basic)"])],
        (LANGUAGE, "text", (), {"languages": None}, {}, None),
        *[(label, "text", (), {}, {}, None) for label in (
            "Have you not served in the military?",
            "Have you served in the military or police?",
            "Do you not hold any other offers?",
            "Do you hold any other offers and accept this one?",
            "Relevant experience in years with Python",
            "Relevant skills for this role and other interests",
            "Are you not open to hybrid work?",
            "Open to hybrid mode of work? (2 days office, 3 days WFH) and travel?",
            "In which language(s) are you not fluent (written) other than English?",
            "How did you learn about this role and why did you apply?",
            "Preferred Last Name (if different from legal last name) and pronouns",
            "Have you previously worked at Example Labs or Example Co?",
            "Do you have any relatives working at Example Co?",
        )],
    ],
)
def test_additional_form_rules(details, label, kind, options, changes, job_changes,
                               expected):
    values = {
        **details,
        "military_service": True,
        "other_offers": False,
        "relevant_years": 2.49,
        "languages": ["English", "Hindi", "French"],
        "skills": ["Python", "Go", "PostgreSQL", "RAG", "Docker", "Rust"],
        "demographic": "decline",
        **changes,
    }
    job = {**JOB, "description": "Python, golang, Postgres, RAG, Docker, Rust.",
           **job_changes}
    question = forms.Question("id", label, kind, True, options)
    result = forms.answer(question, forms.Answers(values, {}), job)
    assert (result.value if result else None) == expected


@pytest.mark.parametrize(
    "key,value,valid",
    [
        ("other_offers", True, True),
        ("other_offers", False, True),
        ("other_offers", "yes", False),
        ("military_service", True, True),
        ("military_service", 1, False),
        *[(key, value, valid)
          for key in ("applied_before_at", "known_people_at")
          for value, valid in (
              ([], True), (["Example Labs"], True), ("No", False),
              ([""], False), ([False], False),
          )],
        ("relevant_years", 0, True),
        ("relevant_years", 2.49, True),
        ("relevant_years", -1, False),
        ("relevant_years", float("inf"), False),
        ("relevant_years", True, False),
        *[(key, value, True)
          for key in ("other_offers", "military_service", "relevant_years",
                      "applied_before_at", "known_people_at")
          for value in (None, "")],
    ],
)
def test_new_profile_keys_are_optional_and_validated(paths, details, key, value, valid):
    details[key] = value
    if valid:
        assert forms.problems(write_answers(paths, details)) == []
    else:
        with pytest.raises(forms.AnswersError, match=key.replace("_", " ")):
            write_answers(paths, details)


@pytest.mark.parametrize(
    "source,label",
    [
        *[("applied_before_at", label) for label in (
            "Have you previously applied to work at Example Labs?",
            "Have you ever applied to Example Labs before?",
            "Have you applied for a job at Example Labs in the past?",
            "Have you previously applied for a position at Example Labs?",
            "Have you ever applied for a role at Example Labs before?",
            "Have you applied with Example Labs before?",
            "Have you applied here before?",
            "Have you previously applied here?",
        )],
        *[("known_people_at", label) for label in (
            "Do you know any current or former employee or consultant of "
            "Example Labs or any of its affiliates?",
            "Do you know anyone who works at Example Labs?",
            "Do you know anyone working at Example Labs?",
            "Do you know anyone employed by Example Labs?",
            "Do you know any employee of Example Labs?",
            "Do you know any employees at Example Labs?",
            "Do you personally know any current employee of Example Labs?",
            "Do you know any current or former employees at Example Labs?",
            "Do you know anyone who works here?",
        )],
    ],
)
@pytest.mark.parametrize(
    "companies,expected",
    [([], "No"), (["Example Labs"], "Yes"), (None, None), ("", None)],
)
def test_application_history_and_known_people_labels(details, source, label,
                                                   companies, expected):
    values = {
        **details,
        "relatives_at": [],
        source: companies,
    }
    question = forms.Question("id", label, "select", True, YES_NO)
    result = forms.answer(question, forms.Answers(values, {}), JOB)
    assert (result.value if result else None) == expected
    if result:
        assert result.source == source


@pytest.mark.parametrize(
    "label",
    [
        "Have you previously applied to work at Other Example?",
        "Have you applied to Example Labs in the last 6 months?",
        "Have you applied to Example Labs before in the last 6 months?",
        "Have you applied for this role before?",
        "Have you applied for this position before?",
        "Have you applied or worked at Example Labs before?",
        "Have you applied to or interviewed at Example Labs?",
        "Have you interviewed at Example Labs before?",
        "Have you not applied here before?",
        "Have you never applied to Example Labs?",
        "Do you know anyone who works at Other Example?",
        "Do you know anyone who does not work at Example Labs?",
        "Do you not know anyone who works here?",
        "Do you know or are related to any employee of Example Labs?",
        "Were you referred by any employee of Example Labs?",
        "Do you know anyone who works here, and if so provide their name?",
        "Name any employee you know at Example Labs",
        "Do you personally know any current employee of Example Labs by name?",
        "Do you know anyone who works at Example Labs or Other Example?",
        "Do you know anyone who works here or at an affiliate?",
        "Do you know any former consultant of Example Labs?",
        "Do you know anyone here?",
        "Privacy and marketing",
        "Privacy consent for marketing",
        "Privacy choices",
    ],
)
def test_history_people_and_privacy_near_misses_stay_unknown(details, label):
    values = {
        **details,
        "applied_before_at": ["Example Labs"],
        "known_people_at": ["Example Labs"],
    }
    question = forms.Question("id", label, "select", True, YES_NO)
    assert forms.answer(question, forms.Answers(values, {}), JOB) is None


@pytest.mark.parametrize(
    "key,value",
    [
        ("known_people_at", ["Example Labs"]),
        ("relatives_at", ["Example Labs"]),
        ("past_employers", ["Example Labs"]),
        ("current_company", "Example Labs"),
    ],
)
def test_known_people_include_relatives_and_colleagues(details, key, value):
    values = {**details, "relatives_at": [], key: value}
    question = forms.Question(
        "id", "Do you know anyone who works here?", "select", True, YES_NO
    )
    assert forms.answer(question, forms.Answers(values, {}), JOB) == forms.Answer(
        "Yes", "known_people_at"
    )
    values.pop("known_people_at")
    assert forms.answer(question, forms.Answers(values, {}), JOB) is None


@pytest.mark.parametrize("source", ["applied_before_at", "known_people_at"])
@pytest.mark.parametrize(
    "saved,company,expected",
    [
        (["Example Labs"], "Example Labs APAC", "Yes"),
        (["Example Labs India"], "Example Labs", "Yes"),
        (["Example Labs India"], "Example Labs India", "Yes"),
        (["Example Labs India"], "Example Labs APAC", None),
        (["Other Example"], "Example Labs", "No"),
        ([], "", None),
    ],
)
def test_history_and_people_reuse_regional_employer_caution(
    details, source, saved, company, expected
):
    label = (
        "Have you previously applied to work at Example Labs?"
        if source == "applied_before_at" else
        "Do you know any current or former employee or consultant of Example Labs "
        "or any of its affiliates?"
    )
    values = {**details, "relatives_at": [], source: saved}
    question = forms.Question("id", label, "select", True, YES_NO)
    result = forms.answer(
        question, forms.Answers(values, {}), {**JOB, "company": company}
    )
    assert (result.value if result else None) == expected


@pytest.mark.parametrize("consent", [True, False, None, ""])
def test_bare_privacy_requires_the_saved_consent(details, consent):
    question = forms.Question("id", " Privacy * ", "checkbox", True)
    result = forms.answer(
        question,
        forms.Answers({**details, "accept_privacy_notice": consent}, {}),
        JOB,
    )
    expected = forms.Answer(consent, "accept_privacy_notice")
    assert result == (expected if isinstance(consent, bool) else None)


@pytest.mark.parametrize("key,label", [
    ("applied_before_at", "Have you applied to {}?"),
    ("known_people_at", "Do you know anyone who works at {}?"),
    ("relatives_at", "Do you have relatives working at {}?"),
    ("past_employers", "Have you worked at {}?"),
])
@pytest.mark.parametrize("saved,company,asked,expected", [
    ("Example Labs APAC", "Example Labs APAC", "Example Labs India", None),
    ("Example Labs India", "Example Labs", "Example Labs APAC", None),
    ("Example Labs India", "Example Labs India", "Example Labs India", "Yes"),
    ("Example Labs", "Example Labs APAC", "Example Labs", "Yes"),
    ("Other Example", "Example Labs APAC", "Example Labs India", "No"),
])
def test_region_named_in_the_question_counts_too(details, key, label, saved, company,
                                                 asked, expected):
    values = {**details, "relatives_at": [], key: [saved]}
    result = forms.answer(
        forms.Question("id", label.format(asked), "select", True, YES_NO),
        forms.Answers(values, {}), {**JOB, "company": company},
    )
    assert (result.value if result else None) == expected


@pytest.mark.parametrize("key", ["relatives_at", "past_employers"])
@pytest.mark.parametrize("known,expected", [([], None), (["Example Labs"], "Yes")])
def test_known_people_is_never_no_while_a_related_list_is_blank(details, key, known,
                                                                expected):
    values = {**details, "relatives_at": [], "known_people_at": known, key: None}
    question = forms.Question(
        "id", "Do you know anyone who works here?", "select", True, YES_NO
    )
    result = forms.answer(question, forms.Answers(values, {}), JOB)
    assert (result.value if result else None) == expected


@pytest.mark.parametrize("label,kind,options,expected", [
    ("Privacy", "select", YES_NO, "Yes"),
    ("Privacy", "text", (), None),
    ("Privacy", "textarea", (), None),
    ("Privacy https://example.com/marketing", "checkbox", (), None),
])
def test_bare_privacy_is_only_a_box_without_a_link(details, label, kind, options,
                                                   expected):
    result = forms.answer(
        forms.Question("id", label, kind, True, options), forms.Answers(details, {}), JOB
    )
    assert (result.value if result else None) == expected


@pytest.mark.parametrize("kind", ["select", "multiselect"])
@pytest.mark.parametrize(
    "options",
    [
        ("A$60000-100000", "A$100000-150000"),
        ("A$ 60000 - 100000", "A$ 100000 - 150000"),
        ("A$60000 - A$100000", "A$100000 - A$150000"),
    ],
)
def test_salary_options_reject_aud_dollar_symbol_for_usd(details, kind, options):
    answers = forms.Answers({**details, "expected_usd": 80000}, {})
    question = forms.Question(
        "id", "Expected annual salary in USD", kind, True, options
    )
    assert forms.answer(question, answers, {**JOB, "country": "United States"}) is None


@pytest.mark.parametrize(
    "saved,company,asked,expected",
    [
        (["CoreWeave APAC"], "CoreWeave APAC", "CoreWeave India", None),
        (["CoreWeave India"], "CoreWeave APAC", "CoreWeave", None),
        (["CoreWeave"], "CoreWeave APAC", "CoreWeave", "Yes"),
    ],
)
def test_group_employer_keeps_regional_entity_check(
    details, saved, company, asked, expected
):
    label = f"Have you previously been employed by {asked} or a {asked} group company?"
    answers = forms.Answers({**details, "past_employers": saved}, {})
    question = forms.Question("id", label, "select", True, YES_NO)
    result = forms.answer(question, answers, {**JOB, "company": company})
    assert (result.value if result else None) == expected


@pytest.mark.parametrize(
    "label",
    [
        "Are you willing to relocate to Bengaluru, no remote?",
        "Are you willing to relocate to Bengaluru, no sponsorship?",
        "Are you willing to relocate to Bengaluru, no assistance?",
    ],
)
def test_relocate_no_rejects_no_condition_tail(details, label):
    answers = forms.Answers({**details, "relocate": False}, {})
    question = forms.Question("id", label, "select", True, YES_NO)
    assert forms.answer(question, answers, JOB) is None


@pytest.mark.parametrize(
    "entity,expected",
    [
        ("Other Co", None),
        ("any third party", None),
        ("Example Labs", True),
    ],
)
def test_data_processing_consent_with_url_checks_employer(details, entity, expected):
    label = (
        f"I hereby freely give {entity} consent to use and process my personal data "
        "relating to my job application. https://otherco.example/privacy"
    )
    answers = forms.Answers({**details, "accept_privacy_notice": True}, {})
    question = forms.Question("id", label, "checkbox", True)
    result = forms.answer(question, answers, JOB)
    assert (result.value if result else None) == expected


@pytest.mark.parametrize(
    "label",
    [
        "During this application process I agree to use only my own words. "
        "I understand that plagiarism, the use of AI or other generated content "
        "will disqualify my application.",
        "We do not permit candidates to use generative AI to draft responses to "
        "our application questions or take-home assignments.\n\n"
        "Application: All written answers must be your own original work.\n"
        "Interviews: For live interviews, the use of AI assistants is prohibited.\n\n"
        "By checking agree, you confirm your responses were not generated by AI.",
        "I agree not to use AI in this interview or take-home assignment.",
        "I agree not to use AI to write my cover letter or during interviews.",
        "I will not use AI in the hiring process.",
        "I agree to use only my own words. I also consent to interview recording.",
        "Do you agree not to use ChatGPT to answer these questions?",
        "No outside tools are allowed in this application. "
        "This includes, but is not limited to, AI tools.",
        "My application was written in my own words.",
        "I certify I have not used generative AI in my cover letter.",
        "Using AI to fabricate experience is misconduct. "
        "Do not use AI to write your application.",
        "Do you agree not to use AI for this assessment?",
        "I agree not to use AI to complete my coding challenge.",
        "Please confirm you did not use an LLM for your application.",
        "I agree not to use AI for my interview; my application is my own work.",
        "All written application answers must be your own original work.",
        "The cover letter must be entirely your original writing.",
        "The applicant's own words must be used in the take-home.",
        "AI will not be used for evaluation of my take-home assignment.",
        "Using AI to fabricate work history is not allowed; "
        "your application answers must be your own work.",
        "Using AI to fabricate experience is misconduct; "
        "no AI may write this application.",
        "I confirm that this application was written without\nAI assistance.",
    ],
)
def test_ai_application_and_mixed_declarations_stay_blocked(answers, paths, label):
    question = forms.Question("id", label, "select", True, ("Yes", "No"))
    assert forms.blocked(question)
    assert not forms.employer_bound(question)
    assert forms.answer(question, answers, JOB) is None
    with pytest.raises(forms.AnswersError):
        forms.remember(paths[1], question, "Yes", company="Example Labs")


@pytest.mark.parametrize(
    "label",
    [
        "By submitting my application, I represent and warrant that all "
        "information provided is true, complete, and accurate and does not "
        "misrepresent any material facts. I understand that using AI to "
        "fabricate or misrepresent my identity, work experience, skills, or "
        "qualifications will result in immediate disqualification.",
        "I acknowledge and consent to the use of AI-powered recording tools "
        "during my interview for identity verification. AI will not be used "
        "for evaluation or to make hiring decisions. My data will be handled "
        "in accordance with Example Labs's Data Privacy Policy.",
        "To ensure a fair assessment, Example Labs prohibits the use of "
        "unauthorized outside assistance during the interview process. This "
        "includes, but is not limited to, artificial intelligence (AI) tools, "
        "generative software, or third-party resources. By submitting this "
        "application, you acknowledge and agree to adhere to these guidelines.",
        "Do you agree not to utilize AI in any interview activities in the "
        "hiring process with Example Labs unless specifically requested by "
        "the Recruiter or Hiring Manager?",
        "The interview may be recorded in various formats, including audio, "
        "video, and/or transcript, and reviewed by Example Labs's hiring team "
        "for internal evaluation purposes only.",
        "A Note on AI in the Hiring Process: Example Labs may use Artificial "
        "Intelligence (AI)-powered tools during the hiring process. Final "
        "hiring decisions are made by human interviewers. Opting out will not "
        "negatively affect your candidacy.",
        "Do you consent to us recording or transcribing your interview?",
        "I understand that AI may be used during the hiring process to "
        "summarize interviews.",
        "I acknowledge that this company uses AI in hiring. "
        "I accept the privacy notice.",
        "We use AI to evaluate candidates during hiring.",
        "I agree to the employer using AI in hiring.",
        "Using AI to fabricate or misrepresent qualifications is not allowed.",
        "Do not use AI to fabricate experience.",
        "ChatGPT is prohibited during interviews.",
        "Outside help is not allowed during interviews.",
        "I agree not to use live coaching during interviews.",
        "I agree to answer interview questions without AI.",
        "AI is not allowed in interview answers.",
        "Will you allow us to record your interview?",
        "Are you comfortable with us transcribing your interview?",
    ],
)
def test_employer_bound_ai_and_recording_terms_ask_once_per_employer(
    paths, details, label
):
    question = forms.Question("id", label, "select", True, ("I agree", "I disagree"))
    assert forms.blocked(question) is None
    assert forms.employer_bound(question) is True
    answers = write_answers(paths, details)
    # Never answered by privacy/consent/marketing rules or without a company.
    assert forms.answer(question, answers, JOB) is None
    assert forms.answer(question, answers, {**JOB, "company": ""}) is None
    # Saved answer applies only to the normalized same employer.
    assert forms.question_id(question, "India", "Example Labs Inc.") == (
        forms.question_id(question, "India", "example labs")
    )
    assert forms.question_id(question, "India", "Example Labs") != (
        forms.question_id(question, "India", "Other Labs")
    )
    forms.remember(paths[1], question, "I agree", company="Example Labs Inc.")
    answers = write_answers(paths, details)
    assert forms.answer(question, answers, JOB) == forms.Answer("I agree", "saved")
    assert forms.answer(question, answers, {**JOB, "company": "Other Labs"}) is None
    assert forms.answer(question, answers, {**JOB, "company": ""}) is None
    with pytest.raises(forms.AnswersError, match="company"):
        forms.remember(paths[1], question, "I agree")


@pytest.mark.parametrize(
    "label,options",
    [
        ("How many years of experience do you have using AI tools?", ()),
        ("How would you rate your familiarity with artificial intelligence?", ()),
        (
            "Do you have at least 6 months of experience using AI-assisted "
            "development tools?",
            ("Yes", "No"),
        ),
        ("How did you hear about us?", ("Careers Site", "AI Search")),
        ("AI Search", ()),
        ("I accept the privacy notice", ("Yes", "No")),
        ("Have you recorded an interview before?", ("Yes", "No")),
    ],
)
def test_ai_skills_sources_and_privacy_are_not_employer_bound(label, options):
    question = forms.Question(
        "id", label, "select" if options else "text", True, options
    )
    assert forms.blocked(question) is None
    assert forms.employer_bound(question) is False
    assert forms.question_id(question, "India", "Example Labs") == (
        forms.question_id(question, "India", "Other Labs")
    )


@pytest.mark.parametrize("company", [None, "", "   ", "!!!", "Inc."])
def test_read_saved_ignores_old_ai_and_companyless_records(paths, details, company):
    old_ai = forms.Question(
        "old-ai",
        "During this application process I agree to use only my own words. "
        "The use of AI will disqualify my application.",
        "select",
        True,
        ("Yes", "No"),
    )
    employer_q = forms.Question(
        "rec",
        "The interview may be recorded in audio, video, or transcript.",
        "select",
        True,
        ("I agree", "I disagree"),
    )
    ordinary = forms.Question("ord", "Name pronunciation", "text", True)
    saved = {
        forms.question_id(old_ai): {
            "label": old_ai.label,
            "kind": old_ai.kind,
            "options": list(old_ai.options),
            "value": "Yes",
        },
        forms.question_id(employer_q): {
            "label": employer_q.label,
            "kind": employer_q.kind,
            "options": list(employer_q.options),
            "value": "I agree",
        },
        forms.question_id(ordinary): {
            "label": ordinary.label,
            "kind": ordinary.kind,
            "options": list(ordinary.options),
            "value": "AH-sha",
        },
    }
    if company is not None:
        saved[forms.question_id(employer_q)]["company"] = company
    paths[1].write_text(json.dumps(saved), encoding="utf-8")
    loaded = write_answers(paths, details)
    assert forms.answer(ordinary, loaded, JOB) == forms.Answer("AH-sha", "saved")
    assert forms.answer(old_ai, loaded, JOB) is None
    assert forms.answer(employer_q, loaded, JOB) is None
    # Sensitive-data records still raise.
    sensitive = forms.Question("pan", "PAN number", "text", True)
    saved[forms.question_id(sensitive)] = {
        "label": sensitive.label,
        "kind": sensitive.kind,
        "options": [],
        "value": "ABCDE1234F",
    }
    paths[1].write_text(json.dumps(saved), encoding="utf-8")
    with pytest.raises(forms.AnswersError):
        write_answers(paths, details)


@pytest.mark.parametrize("company", [None, "", "   ", "!!!", "Inc."])
def test_employer_bound_unknown_company_cannot_answer_or_save(paths, details, company):
    question = forms.Question(
        "recording", "Do you consent to recording your interview?", "checkbox", True
    )
    forms.remember(paths[1], question, False, company="Example Labs")
    answers = write_answers(paths, details)
    assert forms.answer(question, answers, {**JOB, "company": company}) is None
    with pytest.raises(forms.AnswersError, match="company"):
        forms.remember(paths[1], question, True, company=company)
    assert forms.answer(question, answers, JOB) == forms.Answer(False, "saved")


def test_read_saved_rejects_company_on_ordinary_or_mismatched_record(paths, details):
    ordinary = forms.Question("ord", "Name pronunciation", "text", True)
    saved = {
        forms.question_id(ordinary): {
            "label": ordinary.label,
            "kind": ordinary.kind,
            "options": [],
            "value": "AH-sha",
            "company": "example labs",
        }
    }
    paths[1].write_text(json.dumps(saved), encoding="utf-8")
    with pytest.raises(forms.AnswersError):
        write_answers(paths, details)
    employer_q = forms.Question(
        "rec",
        "Do you consent to us recording your interview?",
        "select",
        True,
        ("Yes", "No"),
    )
    saved = {
        forms.question_id(employer_q, "", "Example Labs"): {
            "label": employer_q.label,
            "kind": employer_q.kind,
            "options": ["Yes", "No"],
            "value": "Yes",
            "company": "other labs",
        }
    }
    paths[1].write_text(json.dumps(saved), encoding="utf-8")
    with pytest.raises(forms.AnswersError):
        write_answers(paths, details)


HELP = "Python APIs. We offer relocation assistance."
MOVE = "Are you willing to relocate"
NEED = "Will you need relocation assistance?"
LONDON = {"city": "London, United Kingdom", "country": ""}


@pytest.mark.parametrize(
    ("label", "job", "expected"),
    [
        (f"{MOVE}?", {"city": "Salem"}, "Yes"),
        (f"{MOVE}?", {"city": "Pune; Kochi"}, "Yes"),
        (f"{MOVE} to Salem?", {"city": "Salem"}, "Yes"),
        (f"{MOVE} to Mumbai?", {"city": "Kochi"}, "Yes"),
        (f"{MOVE} to Berlin?", {"city": "Salem"}, None),
        ("Are you open to hybrid work?", {"city": "Salem"}, "Yes"),
        (NEED, {"city": "Salem"}, "No"),
        (f"{MOVE}?", {"city": "Salem, Tamil Nadu, India", "country": ""}, "Yes"),
        (f"{MOVE} to Mumbai this week?", {"city": "Kochi"}, None),
        (f"{MOVE}?", {"city": "Salem", "country": "", "description": HELP}, None),
        (f"{MOVE}?", {**LONDON, "description": HELP}, "Yes"),
        (f"{MOVE} to London?", {**LONDON, "description": HELP}, "Yes"),
        (f"{MOVE} to Paris?", {**LONDON, "description": HELP}, None),
        (NEED, {**LONDON, "description": HELP}, "Yes"),
        (f"{MOVE}?", {**LONDON, "description": "Must relocate."}, None),
        (NEED, {**LONDON, "description": "No relocation assistance."}, None),
        (f"{MOVE}?", {"city": "Remote", "country": "", "description": HELP}, None),
        ("Are you comfortable working remotely?", {}, "Yes"),
    ],
)
def test_reach_answers(details, label, job, expected):
    question = forms.Question("id", label, "select", True, ("Yes", "No"))
    reach = {
        "relocate_anywhere_in_india": True,
        "relocate_abroad_with_help": True,
        "remote_work": True,
        "office_days": 5,
    }
    found = forms.answer(question, forms.Answers({**details, **reach}, {}), JOB | job)
    assert (found and found.value) == expected
    # Without the owner's choice, only the listed cities count.
    plain = forms.answer(question, forms.Answers(details, {}), JOB | job)
    assert plain is None or "remote" not in label
    if job:
        assert plain is None


def test_education_block_uses_education_facts_and_only_years(paths, details):
    details |= {"field_of_study": "Information Technology", "study_start_year": 2018}
    answers = write_answers(paths, details)
    start = forms.Question("start-year--0", "Start date year", "text", True)
    end = forms.Question("end-year--0", "End date year", "text", True)
    subject = forms.Question("discipline--0", "Discipline", "text", True)
    assert [forms.answer(q, answers, {}).value for q in (start, end, subject)] == [
        "2018", "2021", "Information Technology",
    ]
    assert forms.about(start) == forms.about(subject) == "Your education"
    other = forms.Question("question_1", "Start date year", "text", True)
    assert forms.about(other) == "" and forms.answer(other, answers, {}) is None
    with pytest.raises(forms.AnswersError):
        forms.remember(paths[1], start, "2027-01-30")
    # Saved from a wrong suggestion before years were checked: the fact is used.
    forms.remember(paths[1], other, "2027-01-30")
    assert forms.answer(start, forms.load(*paths), {}).value == "2018"
