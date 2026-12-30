# Job sources

Job Radar merges JobSpy results and external adapters into one common row
shape before matching. Every provider and adapter is isolated so a
failure cannot discard another source's results.

## Common output contract

External adapters return a pandas data frame with these columns:

| Field | Meaning |
|---|---|
| `title` | Job title; required for useful matching and fallback identity. |
| `company` | Display company; required for fallback identity. |
| `city`, `state`, `country` | Location fields when available. |
| `job_url` | Canonical public listing URL when available. |
| `description` | Plain or source-provided job text, generally bounded by the adapter. |
| `is_remote` | Boolean remote signal when the source exposes or implies it. |
| `remote_restriction` | Explicit remote-region restriction, such as Europe-only. |
| `site` | Provider identity such as `google` or `ats:greenhouse`. |
| `date_posted` | Source timestamp where available. |
| `min_amount`, `max_amount`, `currency` | Salary fields where available. |

Missing columns are added with null values by `sources.common.frame`. External
rows are de-duplicated by exact `job_url` before joining JobSpy rows. The later
SQLite identity stage performs stronger URL normalization.

All `requests`-based HTTP reads go through `sources.common.bounded_text` or
`bounded_json`, which refuse any response body larger than 5 MiB before it is
parsed.

## Source matrix

| Source | Mechanism | Default configured cadence | Credentials |
|---|---|---:|---|
| LinkedIn, Indeed | `python-jobspy`, one call per site/search | Main run cadence | None in this project |
| HN Who's Hiring | Algolia thread search, HN item API, HTML parsing | 6 hours | None |
| Cutshort | JSON embedded in public search pages | 1 hour | None |
| Hirist | Category page and structured feed over HTTP | 1 hour | None |
| Employer boards | Verify employers' Greenhouse, Ashby, and Lever boards from eligible stored jobs | 0.4 hours | None |
| ATS APIs | Greenhouse, Lever, Ashby, SmartRecruiters public APIs | 0.4 hours | None |
| Himalayas | Public search API, `country=IN` | 2 hours | None |
| RemoteOK, Jobicy, We Work Remotely | Public JSON/RSS feeds | 1 hour | None |
| Workable | Jobs embedded in public search-page HTML | 1 hour | None |
| Mail alerts | Readonly IMAP for eight job boards, plus five hiring systems for application mail | Disabled; 0.4 hours when enabled | Mail account |
| ATS discovery | Google CSE when configured, otherwise DuckDuckGo HTML/Lite, then ATS API fetch | Disabled | Optional Google CSE |

The interval is measured from the last attempt that returned jobs or part of them;
a failed source is retried on the next run. When one page of a source fails, the
others are kept. HTTP 429 pauses a source for at least its `Retry-After`,
or for `cooldown_minutes` when some of its pages were read first. `--dry-run` forces
external adapters regardless of interval and does not update their state.

## JobSpy

`searches[]` and generated searches are split by `site_name`. Each site is
called independently and receives the search fields accepted by JobSpy; local
metadata such as `name` and `always_run` is removed first. The production
dynamic-search configuration uses LinkedIn to avoid frequent Google
rate limits. Naukri is not configured: it answers `recaptcha required`. The static Google-backed searches remain available as a fallback
when `dynamic_searches.enabled` is disabled; ATS discovery is a separate,
slower source with its own cadence and optional Google CSE credentials.

Important rules:

- a site already blocked during the current run is skipped for later searches;
- persisted active cooldowns are checked before requests;
- missing `hours_old` is filled from `scraping.max_posting_age_days`, except
  for the invalid Indeed combination described below;
- Indeed requires `country_indeed`;
- Indeed cannot combine `hours_old`, `job_type`, and `is_remote` together;
- every search reads the newest page; `hours_old` shrinks to the time since that
  search last succeeded (minimum two hours), and grows again after sleep;
- within a window of 24 hours or less, the window start replaces a missing or
  older `date_posted`, because JobSpy drops the date of LinkedIn's newest cards;
- LinkedIn is read in slices of at most 20 results with an explicit offset,
  because one longer JobSpy call skips results 20-29. The total stays the same.
  Reading stops at an empty or short slice or a refusal; what arrived is kept, the
  search is not checkpointed after a refusal, and an HTTP 429 also skips
  LinkedIn's later searches in that run;
- after more than six hours without a success a search reads up to 50 results;
  `catch_up_cap=reached` in the log means older ones were left unread;
- jobs from a LinkedIn search with `is_remote: true` are marked remote, because
  JobSpy only does so when the card's words say it. Their location still decides
  whether the country is allowed;
- JobSpy logs some refusals and returns nothing; those logged errors are treated
  as failures, not as empty results;
- empty results are successful and contribute to empty-run health tracking;
- an exception containing HTTP 429 creates exponential cooldown state;
- HTTP 406/reCAPTCHA challenges stop later requests to that provider in the
  current run and create the same persisted cooldown protection;
- other exceptions increment provider failure state.

ATS board requests and discovery searches propagate transport and parsing
failures to the source runner. If one company fails while another succeeds,
the returned jobs are preserved and the source is recorded as
`partial_success` with bounded error details; a complete failure is not
reported as a successful empty result.

## HN Who's Hiring

Configuration keys:

- `interval_hours`;
- `max_comments` (500), limiting top-level thread comments, newest first.

The adapter finds the newest exact monthly Who's Hiring thread, reads top-level
comments, removes HTML, derives a company/title headline, and identifies remote
region restrictions. The comment URL becomes the stable job URL.

The adapter and matcher share candidate-post detection, so personal
introductions, `SEEKING WORK`, and candidate `Location`/`Technologies` forms
are excluded even for stored listings. Hiring founders and company posts stay.
Remote status comes from the derived headline before the body: `ONSITE` and
`no remote` take
precedence over body mentions. EEA/EU, US/CAN, and other explicit regions limit
remote eligibility; worldwide, India, unrestricted `REMOTE`, and
`Remote (Full-time)` remain eligible for India. On-site/hybrid posts must name
an allowed country or city or offer enabled relocation, rather than passing
because their country field is missing.

HN posts are free-form. Company, location, and role parsing is necessarily
heuristic and should be checked when a result appears incorrect.

## Cutshort

Configuration keys:

- `interval_hours`;
- `pages`, a bounded list of public result URLs.

The adapter reads the page's `__NEXT_DATA__` JSON. A page without jobs is a
failure and records a `scraper_health` event.

## Hirist

Configuration keys:

- `interval_hours`;
- `categories[]`, each containing `name` and `page_url`;
- `max_results_per_category`.

The category page supplies the category identifier; the structured feed is then
fetched and normalized. Neither request needs a browser.

## Remote feeds

`himalayas` accepts `queries[]` and `country`. Himalayas caches searches for up to
four hours, so a shorter interval gains nothing. `remoteok`, `jobicy`, and
`weworkremotely` take only `interval_hours`. Region limits are kept in
`remote_restriction`, so a "remote" job limited to another country is rejected.
These feeds ask that listings link back to them; the original URL is kept.

## Workable

`workable` is enabled in the shipped configuration and runs hourly. It accepts
`country` (default `india`) and `pages[]`, a list of role names. The configured
roles are `backend-engineer`, `backend-developer`, `software-engineer`,
`software-developer`, `python`, `golang`, `devops-engineer`,
`full-stack-developer`, and `ai-engineer`.

Country and role names must pass the existing safe-slug validation before the
adapter builds `https://jobs.workable.com/search/<country>/<role>-jobs`.
The measured robots rules allow `/search/*` and disallow `/search*?*`, so requests
never add query strings or follow `nextPageToken`. The adapter waits two seconds
between pages, with no wait before the first.

Each page holds at most 20 jobs, ordered by relevance rather than date. The
adapter reads the embedded `"jobs":` JSON array without treating the surrounding
`window.jobBoard` JavaScript as JSON. It strips HTML from the description and
requirements, keeps the listing date and location, and applies
`max_posting_age_days` locally. Only `workplace: remote` sets the remote flag;
the country name is then the remote restriction. These jobs require **apply
yourself**; Job Radar does not submit Workable applications.

An empty jobs array is valid. Missing jobs data or a redirect is a layout-change
error, and an odd job entry does not discard the others. A job without a country
gets the country of the page it was listed on. Page errors are retained alongside
successful results; the first HTTP 429 stops later pages. This reads only the
first relevance page for each role, so it does not cover every recent job.
The [application-systems notes](knowledge-base/application-systems.md#workable-reading-routes)
record the measurements and why the widget API and XML feed are not used.

## Employer boards

`employer_boards` checks up to `batch_size` employers (default 100) per run,
before `ats_apis`: employers with an eligible `market_jobs` row from a non-ATS
source, newest first. `runtime_state.employer_boards_checked` remembers the
employers already checked, so the backlog is worked off over many runs and
afterwards only new employers are checked. An unreachable board or unexpected
response is tried on up to three runs. A checked employer is not read again.

For each employer it tries joined and hyphenated slugs against Greenhouse's
board metadata API and Ashby/Lever's public board page titles. Known boards in
the shipped JSON, `ats_companies`, or `discovered_companies` are skipped.
Reads are bounded, slugs validated, and a missing board is silent. Board names
must match after company normalization and ignoring spaces, allowing only
generic trailing words such as Software, Labs, India, or GmbH. Sandbox, test,
testing, demo, and partner accounts are refused.
When employers in the same group share a slug, only the first one's name is
checked against it; the second employer remains unchecked for the next run.

A matching board is read once with its existing ATS fetcher. It is saved only
when it has an open engineering job, of any age, in `countries` (default `[india]`) or a remote
role without a foreign restriction, including the matcher's worldwide, global,
anywhere, APAC, and Asia terms (also in mixed regions such as US or Worldwide).
It keeps the employer's most common stored
display spelling so board and LinkedIn copies share the same company identity.

Each run then checks the next `directory_batch_size` boards (default 40;
`0` disables this step) from `job_radar/sources/ats_directory.json`. Its 8,972
Greenhouse, Ashby, and Lever boards come from the
[StoreSignal ATS job boards directory](https://github.com/storesignalhq/ats-job-boards)
(CC BY 4.0, verified 2026-12-05), excluding boards in `ats_boards.json`.
Known boards are skipped. These supplied boards need no employer-name match,
but unsafe names are still refused. A board is saved if any open job is in
`countries`, regardless of title, or passes the engineering and remote checks
above. It keeps the directory's company name, except Greenhouse uses its safe
board API name. This lets the ATS reader notice future engineering openings
at employers currently hiring for other roles.

`runtime_state.employer_boards_directory` holds only the list `position` and
the round's `started` date. A completed round restarts once 30 days have passed
since it began. Unreachable boards are retried next
round; if every board fails, the position does not move, except
at the end of the list. HTTP 429 and the time
limit leave the cursor at the first unchecked board; successful in-flight
checks can still save boards beyond that position.

Validation reads never commit ETags: the ATS adapter still reads the new jobs.
Both sources have the same interval, so new boards are normally read in the
same run.

Both steps share eight workers, a ten-second maximum request timeout, and a
two-minute time limit, processing ten employers or directory boards at a time.
A run goes on next time after reaching that limit. Other failures are
logged; if every request fails, the source fails and no employer try is counted. HTTP 429
stops further probes, keeps boards already found, leaves unfinished employers for
later, and raises for the runner's cooldown. Already running requests may finish. Empty or idle runs
report positive `checked` health, rather than triggering the empty-result
breaker; the count includes both discovery steps. Dry runs save neither boards,
checked employers, nor directory progress (`persist_state: false`).

## ATS APIs

Companies come from `job_radar/sources/ats_boards.json`, top-level
`ats_companies`, and any previously stored by discovery. The shipped list was
selected on 2026-12-27 from the open dataset published by
[job-board-aggregator](https://github.com/Riley-Dorrington/job-board-aggregator)
(CC BY-NC 4.0, non-commercial use), with names from
[ats-job-boards](https://github.com/storesignalhq/ats-job-boards) (CC BY 4.0).

Boards are polled eight at a time with `If-None-Match`. Versions are saved in
`runtime_state` only after the returned jobs are stored, so an interrupted run
rereads them. Only engineering titles are kept. The source's result count is the
number of boards read. It is reported as degraded only when more than a tenth of
the boards fail.

Greenhouse and SmartRecruiters lists omit descriptions; `enrich.py` reads them
for promising jobs, as it does for LinkedIn, when `scraping.fetch_descriptions`
is on. SmartRecruiters detail reads join the job description, qualifications,
and additional information sections, leave out the company description, and
share the `ats:smartrecruiters` budget of 60 requests per run.

LinkedIn often refuses job pages for hours. Normal runs store current jobs before
spending the four-page budget across current and stored LinkedIn candidates last
seen in the last 72 hours: not excluded, score 4 or more, no full description,
active, and not rejected or applied
to; highest action priority first, then highest match score, then newest first-seen
time. The job is judged again with its text before instant alerts are selected,
and a new match is alerted like a new job. Dry runs read only current candidates
without writing. A job page that answers 404 or 410 is not requested again;
one without readable text is given up after three tries (`description_failures` in
`runtime_state`). A cooldown of `linkedin_details` stops all of this.

Supported providers:

| Provider | Public API identifier | Result `site` |
|---|---|---|
| Greenhouse | board slug | `ats:greenhouse` |
| Lever | postings account slug | `ats:lever` |
| Ashby | job-board slug | `ats:ashby` |
| SmartRecruiters | company identifier | `ats:smartrecruiters` |

Board slugs must match `^[a-z0-9][a-z0-9._-]{0,80}$`. Slugs outside that
pattern — including anything derived from search results — raise `ValueError`
and are recorded as that company's failure rather than being interpolated into
provider API URLs.

Unknown providers are logged and skipped. Individual companies are isolated;
a missing board or failed company request does not stop the remaining targets.
After an HTTP 429 the rest of that provider's boards wait: `runtime_state.ats_unread_boards`
keeps them, and the next run reads them first.
Results older than `max_posting_age_days` are filtered where the provider
supplies a parseable date.

## Mail alerts

The `mail_alerts` adapter, on since 27 December 2026, reads at most 100 oldest fresh messages from allowlisted LinkedIn, Naukri, Indeed, Instahyre, Cutshort, Hirist, Foundit, and Wellfound senders, using readonly `INBOX`, `BODY.PEEK`, and a 2 MiB per-message limit. It rechecks each parsed sender domain, requires Gmail's own DMARC pass for that domain, accepts only HTTPS job links on the same fixed domain allowlist, and unwraps tracking query values locally without following them. Mailbox UID and UIDVALIDITY state is committed only after returned jobs reach the normal storage boundary, so an interrupted run rereads them.

Four kinds of message are used:

- **Job alerts** (LinkedIn cards and direct links): title, company, and place.
- **Naukri invites** ("Job | title in city"): the whole description is in the
  mail, so normal matching decides. The stored link opens the mail in Gmail,
  because Naukri's own links can sign the owner in.
- **Replies** (subjects such as "RE:", "shortlisted", "questionnaire", "new
  message"): Telegram messages list the subjects with Gmail links, six to a
  message. Message text is never stored or sent. If Telegram fails, the next
  run sends them all again.

- **Application mails**, described next.

Two replies can be missed: one in a mail over 2 MiB (the run records the
skipped mail as a source error), and one that arrives while the reader is off
for longer than `max_posting_age_days`.

### Applications recorded from mail

The same reader also accepts Greenhouse, Ashby, Lever, Workday, and SmartRecruiters
senders. They only report on applications and never add job rows. For the job boards,
the subject must mention an application or interview. The body is read for rejection
and interview wording before anything counts as a receipt
(`sources/application_mail.py`); `mail_applications.py` then acts:

| Mail | Condition | Result |
|---|---|---|
| Receipt | Exactly one stored job by link, or by company and title seen within 90 days of the mail | Recorded as applied, with the mail's date and the site as channel |
| Receipt | No similar job, and company and title both clear | A minimal job with site `manual` is stored and recorded; no alert, packet, or automation |
| Receipt | Already recorded, or the company's receipt within 3 days of a recorded application there | Nothing; a later stage is never moved back |
| Receipt | Several jobs, an unclear name, or mixed wording | One Telegram question with the mail link; nothing is recorded |
| Rejection, interview | Exactly one recorded application fits and the stage would move forward | Telegram message with one button that sets the stage |
| Rejection, interview | Otherwise | Listed with the other replies |

For a hiring system, a new job also needs the sender or subject to name the same
company. Subjects starting with "Re:" are always shown as replies. Each handled mail
leaves one `runtime_state` key (`mail_event:` and a hash of its message ID), so
reading it again does nothing. The mail position is saved only after all events and
messages are done. Mail text and sender names are not stored.

Older mail can be read once; see
[Record older applications](operations.md#record-older-applications).

## Jobs you add yourself

A screenshot, document, pasted text, or Telegram message becomes a job with site
`manual` (`job_radar/job_import.py`). It is rated like any other job, never sends
an alert, and always appears in the Inbox, with a warning when a rule would have
excluded it.

- Labels such as `Role:` and `Company:` win. Next come a job page header and
  sentences such as "Acme is hiring a Backend Engineer". The company is never
  guessed: without one, the import waits for you to fill it in.
- A job with the same link, or the same title and company, is reused. It keeps
  its site and published details, and returns to the Inbox if the rules had hidden it.
  Links to a careers page or a shared form do not identify a job.
- The posting date is today unless the text states one.

## ATS discovery

When `GOOGLE_CSE_KEY` and `GOOGLE_CSE_ID` are configured, discovery uses the
Google Programmable Search API with the key sent in the `X-goog-api-key`
header so it never appears in request URLs or recorded error messages.
Without those variables it falls back to DuckDuckGo HTML, then DuckDuckGo Lite
when the HTML endpoint answers 202. For up to three role terms derived from
configured searches, it searches these domains:

- `boards.greenhouse.io`;
- `jobs.lever.co`;
- `jobs.ashbyhq.com`;
- `jobs.smartrecruiters.com`.

It waits 1.5 seconds after each search request, extracts provider/company
slugs, stores unseen slugs in `discovered_companies`, and fetches jobs from
newly discovered companies during that run. Extracted slugs must satisfy the
strict identifier pattern described under ATS APIs; encoded traversal, query
characters, or other unsafe segments cause the result URL to be discarded.
Previously discovered companies are included later by the regular ATS API
adapter.

## Adapter status values

| Status | Meaning |
|---|---|
| `success` | Request completed, including ordinary zero-result responses. |
| `scheduled_skip` | External source is not due yet. |
| `cooldown` | Persisted cooldown prevented a request. |
| `skipped_blocked` | A JobSpy site was blocked earlier in the same run. |
| `blocked_429` | A request hit an HTTP 429 condition. |
| `blocked_empty` | Repeated empty successes triggered the circuit breaker. |
| `failure` | Non-rate-limit exception. |

Statuses, result counts, bounded errors, cooldown times, and per-search detail
are serialized into `scrape_runs.provider_status`.

## Adding an adapter

1. Create `job_radar/sources/<name>.py` with a `scrape(settings, session,
   timeout) -> pandas.DataFrame` function.
2. Normalize rows through `sources.common.frame`.
3. Register the adapter in `sources.runner.ADAPTERS`.
4. Add an explicit disabled or bounded configuration section.
5. Add offline fixtures and tests for successful parsing, empty results,
   malformed input, and source failure isolation.
6. Document credentials, rate limits, data fields, and selectors here.
7. Run the full offline suite and a state-safe dry run.
