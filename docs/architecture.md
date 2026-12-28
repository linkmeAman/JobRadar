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
    C --> A[Stale-application reminder]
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
    A --> B[approved packet gate]
    B --> C[Playwright Greenhouse backend]
    C --> D[confirmation verifier and evidence]
    D --> W
```

## Module responsibilities

| Module | Responsibility |
|---|---|
| `main.py` | Configuration loading, orchestration, CLI, and run-level error recording. |
| `run_lock.py` | Cross-platform advisory lock preventing overlapping runs. |
| `resume_profile.py` | PDF hashing, text extraction, fixed skill detection, and cache refresh. |
| `document_library.py` | Upload validation, text-layer-first PDF reading, Docling/Tesseract fallback, skill-first filtered KeyBERT candidates, retry, and reviewed keyword state. |
| `job_import.py` | Jobs added from an image, document, text, or Telegram message: local reading, field detection, and storage through the normal rating steps. |
| `search_generator.py` | Resume-derived JobSpy searches and Indeed query refresh. |
| `scraper.py` | Per-site JobSpy isolation, search validation, cooldown handling, and status reporting. |
| `sources/runner.py` | External-source scheduling, isolation, merging, and status reporting. |
| `matcher.py` | Hard exclusions, eligibility decisions, deterministic scoring, and explanations. |
| `opportunity.py` | Freshness, source quality, remote, salary, and description-quality ranking; repost and scam-wording labels. |
| `semantic.py` | Optional OpenAI embedding bonus for borderline, non-excluded jobs. |
| `dedupe.py` | Job identity, notification persistence, delivery state, and legacy metrics. |
| `market.py` | All-job persistence, requirement extraction, action priority, Today queue, trends, retention, and digest state. |
| `skills.py` | The single skill taxonomy: canonical terms, categories, aliases, display spellings, and case-aware matching. |
| `resume_builder.py` | Per-job tailored resume from verified facts: selection, PDF rendering, overselling and parse checks. |
| `application_packets.py` | Local resume evidence mapping and approval-gated queue transition. |
| `mail_applications.py` | Records applications found in mail, asks when unclear, and suggests rejection or interview stages. |
| `contacts.py` | Private CSV of people the owner knows, matched by normalized company. |
| `funnel.py` | Canonical hiring-stage and cohort conversion analytics. |
| `application_tracker.py` | Application state, Telegram commands/buttons, and stale reminders. |
| `auto_apply.py` | Idempotent queue policy, approved-packet gate, leases, retries, attempt history, evidence references, and backend dispatch. |
| `playwright_backend.py` | Allowlisted Greenhouse form submission, independent confirmation verification, and private failure artifacts. |
| `application_worker.py` | Independent long-running application queue consumer, Telegram command handler, and reader of jobs sent by Telegram. |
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
4. Process the daily application reminder check; the application worker polls authorized Telegram commands on its own loop.
5. Hash the CV in use (an uploaded one, else the configured PDFs) and refresh `resume_profile.json` if necessary.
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
16. Release the process lock. The independent worker later claims only queue
rows linked to an approved packet, submits through the configured backend, and
requires confirmation before creating the canonical `submitted` application.
Only explicit packet approval queues jobs in the default review mode. Every
evaluated job is stored in `market_jobs` before match selection, while
`seen_jobs` remains the notification delivery contract.

JobSpy searches read the newest page and look back to their last success, stored
per provider/search. `enrich.py` adds descriptions between two matching passes.
After the run's jobs are stored, `main._describe_stored` spends the rest of the
LinkedIn page budget on stored candidates and judges them with the same batch code as
a rule change, so sightings, last-seen times, and run counts do not change. In `digest_urgent` mode, urgent selection reads the complete pending
market queue so failed urgent sends can retry, while the 09:00 digest
picks the `workflow.daily_capacity` best undecided jobs first seen in the last three
days (`market.pick_daily_top`): one per company, alerted or not, but never a hidden or
expired job, a repeat of another listing, or a job picked before. It stores the pick
(`daily_top`) and its slot (`daily_digest_date`, "date hour") only after Telegram accepts
the message. The Inbox shows the same pick first.

The opportunity score also carries two kinds of label, stored in
`opportunity_reasons`. `reposted -10`: the same company, title, and place was first
seen over 30 days ago under another ID. `warning: ... -20`: the text asks the
applicant for a fee or deposit, or names WhatsApp or Telegram as the only contact.
They lower the rank and never exclude: a job with a warning comes last in the digest
and shows the warning in Telegram, email, and the dashboard. Action priority, and so
instant alerts, do not change. The wording rules in `opportunity.py` prefer missing a
scam to accusing a normal post.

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
draft packet -> approved -> queued -> processing -> submitted
                                  \-> retry -> failed
                                  \-> needs_review

submitted -> recruiter_screen -> assessment -> technical_interview
            -> hiring_manager -> final_interview -> offer
            \-> rejected | withdrawn
```

Only sites the browser backend supports go from approved to queued; the others stay
approved until the owner records the application.

The packet must have a non-null `approved_at` and be in `approved` or `queued`
state before the worker invokes a backend.

Packets are evidence, not marketing. Evidence comes only from the application
resume (`JOB_RADAR_APPLICATION_RESUME_PATH`, else the CV uploaded in the UI, else
the first existing `resume.paths` entry), and the packet stores that file's SHA-256. Automatic
resume matches start unconfirmed; search keywords are never evidence and appear
only as `related`. Approval is refused until every matched requirement is
confirmed or downgraded, the introduction names no skill without confirmed
evidence, and it contains no template placeholders. Preparing a packet again
after the resume changes rebuilds a draft, or an approved packet whose queue row
is not active, as a fresh unconfirmed draft. The Playwright backend uploads the
file only when its hash still matches the approved packet.

### Tailored resumes

With `resume_tailoring.enabled`, preparing a packet first builds a resume for
that job from the private verified-facts file. The builder never writes new
sentences: it uses only lines marked `verified: true`, lists a skill only when a
verified bullet or summary shows it (or the skill itself is verified), omits
roles and projects without a verified bullet, orders the listed skills
so the job's required skills come first, picks the most relevant bullets per
role, and caps how often any job keyword appears. Job skills missing from the
facts are reported as "not in your facts" and never added. The PDF is a single
column, rendered deterministically and stored content-addressed under
`output_path/<job_id>/<hash>/`, then re-read with `pypdf` to prove the name,
email, and every listed skill survive text extraction. Fact-file lint blocks
hype words, placeholders, and "N years" claims longer than the dated
experience; it warns on self-ratings, wrong technology casing, listed skills
with no supporting bullet, and eight-word runs copied from the job ad. A facts file
with no verified bullets is a blocking error. Blocking findings are stored on
the packet and prevent approval. Packet evidence cites bullets before the
skills line, and employer-facing text uses a cleaned role title (company,
links, location, salary, and skill lists removed from listing titles). The packet pins the
tailored file's path and hash, which is the file the browser backend uploads.

### Skill taxonomy

`job_radar/skills.py` is the single skill taxonomy. Each canonical lowercase
term maps to a category and its aliases; the module also holds the display
spellings and the case-sensitive rules for terms that are also English words.
Market requirement extraction, resume profiling, job ranking, and resume
tailoring all match terms with `skills.term_pattern` against original-case
text. Changing the taxonomy changes extraction output and profiles, so bump
`market.EXTRACTOR_VERSION` (now 4) and `resume_profile.PROFILE_VERSION` (now 5).
Stored requirements keep their old version until the job is seen again; packets
extract again from the stored description, and older drafts are rebuilt when
prepared again.

### Resume profile

Besides skills and search roles, the profile holds `primary_languages` (the first
two it names, single mentions last), `named_roles` (listed titles the CV gives to its owner, not
people it mentions), and `years_of_experience` (a stated number, else whole years
since the oldest range that ends in "Present"). It is rebuilt when the CV
changes and once a month, because years grow.

Requirement extraction (version 4) reads "required" or "preferred" from the
clause containing a term, then from its section heading. Terms that are also
English words (`Go`, `React`) match only in their technical casing and not as
verbs ("go-live", "react to"). Only a verified confirmation can
move the queue to `submitted` and synchronize the canonical application.
Reminders consider only active post-submission stages.

## Failure boundaries

- A JobSpy site failure does not discard results from another site.
- An external adapter failure does not discard JobSpy or another adapter.
- HTTP 429 responses create persisted exponential cooldowns.
- Repeated successful zero-result runs can create a circuit-breaker cooldown
  when that provider has a non-zero historical median.
- Semantic scoring fails open by default and preserves deterministic scores.
- Application automation errors are logged and do not stop scraping.
- The worker records a durable processing attempt before browser work and sets
  `submission_started_at` immediately before the final submit click. An expired
  lease after that fence becomes `needs_review`, never an automatic retry. The fence
  stays on a stopped row, so approving the packet again cannot send it twice.
- Playwright submits only to an exact configured host allowlist and fails
  closed on unknown required fields, CAPTCHA/MFA/session issues, selector
  changes, or an unverified confirmation. Failure screenshots and traces are
  owner-only artifacts with relative database references and opaque redacted
  error references.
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
