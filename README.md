# Job Radar

**Job Radar looks for jobs that fit your CV, shows you the best ones, and can
fill in and send some applications for you.** It runs on your own computer, and
nothing is sent to an employer unless you apply or switch automatic applications
on.

[![Tests](https://github.com/linkmeAman/JobRadar/actions/workflows/ci.yml/badge.svg)](https://github.com/linkmeAman/JobRadar/actions/workflows/ci.yml)
[![Licence: AGPL-3.0](https://img.shields.io/badge/licence-AGPL--3.0-blue.svg)](LICENSE)

- **Just want to use it?** Read on, then follow [Set it up](#set-it-up).
- **Want to change the code?** Go to [For developers](#for-developers).

## What it does

1. **Finds** new jobs on job sites and company career pages, many times a day.
2. **Compares** each job with your CV: skills, years of experience, and country.
   Jobs that do not fit and repeats are removed.
3. **Shows** you the rest in a page in your browser, with the day's top three
   first. Telegram sends those three to your phone in the morning, and very good
   new jobs soon after they are found.
   Switch Telegram and email job alerts separately in **Automations** or with
   `/alerts`; [set up email](docs/operations.md#email-alerts) to use it on its own.
4. **Applies**, if you switch this on. It fills in the form with answers you
   saved, your CV, and your cover letter.
5. **Keeps track** of what was sent, who replied, and when to follow up.

![The five steps: find, match, decide, apply and track](docs/images/how-it-works.png)

### What it will not do

- **It never guesses.** If a form needs an answer you have not given, it stops
  and asks you. Optional questions may stay empty.
- **It never sends the same application twice.**
- **It does not get around "are you a robot?" checks.** You apply to those jobs
  yourself.
- **It applies only on Greenhouse**, a form system that many companies use.
  LinkedIn, Indeed, and other jobs are shown to you, and you apply yourself.

## What it looks like

The people and companies in these pictures are invented.

**Inbox:** new jobs on the left, the chosen job on the right.

![Inbox with new jobs and the details of the chosen job](docs/images/inbox.png)

**Sent for you:** each application it sent, step by step, with every answer it
gave.

![Sent for you, with two applications and their steps](docs/images/sent-for-you.png)

[See all pages](docs/screens.md)

## Set it up

These steps are for a Mac, where everything works. You will copy a few
commands; no programming is needed. Allow about 30 minutes and 3 GB of space.

> **Good to know:** the searches are made for **software jobs, with India as the
> home country**. For anything else, see
> [Can I use it for another country or job?](#can-i-use-it-for-another-country-or-job)

### 1. Install two programs

- [Python 3.14](https://www.python.org/downloads/); the commands below use this
  version
- [Google Chrome](https://www.google.com/chrome/), needed for sending applications

### 2. Download Job Radar

Open the **Terminal** app (press Cmd and Space, type `Terminal`, press Enter).
Copy these lines into it and press Enter. If your Mac offers to install
"command line developer tools", accept, wait, and run them again.

```bash
cd ~
git clone https://github.com/linkmeAman/JobRadar.git
cd JobRadar
python3.14 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/pip install --no-deps -r requirements-jobspy.txt
mkdir -p resumes
cp .env.example .env
```

### 3. Add your CV

Save your CV as a PDF named `resume.pdf` in the `resumes` folder. This command
opens the folder:

```bash
open resumes
```

### 4. Connect Telegram

Telegram is a free messaging app. Job Radar uses it to send jobs to your phone.

1. In Telegram, open a chat with **@BotFather**, send `/newbot`, and follow its
   questions. It gives you a **token**, a long code that works like a password.
2. Open a chat with your new bot and send `/start`.
3. Open this address in your browser, with your token in place of `TOKEN`:
   `https://api.telegram.org/botTOKEN/getUpdates`. Find `"chat":{"id":` and copy
   the number after it. That is your **chat ID**.

Now open the settings file:

```bash
open -e .env
```

Change these three lines, then save and close the file:

```text
TELEGRAM_BOT_TOKEN=your token
TELEGRAM_CHAT_ID=your chat ID
JOB_RADAR_RESUME_PATHS=resumes/resume.pdf
```

### 5. Start it

```bash
deploy/macos/install.sh
```

Open **<http://127.0.0.1:8765>** in your browser. Only your own computer can
open this page. The first jobs appear after a few minutes. Job Radar now starts
by itself whenever you log in, and searches every 15 minutes while your Mac is
awake.

**On Linux, Windows, or Docker?** See [other ways to run it](docs/guide.md#setup).
Finding and tracking jobs works there too. Automatic applications have only been
used on a Mac.

## Use it every day

1. Open the **Inbox**, or the morning message in Telegram.
2. For each job, choose **Prepare**, **Save**, or **Skip**.
3. After you apply yourself, choose **I applied**, so that Job Radar can remind
   you to follow up.

### Let it apply for you

This is **off** until you switch it on.

1. Make your private answers file and open it:

   ```bash
   cp docs/answers.example.yaml resumes/answers.yaml
   open -e resumes/answers.yaml
   ```

2. Fill it in truthfully, because employers receive these answers. You may leave
   lines marked "optional" empty.
3. In the browser page, open **Applications > Auto-apply**. It names every line
   that is still missing. When none is, choose the **Off** button to turn it
   **On**.

Some employers email you a code to finish an application. To let Job Radar read
it, [add an app password](docs/operations.md#email-alerts) for the Gmail address
you apply with. Without it, those applications are not finished.

It sends at most 10 applications a day and 2 to the same company in 30 days, and
starts only on jobs that are at most 3 days old. If a form has a new question,
it appears under **Questions to answer**. Answer it within 14 days and Job Radar
tries that form again; it also remembers the answer for later. [More about automatic applications](docs/auto-apply.md)

## Questions

### Does it cost anything?

No. It needs no paid service. One extra way of scoring jobs uses OpenAI, which
costs money, and it is off.

### Is my information safe?

Your CV, answers, and job history stay in folders on your computer: `resumes`
and `data`, plus the `.env` file. They are never part of the public code. Your
details go to an employer only with an application. Job messages go through
Telegram, and so does your CV if you press **Prepare** there. Do not share those folders or the `.env` file.
[More about security](SECURITY.md)

### Is it allowed by the job sites?

Not always. Some sites, such as LinkedIn, forbid automatic reading in their
rules. Job Radar never logs in to them and reads slowly, but they can still
block your internet address for a while. Read the rules of the sites you use and
decide for yourself.

### Can I use it for another country or job?

Yes, with some work. Job Radar reads your roles and skills from your CV, but it
knows software jobs best. Make a file named `config.local.yaml` in the
`JobRadar` folder with your own country and searches.
[See an example](docs/configuration.md#precedence)

### How do I stop it?

To stop only the applications, switch **Auto-apply** off. To stop everything:

```bash
for name in scraper application-worker ui; do
  launchctl bootout "gui/$(id -u)/com.job-radar.$name"
  rm ~/Library/LaunchAgents/com.job-radar.$name.plist
done
```

Your data stays. Run `deploy/macos/install.sh` to start again.

### Something does not work

Run this check. It says what needs attention for automatic applications. It
opens Chrome and your mailbox for a moment, but sends nothing:

```bash
.venv/bin/python -m job_radar.auto_apply --check
```

Then see [common problems](docs/guide.md#troubleshooting), or
[report a problem](https://github.com/linkmeAman/JobRadar/issues). Do not put
your token, CV, or answers in the report.

## For developers

Python 3.14+, SQLite, and a dashboard in one HTML file served by the standard
library. There is no external database and no build step. Forms are filled in
with Playwright and Chrome by fixed rules; no language model writes answers.

```bash
.venv/bin/pip install pytest ruff mypy types-PyYAML types-requests
.venv/bin/python -m pytest -q                    # tests; no real sites are contacted
.venv/bin/ruff check job_radar tests
.venv/bin/python -m job_radar.main --dry-run     # real search; saves and sends nothing
.venv/bin/python -m job_radar.web.server         # dashboard only
```

| I want to | Read |
|---|---|
| Know every feature, command, and setting | [Full guide](docs/guide.md) and [configuration](docs/configuration.md) |
| Understand the design | [Architecture](docs/architecture.md) and [database](docs/database.md) |
| Change the code | [Developer notes](docs/developer-notes.md) and [development](docs/development.md) |
| Add or fix a job source | [Sources](docs/sources.md) |
| See how forms are answered | [Automatic applications](docs/auto-apply.md) and [form questions](docs/knowledge-base/form-questions.md) |
| Run it on a server | [Operations](docs/operations.md) |
| See everything | [Documentation index](docs/README.md) |

## Licence

Copyright (C) 2026 Aman Singh. Job Radar is free software under the
[GNU Affero General Public License, version 3](LICENSE) (AGPL-3.0-only).

In plain words (the licence text is what counts):

- You may use, study, change, and share it, also for paid work.
- If you share it, changed or not, you must also give people the source code
  under this same licence, and keep the copyright, licence, and warranty notices.
- If you change it and let other people use it over a network, you must offer
  them your changed source code.
- It comes with no warranty.

**One part is different.** The list of company job boards comes from another
project that allows only **non-commercial** use. Replace that file before any
commercial use. See [third-party notices](THIRD_PARTY_NOTICES.md).
