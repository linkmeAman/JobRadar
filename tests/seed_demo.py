"""Fill a new database with deterministic invented demo data."""

from __future__ import annotations

import hashlib
import json
import random
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from job_radar import automations, dedupe, funnel, market, storage
from job_radar.web import server

SOURCES = "linkedin indeed hirist cutshort ats:acme remoteok".split()
CITIES = dict(zip("bengaluru pune mumbai chennai gurugram kolkata".split(),
                  "karnataka maharashtra maharashtra tamil-nadu haryana west-bengal".split()))
SKILLS = "python postgresql docker aws kubernetes fastapi redis go kafka".split()
TITLES = ("Python Backend Engineer|Backend Engineer|Platform Engineer|API Engineer|"
          "Golang Backend Engineer|Senior Backend Engineer").split("|")
COMPANIES = [f"{a} {b}" for a in "Larkspur Quilonix Bramblex Zentrava Kestrelio Nimbusly".split()
             for b in "Systems Labs Works Cloud Analytics Foundry".split()]
PEOPLE = "Asha Sample|Vikram Example|Neha Demo|Rohan Placeholder|Priya Sample".split("|")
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
        desc = _description(company, title, city, skills, rng.choice(PEOPLE)) if i in described else None
        low = rng.randrange(900000, 2600000, 50000) if rng.random() < 0.45 else None
        high = low + rng.randrange(200000, 900000, 50000) if low else None
        opp = f"fit {rng.randint(55, 95)}/100, direct source" + (", salary listed" if low else "")
        rows.append({
            "title": title, "company": company, "site": site, "description": desc,
            "job_url": f"https://jobs.example.com/{site.replace(':', '-')}/{i:03d}",
            "city": city, "state": state, "country": "india", "is_remote": remote,
            "date_posted": (seen - timedelta(days=rng.randint(0, 5))).isoformat(),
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
    finally:
        connection.close()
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
    assert (page["total"], today["total"], pending["total"]) == (400, 60, 6)
    assert (len(run_rows), len(source_rows), metrics["applications"]) == (30, 6, 25)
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
