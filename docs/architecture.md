# Architecture

Job Radar uses a run-to-completion discovery pipeline plus an independent
application worker. It has no application framework or external state store.
SQLite is the source of truth for discovered jobs, delivery state, feedback,
the durable application outbox, applications, provider health, and run history.

## Component map

```mermaid
flowchart TD
    S[systemd, Docker scheduler, CLI, or UI trigger] --> L[single-instance lock]
    L --> C[configuration and credential validation]
    C --> A[Telegram commands and reminders]
    C --> R[resume profile and search generation]
    R --> J[rotating JobSpy searches]
    R --> E[scheduled external adapters]
    J --> M[normalize and merge rows]
    E --> M
    M --> F[hard eligibility filters]
    F --> D[deterministic score]
    D --> O[optional semantic bonus]
    O --> P[opportunity quality score]
    P --> Q[URL-aware dedupe and pending queue]
    Q --> T[Telegram delivery]
    T --> H[run history and provider health]
    Q --> W[local web reports and application tracking]
    Q --> A[durable application outbox]
    A --> B[application webhook worker]
    B --> W
```

## Module responsibilities

| Module | Responsibility |
|---|---|
| `main.py` | Configuration loading, orchestration, CLI, and run-level error recording. |
| `run_lock.py` | Cross-platform advisory lock preventing overlapping runs. |
| `resume_profile.py` | PDF hashing, text extraction, fixed skill detection, and cache refresh. |
| `document_library.py` | Upload validation, Docling/Tesseract conversion, KeyBERT candidates, and reviewed keyword state. |
| `search_generator.py` | Resume-derived JobSpy searches and Indeed query refresh. |
| `scraper.py` | Per-site JobSpy isolation, search validation, cooldown handling, and status reporting. |
| `sources/runner.py` | External-source scheduling, isolation, merging, and status reporting. |
| `matcher.py` | Hard exclusions, eligibility decisions, deterministic scoring, and explanations. |
| `opportunity.py` | Freshness, source quality, remote, salary, and description-quality ranking. |
| `semantic.py` | Optional OpenAI embedding bonus for borderline, non-excluded jobs. |
| `dedupe.py` | Job identity, notification persistence, delivery state, and legacy metrics. |
| `market.py` | All-job persistence, requirement extraction, action priority, Today queue, trends, retention, and digest state. |
| `application_packets.py` | Local resume evidence mapping and approval-gated queue transition. |
| `funnel.py` | Canonical hiring-stage and cohort conversion analytics. |
| `application_tracker.py` | Application state, Telegram commands/buttons, and stale reminders. |
| `auto_apply.py` | Idempotent queue policy, leases, retries, attempt history, and signed webhook dispatch. |
| `application_worker.py` | Independent long-running application queue consumer. |
| `notifier.py` | Telegram validation, formatting, retries, sends, polling, and callbacks. |
| `scrape_state.py` | Search rotation, source intervals, cooldowns, health transitions, and run history. |
| `storage.py` | SQLite connections, schema creation, and compatible column additions. |
| `backup.py` | Consistent SQLite backup, integrity verification, retention, and restore. |
| `scheduler.py` | Fixed-cadence Docker scrape loop and backup loop. |
| `web/server.py` | Local HTTP UI, JSON API, manual triggers, and mutation audit log. |

## Normal run sequence

1. Load `config.yaml` and apply supported environment overrides.
2. Acquire `data/job-radar.lock` or `JOB_RADAR_LOCK_PATH`.
3. Validate semantic configuration and Telegram delivery credentials.
4. Process authorized Telegram commands and the daily reminder check.
5. Hash configured resume PDFs and refresh `resume_profile.json` if necessary.
6. Merge enabled document keywords, generate aligned searches, and advance the persisted rotation cursor.
7. Execute each selected JobSpy site independently.
8. Execute due external adapters independently.
9. Merge results into one JobSpy-compatible data frame.
10. Apply hard exclusions, deterministic/semantic scoring, and opportunity ranking.
11. Persist newly matched jobs, record duplicates, and queue eligible direct-source jobs.
12. Expire old undelivered jobs and rank the remaining pending queue.
13. Send up to `matching.max_alerts_per_run` Telegram alerts.
14. Mark only Telegram-accepted messages as notified.
15. Complete the `scrape_runs` record and evaluate health alerts.
16. Release the process lock. The independent worker later claims and submits
Only explicit packet approval queues jobs in the default review mode; webhook
acceptance creates a canonical `submitted` application. Every evaluated job is
stored in `market_jobs` before match selection, while `seen_jobs` remains the
notification delivery contract.

JobSpy offsets are persisted per provider/search and advance after successful
pages. In `digest_urgent` mode, urgent selection reads the complete pending
market queue so failed urgent sends can retry, while the 09:00 digest selects
only undelivered jobs and marks its daily slot only after Telegram accepts the
message.

An unhandled error after a run record is created changes that record to
`failed` and stores a bounded error string before the exception is re-raised.

## Dry-run behavior

`--dry-run` and `--explain` scrape and evaluate live sources but do not:

- validate or send Telegram messages;
- process Telegram commands or reminders;
- advance search rotation;
- write provider cooldown or interval state;
- write jobs, feedback, dedupe events, or run history.
- write a refreshed resume-profile cache.

Dry run can still make external HTTP requests and can therefore be slow or be
rate-limited. It is state-safe, not network-free.

## Job lifecycle

```text
scraped
  -> excluded
  -> below threshold
  -> matched -> persisted pending -> notified
                                \-> expired

persisted jobs may independently be active or inactive and may receive
relevant, irrelevant, or applied feedback.
```

`notified_at` is written only after Telegram accepts the message. Pending jobs
remain eligible for retries until delivered, deactivated, or expired.

## Application lifecycle

```text
not tracked -> applied -> screening -> interview -> offer
                       \-> rejected
                       \-> withdrawn
```

The allowed stored statuses are `applied`, `screening`, `interview`, `offer`,
`rejected`, and `withdrawn`. Reminders consider only `applied`, `screening`,
and `interview` active.

## Failure boundaries

- A JobSpy site failure does not discard results from another site.
- An external adapter failure does not discard JobSpy or another adapter.
- HTTP 429 responses create persisted exponential cooldowns.
- Repeated successful zero-result runs can create a circuit-breaker cooldown
  when that provider has a non-zero historical median.
- Semantic scoring fails open by default and preserves deterministic scores.
- Application automation errors are logged and do not stop scraping.
- Telegram delivery failures leave jobs pending for a later retry.
- One filesystem lock protects all scheduler and manual entry points that call
  the main pipeline.

## Scheduling models

Choose exactly one scheduler:

- systemd starts a oneshot run 30 minutes after the previous activation and
  adds up to five minutes of randomized delay;
- Docker keeps one long-running scheduler process and subtracts run duration
  from each fixed interval;
- manual CLI and UI triggers are supplemental and still obey the process lock.

The systemd and Docker timing models both approximate a 30-minute cadence but
do not promise execution exactly at wall-clock minute 00 or 30.
