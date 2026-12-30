# Development guide

## Local workflow

```bash
python3.14 -m venv .venv
. .venv/bin/activate
python -m pip install -U -r requirements.txt
python -m pip install --no-deps -r requirements-jobspy.txt
python -m unittest discover -s tests -v
```

The tests are written with `unittest` and use mocks, temporary databases, and
local fixtures. They should not make live external requests. A dry run is a
separate live integration check and can contact every enabled source.

Use `python -m tests.seed_demo <new folder>` for invented demo data; see [dashboard photos](screens.md) for the full setup and start command.

`pyproject.toml` contains package metadata plus Ruff, mypy, and pytest settings.
The checked-in GitHub Actions workflow runs linting, focused static type checks,
and the full offline suite. Install the same developer tools locally with:

```bash
python -m pip install -e '.[dev]'
ruff check job_radar tests
mypy job_radar/environment.py job_radar/matcher.py job_radar/resume_profile.py
pytest -q
```

The page tests in `tests/test_web_page.py` use Playwright with intercepted
requests. Install its Chromium browser locally before running those tests.
Automatic Greenhouse applications also need the browser runtime used by
`greenhouse_form.py`; see [automatic applications](auto-apply.md). Keep tests
offline and mock `auto_apply` in web endpoint tests.

## Focused tests

Examples:

```bash
python -m unittest tests.test_matcher -v
python -m unittest tests.test_sources -v
python -m unittest tests.test_web -v
python -m unittest tests.test_document_library -v
python -m unittest tests.test_storage -v
```

Tests opening a local TCP port can fail in restricted sandboxes even when the
HTTP code is correct. Record that environmental limitation separately from
assertion failures.

## Change checklist

For every behavior change:

1. Add or update tests that demonstrate the previous and new behavior.
2. Update `config.yaml` and `.env.example` when configuration changes.
3. Update the detailed document owning the contract.
4. Update `README.md` or `PROJECT.md` if user-visible architecture changes.
5. Add an entry to `docs/documentation-changelog.md` for documentation-wide
   corrections or known verification limitations.
6. Run focused tests and the full offline suite.
7. Run a dry run only when live source traffic is appropriate.
8. Review `git diff` to ensure runtime data and secrets are not included.

## Adding a source

Follow the adapter procedure in [Sources](sources.md). Keep source-specific
parsing inside its module, return the common row shape, bound page/comment
counts, isolate company-level errors, and provide static fixtures. Never make
the offline suite depend on current public HTML or dates that will expire.

Freshness tests should derive timestamps relative to a patched clock or use an
explicit `now` input. Fixed historical fixture dates eventually age beyond
`max_posting_age_days` and make otherwise valid parser tests fail.

## Changing matching

Matching changes can alter every downstream notification. Tests should cover:

- score contribution and reason text;
- hard-exclusion precedence;
- word-boundary behavior for title terms;
- unknown/missing values;
- remote restrictions and non-remote countries;
- experience ranges and single-value formats;
- feedback bonuses and penalties;
- ordering around the configured threshold.

Use `--dry-run` to inspect real decisions before a normal run. Do not test a
scoring change by lowering the production threshold first.

## Measuring a change to forms or suggestions

Run `make bench` before and after a change to `greenhouse_form.py`,
`form_answers.py` or the question model, then `bench/compare.py` on the two
reports. It works offline and takes about 90 seconds. What it measures and when a
change may go in: [bench/README.md](../bench/README.md).

## Changing the database

The executable migration source is `job_radar/storage.py`; files under
`db/migrations/` are currently reference artifacts. Additive changes need a
legacy-schema test. Destructive or data-transforming changes require a tested
backup/restore and rollback plan. Update [Database](database.md).

## Changing the web API

Preserve bearer authentication, same-origin mutation checks, body limits,
audit events, and meaningful HTTP statuses. Add tests for unauthorized,
invalid, successful, and SQLite-error paths. Update [Web API](web-api.md)
because the API is not yet formally versioned.

## Documentation style

- Keep `README.md` task-oriented and link to details.
- Treat code defaults as authoritative and copy them carefully.
- Mark network behavior explicitly; “dry run” does not mean offline.
- Use UTC in examples unless demonstrating user-entered local dates.
- Avoid credentials, personal resume paths, or production database values.
- Validate relative links and fenced commands before committing.
