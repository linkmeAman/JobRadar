# Repeat the research

Checked on **30 December 2026**. The date applies to all code references below.
This is a proposed workflow. Limits below are research limits, not provider
allowances. Read [sources](../sources.md), [automatic applications](../auto-apply.md),
[market research](../market-research.md), and [developer notes](../developer-notes.md)
before changing collection or submission.

For every online step, use one request at a time and wait at least 1 second
between requests to the same host. Use a slower published limit when needed.
Cache pages. Stop collection for the session on HTTP 401, 403 or 429 and record
the reason and any `Retry-After` header. Wait at least that long before any
later session. Stop on a challenge or access refusal. Do not submit applications
during research. Local steps need no network traffic.

## 1. List employers from your matched jobs

**Input:** your target country, role, and your own Job Radar database.
Use a fixed period and check the matching settings first.

No dedicated employer-export command was found. This read-only SQL example
uses the [current schema](../../job_radar/storage.py). Replace the path with
your database path; its default is set in [dedupe.py](../../job_radar/dedupe.py).
Run it locally, not against someone else's data:

```sh
sqlite3 -readonly /path/to/jobs.db "
SELECT company, COUNT(*) AS matched_jobs
FROM market_jobs
WHERE matched=1 AND country_eligible=1
  AND julianday(last_seen_at)>=julianday('now','-30 days')
  AND company IS NOT NULL AND trim(company)!=''
GROUP BY company ORDER BY matched_jobs DESC, company;"
```

**Limit:** local reads only. **Record:** period, country/role rules, employer
and count. Check spelling duplicates. **Done:** each employer has a count and
the sample's limits are written down. This ranks your sample, not market share.

## 2. Find each employer's public board

**Input:** the employer list. Follow links from each employer's official
careers page. Use [application systems](application-systems.md) to recognise
the final host. Confirm the employer identity, country, and open target roles.

**Command:** no separate board-research CLI was found. Existing discovery
and board checks are [source adapters](../sources.md#employer-boards), not
offline research commands; inspect [employer_boards.py](../../job_radar/sources/employer_boards.py)
before extending them. Use ordinary browser searches for this step.

**Limit:** the online limits above. Do not run the scheduler or a dry run as
a research loop. **Record:** official careers URL, final public board URL,
provider, source link, check date, and eligible-job count. **Done:** each
employer has a verified board or **not found** and a reason.

## 3. Check whether the form can be answered honestly

**Input:** one suitable public role per distinct form type, plus the person's
own facts. Read the employer's notices and provider terms before proceeding.
Check account requirements, required uploads, consent, work permission,
country limits, and questions that need a person to decide.

**Command:** use the step 4 helper for saved questions. It does not check live
widgets or submission, as [its report explains](../../tools/form_questions.py).
Inspect the live form manually without entering personal data or pressing
Submit. The application module's normal entry point runs applications, as
[main() shows](../../job_radar/auto_apply.py).

**Limit:** the online limits above; stop at login, challenge, or refusal.
**Record:** required fields, unsupported fields, missing facts, terms scope,
and stop reason. **Done:** mark the form suitable for further offline work,
manual only, blocked, or **not found**. Do not invent an answer to make it pass.

## 4. Collect questions

**Input:** forms that could be inspected in step 3. Use the
[question guide](form-questions.md) for the catalogue.

**Command:** for saved Greenhouse question JSON, the
[question helper](../../tools/form_questions.py) has an offline summary mode:
`python -m tools.form_questions --input /path/to/cleaned-forms.json`.
Its default answer file is the public example. Use this offline mode here;
collect live fields manually under the limits above. Record labels, field
type, required flag, choices, and conditional questions. These match the
[Question model](../../job_radar/form_answers.py).

**Limit:** the online limits above. Use fake values only on local recordings.
**Record:** public job URL, provider, country, date, exact wording, options,
and conditions that reveal more fields. Remove personal data and session
values from any saved HTML or network recording. **Done:** the chosen sample's
visible and conditional fields are catalogued, or the inaccessible parts say
**not found**. Never call a partial form complete.

## 5. Turn questions into answers and rules

**Input:** the catalogue and facts confirmed by the applicant. Keep public
question rules separate from private answer values.

**Command:** run `python -m pytest -q tests/test_form_answers.py` in the
configured development environment. The [existing tests](../../tests/test_form_answers.py)
cover the [answer rules](../../job_radar/form_answers.py). Use the
[answer example](../answers.example.yaml) and [setup instructions](../auto-apply.md#set-up-and-control)
instead of making a second format.

**Limit:** offline only. **Record:** the question, country context, fact source,
allowed answers, expiry/review date, and when to stop. Keep sensitive choices
and consent with the person. **Done:** every required question maps to a
confirmed answer, an explicit saved choice, or a stop. Check that an answer
for one country cannot silently become permission to work in another.

## 6. Test offline on recordings

**Input:** cleaned page recordings and invented answers. The current browser
test uses a [local HTML fixture](../../tests/fixtures/greenhouse_form.html) and
[intercepts requests](../../tests/test_greenhouse_form.py). A general recording
or replay CLI was **not found**. Adapt this test pattern for a new form.

```sh
python -m pytest -q tests/test_form_answers.py tests/test_greenhouse_form.py tests/test_auto_apply.py
python -m pytest -q tests/test_ats_apis.py tests/test_employer_boards.py
```

**Limit:** block all real network traffic, including uploads and Submit.
**Record:** command, revision, pass/fail/skip counts, and fixture date. Test
unknown and conditional fields, missing facts, closed jobs, 429, a challenge,
failed uploads, and uncertain submissions. **Done:** relevant tests pass,
no request reaches a real service, and skips are explained. Chrome-dependent
tests can skip when Chrome is missing; [the test checks this](../../tests/test_greenhouse_form.py).

## 7. Measure and write down

**Input:** the fixed sample, research records, and offline results.
**Command:** rerun the step 4 offline helper for question-group counts and
rule-answer estimates. It does not prove successful filling or submission,
as [its report states](../../tools/form_questions.py). No end-to-end research
report CLI was found. Count the remaining measures locally; inspect
[source status](../sources.md#adapter-status-values) and
[form outcomes](../auto-apply.md#stops-and-outcomes) separately.

**Limit:** aggregate offline. Any later live check needs explicit permission
and the online limits above. **Record:** date, country, role, period, employers,
boards attempted/found, jobs read/eligible/unique, forms inspected/answerable,
unknown questions, refusals, requests, elapsed time, and errors. Use each
metric's actual sample size. **Done:** another person can repeat the selection
and counts. State missing measurements as **not found**, not zero. Explain
whether counts are jobs, matches, forms, or confirmed applications.

## Work with coding agents

Assign one agent the research. Give a second agent only the proposed claims
and links, and ask it to open the sources independently. A person decides
what to publish and whether to authorise later live actions. Share public
files and cleaned fixtures only. Follow the repository's
[agent instructions](../../AGENTS.md) and [data rules](../../SECURITY.md).

Copy this prompt and replace the brackets:

```text
Study [country], [role], and [public employer list]. Research only.
Read docs/sources.md, docs/auto-apply.md, docs/market-research.md,
and docs/developer-notes.md first. Own only [named files or read-only scope].
Open official sources before citing. Date each claim [check date].
Separate public reads, candidate accounts, bot checks, automation terms,
and current code support. Write "not found" for unconfirmed claims.
One request at a time; wait at least 1 second per host or longer if
required. Stop on 401, 403, 429, refusal, or a challenge. Record the reason
and any Retry-After.
Do not log in, submit, send messages, or change running services.
Do not use personal data or propose challenge bypasses or job-site bots.
Return claims, direct URLs, measurements with sample sizes, and unknowns.
Checker: independently open each cited page; mark supported, narrower,
or unsupported. Check repo commands and code claims. Do not edit scope.
Person: resolve disagreements and approve any later live action.
```
