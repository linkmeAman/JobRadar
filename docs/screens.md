# Dashboard photos

All dashboard photos on this page show invented demo data.

To make them again, use `python -m tests.seed_demo <new folder>`.
With the project dependencies installed and its virtual environment active,
run these commands from the repository root:

```bash
repo_dir="$PWD"
demo_dir="$(mktemp -d)"
python -m tests.seed_demo "$demo_dir"
cp config.yaml "$demo_dir/config.yaml"
cd "$demo_dir"
PYTHONPATH="$repo_dir" \
JOB_RADAR_RESUME_PATHS=resumes/resume.pdf \
JOB_RADAR_UI_TOKEN=demo-gallery-token \
python -m job_radar.web.server --host 127.0.0.1 --port 8765
```

Open `http://127.0.0.1:8765` and enter `demo-gallery-token` when asked.
Take photos of the pages below. CV keyword extraction may download a model
on first use. Keep automatic applications off and do not choose
**Check for new jobs**, which contacts live sources.

## How it works

This image shows the full flow. It is a design made with Google Stitch,
not a screenshot of the dashboard.

![Google Stitch design showing the full flow from finding jobs to tracking applications](images/how-it-works.png)

## Find

### Inbox

Review new matches and read a selected job beside the list.
Prepare an application, save the job for later, or skip it.

![Inbox with new job matches, filters, and details of the selected job](images/inbox.png)

### All jobs

Search every stored job and filter by source, skills, or application stage.
Choose a row to open its details.

![All jobs table with search filters, match scores, and application stages](images/jobs.png)

### Add a job

Paste a job post or upload a screenshot or document to add a job yourself.
Links alone are not opened.

![Add a job page with file upload, pasted job text, and recently added jobs](images/add-a-job.png)

## Decide

### Job details

Read the overview and full description before deciding what to do.
The panel also has an Application tab for jobs you have applied to.

![Job details panel with an overview, description tab, and job actions](images/job-details.png)

### Applications: To finish

Return to jobs you saved or prepared but have not sent yet.
Open a job or continue preparing its application.

![Applications To finish tab listing saved jobs and prepared applications](images/applications-to-finish.png)

## Apply

### Application packet

Review the Resume, Introduction, and Check the requirements steps.
Confirm only what your CV supports before you approve the packet and apply.

![Application packet with resume, editable introduction, and requirement checks](images/application-packet.png)

### Applications: Auto-apply

Turn automatic Greenhouse applications on or off.
The whole flow shows how far recent jobs got and why others stopped.

![Auto-apply tab with the automatic application switch and recent job flow](images/applied-for-you.png)

### Auto-apply: Questions and answers

Fill in Questions to answer and review Answers the tool uses.
Tried, not sent lists the jobs the tool could not finish, and why.

![Auto-apply showing missing questions, saved answers, and jobs not sent](images/applied-questions.png)

### Applications: Sent for you

Every application the tool sent: the job, each step with its time, everything it
filled in, and the questions it left empty.

![Sent for you showing two sent applications with their steps](images/sent-for-you.png)

## Track

### Applications: Follow up

See applications with no contact for seven days or a follow-up date that is due.
Draft a message and record when you send it.

![Applications Follow up tab with jobs that need contact and follow-up actions](images/applications-follow-up.png)

### Applications: Waiting for a reply

See sent applications that do not need a follow-up yet.
Record a reply when it arrives.

![Applications Waiting for a reply tab listing sent applications](images/applications-waiting.png)

### Applications: Interviews

Keep track of recruiter calls, tests, interviews, and offers.
Update the stage as each application moves forward.

![Applications Interviews tab showing applications in interview stages](images/applications-interviews.png)

### Applications: Closed

Review applications that were rejected, withdrawn, or closed without an answer.
Their history stays available here.

![Applications Closed tab listing rejected applications and jobs with no answer](images/applications-closed.png)

### Applications: Results

Count applications, replies, interviews, and offers.
Compare replies by source and week.

![Applications Results tab with totals, replies by source, and weekly counts](images/applications-results.png)

## Set up

### Automations: Your rules

Manage rules that alert, save, prepare, or hide new jobs after a search.
Pause a rule or review its Recent activity.

![Automations Your rules tab with rule switches and recent activity](images/automations.png)

### Automations: New rule

Choose which jobs a rule matches and what it does with them.
A preview shows matching jobs before you turn the rule on.

![New rule form with job filters, actions, and a preview of matching jobs](images/automation-edit.png)

### Skills in demand

See which skills backend and platform jobs ask for over 7, 30, or 90 days.
Choose a skill to see its jobs.

![Skills in demand with a time filter, job totals, and skill counts by employer](images/skills.png)

### My CV: What it reads

Check the roles, languages, skills, and years of experience read from your CV.
This is the profile used to compare jobs with your experience.

![My CV What it reads tab with detected roles, languages, skills, and experience](images/my-cv.png)

### My CV: Files and keywords

Upload a CV or supporting document and choose which keywords to use for searches.
Use as my CV selects a PDF as the current CV.

![My CV Files and keywords tab with uploaded documents and keyword choices](images/my-cv-files.png)

### Sources

Check whether each source is working and when it was last checked.
See how many jobs it found and whether it needs to wait before trying again.

![Sources tab showing provider health, last checks, and jobs found](images/sources.png)

### Sources: Search runs

Review each search and its result or error.
Use this history to check what happened during a run.

![Sources Search runs tab with search history, counts, and errors](images/runs.png)

## Phone

### Inbox

Review new matches on a narrow screen.
Open a job to read its details and use the bottom bar to change pages.

### All jobs

Search stored jobs on your phone.
Open Filters to narrow the list.

### Auto-apply

Check the automatic application switch and recent job flow on your phone.
This is the same Auto-apply tab under Applications.

| Inbox | All jobs | Auto-apply |
| --- | --- | --- |
| <img src="images/phone-inbox.png" width="260" alt="Phone Inbox with new matches and bottom navigation"> | <img src="images/phone-jobs.png" width="260" alt="Phone All jobs with search, a Filters button, and job rows"> | <img src="images/phone-applied-for-you.png" width="260" alt="Phone Auto-apply with the automatic application switch and recent job flow"> |
