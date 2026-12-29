"""Fill a new folder with deterministic invented demo data for every page."""

from __future__ import annotations

import hashlib
import json
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import yaml

from job_radar import (
    auto_apply,
    automations,
    dedupe,
    document_library,
    funnel,
    job_import,
    market,
    resume_builder,
    storage,
)
from job_radar.web import server

SOURCES = "linkedin indeed hirist cutshort ats:greenhouse remoteok".split()
CITIES = dict(zip("bengaluru pune mumbai chennai gurugram kolkata".split(),
                  "karnataka maharashtra maharashtra tamil-nadu haryana west-bengal".split()))
SKILLS = "python postgresql docker aws kubernetes fastapi redis go kafka".split()
TITLES = ("Python Backend Engineer|Backend Engineer|Platform Engineer|API Engineer|"
          "Golang Backend Engineer|Senior Backend Engineer").split("|")
COMPANIES = [f"{a} {b}" for a in "Larkspur Quilonix Bramblex Zentrava Kestrelio Nimbusly".split()
             for b in "Systems Labs Works Cloud Analytics Foundry".split()]
PEOPLE = "Asha Sample|Vikram Example|Neha Demo|Rohan Placeholder|Priya Sample".split("|")
FACTS = Path(__file__).resolve().parents[1] / "docs/resume-facts.example.yaml"
ANSWERS = {
    "legal_first_name": "Ada", "legal_last_name": "Lovelace", "preferred_name": "Ada",
    "email": "ada@example.test", "phone": "+919000000000", "city": "Pune",
    "state": "Maharashtra", "postal_code": "411001", "address_line": "1 Example Street",
    "country": "India", "linkedin": "https://linkedin.com/in/ada-example",
    "current_company": "Example Payments", "current_title": "Backend Engineer",
    "current_start": "2022-07-01", "total_years": 4, "notice_period_days": 30,
    "shorten_notice": False, "current_ctc": 1000000, "share_current_ctc": False,
    "expected_ctc": 1500000, "expected_usd": 30000, "degree": "B.Tech",
    "college": "Example Institute", "graduation_year": 2022,
    "skill_years": {"Python": 4, "PostgreSQL": 4, "Docker": 3},
    "citizenship": "India", "work_authorized_countries": ["India"], "over_18": True,
    "relocate": True, "accepted_cities": ["Pune", "Bengaluru"], "office_days": 3,
    "accept_privacy_notice": True, "resume_path": "resumes/resume.pdf",
    "cover_letter": "Hello {company} team,\n\nI am applying for the {role} role.",
}
QUESTIONS = [
    {"key": key, "label": label, "kind": kind, "required": True, "options": options}
    for key, label, kind, options in (
        ("first", "First Name", "text", []), ("last", "Last Name", "text", []),
        ("email", "Email", "text", []), ("phone", "Phone", "text", []),
        ("notice", "What is your notice period?", "text", []),
        ("age", "Are you at least 18 years old?", "select", ["Yes", "No"]),
        ("scale", "What is the largest system you have worked on?", "textarea", []),
        ("oncall", "Are you comfortable with an on-call rotation?", "select", ["Yes", "No"]),
    )
]
SENT = list(zip((q["label"] for q in QUESTIONS), (
    "Ada", "Lovelace", "ada@example.test", "+919000000000", "30 days", "Yes")))
PASTED = """Backend Engineer
Company: Larkspur Studio
Location: Pune, India
Experience: 3 to 5 years

We are hiring a Backend Engineer for our Pune team. You will build Python and
FastAPI services, own PostgreSQL data models and run them on Docker and AWS.
"""
STATUSES = "submitted recruiter_screen technical_interview rejected ghosted".split()

def _description(company, title, city, skills, person):
    one, two, three, four, five = skills
    text = (
        f"About {company}\n"
        f"{company} builds practical software for growing Indian businesses. "
        f"We are hiring a {title} for our {city} team.\n"
        f"What you will do:\n- Build services with {one} and {two}.\n"
        f"- Own APIs and background jobs on {three} and {four}.\n"
        "- Work with product, design and support to shape features.\n- Improve tests, "
        "monitoring and deployment safety.\n- Review code and help teammates grow.\n"
        f"Requirements:\n- 3+ years of hands-on experience with {one} and {two}.\n"
        f"- Working knowledge of {three}, {four} and modern testing.\n"
        "- Strong communication and comfort owning work end to end.\n- Experience with system design and production debugging.\n"
        f"Nice to have:\n- Exposure to {five} or cloud infrastructure.\n- Experience in a product company or early-stage startup.\n"
        "Benefits:\n- Flexible hours and a remote-friendly team.\n- Annual learning budget and family health cover.\n"
        "- Pair with engineers on design reviews and incident learning.\n- Keep documentation current and share lessons with the team.\n"
        f"Contact {person} at {person.split()[0].lower()}."
        f"{company.split()[0].lower()}@example.com to apply.\n"
    )
    assert 1000 <= len(text) <= 4000
    return text

def _rows(rng, now):
    described = set(rng.sample(range(400), 320))
    rows = []
    for i in range(400):
        site = SOURCES[i % 6]
        company, title = rng.choice(COMPANIES), rng.choice(TITLES)
        remote = int(rng.random() < 0.3)
        city = "remote" if remote else rng.choice(tuple(CITIES))
        state = "india" if remote else CITIES[city]
        seen = now - timedelta(hours=(rng.uniform(1, 132) if i < 60 else rng.uniform(192, 696)))
        skills = [market.display_name(t) for t in rng.sample(SKILLS, 5)]
        desc = _description(company, title, city.title(), skills, rng.choice(PEOPLE)) if i in described else None
        low = rng.randrange(900000, 2600000, 50000) if rng.random() < 0.45 else None
        high = low + rng.randrange(200000, 900000, 50000) if low else None
        opp = f"fit {rng.randint(55, 95)}/100, direct source" + (", salary listed" if low else "")
        url = f"https://jobs.example.com/{site}/{i:03d}"
        posted = seen - timedelta(days=rng.randint(0, 5))
        if site == "ats:greenhouse":
            url = f"https://job-boards.greenhouse.io/demo-example/jobs/{i:03d}"
            if i < 60:
                seen = posted = now - timedelta(hours=1 + i)
                desc = desc or _description(company, title, city.title(), skills, PEOPLE[0])
        rows.append({
            "title": title, "company": company, "site": site, "description": desc,
            "job_url": url,
            "city": city.title(), "state": state, "country": "india", "is_remote": remote,
            "date_posted": posted.isoformat(),
            "min_amount": low, "max_amount": high, "currency": "INR" if low else None,
            "matched": True, "country_eligible": True, "country_eligibility": "india",
            "required_experience": rng.randint(1, 8), "match_score": rng.randint(55, 96),
            "match_reasons": ", ".join(rng.sample(("python", "backend", "india",
                "docker", "remote", "api"), 3)),
            "opportunity_score": rng.randint(55, 95), "opportunity_reasons": opp,
            "applicants": rng.randint(5, 180), "_first_seen_at": seen.isoformat()})
    return rows

def _insert(connection, table, columns, rows):
    marks = ",".join("?" * len(columns.split(",")))
    connection.executemany(f"INSERT INTO {table} ({columns}) VALUES ({marks})", rows)

def _seed_forms(connection, config, ids, now):
    """Automatic applications in every state the dashboard shows."""
    results = [("confirmed", "", 6), ("confirmed", "", 6),
               ("skipped", "Unknown answer: What is the largest system you have worked on?", 8),
               ("unsure", "Submit was pressed but no confirmation page appeared", 6),
               ("confirmed", "", 6)]
    for number, (job_id, (status, reason, asked)) in enumerate(zip(ids, results)):
        at = (now - timedelta(minutes=25 + number * 170)).isoformat()
        missing = QUESTIONS[6:asked]
        _insert(connection, "form_runs",
                "job_id,system,form_url,status,reason,questions,attempts,created_at,updated_at,sent_at",
                [(job_id, "greenhouse", "https://job-boards.greenhouse.io/demo-example", status,
                  reason, json.dumps(missing), 1, at, at, None if missing else at)])
        auto_apply._write_private(auto_apply._asked_path(config, job_id), QUESTIONS[:asked])
        if not missing:
            auto_apply._write_evidence(config, job_id, SENT)
        if status == "confirmed":
            _insert(connection, "application_events",
                    "job_id,event_type,old_status,new_status,occurred_at",
                    [(job_id, "submitted", None, "submitted", at)])
            _insert(connection, "applications",
                    "job_id,applied_at,status,last_contact,channel,resume_version",
                    [(job_id, at, "submitted", at, "cold", "resume.pdf")])

def _seed_files(root):
    """A CV, saved answers and one pasted job, read by the app's own code."""
    resume = root / "resumes" / "resume.pdf"
    resume.parent.mkdir(exist_ok=True)
    (resume.parent / "answers.yaml").write_text(yaml.safe_dump(ANSWERS, sort_keys=False))
    facts = resume_builder.load_facts(FACTS)
    resume_builder.render_pdf(resume_builder.tailor(facts, [], ""), resume)
    document_library.DOCUMENTS_DIR = root / "data" / "documents"
    document = document_library.create_document(
        "Ada Lovelace - Backend Engineer.pdf", resume.read_bytes(), use_as_cv=True)
    document_library.process_document(document["document_id"])
    job_import.process_import(job_import.create_text_import(PASTED)["import_id"])

def _seed(root):
    db_path = root / "data" / "jobs.db"
    if db_path.exists():
        raise SystemExit(f"refusing to overwrite existing database: {db_path}")
    rng, now = random.Random(42), datetime.now(timezone.utc)
    rows = _rows(rng, now)
    frame = market.add_action_scores(pd.DataFrame(rows))
    dedupe.DATABASE_PATH = db_path
    market.persist_evaluated(frame, 1)
    dedupe.filter_new(frame)
    ids = [dedupe.job_id_for(row) for _, row in frame.iterrows()]
    connection = storage.connect(db_path)
    try:
        with connection:
            connection.executemany(
                "UPDATE market_jobs SET first_seen_at=? WHERE job_id=?",
                [(r["_first_seen_at"], j) for r, j in zip(rows, ids)])
            picks = rng.sample(range(60, 400), 31)
            app_indices, saved = picks[:25], picks[25:]
            statuses, apps, events = STATUSES * 5, [], []
            for number, (i, status) in enumerate(zip(app_indices, statuses)):
                first = datetime.fromisoformat(rows[i]["_first_seen_at"])
                applied = min(first + timedelta(hours=rng.randint(2, 36)), now - timedelta(days=1))
                last = (now - timedelta(hours=rng.randint(2, 60)) if number % 2 == 0
                        else applied + timedelta(days=rng.randint(1, 6)))
                last = min(max(last, applied), now)
                events.append((ids[i], "submitted", None, "submitted", applied.isoformat()))
                if status != "submitted":
                    events.append((ids[i], "status_changed", "submitted", status,
                                   last.isoformat()))
                apps.append((ids[i], applied.isoformat(), status, last.isoformat(),
                             rng.choice(("cold", "referral", "recruiter_outreach")),
                             "Backend Engineer - Demo.pdf"))
            _insert(connection, "application_events",
                    "job_id,event_type,old_status,new_status,occurred_at", events)
            _insert(connection, "applications",
                    "job_id,applied_at,status,last_contact,channel,resume_version", apps)
            decided = [(now - timedelta(days=rng.randint(1, 9))).isoformat() for _ in saved]
            triage = [(ids[i], "save", "stack", "Saved for a closer look.", "web", d, d)
                      for i, d in zip(saved, decided)]
            _insert(connection, "job_triage",
                    "job_id,decision,reason,notes,actor,decided_at,updated_at", triage)
            fallback = "python postgresql docker aws kubernetes redis".split()
            kinds = "required required required preferred mentioned preferred".split()
            evidence = "supported supported related missing supported related".split()
            for number, index in enumerate(saved[:2]):
                job_id, packet_id = ids[index], f"demo-packet-{number + 1}"
                terms = [r[0] for r in connection.execute(
                    "SELECT normalized_term FROM job_requirements WHERE job_id=? ORDER BY requirement_id", (job_id,))]
                terms = (terms + [t for t in fallback if t not in terms])[:6]
                created = (now - timedelta(hours=5 + number * 7)).isoformat()
                digest = hashlib.sha256(f"demo {number}".encode()).hexdigest()
                _insert(connection, "application_packets",
                        "packet_id,job_id,status,resume_version,resume_hash,extractor_version,created_at,updated_at",
                        [(packet_id, job_id, "approved" if number else "draft",
                          "Backend Engineer - Demo.pdf", digest,
                          market.EXTRACTOR_VERSION, created, created)])
                items = [(packet_id, term, kinds[pos], evidence[pos],
                          f"Demo resume shows {market.display_name(term)} work."
                          if evidence[pos] != "missing" else "", created)
                         for pos, term in enumerate(terms)]
                _insert(connection, "application_packet_items",
                        "packet_id,normalized_term,requirement_type,evidence_status,evidence_excerpt,updated_at", items)
            base = {p: {"status": "success", "results": rng.randint(0, 20)} for p in SOURCES}
            runs = []
            for run in range(30):
                started = now - timedelta(days=29 - run, hours=rng.uniform(0, 12))
                if run == 29:
                    started = now - timedelta(minutes=9)
                duration, failed = rng.uniform(8, 90), run == 24
                status_json = json.dumps({**base, "remoteok": {"status": "error"}}
                                         if failed else base)
                scraped = rng.randint(15, 60)
                matched = rng.randint(4, min(20, scraped))
                fresh = rng.randint(0, matched)
                runs.append((started.isoformat(),
                    (started + timedelta(seconds=duration)).isoformat(),
                    round(duration, 2), "normal", json.dumps(["backend engineer", "python backend"]),
                    status_json, scraped, matched, fresh, rng.randint(0, fresh),
                    "failed" if failed else "completed", "remoteok timeout" if failed else None))
            _insert(connection, "scrape_runs",
                "started_at,completed_at,duration_seconds,mode,selected_searches,provider_status,scraped_count,matched_count,new_count,pending_count,status,error",
                runs)
            states = [(p, 3 * (p == "remoteok"), int(p == "remoteok"),
                       "degraded" if p == "remoteok" else "healthy",
                       "error" if p == "remoteok" else "success",
                       None if p == "remoteok" else rng.randint(8, 35),
                       (now - timedelta(minutes=i * 5 + 1)).isoformat())
                      for i, p in enumerate(SOURCES)]
            _insert(connection, "provider_state",
                    "provider,consecutive_failures,failure_alert_sent,alert_state,last_status,last_result_count,updated_at", states)
            config = {"auto_apply": {"evidence_path": str(root / "data/application-evidence")}}
            _seed_forms(connection, config, ids[4:60:6], now)
    finally:
        connection.close()
    _seed_files(root)
    rules = [
        {"name": "Backend roles from LinkedIn", "filters": {"sources": ["linkedin"], "min_fit": 9},
         "actions": ["alert", "save"], "enabled": True},
        {"name": "Remote Python roles", "filters": {"skills": ["python"], "work": "remote"},
         "actions": ["alert"], "enabled": False}]
    for rule in rules:
        automations.create(rule)
    page = server.jobs_page()
    today = market.today_page(limit=1, filters={"days": 7})
    pending, run_rows, source_rows = server.unfinished(), server.runs(), server.sources()
    metrics = funnel.metrics()
    assert (page["total"], today["total"], pending["total"]) == (401, 55, 6)
    assert (len(run_rows), len(source_rows), metrics["applications"]) == (30, 6, 28)
    print(f"jobs={page['total']} inbox7d={today['total']} unfinished={pending['total']} "
          f"runs={len(run_rows)} sources={len(source_rows)} "
          f"applications={metrics['applications']} screens={metrics['screens']}")

def main(argv):
    if len(argv) != 2:
        print("usage: python -m tests.seed_demo <folder>", file=sys.stderr)
        return 2
    _seed(Path(argv[1]).expanduser().resolve())
    return 0

if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
