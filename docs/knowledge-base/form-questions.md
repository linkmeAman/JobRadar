# What application forms ask

Checked on **30 December 2026**. This date applies to the counts and code
references below. The source is a saved file of 99 public
Greenhouse forms for software jobs, collected on 29 December 2026 with
`?questions=true`. The [counting script](../../tools/form_questions.py) reads this
file offline. The file itself is not in this repo; collect your own with the
commands at the end.

This sample has one form per employer; 63 job locations mention India. It is
not a random sample or an estimate for a country or all employers. The script
counts 1,523 visible question objects, including 1,137 required ones. It excludes
126 hidden fields. A question with upload and text choices counts once.
These figures come from the saved file and the
[counting method](../../tools/form_questions.py), checked on 30 December 2026.

The groups below overlap. “Required forms” means forms with at least one
required question in that group. Groups use words in labels and section names;
they are estimates, not a review of each form. Skill questions need a known
skill name or words such as “programming”. General experience is separate.
Source: [group rules](../../tools/form_questions.py), 30 December 2026.

| Group and common content | Forms | Share | Required forms | Keys in the [answer example](../answers.example.yaml) |
|---|---:|---:|---:|---|
| Name and contact | 99 | 100.0% | 99 | `legal_first_name`, `legal_last_name`, `preferred_name`, `email`, `phone` |
| Links: profiles and websites | 82 | 82.8% | 34 | `linkedin`, `github`, `portfolio` |
| Work permission and sponsorship | 41 | 41.4% | 40 | `work_authorized_countries`, `citizenship` |
| Notice period and start date | 40 | 40.4% | 36 | `notice_period_days`, `shorten_notice`, `serving_notice_period`, `last_working_day` |
| Salary: current or expected | 46 | 46.5% | 42 | `current_ctc`, `share_current_ctc`, `expected_ctc`, `expected_usd` |
| Location, relocation and office work | 87 | 87.9% | 86 | `city`, `state`, `country`, `address_line`, `postal_code`, `accepted_cities`, `relocate`, `office_days` |
| Experience with a skill | 27 | 27.3% | 26 | `skill_years` |
| General experience | 43 | 43.4% | 41 | `total_years` for total experience; `relevant_years` for relevant experience |
| How did you hear about the job? | 28 | 28.3% | 23 | `heard_from` |
| Consent and declarations | 24 | 24.2% | 23 | `accept_privacy_notice`, `marketing` for supported consent wording only |
| Voluntary and demographic questions | 26 | 26.3% | 5 | `demographic` for a supported decline option only |
| Free text: longer answers or unclassified text | 46 | 46.5% | 40 | No general key; write an explicit answer |
| Attachments: resume or letter fields | 99 | 100.0% | 83 | `resume_path`, `cover_letter`, `cover_letters`; uploads are not checked here |
| Other: remaining questions | 50 | 50.5% | 49 | Depends on wording; examples include `current_company`, `degree`, `college`, `over_18` |

All table counts use the saved file and [script](../../tools/form_questions.py),
30 December 2026. Key mappings describe possible rules, not coverage of every
label. See [answer rules](../../job_radar/form_answers.py). With the blank example
file, rules can only use defaults such as `heard_from` and `demographic`.
They do not resolve a whole application. A “voluntary” group name
does not mean every question is optional.

The rules always stop on sensitive identity or bank account details, passwords,
and declarations requiring personal or unassisted completion (including demands
that the application, its answers, cover letter or take-home be written without
AI or only in the applicant's own words, and mixed texts that combine that with
an interview rule). Four employer-specific categories are not blocked, but are
always asked once per employer (`employer_bound`): consent to or
acknowledgement of the employer using AI in hiring, consent to recording or
transcribing an interview (with or without AI), rules about AI or outside help
in interviews only, and statements that using AI to fabricate or misrepresent is
misconduct. They never use general rules, model suggestions, or another
employer's answer. Skill and experience questions about AI, "AI Search" as a
source, and ordinary privacy notices are unaffected. These checks
protect private data and avoid making a false declaration. The 30 December study
counted six blocked question objects under the rules in use then; that historical
count predates the employer-specific handling added on 31 December. Missing
required answers, unsupported
required fields and unavailable attachments also stop completion. Unknown
optional questions may stay blank. Sources: [blocking rules](../../job_radar/form_answers.py),
[worker checks](../../job_radar/auto_apply.py) and
[form checks](../../job_radar/greenhouse_form.py), 30 December 2026.

Salary units, country and answer choices must match. Current salary needs
explicit sharing permission. This command does not infer a country from a
location string, so some work-permission answers remain unknown. It checks the
given YAML only, without saved question-specific answers. It never prints or
saves answer values. Browser widgets, later questions, verification and actual
submission were not checked. Sources: [answer rules](../../job_radar/form_answers.py)
and [command](../../tools/form_questions.py), 30 December 2026.

For the software contract, read [sources](../sources.md),
[automatic applications](../auto-apply.md), [market research](../market-research.md)
and [developer notes](../developer-notes.md). For a new study, follow the
[research method](method.md).

The answer rules also recognise these specific questions. A blank value stays
unknown. Similar wording with an extra condition may need a saved answer.

- A preferred last name, including “if different from legal last name”, uses
  `legal_last_name` for a text field.
- Employer support for immigration or work permission uses
  `work_authorized_countries`, just like visa sponsorship. A country named in
  the question takes priority over the job country. Both H1B and H-1B examples
  are supported.
- Previous employment and relatives at the employer use `past_employers` and
  `relatives_at`. The job company may end with APAC, EMEA, India, US, UK, Europe
  or Global. A company and its named group company must be the same employer.
  Two different regional companies of one group stay unknown, and so does a
  blood-relative question when any relative works there.
- Plain questions about having applied to the employer before use optional
  `applied_before_at`; knowing employees uses optional `known_people_at`.
  Both are company lists: `[]` means none, blank means unknown, never `"No"`.
  Named companies must be the job's own employer, with the same regional-group
  caution as previous employment. Time-limited applications, applications to
  this specific role, interviews, combined or negated questions, referrals and
  requests for people's names stay unknown. Known people also include companies
  in `relatives_at`, `past_employers` and `current_company`, but only when
  `known_people_at` is filled in; “No” also needs the first two filled in (`[]` for
  none). See [application history](../auto-apply.md).
- Consent to use personal data for this job application uses
  `accept_privacy_notice`, including the bare label “Privacy”. Other labels keep
  their existing wording checks; consent that bundles extra uses stays unknown.
- The combined US citizen, national, permanent resident, refugee or asylee
  question can only receive “No”: work permission must be filled, exclude the
  United States, and citizenship must be known and outside the United States.
  Otherwise it stays unknown. The specific follow-up asking for citizenship
  or permanent residency uses `citizenship` only under those same conditions,
  and only when no other country is listed in `work_authorized_countries`.
- Military or armed-forces service uses optional `military_service`. Veteran
  status still uses the voluntary `demographic` preference. Other job offers
  use optional `other_offers`. Neither is inferred from other information.
- Relocation needs `relocate` and a place the owner accepts: a city in
  `accepted_cities`, any Indian city with `relocate_anywhere_in_india`, or with
  `relocate_abroad_with_help` a foreign job whose posting offers relocation help
  or visa sponsorship. “Do you need relocation assistance?” is then “No” in
  India and “Yes” abroad. Without these optional fields it stays unknown.
- Plain remote-work questions use optional `remote_work`.
- Relevant experience in years or months uses optional `relevant_years`, the
  years in your own kind of role. Months round down: an invented 2.49 years
  becomes 29 whole months. Total experience still uses `total_years`.
- Bare current or expected salary or compensation in an India job uses
  annual INR text, such as the invented “INR 500000 per year”. Current pay still
  needs `share_current_ctc`. A select without units stays unknown. Existing
  numeric CTC answers keep their values; named currencies and periods keep
  their existing checks.
- Relevant skills for this job use up to five saved `skills` named in its title
  or description, in the same order and spelling used by the cover letter.
  No matching skills means no answer. This rule supports text fields.
- Hybrid work with a stated office-day count requires enough `office_days`
  and exactly one job city in `accepted_cities`. Without a count, at least five
  office days must be acceptable. Otherwise the answer stays unknown.
- “How did you learn about this position”, job, role or opportunity uses the
  same `heard_from` rule as “hear about”.
- Preferred-location choices can include a city followed by “, India”. A
  single-choice field needs exactly one accepted choice; “Open to All” is
  never inferred.
- Written or spoken fluency “other than English” uses `languages` without
  English. Text joins the names. A single-choice field needs one matching
  language, or one “Other” choice when none match. Multiple-choice fields
  include all matches and “Other” for unlisted languages; if that needed choice
  is missing, the answer stays unknown. Hindi and Hindustani are different.

To repeat this study, run commands from the repo root after setup. Live mode
uses the shipped Greenhouse boards in list order and takes the first matching
job per employer. Place and title patterns ignore case; `--limit` counts saved
forms. Change the country and role patterns below. `--input` reads all saved
forms offline; place, title and limit apply only to live collection. Outputs
must be new files in existing folders, checked before collection. Live requests
run one at a time, with a 10 second timeout and at least 1 second after each
response. HTTP 401, 403 and 429 stop collection and print the reason and any
`Retry-After` header; partial results are saved. Missing boards (HTTP 404) count
as "boards not found" and do not cause a nonzero exit status. Other failures do.
Source:
[command](../../tools/form_questions.py), 30 December 2026.

```bash
python -m tools.form_questions --help
python -m tools.form_questions --place 'Germany|Berlin|Munich' \
  --title 'software|backend' --limit 99 --output /tmp/germany-forms.json
python -m tools.form_questions --input /tmp/germany-forms.json
python -m tools.form_questions --input /tmp/germany-forms.json \
  --answers resumes/answers.yaml
```
