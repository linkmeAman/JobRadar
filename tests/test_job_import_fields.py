"""Table-driven tests for reading job fields from plain text (invented samples)."""

from __future__ import annotations

from datetime import date

import pytest

from job_radar import job_import

LINKEDIN_NEW = """Acme Labs
Backend Engineer (Python)
Pune, Maharashtra, India - 2 weeks ago - Over 100 applicants
Promoted by hirer - Responses managed off Linkedin
OHybrid UO Full-time
Easy Apply) Save
About the job
Acme Labs builds payment tools for small shops. We ate looking for a backend
engineer with 3+ years of experience in Python, FastAPI and PostgreSQL.
+ Docker, Kubernetes and AWS
Send your CV to jobs@acmelabs.example"""
LINKEDIN_PHONE = """9:41 5G 829%
Acme Labs
Backend Engineer
Bengaluru, Karnataka, India - 3 days ago -
47 applicants
Remote - Full-time - Mid-Senior level
51-200 employees - Software Development
About the job
Minimum 4 years of experience with Docker, Kafka and Redis."""
LINKEDIN_OLD = """Python Developer
Northwind Systems - Hyderabad, Telangana, India (On-site)
Reposted 5 days ago « 212 applicants
%12,00,000/yr - €18,00,000/yr - Full-time - Associate
About the job
Work with Django, Celery and MySQL. 2-4 years of experience."""
LINKEDIN_POST = """Priya Raman
HR Manager at Acme Labs
2d - Edited
We're hiring a Backend Engineer at Bluefin Systems!
Location: Pune (Hybrid)
Experience: 4+ years
Skills: Python, Django, AWS, Redis
Send your resume to priya@bluefin.example
#hiring #python #backend"""
WHATSAPP = """[12/12/26, 10:31 AM] Placement Group: *Urgent Hiring* 🚀
🏢 *Company:* Kestrel Payments Pvt Ltd
💼 *Role:* Golang Developer
📍 Location: Bangalore
🎓 Experience: 2-5 yrs
🔗 Apply here: https://kestrel.example/jobs/741?utm_source=wa
Join our group for more jobs: https://chat.whatsapp.com/AbCdEf"""
TELEGRAM = """𝗠𝗮𝗿𝗶𝗴𝗼𝗹𝗱 𝗛𝗲𝗮𝗹𝘁𝗵 is hiring for Software Engineer
Batch: 2024/2025
Salary: 12 LPA
📍 Pune
Apply Link
https://jobs.lever.co/marigold/8f2c
Follow us: https://t.me/jobs_channel"""
POSTER = """ACME LABS
WE ARE HIRING
BACKEND ENGINEER
Location: Pune, India
Experience: 3+ years
Skills: Python, FastAPI, PostgreSQL, Docker
Send your CV to
careers@acmelabs.example"""
EMAIL = """From: Dev Menon <dev@tidewater.example>
Subject: Fwd: Platform Engineer role at Tidewater Analytics
Hi,

I came across your profile and we have an opening. The work is on Kubernetes
and Terraform, 3 to 6 years of experience, based out of Chennai.
Details: https://tidewater.example/careers/platform-engineer-17"""
MARKDOWN = """# Senior Python Developer

| Company | Fernwood Tech |
| Location | Remote (India) |

**Experience:** 5+ years
Apply: [form](https://forms.gle/abc123)

## Role
Build APIs with FastAPI."""
ONE_LINE = (
    "Role: API Engineer | Company: Cobalt Works | Location: Noida | Exp: 3 yrs"
    " | Apply: hr@cobalt.example"
)
JOIN = "Join Pinecrest Robotics as a Python Engineer in Hyderabad. Mail cv@pinecrest.example"
WRAPPED = """Orchid Cloud is currently looking for a Site
Reliability Engineer to join our team in Gurgaon."""
AT_A_CITY = "Hiring Backend Developer at Bangalore. Immediate joiners. 3 years experience."
UNKNOWN = "Good morning everyone, please find the attached holiday list for next year."
OUR_CLIENT = "Our client is hiring a Java Developer in Mumbai. Contact ravi@talent.example"

SAMPLES = {
    "linkedin": (LINKEDIN_NEW, "Backend Engineer (Python)", "Acme Labs", "Pune", "", 3),
    "linkedin-phone": (
        LINKEDIN_PHONE, "Backend Engineer", "Acme Labs", "Bengaluru", "", 4,
    ),
    "linkedin-old": (
        LINKEDIN_OLD, "Python Developer", "Northwind Systems", "Hyderabad", "", 4,
    ),
    "linkedin-post": (
        LINKEDIN_POST, "Backend Engineer", "Bluefin Systems", "Pune (Hybrid)", "", 4,
    ),
    "whatsapp": (
        WHATSAPP, "Golang Developer", "Kestrel Payments Pvt Ltd", "Bangalore",
        "https://kestrel.example/jobs/741?utm_source=wa", 5,
    ),
    "telegram": (
        TELEGRAM, "Software Engineer", "Marigold Health", "Pune",
        "https://jobs.lever.co/marigold/8f2c", None,
    ),
    "poster": (POSTER, "BACKEND ENGINEER", "", "Pune, India", "", 3),
    "email": (
        EMAIL, "Platform Engineer", "Tidewater Analytics", "Chennai",
        "https://tidewater.example/careers/platform-engineer-17", 6,
    ),
    "markdown": (
        MARKDOWN, "Senior Python Developer", "Fernwood Tech", "Remote (India)",
        "https://forms.gle/abc123", 5,
    ),
    "one-line": (ONE_LINE, "API Engineer", "Cobalt Works", "Noida", "", 3),
    "join": (JOIN, "Python Engineer", "Pinecrest Robotics", "Hyderabad", "", None),
    "wrapped": (
        WRAPPED, "Site Reliability Engineer", "Orchid Cloud", "Gurgaon", "", None,
    ),
    "at-a-city": (AT_A_CITY, "Backend Developer", "", "Bangalore", "", 3),
    "not-a-job": (UNKNOWN, "", "", "", "", None),
    "unnamed-client": (OUR_CLIENT, "Java Developer", "", "Mumbai", "", None),
}


@pytest.mark.parametrize("name", SAMPLES)
def test_reads_what_the_text_states(name: str) -> None:
    text, title, company, location, url, years = SAMPLES[name]
    fields = job_import.read_fields(job_import.tidy_text(text))
    assert (fields["title"], fields["company"], fields["url"]) == (title, company, url)
    assert fields["location"].startswith(location) and bool(fields["location"]) == bool(
        location
    )
    assert fields["required_experience"] == years


def test_reads_emails_and_skills() -> None:
    fields = job_import.read_fields(LINKEDIN_POST)
    assert fields["emails"] == ["priya@bluefin.example"]
    assert fields["skills"] == ["python", "django", "redis", "aws"]


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("careers.acme.example/jobs/7.", "https://careers.acme.example/jobs/7"),
        (
            "https://in.linkedin.com/jobs/view/backend-engineer-at-acme-4012345678/?x=1",
            "https://www.linkedin.com/jobs/view/4012345678",
        ),
        (
            "https://www.linkedin.com/jobs/collections/recommended/?currentJobId=4012345678",
            "https://www.linkedin.com/jobs/view/4012345678",
        ),
        ("javascript:alert(1)", ""),
        ("ftp://acme.example/x", ""),
        ("https://user:pw@acme.example/x", ""),
        ("http://localhost/x", ""),
    ],
)
def test_clean_url(value: str, expected: str) -> None:
    assert job_import.clean_url(value) == expected


def test_split_needs_two_full_jobs() -> None:
    jobs = """# December openings
Shared by a friend.

## Backend Engineer
Company: Acme Labs
Location: Pune

### What the engineer does
Builds APIs.

## 2. Data Engineer
Company: Bluefin
Apply: data@bluefin.example
"""
    parts = job_import.split_jobs(jobs)
    assert len(parts) == 2
    assert "Builds APIs." in parts[0]
    assert job_import.read_fields(parts[1])["company"] == "Bluefin"
    assert job_import.split_jobs(MARKDOWN) == [MARKDOWN]
    labelled = "Role: Go Developer\nCompany: A1\nLocation: Pune\n\n" * 2
    assert len(job_import.split_jobs(labelled)) == 2


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Pune - 2 weeks ago - 10 applicants", date(2026, 12, 13)),
        ("Posted on: 20 Dec 2026", date(2026, 12, 20)),
        ("Posted: 2026-12-01", date(2026, 12, 1)),
        ("Posted: 2027-05-01", date(2026, 12, 27)),
        ("5 hours ago", date(2026, 12, 27)),
        ("Backend Engineer", date(2026, 12, 27)),
    ],
)
def test_posted_date(text: str, expected: date) -> None:
    assert job_import.posted_date(text, date(2026, 12, 27)) == expected


def test_picture_text_loses_logo_marks_and_keeps_wrapped_links() -> None:
    text = (
        "b Orbitnest Technologies\n» Fernleaf Labs\n’ Pune\nA Backend Engineer\n(Remote)\n"
        "Apply: https://quillstack.example/careers/golang-\ndev\n"
        "https://quillstack.example/jobs/\nor mail us\n"
    )
    assert job_import._repair_ocr(text) == (
        "Orbitnest Technologies\nFernleaf Labs\nPune\nA Backend Engineer\n(Remote)\n"
        "Apply: https://quillstack.example/careers/golang-dev\n"
        "https://quillstack.example/jobs/\nor mail us\n"
    )
