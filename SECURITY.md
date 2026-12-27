# Security and privacy

Job Radar is designed for one trusted operator on a local machine. It stores
resume-derived data, job descriptions, application history, and operational
metadata. Treat the repository's runtime state as private.

## Secrets

Keep these values only in `.env`, a systemd environment file with restrictive
permissions, or a deployment secret manager:

- `TELEGRAM_BOT_TOKEN`;
- `TELEGRAM_CHAT_ID` when personal identity is sensitive;
- `OPENAI_API_KEY`;
- `JOB_RADAR_UI_TOKEN`.

Never commit `.env`, logs containing tokens, or copied HTTP request headers. If
a token is exposed, rotate it at the provider and restart every process using
the old value.

## Private data

Do not commit or broadly share:

- resume PDFs;
- `data/jobs.db` and its WAL/SHM sidecars;
- `data/resume_profile.json`;
- backups;
- scraper/UI logs;
- application notes and document-version fields.
- Playwright failure screenshots, traces, and storage-state files; these can
  contain page text, uploaded resumes, cookies, or other applicant data.

Backups contain the same sensitive data as the active database. Store them on
an encrypted volume, restrict file permissions, and remove copies according to
your retention policy.

## Web UI exposure

The built-in server provides HTTP, not HTTPS. It has one bearer token and no
users, roles, sessions, lockout, or token rotation mechanism. The token is
optional on loopback and mandatory for every non-loopback bind.

- Keep the host binding on `127.0.0.1` for ordinary use.
- Set `JOB_RADAR_UI_TOKEN` even on a shared local machine.
- Do not expose port 8765 directly to the internet.
- For remote access, use a trusted tunnel or reverse proxy providing TLS and
  strong authentication, and keep firewall scope narrow.
- Remember that `/` and `/health` remain unauthenticated.

Mutating requests are additionally protected against DNS rebinding: on a
loopback bind the presented `Host` header must itself be a loopback name even
when it matches the `Origin` header, so rebinding pages cannot reach mutation
endpoints by echoing their own host.

The UI stores its bearer token in browser local storage. Do not use it from an
untrusted browser profile.

## Telegram

Commands and callbacks are accepted only when their chat ID matches
`TELEGRAM_CHAT_ID`. Protect the bot token because it authorizes message sends
and update polling. Do not reuse the bot for unrelated public workflows.

## OpenAI semantic scoring

When enabled, semantic scoring sends a compact list of resume-derived roles and
skills plus up to 4,000 characters of title, company, and job description per
candidate to the configured OpenAI embeddings model. It does not intentionally
send the resume PDF itself. Leave semantic scoring disabled if that data flow
does not match your privacy requirements.

## Scraping and external services

The application calls third-party public pages and APIs. Keep request volume
bounded, respect source terms and applicable law, and disable an adapter when
you are not authorized to use it. Cooldowns and source intervals reduce load
but do not replace an operator's compliance review.

Additional hardening in this area:

- ATS company slugs taken from search results are validated against a strict
  identifier pattern before any API URL is built; invalid slugs are discarded.
- HTTP response bodies are capped at 5 MiB per request before parsing.
- The Google Programmable Search key is sent in the `X-goog-api-key` header,
  never in URLs.
- Provider failure messages are redacted against configured secret values
  (`TELEGRAM_BOT_TOKEN`, `OPENAI_API_KEY`, `GOOGLE_CSE_KEY`,
  `JOB_RADAR_UI_TOKEN`, `JOB_RADAR_APPLICATION_WEBHOOK_SECRET`) before they
  are persisted to `provider_state`, `scrape_runs`, or sent as alerts.
- Backups are written with owner-only permissions (`0600`) regardless of umask.
- Browser evidence is written below an owner-only directory, artifact files are
  `0600`, and only relative paths plus opaque redacted error references enter
  SQLite. A post-click ambiguity is held for review instead of being retried.

## Incident response

If credentials or private state may be exposed:

1. stop the scheduler and UI;
2. revoke/rotate Telegram, OpenAI, and UI tokens;
3. remove public access and preserve necessary audit evidence;
4. identify exposed databases, backups, resumes, and logs;
5. restore from a verified private backup if state integrity is uncertain;
6. restart with new credentials and inspect the next run.

Report security issues privately to the repository owner rather than opening a
public issue containing credentials, resumes, database samples, or logs.
