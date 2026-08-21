# Documentation change log

This file tracks documentation-wide audits and corrections. Runtime behavior
changes should also be recorded in normal version-control history.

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
