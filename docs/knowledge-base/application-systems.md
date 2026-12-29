# Application systems

Checked on **30 December 2026**. This date applies to every table row and code
claim below. **Not found** means the reviewed sources did not confirm a claim.
It does not mean a feature is absent or automation is allowed. These systems
are research targets, not an India market-share ranking. Such a ranking was
**not found**.

Read [sources](../sources.md) for adapter details and
[automatic applications](../auto-apply.md) for submission rules. Use the
[method](method.md) to check an employer's actual board.

## Recognise a board and read jobs

Patterns are clues. Follow the employer's official careers link and check the
final hostname. Custom employer domains can hide the provider.

| System | Link clue | Can jobs be read without login? |
|---|---|---|
| Greenhouse | `boards.greenhouse.io/<board>/jobs/<id>` in the [API example](https://developers.greenhouse.io/job-board.html); current `job-boards.greenhouse.io` and EU hosts are also recognised by [Job Radar](../../job_radar/greenhouse_form.py). | Yes. [Job Board GET requests need no authentication](https://developers.greenhouse.io/job-board.html#authentication). Application POST needs an employer API key. |
| Lever | `jobs.lever.co/<account>/<id>`; EU boards use `jobs.eu.lever.co`. | Yes. The [official Postings API guide](https://github.com/lever/postings-api) documents public published jobs and hosted boards. Application POST needs an employer API key. |
| Ashby | `jobs.ashbyhq.com/<board>/<id>`. | Yes. The [public Job Postings API](https://developers.ashbyhq.com/docs/public-job-posting-api) documents the board name and a GET request without credentials. |
| SmartRecruiters | `jobs.smartrecruiters.com/<company>/<id>-<title>` in the [official example](https://developers.smartrecruiters.com/docs/objects). | Yes. The [Posting API needs no authentication](https://developers.smartrecruiters.com/docs/authentication). |
| Workable | `apply.workable.com/<company>/`, documented in [subdomain help](https://help.workable.com/hc/en-us/articles/5270992137751-Where-can-I-find-my-account-subdomain). | Yes on Workable Job Board, under its [terms, section 2.1](https://jobs.workable.com/terms). [API help](https://help.workable.com/hc/en-us/articles/4903195036183-Troubleshooting-API-issues) also documents a public employer-jobs endpoint separately from the authenticated employer API. |
| Recruitee | `<company>.recruitee.com`, shown in [website integration help](https://support.recruitee.com/en/articles/1066286-show-your-jobs-on-your-own-website). | Public feeds are documented in the [API FAQ](https://support.recruitee.com/en/articles/8213076-faq-api). The [token announcement](https://docs.recruitee.com/reference/authentication-1) affects specific Careers Site API routes from 10 February 2027; XML feeds and the jobs widget are excluded. Do not assume every route stays open. |
| Workday | `<tenant>.wd<number>.myworkdayjobs.com`; [Workday's careers page](https://www.workday.com/en-us/company/careers/overview.html) links to its own board. | [Official training](https://doc.workday.com/workday-education/en-us/course-manuals/recruiting-for-administrators/prospects-and-candidates.html) describes external job search. An explicit universal no-login rule or public jobs API for independent readers was **not found**. |
| Zoho Recruit | `<company>.zohorecruit.com` or an employer domain, documented in [domain setup](https://help.zoho.com/portal/en/kb/recruit/self-service-portal/setting-up-domain/articles/setting-up-your-domain). | Published job lists are documented in [legacy career-site help](https://help.zoho.com/portal/en/kb/recruit/talent-sourcing/career-site-old/create-career-site/articles/create-a-new-career-site). A current universal no-login guarantee was **not found**. |
| Keka | Exact hosted-link pattern **not found** in readable official text. Start from the employer's link; [career-site help](https://help.keka.com/hc/en-us/articles/39946611528081-Managing-your-Career-site) describes public pages and embeds. | Public-facing career pages are documented in that guide. An explicit no-login guarantee or public jobs API was **not found**. |
| Darwinbox | Exact official hosted-link pattern **not found**. The [recruitment page](https://www.darwinbox.com/en-us/products/recruitment) describes career portals. | No-login access **not found**. The [candidate-login announcement](https://darwinbox.com/blog/introducing-candidate-login) describes a signed-in journey. |
| Freshteam | `<company>.freshteam.com/jobs/<id>/<title>` in the [official FAQ](https://support.freshteam.com/support/solutions/articles/19000107569-indeed-frequently-asked-questions). | [Career-site help](https://support.freshteam.com/support/solutions/articles/19000012342-setting-up-your-career-site) describes published jobs for applicants. An explicit current no-login guarantee was **not found**. |
| Oracle Recruiting | `*.oraclecloud.com/hcmUI/CandidateExperience/<language>/sites/<site>/job/<id>/` in the [URL guide](https://docs.oracle.com/en/cloud/saas/talent-management/faimh/candidate-source-tracking.html). Employer domains also occur. [Oracle India](https://www.oracle.com/in/careers/opportunities/be-vigilant/) directs applicants to Oracle Recruiting. | Explicit no-login reading documentation **not found**. The [data sheet](https://www.oracle.com/a/ocom/docs/applications/hcm/oracle-recruiting-cloud-ds.pdf) describes job discovery and account-free applications. This row covers Oracle Recruiting, not every Taleo product. |
| Teamtailor | A hosted example is `career.teamtailor.com`; the [RSS guide](https://support.teamtailor.com/en/articles/11171756-rss-feed-how-to-guide) adds `.rss` to the jobs page. | Yes for the documented public RSS feed. Included as another possible feed, not as a confirmed India market leader. |

## Accounts, bot checks, and terms

Public reading does not establish permission to automate applications.
Customer terms govern the employer's service use. Candidate terms and the
employer's own notices may have a different scope. Read the linked text for
the exact activity you plan.

| System | Can an applicant apply without an account? | Bot checks on forms | What the reviewed terms say about automation |
|---|---|---|---|
| Greenhouse | An official rule covering every hosted form was **not found**. [Job Radar's current form flow](../../job_radar/greenhouse_form.py) does not create or sign in to a candidate account. | Yes: [invisible reCAPTCHA and possible email verification](https://support.greenhouse.io/hc/en-us/articles/115005448066-Invisible-reCAPTCHA). | [MyGreenhouse terms, section 3](https://my.greenhouse.io/users/agreement), prohibit automated access to My Greenhouse, the optional applicant account. Job Radar does not use it; do not sign in to it in the tool's Chrome profile. The [customer MSA, section 4(c)](https://www.greenhouse.com/master-subscription-agreement), restricts interference and bypassing protection. Permission for an independent applicant's hosted-form automation was **not found**. |
| Lever | The [documented custom form API](https://github.com/lever/postings-api#apply-to-a-job-posting) uses candidate details and an employer key. An official universal account rule for hosted forms was **not found**. | **Measured:** every Lever page opened in our sample had invisible hCaptcha; the sample size was not recorded. The [API guide](https://github.com/lever/postings-api) recommends spam controls for custom forms. | The same guide says published jobs may be scraped by third parties. This is about job data. [Customer terms](https://www.lever.co/legal/terms-of-service) do not establish permission for applicant bots. Such permission was **not found**. |
| Ashby | Official universal account rule **not found**. | [Application spam protection](https://docs.ashbyhq.com/job-board-application-spam-protection) is configurable. The employer can turn it off with No Protection. | [Customer terms, section 5.1](https://www.ashbyhq.com/resources/terms), prohibit disabling security and disrupting service. Independent applicant automation permission **not found**. |
| SmartRecruiters | The [documented candidate journey](https://learning.sap.com/courses/smartrecruiters-for-sap-successfactors-academy/exploring-the-candidate-experience_fdf1f35a-7ebc-458c-9194-0a1823a8ea98) gives portal access after application without profile creation, using an emailed code. Do not assume every employer uses that flow. | [DataDome's customer case study](https://datadome.co/customers-stories/smartrecruiters-crushes-spam-job-applications-without-disrupting-real-users/) confirms bot protection on application flows. It does not say every applicant sees a challenge. | [Candidate terms](https://cdn.smartrecruiters.com/legal/terms-of-use/) prohibit overloading servers and automatic access to other users' content or data. Blanket applicant automation permission **not found**. |
| Workable | Yes on Workable Job Board, explicitly in [its terms, section 2.1](https://jobs.workable.com/terms). A rule for every employer-hosted flow was **not found**. | Yes: [rate limits, bot management, and CAPTCHA for suspicious traffic](https://help.workable.com/hc/en-us/articles/35293126257815-Managing-AI-assisted-and-automated-job-applications). | General applicant automation permission or prohibition **not found** in the reviewed [candidate terms](https://jobs.workable.com/terms). The bot-management guide is not permission. |
| Recruitee | Official universal account rule **not found**. | [Invisible CAPTCHA](https://support.recruitee.com/en/articles/6929909-add-captcha-to-your-careers-site-forms) is on by default; configuration can vary. | Applicant automation permission **not found** in the reviewed [terms](https://recruitee.com/terms). The [API token change](https://docs.recruitee.com/reference/authentication-1) is an access rule, not blanket permission. |
| Workday | Employer-configurable. [Training docs](https://doc.workday.com/workday-education/en-us/course-manuals/recruiting-for-administrators/prospects-and-candidates.html) describe a mandatory-account setting; [career-site docs](https://doc.workday.com/workday-education/en-us/course-manuals/recruiting-for-administrators/career-sites.html) also describe account creation after submission. | Applicant-form policy **not found**. | Recruiting-board automation terms **not found**. The [End User Agreement](https://www.workday.com/en-us/legal/end-user-agreement.html) defines its Website as `scoutrfp.com`; it cannot establish a rule for all Workday recruiting boards. |
| Zoho Recruit | Configurable in [legacy career-site docs](https://help.zoho.com/portal/en/kb/recruit/talent-sourcing/career-site-old/create-career-site/articles/create-a-new-career-site). Turning login on requires registration. Current universal rule **not found**. | Optional CAPTCHA in [legacy form docs](https://help.zoho.com/portal/en/kb/recruit/talent-sourcing/career-site-old/create-candidate/articles/create-a-new-candidate). Current default **not found**. | [General terms](https://www.zoho.com/terms.html) prohibit unauthorised access, overload, and interference. Explicit applicant automation permission **not found**. |
| Keka | **Not found**. | Applicant-form checks **not found**. | [Terms, section 2.3](https://www.keka.com/terms-of-services), restrict unauthorised access, collection, and interference for subscribers and authorised users. Applicant automation permission **not found**. |
| Darwinbox | A [candidate-login flow](https://darwinbox.com/blog/introducing-candidate-login) exists. Whether every application requires it was **not found**. | **Not found**. | **Not found**: the [India terms page](https://darwinbox.com/legal-terms-and-conditions-v2/in) did not expose readable terms during this check. |
| Freshteam | Current explicit rule **not found**. | **Not found**. | [Freshworks terms, section 2](https://www.freshworks.com/terms/), restrict bypassing access controls. Applicant automation permission **not found**. |
| Oracle Recruiting | Yes in the [documented flow, page 1](https://www.oracle.com/a/ocom/docs/applications/hcm/oracle-recruiting-cloud-ds.pdf): start with email or phone, without creating an account. | Employers can [enable hCAPTCHA for applications](https://docs.oracle.com/en/cloud/saas/talent-management/faimh/enable-hcaptcha.html). | [Oracle website terms, sections 1 and 7](https://www.oracle.com/legal/terms/), require written permission for automated access; specific-area terms can override them. Terms covering every employer's board were **not found**. |
| Teamtailor | [Connect registration is offered after applying](https://support.teamtailor.com/en/articles/1228328-this-is-connect). A universal account rule was **not found**. | [Employer spam rules](https://support.teamtailor.com/en/articles/11785160-spam-filter-rules) can flag or discard applications. CAPTCHA policy **not found**. | [Customer terms, section 3](https://www.teamtailor.com/en/terms-and-conditions/), restrict working around technical limits. Applicant automation permission **not found**. |

## What Job Radar supports today

These are code findings, not promises made by the providers.

| System | Current support and source |
|---|---|
| Greenhouse | Reads public jobs through [ats_apis.py](../../job_radar/sources/ats_apis.py). [auto_apply.py](../../job_radar/auto_apply.py) selects eligible jobs; [greenhouse_form.py](../../job_radar/greenhouse_form.py) fills supported forms and checks confirmation. See [setup and stops](../auto-apply.md). |
| Lever, Ashby | Reads public jobs through the same [ATS adapter](../../job_radar/sources/ats_apis.py). [The application selector](../../job_radar/auto_apply.py) directs the applicant to apply manually. No submission adapter. |
| SmartRecruiters | Reads public jobs through the [ATS adapter](../../job_radar/sources/ats_apis.py). No form submission support in [auto_apply.py](../../job_radar/auto_apply.py). |
| Workable | Reads public search-page jobs through [feeds.py](../../job_radar/sources/feeds.py). The [application selector](../../job_radar/auto_apply.py) shows **apply yourself**; no submission adapter. See the [reading routes](#workable-reading-routes). |
| Workday | No board or form adapter in the [source registry](../../job_radar/sources/runner.py) or [application module](../../job_radar/auto_apply.py). [Mail alerts](../../job_radar/sources/mail_alerts.py) recognise its application senders; this is mail tracking, not job collection. |
| Recruitee, Zoho Recruit, Keka, Darwinbox, Freshteam, Oracle Recruiting, Teamtailor | No dedicated board or form adapters in the [source registry](../../job_radar/sources/runner.py), [ATS fetchers](../../job_radar/sources/ats_apis.py), or [application module](../../job_radar/auto_apply.py). |

## Measured sample

**Measured** on 29 and 30 December 2026 from one person's matched jobs in India. These are discovery counts
and India technical-job counts, not matched-job or application counts. The
provider samples differ; do not combine them or infer national market share.

| Provider sample | Boards found | Boards with India technical jobs | India technical jobs |
|---|---:|---:|---:|
| Greenhouse discovery sample | 12 | 3 | 7 |
| Ashby discovery sample | 380 | 45 | 220 |
| Lever discovery sample | 95 | 12 | 58 |
| Greenhouse, separate first 984 employers | 68 | 11 | 34 |

**Measured** Ashby settings, one application page per employer: `job_apply_low` 42,
`job_apply_medium` 6, `job_apply_none` 7, unknown 44, and timeout 1.
These are recorded setting names, not proof that any form can be automated.
The sample does not measure successful applications.

## Workable reading routes

**Measured on 30 December 2026** from one connection. The three routes were:

| Route | What was measured | Current use |
|---|---|---|
| `https://jobs.workable.com/search/india/backend-engineer-jobs` and other role paths | HTTP 200, about 150 KB of HTML per page. Eighteen pages, three seconds apart, had no refusals. | Used for job reading, with two seconds between configured pages. |
| `https://apply.workable.com/api/v1/widget/accounts/<slug>` | HTTP 429 after about 9 to 28 requests. | Not used because the measured request limit was too low for board collection. |
| `https://www.workable.com/boards/workable.xml` | Over 730 MB, mostly oldest jobs first. At one request an hour, the server cut off the response after about 61 seconds, seen twice; the newest two weeks never arrived. | Not used because the feed did not deliver recent jobs. |

The search HTML contains `window.jobBoard`, with a JSON jobs array inside an
outer JavaScript object that is not JSON. Each page has at most 20 jobs, sorted
by relevance, not date. The adapter reads only that array and filters job ages
locally. The measured robots rules were `Allow: /search/*` and
`Disallow: /search*?*`: the adapter never adds a query string and never follows
`nextPageToken`.

The sample found 181 India jobs. Of these, 44 matched the configured rules and
40 of those matches were absent from the database; 16 of the 40 had been posted
in the last 30 days. These counts describe this sample, not national coverage,
future yield, or successful applications. Workable jobs remain **apply
yourself**.

## What to support next

For existing systems, verify more Ashby boards before writing another form
filler: the measured sample has 220 India technical jobs on 45 boards, and
[the reader already exists](../../job_radar/sources/ats_apis.py). Keep applications
manual while permission and form support remain unresolved. Recruitee XML and
[Teamtailor RSS](https://support.teamtailor.com/en/articles/11171756-rss-feed-how-to-guide)
are other reading candidates. Recheck Recruitee's dated access change first.
Do not prioritise Freshteam: its vendor has
[announced a sunset](https://support.freshteam.com/support/solutions/articles/19000162935-freshteam-sunset-support-faqs).
That announcement is not proof that every remaining board is closed.
