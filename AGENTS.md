# AGENTS.md

## Purpose

Use subagents to reduce wall-clock time on substantial work in this repository
while keeping changes safe, reviewable, and easy to integrate. The primary agent
owns the plan, shared decisions, integration, and final verification.

## Project snapshot

- Job Radar is a Python 3.14+ scheduled job-discovery and application-tracking
  service.
- `job_radar/` contains the runtime package, `tests/` contains the offline test
  suite, `docs/` owns detailed behavioral contracts, and `deploy/` contains
  systemd, Docker, and macOS service definitions.
- SQLite is the source of truth. Executable schema and migrations live in
  `job_radar/storage.py`; `db/migrations/` contains reference artifacts.
- The local web UI uses the Python standard library and lives under
  `job_radar/web/`.
- Read `README.md`, `PROJECT.md`, and the relevant file in `docs/` before making
  architecture or behavior changes.

## Default subagent workflow

For any non-trivial task, first identify independent workstreams. Use subagents
when at least two bounded workstreams can proceed without depending on each
other. Good candidates include codebase mapping, source-specific research,
independent module changes, focused test design, regression review, security
review, and documentation impact analysis.

- Prefer parallel read-heavy work: exploration, tracing, review, test discovery,
  log analysis, and documentation checks.
- For write-heavy work, delegate only disjoint file or directory scopes. Give
  each subagent explicit ownership and do not assign the same file to multiple
  agents.
- Keep shared or high-conflict files with the primary agent. These commonly
  include `job_radar/main.py`, `job_radar/storage.py`, `config.yaml`, and central
  documentation indexes unless the task clearly isolates them.
- Use at most three concurrent subagents unless the available environment has a
  lower limit. Keep one slot for the primary agent to coordinate and integrate.
- While subagents run, the primary agent should do useful non-overlapping work;
  do not duplicate a delegated task.
- Avoid subagents for trivial edits, single-file changes with tightly coupled
  reasoning, or sequential work where the next step depends on the previous
  result.

## Delegation contract

Every delegated task must state:

1. The concrete objective and expected deliverable.
2. Exact file or directory ownership, including whether the task is read-only.
3. Relevant constraints and behavior that must remain unchanged.
4. The focused checks or tests to run.
5. The required handoff: findings, files changed, commands run, failures, and
   remaining risks.

Subagents must:

- inspect the applicable instructions and relevant code before editing;
- preserve existing user changes and avoid unrelated cleanup;
- never use destructive Git commands or discard another agent's work;
- add or update tests for behavior changes within their assigned scope;
- report concise evidence rather than raw command output;
- stop and report a conflict if safe ownership boundaries no longer hold.

## Integration workflow

The primary agent is the sole integration owner and must:

1. Inspect the working tree before delegation and account for pre-existing
   modifications.
2. Assign non-overlapping scopes and keep a short ownership map while agents
   are active.
3. Review every returned diff for correctness, scope, compatibility, security,
   and adherence to this file.
4. Resolve cross-module contracts centrally instead of asking multiple agents
   to edit the same integration point.
5. Run focused tests for each changed area, then the broadest practical offline
   verification after integration.
6. Summarize the combined outcome, verification evidence, and any unverified
   risks in the final response.

## Development commands

Set up the environment from the repository root:

```bash
python3.14 -m venv .venv
. .venv/bin/activate
python -m pip install -U -r requirements.txt
python -m pip install --no-deps -r requirements-jobspy.txt
python -m pip install -e '.[dev]'
```

Use focused checks during implementation:

```bash
python -m pytest -q tests/test_<area>.py
ruff check <changed paths>
mypy job_radar/environment.py job_radar/matcher.py job_radar/resume_profile.py
```

Run the repository checks before final handoff when practical:

```bash
ruff check job_radar tests
mypy job_radar/environment.py job_radar/matcher.py job_radar/resume_profile.py
python -m pytest -q
```

The test suite must remain offline. A dry run can contact live services and is
not part of routine verification:

```bash
python -m job_radar.main --dry-run
```

Only run it when live source traffic is explicitly appropriate.

## Change rules

- Keep changes minimal and aligned with existing module boundaries.
- Preserve Python 3.14 compatibility, Ruff's 88-character line length, and the
  existing type-checking configuration.
- Add regression tests for fixes and behavior tests for new features.
- Keep source adapters bounded, isolate provider failures, and use static
  fixtures rather than live network calls in tests.
- Treat `job_radar/storage.py` as the executable migration source. Database
  changes require legacy-schema coverage; destructive changes also require a
  tested backup, restore, and rollback plan.
- Web API changes must preserve bearer authentication, same-origin mutation
  checks, body limits, audit logging, bounded queries, and meaningful status
  codes.
- Matching changes require coverage for hard-exclusion precedence, score and
  reason output, boundary cases, missing values, country/remote restrictions,
  experience formats, feedback effects, and threshold ordering as applicable.
- When configuration changes, update `config.yaml` and `.env.example` as
  appropriate.
- Update the detailed document in `docs/` that owns the changed contract.
  Update `README.md` or `PROJECT.md` when user-visible setup or architecture
  changes.

## Security and data safety

- Never expose or commit `.env`, credentials, bearer tokens, resume files,
  `data/jobs.db`, SQLite sidecars, backups, application notes, or runtime logs.
- Do not print secrets or private resume/application content in tool output or
  summaries.
- Keep the web UI loopback-only unless the task explicitly changes deployment
  policy; non-loopback access requires a token and appropriate protection.
- Do not perform live scraping, Telegram sends, application submissions,
  deployment changes, or other external side effects unless the user explicitly
  authorizes them.
- Preserve the current working tree. Do not reset, checkout, delete, or overwrite
  pre-existing changes to make integration easier.

## Completion standard

Work is complete only when the requested behavior is implemented, delegated
results have been reviewed and integrated, relevant tests pass, documentation
is updated where required, and the final response clearly distinguishes passed
checks from anything that could not be verified.
