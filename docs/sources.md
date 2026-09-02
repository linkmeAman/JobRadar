# Job sources

Job Radar merges JobSpy results and five external adapter groups into one
common row shape before matching. Every provider and adapter is isolated so a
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
| LinkedIn, Naukri, Google, Indeed | `python-jobspy`, one call per site/search | Main run cadence | None in this project |
| HN Who's Hiring | Algolia thread search, HN item API, HTML parsing | 12 hours | None |
| Cutshort | Public search pages via Scrapling `Fetcher` | 6 hours | None |
| Hirist | Category lookup via `StealthyFetcher`, structured feed fetch | 6 hours | None |
| ATS APIs | Greenhouse, Lever, Ashby, SmartRecruiters public APIs | 6 hours | None |
| ATS discovery | Google CSE when configured, otherwise DuckDuckGo HTML/Lite, then ATS API fetch | 6 hours | Optional Google CSE |

The interval is measured from persisted source attempts. `--dry-run` forces
external adapters regardless of interval and does not update their state.

## JobSpy

`searches[]` and generated searches are split by `site_name`. Each site is
called independently and receives the search fields accepted by JobSpy; local
metadata such as `name` and `always_run` is removed first. The production
dynamic-search configuration uses LinkedIn and Naukri to avoid frequent Google
rate limits. The static Google-backed searches remain available as a fallback
when `dynamic_searches.enabled` is disabled; ATS discovery is a separate,
slower source with its own cadence and optional Google CSE credentials.

Important rules:

- a site already blocked during the current run is skipped for later searches;
- persisted active cooldowns are checked before requests;
- missing `hours_old` is filled from `scraping.max_posting_age_days`, except
  for the invalid Indeed combination described below;
- Indeed requires `country_indeed`;
- Indeed cannot combine `hours_old`, `job_type`, and `is_remote` together;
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
- `max_comments`, limiting top-level thread comments.

The adapter finds the newest exact monthly Who's Hiring thread, reads top-level
comments, removes HTML, derives a company/title headline, and identifies remote
region restrictions. The comment URL becomes the stable job URL.

HN posts are free-form. Company, location, and role parsing is necessarily
heuristic and should be checked when a result appears incorrect.

## Cutshort

Configuration keys:

- `interval_hours`;
- `pages`, a bounded list of public result URLs;
- `max_results_per_page`.

The adapter uses Scrapling's `Fetcher` and DOM selectors to extract public job
cards. Selector relocation/health events are persisted in `scraper_health`.
Changes to the public page can produce a successful zero-result run before
hard parser errors appear, which is why empty-run health monitoring matters.

## Hirist

Configuration keys:

- `interval_hours`;
- `categories[]`, each containing `name` and `page_url`;
- `max_results_per_category`.

The category page is opened with Scrapling's headless `StealthyFetcher` to find
the category identifier, then the structured feed is fetched and normalized.
Local installations and Docker images must include the browser/runtime support
required by `scrapling[fetchers]`.

## ATS APIs

Static companies are configured at top-level `ats_companies`. The adapter also
loads companies previously stored by discovery.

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
Results older than `max_posting_age_days` are filtered where the provider
supplies a parseable date.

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
