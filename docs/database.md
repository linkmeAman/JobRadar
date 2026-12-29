# Database and state

SQLite is the authoritative state store. The default path is `data/jobs.db` and
can be replaced with `JOB_RADAR_DATABASE_PATH` before Python imports the state
modules.

## Connection behavior

Writable connections apply:

- foreign keys enabled;
- a 10-second SQLite busy timeout;
- WAL journal mode unless `JOB_RADAR_SQLITE_WAL=0` or the filesystem rejects
  WAL;
- `synchronous=NORMAL`;
- automatic compatible schema creation and column additions.

WAL mode may create `jobs.db-wal` and `jobs.db-shm`. Do not treat those files
as independent backups or commit them. Use the backup CLI, which calls
SQLite's backup API and produces a consistent database image.

## Tables

| Table | Purpose and important fields |
|---|---|
| `seen_jobs` | Primary job record, durable best-known description, notification payload, first-seen time, delivery/expiry timestamps, active flag, normalized company. |
| `job_feedback` | Current `relevant`, `irrelevant`, or `applied` label per job. |
| `feedback_events` | Append-only feedback history with source, score, reasons, and company snapshot. |
| `applications` | Current application state, contact time, notes, dates, document versions, and job-description snapshot. |
| `application_events` | Append-only application creation, contact, status, and detail-change history. |
| `market_jobs` | Canonical evaluated listings, eligibility, role family, quality, and action priority. |
| `automations` | Named filter/action rules, enabled state, start time, and last run time. |
| `automation_runs` | Per-rule/job completed actions, retry state, safe result detail, and draft time. |
| `job_sightings` | Per-run/search observations retained for 30 days by default. |
| `job_requirements` | Versioned local skill/requirement extraction with evidence excerpts. |
| `job_triage` | Current structured apply/network/save/reject/ineligible decision. |
| `application_packets` | Approval-gated evidence packet and lifecycle state. |
| `application_packet_items` | Requirement-to-resume evidence classification and confirmation. |
| `form_runs` | Automatic application state per job, reasons, update times, unanswered questions, and sent answers. Private applicant data; see [automatic applications](auto-apply.md). |
| `dedupe_events` | Duplicate detections and identity type used by metrics. |
| `provider_state` | Cooldowns, failure/empty streaks, alert state, latest status, and result count. |
| `runtime_state` | Key/value cursors for search rotation, source attempts, Telegram updates, and reminders; handled application mails (`mail_event:`) and Prepare taps (`prepare_tap:`). |
| `scrape_runs` | Selected searches, serialized provider report, counts, status, errors, and alert state. |
| `web_trigger_history` | Queued/running/completed/failed manual UI triggers. |
| `audit_log` | Web mutation actor, action, job ID, JSON details, and time. |
| `scraper_health` | Scrapling adaptive parser health events. |
| `discovered_companies` | ATS provider/slug cache and discovery/scrape timestamps. |
| `documents` | Uploaded-file metadata, processing state/error, content hash, scraping opt-in flag, and when it was chosen as the CV. |
| `document_keywords` | Extracted or manual phrases, extraction scores, and review-enabled flags. |
| `job_imports` | Files and texts added as jobs: origin, state, extracted text, read fields, resulting job, and whether an application was prepared. |
| `schema_version` | Applied compatibility schema version records. |

Most timestamps are stored as UTC ISO-8601 strings. A few SQLite-generated
timestamps use SQLite's UTC `CURRENT_TIMESTAMP` representation. Consumers must
accept both forms.

Older databases may retain `application_queue` and `application_attempts` as
read-only history. New databases do not create them, and current code does not
process or modify their rows. Keep any associated private artifacts protected
until the owner chooses their retention policy.

## Job identity

The preferred identity is:

```text
sha256(normalized_job_url)
```

URL normalization lowercases scheme/host, removes fragments, normalizes the
path, and removes known tracking parameters while retaining provider identity
parameters. When a URL is absent, identity falls back to:

```text
sha256(lower(title) + lower(company) + lower(site))
```

When a current URL matches a legacy record, Job Radar migrates the legacy job
ID and associated feedback/application references without treating the job as
new. Different normalized URLs remain different openings even when title,
company, and site match.

Alerts are stricter than identity. Before alerts are chosen,
`market.skip_repeat_alerts` compares waiting jobs with each other and with everything
alerted in the last 14 days. Same normalized company and title, and the same or an
unknown city, means one alert: the employer's own board (`ats:*`) wins when several
wait. The others get `expired_at` and stay in the Inbox. Two known, different cities
still give two alerts. An automation with the action `alert` sends its own alerts and
does not use this check.

Short 12-character IDs shown in Telegram are prefixes. Prefix resolution must
match exactly one stored job; ambiguous or unknown prefixes are rejected.

## Delivery and retention

Matched jobs are persisted with a serialized notification payload. Pending
queries include jobs where:

- `notified_at` is null;
- `expired_at` is null;
- `is_active` is true.

Pending rows are ordered by opportunity score when present, otherwise match
score, and then first-seen time. A
successful Telegram response writes `notified_at`. Jobs older than
`matching.pending_expiry_days` expire and stop retrying.

Detailed `job_sightings` are pruned once daily after the configured market
retention period. There is no automatic purge for canonical jobs, delivered
jobs, applications, event tables, run history, audit records, or discovered
companies. Deleting a managed
document removes its keyword rows and stored source file. Plan periodic
archival if database growth becomes significant.

## Schema migration model

`storage.connect` runs `migrate()` only when `schema_version` is older than
`storage.SCHEMA_VERSION`, because migrating takes the write lock and would make every
reader wait for a running search. Raise `SCHEMA_VERSION` with every table or column
change, or existing databases will not receive it.

`storage.py` is the executable migration source of truth. On every writable
connection it:

1. creates every current table if missing;
2. inspects selected legacy tables;
3. adds known compatible columns with `ALTER TABLE`;
4. records the current `SCHEMA_VERSION`.

Files in `db/migrations/` are reference artifacts and are not executed by the
application. Their numeric filenames do not currently map one-to-one to
`storage.SCHEMA_VERSION`; treat the runtime code as authoritative until a formal
migration runner is introduced.

Before any destructive or non-additive schema change:

1. create and integrity-check a backup;
2. add a forward migration with a repeatable test from a legacy schema;
3. document compatibility and rollback limitations;
4. update this table reference and the documentation change log.

Schema version 11 adds nullable `application_packets.resume_hash`: the SHA-256
of the one resume file the packet cites as evidence. Existing packets keep a
null hash and cannot be approved until prepared again. The change is additive;
rolling back to older code simply ignores the column.

Schema version 12 adds nullable `application_packets.resume_path` (the pinned
file, such as a tailored PDF) and `resume_checks` (JSON with blocking `errors`,
`warnings`, and job-skill `coverage`). Both are additive; older packets read
them as empty.

Schema version 13 adds nullable `documents.resume_set_at`: when the document was
chosen as the CV. The CV in use is the processed row with the latest value whose
file still exists. Null means not chosen, so older rows change nothing and older
code ignores the column.

Schema version 14 adds `automations` and `automation_runs` without changing
existing jobs. Rules store validated filters/actions as JSON and a `start_at`
watermark (`created_at`, or the beginning of current history when requested).
`automation_runs` uses primary key `(automation_id, job_id)` and cascading
foreign keys to the rule and market job. Completed actions survive failed
attempts; `failures` bounds each action's retries, `attempts` counts failed job
attempts, and `prepared_at` records draft creation.
The `runtime_state` key `automation_prepares` stores the UTC day and count for
the shared daily draft cap, which survives rule deletion.
Deleting a rule deletes its run history but keeps jobs and
draft packets. Older code ignores these tables on rollback.

Schema version 14 adds the `job_imports` table and changes no existing row. Older
code ignores it. New jobs added this way have `market_jobs.site = 'manual'`; a job
that was already known keeps its site. Searches and rule changes update the scores of
every job with a `job_imports.job_id` or the `manual` site, but never clear `matched`
or `country_eligible`, and automations never hide it. Deleting the import ends this
for a job from a job site.

A Telegram import has `update_id` (unique with `part`, which numbers the jobs found in
one message), `file_id` until its file is downloaded, `replied`, and
`interruptions`: a file being read at three stops of its program is marked failed.

Schema version 16 changes every `application_packets.status = 'queued'` to
`approved`. The old status remains allowed by the table CHECK for compatibility,
but current code never writes it. Existing application queue and attempt tables,
rows, and indexes are left untouched as history; new databases omit them. No
application history is dropped.

Schema version 17 adds `form_runs` for the Greenhouse automatic-application
worker. It keeps progress and outcomes separate from `applications`: only a
confirmed employer submission creates an application. Skipped jobs retain
their reason and unknown questions for the UI. Uncertain submissions retain
their state to prevent sending twice; temporary failures may retry only when
Submit was certainly not pressed. Sent answers are private data, exposed only
through the protected overview and hidden behind a disclosure in the UI.
The migration preserves existing application and packet history. Older code
does not process this table; switching off in the current UI stops further
automatic submissions. See [the worker contract](auto-apply.md).

## Backup

Create a backup using YAML defaults:

```bash
.venv/bin/python -m job_radar.backup
```

Override destination or retention:

```bash
.venv/bin/python -m job_radar.backup \
  --destination data/backups \
  --retention-days 14
```

The backup process writes a temporary database, uses SQLite's backup API,
replaces the final timestamped path atomically, and runs `PRAGMA
integrity_check`. Old `jobs-*.db` files are pruned only after the new backup is
successfully created and verified.

## Restore

Stop the scheduler and UI before replacing the active database. Then run:

```bash
.venv/bin/python -m job_radar.backup \
  --restore data/backups/jobs-YYYYMMDDTHHMMSSZ.db
```

Use `--database` to restore to a non-default target first. Restore verifies the
source, copies through SQLite's backup API to a temporary file, atomically
replaces the target, and verifies the result.

After restore:

1. run an explicit integrity check;
2. start the UI and inspect `/health` and recent jobs;
3. start exactly one scheduler;
4. watch the next run for unexpected pending notifications.

Direct SQL edits bypass application validation and event/audit recording. Back
up first and prefer the CLI, Telegram commands, or web API.
