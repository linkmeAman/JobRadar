# Automatic applications (Greenhouse first)

Job Radar can apply without the owner present. This replaces the old policy
that the owner always presses Submit. It uses rules and saved answers, with no
AI model, and starts switched off. Manual preparation and **I applied** remain
available for jobs you send yourself.

## Set up and control

Fill the private `resumes/answers.yaml` from
[`answers.example.yaml`](answers.example.yaml), using only facts you have checked.
Keep the resume file available and configure the cover letter in those answers.
Under **Applications > Applied for you**, read the state beside the switch:
missing or invalid required details prevent switching on. Correct them, then
switch **On**. Switch **Off** there to stop further automatic submissions; this
does not recall an application already sent.

The independent application worker checks every 30 seconds. Only suitable,
eligible Greenhouse jobs within the configured priority, age, and daily limits
are candidates. Defaults are priority **50+**, at most **10 per day**, and at
most **3 days old**. See [configuration](configuration.md#auto_apply).

Greenhouse board names come from the shipped `sources/ats_boards.json`, the
top-level `ats_companies` configuration list, and saved `discovered_companies`.
An employer-domain link such as `https://careers.example.com/job?gh_jid=123`
can reach its form only when the company has exactly one Greenhouse board
across those sources. Multiple boards leave the board name unresolved.

Letters can differ by role: see `skills`, `cover_letter` and `cover_letters` in the
example file. Fixed rules pick the letter; no text is generated.

### Health check

```bash
.venv/bin/python -m job_radar.auto_apply --check
```

It prints one line per check (switch, answers, resume, Chrome, mailbox, worker, last 7
days, stuck or uncertain jobs) and exits with 1 when something needs attention. It
changes nothing, applies to nothing and prints no personal answers. It works on its
own; a person or any other tool can read the output.

## What is sent and kept

The employer receives the saved contact/profile details and exact answers
needed for its form, plus the resume and cover letter. Nothing is guessed.
The browser presses Submit only after resolving the form. It checks the
confirmation before recording an application and sends one Telegram result
message. An uncertain submission is never automatically sent again.

Unknown questions appear under **Questions to answer**, with the number of jobs
that need each answer. Save an explicit answer there for a later eligible
attempt. The current job is skipped and reported instead of waiting for you.
Saved answers use a stable hash of the normalized question label, kind, and
options, independent of the employer's field key. They live in
`resumes/saved-answers.json`, validated and written atomically with mode `0600`.
Keep both answer files private and out of Git.

Results show the job, company, reason, time, and sent answers behind a
disclosure. These contain personal data. The API uses `Cache-Control: no-store`;
the page keeps answer drafts in memory and excludes the overview from its
session storage. Audit entries record the switch or question ID, never an
answer value. SQLite `form_runs`, browser evidence under
`data/application-evidence`, and the persistent Chrome profile under
`~/Library/Application Support/JobRadar/chrome` must also be protected.

## Stops and outcomes

Missing or invalid details, unavailable attachments, unknown required answers,
blocked questions, unsupported forms, verification that cannot be completed,
or a closed job prevent completion. The worker skips and reports a job it
cannot finish; it never waits for a person. Greenhouse email verification uses
the configured code reader; a missing code is a stop.

The form result is `confirmed`, `skipped`, `unsure`, or `retry`. Only
`confirmed` creates an application. `unsure` means submission could have
happened: inspect the employer's receipt before taking any manual action.
`retry` is allowed only for a temporary cause when Submit was certainly not
pressed. The UI calls these **Sent**, **Skipped**, **Not sure**, and **Working**
(including pending work and safe retries). Turning off or reaching a limit
prevents further submissions; duplicate protection survives restarts.

For 30 days after a sent application is recorded, other copies of the same
company and opening are excluded from the Inbox, daily top three, and single-job
alerts. This comparison ignores whole company, recognized place, work-mode, and
contract fragments, but keeps every role or team qualifier, including comma
tails and extra dash or pipe parts. A skipped form run alone does not hide
another copy. Employer-facing title cleanup and automatic submission's duplicate
check are separate and unchanged.

The saved-answer path, Chrome profile, and evidence directory must be writable
by the worker (the UI also writes saved answers). The existing Docker setup
mounts `resumes/` read-only, so its default saved-answer path needs a writable
mount or a writable configured location before this flow can save answers.
The shipped systemd units and Docker setup need write access to the saved-answers
and Chrome profile paths.

## Integration contract

`auto_apply.overview(config)` returns `on`, plain-English `problems`, `runs`
(`job_id`, `title`, `company`, `status`, `reason`, `updated_at`, `sent` label/value
pairs), `questions` (`question_id`, `label`, `kind`, `options`, `jobs`), and
`answers`: every other question the forms asked, with the `value` the tool would
enter now (`null` when it is left empty). The questions come from
`questions.json` beside the sent answers, so all of them can be corrected.
`flow(config)` returns `days` and `steps`: for each step from found to sent, how
many recent jobs reached it, and the ones that `stopped` before it by reason.
It uses the same `_due` selection as the worker.
At the form step, a listing on another job site with the same company and
cleaned title as a recent Greenhouse listing says **The employer's own page is
used instead** only if that copy has full posting text, meets the minimum
priority, and is unhandled or confirmed. Jobs added by hand keep **Added by you**.
Ashby and Lever listings say **On Ashby: it checks for bots, so
apply yourself** and **On Lever: it checks for bots, so apply yourself**. The tool
fills Greenhouse forms only.
`turn(config, on)` refuses an invalid setup with `ValueError`.
`save_answer(config, question_id, value)` rejects unknown IDs and wrong values.
The worker calls `maybe_start(config)`; `due`, `run`, and `main` own selection
and execution. The web layer imports this module lazily and never submits
directly. See the [API](web-api.md#automatic-applications).

`greenhouse_form.apply` calls `before_submit` once immediately before the
click. If it raises, no click occurs and the error propagates. `resolve` may
raise `Skip(reason)` for a blocked question. `form_answers` owns validation,
blocking, matching, cover letters, stable question IDs, and saved answers.
