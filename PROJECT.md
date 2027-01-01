# Job Radar Technical Reference

Job Radar is a Python 3.14+ job-search workflow. It combines resume-aligned
discovery with an independent backend/platform market sample, stores every
evaluated listing, prioritizes a daily decision queue, prepares local evidence
packets, and tracks the complete hiring funnel in SQLite.
When enabled, it also submits suitable Greenhouse applications from saved
answers, a resume, and a cover letter without an AI model. Confirmation gates
application recording; unknown answers stop a job. See
[automatic applications](docs/auto-apply.md).

## Runtime flow

```text
resume PDFs
  -> cached role and skill profile
  -> rotating JobSpy searches
  -> scheduled external source adapters
  -> deterministic, optional semantic, and opportunity-quality scoring
-> URL-aware deduplication
-> ranked Telegram notifications
  -> prepared application packets for owner review
  -> application follow-up tracking
  -> run history
```

The process runs to completion every 30 minutes under systemd or the Docker
scheduler. A filesystem lock prevents scheduled and manual runs from
overlapping.

```mermaid
flowchart LR
    timer[systemd timer or Docker scheduler] --> main[job_radar.main]
    main --> resume[Resume profile and search generation]
    main --> sources[JobSpy plus external sources]
    resume --> match[Matching and optional semantic score]
    sources --> match
    match --> db[SQLite dedupe and pending queue]
    db --> market[market trends and Today queue]
    market --> telegram[daily digest and urgent alerts]
    db --> packet[Resume, message, and evidence review]
    packet --> owner[Manual flow: owner approves and submits]
    owner --> apps[application status]
    db --> auto[Saved answers and Greenhouse form]
    auto --> confirmed[Confirmed submission and one Telegram result]
    confirmed --> apps
    telegram --> apps[Application status and reminders]
    main --> history[scrape_runs and health state]
    main --> backup[nightly SQLite backup]
```

## Project structure

```text
main.py                 orchestration and CLI
scraper.py              isolated JobSpy provider calls
sources/                HN, Cutshort, Hirist, ATS, and discovery adapters
scrape_state.py         provider cooldowns, rotation, and run history
backup.py               consistent SQLite backup and retention CLI
resume_profile.py       PDF hashing, extraction, and profile cache
resume_builder.py       verified-facts tailored resume, PDF, and checks
skills.py               single shared skill taxonomy
search_generator.py     resume-derived search generation
matcher.py              deterministic relevance and eligibility rules
semantic.py             optional borderline embedding score
dedupe.py               job identity, delivery state, and feedback
application_tracker.py  Telegram commands and follow-up reminders
application_worker.py    Telegram commands, job imports, run watchdog, heartbeat
market.py                 market storage, local extraction, triage, and trends
application_packets.py    truthful evidence packets and approval gate
auto_apply.py             automatic application selection, controls, and execution
form_answers.py           validated saved answers and deterministic form matching
greenhouse_form.py        Greenhouse browser form and confirmation checks
funnel.py                 stage conversion and cohort analytics
opportunity.py           freshness and direct-source opportunity ranking
notifier.py             Telegram Bot API transport and formatting
emailer.py              HTML alert email over the user's SMTP account
enrich.py               full descriptions for promising listings
run_lock.py             single-instance protection
scheduler.py            Docker scrape and backup loop
web/                    localhost report UI and trigger API
config.yaml             runtime settings and search definitions
deploy/                 scraper, UI, and nightly backup units/timers
tests/                  offline unit and integration tests
docs/                   detailed behavioral and operational reference
data/jobs.db            SQLite state, excluded from Git
data/backups/           timestamped SQLite backups, excluded from Git
```

Docker deployment uses `Dockerfile` and `docker-compose.yml`. The scheduler
and UI containers share the `data/` and read-only `resumes/` mounts.
`JOB_RADAR_RESUME_PATHS` overrides the host-specific resume paths in
`config.yaml` for the container filesystem.

## Job sources

JobSpy providers are called independently so one provider failure does not
discard results from another. Indeed searches require `country_indeed` and
must not combine `hours_old` with both `job_type` and `is_remote`.

External adapters feed the same DataFrame and matching pipeline using the Scrapling framework:

- HN Who's Hiring: Firebase/Algolia JSON API + Scrapling `Adaptor` for comment text HTML parsing (at most every 12 hours).
- Cutshort: JSON embedded in public search pages (at most hourly).
- Hirist: public category page and JSON feed over plain HTTP (at most hourly).
- ATS APIs: 418 shipped company boards plus configured ones, with conditional requests (about every 30 minutes).
- Himalayas, RemoteOK, Jobicy, We Work Remotely: public remote-job feeds (every 1-2 hours).
- Workable: query-free role search pages, two seconds apart (hourly); manual applications.
- ATS discovery: DuckDuckGo site searches for company slugs (disabled; answered with a bot check).

Source attempt times, results, errors, adaptive re-locate events (`scraper_health`), and HTTP 429 cooldowns are persisted.

## Matching

The deterministic matcher evaluates:

- resume roles and skills;
- excluded and seniority-heavy titles;
- required experience;
- remote status and country eligibility;
- stored relevance feedback.

Remote listings with explicit region restrictions are checked against
`matching.allowed_countries`. The configured LinkedIn variants also discover
global remote work plus foreign hybrid roles that explicitly offer relocation
or visa sponsorship; discovery does not override a country-specific work
restriction. Optional semantic scoring applies only to borderline jobs and
adds a bounded bonus.

## Job identity and delivery

The primary identity is `sha256(normalized_job_url)`. Tracking parameters and
URL fragments are removed. Listings without a URL fall back to
`sha256(title + company + site)`.

Older title/company/site identities migrate lazily when the stored URL matches.
Associated feedback and application records migrate with the job ID. Telegram
payloads remain pending until the API accepts them, and undelivered jobs expire
after the configured retention period.

## SQLite state

`data/jobs.db` contains:

- `seen_jobs`: identity, notification payload, delivery, and expiry;
- `job_feedback`: relevant, irrelevant, and applied labels;
- `applications`: application date, status, contact, notes, follow-up/interview
  dates, document versions, and the application-time description snapshot;
- `feedback_events`: append-only relevance history;
- `application_events`: append-only application transition history;
- `dedupe_events`: duplicate detections used by metrics;
- `audit_log`: UI mutation records;
- `form_runs`: automatic application progress, reasons, and sent answers (schema 17);
- `schema_version`: migration version;
- `provider_state`: result state, rate-limit cooldowns, and zero-result streaks;
- `runtime_state`: search/source cursors, Telegram offset, and reminders;
- `scraper_health`: adaptive re-locate and zero-result health event records;
- `scrape_runs`: timing, provider outcomes, counts, errors, and health alerts.

## Telegram

Credentials come only from:

```text
TELEGRAM_BOT_TOKEN
TELEGRAM_CHAT_ID
```

Each job message includes a 12-character ID. Supported commands are:

```text
/help
/today
/saved
/autoapply [on|off]
/alerts
/alerts on|off
/alerts telegram|email on|off
/applied <id>
/contacted <id>
/status <id> <applied|screening|interview|offer|rejected|withdrawn>
```

Job alerts show fit and action-priority context and expose inline buttons for
preparing an application packet, saving, skipping, networking first, recording
an application, opening the listing, and showing fewer similar jobs. Link
previews are disabled for compact cards. Button presses use the same
SQLite-backed feedback and application paths as the commands above.

Commands are accepted only from `TELEGRAM_CHAT_ID`. The persisted Bot API
offset prevents replay after restarts. Active applications with no contact for
the configured number of days appear in one daily reminder; terminal statuses
are excluded.

## Monitoring and failure handling

- Provider and external-source failures are isolated.
- HTTP 429 responses create persisted exponential cooldowns.
- A successful provider prevents an all-provider failure classification.
- A Telegram health alert is sent once per sustained outage streak.
- A separate Telegram alert is sent once per provider failure streak, even
  while other providers continue returning jobs.
- Repeated successful zero-result runs are reported as provider degradation.
- Application command and reminder errors do not stop scraping.
- Telegram delivery is marked complete only after API acceptance.

## Execution modes

```bash
python -m job_radar.main
python -m job_radar.main --dry-run
python -m job_radar.main --explain
python -m job_radar.main --feedback <job_id> <relevant|irrelevant|applied>
python -m job_radar.web.server
```

Dry-run and explain mode perform scraping and matching without Telegram calls
or SQLite state changes.

The local UI binds to 127.0.0.1:8765 by default. Its Inbox, All
jobs, Applications, and Sources views read the existing SQLite tables. Jobs can be
searched, filtered, sorted, paginated, opened in a side panel, hidden or shown
again, and moved through application statuses. API
authentication uses `JOB_RADAR_UI_TOKEN` and is mandatory for non-loopback
binds; cross-origin mutations are rejected, trigger requests are rate limited,
and every mutation is recorded in `audit_log`. Job collections use bounded
server-side search, filters, sorting, and pagination. `/health` reports database
readiness, the latest run, and degraded providers; `/api/metrics` supports local
monitoring.

**Applications > Auto-apply** switches automatic applications on or off,
shows missing setup details and unknown questions, and lists jobs it could not
send. **Sent for you** lists sent applications with their answers behind a
disclosure. Answer values are excluded from the audit
log and browser session storage. The application worker checks every 30 seconds;
default limits are priority 50+, ten per day, and jobs at most three days old.
Private answers are in `resumes/answers.yaml` and `resumes/saved-answers.json`.

The nightly backup unit writes timestamped SQLite copies to `data/backups` and
retains the configured number of days. Monitoring tracks each provider's
failure streak separately from the all-provider outage streak, so a provider
can trigger a Telegram degradation alert even while other sources succeed.

Every search reads the newest page and looks back only to its last success,
stored per search/provider in `runtime_state`. The daily digest picks the top 3
undecided jobs, marks its slot (09:00) only after Telegram accepts the message, and
counts delivered listings rather than digest messages.

## Scheduling

`deploy/job-radar.timer` runs approximately every 30 minutes after activation,
with up to five minutes of randomized delay:

```ini
OnUnitActiveSec=30min
RandomizedDelaySec=300
Persistent=true
```

The service uses the project directory, its virtual-environment Python
executable, and the project `.env` file.

The detailed, maintained reference starts at [`docs/README.md`](docs/README.md).
