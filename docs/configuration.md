# Configuration reference

Job Radar reads YAML from `JOB_RADAR_CONFIG_PATH`, defaulting to `config.yaml`.
The loader requires `searches` to be a list and `resume`, `scraping`, and
`matching` to be mappings. Most deeper values are converted when used, so an
invalid type or number normally fails at run time with a conversion error.

## Precedence

1. Environment variables override only the paths or settings explicitly listed
   in the environment table below.
2. Values in the private sibling `<stem>.local.yaml` override the selected YAML
   file (for example, `config.local.yaml` beside `config.yaml`).
3. Values in the selected YAML file override code defaults.
4. Missing optional values use defaults embedded in the consuming module.

Keep personal settings in `config.local.yaml`, which Git and Docker builds
ignore. It loads automatically, including for backups: mappings merge by key at
every level, while lists and single values replace the base value. An empty
local file changes nothing. Both files must contain mappings; invalid YAML or
a different top-level type raises a `ValueError` naming the file. Runtime
validation checks the merged result.

For example, a private `config.local.yaml` can replace locations and the entire
search list while changing only the daily limit under `auto_apply`:

```yaml
matching:
  allowed_countries: [India]
searches:
  - name: local-backend
    site_name: [indeed]
    search_term: Python developer
    location: Bengaluru
    country_indeed: India
auto_apply:
  max_per_day: 3
```

Docker needs an explicit read-only bind mount of the local file next to the
container's selected config, for example
`./config.local.yaml:/app/config.local.yaml:ro`. Mount it into each service
that should use it; the image does not include it.

`JOB_RADAR_RESUME_PATHS` is the only environment variable that mutates the
loaded YAML structure: it replaces `resume.paths` with a comma-separated list.
Keep personal absolute paths there rather than in the tracked `config.yaml`,
which ships a generic relative placeholder.

A CV uploaded in the UI with "Use as my CV" wins over `resume.paths` and
`JOB_RADAR_RESUME_PATHS` for applications and the profile. The configured paths apply
again when no uploaded CV is in use. `JOB_RADAR_APPLICATION_RESUME_PATH` still
wins over both for the file that applications attach.

Managed documents are not YAML configuration. Their metadata and reviewed
keywords live in SQLite, while source files live under
`JOB_RADAR_DOCUMENTS_PATH` (default `data/documents`).

## Required sections

### `telegram`

The YAML values are descriptive placeholders. Delivery credentials are read
from `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` after `.env` is loaded.

### `resume`

| Key | Type | Default | Meaning |
|---|---|---|---|
| `paths` | list of paths | required unless legacy `path` exists | Resume PDFs hashed and parsed together. |
| `cache_path` | path | `data/resume_profile.json` | Derived profile cache. |

Every configured PDF must exist. A changed file hash or profile format version
rebuilds the cache. Skill extraction uses the shared taxonomy in
`job_radar/skills.py`; it is not a general resume parser.

### `resume_tailoring`

| Key | Type | Default | Meaning |
|---|---|---|---|
| `enabled` | bool | `false` | Build a per-job resume from verified facts when a packet is prepared. |
| `facts_path` | path | `resumes/facts.yaml` | Private verified-facts file; `JOB_RADAR_RESUME_FACTS_PATH` overrides it. |
| `output_path` | path | `data/tailored-resumes` | Owner-only, content-addressed tailored PDFs and check reports. |
| `page_size` | `A4` or `Letter` | `A4` | PDF page size. |
| `max_pages` | int | `2` | More pages is a blocking check failure. |
| `min_bullets_per_role` / `max_bullets_per_role` | int | `2` / `4` | Verified bullets kept per role. |
| `max_projects` | int | `2` | Most relevant projects kept. |
| `max_skills` | int | `14` | Skills listed, job-required ones first. |
| `max_keyword_mentions` | int | `3` | Times one job keyword may appear before extra bullets are skipped. |

Start from `docs/resume-facts.example.yaml`. Only items with `verified: true`
are used. Check the file with `.venv/bin/python -m job_radar.resume_builder
--lint`, and preview one job with `--job <job_id>`. When enabled and the facts
file is missing or invalid, preparing a packet fails with that reason instead of
silently falling back to the static resume.

### `scraping`

| Key | Type | Default | Meaning |
|---|---|---|---|
| `searches_per_run` | integer | `2` | Rotating non-`always_run` searches selected per run. |
| `cooldown_minutes` | integer | `120` | First provider cooldown after HTTP 429 or eligible empty-run breaker. |
| `max_cooldown_minutes` | integer | `720` | Exponential cooldown ceiling. |
| `max_posting_age_days` | integer | `14` | Added as freshness where supported and forwarded to external sources. |
| `empty_run_circuit_breaker` | integer | `6` | Consecutive empty successes before an historically productive provider is cooled down. |

### `matching`

| Key | Type | Default | Meaning |
|---|---|---|---|
| `minimum_score` | integer | `6` | Final alert threshold. |
| `max_alerts_per_run` | integer | `10` | Maximum pending Telegram messages attempted in one run. |
| `pending_expiry_days` | integer | `7` | Lifetime of an undelivered pending job. |
| `maximum_required_years` | integer | `5` | Hard experience ceiling: a job whose lowest asked years are higher is excluded. With detected CV years the ceiling is CV years plus two, but never above this value. |
| `years_of_experience` | integer | `0` | Fallback experience when the CV has no detected years; shipped config uses `3`. A range `a-b years` asks for `a`, like `a+ years`. A job that asks for more than these years but not more than the maximum passes and is labelled `4+ years stretch` in its match reasons. |
| `minimum_salary` | number | `0` | Hard exclusion only when a listed maximum salary is below this value. `0` disables it. |
| `company_blacklist` | list | empty | Normalized exact-company exclusions. |
| `company_allowlist` | list | empty | When non-empty, excludes every company not present. |
| `allowed_countries` | list | `[India]` | Home-country allowlist for ordinary on-site/hybrid roles and remote-region restrictions. Empty allows all. |
| `allow_global_remote` | boolean | `false` | Accept explicitly worldwide/global remote listings; a listing restricted to a different country remains excluded. |
| `allow_relocation` | boolean | `false` | Accept foreign on-site or hybrid listings only when the title, location, or description offers relocation help or visa sponsorship. "Willing to relocate" is a demand, not an offer. A job outside `allowed_countries`, also a remote one, stays excluded when its text requires foreign residence (unless relocation help is offered), a foreign work right (unless visa sponsorship is offered), citizenship, or a security clearance. |
| `excluded_seniority_title_terms` | list | built-in seniority list | Hard title exclusions evaluated first. |
| `excluded_title_terms` | list | empty | Additional hard, token-aware title exclusions. |
| `other_stack_title_terms` | list | empty | Hard title exclusions for another stack (`other stack: <term>`), except when the term is a CV primary language or the title names a CV primary language. Profiles without `primary_languages` retain the Python/Go skill rule. |
| `seniority_penalty_terms` | list | empty | First matching term subtracts two points when not already hard-excluded. |

A title with no target role and no resume-profile skill is excluded as
`off-target title` before skill-only scoring. A role explicitly named by the CV
also qualifies as a target title and scores eight role points. Engineer and
developer variants are equivalent, as are full stack and full-stack.

HN Who's Hiring candidate introductions are excluded as `job seeker post`,
including stored listings. HN on-site and hybrid posts must name an allowed
country or city in the title or description, or explicitly offer relocation
when `allow_relocation` is enabled. Work mode comes from the headline before
the body; `ONSITE` and `no remote` cannot become remote from a body mention.
Remote regions are checked against the country allowlist, including EEA/EU
and US/CAN restrictions. `Remote (Full-time)` has no place restriction.

Hard exclusions always win, even when deterministic or semantic scores are
high. See [Architecture](architecture.md) for lifecycle order.

## Search generation

### `dynamic_searches`

| Key | Type | Default | Meaning |
|---|---|---|---|
| `enabled` | boolean | `true` | Generate searches from the resume profile; false uses static searches. |
| `role_limit` | integer | `4` | Maximum generated roles, with a minimum effective value of one. |
| `site_name` | string or list | `[linkedin, google]` | Sites used by each generated search. |
| `search_variants` | list | none | Optional named, provider-specific generated-search variants. Each can override `site_name`, `location`, `is_remote`, `job_type`, `hours_old`, `results_wanted`, and add a `query_suffix`. |
| `location` | string | `India` | Search location and Google-query suffix. |
| `is_remote` | boolean | `true` | JobSpy remote filter. |
| `job_type` | string | `fulltime` | JobSpy job type. |
| `hours_old` | integer | `6` | Freshness for generated searches. |
| `results_wanted` | integer | `20` | Requested results per site and search. |

The production configuration uses two LinkedIn variants: an unbounded global
remote search and a global hybrid/relocation search. A null `location` leaves
the provider location unbounded. The `market_intelligence` searches cover India.
Job Radar still rejects a
remote job that explicitly restricts work to a country outside
`matching.allowed_countries`; global discovery is not a claim of work
authorization.

### `searches[]`

Each search accepts JobSpy keyword arguments plus:

- `name`: required operational identifier used in logs and run history;
- `always_run`: excludes the entry from rotation and selects it every run;
- `site_name`: a string or list; each site is executed independently;
- `google_search_term`: provider-specific Google query.

Indeed requires `country_indeed`. It must not combine `hours_old` with both
`job_type` and `is_remote`; Job Radar validates this before invoking JobSpy.

## External sources

### `external_sources`

| Key | Type | Default | Meaning |
|---|---|---|---|
| `enabled` | boolean | `false` | Master switch for all external adapters. |
| `timeout_seconds` | integer | `30` | Shared HTTP timeout. |
| `user_agent` | string | `JobRadar/1.0 personal job search` | Requests session user agent. |
| `cooldown_minutes` | integer | `120` | First external-source cooldown. |
| `max_cooldown_minutes` | integer | `720` | External-source cooldown ceiling. |
| `sources.<name>.enabled` | boolean | `false` | Enables a registered adapter. |
| `sources.<name>.interval_hours` | number | `6` | Minimum interval between persisted attempts. |

Supported source names are `hn_whos_hiring`, `cutshort`, `hirist`, `employer_boards`, `ats_apis`,
`himalayas`, `remoteok`, `jobicy`, `weworkremotely`, `workable`, `mail_alerts`, and
`discovery`. Source-specific keys are documented in [Sources](sources.md).

`employer_boards` is enabled in the shipped configuration with a 0.4-hour
interval, `batch_size: 100` employers from eligible listings, and
`countries: [india]`. It then checks `directory_batch_size` supplied boards
(default `40`; `0` disables the directory step), sharing the same two-minute
budget and eight workers. Directory boards are saved for any opening in
`countries` or a suitable remote engineering job; known boards are skipped.
A finished directory round restarts 30 days after its start. See
[Employer boards](sources.md#employer-boards) for cursor and failure behavior.

`workable` is enabled in the shipped configuration with `interval_hours: 1`,
`country: india`, and `pages`: `backend-engineer`, `backend-developer`,
`software-engineer`, `software-developer`, `python`, `golang`, `devops-engineer`,
`full-stack-developer`, and `ai-engineer`. Country defaults to `india`; both
country and page names must be safe path parts. Requests use search paths without
query strings, wait two seconds between pages, and never follow pagination
tokens. See [Workable](sources.md#workable) for coverage limits.

`mail_alerts` is enabled in the shipped configuration with a 0.4-hour interval and reuses `JOB_RADAR_SMTP_USER` and `JOB_RADAR_SMTP_PASSWORD` for IMAP login. `JOB_RADAR_IMAP_HOST` defaults to `imap.gmail.com`; the connection always uses TLS port 993.

### `ats_companies[]`

Static ATS targets contain:

- `name`: display company name;
- `provider`: `greenhouse`, `lever`, `ashby`, or `smartrecruiters`;
- `slug`: provider-specific public job-board identifier.

Discovered companies are merged with this list at run time.

## Market workflow and notifications

### `market_intelligence`

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Persist all evaluated jobs and run the independent market sample. |
| `interval_hours` | `6` | Minimum interval between market sampling attempts. |
| `searches_per_run` | `2` | Rotating backend/platform role searches per due attempt. |
| `site_name` | `[linkedin, naukri]` | Production uses `[linkedin]`. Providers used for independent India sampling. |
| `retention_days` | `30` | Detailed sighting retention; canonical jobs remain. |

`workflow.daily_capacity` (default 3) is how many jobs each digest picks, one per
company. `workflow.company_limit` defaults to two immediate alerts from one company
per run.

`notifications.mode` is `digest_urgent` by default. `digest_hours`
(default `[9]`) lists the hours of the daily digests in
`timezone` (`Asia/Kolkata`); a lone `digest_hour: 9` still works. Each one is sent
once a day. Only the latest hour that has passed counts, so a digest missed while
the Mac slept is not sent on top of the next one. The first digest of the day is
sent when Telegram job alerts are on; a later one only when there are jobs to
pick. With only email active, an empty digest closes without sending.
When neither channel is available, slots stay open. Immediate delivery additionally
requires country eligibility, a posting age of at most 24 hours, and `urgent_priority` (default 75, production 70). At most
`matching.max_alerts_per_run` are sent per run.

Telegram and email job alerts have separate saved switches in
**Automations > Job alerts** or `/alerts`; both default to on. They take effect
from the next search without changing YAML. See
[email alerts](operations.md#email-alerts) for setup, retries and what keeps coming.

Telegram job cards include fit score, action priority, match reasons, source,
posting age, and experience when available. Their inline actions are backed by
the same triage/application state as the local UI. `/help`, `/today`, and
`/saved` provide compact command views; `/today` lists the undecided jobs of the last pick,
while `/saved` reads jobs whose triage decision is `save`. Telegram link
previews are disabled for Job Radar messages to keep cards readable on mobile.

JobSpy searches always read the newest page. `hours_old` is a ceiling: each search
looks back only to its last success. `scraping.fetch_descriptions` (default
`false`, production `true`) reads full text for promising LinkedIn and Greenhouse
jobs before the final match. A normal run reads at most four LinkedIn job pages,
ordered across current and stored candidates by highest action priority, highest
match score, then newest first-seen time (see [Sources](sources.md)). With market
intelligence disabled, the current run's candidates are read first. Dry runs read
only those, without writing.

## Applications, monitoring, backups, and semantic scoring

### `applications`

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` when section is used | Enables command polling and reminder checks. |
| `stale_after_days` | `7` | No-contact age before an active application is stale. |
| `reminder_interval_hours` | `24` | Minimum interval between reminder checks. |
| `max_reminders_per_message` | `10` | Maximum application rows in one reminder. |

Application settings control tracking and reminders. In the manual flow,
packet approval records owner review; open the posting to send the application yourself, then choose
**I applied**. Old submission settings are accepted when loading an older
configuration and have no effect.

### `auto_apply`

Automatic applications have a separate on/off state controlled under
**Applications > Auto-apply** or by `POST /api/auto-apply`. The YAML
section supplies limits and private paths; adding it alone does not switch on
submission. Missing or invalid required details prevent switching on. See
[automatic applications](auto-apply.md) for the full contract.

| Key | Default | Meaning |
|---|---|---|
| `minimum_priority` | `50` | Minimum action priority for a suitable job. |
| `max_per_day` | `10` | Daily automatic-application cap. |
| `max_per_company_30d` | `2` | Maximum applications per normalized company in the last 30 days; `0` disables this cap. Counts each job once across non-planned applications and sent or uncertain form runs, excluding the job being filled in. Checked again before Submit. |
| `max_age_days` | `3` | Maximum posting age for a job that has never been tried. |
| `answer_wait_days` | `14` | Days from the first form attempt during which a tried job can still be filled in after missing answers are saved; never less than `max_age_days`. |
| `answers_path` | `resumes/answers.yaml` | Private verified profile and answer details. Start from `docs/answers.example.yaml`. |
| `saved_answers_path` | `resumes/saved-answers.json` | Validated answers saved from the UI, atomically written with mode `0600`. |
| `profile_path` | `~/Library/Application Support/JobRadar/chrome` | Persistent private Chrome profile used by the Greenhouse browser. |
| `evidence_path` | `data/application-evidence` | Private application evidence. |
| `headless` | `false` | Whether the application browser runs without a visible window. |

The worker checks every 30 seconds. It sends saved details and exact form
answers, the resume, and a cover letter to Greenhouse; it does not use an AI
model. Unknown or blocked answers, unsupported forms, missing attachments, or
verification that cannot finish stop that job. Confirmation is required to
record an application. An uncertain submission is not sent again; temporary
failures may retry only if Submit was certainly not pressed.

Before Chrome starts, a public Greenhouse question check can skip a form with
blocked or unanswered required, non-voluntary questions. It checks only
unambiguous single-field questions; location and phone-country widgets,
uploads, hidden and unknown fields are left to the browser. Fetch errors,
redirects, other HTTP statuses and unusual JSON also fall back to Chrome. The
browser remains the final check before Submit. A validated board retained by
the Greenhouse source resolves employer-domain links; otherwise the company
must have exactly one known board.

Missing-answer alerts list the questions and link to **Applications > Applied
for you** at `notifications.ui_url` (default `http://127.0.0.1:8765`). They
include the last day to answer and a link to the same form for applying by
hand. The worker sends at most one reminder per day while applications wait
and automatic applications are on, excluding the first alert's day. Dates use
`notifications.timezone` (default `Asia/Kolkata`); a failed reminder does not
consume the day's send. The longer answer window does not override closed
postings, previous applications, duplicate protection, or application limits.

### `monitoring`

| Key | Default | Meaning |
|---|---|---|
| `all_provider_failure_alert_runs` | `3` | Consecutive all-provider failures before an outage alert. |
| `provider_failure_alert_runs` | `3` | Per-provider failure streak before degradation alerting. |

### `backups`

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` | Honored by the backup CLI and the daily backup after a scheduled run. The Docker scheduler calls the backup function directly. |
| `path` | `data/backups` | Backup destination. |
| `retention_days` | `7` | Backup files older than this are removed after a successful backup. |

### `semantic`

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Enables the optional OpenAI embedding stage. |
| `model` | `text-embedding-3-small` | Embedding model name. |
| `borderline_min_score` | `4` | Lowest deterministic score sent for semantic comparison. |
| `borderline_max_score` | `8` | Highest deterministic score sent for semantic comparison. |
| `minimum_similarity` | `0.45` | Similarity required for a bonus. |
| `maximum_bonus` | `4` | Maximum points added. |
| `max_jobs_per_run` | `10` | Maximum jobs embedded per run. |
| `fail_open` | `true` | Preserve deterministic results when the API call fails. |

The request contains a compact role/skill profile and up to 4,000 characters
of title, company, and description text per candidate.

## Environment variables

| Variable | Default | Used by |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | none | Telegram validation, sends, polling, and callbacks. |
| `TELEGRAM_CHAT_ID` | none | Delivery target and command authorization. Must be numeric. |
| `OPENAI_API_KEY` | none | Required only when semantic scoring is enabled. |
| `JOB_RADAR_CONFIG_PATH` | `config.yaml` | Main configuration loader. Read when `main.py` is imported. |
| `JOB_RADAR_DATABASE_PATH` | `data/jobs.db` | SQLite consumers. Read when their modules are imported. |
| `JOB_RADAR_LOCK_PATH` | `data/job-radar.lock` | Single-instance lock. |
| `JOB_RADAR_RESUME_PATHS` | none | Comma-separated override for `resume.paths`. |
| `JOB_RADAR_RESUME_FACTS_PATH` | none | Private override for `resume_tailoring.facts_path`. |
| `JOB_RADAR_CONTACTS_PATH` | `resumes/contacts.csv` | Private CSV of people you know, see [People you know](operations.md#people-you-know). |
| `JOB_RADAR_DOCUMENTS_PATH` | `data/documents` | Writable source-file storage for UI-managed documents. |
| `JOB_RADAR_IMPORTS_PATH` | `data/job-imports` | Owner-only storage for files added as jobs. |
| `JOB_RADAR_TESSERACT_CMD` | auto-detected | Optional Tesseract executable path for scanned documents and job screenshots. |
| `JOB_RADAR_UI_TOKEN` | empty | Bearer token for UI API routes; required for non-loopback binds. |
| `JOB_RADAR_ALLOW_NONLOCAL_UI` | unset | Must equal `1` to bind the UI outside loopback. |
| `JOB_RADAR_INTERVAL_SECONDS` | `1800` | Docker scheduler scrape interval; must be positive. |
| `JOB_RADAR_BACKUP_INTERVAL_SECONDS` | `86400` | Docker backup interval; must be positive. |
| `JOB_RADAR_BACKUP_PATH` | `data/backups` | Docker scheduler backup destination. |
| `JOB_RADAR_BACKUP_RETENTION_DAYS` | `14` | Docker backup retention. |
| `JOB_RADAR_SQLITE_WAL` | `1` | Set to `0` to skip requesting SQLite WAL mode. |
| `JOB_RADAR_SMTP_USER` / `JOB_RADAR_SMTP_PASSWORD` | empty | SMTP account for alert email; email is off without both. |
| `JOB_RADAR_EMAIL_TO` / `JOB_RADAR_SMTP_HOST` | SMTP user / `smtp.gmail.com` | Alert recipient and TLS (port 465) server. |
| `JOB_RADAR_IMAP_HOST` | `imap.gmail.com` | Readonly job-alert and application mail over TLS port 993. |
| `JOB_RADAR_APPLICATION_RESUME_PATH` | empty | Optional application resume; packet evidence and downloads use only this file, else the CV uploaded in the UI, else the first existing `resume.paths` entry. |
| `JOB_RADAR_APPLICATION_POLL_SECONDS` | `30` | Telegram command and watchdog poll interval. |
| `GOOGLE_CSE_KEY` / `GOOGLE_CSE_ID` | empty | Optional Google Programmable Search credentials for reliable ATS discovery. |

ATS discovery prefers Google Programmable Search when both CSE values are set,
then falls back to DuckDuckGo HTML and Lite endpoints.

The main and web entrypoints load ordinary `.env` values before runtime
validation, including Telegram, OpenAI, and UI credentials. Export `.env`
before starting Python when it contains `JOB_RADAR_CONFIG_PATH`,
`JOB_RADAR_DATABASE_PATH`, or other module-level path settings, because those
path constants are evaluated during module import. Docker Compose and the
systemd units inject the environment before Python starts.
