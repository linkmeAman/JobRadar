# Developer notes: start here

Working knowledge from the 27 December 2026 rebuild: what was decided, what was
measured, what is known not to work, and what to build next. The other documents
describe contracts; this one explains why, so nobody has to rediscover it.

"Measured" means run on this Mac on that date. "Untested" means nobody has
proved it. Update this file when you prove or disprove something.

## Five-minute start

```bash
cd /path/to/JobRadar
.venv/bin/ruff check job_radar tests
.venv/bin/python -m pytest -q                      # offline, safe to run
.venv/bin/python -m job_radar.emailer              # sends one real test email
curl -s http://127.0.0.1:8765/health               # last_completed_at, email_configured
tail -30 data/scraper-stdout.log
launchctl list | grep job-radar                    # 3 services; -15 only means restarted
```

- Dashboard: <http://127.0.0.1:8765>. Python code changes need the UI and worker
  restarted ([macOS services](macos-services.md)); the scraper loads new code on
  its next run.
- A normal run contacts job sites and sends real Telegram messages. A
  `--dry-run` sends nothing but still contacts every enabled site, ignoring
  intervals, so do not repeat it in a loop.
- To test the whole flow without touching live data, copy `data/jobs.db` with
  `sqlite3 data/jobs.db ".backup /tmp/x.db"` and point a scratch config at it.

## What happens every 15 minutes

1. launchd starts `python -m job_radar.main`; a lock stops overlapping runs.
2. LinkedIn and Indeed are searched, always from the newest page, for the time
   since that search last succeeded (`search_window_hours`).
3. Other sources run when their interval is due. Company boards use saved ETags,
   so an unchanged board costs one small 304 response.
4. Jobs are matched. Greenhouse descriptions and cached LinkedIn text are added
   before matching again. Normal runs store current jobs, then spend at most four
   LinkedIn detail reads across current and stored candidates: highest
   `action_priority`, then highest `match_score`, then newest `first_seen_at`.
   These jobs are judged again before instant alerts are selected. Dry runs keep
   reading only current candidates and never write.
5. Fresh, eligible, high-priority jobs are sent at once. At 09:00 IST the digest
   sends the top 3 still undecided. Email, when configured, is a copy of Telegram.
6. The worker process separately warns after two awake hours without a completed
   run.

Before scraping, a normal run fingerprints the current profile's skills, primary
languages, named roles and experience, the matching options, the feedback
(accepted skills and penalized companies), matcher/taxonomy bytes, and extractor
version. A new decision causes one pass only when it changes that feedback. When `runtime_state.judged_with` changes, it
rejudges jobs seen within 30 days and all currently matched jobs, in batches of
200 using deterministic matching, opportunity scoring and action scoring. It
uses stored description/country/remote/date values before raw payload values;
raw payloads and sighting timestamps are preserved. Complete descriptions with
an older extractor version get fresh requirements. No semantic API is called.

Each batch saves its decisions, requirements and pending alerts together, so the
dashboard never waits for the whole pass; the fingerprint is saved last. Unmatched pending jobs expire; fresh gains enter normal
delivery, including never-notified jobs expired by an earlier recheck. Gains
older than `matching.pending_expiry_days` stay in the Inbox without alerts,
including on later sightings. Triaged and applied jobs retain their state and
get no alert. The same fingerprint skips rejudging; a failure keeps finished batches, logs
`rejudge=failed`, repeats the pass at the next run, and allow collection to continue. Success logs
`rejudge=done judged=N gained=N removed=N`. Dry runs never rejudge stored jobs.

## Where to change what

`job_filters.normalize`, `from_query`, and `where` are the shared filter
contract for Inbox, All jobs, automation preview, and execution. Keep search
escaping and skill matching in this module. All jobs supplies trusted SQL
title/company fallbacks for older `seen_jobs` rows without market metadata.
`job_filters.owner_added` is the one condition for jobs no rule may hide.

`automations.run_for_new_jobs(config)` runs after storing jobs and before
notification selection; importers call the same hook after adding a job.
The runner uses a separate advisory lock, records completed actions after each
success, and isolates failures without exposing exception text. Prepare calls
the dashboard's packet builder and leaves packet approval to the owner.
Mock the notifier and packet builder in offline tests. Automatic hide must
never write matcher feedback; notification selectors must exclude hidden jobs.

| To change | Edit | Tests |
|---|---|---|
| Which jobs count as a match | `matcher.py`, `matching:` in `config.yaml` | `test_matcher.py` |
| Repeat alerts, reposts | `market.skip_repeat_alerts`, `market._reposted` | `test_market.py` |
| Fee and chat-only warnings | `opportunity.py` | `test_opportunity.py` |
| What is sent instantly | `market.urgent_jobs`, `notifications.urgent_priority` | `test_market.py`, `test_main.py` |
| Email look or transport | `emailer.py` | `test_emailer.py` |
| LinkedIn or Indeed searches | `search_generator.py`, `scraper.py` | `test_search_generator.py`, `test_scraper.py` |
| Add a company board | `sources/ats_boards.json` | `test_ats_apis.py` |
| Add a feed | `sources/feeds.py`, then `sources/runner.py` and `config.yaml` | `test_sources.py` |
| Missing descriptions | `enrich.py` | `test_enrich.py` |
| Job-alert email reading | `sources/mail_alerts.py` | `test_mail_alerts.py` |
| Which mail counts as a receipt, rejection, or interview | `sources/application_mail.py` | `test_application_mail.py` |
| What such a mail does | `mail_applications.py` | `test_mail_applications.py` |
| Hiring-team message | `outreach.py` | `test_outreach.py` |
| Blocking, pauses, source health | `scrape_state.py` | `test_scrape_state.py` |
| Dashboard | `web/static/index.html`, `web/server.py` | `test_web.py` |
| Schedule | `deploy/macos/com.job-radar.scraper.plist`, then reinstall it | none |

## Decisions and the evidence

| Decision | Evidence |
|---|---|
| A missing resume PDF must not stop a run | A renamed PDF crashed every run from 8 November to 27 December 2026 (3,718 log entries) and nobody was told. The last saved profile is now used and a warning sent. |
| Always read the newest page | Saved paging offsets made searches skip the newest jobs. |
| Prefer company boards to job boards | They are public, dated, and unblocked. Measured: 427 boards in 37.9 s the first time; 19.8 s, 0.9 s CPU and 1.7 MB when unchanged. The list ships with 418. |
| Use Greenhouse `first_published` | `updated_at` changes on edits and makes old jobs look new. |
| Save an ETag only after its jobs are stored | Otherwise a crash between the two hides those jobs until the board changes. |
| 20 MB response limit | Five Lever boards and one Ashby board are larger than 5 MB. |
| A search or board counts as done only after its jobs are stored | Two reviews showed that a crash between fetching and storing lost those jobs for good. |
| No separate "urgent claim" record | A crash after claiming blocked those alerts forever. The run lock already prevents doubles. |
| Instant alerts start at priority 70 | At 50 there were 38 on 27 December 2026 and 19 by 10:30 the next day, besides the digest. Of all jobs sent on those days 10 and 15 scored 70 or more, 2 and 5 scored 80 or more. A job judged by its title alone scores about 50, so it waits in the Inbox until its description is read. |
| The digest is the top 3, alerted jobs included | Two days in, 184 matches were undecided and 8 of the best 10 had already been alerted, so a digest of undelivered jobs would offer the leftovers. The rest stays in the Inbox. |
| Two LinkedIn searches and at most four job pages per run | Searches worked; job pages returned 429 quickly in every full test. A refusal pauses pages for 120 minutes, growing to 720. |
| Missing descriptions are retried for 72 hours | In two days 90 of 107 matched LinkedIn jobs had no description, and 52 undescribed India jobs scored 5 with a cut of 6. Job pages pause for 2-12 hours after a refusal, so the first run rarely gets the text. |
| Spend LinkedIn detail reads on priority before freshness | Measured 31 December: only 1-4 pages before 429, 3-13 texts a day with 420 jobs waiting; 82 of 103 described jobs were actionable. Priority-83, score-19 jobs waited while score-4-6 jobs were read. Current and stored jobs now share one priority/score/newest order before alert selection, with the same four-read budget, pauses, waits, give-up rules and 72-hour window. |
| Plain HTTP for Hirist, embedded JSON for Cutshort | Both return everything without a browser, which was the largest memory cost. |
| Gmail SMTP | Free, no domain needed, 500 mails a day. Resend (100 a day) and Brevo (300 a day) are fallbacks. |
| Dashboard refreshes one view every 60 s | It previously made 12 requests every 10 s. |

Measured whole runs: 71 s, 15 s CPU with every source due; 8 s, 0.9 s CPU,
126 MB with only the searches due. First live run: 181 s, 1,922 listings,
84 new matches, 4 instant alerts.

## Known not to work: do not retry without new information

| Source | Result |
|---|---|
| Naukri search API | `406 recaptcha required`. 3,297 earlier "successful" empty results were this block. |
| DuckDuckGo board discovery | Returns a 202 challenge page. Disabled. |
| LinkedIn job pages in bursts | 429 within a few requests. |
| Indeed with the old combined filters | 0 rows; the simplified query returned 23 in 24 hours. |
| Boards `tsmg` and `jobgether` | Too large, or reposts from other companies. Removed. |
| Remotive | Publishes with a deliberate 24-hour delay, so it cannot help with being early. |

## Terms and limits to respect

- LinkedIn's user agreement prohibits automated scraping, even without an
  account. The project never logs in, so no account is at risk, but the home IP
  can be refused. Keep volume low; do not add proxies or CAPTCHA solving.
- Hirist's terms describe anti-scraping controls.
- Himalayas, RemoteOK, Jobicy, and We Work Remotely ask for attribution and
  original links. Do not republish their listings.
- `ats_boards.json` comes from job-board-aggregator (CC BY-NC 4.0) and
  storesignalhq (CC BY 4.0), listed in `THIRD_PARTY_NOTICES.md`. It is for
  personal, non-commercial use, unlike the AGPL-3.0 code. A
  commercial version needs another list, such as `moonie0201/ats-directory`
  (CC0).
- Recruitee's API needs a token from 10 February 2027.

## Traps that cost time

- An empty result is not proof of success. JobSpy logs an error and returns no
  rows, so `scraper.py` reads those logged errors as failures.
- JobSpy adds the running total to its LinkedIn offset, so one call for 30 results
  skips 20-29. `scraper._linkedin_slices` asks for 20 at a time.
- Mock with `autospec=True`. A plain mock hid a call with missing arguments.
- Keep one `JOB_RADAR_RESUME_PATHS` entry in `.env`; update it when renaming
  your resume PDF.
- launchd does nothing while the Mac sleeps. Jobs posted meanwhile are found
  after waking because the search window grows, but later.
- The email copy is not retried. Telegram is the delivery record.
- In zsh here, `rm` and `cp` ask for confirmation; scripts need `/bin/rm` and
  `/bin/cp`.

## Using other coding agents

Give an agent a copy made from `git ls-files -co --exclude-standard`, never this
folder: `.env`, `data/`, and resumes must not reach a third party. Split work by
area so agents can run together, and review every result before merging.

## Plan

The current order, with the research behind it, is in
[market research and next steps](market-research.md). The table below records the
first rebuild.

Rule for each step: build it off or unnoticed, prove it offline, check it once
against the real source, then switch it on.

| Step | Why it helps | State |
|---|---|---|
| 1. Fix the losses found in review | Alerts and jobs could vanish after a crash or one failed page | Done 27 December 2026 |
| 2. Email alerts | Second channel, full digest | On; test email accepted by Gmail |
| 3. Read job-alert emails (`mail_alerts`) | Adds LinkedIn alerts, Naukri invites, and recruiter replies without being blocked | On since 27 December 2026 with the owner's permission. Checked on 74 real mails. Naukri's "new jobs in your inbox" summaries are not read: their jobs were mostly unrelated |
| 4. Message to the hiring team | A short, truthful draft and a people-search link beside each job; replies come from contact, not only forms | Done: "Message hiring team" (`m`) in the dashboard, `outreach.py` |
| 5. Watch one week of real runs | Shows LinkedIn's real tolerance and which sources give jobs you save | Needs time |
| 6. Refresh the company list | Boards close and new companies appear | Later, about every 3 months |
| 7. Run while the Mac sleeps | An always-on machine or free cloud VM; only worth it if step 5 shows late jobs | Owner's decision |

## Reviewed and deliberately not done

Two Codex reviews ran on 27 December 2026. These points were checked and left:

- **Fetch descriptions for foreign on-site jobs that might sponsor a visa.** Only
  6 stored jobs ever qualified by relocation and none matched; it would add up
  to 475 requests per full check.
- **Index on `seen_jobs(first_seen_at)`.** 2,919 rows; the query is instant.
- **Exactly-once Telegram delivery.** If Telegram accepts a message but its reply
  is lost, the retry can send it twice. A rare duplicate beats a missed job.
- **SmartRecruiters and Hirist extra pages.** The first page is the newest.

A range such as "4-7 years" is judged by its lower number, like "4+ years"
(`matcher._required_years`): with 3 years and a maximum of 5 it passes, labelled
"4+ years stretch", while "6-9 years" is rejected. "Member of Technical Staff"
and "MTS" are read as "software engineer" (`matcher.role_title`), so the seniority
word "staff" does not reject them; "Senior" or "Principal" before them still does.
`job_sightings` holds
about 125 MB of the 221 MB database; deleting old rows needs the owner's
agreement.

## Roll back

The state before the rebuild, including the then-uncommitted work, is in
`data/backups/pre-revamp-20261227/` (Git-ignored): `uncommitted.patch`,
`untracked.tgz`, `env.bak` (secrets), and `jobs.db`. Stop the three services
before restoring the database ([backup and recovery](operations.md#backup-and-recovery)).
