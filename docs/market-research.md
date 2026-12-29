# Market research and next automation steps

Researched on 27 December 2026 with two independent web-research passes. Figures
marked ✔ were checked again on the source page. Everything else is the word of
the linked page.

## What decides whether you get an interview

| Finding | Figure | Caution |
|---|---|---|
| Referrals beat cold applications ✔ | 40% of referred candidates reach an interview, 3% of inbound ones ([Ashby, 38M applications](https://www.ashbyhq.com/talent-trends-report/reports/referrals)) | Correlation; employers trust referred people more |
| Employer sites beat job boards ✔ | 6.42% against 3.82% ([Huntr, Q2 2026](https://huntr.co/research/job-search-trends-q2-2026)) | Self-reported, mostly North America |
| Tailored resumes go with more interviews ✔ | 5.71% against 3.09% (same report) | "Tailored" means rewritten with Huntr's own tool, and the gap "narrows sharply" for the same person |
| Heavy applicants get fewer interviews per application ✔ | 2.86% above 100 applications, 8.12% for 11–20 (same report) | Not proof that applying less gives more interviews; people who succeed early stop |
| Early applications do better | About 3 times the invitations within 7 days ([SwiftHunts](https://swifthunts.com/blog/apply-in-the-first-week-what-nearly-19000-job-applications-say-about-timing)) | A vendor's own data |

No independent study shows that mass auto-applying beats targeted applying, and
we found no reliable figures for backend engineers in India. Record every
application in the dashboard, so your own results can answer this.

## Tools other people use

| Tool | What it does | Cost | Verdict here |
|---|---|---|---|
| [career-ops](https://github.com/career-ops-hq/career-ops) | Scores, tailors, tracks, drafts; stops before Submit | Free, MIT | Similar to Job Radar's manual preparation flow; Job Radar also supports [automatic Greenhouse applications](auto-apply.md) |
| [AIHawk](https://github.com/feder-cr/Jobs_Applier_AI_Agent) | Fills and submits employer forms | Free, MIT | Applying does not work on macOS |
| [ApplyPilot](https://github.com/Pickle-Pixel/ApplyPilot) | Fully automatic applying | Free, AGPL | Its maker reported 7 interviews from 1,000 applications |
| [Auto_job_applier_linkedIn](https://github.com/GodsScion/Auto_job_applier_linkedIn) | LinkedIn Easy Apply bot | Free, MIT | Avoid: account risk |
| [Simplify](https://simplify.jobs) | Browser extension that fills forms; you submit | Free autofill | **Use it beside Job Radar** |
| [Huntr](https://huntr.co), [Teal](https://www.tealhq.com) | Tracker and autofill | Free tiers | Job Radar already tracks |
| [The Anti Job Board](https://www.theantijobboard.com/pricing) | Startup roles, a named hiring lead with work email, drafted mail | $33.99 a month | Job Radar drafts a message and links to a people search, but does not find the person or their email |

LinkedIn forbids unauthorized tools that "scrape, modify the appearance of, or
automate activity" and may restrict the account ✔
([rule](https://www.linkedin.com/help/linkedin/answer/a1341543)). AIHawk's maker
reported a one-year ban. So Job Radar never logs in to LinkedIn or Naukri and
never sends a connection request, message, or application there by itself.

## Crawlers

**Decision: keep plain HTTP.** The blocks we see are rate limits and CAPTCHAs. None
of the tools below is shown to solve those, and all of them cost more memory.

| Tool | Free allowance | Fit |
|---|---|---|
| Firecrawl cloud | 1,000 credits a month | One page per 15-minute run needs 2,880 a month |
| Firecrawl self-hosted | Unlimited, AGPL | Its containers allow 8 GB and 4 GB; this Mac has 8 GB |
| Firecrawl Local (November 2026) ✔ | Unlimited locally | Light, but sends blocked pages to its cloud unless `FIRECRAWL_CLOUD=off`; first choice if a site ever needs a crawler |
| Crawl4AI | Unlimited, Apache 2.0 | Asks for 4 GB in Docker |
| Scrapling, Camoufox | Unlimited | Built to get past bot checks; not wanted here |
| Playwright | Unlimited | Used for offline web UI tests; automatic Greenhouse applications also use a browser |
| Jina Reader | 20 pages a minute without a key | Fallback for reading one page |
| Apify | $5 credit a month | Pays someone else to scrape LinkedIn; same terms problem |

LinkedIn detail pages (429) get fewer, better-chosen requests. Naukri and
Instahyre are best covered by their own job-alert emails.

## Next steps, in order

An independent review agreed on the main point: about 60 matches arrived in the first day
and no application was recorded in Job Radar. The owner's mailbox later showed
that applications were being made on Cutshort and Indeed, with replies waiting.
Answering and recording those comes before more matches.

| # | Step | State |
|---|---|---|
| 1 | Send only jobs you can take, and stop missing good ones ([evidence](#what-the-mail-check-found)) | Built 27 December 2026 |
| 2 | Short mails, a message to the hiring team, people-search link, fast Telegram buttons, follow-up text | Built 27 December 2026 |
| 3 | A short path from alert to "I applied", with unfinished applications kept in view | Built 27 December 2026 |
| 4 | Apply to three suitable jobs and record them | **Owner**, now; do not wait for later steps |
| 5 | Tailored resume per job | Built; **owner** marks the true bullets in `resumes/facts.yaml` |
| 6 | Read job-alert mails, Naukri invites, and recruiter replies | On since 27 December 2026. **Owner**: recreate the LinkedIn alert, whose mails stopped on 10 December, and add Instahyre |
| 7 | Record applications made elsewhere (Cutshort, Indeed) from their mails, and update their status | Next; replies are announced on Telegram but not yet linked to an application |
| 8 | Form filling on Ashby and Lever | Use Simplify's free extension beside Job Radar; the owner reviews the form and presses Submit |
| 9 | More boards: Workable, Recruitee XML, Teamtailor RSS; Workday only as a trial, because its route is undocumented | After a week of data. Keep a source only if it brings at least 3 matches a week that no other source has |

Not planned: automatic connection requests or messages, Naukri bots, CAPTCHA
solving, proxies, and sending cold mail without review.

## What the mail check found

Checked on 27 December 2026 against the 60 jobs sent in the first day and 2,806
stored jobs.

| Problem | Evidence | Fix |
|---|---|---|
| US-only jobs sent as instant alerts | JobSpy drops LinkedIn locations without a comma, such as "United States" | `scraper._linkedin_location` keeps them; a remote LinkedIn job counts only where it is posted |
| Searches spent on jobs you cannot take | LinkedIn searches without a location: 712 jobs seen, 1 in India. "India" and remote: 20 of 20 in India | One India-remote search per role |
| Good jobs missed | "Golang Engineer", "Python Developer", and "Back End Developer" had no role score | Added; with the range rule below, 35 stored jobs now match and 27 no longer do |
| Suitable experience rejected | "3–6 years" was judged as 6 | The lower number counts when it is at most `years_of_experience` |
| Off-target roles | Technical Trainer, Game Developer, test and security roles matched on skills alone | A title needs a target role; `other_stack_title_terms` |
| One employer, four alerts in an hour | A reposting account on LinkedIn | At most 2 instant alerts a day per company |
| Unreadable cards | A location listing more than 200 countries | "India + N more places" |
| Button taps could block each other | Telegram refuses late answers, and the failed tap was retried forever | The worker reads taps every 30 seconds and falls back to a message |
| A job seeker listed as a job | A profile posted in the Hacker News hiring thread | Skipped |
