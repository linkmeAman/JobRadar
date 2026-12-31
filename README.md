# Job Radar

Job Radar is a Python 3.14+ automation that builds searches from the latest
resume, scrapes JobSpy providers independently, ranks listings by fit and
opportunity quality, deduplicates them in SQLite, sends the strongest new
matches through Telegram, prepares application packets, and tracks replies. It
runs to completion every 30 minutes under systemd. A small localhost-only UI is
available for reports and manual triggers; there is no external database or
Google Sheets integration.

Job Radar can apply to suitable Greenhouse jobs by itself using saved answers,
the resume, and a cover letter. It uses rules, never guesses, and records an
application only after confirmation. Enable or disable it under
**Applications > Auto-apply**; it starts off. See
[automatic applications](docs/auto-apply.md) for setup, limits, and stop reasons.

## What it looks like

The flow below is a design made with Google Stitch, not a screenshot.

![Google Stitch design of the full Job Radar flow](docs/images/how-it-works.png)

The dashboard photos show invented demo data.

![Inbox with new matches and the selected job](docs/images/inbox.png)

![Auto-apply with the automatic application switch and recent job flow](docs/images/applied-for-you.png)

[See all dashboard photos](docs/screens.md).

## Set up your own copy

1. Clone this repository and enter its folder: `git clone <repository-url> JobRadar`,
   then `cd JobRadar`.
2. Create `.venv` and install both requirements files using the
   [platform setup commands](#setup).
3. Run `cp .env.example .env` and fill in your credentials. Put your PDF at
   `resumes/resume.pdf` (create `resumes/` first). For local runs, set
   `JOB_RADAR_RESUME_PATHS=resumes/resume.pdf` in `.env`; the example uses Docker's
   `/app/resumes/resume.pdf` path.
4. Optionally create `config.local.yaml`; its YAML values override `config.yaml`
   (Docker needs [one extra mount](docs/configuration.md#precedence) for it).
   For automatic applications, optionally copy
   [`docs/answers.example.yaml`](docs/answers.example.yaml) to
   `resumes/answers.yaml` and complete it; see [automatic applications](docs/auto-apply.md).
5. Start the [local UI](#local-ui) or a [normal run](#normal-run), choose
   [Docker](#docker-deployment), or run `deploy/macos/install.sh` for the three
   [macOS services](docs/macos-services.md).

| Personal information | Local file | Git policy |
|---|---|---|
| Credentials and machine paths | `.env` | never committed |
| Resume, answers, contacts, verified facts | `resumes/` | never committed |
| Search and matching overrides | `config.local.yaml` | never committed |
| Jobs, documents, logs, generated packets | `data/`, `output/` | never committed |

## Runtime flow

```text
resume PDFs
  -> cached roles and skills
  -> rotating resume-generated JobSpy searches
  -> scheduled HN, Cutshort, Hirist, ATS, and discovery adapters
  -> per-provider scrape, cooldown, and health status
  -> deterministic exclusions and relevance score
  -> optional semantic score for borderline jobs
  -> normalized-URL dedupe with legacy-ID migration
-> ranked pending queue with seven-day expiry
-> one Telegram message per job
  -> scrape_runs audit record
```

A process lock at `data/job-radar.lock` prevents a manual invocation from
overlapping a systemd run.

## Repository layout

```text
Radar/
├── job_radar/                 Python package
│   ├── main.py                CLI and orchestration
│   ├── web/                   standard-library report UI
│   ├── scraper.py             JobSpy provider isolation
│   ├── sources/               HN, Cutshort, and Hirist adapters
│   ├── matcher.py             resume relevance rules
│   ├── resume_profile.py      PDF extraction and profile cache
│   ├── resume_builder.py      verified-facts tailored resumes
│   ├── skills.py              shared skill taxonomy
│   ├── search_generator.py    resume-derived search terms
│   ├── dedupe.py              SQLite identity and delivery state
│   ├── application_tracker.py Telegram commands and reminders
│   ├── application_worker.py  Telegram commands, imports, and run watchdog
│   ├── opportunity.py         0-100 opportunity-quality ranking
│   ├── notifier.py            Telegram Bot API transport
│   ├── scrape_state.py        cooldowns, rotation, and run history
│   ├── scheduler.py            Docker scrape and backup loop
│   ├── backup.py               SQLite backup and retention CLI
│   └── semantic.py             optional borderline scoring
├── tests/                     offline test suite and fixtures
├── docs/                      detailed architecture and operations reference
├── deploy/                    systemd service and timer
│   └── macos/                 versioned per-user LaunchAgent definitions
├── Dockerfile                 Docker image definition
├── docker-compose.yml         scheduler and UI services
├── .env.example               credentials and Docker defaults template
├── data/                      runtime SQLite and resume cache
├── config.yaml                searches and runtime settings
├── requirements.txt           Python dependencies
├── README.md                  setup and operations guide
└── PROJECT.md                current technical reference
```

## Detailed documentation

The [documentation index](docs/README.md) links the in-depth architecture,
configuration, source, database, web API, operations, development, security,
and documentation-change references. Use this README for setup and common
operations; use `docs/` for behavioral contracts and maintenance guidance.

## End-to-end flow

```mermaid
flowchart TD
    A[systemd timer or manual command] --> B[Load config and environment]
    B --> C[Acquire single-instance lock]
    C --> D[Validate Telegram target]
    D --> E[Process /applied, /contacted, and /status commands]
    E --> F[Refresh resume profile when PDFs change]
    F --> G[Generate rotating resume-aligned searches]
    G --> H[Run JobSpy searches independently]
    F --> I[Run due HN, Cutshort, and Hirist adapters]
    H --> J[Merge provider results and record cooldowns]
    I --> J
    J --> K[Deterministic resume matcher]
    K --> L{Semantic scoring enabled?}
    L -- yes --> M[Score borderline listings]
    L -- no --> N[Keep deterministic scores]
    M --> O[Select listings above threshold]
    N --> O
    O --> P[URL-aware SQLite deduplication]
    P --> Q[Rank pending notifications]
    Q --> R[Send Telegram job alerts]
    R --> S[Mark accepted messages notified]
    E --> T[Daily stale-application check]
    T --> U[Send follow-up reminder when due]
    S --> V[Persist scrape run history]
    U --> V
    V --> W[Release lock and exit]
```

Dry-run follows the same scrape and matching branches but skips Telegram
validation, command polling, reminders, search-state writes, deduplication
writes, and run-history writes.

## Setup

Create a Python 3.14 or later virtual environment and install the project
dependencies. The requirements select current NumPy and pandas releases that
support Python 3.14+.

### Linux / macOS

```bash
python3.14 -m venv .venv
. .venv/bin/activate
pip install -U -r requirements.txt
pip install --no-deps -r requirements-jobspy.txt
```

When the Hirist adapter is enabled, install its Patchright Chromium runtime:

```bash
.venv/bin/patchright install chromium
```

### Windows

```cmd
py -3.14 -m venv .venv
.venv\Scripts\activate
pip install -U -r requirements.txt
pip install --no-deps -r requirements-jobspy.txt
```

On Windows with Hirist enabled, run
`.venv\Scripts\patchright install chromium` after installing requirements.

Create `.env` in the project root:

```bash
TELEGRAM_BOT_TOKEN=123456789:your_complete_botfather_token
TELEGRAM_CHAT_ID=your_personal_chat_id
```

Send `/start` to the bot before the first run. `.env` is ignored by Git.

Optional path and UI settings:

- `JOB_RADAR_CONFIG_PATH`: configuration file (default `config.yaml`).
- `JOB_RADAR_DATABASE_PATH`: SQLite database (default `data/jobs.db`).
- `JOB_RADAR_LOCK_PATH`: run lock (default `data/job-radar.lock`).
- `JOB_RADAR_DOCUMENTS_PATH`: uploaded document storage (default
  `data/documents`).
- `JOB_RADAR_TESSERACT_CMD`: optional Tesseract executable override for scanned
  document OCR; common Homebrew paths are detected automatically.
- `JOB_RADAR_UI_TOKEN`: bearer token for UI API requests when set; required
  whenever the UI binds outside loopback.

## Local UI

The UI is a localhost-only, standard-library workflow page. The sidebar (on a
phone: the bottom bar and **More**) opens these views:

- **Inbox** lists new matches to decide on, newest first, for the last 7 days
  unless you pick another date. The job beside the list shows which of its
  skills your CV has, and can be opened, prepared, saved, skipped, or marked as
  applied. "Finish these" lists saved and prepared jobs you have not applied to.
- **All jobs** holds every stored job, with job-state and application-state
  filters, sorting by newest/match/company, and pagination. A row opens the job
  in a panel on the right.
- **Applications** has eight tabs: To finish, Follow up, Waiting for a reply,
  Interviews, Closed, Results, Sent for you, and Auto-apply. The last
  controls automatic Greenhouse applications and saves missing answers; Sent for
  you shows every application the tool sent and what it filled in. An
  application needs a follow-up on the date
  you set, or after 7 days without contact. Results counts applications,
  replies, interviews, and offers, and shows percentages from 10 applications.
- **Automations** runs saved filters on new jobs: alert, save, prepare, or hide.
  A preview shows which current jobs match.
- **Add a job** reads a screenshot, PDF, Word, Markdown, or text file, or pasted
  text. You complete a missing title or company there. Links are not opened.
- **Skills in demand** shows 7/30/90-day backend and platform demand, description
  coverage, posting frequency, and distinct-employer frequency.
- **My CV** accepts PDF, DOCX, Markdown, and UTF-8 text uploads. Docling and
  Tesseract extract text, KeyBERT proposes keyword phrases, and review controls
  decide which terms can affect scraping and matching. A PDF uploaded with “Use
  as my CV” replaces the configured resume, and the page shows what Job Radar
  reads from it.
- **Sources** shows each source's state and, in a second tab, every search with
  its result or error.

Inbox and All jobs share one search field and the filters Source, Work, Skills,
Fit, Experience, Date, and Salary listed. They are kept in the page address, so
reload, Back, and bookmarks keep them; “Automate this search” turns them into a
rule. In the Inbox, `j`/`k` move, `o` opens, `p` prepares, `m` drafts a message,
`s` saves, `x` skips, `a` marks as applied, and `/` goes to search.

The job panel shows the overview, the description, and, once you applied, the
application: stage, notes, follow-up date, and interview date. “Prepare” opens a
wider panel with three steps: resume, introduction, and requirements. Open tabs
and panels are part of the page address, so reload and Back work there too.

Every evaluated listing is stored before resume filtering. Requirement
extraction is local, token-aware, evidence-backed, and versioned. Alerts
go to Telegram and, when configured, [email](docs/operations.md#email-alerts).
Fresh, eligible jobs at priority 70+ from any source alert immediately. At 09:00
Asia/Kolkata you get the day's top 3: the best undecided jobs of the last three days,
one per company, with Prepare, Save, and Skip for each. They also lead the Inbox; every
other match stays below them and in All jobs. Every search reads the newest page
and looks back only to its last success. In Sources, “new” counts jobs not
alerted before, while “sent to you” counts jobs accepted by Telegram; a search
can therefore show “0 new” while its matches are stored and shown in the Inbox.

Start it from the repository root:

```bash
python -m job_radar.web.server
```

Open http://127.0.0.1:8765. Set `JOB_RADAR_UI_TOKEN` to protect API requests;
the browser prompts for it and stores it locally. Non-loopback binding also
requires `JOB_RADAR_ALLOW_NONLOCAL_UI=1` and a non-empty `JOB_RADAR_UI_TOKEN`.
Job search, state filters, sorting, and pagination are applied by SQLite; the
browser requests at most 250 rows per API page.

## Resume automation and search generation

### Tailored resume per job

Optional, off by default. With `resume_tailoring.enabled: true`, choosing
**Apply** builds a one-page or two-page PDF for that job from your private
verified-facts file and pins it to the packet for you to download and upload
when applying. Tailoring only selects and orders lines you marked
`verified: true` — it never rewrites them, invents numbers, or adds a skill the
job wants but your facts do not show. Built-in checks block hype words,
placeholders, inflated "N years" claims, and text that does not survive PDF
extraction; they warn about self-ratings, wrong technology casing, skills with
no supporting bullet, and phrases copied from the job ad.

```bash
cp docs/resume-facts.example.yaml resumes/facts.yaml   # then edit it
.venv/bin/python -m job_radar.resume_builder --lint
.venv/bin/python -m job_radar.resume_builder --job <job_id>   # preview one job
```

### Search generation

`resume.paths` in `config.yaml` lists the PDF files Job Radar watches. A CV
uploaded under **My CV** with “Use as my CV” is used instead. Every run
hashes the files in use. If they change, `data/resume_profile.json` is rebuilt
automatically with the newly detected roles and skills.

When `dynamic_searches.enabled` is `true`, up to
`dynamic_searches.role_limit` rotating LinkedIn/Google queries are generated
from that current profile. Job titles that the CV names, such as data engineer,
come first. The always-run Indeed query is also refreshed with the CV's main
languages and the strongest detected backend skills. Static non-always entries under
`searches` are fallbacks for `dynamic_searches.enabled: false`.

Reviewed keywords from documents marked “Use for scraping” augment this profile
at the start of every run. All enabled terms participate in matching, while up
to three highest-priority terms extend each generated role query. Extracted
terms start disabled; manual terms are prioritized. Saving changes does not
automatically trigger provider traffic.

Indeed entries continue to obey JobSpy's constraint: they include
`country_indeed` and do not combine `hours_old` with both `job_type` and
`is_remote`.

Set `matching.minimum_salary` and normalized `company_blacklist` or
`company_allowlist` entries to exclude jobs before ranking. Leave the allowlist
empty to permit every company.

## Additional high-signal sources

Job Radar also reads these sources, which JobSpy does not support:

- **HN Who's Hiring:** locates the newest monthly thread through the public
  HN Algolia search and reads top-level company posts through the
  [official Hacker News API](https://github.com/HackerNews/API). Remote posts
  explicitly restricted to the US, Canada, Europe, or the Americas are
  rejected by the existing country filter.
- **Cutshort:** reads the JSON embedded in its public search pages, including
  exact posting time, salary, skills, and experience.
- **Hirist:** reads the public backend and AI/ML category feeds over plain HTTP.
- **Company career pages (ATS APIs):** checks the public Greenhouse, Lever, and
  Ashby boards in `job_radar/sources/ats_boards.json` (418 companies that hire
  for relevant roles in India or worldwide) plus `ats_companies` in the config.
  Unchanged boards answer `304` with no body.
  Employer discovery also checks the
  [StoreSignal ATS job boards directory](https://github.com/storesignalhq/ats-job-boards)
  (CC BY 4.0) for additional boards; see [Employer boards](docs/sources.md#employer-boards).
- **Remote feeds:** Himalayas, RemoteOK, Jobicy, and We Work Remotely.
- **Workable:** reads the first search page for each configured role hourly,
  without query strings or pagination. Open a job to apply yourself.
- **ATS discovery:** disabled; DuckDuckGo answers automated queries with a bot
  check.

Naukri is not searched because it answers with `recaptcha required`; use its own
email alerts. No adapter needs credentials or a browser. Sources run
independently, so one failure cannot discard another source's results. Intervals
are listed in [Sources](docs/sources.md).

## Dry run

```bash
python -m job_radar.main --dry-run
```

`--explain` is an alias. The diagnostic run performs resume refresh, query
selection, scraping, and matching without:

- validate or call Telegram;
- advance the search rotation cursor;
- update cooldowns, dedupe rows, feedback, or run history in SQLite;
- send notifications.

For every scraped listing it prints the short job ID, score, score reasons,
exclusion reason, detected required experience, country decision, and whether
the listing is already seen.

## Normal run

From WSL/Linux, export `.env` and run:

```bash
set -a
. ./.env
set +a
python -m job_radar.main
```

A normal run validates Telegram before scraping, records provider outcomes,
stores new matched jobs, expires stale pending jobs, sends at most
`matching.max_alerts_per_run`, and writes final counts to `scrape_runs`.

The summary fields are:

- `scraped`: listings returned by successful providers;
- `matched`: listings that passed deterministic and optional semantic scoring;
- `new`: matched listings newly stored;
- `pending`: all non-expired, undelivered notifications;
- `queued`: notifications selected for this run;
- `deferred`: notifications retained for a later run;
- `expired`: old pending notifications retired this run;
- `sent`: messages Telegram accepted.

## Matching and feedback

Deterministic matching evaluates role, resume skills, title exclusions,
seniority, required years, remote status, and country. The default global
LinkedIn searches include remote roles and foreign hybrid roles that explicitly
offer relocation or visa sponsorship; country-specific work restrictions still
apply. `config.yaml` controls
the threshold and exclusions.

Telegram messages contain a short ID:

```text
🆔 1a2b3c4d5e6f
```

Telegram alerts also include inline buttons:

- `Apply`: records an apply decision and prepares a reviewable evidence packet.
- `Save`: stores a neutral triage decision without creating an application.
- `Skip`: hides this job with the reason `other`; the UI supports the full
  structured reason taxonomy.
- `Show fewer like this`: also ranks this company's jobs lower.
- `Contacted`: refreshes the latest contact timestamp for tracked applications.
- `Open job`: opens the listing URL.

Use that ID to label the result:

```bash
python -m job_radar.main --feedback 1a2b3c4d5e6f relevant
python -m job_radar.main --feedback 1a2b3c4d5e6f irrelevant
```

Positive feedback adds small bonuses for repeatedly accepted skills.
`irrelevant`, `Show fewer like this`, and a rejection with the reason `company`
add a conservative company penalty without creating a hard exclusion. Rejecting a
job for any other reason does not count against its company.

## Application tracking and follow-ups

For manual applications, an `Apply` triage decision creates an evidence packet
from the text of the one resume file you will use. Every automatic match must be confirmed or downgraded
before approval, the introduction may only name confirmed skills, and search
keywords never count as experience. Review the resume, message, and requirements,
choose **Approve**, open the posting, send it yourself, then choose **I applied**.
Draft and approved packets stay in **Applications > To finish** until recorded
as applied. Preparing again after the resume changes rebuilds an approved packet
as a fresh draft for review.

`JOB_RADAR_APPLICATION_RESUME_PATH` can select the resume used for packet evidence;
otherwise Job Radar uses the CV uploaded in the UI, then the first existing
`resume.paths` entry. The independent worker handles Telegram commands and job
imports, checks for stalled runs, and records its heartbeat.
It also checks for automatic applications every 30 seconds when switched on.
Private details live in `resumes/answers.yaml`; answers saved in the UI live in
`resumes/saved-answers.json`. Defaults limit automatic applications to ten per
day, jobs at priority 50+, and jobs no more than three days old. Unknown or
blocked answers and unsupported or unfinishable forms are skipped and reported;
uncertain submissions are not sent again. A confirmed submission sends one
Telegram message. See [the contract](docs/auto-apply.md).

Every Telegram job alert includes a short ID:

```text
🆔 1a2b3c4d5e6f
```

Job cards show fit score, action priority, match reasons, source, posting age,
and experience when available. Their buttons are `✅ Prepare` (build a review
packet and send you the resume PDF, introduction, and apply link), `💾 Save`, `⏭️ Skip`, `🤝 Network first`, `📝 I applied`, `🔗 Open job`,
and `🙅 Show fewer like this` (plus `📩 Contacted` for tracked applications).
Link previews are disabled so a job stays a
compact card instead of expanding into a large LinkedIn or Cutshort preview.

The bot also supports these quick views:

```text
/help
/today
/saved
```

Send `/applied <id>` to the bot after applying. Job Radar records the original
application time, stores the canonical `submitted` stage, and uses the
application as positive relevance feedback. Repeating `/applied` is safe and
does not reset the original date.

Use these commands as the application progresses:

```text
/contacted 1a2b3c4d5e6f
/status 1a2b3c4d5e6f recruiter_screen
/status 1a2b3c4d5e6f technical_interview
/status 1a2b3c4d5e6f offer
/status 1a2b3c4d5e6f rejected
/status 1a2b3c4d5e6f withdrawn
```

Only messages from `TELEGRAM_CHAT_ID` are accepted. A persistent update cursor
prevents commands from being replayed on later 30-minute runs. Once per day,
the bot sends one compact reminder for active applications whose
`last_contact` is at least seven days old. `/contacted` resets that clock;
terminal statuses are not included in later reminders.

The UI stores the original job description when an application is created and
keeps status, contact, and detail changes in `application_events`.

The equivalent CLI command is
`python -m job_radar.main --feedback 1a2b3c4d5e6f applied`.

## Deduplication and pending expiry

New records prefer `sha256(normalized_job_url)` as their identity. Tracking
parameters and URL fragments are removed. If a URL is missing, Job Radar falls
back to the original `sha256(title + company + site)` identity.

Existing databases migrate lazily and safely: when a current URL matches the
URL stored in an old legacy record, its ID is upgraded without marking the job
new or resending it. Separate URLs with the same title, company, and provider
remain separate openings, but one that was already alerted from another listing in
the last 14 days is only shown in the Inbox.

Undelivered jobs older than `matching.pending_expiry_days` are marked expired
and are no longer retried. The default is seven days.

## Run history and health alerts

SQLite at `data/jobs.db` contains:

- `seen_jobs`: identity, retry payload, delivery time, and expiry time;
- `job_feedback`: relevant, irrelevant, and applied labels;
- `feedback_events`: append-only feedback history with score and reason data;
- `applications`: application date, status, contact, notes, dates, document
  versions, and the application-time description snapshot;
- `application_events`: append-only application transition history;
- `dedupe_events`: duplicate detections used by dashboard metrics;
- `audit_log`: UI mutation records;
- `schema_version`: migration version;
- `provider_state`: provider results, 429 streaks, zero-result streaks, and cooldowns;
- `runtime_state`: search/source cursors, Telegram update offset, and reminder
  schedule;
- `scrape_runs`: duration, selected searches, provider status/errors,
  cooldown details, counts, failures, and health-alert state.

When every selected provider is unavailable for
`monitoring.all_provider_failure_alert_runs` consecutive normal runs, Job Radar
sends one Telegram health alert for that outage streak. It does not alert for a
single provider failure, and a successful provider resets the streak. A
separate alert is sent once when an individual provider reaches
`monitoring.provider_failure_alert_runs`, even if other providers succeed.

Repeated successful zero-result runs also produce a provider degradation alert,
which catches silent parser breakage. Read-only monitoring endpoints are
available at `/health` and `/api/metrics`.

Inspect recent history:

```bash
sqlite3 data/jobs.db \
  "SELECT run_id, started_at, duration_seconds, status, scraped_count, matched_count, sent_count, all_providers_failed FROM scrape_runs ORDER BY run_id DESC LIMIT 10;"
```

## Optional semantic scoring

Semantic scoring is disabled by default. Deterministic exclusions always run
first. When enabled, only non-excluded borderline jobs are compared with a
compact roles/skills summary using OpenAI embeddings; the resulting bonus is
bounded by `semantic.maximum_bonus`.

Set:

```bash
OPENAI_API_KEY=your_api_key
```

Then change:

```yaml
semantic:
  enabled: true
```

The configured model receives a compact resume profile and limited job text.
`semantic.fail_open: true` preserves deterministic results if scoring fails.

## Important configuration

- `scraping.searches_per_run`: rotating resume searches processed per run.
- `scraping.cooldown_minutes`: first cooldown after a provider HTTP 429.
- `scraping.max_cooldown_minutes`: exponential cooldown ceiling.
- `dynamic_searches.*`: generated query location, freshness, sites, and size.
- `external_sources.sources.*.interval_hours`: minimum adapter interval.
- `external_sources.sources.hn_whos_hiring.max_comments`: monthly HN post cap.
- `external_sources.sources.cutshort.pages`: bounded public search pages.
- `external_sources.sources.hirist.categories`: backend and AI/ML feeds.
- `external_sources.sources.ats_apis`: scheduled public ATS API ingestion.
- `external_sources.sources.discovery`: scheduled DuckDuckGo ATS discovery.
- `ats_companies`: static Greenhouse, Lever, Ashby, or SmartRecruiters targets.
- `matching.minimum_score`: alert threshold.
- `matching.max_alerts_per_run`: Telegram cap per run.
- `matching.pending_expiry_days`: pending retry lifetime.
- `applications.stale_after_days`: silence threshold for follow-up reminders.
- `applications.reminder_interval_hours`: minimum reminder-check interval.
- `applications.max_reminders_per_message`: application rows in one reminder.
- `matching.maximum_required_years`: experience ceiling.
- `matching.allowed_countries`: home-country baseline for ordinary on-site and
  hybrid roles, plus country-specific remote restrictions.
- `matching.allow_global_remote`: permits explicitly worldwide remote roles.
- `matching.allow_relocation`: permits foreign hybrid/on-site roles only when
  relocation or visa sponsorship is explicitly offered.
- `matching.excluded_title_terms`: immediate title exclusions.
- `monitoring.all_provider_failure_alert_runs`: outage alert threshold.
- `monitoring.provider_failure_alert_runs`: per-provider degradation threshold.
- `backups.enabled`: enable or disable backup behavior.
- `backups.path`: timestamped SQLite backup directory.
- `backups.retention_days`: number of days of backup history to retain.
- `semantic.*`: optional borderline embedding settings.

## Tests

The automated suite makes no external requests. Activate the project virtual
environment first:

```bash
.venv/bin/python -m unittest discover -s tests -v
```

The checked-in CI workflow also runs `pytest`, Ruff, and focused mypy checks.
Install those developer tools with `pip install -e '.[dev]'`.

Run the live pipeline without delivery or state changes:

```bash
python -m job_radar.main --dry-run
```

## Docker deployment

Docker Compose is an alternative to the systemd services. The `scheduler`
container runs one scrape every 30 minutes and creates a nightly SQLite backup,
the `ui` container serves the dashboard on `127.0.0.1:8765`, and the
`application-worker` handles Telegram commands, job imports, and run monitoring.

Prepare the mounted resume directory and credentials:

```bash
mkdir -p resumes data
cp /path/to/resume.pdf resumes/resume.pdf
cp .env.example .env  # or create .env with the Telegram variables
```

The `.env` file must contain:

```dotenv
TELEGRAM_BOT_TOKEN=your_bot_token
TELEGRAM_CHAT_ID=your_chat_id
JOB_RADAR_UI_TOKEN=generate_a_long_random_value
```

The Docker UI binds to `0.0.0.0` inside its container, so it intentionally
refuses to start without `JOB_RADAR_UI_TOKEN`, even though the published host
port remains loopback-only by default.

Start the containers:

```bash
docker compose up -d --build
docker compose logs -f scheduler
```

Open the UI at http://127.0.0.1:8765. SQLite state, resume-derived profile
data, uploaded documents, and backups persist in the repository's `data/`
directory. To use other
resume filenames or a different cadence, set these in `.env`:

```dotenv
JOB_RADAR_RESUME_PATHS=/app/resumes/resume.pdf
JOB_RADAR_INTERVAL_SECONDS=1800
JOB_RADAR_BACKUP_INTERVAL_SECONDS=86400
JOB_RADAR_BACKUP_RETENTION_DAYS=14
JOB_RADAR_UI_TOKEN=choose_a_local_token
JOB_RADAR_DATABASE_PATH=/app/data/jobs.db
JOB_RADAR_DOCUMENTS_PATH=/app/data/documents
```

Do not run the Docker scheduler and the systemd timer at the same time; choose
one scheduler to avoid duplicate provider requests. Stop the Docker setup with
`docker compose down` (the mounted data remains intact).

## Systemd installation

The included timer runs approximately every 30 minutes after activation, with
up to five minutes of randomized delay:

```ini
OnUnitActiveSec=30min
RandomizedDelaySec=300
Persistent=true
```

For `/opt/job-radar`:

```bash
sudo cp deploy/job-radar.service /etc/systemd/system/
sudo cp deploy/job-radar.timer /etc/systemd/system/
sudo cp deploy/job-radar-web.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now job-radar.timer
sudo systemctl enable --now job-radar-web.service
sudo systemctl start job-radar.service
```

If the project is at `/mnt/d/Radar`, change the installed scraper, UI, and
backup service paths:

```ini
WorkingDirectory=/mnt/d/Radar
EnvironmentFile=/mnt/d/Radar/.env
ExecStart=/mnt/d/Radar/.venv/bin/python -m job_radar.main
```

The UI unit uses the same paths:

```ini
WorkingDirectory=/mnt/d/Radar
EnvironmentFile=/mnt/d/Radar/.env
ExecStart=/mnt/d/Radar/.venv/bin/python -m job_radar.web.server --host 127.0.0.1 --port 8765
```

The backup unit uses the same project path:

```ini
WorkingDirectory=/mnt/d/Radar
ExecStart=/mnt/d/Radar/.venv/bin/python -m job_radar.backup --destination /mnt/d/Radar/data/backups --retention-days 14
```

Install the nightly database backup timer too:

```bash
sudo cp deploy/job-radar-backup.service /etc/systemd/system/
sudo cp deploy/job-radar-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now job-radar-backup.timer
systemctl list-timers job-radar-backup.timer
```

The backup keeps timestamped copies under `data/backups` and removes copies
older than `backups.retention_days` (14 by default). Test it manually with:

```bash
python -m job_radar.backup
```

Backups are integrity-checked. Restore one atomically with:

```bash
python -m job_radar.backup --restore data/backups/jobs-YYYYMMDDTHHMMSSZ.db
```

Check a database without restoring it:

```bash
python -c "from pathlib import Path; from job_radar.storage import integrity_check; print(integrity_check(Path('data/jobs.db')))"
```

Reload after editing the installed unit:

```bash
sudo systemctl daemon-reload
sudo systemctl restart job-radar.timer
systemctl list-timers job-radar.timer
journalctl -u job-radar.service -n 100 --no-pager
journalctl -u job-radar-web.service -n 100 --no-pager
```

## Troubleshooting

- `another Job Radar run is already active`: wait for the current manual or
  scheduled run to finish.
- `skipped=cooldown`: that provider is inside its persisted 429 cooldown.
- `skipped=interval`: the external source completed its configured interval
  recently; this is expected during most 30-minute runs.
- `matched=0`: inspect `python -m job_radar.main --dry-run` before lowering the threshold.
- `pending>queued`: the alert cap is working; remaining jobs stay pending.
- Telegram 401: token invalid or revoked.
- Telegram 403: wrong chat ID, bot blocked, or `/start` not sent.
- `application_commands=failed`: confirm the bot does not have a webhook;
  Telegram does not allow webhook delivery and `getUpdates` polling together.
- `provider_health_alert=failed`: verify Telegram credentials; provider alerts
  are retried on a later run and are not marked sent until delivery succeeds.
- `ModuleNotFoundError: No module named 'pandas'`: re-create the Python 3.14+
  virtual environment (for example, `python3.14 -m venv .venv`) and re-run
  `pip install -U -r requirements.txt`.
- `OPENAI_API_KEY must be set`: semantic scoring was enabled without a key.

Keep `.env`, `data/jobs.db`, `data/resume_profile.json`, and resume PDFs private.
