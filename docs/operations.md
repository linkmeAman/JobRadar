# Operations runbook

This runbook covers local, systemd, and Docker operation. Commands assume the
repository root unless stated otherwise.

## Installation

Requirements:

- Python 3.14 or later;
- network access to selected job sources and Telegram;
- readable resume PDFs;
- Tesseract with English language data for scanned document uploads;
- SQLite command-line client only for optional manual inspection.

Create the environment:

```bash
python3.14 -m venv .venv
. .venv/bin/activate
python -m pip install -U -r requirements.txt
```

On macOS, install the OCR system dependency and expose its language data:

```bash
brew install tesseract leptonica pkg-config
export TESSDATA_PREFIX="$(brew --prefix)/share/tessdata/"
```

The checked-in UI LaunchAgent and `run-ui.sh` include the Apple Silicon and
Intel Homebrew binary directories. If Tesseract is installed elsewhere, set
`JOB_RADAR_TESSERACT_CMD` in `.env` to its absolute executable path. An
interactive shell's `PATH` is not inherited by an already running LaunchAgent.
PDFs with a text layer (such as resumes exported from Word, Google Docs, or
LaTeX) are read directly with `pypdf` and never need OCR. Only scanned PDFs
require Tesseract and English language data; without it, the document shows a
plain explanation and a **Try again** button for after you install it.

Docker installs `tesseract-ocr` and `tesseract-ocr-eng` automatically. The
first document extraction can download Docling layout models and the
`all-MiniLM-L6-v2` KeyBERT embedding model, so start the UI once with network
access before relying on offline processing.

Copy `.env.example` to `.env` and set at least:

```dotenv
TELEGRAM_BOT_TOKEN=123456789:complete_botfather_token
TELEGRAM_CHAT_ID=123456789
```

Send `/start` to the bot before validation. `TELEGRAM_CHAT_ID` is the numeric
chat ID, not the numeric prefix of the bot token. Do not configure a Telegram
webhook for the same bot because webhook delivery conflicts with `getUpdates`
polling.

Update `resume.paths` or set `JOB_RADAR_RESUME_PATHS`. Every configured file
must exist before any run, unless a CV uploaded in the UI is in use.

## First-run checklist

1. Activate `.venv` and verify imports:

   ```bash
   python -c "import pandas, yaml, requests, pypdf; print('dependencies ok')"
   ```

2. Run a state-safe live diagnostic:

   ```bash
   python -m job_radar.main --dry-run
   ```

3. Review per-job exclusion and score output.
4. Run one normal invocation:

   ```bash
   python -m job_radar.main
   ```

5. Confirm one `scrape_runs` record, expected Telegram delivery, and a valid
   database integrity check.
6. Start exactly one scheduler.

Dry run makes live source requests. Avoid repeating it rapidly when providers
are rate-limiting.

In the Sources view, tab Search runs, “read” is the number of listings returned by
providers, “new” is the number of new notification identities, “sent to you” is
the number of listings successfully delivered (including jobs listed in a
digest), and “waiting” is the remaining pending notification backlog. A search
can read many listings and still show “0 new” when providers return jobs already
known to SQLite. The digest sends the top 3 undecided jobs at 09:00 IST; only
fresh, eligible jobs above the urgent threshold are immediate. All others are in the
Inbox and are not sent; after seven days they leave the waiting count.

The `search_last_success:<provider>:<search>` keys in `runtime_state` decide how
far back each search looks.

## Email alerts

Email can receive job alerts on its own or copy Telegram alerts when `.env`
contains an SMTP account. For Gmail, turn
on 2-Step Verification, create an app password at
<https://myaccount.google.com/apppasswords>, and set:

```dotenv
JOB_RADAR_SMTP_USER=you@gmail.com
JOB_RADAR_SMTP_PASSWORD=the 16-letter app password
```

Then send a test: `.venv/bin/python -m job_radar.emailer`.

In **Automations > Job alerts**, switch Telegram and Email on or off separately.
Both start on. The switches survive restarts and count from the next search;
searching, storing jobs, rules that save/prepare/hide, and expiry keep working.
Email's switch is disabled until email is set up. The same controls are available
in Telegram, with case-insensitive arguments:

```text
/alerts                         show both switches
/alerts on                      turn both on
/alerts off                     turn both off
/alerts telegram on             change Telegram only (also accepts off)
/alerts email off               change email only (also accepts on)
```

These switches cover urgent matches, realtime job alerts, the daily top-three
digest, and a rule's `alert` action.
Messages about your applications, employer replies, follow-ups and problems still
come when both are off, and so do replies to bot commands and added jobs.

With Telegram on, email copies accepted job alerts when its switch is on;
a failed copy is reported and not retried. With Telegram off and email on and
set up, email delivers urgent, realtime and digest jobs itself. Jobs and digest
slots are marked sent only after email succeeds, so a failure retries next run.
An empty digest closes its slot without sending when only email is active.
With neither channel available, nothing is sent or marked notified, and digest
slots stay open. Turning alerts back on follows the usual limits: in
`digest_urgent` mode only eligible jobs under 24 hours old can be urgent, up to
`matching.max_alerts_per_run` per search.

A rule's `alert` uses Telegram when on, otherwise email when on and set up.
It does not send an extra email copy. With no channel available, the action
finishes for all matching jobs with `alerts are off`. It does not fail, consume
the alert allowance, or change job delivery state. Save and prepare still
process at most 25 jobs per rule per run and retain that detail on later runs.
That rule action is not replayed later; the normal search alert rules still
apply to pending jobs.

Naukri blocks automated search. Create job alerts on Naukri, LinkedIn, and
Instahyre themselves; they arrive in the same inbox.

## Record older applications

New application mail is read by every run
([rules](sources.md#applications-recorded-from-mail)). To read older mail once, count
first, then record:

```bash
.venv/bin/python -m job_radar.main --record-mail-applications 90 --dry-run
.venv/bin/python -m job_radar.main --record-mail-applications 90
```

The limit is 180 days. The first command changes nothing and prints only counts per
site: `record` (a stored job), `add` (a new minimal job), `already`, `ask`, `suggest`,
`none`, `handled_before`, and `unreadable`. It cannot count news about applications that only the
second command would record. The second sends one Telegram summary; when not all
questions fit, run it again for the rest. The normal mail position does not move.
Both hold the run lock, so a search that starts meanwhile stops with `another Job
Radar run is already active`. Old applications still marked as submitted then appear
in the follow-up reminder.

## People you know

Copy `docs/contacts.example.csv` to `resumes/contacts.csv`, which Git ignores, and
fill in `name`, `company`, `relation`, and `note`. Alerts, the digest, and email then
say who you know at a company, and **Network first** adds a referral request to send
yourself. Nothing is sent to these people. Only the same company name matches, without
legal endings such as "Pvt Ltd". `note` is never shown. Without the file the feature
is off. A row without a name or company is skipped; the log holds only counts.

## Adding jobs by hand

Upload a screenshot, PDF, DOCX, MD, or TXT file, or paste the text. You can also
send the bot a photo, a file, or a text of at least 200 characters from the
configured chat; it replies once with the result. Telegram files are limited to 20 MB.
The application worker, which must be running, stores each message first and then
downloads and reads them one at a time in the background, so buttons keep working. A
failed download is tried four times within about three minutes.

Images need Tesseract with English language data. Files stay in `data/job-imports`
(`JOB_RADAR_IMPORTS_PATH`), readable by the owner only, until you delete the import.
They can contain personal details, so give them the same access and backup policy as
`data/documents`. One file is read at a time. Work interrupted by a restart continues
when the UI starts, or for Telegram when the application worker starts.

Automations run right after an import. During a search they are left to that search
or the next one, so no alert is sent twice. A search that starts in the seconds an
import runs its automations stops with `another Job Radar run is already active`.

## Failure alarms

A crashed run, a missing resume PDF, a failing email account, or two awake hours
without a completed search each send one warning a day on Telegram, and by email
where possible. The application worker performs the two-hour check and polls
Telegram commands. A missing
resume PDF does not stop searches; the last saved profile is used.

## Local helper scripts

`run-scraper.sh`, `run-ui.sh`, and `run-application-worker.sh` start the local
scraper, UI, and Telegram/import worker using the project virtual
environment and log under `data/`. Inspect the scripts before using them on
another machine because they are local convenience wrappers, not the portable
deployment interface.

### Prepare and record an application

For unattended Greenhouse applications, configure the private answer files
and switch on **Applications > Auto-apply**. The worker skips and reports
jobs it cannot finish. See [automatic applications](auto-apply.md) for setup,
limits, privacy, and the switch to turn it off. The steps below are the manual
flow for applications you send yourself.

Create and review a packet in the UI. Confirm or downgrade every matched
requirement, review the message and resume, then choose **Approve**. Open the
posting, send the application yourself, then choose **I applied**. Draft and
approved packets remain under **Applications > To finish** with **Open posting**
and **I applied** actions.

To tailor resumes per job, copy `docs/resume-facts.example.yaml` to
`resumes/facts.yaml` (or set `JOB_RADAR_RESUME_FACTS_PATH`), fill it with true
lines, mark each one `verified: true` only after checking it, run
`.venv/bin/python -m job_radar.resume_builder --lint` until it reports no
errors, then set `resume_tailoring.enabled: true` in `config.local.yaml`. Restart the UI and worker
(`docs/macos-services.md`). In the packet view, use **Download resume** to read
the exact PDF before approving.

If you replace the resume file after approving, choose **Build again from my resume**
in the packet, or prepare it again. It becomes a fresh draft built against the new file; review and
approve it again before applying.

**Prepare** on Telegram sends the pinned resume PDF, the introduction, the apply link,
and an **I applied** button. A tailored resume that failed its checks is replaced by
your normal one, with a note. If preparing fails, the job stays in the Inbox and the
answer says why.

The independent worker polls Telegram commands, imports jobs in a background
thread, checks for stalled runs, and records a heartbeat. It sleeps for
`JOB_RADAR_APPLICATION_POLL_SECONDS` between polls (30 seconds by default).
It also checks for automatic applications every 30 seconds.

## macOS LaunchAgents

For a concise restart and status checklist, see the [macOS service quick
reference](macos-services.md).

macOS uses three per-user LaunchAgents. Versioned templates live under
`deploy/macos/`; the installer fills their project and home placeholders and
writes the definitions to `~/Library/LaunchAgents/`:

| Label | Definition | Behavior |
|---|---|---|
| `com.job-radar.ui` | `~/Library/LaunchAgents/com.job-radar.ui.plist` | `KeepAlive` UI process on `127.0.0.1:8765`. |
| `com.job-radar.scraper` | `~/Library/LaunchAgents/com.job-radar.scraper.plist` | Run-at-load scraper with a 900-second interval. |
| `com.job-radar.application-worker` | `~/Library/LaunchAgents/com.job-radar.application-worker.plist` | `KeepAlive` Telegram command, job import, run watchdog, and enabled automatic-application worker. |

The agents call repository wrapper scripts and write stdout/stderr under
`data/`. After creating `.venv` and `.env`, install or update all three with:

```bash
cd /path/to/JobRadar
deploy/macos/install.sh
```

The installer escapes machine paths, validates the rendered plists, writes each
file atomically, and reloads all three services. To preview files without
changing services, use `deploy/macos/install.sh --print /path/to/preview`.
Never install the placeholder templates directly.

When an update raises `SCHEMA_VERSION`, stop all three agents before changing the
files (`launchctl bootout`), so no old process writes to the upgraded database.

After updating code, force all three agents to load it and trigger an immediate
scrape:

```bash
launchctl kickstart -k gui/$(id -u)/com.job-radar.ui
launchctl kickstart -k gui/$(id -u)/com.job-radar.scraper
launchctl kickstart -k gui/$(id -u)/com.job-radar.application-worker
```

Inspect their current state:

```bash
launchctl print gui/$(id -u)/com.job-radar.ui
launchctl print gui/$(id -u)/com.job-radar.scraper
launchctl print gui/$(id -u)/com.job-radar.application-worker
lsof -nP -iTCP:8765 -sTCP:LISTEN
curl -fsS http://127.0.0.1:8765/health
```

The scraper is a run-to-completion agent, so `state = not running` with a last
exit code of zero is healthy between intervals. The UI should remain running.

## Docker

Prepare state and resume mounts:

```bash
mkdir -p data resumes
cp /path/to/resume.pdf resumes/
docker compose up -d --build
```

Inspect services:

```bash
docker compose ps
docker compose logs -f scheduler
docker compose logs -f ui
```

The scheduler runs immediately at container start, then waits for the remaining
portion of `JOB_RADAR_INTERVAL_SECONDS`. It also attempts a backup during its
first loop and then at `JOB_RADAR_BACKUP_INTERVAL_SECONDS`.

The UI listens on `0.0.0.0:8765` inside the container but Compose publishes it
to `127.0.0.1:8765` on the host. Keep that host binding unless a trusted reverse
proxy provides authentication and TLS.

Stop services without deleting mounted data:

```bash
docker compose down
```

## systemd

The checked-in scraper timer uses:

```ini
OnUnitActiveSec=30min
RandomizedDelaySec=300
Persistent=true
```

It runs about 30 minutes after activation, with up to five minutes of jitter; it
does not guarantee wall-clock minute 00 or 30. The backup timer uses a daily
wall-clock schedule at 02:15.

Install units after adjusting `/opt/job-radar` paths if necessary:

```bash
sudo cp deploy/job-radar.service /etc/systemd/system/
sudo cp deploy/job-radar.timer /etc/systemd/system/
sudo cp deploy/job-radar-web.service /etc/systemd/system/
sudo cp deploy/job-radar-backup.service /etc/systemd/system/
sudo cp deploy/job-radar-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now job-radar.timer
sudo systemctl enable --now job-radar-web.service
sudo systemctl enable --now job-radar-backup.timer
```

Inspect scheduling and logs:

```bash
systemctl list-timers job-radar.timer job-radar-backup.timer
systemctl status job-radar.service job-radar-web.service
journalctl -u job-radar.service -n 100 --no-pager
journalctl -u job-radar-web.service -n 100 --no-pager
```

Do not enable the systemd timer while the Docker scheduler is running against
the same data and credentials.

## Monitoring

Minimum local checks:

- `GET http://127.0.0.1:8765/health`, inspecting JSON `ok`;
- latest `scrape_runs.status` and `completed_at`;
- per-provider `provider_status` and result counts;
- pending count and age;
- latest successful backup and its integrity;
- database disk usage and WAL size;
- scheduler logs for unhandled errors.

Provider states:

- `scheduled_skip` is expected for low-frequency external adapters;
- `cooldown` is expected after rate limits or an active circuit breaker;
- `blocked_429` indicates a newly observed rate limit;
- `blocked_empty` indicates repeated empty results from an historically
  productive provider;
- `failure` indicates a parser, network, configuration, or provider error.

One successful provider prevents all-provider-outage classification. Separate
per-provider degradation and recovery alerts can still fire.

### Alarms

Each problem is reported at most once a day, by Telegram and by email when it is set up.
The date is kept in `data/alert-<problem>.txt`, not in the database, so a locked or
damaged database can still be reported.

| Alarm | Raised by | When |
|---|---|---|
| Crash | Search | A run ends with an error, even before it is recorded |
| Stuck | Search | A run is unfinished after 20 minutes awake. Its process is ended, because its lock blocks later runs; the dashboard, if it started the run, restarts by itself |
| Stale | Worker | No search has completed for 2 hours awake |
| Worker stopped | Search | `data/worker.alive` was last touched 15 minutes or more before the previous run ended |
| Provider still down | Search | A reported provider has not recovered; repeats daily |
| Backup failed | Search | The daily backup raised an error |

The search and the worker watch each other, but both need the Mac to be on and the same
Python environment. Nothing local can report a Mac that is off.

## Backup and recovery

On macOS the first completed run after about a day writes `data/backups/jobs-<time>.db`
and removes `jobs-*.db` files older than `backups.retention_days`. Copies with other
names are never removed.

Create and verify a backup before upgrades:

```bash
.venv/bin/python -m job_radar.backup
.venv/bin/python -c "from pathlib import Path; from job_radar.storage import integrity_check; print(integrity_check(Path('data/jobs.db')))"
```

For restore, stop writers first, restore the selected backup, verify integrity,
inspect state through the UI, and then start one scheduler. See
[Database](database.md) for the full procedure.

For the conversion-core upgrade, stop the scraper/UI/worker writers, create the
backup above, start the UI once to apply schema version 8, and then run:

```bash
.venv/bin/python -m job_radar.main --backfill-market
```

The backfill is idempotent and does not fabricate posting dates, descriptions,
experience, or country eligibility. Restart writers after `/health` and the
database integrity check succeed. The first due scheduled run begins the
independent market sample and `digest_urgent` notification mode.

## Troubleshooting

### Another run is active

Wait for the owner PID recorded in the lock file to finish. Do not delete the
lock file to break an actively held advisory lock. If no process owns it, a
later run can reuse the existing file safely.

### Telegram validation fails

- 401: copy the complete BotFather token again or rotate it.
- 403: verify chat ID, unblock the bot, and send `/start`.
- Bot ID used as chat ID: retrieve the user's/chat's numeric ID instead.
- Command polling fails: remove any webhook configured for the bot.
- 429: Job Radar honors Telegram's retry delay for retryable sends.

### No jobs match

Run `--dry-run`, then inspect hard exclusions before lowering the threshold.
Common causes are seniority title terms, detected experience above the maximum,
country restrictions, company lists, or stale/incorrect resume extraction.

### Source returns zero repeatedly

Compare the current result count with run history. Check public source pages or
APIs manually, inspect parser fixtures, and look for `scraper_health` events.
Do not immediately disable the circuit breaker; it prevents repeated requests
against a silently broken or blocking source.

### Database is busy or WAL grows

Confirm that only the intended scheduler and UI use the database. SQLite waits
up to 10 seconds for locks. Stop writers before moving state between filesystems
and use the backup API instead of copying an active database plus partial
sidecars.

### Resume cache is wrong

Verify every configured PDF path, delete only the derived
`data/resume_profile.json` cache if a forced rebuild is needed, and run dry-run.
The PDFs remain the source; the cache is disposable.

### Document extraction fails

Open My CV in the UI and inspect the stored failure message. Verify
`tesseract --version`, set `JOB_RADAR_TESSERACT_CMD` when the executable is not
on the service `PATH`, confirm `TESSDATA_PREFIX` ends in `/`, and confirm the
process can write `JOB_RADAR_DOCUMENTS_PATH`. Restart the UI service and
re-upload after correcting the runtime; failed uploads never affect scraping or
matching. Source documents and their extracted keywords can contain private
information, so include `data/documents` in the same access and backup policy
as resume files.

### Semantic scoring fails

Confirm `OPENAI_API_KEY`, model access, and network connectivity. With
`semantic.fail_open: true`, deterministic scoring continues and the error is
logged. With false, the run fails and records the exception.
