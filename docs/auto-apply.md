# Automatic applications (Greenhouse first)

Job Radar can apply without the owner present. This replaces the old policy
that the owner always presses Submit. It uses rules and saved answers and
starts switched off. Manual preparation and **I applied** remain
available for jobs you send yourself.

## Set up and control

Fill the private `resumes/answers.yaml` from
[`answers.example.yaml`](answers.example.yaml), using only facts you have checked.
Keep the resume file available and configure the cover letter in those answers.
Under **Applications > Auto-apply**, read the state beside the switch:
missing or invalid required details prevent switching on. Correct them, then
switch **On**. Switch **Off** there to stop further automatic submissions; this
does not recall an application already sent.

The independent application worker checks every 30 seconds. Only suitable,
eligible Greenhouse jobs within the configured priority, age, and application
limits are candidates. Defaults are priority **50+**, at most **10 per day**, and at
most **2 per company in 30 days**, with postings at most **3 days old** for a
first try. Once tried, a job stays eligible for
**14 days from that first try**, so you have time to answer missing questions.
See [configuration](configuration.md#auto_apply).

Greenhouse board names come from the shipped `sources/ats_boards.json`, the
top-level `ats_companies` configuration list, and saved `discovered_companies`.
An employer-domain link such as `https://careers.example.com/job?gh_jid=123`
uses the validated board name kept with the job by the Greenhouse source.
Older jobs without a valid saved board can reach their form only when the
company has exactly one Greenhouse board across those sources. No board is
guessed or probed over the network.

The company cap counts each job once across recorded applications other than
planned ones and form runs with a sent time or an uncertain submission in the
last 30 days. Company names use the normal company-name comparison. The job
being filled in does not count itself. The cap is checked before starting and
again immediately before Submit; set `auto_apply.max_per_company_30d` to `0`
to turn it off. The flow shows when a company has reached its limit.

Letters can differ by role: see `skills`, `cover_letter` and `cover_letters` in the
example file. Fixed rules pick the letter; no text is generated.

Optional `applied_before_at` and `known_people_at` list company names. Use `[]`
for none; blank or omitted means unknown, never `"No"`. They answer only plain
previous-application and known-employee questions about the job's own employer;
see the [wording limits](knowledge-base/form-questions.md). Known people also
include `relatives_at`, `past_employers` and `current_company` when
`known_people_at` is filled in. A bare **Privacy** checkbox uses
`accept_privacy_notice`.

When `applied_before_at` is filled in, Job Radar also counts companies from
recorded applications other than planned ones, and from form runs with a sent
time or an uncertain submission. Planned and still-unsent attempts do not count.
Missing history tables or a missing database add nothing; they do not fill an
unknown answer. The overview excludes a job's own history when resolving its
previous-application answer, so its first application does not count itself.

### Question suggestions

When the optional local [question matcher](../tools/question_matcher/README.md) is
installed (one command: `bash tools/question_matcher/setup.sh`), the dashboard can show
**Looks like** and a suggested answer above an unanswered question. The model
only classifies question labels; fixed rules produce the value from checked
answers, or reuse an unambiguous answer you already saved. It never receives
answers or writes them. Review the value and choose **Yes, use this** to save it
for that exact question, or enter another answer in the normal field. Work
permission answers remain specific to the job's country, or to that one job when
its country is unknown.

You can also put your own writing in optional `written_answers` in your private
`resumes/answers.yaml`, using the same `{for: [phrases], text: ...}` entries as
`cover_letters`; see the [example](answers.example.yaml). For an unanswered
`textarea`, a phrase contained in the normalized question label offers
**Your written answer**. Phrases and labels ignore case, punctuation and extra
spaces. The longest matching phrase wins. When several entries tie, they are listed
by their optional `title` (at most 60 characters) under **Your projects: pick one or
more**: each tick adds that text to the answer box, and a second click removes it
again unless you edited it. Nothing is picked for you.
These answers do not support placeholders. Replace the example with your own
writing; keep private answers out of public code, logs and screenshots.

Written answers work without the question model. Review the suggestion and click
**Yes, use this**, or edit the prefilled box and click **Save**. Editing or viewing
alone saves nothing; your edits stay in the box across dashboard redraws. A form
can use this writing only after you save it for that exact question. Blocked and
employer-bound questions receive no written suggestion.

A form may use the matcher without asking you, but only for a required question
about a plain fact (`_SENTENCES` in `question_matcher.py`): your LinkedIn profile,
work permission, sponsorship, earlier work there, relatives working there, or an
institution's name. The model must be at least 85% sure, and the whole question
must match a known sentence. A named country must be the job's own country, and
a named employer must match the job's company. Additional clauses ask you. The
value is the rule's answer from your saved facts. Every other model suggestion
waits for you; fixed rules still cover their usual plain wordings. What was filled
in is listed under **Sent for you**.

Model suggestions are hidden when waiting jobs would need different values, a
question is blocked, or the matcher is unavailable or fails. The dashboard and the
application run start the matcher; Telegram does not. Its timeout is 20 seconds,
and failures pause attempts for ten minutes.

### Health check

```bash
.venv/bin/python -m job_radar.auto_apply --check
```

It prints one line per check (switch, answers, resume, Chrome, mailbox, worker, last 7
days, stuck or uncertain jobs) and exits with 1 when something needs attention. The
optional matcher reports `Question suggestions: ready` or
`Question suggestions: not installed`; this checks files only, and either state
is fine. It changes nothing, applies to nothing and prints no personal answers.
It works on its
own; a person or any other tool can read the output.

## What is sent and kept

The employer receives the saved contact/profile details and exact answers
needed for its form, plus the resume and cover letter. Nothing is guessed.
The browser presses Submit only after resolving the form. It checks the
confirmation before recording an application and sends one Telegram result
message. An uncertain submission is never automatically sent again.

Before starting Chrome, Job Radar reads Greenhouse's public questions with a
10-second timeout. A required, non-voluntary question that is blocked or has no
answer skips the attempt through the same saved-question and Telegram result
path as the browser. This early check ignores location and education lookups, files,
hidden or unknown fields, questions with more than one visible field, and the
phone widget's country field. Optional and voluntary questions do not stop it.
Fetch errors, other HTTP statuses, redirects, or unusual JSON fall back to
Chrome. The browser still checks the actual form before Submit.

When required questions have no answer, the current attempt is skipped. Its
Telegram message starts **Answer needed: company - title** and lists every
question that still needs an answer, numbered. Labels are shortened to about
150 characters; questions with up to six options show them in brackets. It
includes the dashboard address, the last day Job Radar will wait in your
configured timezone, and the form address if you want to apply by hand. If you
do, mark the job as applied, or the form can be filled in a second time. It
does not include saved answers or other owner details. Very long messages use
Telegram's usual text limit. A blocked question keeps the usual skipped
message, because saving an answer cannot make it safe to submit.

Open the dashboard address and choose **Applications > Auto-apply**.
Under **Questions to answer**, save an explicit answer for each missing
question; the count shows how many jobs need it. Job Radar then fills in this
same form by itself while automatic applications are on and the job remains
eligible. The wait defaults to 14 days after the first attempt
(`auto_apply.answer_wait_days`), rather than the posting's three-day first-try
limit. Its questions stay on the dashboard during that window. Closed
postings, jobs already applied to, duplicate protection, and application limits
still stop submission. After the window ends, use the form address to apply
by hand.

While automatic applications are on, the worker sends at most one reminder
per day in your configured timezone when applications still need answers. It
shows how many applications wait, each job's open-question count and last day,
and the dashboard address. It comes after the first hour in `notifications.digest_hours`, and
not on a day that already had an answer-needed alert. A failed reminder is tried again; the date is saved only
after a successful send. Nothing is sent when no applications are waiting.

Greenhouse's education block has bare labels such as **Discipline** and **Start date
year**. The dashboard shows them as **Your education: ...**, and `field_of_study`,
`study_start_year` and `graduation_year` answer them. A saved value that is not a
year is not used there. "Information Technology" picks **Information Systems**
when the form's list has no entry of its own.

Saved answers use a stable hash of the normalized question label, kind, and
options, independent of the employer's field key. Work-permission questions also
include the job country (or, when the job has none, the
country named by a question that asks only about working there; the whole question
must match a known sentence). When neither gives a country, the answer is saved for
that one job, never reused for another, and shows **Only for &lt;company, title&gt;**.
Employer-specific AI and interview-recording terms
(`employer_bound`) include the normalized company name, are answered only from
an answer saved for that same employer, never use a rule or model suggestion,
and show **Only for &lt;company&gt;** on the dashboard. An unknown company means
no answer and no saving. Old saved records that are now blocked as AI
declarations, or are employer-bound without a company, are ignored on load;
sensitive-data records still fail validation. They live in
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

A text field that a person cannot see (transparent, off the page, zero size) is a
trap for bots: it stays empty. When it is required, the form gets three seconds to
show it, then the attempt ends as `retry`.

Missing or invalid details, unavailable attachments, unknown required answers,
blocked questions, unsupported forms, verification that cannot be completed,
or a closed job prevent completion. The worker skips and reports a job it
cannot finish; it never waits for a person. Greenhouse email verification uses
the configured code reader; a missing code is a stop.

The form result is `confirmed`, `skipped`, `unsure`, or `retry`. Only
`confirmed` creates an application. `unsure` means submission could have
happened: inspect the employer's receipt before taking any manual action.
`retry` is allowed only for a temporary cause when Submit was certainly not
pressed, such as a page that loads too slowly. A job gets two tries, and two new
ones after you answer its questions. The UI calls these **Sent**, **Skipped**, **Not sure**, and **Working**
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
pairs), `questions` (`question_id`, `label`, `kind`, `options`, `jobs`,
`suggestion`, `about`, plus `company` when `employer_bound`), and `answers`: every other
question the forms asked, with the `value` the tool would enter now (`null` when
it is left empty, plus `company` when `employer_bound`). The questions come from
`questions.json` beside the sent answers, so all of them can be corrected.
Each `suggestion` is `null` or `{"type": "<type name>", "value": ...}`; its
value is a valid answer for the question. `overview(config, suggestions=False)`
returns question IDs and the other overview data without matching written answers
or starting the matcher.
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
