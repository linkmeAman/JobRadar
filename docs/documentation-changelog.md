# Documentation change log

This file tracks documentation-wide audits and corrections. Runtime behavior
changes should also be recorded in normal version-control history.

## 2027-01-01 - Pick one or more prepared projects

- `written_answers` entries can have a `title`; entries that fit a question equally
  are offered together in [automatic applications](auto-apply.md).

## 2027-01-01 - Separate Telegram and email job alerts

- Documented the saved switches in Automations, `/alerts`, and the guarded
  [job-alert API](web-api.md#job-alerts).
- Explained email-only delivery, retries, digest slots, paused rule alerts and
  messages that keep coming in [operations](operations.md#email-alerts).

## 2026-12-31 - Your written answers

- Documented optional private `written_answers`, longest-phrase matching and ties,
  and the dashboard's prefilled editor in [automatic applications](auto-apply.md).
- Added an invented example in [answers.example.yaml](answers.example.yaml).
  Written suggestions work without a model and require the owner's save click.

## 2026-12-31 - Fewer questions, and saving that works

- New optional answers `field_of_study` and `study_start_year`; education questions
  say **Your education**.
- The question matcher may answer plain facts by itself when it is very sure and
  the whole question matches a known sentence; see [question suggestions](auto-apply.md#question-suggestions).
- An answer is no longer reported as failed when only its log entry had to wait for
  the database, and checking stored jobs again no longer keeps the database busy.

## 2026-12-31 - Simple README and a licence

- The [README](../README.md) is now for everyone: what it does, setup on a Mac,
  daily use, and common questions. Its technical parts moved to the new
  [full guide](guide.md).
- Added the AGPL-3.0 [licence](../LICENSE) and
  [third-party notices](../THIRD_PARTY_NOTICES.md); the bundled board list stays
  non-commercial.
- New photos of the Applications tabs with their current names. Removed the
  unused Patchright browser step.
- `config.yaml` now ships with `resume_tailoring.enabled: false`, as documented,
  because Prepare fails without a private facts file. Switch it on in
  `config.local.yaml`.

## 2026-12-31 - Reach: years, relocation and remote work

- `maximum_required_years` is now a hard ceiling, also with a read CV.
- Foreign and remote jobs that need foreign residence, work rights, citizenship
  or clearance are excluded; a demand to relocate is no longer an offer of help.
- New optional answers: `relocate_anywhere_in_india`,
  `relocate_abroad_with_help`, `remote_work`.

## 2026-12-31 - Sent for you

- New **Applications > Sent for you** tab: every application the tool sent, its
  steps, everything it filled in, and what it left empty. The former
  **Applied for you** tab is now **Auto-apply**.

## 2026-12-30 - Question suggestions

- Added the [question matcher guide](../tools/question_matcher/README.md):
  what the small local model does, setup, removal, results and retraining.
- Documented [suggestions](auto-apply.md#question-suggestions) and the
  `suggestion` field in the [web API](web-api.md).

## 2026-12-30 - Public employer board directory

- Documented the [employer board directory sweep](sources.md#employer-boards),
  StoreSignal attribution and licence, country-wide hiring checks, resumable
  progress, shared request limits, and 30-day rounds.
- Added `directory_batch_size` (40 by default, 0 to disable) to the
  [configuration reference](configuration.md#external_sources).

## 2026-12-30 - Access code box

- The dashboard asks for `JOB_RADAR_UI_TOKEN` in a box on the page, because
  browsers built into other apps have no `prompt()`. See the [README](../README.md).

## 2026-12-30 - Previous applications, known people and privacy

- Added optional company lists `applied_before_at` and `known_people_at` to the
  [answer example](answers.example.yaml), with their narrow
  [question rules](knowledge-base/form-questions.md) and bare **Privacy** consent.
- Documented [application history](auto-apply.md) updating previous-application
  answers, preserving unknown values and excluding the job's own history in
  the overview.
- Documented that slow pages are tried again, with new tries after an answer.

## 2026-12-30 - Missing answers and the same form later

- Documented the [answer-needed alert](auto-apply.md#what-is-sent-and-kept),
  where to save answers, the same form being filled in later, and the daily
  reminder while automatic applications are on.
- Added `auto_apply.answer_wait_days` (14 days from the first attempt) to the
  [configuration reference](configuration.md#auto_apply), keeping the
  three-day posting limit for jobs that have never been tried.

## 2026-12-30 - Workable job reading

- Documented the hourly [Workable source](sources.md#workable), its country and
  role settings, query-free search paths, two-second spacing, first-page limit,
  local age filtering, and manual applications.
- Recorded the [reading-route measurements](knowledge-base/application-systems.md#workable-reading-routes),
  including widget refusals and the incomplete XML feed.

## 2026-12-30 - Knowledge base

- Added a [knowledge base](knowledge-base/README.md): application systems, what
  application forms ask, and a method to repeat the research for another country
  or role.
- Added `tools/form_questions.py`, which counts the questions on public
  Greenhouse forms.

## 2026-12-30 - Dashboard photos

- Added a short README gallery and [all dashboard photos](screens.md), grouped
  by task, with phone views and commands to make the demo again.
- Marked the flow image as a Google Stitch design and the dashboard photos as
  invented demo data.

## 2026-12-30 — Find employers' own boards

- Documented [employer board discovery](sources.md#employer-boards): ordered
  batches, remembered employers, conservative board names, country and tech
  job checks, duplicate prevention, and the one-check-per-employer limit.
- Added the 24-minute cadence, bounded concurrency, 429 recovery, ETag safety,
  and ingestion through the existing ATS adapter in the same run.

## 2026-12-29 — The whole application flow on one page

- **Applied for you** shows how many recent jobs reach each step, why the others
  stopped, and every form question with the answer the tool uses. Documented
  `flow` and `answers` in the [contract](auto-apply.md) and the [API](web-api.md).

## 2026-12-29 — Greenhouse applies from saved answers

- Replaced the owner-always-submits policy with optional unattended Greenhouse
  applications using rules, saved answers, the resume, and a cover letter.
- Added the [automatic application contract](auto-apply.md): controls, private
  files, default limits, unknown questions, confirmed outcomes, safe retries,
  and duplicate prevention. Documented schema 17 and `form_runs`.
- Documented letters by role, the `{skills}` placeholder, and
  `python -m job_radar.auto_apply --check`.
- Documented the three protected API routes and **Applied for you** tab,
  including typed answer validation and audit/session-storage privacy.
- Dash verification uses offline mocked API tests; browser checks require an
  installed Chromium. No live employer forms or real applications were tested.

## 2026-12-28 — Fewer single alerts

- Instant alerts start at priority 70 instead of 50 (`notifications.urgent_priority`),
  after a few hours at 80. Corrected the alert counts in the developer notes: the first
  ones had counted the jobs inside the digest as single alerts.

## 2026-12-28 — Three jobs a day

- Documented the daily top 3 (`workflow.daily_capacity`, one digest at 09:00), its order
  and limits, `top=1` on `GET /api/today`, and the new meaning of `/today` in Telegram.

## 2026-12-28 — Owner submits every application

- Replaced application backend, queue, retry, and browser-artifact instructions with
  the prepare, review, approve, open posting, and **I applied** flow.
- Documented schema version 16: queued packets become approved, and existing queue
  and attempt tables remain untouched as history while new databases omit them.
- Updated the worker's command, import, watchdog, and heartbeat role, removed unused
  application settings, and described Playwright as a web UI test dependency.

## 2026-12-28 — Side panel and tabs

- Described the job panel, the three prepare steps, and the Applications tabs in the
  README, and the new labels of the Sources view.
- Documented `limit` on `GET /api/unfinished`, `follow_up` in the outreach draft,
  `replies` in the funnel, and `label` and `searchable` on market skills.
- Documented `replied` on `PATCH /api/jobs/{job_id}`, `last_reply_at` in job lists, and
  how a planned application becomes a sent one.

## 2026-12-28 — From alert to recorded application

- Documented the full Telegram "Prepare" delivery, the form-filler host check and stop
  notices, applications recorded from mail, `--record-mail-applications`, and the
  private contact list (`JOB_RADAR_CONTACTS_PATH`).

## 2026-12-28 — The right jobs, sooner

- Documented description retries for stored LinkedIn jobs, reading results in slices of
  20, the remote flag, experience ranges judged by their lower number, company penalties
  only for company reasons, two daily digests (`notifications.digest_hours`), one alert
  per opening, and repost and scam labels.

## 2026-12-27 — Failures that report themselves

- Documented the alarms, the 20-minute run limit, the daily macOS backup, 30-day
  sighting retention, and why `SCHEMA_VERSION` must be raised with every schema change.

## 2026-12-27 — New dashboard

- Replaced the old tab names in the README, `PROJECT.md`, and the operations guide,
  and documented `skills` on `GET /api/today`.

## 2026-12-27 — Jobs from screenshots, documents, and text

- Documented the job import routes, `JOB_RADAR_IMPORTS_PATH`, sending jobs to the
  Telegram bot, the `manual` site, and schema version 14 (`job_imports`).
- Documented the background Telegram queue, the protection of every imported job, and
  published details that a correction cannot change.

## 2026-12-27 — An uploaded CV drives everything

- Documented "Use as my CV", its fallback order, the `use_as_cv` upload and patch
  field, `GET /api/profile`, and original file names on attachments.
- Documented schema version 13 (`documents.resume_set_at`), extractor version 4,
  and profile version 5 (`primary_languages`, `named_roles`,
  `years_of_experience`).
- Documented searches for titles and languages outside the Python/Go role table.

## 2026-12-27 — Better mails and an application plan

- Added `market-research.md`: how other tools work, what raises interview rates,
  crawler choice, the mail check, and the ordered next steps.
- Documented `other_stack_title_terms`, `years_of_experience`, India-remote
  LinkedIn searches, and Telegram commands moving to the application worker.

## 2026-12-27 — Early alerts, email, and more sources

- Documented newest-page searching, description enrichment, 418 company boards,
  four remote feeds, email alerts, failure alarms, and the inbox dashboard.
- Removed Naukri searching, DuckDuckGo discovery, and Hirist's browser from the
  described defaults.

## 2026-10-13 — Packet review UI and evidence-backed skills

- Documented evidence-backed skills (`{name, verified}` entries), the blocking
  "no verified bullets" check, cleaned role titles, the new packet response
  fields, the document retry route, and text-layer-first document extraction.

## 2026-10-13 — Tailored resumes and shared skill taxonomy

- Documented `resume_tailoring` configuration, the verified-facts file
  (`docs/resume-facts.example.yaml`), the `resume_builder` CLI, its checks, and
  the packet resume download route.
- Documented schema version 12 (`resume_path`, `resume_checks`), the single
  taxonomy in `skills.py`, extractor version 3, and profile version 4.

## 2026-10-13 — Truthful application packets

- Documented resume-file pinning (`resume_hash`, schema version 11), unconfirmed
  automatic matches, and the approval checks that block unbacked skills and
  placeholders in the introduction.
- Documented requirement extractor version 2: clause- and heading-scoped
  required/preferred detection and case-aware `Go`/`React` matching.
- Documented the recovery path when the resume changes after approval.

## 2026-09-12 — Playwright application workflow

- Documented approved-packet-only worker consumption and the Greenhouse
  Playwright backend with independent confirmation verification.
- Documented owner-only failure screenshots/traces, opaque redacted error
  references, Playwright installation, and the pre-click lease fence that
  prevents automatic retries after uncertain submission.
- Updated configuration, database schema version 10, API fields, README, and
  project architecture references.

## 2026-08-25 — Security audit hardening

- Added the dated security audit reference (security-audit.md) covering the
  scraping pipeline, web UI, persistence, and deployment surface.
- Documented strict ATS slug validation, the Google CSE key moving to the
  `X-goog-api-key` header, 5 MiB response caps for requests-based adapters,
  secret redaction in persisted errors and alerts, and 0600 backup modes.
- Corrected the discovery chapter: Google CSE is consumed when configured,
  SmartRecruiters is part of automatic discovery, and unsafe result URLs are
  discarded before ATS fetches.
- Documented the DNS-rebinding guard that rejects non-loopback `Host` headers
  for UI mutations on loopback binds, including the reverse-proxy requirement.

## 2026-08-22 — Conversion-core workflow

- Added all-job market persistence, 180-day sightings, local requirement
  extraction, employer-breadth trends, and the eight-job Today queue.
- Added 09:00 IST digest/urgent notification behavior, canonical hiring stages,
  funnel metrics, evidence packets, and approval-gated submission.
- Documented schema version 8, new API routes, configuration, backfill, and
  review-mode compatibility behavior.

## 2026-08-22 — Autonomous opportunity pipeline

- Added Naukri discovery, DuckDuckGo Lite fallback, optional Google CSE, and
  SmartRecruiters slug discovery.
- Added opportunity-quality ranking and durable application queue/attempt state.
- Documented the independent signed-webhook worker, retry/lease policy, CLI and
  API controls, environment variables, and Docker service.

## 2026-08-22 — Managed document keyword library

- Added asynchronous PDF, DOCX, Markdown, and text upload processing through
  Docling, Tesseract OCR, and KeyBERT.
- Documented reviewed keyword flags, dynamic-query and matcher integration,
  local/Docker OCR setup, persistent storage, API endpoints, and recovery.

## 2026-08-22 — Reliability and API hardening

- Made offline freshness tests deterministic with an injected reference time.
- Made dry-run resume refreshes read-only and centralized `.env` loading.
- Added token-aware skill matching and ATS remote-region restrictions.
- Propagated complete and partial ATS/discovery failures into provider health.
- Added bounded server-side job search, filtering, sorting, and pagination.
- Required bearer authentication for non-loopback UI binds and added safer
  token comparison, response headers, and HTTP 503 database health failures.
- Added package metadata, pinned Scrapling, and checked in CI, Ruff, mypy, and
  pytest configuration.

## 2026-08-22 — macOS service refresh

- Restarted `com.job-radar.ui` and `com.job-radar.scraper` with `launchctl
  kickstart -k`, loading the current working-tree implementation.
- Verified the UI LaunchAgent was running and listening on
  `127.0.0.1:8765`; `/health` returned `ok: true` and `database: ok`.
- Verified the forced scraper run completed with exit code zero: 80 scraped,
  15 matched, no new jobs, no sends, and no recorded run error.
- Installed Patchright Chromium revision 1228, its headless shell, and FFmpeg
  in the macOS user cache after Hirist reported a missing browser executable.
- Ran a one-time live Hirist adapter check: both configured category pages and
  feeds returned HTTP 200 and produced 36 current rows.
- Added the repeatable macOS LaunchAgent refresh and browser-install procedure
  to the operations runbook and quick-start setup.

## 2026-08-22 — In-depth documentation baseline

### Added

- Documentation index and source-of-truth policy.
- Architecture, run sequence, job lifecycle, application lifecycle, and
  failure-boundary reference.
- Full configuration and environment-variable reference.
- JobSpy, public adapter, ATS API, and ATS discovery documentation.
- SQLite table, identity, migration, retention, backup, and restore reference.
- Local web API endpoint and security contract.
- Local, Docker, and systemd operations runbook.
- Development workflow and change-maintenance checklist.
- Root security and privacy policy.

### Corrected

- Removed the Aman OS bridge from current architecture documentation because
  its implementation and tests are deleted in the current working tree.
- Added the configured `ats_apis` and `discovery` sources omitted by the older
  README and technical reference.
- Clarified that current ATS discovery uses DuckDuckGo HTML search and does not
  consume `GOOGLE_CSE_KEY` or `GOOGLE_CSE_ID`.
- Corrected systemd scheduling from a claimed minute-00/30 `OnCalendar` timer
  to the checked-in `OnUnitActiveSec=30min` plus `RandomizedDelaySec=300` unit.
- Distinguished state-safe dry run from an offline test run.
- Documented the executable migration source and the reference-only SQL files.

### Verification snapshot

Repository behavior was inspected against CLI help, configuration, deployment
units, source registration, SQLite schema code, web handlers, and tests.

The full suite was run with:

```bash
.venv/bin/python -m unittest discover -s tests -v
```

It discovered 97 tests and ended with five assertion failures and one error:

- Greenhouse, Ashby, and SmartRecruiters parser tests returned no rows;
- HN and Hirist parser tests returned no rows;
- the HTTP endpoint test could not bind a local socket in the restricted
  execution environment and exposed an initialization cleanup error.

The parser failures are consistent with fixed fixture dates aging beyond the
configured freshness window and should be confirmed by updating those tests to
control the current time. This documentation does not claim a green suite.

A focused 74-test run covering configuration, matching, storage, application
tracking, deduplication, orchestration, Telegram behavior, JobSpy isolation,
scrape state, backup, search generation, semantic scoring, and ATS discovery
completed successfully. Documentation links, fenced blocks, trailing
whitespace, and tracked-file diff formatting were also checked.

### Existing working-tree changes preserved

Before this documentation work began, the repository already contained staged
or unstaged changes to configuration, matching, discovery, storage, tests,
runtime scripts, and Aman OS removal. This audit did not revert those changes.
Documentation describes the current working tree and records stale behavior
that was removed.

The existing staged set also includes `data/jobs.db-shm` and
`data/jobs.db-wal`. These are SQLite runtime sidecars and should be reviewed
and normally removed from the commit index before publishing; the documentation
work left them untouched to preserve the owner's existing changes.

## Maintenance checklist

When implementation changes, verify all applicable documents:

- architecture or component ownership;
- YAML settings and code defaults;
- environment variables and precedence;
- source matrix and common row contract;
- matching weights and exclusions;
- database tables, migration behavior, and retention;
- web routes, request fields, auth, and status codes;
- scheduler timing and deployment paths;
- operational alerts and troubleshooting;
- security/privacy data flow;
- test count and known verification limitations.
