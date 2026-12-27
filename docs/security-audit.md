# Security audit — scraping pipeline and application surface

Audit date: 2026-08-25. Scope: the whole repository with emphasis on the
scraping pipeline (`job_radar/scraper.py`, `job_radar/sources/*`), the local
web UI (`job_radar/web/`), outbound integrations (Telegram, OpenAI,
application webhook), persistence (`storage.py`, `backup.py`), and deployment
artifacts (`Dockerfile`, `docker-compose.yml`, `deploy/`).

Every finding below was verified against source before being listed. Items in
"Fixed in this audit" have regression tests; "Advisories" are accepted-risk or
operator-decision items; "Residual risks" are limits of what static review can
prove.

## Fixed in this audit

### 1. Slug injection into ATS API URLs (Medium) — fixed

- Where: `job_radar/sources/discovery.py` (slug extraction), `job_radar/sources/ats_apis.py` (URL construction).
- Issue: company slugs discovered from DuckDuckGo/Google search results were interpolated directly into provider API URLs such as `https://boards-api.greenhouse.io/v1/boards/{slug}/jobs`. A crafted result URL could carry path/query characters that redirect the request to an unintended endpoint on those hosts.
- Fix: strict identifier pattern (`^[a-z0-9][a-z0-9._-]{0,80}$`) enforced in `extract_slug_from_url()` and again via `validate_slug()` inside every ATS fetcher; invalid slugs raise `ValueError` and are recorded as ordinary per-company failures.
- Tests: `tests/test_ats_apis.py::test_ats_fetchers_reject_unsafe_slugs`, `tests/test_discovery.py::test_extract_slug_rejects_unsafe_identifiers`.

### 2. Google CSE key leakage through error messages (Medium-High) — fixed

- Where: `job_radar/sources/discovery.py::_google_cse_site_search`.
- Issue: the API key traveled as a `key=` URL query parameter. `requests` exceptions embed the full request URL, so a failed CSE call could persist the key into `provider_state.last_status`, `scrape_runs.provider_status`/`error`, and Telegram degradation alerts.
- Fix: the key now travels in the `X-goog-api-key` header so it can never appear in URLs or exception messages.
- Defense in depth: `scrape_state.redact_secrets()` masks configured secret values (`TELEGRAM_BOT_TOKEN`, `OPENAI_API_KEY`, `GOOGLE_CSE_KEY`, `JOB_RADAR_UI_TOKEN`, `JOB_RADAR_APPLICATION_WEBHOOK_SECRET`) in every persisted failure message, run record, and degradation alert payload.
- Tests: `tests/test_discovery.py::test_google_cse_uses_header_not_url_for_api_key`, three redaction tests in `tests/test_scrape_state.py`.

### 3. DNS rebinding defeats the same-origin check (Medium when no UI token) — fixed

- Where: `job_radar/web/server.py::_same_origin`.
- Issue: mutations compared the `Origin` host against the `Host` header. Under DNS rebinding both values come from the attacker's page, so they always match; with `JOB_RADAR_UI_TOKEN` unset on loopback, a malicious webpage could read and mutate local job/application state.
- Fix: on loopback binds the server computes an allowlist of legitimate Host headers (`127.0.0.1`, `localhost`, `[::1]`, each optionally with port). A mutation whose presented Host is not on the allowlist is rejected with 403 even when Origin matches. Non-loopback binds keep prior behavior (token mandatory).
- Tests: `tests/test_web.py::test_mutations_reject_rebound_host_on_loopback_bind`.

### 4. Backups inherit umask permissions (Low-Medium) — fixed

- Where: `job_radar/backup.py`.
- Issue: backup files contain the complete database (application notes, resume-derived data) but were created with default umask permissions, typically world-readable on shared systems.
- Fix: backups and restored databases are chmod'd to `0600` before their atomic rename.
- Test: `tests/test_backup.py` asserts mode `0600`.

### 5. Unbounded HTTP response bodies (Low-Medium) — fixed for requests-based adapters

- Where: all `requests`-based reads in `sources/ats_apis.py`, `sources/hacker_news.py`, `sources/discovery.py`.
- Issue: no adapter limited download size before parsing; a hostile or broken source could exhaust memory.
- Fix: `bounded_text()` / `bounded_json()` helpers enforce a 5 MiB ceiling per response (Content-Length pre-check plus actual-size check) across all requests-based call sites.
- Residual gap: Scrapling `Fetcher`/`StealthyFetcher` responses (Cutshort, Hirist) do not expose an equivalent hook; see advisories.

### 6. Resume files one step away from git (Low → caught staged) — fixed

- Where: `.gitignore`, git index.
- Issue: a personal resume PDF, its LaTeX source, and three rendered preview images sat in the working tree while their directories were not ignored — and worse, all five were **already staged for commit** in the index, so a plain `git commit` would have published them to the public remote despite any ignore rules.
- Fix: added `output/` and `tmp/` to `.gitignore`, unstaged all five index entries with `git restore --staged` (files untouched on disk), and verified the staged tree is empty via `git diff --cached --name-only`.
- Verification: `git check-ignore` confirms both paths are ignored; no private file remains in the index.

### 7. systemd units ran without sandboxing (Low) — fixed

- Where: `deploy/*.service`.
- Issue: services ran with full filesystem access and privilege escalation available.
- Fix: all four units now set `NoNewPrivileges=true`, `ProtectSystem=strict`, `ProtectHome=read-only`, `PrivateTmp=true`, `RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6` (backup unit: `AF_UNIX` only), with `ReadWritePaths=/opt/job-radar/data` as the sole writable path. Reinstall the units (`systemctl daemon-reload`) to apply.

## Verified safe (no change needed)

- **SQL injection**: every query across `storage.py`, `web/server.py`, `dedupe.py`, `auto_apply.py`, `document_library.py`, `scrape_state.py` uses parameter binding; dynamic SQL fragments are built only from whitelisted literals (status/sort/family enums), never user input.
- **UI XSS**: `index.html` escapes every interpolation through `esc()`, which also escapes quotes for attribute contexts, and restricts links via `safeUrl()` to `http(s)` schemes. Scraped titles/companies/descriptions cannot inject markup.
- **Upload handling**: filenames reduced to basename, stored under generated UUID names with extension allowlist, 25 MiB upload cap, DOCX zip-bomb guard (100 MiB uncompressed), PDF magic-byte check, UTF-8 validation.
- **Token comparison**: bearer check uses `hmac.compare_digest`; token never logged; Telegram errors are sanitized before raising.
- **Telegram injection**: messages are sent without `parse_mode`, so scraped content cannot inject Markdown/HTML; callback data contains only bounded job-id prefixes.
- **Webhook worker**: HMAC-SHA256 signature over the exact body, idempotency key, bounded retries with exponential backoff, lease recovery; target URL comes only from operator env config.
- **Playwright application worker**: the browser path requires an approved
  packet, uses an exact HTTPS host allowlist, rejects unknown required fields,
  verifies an explicit confirmation state, stores only relative owner-only
  artifact paths plus opaque redacted error references, and fences uncertain
  post-click attempts from automatic lease retries.
- **Semantic scoring privacy**: matches documented bounds exactly (roles/skills summary + ≤4,000 chars per candidate, ≤10 jobs/run, disabled by default); API key sent via Authorization header.
- **Git hygiene**: no secrets, databases, logs, or resumes tracked.

## Advisories (accepted risk / operator decision)

1. **Hirist Cloudflare Turnstile bypass** (`sources/hirist.py`): StealthyFetcher fingerprinting circumvents an anti-bot control. This carries ToS/legal exposure that code changes cannot remove. Disable the `hirist` source if compliance matters more than coverage.
2. **Scrapling internals monkey-patch** (`sources/common.py`): pins Chromium fingerprint version 141 with a silent `except (ImportError, AttributeError): pass`. A future Scrapling upgrade may fail at runtime instead of import time. Revisit whenever bumping `scrapling[fetchers]`.
3. **CSP allows `'unsafe-inline'` scripts/styles**: acceptable because all rendering is escaped, but moving inline JS/CSS out of `index.html` would let the CSP be tightened to remove the largest remaining browser-side blast radius (token sits in localStorage).
4. **DDG adapter etiquette**: hardcoded Chrome UA overrides the honest session UA, anomaly/captcha pages return HTTP 200 and parse as zero results silently, and the polite delay sleeps after the final request too. Functional, but behind current best practice; consider anomaly detection and honest UA rotation.
5. **No robots.txt handling, ETag caching, proxy support, or retry jitter anywhere**: resilience currently rests on persisted cooldowns and source intervals. Fine for a single-operator tool; add these if volume grows.
6. **Floating base image tag** (`python:3.14-slim`) and fat single-stage image: pin by digest and/or split a builder stage when convenient.
7. **~~config.yaml contained personal absolute paths~~ — resolved 2026-08-25**: the tracked config now ships a generic relative placeholder under `resumes/`, real paths moved to this machine's `.env` via `JOB_RADAR_RESUME_PATHS`, and offline resolution was verified against both local files. History before this commit still exposes the old paths; rewrite history only if that matters to you.
8. **Dependency CVE sweep — performed 2026-08-25 (`pip-audit -l`)**:
   - Fixed by pin bump + venv upgrade: `markdownify` 0.13.1→0.14.1 (PYSEC-2026-1604), `pypdf` 6.14.2→6.15.0 (PYSEC-2026-3655/-3656); `pip` tooling upgraded to 26.2.1 (PYSEC-2026-3721).
   - Known-vulnerable, deliberately not bumped: `transformers` 4.57.6 carries five advisories whose fixes start at 5.0.0 and complete at **5.5.0**. That is a major-version leap interacting with the pinned `keybert==0.9.0` / `sentence-transformers` stack; apply it in a dedicated pass that re-verifies keyword extraction against real models, not mocked tests.
   - `python-jobspy` declares `markdownify<0.14` but is installed `--no-deps` by design; 0.14.1 is API-compatible for its description conversion path.
   - Re-audit after upgrades: 5 findings remaining, all `transformers`.

## Residual risks

- Static review cannot prove absence of vulnerabilities in third-party dependencies (JobSpy, Scrapling, tls-client, docling); only runtime auditing can.
- The size-cap helpers check after transfer for non-streaming reads; true streaming caps would require mock-invasive refactors of every adapter.
- The DNS-rebinding guard trusts the loopback allowlist computed at bind time; a reverse-proxy deployment in front of the UI must forward matching Host headers or mutations will be rejected.

## Verification performed

- Focused suites: `pytest -q tests/test_ats_apis.py tests/test_discovery.py tests/test_scrape_state.py tests/test_backup.py tests/test_web.py` — 43 passed.
- Full offline suite, ruff, and mypy results recorded in the completion report for this task.
