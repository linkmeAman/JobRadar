# Web UI and JSON API

The web server uses Python's standard-library `ThreadingHTTPServer`. It serves
one static page and a small JSON API over HTTP. It is intended for a trusted
local machine, not direct public internet exposure.

## Start the server

```bash
.venv/bin/python -m job_radar.web.server --host 127.0.0.1 --port 8765
```

Non-loopback binding requires `JOB_RADAR_ALLOW_NONLOCAL_UI=1`. Docker binds the
process to `0.0.0.0` inside the container but publishes port 8765 only on host
loopback by default.

## Authentication and mutation protection

When `JOB_RADAR_UI_TOKEN` is non-empty, every `/api/*` route requires:

```http
Authorization: Bearer <token>
```

`/health` and the static `/` page are always unauthenticated. The browser UI
prompts for a token after a 401 response and stores it in browser local storage.
The token is optional for loopback-only serving and mandatory when the server
binds to any non-loopback address.

POST, PATCH, and DELETE requests reject an `Origin` whose authority differs
from the request `Host`. On loopback binds the presented `Host` must itself be
a loopback name (`127.0.0.1`, `localhost`, `[::1]`, each optionally followed
by the bound port); mutations presenting any other host are rejected with HTTP
403 even when the origin matches, closing the DNS-rebinding path. A reverse
proxy in front of the UI must forward matching loopback `Host` headers for
mutations to pass. Requests without an `Origin` header are accepted, so bearer
authentication remains important when the server is reachable by other hosts.

JSON request bodies must be objects and cannot exceed 10,000 bytes, except
`POST /api/job-imports`, which allows 50,000 characters of text. Document
uploads use `multipart/form-data` and allow one supported file up to 25 MiB.

The static `/` page sends `Cache-Control: no-cache` and a content-based `ETag`.
`If-None-Match` revalidates it: a matching tag (including a weak tag or `*`)
returns HTTP 304 without a body. Both 200 and 304 retain the content security
policy and `X-Content-Type-Options`. JSON responses remain `no-store`.

## Endpoints

### `GET /health`

Checks that SQLite can be opened and queried.

```json
{"ok": true, "database": "ok", "time": "2026-08-22T12:00:00+00:00"}
```

The response also contains the latest run summary and currently degraded
providers. It returns HTTP 503 when the database cannot be opened or queried;
otherwise it returns HTTP 200.

### `GET /api/summary`

Returns total, active, pending, and applied counts plus the latest run summary.

```json
{
  "total": 120,
  "active": 115,
  "pending": 4,
  "applied": 8,
  "last_run": {
    "run_id": 42,
    "started_at": "2026-08-22T12:00:00+00:00",
    "completed_at": "2026-08-22T12:00:20+00:00",
    "status": "completed",
    "scraped_count": 31,
    "matched_count": 6,
    "sent_count": 4
  }
}
```

`sent_count` is a count of job listings accepted for delivery. In
`digest_urgent` mode, a digest containing four jobs contributes four; a digest
message with no jobs contributes zero. `new_count` counts new notification
identities, not every scraped listing, and `pending_count` is the undelivered
backlog after the run.

### `GET /api/jobs`

Query parameters:

- `status`: optional exact derived state: `inactive`, an application status,
  `expired`, `notified`, or `pending`; `all` disables filtering;
- `application_status`: application state, `none`, `tracked`, or `all`;
- `triage_status`: `unreviewed` or a structured triage decision;
- `role_family`: backend, Python backend, Go backend, API, or platform;
- `minimum_action_priority`: integer from 0 through 100;
- `q`: every whitespace-separated word must occur in title, company, city,
  or description, case-insensitively; `%`, `_`, and `\` are literal;
- `sort`: `newest`, `score`, or `company`;
- `limit`: integer clamped to 1 through 250; default 100;
- `offset`: non-negative row offset; default 0.

Filtering, sorting, counting, and pagination happen in SQLite. The response is:

```json
{"items": [], "total": 0, "limit": 100, "offset": 0}
```

Each item contains identity, source, derived state, application data, feedback,
location, fit, opportunity, and action-priority scores/reasons, triage state,
role family, `has_description` (boolean), URL, posting date,
and salary fields. `sort=score` prefers opportunity score and falls back to fit
score for older rows.

Lists never include `description`; SQLite computes `has_description`, and
notification payload descriptions are removed before returning rows to Python.

### `GET /api/jobs/{job_id}`

Returns one full job by its exact ID, including jobs stored only in the market
table and legacy jobs stored only in the notification table. It contains all
job-list fields plus `description`, `skills` (posting skills, required first,
as in Today), and `packet_id` (the existing packet ID or null). Stored market
descriptions take precedence over notification-table and legacy payload text.
An unknown ID returns HTTP 404 with `{"error": "job not found"}`. This route
requires the same bearer authentication as other API reads.

### `GET /api/inbox-count`

Returns `{"total": 12}`: the same total as `GET /api/today?limit=1&days=7`,
before the company cap and limit. It executes only a count; it does not load
jobs, descriptions, skills, or packets. It requires API authentication.

### Shared job filters

`GET /api/jobs` and `GET /api/today` accept `q`, repeated `source`, `work`
(`remote` or `onsite`), repeated canonical `skill`, `min_fit`, `max_years`,
`has_salary` (`1` or `0`), and `days`. Sources are ORed; `ats` includes every
`ats:*` site. All skills must occur in `job_requirements`; descriptions and
resume keywords are never a skill fallback. Unknown experience passes
`max_years`. Days use first-seen time. Empty searches and lists are ignored.
All jobs retains legacy rows without market metadata; title/company search
still finds those rows.

Automation JSON uses the same filters with plural `sources` and `skills`,
integer numeric fields, and boolean `has_salary`. Unknown keys are rejected.
Bounds: search 500 characters, at most 40 sources (80 characters each) and 40
canonical skills, fit 0–100, years 0–60, days 1–365. Numeric booleans are rejected.
`has_salary: false` selects jobs without a listed salary.

Today returns `{"items": [], "limit": 8, "total": 0}`. Total uses the same
eligibility conditions before the company cap and page limit. Any active
filter disables the company cap; an unfiltered view keeps it.

`GET /api/filter-options` returns `sources` and `skills`, each an array of
`{"value": "python", "label": "Python", "count": 3}` objects. Counts use
Inbox-eligible jobs first seen in the last 30 days, ordered most frequent
first; skills are limited to 40.
Results may be cached per database for at most 60 seconds, including after
triage, applications, or newly discovered jobs change the eligible set.

### Automations

- `GET /api/automations` returns `{"items": [...]}`.
- `POST /api/automations` creates a rule from `name`, `filters`, `actions`,
  `enabled` (default true), and `include_current` (default false), returning 201.
- `PATCH /api/automations/{id}` updates those settings.
- `DELETE /api/automations/{id}` deletes the rule and its run history.
- `POST /api/automations/preview` takes `{"filters": {...}}` and returns
  `{"count": 3, "items": [...]}`, with the first five job IDs, titles,
  companies, and fit scores. Preview performs no actions.

Rules have unique names of 1–80 characters, with at most 30 rules. Actions are
`alert`, `save`, `prepare`, and `hide`; at least one is required. Rules require
at least one effective filter. Hide cannot accompany other actions.
Responses include `automation_id`, settings, `created_at`, `updated_at`,
`job_count`, `last_run_at`, and up to ten recent job results (`job_id`, `title`,
`company`, completed `actions`, `status`, safe `detail`, and `ran_at`).

Enabled rules process at most 25 eligible jobs per run, beginning at creation
time, or all current jobs when requested. Only matched, country-eligible jobs
without triage or an application qualify. A non-hide rule takes precedence
when rules disagree. Alert uses the usual Telegram card when Telegram job alerts
are on, otherwise email when email alerts are on and set up, and marks delivery;
already notified jobs are never alerted again. Save and prepare in the same
rule continue after save has triaged the job. Prepare creates only a reviewable
draft through the dashboard packet path, capped at ten per UTC day across all
rules; overflow waits. Hide records `reject`/`other` with actor `automation`,
without matcher feedback, and suppresses urgent and digest delivery.

Each rule/job pair keeps completed actions so retries skip successful actions.
Failures use safe messages, are isolated, and stop after three failed attempts.
These routes use the existing authentication, mutation, body limit, and audit
guards. They never approve a packet or submit an application.

### Job alerts

`GET /api/job-alerts` returns
`{"telegram": bool, "email": bool, "email_configured": bool}`.
`POST /api/job-alerts` takes exactly
`{"channel": "telegram" | "email", "on": bool}` and returns the same shape.
Unknown channels, non-boolean values, missing/extra fields, invalid JSON and
oversized bodies return 400 with `{"error": "..."}`. Both routes require the
usual bearer authentication; POST also uses the same-origin and body-limit
guards as `/api/auto-apply`, and records `job_alerts_turned` in the audit log.
`email_configured` reports setup independently of the email switch.

Both channels default to on. The `runtime_state` key `job_alerts_off` holds a
JSON list of channels switched off, without a schema migration. Reads never
write; a malformed value means both on. When the switches cannot be read, that
search sends no job alerts and the next one tries again; a switch that cannot be
saved returns 503. Each change is atomic
and preserves a concurrent change to the other channel. Searches and rule
alerts read fresh state, so a restart is unnecessary.

The switches cover urgent, realtime, digest and rule job alerts; see
[operations](operations.md#email-alerts) for delivery and retry rules.
Every other message keeps coming.
An `alert` rule with neither channel available completes with `alerts are off`,
does not change `seen_jobs`, uses no alert allowance, and is not replayed when
alerts resume. Other rule actions still run.

### `GET /api/runs`

Returns up to 10,000 latest `scrape_runs` records, newest first. The
`provider_status` field is a serialized JSON string from SQLite rather than a
nested object.

### `GET /api/triggers`

Returns up to 10,000 manual trigger records, newest first.

### `GET /api/metrics`

Returns legacy delivery metrics plus recruiter screens, triage completion,
alert-to-submission time, funnel conversions, and source/channel/resume/cohort
breakdowns.

### Conversion workflow

- `GET /api/today` (each item includes `opportunity_reasons`, which may hold
  `reposted` or `warning:` labels) returns company-bounded decisions not yet triaged or applied
  to. `limit` (default 8, maximum 50), `sort=newest`, and `days` are optional.
  Each item lists the `skills` its post names, required ones first, and a boolean
  `has_description`; it does not include `description`. The response has only
  `items`, `limit`, and `total`. With `top=1` the undecided jobs of the last daily
  pick come first, marked `"top": true` and on top of `limit`, and `top` says how many
  jobs were picked. The digest uses its own pick, with full descriptions.
- `GET /api/unfinished` returns the newest active jobs with a `save`,
  `apply`, or `network_first` decision (or an undecided draft or approved packet) and no
  recorded application, plus the `total`. `limit` (default 3, maximum 50) is
  optional. The Inbox shows them as "Finish these" and Applications under "To
  finish". Opening or preparing a job never records an application.
- `GET /api/sources` returns the latest state of each job source.
- `PATCH /api/jobs/{job_id}/triage` stores a structured decision; `apply`
  creates a draft packet.
- `GET /api/market/summary` and `GET /api/market/skills` accept `window` and
  `role_family` filters and report description coverage plus employer breadth.
  Skills have one row per normalized skill, counting each posting and company
  once across requirement types. The strongest type wins: `required`, then
  `preferred`, then `mentioned`. Each skill has a display `label`, and `searchable`
  says whether the job filters know it.
- `GET /api/applications/funnel` returns stage and cohort metrics. `replies`
  counts applications with a recorded reply, any interview stage, or a rejection.
- `POST /api/jobs/{job_id}/application-packet` creates an idempotent draft.
- `GET|PATCH /api/application-packets/{packet_id}` reads or edits a draft.
- `POST /api/application-packets/{packet_id}/approve` moves a draft to
  `approved` and returns the packet. Repeating it for an approved or submitted
  packet is idempotent. It returns `400` with every reason
  when a matched requirement is unconfirmed, the introduction names a skill
  without confirmed evidence or contains a placeholder, or the packet is not
  tied to a resume file, or a tailored-resume check failed. Packet responses
  include `resume_hash`, `resume_path`, `resume_checks` (`errors`,
  `warnings`, `coverage`), a cleaned `display_title`, per-item `display_name`,
  and `approval_problems` (empty when a draft is ready to approve).
- `GET /api/application-packets/{packet_id}/resume` downloads the exact pinned
  resume as an attachment. It requires the same bearer authentication as other
  reads, serves only a file inside `resume_tailoring.output_path`, an uploaded
  document (under its original name), or the configured application resume, and
  returns `400` if the file is missing or
  its SHA-256 no longer matches the packet.
- `GET /api/jobs/{job_id}/outreach` drafts a note to the hiring team: `subject`,
  `message`, `short_message` (200 characters at most), `contacts` published in
  the posting, `people_search_url`, and `referrals`: up to three people from the
  private contacts file at that company, each with `name`, `relation`, and a
  `message` asking for a referral. It names only skills found in both the
  posting and the saved resume profile. `follow_up` is a short second message
  for a sent application, otherwise null. Nothing is stored or sent. An unknown
  job returns `400`.
- `POST /api/jobs/{job_id}/submitted` records a manual submission and channel.
  Applications recorded from mail use the site as channel, such as `greenhouse`.

Draft and approved packets that have not been applied remain in
`GET /api/unfinished` and **Applications > To finish**. In the manual flow, the
owner opens the posting, sends the application, and chooses **I applied** to
record it.

### Automatic applications

These routes control the rule-based Greenhouse worker. They import
`auto_apply` lazily; HTTP handlers do not fill or submit forms themselves.
See [automatic applications](auto-apply.md) for setup and safety rules.

- `GET /api/auto-apply` returns `{"on": bool, "problems": [str], "runs": [...],
  "questions": [...], "answers": [...], "flow": {"days": int, "steps": [...]}}`.
  Each run includes `job_id`, `title`, `company`,
  `status`, `reason`, `updated_at`, and `sent: [{"label": str, "value": str}]`.
  Each question includes `question_id`, `label`, `about` ("Your education" or
  empty), `kind`, `options`, `jobs` (the jobs needing that answer), and `suggestion`: `null` or
  `{"type": "<type name>", "value": ...}`. A suggestion's value is a string,
  list of strings, or boolean valid for this question. It is shown for review
  only; **Yes, use this** saves it through the existing answer POST below.
  Suggestions are `null` when waiting jobs disagree, and work permission
  answers retain their country-specific IDs, or a one-job ID when the country is
  unknown. Each item of `answers` has
  `question_id`, `label`, `kind`, `options`, and `value` (the current answer or
  `null`). Each step has `key`,
  `name`, `help`, `count`, and `stopped` groups (`reason`, `count`, and up to 10
  `jobs`). Kinds are `text`, `textarea`, `select`,
  `multiselect`, and `checkbox`. Treat all text as untrusted and private.
- `POST /api/auto-apply` takes exactly `{"on": true}` or `{"on": false}`.
  Switching on requires valid required details; switching off stops further
  automatic submissions. Success returns `200 {"ok": true}`.
- `POST /api/auto-apply/answers` takes exactly `question_id` (a non-empty string)
  and `value` (a string, list of strings, or boolean). The core validates the
  value against the question. Unknown IDs and invalid values return `400`.
  Success returns `200 {"ok": true}`.

All three routes require the existing host and bearer checks; POST routes also
require same-origin checks and the 10,000-byte JSON body limit. A `ValueError`
returns `400 {"error": "<its text>"}`. Successful changes write an audit event:
`auto_apply_turned` with `on`, or `auto_apply_answer_saved` with `question_id`.
Answer values are never included in those audit details. Responses use
`Cache-Control: no-store`; the page excludes this overview from session storage.

**Applications > Auto-apply** shows the switch and setup problems, missing
questions with fitting controls, then jobs tried but not sent: `skipped` is
**Skipped**, and pending work or safe `retry` is **Working**. **Applications >
Sent for you** shows each `confirmed` (**Sent**) and `unsure` (**Not sure**) run
with its steps, the `sent` values, and `left_empty`, the labels of questions the
form asked that got no value. Both lists are behind disclosures. The worker skips
jobs it cannot finish and reports why rather than waiting for a person.

### Document library

`GET /api/documents` returns documents newest first, including processing
state, errors, the `use_for_scraping` flag, `is_current_cv`, and nested keyword
rows.

`GET /api/profile` returns what Job Radar reads from the CV in use: `source`
(`uploaded` or `configured`), `file_name`, `updated_at`, `skills`, `roles`,
`primary_languages`, and `years_of_experience`. It never returns the path or the
CV text. An unreadable CV gives a null `file_name` and empty lists.

`POST /api/documents` accepts exactly one multipart field named `document`, plus
an optional `use_as_cv` field (`true` or `false`, default `false`). A CV must be a
PDF and takes effect only after processing finds at least one known skill in its
text layer; until then, and after a failure, the previous CV stays in use.
PDF, DOCX, Markdown, and UTF-8 text files are accepted. A valid upload is stored
in the queued state, returns HTTP 202, and is processed by a single background
worker. Interrupted queued/processing work is resumed when the UI server
starts.

`PATCH /api/documents/{document_id}` accepts:

```json
{"use_for_scraping": true}
```

or `{"use_as_cv": true}` to make a processed PDF the CV, and `false` to stop using
it. The CV chosen before it, or the configured paths, then apply again.

Keyword review routes are:

- `POST /api/documents/{document_id}/keywords` with `keyword` and optional
  boolean `enabled`;
- `PATCH /api/documents/{document_id}/keywords/{keyword_id}` with `keyword`,
  `enabled`, or both;
- `DELETE /api/documents/{document_id}/keywords/{keyword_id}`;
- `DELETE /api/documents/{document_id}` to remove its source file and all
  keywords;
- `POST /api/documents/{document_id}/retry` re-queues a `failed` or `ready`
  document and extracts again (`202`; `404` unknown id; `409` while queued or
  processing). Reprocessing replaces only unused extracted suggestions; enabled
  and manual keywords are kept.

Failed documents store a short, user-facing reason (for example, a scanned PDF
without OCR installed); technical details go to the UI log only.

Extracted candidates start disabled. Known skills from the shared taxonomy are
suggested first; other phrases are filtered for filler words, adverbs, numbers,
and overlap with already-kept terms (at most 70 suggestions). Only enabled keywords belonging to a
ready document with `use_for_scraping` enabled are loaded into the next scraper
run. All mutations write audit-log events.

### Job imports

These routes add a job from a screenshot, document, or pasted text. Everything is
read on this machine, and no link is opened.

- `GET /api/job-imports` returns `{"items": [...]}`, the newest 50.
- `POST /api/job-imports` accepts a multipart `document` with an optional `prepare`
  field (`true` or `false`), or JSON `{"text": "...", "prepare": false}`. It
  returns `202` with the queued import. Images are PNG, JPG, or WebP up to 15 MiB
  and 40 megapixels; PDF, DOCX, MD, and TXT files go up to 25 MiB; text up to
  50,000 characters. HEIC is refused.
- `PATCH /api/job-imports/{id}` takes any of `title`, `company`, `location`, and
  `url`. It adds the job once title and company are known, and corrects a job that
  was already added, which keeps its `job_id`. A job found on a job site keeps its
  published details: a different value returns `400`, unless the new title and company
  match another job, or a new link leads to another or a new one. The import then
  points to that job.
- `POST /api/job-imports/{id}/retry` reads a `failed` or `needs_details` import
  again, or repeats a failed preparation (`202`; `404` unknown; `409` otherwise).
- `DELETE /api/job-imports/{id}` removes the record and its file. The job stays.

```json
{"import_id": "...", "original_name": "post.png", "origin": "web",
 "status": "added", "error": null,
 "fields": {"title": "Backend Engineer", "company": "Acme Labs", "location": "Pune",
            "url": "", "emails": [], "required_experience": 3, "skills": ["python"]},
 "text": "first 4,000 characters", "job_id": "...", "match_score": 9,
 "warning": null, "prepared": false, "created_at": "..."}
```

`status` is `queued`, `processing`, `needs_details` (title or company missing),
`added`, or `failed`. `warning` says why the rules would have hidden the job, that
the fit is low, or that you already decided on it. With `prepare`, a preparation
problem leaves the job `added` and explains itself in `error`. A Markdown or text
file whose headings each name a role and give at least two of company, location,
and how to apply becomes one import per job, 20 at most.

### `POST /api/triggers`

Queues one normal pipeline run in a single-worker executor.

```json
{"trigger_id": 17, "status": "queued"}
```

Successful queueing returns HTTP 202. The route allows at most one accepted
request per server process every 30 seconds. This does not guarantee the run
starts: it can later fail because another process owns the main run lock.
Inspect `GET /api/triggers` for final status and error.

### `PATCH /api/jobs/{job_id}`

`job_id` may be a full ID or uniquely resolvable prefix. The body can contain
one or more supported actions:

```json
{
  "active": true,
  "application_status": "recruiter_screen",
  "contacted": true,
  "notes": "Recruiter call complete",
  "next_follow_up_at": "2026-08-28T09:00:00+05:30",
  "interview_at": null,
  "resume_version": "backend-v3",
  "channel": "referral",
  "rejection_reason": null
}
```

Rules:

- `active` must be JSON boolean;
- `application_status` uses canonical planned/submitted/screen/assessment/
  interview/hiring-manager/final/offer/rejected/withdrawn/ghosted stages;
- legacy `applied`, `screening`, and `interview` inputs map to canonical stages;
- stage changes require an existing application;
- `contacted` (you wrote) and `replied` (the company wrote) act only when exactly
  `true`. Both restart the follow-up clock; only `replied` counts as a reply in the
  funnel and sets `last_reply_at` in the job lists;
- `applied` or `POST /api/jobs/{job_id}/submitted` turns a `planned` application into
  a sent one; any other application keeps its first date;
- detail updates require an existing application;
- unknown body keys are ignored, but at least one recognized action is needed;
- successful mutations append a `web` actor row to `audit_log`.

## Speed of the lists

`idx_market_jobs_inbox` is a partial, covering index for the Inbox conditions. Today and
the count find their job IDs in it and read full rows only for the jobs shown. On a copy
of a 43,000-job database the Inbox request fell from 113 to 10 ms of CPU time.

## Error responses

Errors use:

```json
{"error": "message"}
```

Relevant status codes are 400 for invalid input or query values, 401 for a
missing/invalid token, 403 for cross-origin mutation rejection, 404 for unknown
routes or job IDs, 429 for trigger rate limiting, and 500 for selected SQLite failures.

## API limitations

- There is no TLS termination, user management, token rotation, or role model.
- The static page is unauthenticated even when the JSON API is protected.
- `/health` reports database access, the latest run, and persisted degraded
  providers, but does not call Telegram or external sources live.
- The API is internal and not versioned; document and test compatibility before
  adding external clients.
