"""Deterministic Greenhouse applications with a durable, at-most-once send gate."""

from __future__ import annotations

import faulthandler
import hashlib
import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import threading
from collections import Counter
from contextlib import closing
from dataclasses import asdict, replace
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from time import monotonic, sleep
from types import MappingProxyType
from zoneinfo import ZoneInfo

from . import (
    application_packets,
    application_tracker,
    dedupe,
    document_library,
    market,
    matcher,
    notifier,
    resume_profile,
    run_lock,
    scrape_state,
    storage,
)

_SWITCH = "auto_apply_on"
_ANSWER_REMINDER_DATE = "auto_apply_answer_reminder_date"
_RETRIES_EXHAUSTED = "could not be completed twice"
_DATABASE_BUSY = 75
_JOB_SECONDS = 15 * 60
_child: subprocess.Popen | None = None
_paused_until: datetime | None = None
_starting = threading.Lock()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _connect(*, read_only=False):
    connection = storage.connect(dedupe.DATABASE_PATH, read_only=read_only)
    # The send gate must survive a power failure, too.
    if not read_only:
        connection.execute("PRAGMA synchronous = FULL")
    return connection


def _retry_write(action):
    deadline = monotonic() + 120
    while True:
        try:
            return action()
        except sqlite3.OperationalError:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise
            sleep(min(1, remaining))


def _read_runs(sql, parameters=()):
    if not dedupe.DATABASE_PATH.exists():
        return []
    with closing(_connect(read_only=True)) as connection:
        connection.row_factory = sqlite3.Row
        if not connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='form_runs'"
        ).fetchone():
            return []
        return connection.execute(sql, parameters).fetchall()


def _on() -> bool:
    if not dedupe.DATABASE_PATH.exists():
        return False
    with closing(_connect(read_only=True)) as connection:
        row = connection.execute(
            "SELECT value FROM runtime_state WHERE key=?", (_SWITCH,)
        ).fetchone()
    return bool(row and row[0] not in {"", "0"})


def _wait_days(config):
    """Days a tried job may still be sent; never less than for a new one."""
    settings = config.get("auto_apply", {})
    return max(settings.get("answer_wait_days", 14), settings.get("max_age_days", 3))


def _path(config, key: str, default: str) -> Path:
    return Path(config.get("auto_apply", {}).get(key, default)).expanduser()


def _load_answers(config):
    from . import form_answers

    return form_answers.load(
        _path(config, "answers_path", "resumes/answers.yaml"),
        _path(config, "saved_answers_path", "resumes/saved-answers.json"),
    )


def _answers(config):
    return _with_history(_load_answers(config))


def _with_history(answers, exclude_job=None):
    """Add the companies already applied to, except through `exclude_job`."""
    names = answers.values.get("applied_before_at")
    if not isinstance(names, (list, tuple)) or not dedupe.DATABASE_PATH.exists():
        return answers
    with closing(_connect(read_only=True)) as connection:
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        if not {"applications", "form_runs", "market_jobs", "seen_jobs"} <= tables:
            return answers
        rows = connection.execute(
            """WITH prior AS (
                 SELECT job_id FROM applications WHERE status!='planned'
                 UNION SELECT job_id FROM form_runs
                   WHERE sent_at IS NOT NULL OR status='unsure'
               )
               SELECT COALESCE(NULLIF(trim(m.company),''),s.company) FROM prior p
               LEFT JOIN market_jobs m USING(job_id)
               LEFT JOIN seen_jobs s USING(job_id)
               WHERE (? IS NULL OR p.job_id!=?)""",
            (exclude_job, exclude_job),
        ).fetchall()
    return replace(
        answers,
        values=MappingProxyType({
            **answers.values,
            "applied_before_at": tuple(names) + tuple(
                company for (company,) in rows
                if isinstance(company, str) and company.strip()
            ),
        }),
    )


def _problems(config) -> list[str]:
    from . import form_answers

    try:
        return form_answers.problems(_load_answers(config))
    except form_answers.AnswersError as exc:
        return [str(exc)]


def turn(config, on: bool) -> None:
    if not isinstance(on, bool):
        raise ValueError("on must be true or false")
    if on and (problems := _problems(config)):
        raise ValueError("; ".join(problems))
    with closing(_connect()) as connection, connection:
        connection.execute(
            "INSERT INTO runtime_state(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (_SWITCH, _now().isoformat() if on else ""),
        )


def _questions(raw: str):
    from .form_answers import Question

    return tuple(
        Question(**(item | {"options": tuple(item.get("options", ()))}))
        for item in json.loads(raw)
    )


def _resolve(question, answers, job):
    from . import form_answers, greenhouse_form, question_matcher

    if reason := form_answers.blocked(question):
        raise greenhouse_form.Skip(reason)
    found = form_answers.answer(question, answers, job)
    if found is None and question.required:
        found = question_matcher.certain(question, answers, job)
    return found


def _answer_job(row) -> dict:
    from . import form_answers

    job = dict(row)
    for key in ("company", "title", "country", "city", "site"):
        job[key] = str(job.get(key) or "")
    if (
        not job["country"]
        and job["site"] == "ats:greenhouse"
        and not re.search(r"\bOR\b|,\s*(?i:or)\b", job["city"])
        and matcher._country_matches(job["city"], ["india"])
    ):
        places = (
            *(place for place in matcher._COUNTRY_ALIASES["india"] if place != "ind"),
            *(
                form_answers.INDIAN_STATES + "|new delhi|"
                "remote|hybrid|on-site|onsite|on site|and|or"
            ).split("|"),
        )
        remaining = re.sub(
            r"(?<!\w)(?:" + "|".join(map(re.escape, places)) + r")(?!\w)",
            "",
            # "IN - Pune" leads with India's code; "..., IN" can be Indiana.
            re.sub(r"^\s*IN\s*-\s*", "", job["city"]),
            flags=re.I,
        )
        if not re.search(r"\w", remaining):
            job["country"] = "India"
    return job


def _work_country(question, job) -> str:
    """The job's country; a question's wording can supply an unknown one."""
    from . import form_answers

    return form_answers._country(
        job["country"] or form_answers._named_country(question.label) or ""
    ) or ""


def _question_id(question, job) -> str:
    from . import form_answers

    return form_answers.question_id(
        question, _work_country(question, job), job["company"], job_id=job["job_id"]
    )


def _only_for(question, job) -> str:
    """Whom an answer is limited to, or nothing when other jobs reuse it."""
    from . import form_answers

    if form_answers.employer_bound(question):
        return job["company"]
    if form_answers._country_bound(question) and not _work_country(question, job):
        return ", ".join(filter(None, (job["company"], job["title"])))
    return ""


def _evidence_path(config, job_id: str) -> Path:
    root = _path(config, "evidence_path", "data/application-evidence")
    return root / hashlib.sha256(job_id.encode()).hexdigest() / "sent.json"


def _write_private(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".answers-")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _write_evidence(config, job_id: str, sent) -> None:
    _write_private(
        _evidence_path(config, job_id),
        [{"label": label, "value": value} for label, value in sent],
    )


def _asked_path(config, job_id: str) -> Path:
    return _evidence_path(config, job_id).with_name("questions.json")


def _asked(config, job_id: str):
    """Every question the job's form asked, also the answered and optional ones."""
    try:
        return _questions(_asked_path(config, job_id).read_text())
    except OSError, ValueError, TypeError:
        return ()


def overview(config, *, suggestions=True) -> dict:
    from . import form_answers, question_matcher

    problems = _problems(config)
    answers = None if problems else _load_answers(config)
    runs, questions, register, contexts = [], {}, {}, {}
    current = _now()
    cutoff = current - timedelta(days=_wait_days(config))
    rows = _read_runs(
        "SELECT f.*,m.title,m.company,m.country,m.city,m.site,m.description,m.job_url,"
        "julianday(f.created_at) BETWEEN julianday(?) "
        "AND julianday(?) AS in_age "
        "FROM form_runs f LEFT JOIN market_jobs m USING(job_id) "
        "ORDER BY f.updated_at DESC,f.job_id",
        (cutoff.isoformat(), current.isoformat()),
    )
    for row in rows:
        job = _answer_job(row)
        job_answers = answers and _with_history(answers, row["job_id"])
        sent = []
        try:
            sent = json.loads(_evidence_path(config, row["job_id"]).read_text())
        except OSError, ValueError:
            pass
        asked = _asked(config, row["job_id"])
        filled = {item["label"]: item["value"] for item in sent}
        runs.append(
            {
                key: row[key]
                for key in (
                    "job_id",
                    "title",
                    "company",
                    "job_url",
                    "status",
                    "reason",
                    "created_at",
                    "sent_at",
                    "updated_at",
                )
            }
            | {
                "sent": sent,
                "left_empty": [q.label for q in asked if q.label not in filled],
            }
        )
        for question in asked if answers else ():
            identity = _question_id(question, job)
            if identity in register or form_answers.blocked(question):
                continue
            found = form_answers.answer(question, job_answers, job)
            item = {
                "question_id": identity,
                "label": question.label,
                "kind": question.kind,
                "options": list(question.options),
                "value": found.value if found else filled.get(question.label),
                "about": form_answers.about(question),
            }
            if only_for := _only_for(question, job):
                item["company"] = only_for
            register[identity] = item
        if row["status"] != "skipped" or row["sent_at"] or not row["in_age"]:
            continue
        counted = set()
        for question in _questions(row["questions"]):
            if form_answers.blocked(question):
                continue
            if job_answers is not None and form_answers.answer(
                question, job_answers, job
            ):
                continue
            identity = _question_id(question, job)
            if identity in counted:
                continue
            counted.add(identity)
            item = questions.setdefault(
                identity,
                {
                    "question_id": identity,
                    "label": question.label,
                    "kind": question.kind,
                    "options": list(question.options),
                    "jobs": 0,
                    "suggestion": None,
                    "about": form_answers.about(question),
                },
            )
            if only_for := _only_for(question, job):
                item["company"] = only_for
            item["jobs"] += 1
            if (
                suggestions
                and job_answers is not None
                and not form_answers.employer_bound(question)
            ):
                if question.kind == "textarea" and job_answers.values.get(
                    "written_answers"
                ):
                    label = form_answers._normalise(question.label)
                    matches = []
                    for entry in job_answers.values["written_answers"]:
                        length = max(
                            (len(phrase) for raw in entry["for"]
                             if (phrase := form_answers._normalise(raw)) in label),
                            default=0,
                        )
                        if length:
                            matches.append((length, entry))
                    if matches:
                        longest = max(length for length, _ in matches)
                        best: dict[str, str] = {}
                        for length, entry in matches:
                            if length == longest:
                                best.setdefault(
                                    entry["text"].strip(),
                                    entry.get("title") or entry["for"][0],
                                )
                        item["suggestion"] = {
                            "type": "Your written answer", "value": next(iter(best)),
                        } if len(best) == 1 else {
                            "type": "Your written answers",
                            "choices": [
                                {"title": title, "text": text}
                                for text, title in best.items()
                            ],
                        }
                        continue
                contexts.setdefault(identity, []).append((question, job_answers, job))
    if contexts:
        types = question_matcher.kinds([
            *(question.label for waiting in contexts.values()
              for question, _, _ in waiting),
            *(record["label"] for record in answers.saved.values()),
        ])
        for identity, waiting in contexts.items():
            proposed = [
                question_matcher.suggest(question, types, job_answers, job, answers.saved)
                for question, job_answers, job in waiting
            ]
            first = proposed[0]
            if (
                first is not None
                and all(
                    item is not None and item["value"] == first["value"]
                    for item in proposed[1:]
                )
                and not any(
                    types.get(question.label, ())[:1]
                    in {("work_permission",), ("needs_sponsorship",)}
                    and form_answers.question_id(question, "India")
                    == form_answers.question_id(question, "Canada")
                    for question, _, _ in waiting
                )
            ):
                questions[identity]["suggestion"] = first
    return {
        "on": _on(),
        "problems": problems,
        "runs": runs,
        "questions": list(questions.values()),
        "answers": [
            item for identity, item in register.items() if identity not in questions
        ],
    }


# The steps a job passes on its way to an application, in order.
_STEPS = (
    ("found", "New jobs found", ""),
    ("fit", "Fit your profile", "Title, seniority, skills and country are compared with your CV and settings."),
    ("good", "Good enough to apply", "Needs the full posting text and the lowest priority in your settings."),
    ("form", "On a form the tool can fill", "The tool fills Greenhouse forms only. Open these and apply yourself."),
    ("new", "Not handled before", "The same job is never applied to twice."),
    ("answered", "Every question answered", "Answer the open questions below and the job is tried again."),
    ("sent", "Sent", "Check your mail before you apply again."),
)
_FIT, _GOOD, _FORM, _NEW, _ANSWERED, _SENT = range(1, 7)
_SITES = {
    "linkedin": "On LinkedIn",
    "manual": "Added by you",
    "workable": "On Workable: apply yourself",
    "ashby": "On Ashby: it checks for bots, so apply yourself",
    "lever": "On Lever: it checks for bots, so apply yourself",
}


def flow(config) -> dict:
    """Where each recent job stopped on its way to an application, and why."""
    current = _now()
    settings = config.get("auto_apply", {})
    days = settings.get("max_age_days", 3)
    answer_wait_days = _wait_days(config)
    minimum = settings.get("minimum_priority", 50)
    rows = _read_runs(
        """SELECT m.job_id,m.title,m.company,m.job_url,m.site,m.matched,
                  m.country_eligible,m.exclusion_reason,m.action_priority,
                  m.description_complete=1 AND trim(m.description)!='' AS complete,
                  f.status,f.reason,
                  CASE
                    WHEN EXISTS(SELECT 1 FROM applications a WHERE a.job_id=m.job_id)
                      THEN 'You already applied or plan to'
                    WHEN EXISTS(SELECT 1 FROM application_packets p
                                WHERE p.job_id=m.job_id)
                      THEN 'You are preparing it yourself'
                    WHEN EXISTS(SELECT 1 FROM job_triage t WHERE t.job_id=m.job_id)
                      THEN 'You already decided on it'
                    WHEN EXISTS(SELECT 1 FROM job_feedback b WHERE b.job_id=m.job_id
                                AND b.label IN ('irrelevant','applied'))
                      THEN 'You marked it as applied or not relevant'
                    WHEN EXISTS(SELECT 1 FROM seen_jobs s WHERE s.job_id=m.job_id
                                AND s.is_active=0)
                      THEN 'The posting is closed'
                  END AS handled
           FROM market_jobs m LEFT JOIN form_runs f USING(job_id)
           WHERE CASE WHEN f.job_id IS NULL THEN
                   MIN(COALESCE(julianday(m.date_posted),julianday(m.first_seen_at)),
                       julianday(m.first_seen_at))
                   ELSE julianday(f.created_at) END
                 BETWEEN julianday(CASE WHEN f.job_id IS NULL THEN ? ELSE ? END)
                 AND julianday(?)
           ORDER BY m.action_priority DESC,m.first_seen_at DESC,m.job_id""",
        ((current - timedelta(days=days)).isoformat(),
         (current - timedelta(days=answer_wait_days)).isoformat(), current.isoformat()),
    )
    employer_openings = {
        opening
        for row in rows
        if row["site"] == "ats:greenhouse"
        and row["matched"]
        and row["country_eligible"]
        and row["complete"]
        and (row["action_priority"] or 0) >= minimum
        and (not row["handled"] or row["status"] == "confirmed")
        and (opening := _opening(row["company"], row["title"]))
    }
    dropped: dict[str, tuple[int, str]] = {}
    problems = _problems(config)
    ready = (
        {job["job_id"] for job in _due(config, dropped=dropped)}
        if rows and not problems
        else set()
    )
    waiting = "Next in line" if _on() else "Ready, but the switch is off"

    def stop(row) -> tuple[int, str, str]:
        if row["job_id"] in ready:
            return _ANSWERED, waiting, ""
        if row["job_id"] in dropped:
            return *dropped[row["job_id"]], ""
        if row["status"] == "confirmed":
            return len(_STEPS), "", ""
        if row["status"] == "unsure":
            return _SENT, "Not sure it was sent", row["reason"]
        if row["status"] in {"filling", "sending"}:
            return _ANSWERED, "Being filled in now", ""
        if not row["matched"]:
            reason = row["exclusion_reason"] or ""
            if re.fullmatch(r"requires \d+ years", reason):
                return _FIT, "Asks for too many years", reason
            reason, _, detail = reason.partition(": ")
            return _FIT, reason or "Match score is too low", detail
        if not row["country_eligible"]:
            return _FIT, "Country not allowed", ""
        if not row["complete"]:
            return _GOOD, "The full posting text is missing", ""
        if (row["action_priority"] or 0) < minimum:
            return _GOOD, f"Priority is below {minimum}", str(row["action_priority"] or 0)
        if row["site"] != "ats:greenhouse":
            if (
                row["site"] not in {"manual", "ats:ashby", "ats:lever"}
                and _opening(row["company"], row["title"]) in employer_openings
            ):
                return _FORM, "The employer's own page is used instead", ""
            name = (row["site"] or "unknown site").removeprefix("ats:")
            return _FORM, _SITES.get(name, f"On {name.capitalize()}"), ""
        if row["handled"]:
            return _NEW, row["handled"], ""
        if row["status"] == "skipped":
            return _ANSWERED, row["reason"] or "Skipped", ""
        if problems:
            return _ANSWERED, "Your answers file has a problem", ""
        return _ANSWERED, "Waiting: the daily limit is reached", ""

    reached = [0] * len(_STEPS)
    groups: list[dict[str, dict]] = [{} for _ in _STEPS]
    for row in rows:
        step, reason, detail = stop(row)
        for passed in range(step):
            reached[passed] += 1
        if step == len(_STEPS):
            continue
        reason = reason[0].upper() + reason[1:]
        group = groups[step].setdefault(reason, {"reason": reason, "count": 0, "jobs": []})
        group["count"] += 1
        if len(group["jobs"]) < 10:
            group["jobs"].append(
                {key: row[key] for key in ("job_id", "title", "company", "job_url")}
                | {"detail": detail}
            )
    return {
        "days": days,
        "answer_wait_days": answer_wait_days,
        "steps": [
            {
                "key": key,
                "name": name,
                "help": text,
                "count": count,
                "stopped": sorted(stopped.values(), key=lambda item: -item["count"]),
            }
            for (key, name, text), count, stopped in zip(_STEPS, reached, groups)
        ],
    }


def save_answer(config, question_id: str, value) -> None:
    from . import form_answers

    rows = _read_runs(
        "SELECT f.job_id,f.status,f.questions,m.company,m.title,m.country,m.city,"
        "m.site FROM form_runs f LEFT JOIN market_jobs m USING(job_id) "
        "ORDER BY f.updated_at DESC,f.job_id"
    )
    for row in rows:
        job = _answer_job(row)
        missing = _questions(row["questions"]) if row["status"] == "skipped" else ()
        for question in (*missing, *_asked(config, row["job_id"])):
            if (
                _question_id(question, job)
                == question_id
            ):
                form_answers.remember(
                    _path(config, "saved_answers_path", "resumes/saved-answers.json"),
                    question,
                    value,
                    country=job["country"],
                    company=job["company"],
                    job_id=job["job_id"],
                )
                return
    raise ValueError("unknown question id")


def _boards(config=None) -> dict[str, set[str]]:
    from .sources.ats_apis import BOARDS_PATH

    boards: dict[str, set[str]] = {}
    entries = [
        {"provider": provider, "slug": slug, "name": name}
        for provider, slug, name in json.loads(BOARDS_PATH.read_text(encoding="utf-8"))
    ]
    entries += (config or {}).get("ats_companies") or []
    entries += scrape_state.get_discovered_companies()
    for entry in entries:
        provider = str(entry.get("provider", "")).lower()
        slug = str(entry.get("slug") or "").strip().lower()
        name = entry.get("name")
        if provider == "greenhouse" and slug:
            company = dedupe.normalize_company(name or slug.capitalize())
            boards.setdefault(company, set()).add(slug)
    return boards


def due(config, now=None) -> list[dict]:
    return _due(config, now)


def _opening(company, title):
    return market._opening(company, application_packets.clean_title(title, company))


def _due(
    config, now=None, *, filling_job=None, visited=(), dropped=None,
    waiting_for_answers=False,
) -> list[dict]:
    """Eligible jobs, or all jobs waiting for answers regardless of today's cap."""
    from . import form_answers, greenhouse_form
    from .sources.common import validate_slug

    current = now or _now()
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    settings = config.get("auto_apply", {})
    answers = _answers(config)
    if form_answers.problems(answers):
        return []
    zone = ZoneInfo(config.get("notifications", {}).get("timezone", "Asia/Kolkata"))
    day = current.astimezone(zone).date()
    start = datetime.combine(day, time(), zone)
    end = datetime.combine(day + timedelta(days=1), time(), zone)
    cutoff = (current - timedelta(days=settings.get("max_age_days", 3))).isoformat()
    wait_cutoff = (current - timedelta(days=_wait_days(config))).isoformat()
    recent = (current - timedelta(days=30)).isoformat()
    company_limit = settings.get("max_per_company_30d", 2)
    with closing(_connect(read_only=True)) as connection:
        connection.row_factory = sqlite3.Row
        count = connection.execute(
            "SELECT COUNT(*) FROM form_runs "
            "WHERE julianday(sent_at)>=julianday(?) "
            "AND julianday(sent_at)<julianday(?)",
            (start.isoformat(), end.isoformat()),
        ).fetchone()[0]
        remaining = max(0, int(settings.get("max_per_day", 10)) - count)
        if not remaining and dropped is None and not waiting_for_answers:
            return []
        rows = connection.execute(
            """SELECT m.*,f.status AS form_status,f.questions,f.attempts,
                      f.created_at AS form_created_at,f.form_url AS tried_form_url
               FROM market_jobs m LEFT JOIN form_runs f USING(job_id)
               WHERE m.matched=1 AND m.country_eligible=1
                 AND m.site='ats:greenhouse' AND m.action_priority>=?
                 AND m.description_complete=1 AND trim(m.description)!=''
                 AND CASE WHEN f.job_id IS NULL THEN
                       MIN(COALESCE(julianday(m.date_posted),julianday(m.first_seen_at)),
                           julianday(m.first_seen_at))
                       ELSE julianday(f.created_at) END
                     BETWEEN julianday(CASE WHEN f.job_id IS NULL THEN ? ELSE ? END)
                     AND julianday(?)
                 AND f.sent_at IS NULL
                 AND NOT EXISTS(SELECT 1 FROM applications a WHERE a.job_id=m.job_id)
                 AND NOT EXISTS(SELECT 1 FROM application_packets p
                                WHERE p.job_id=m.job_id)
                 AND NOT EXISTS(SELECT 1 FROM job_triage t WHERE t.job_id=m.job_id)
                 AND NOT EXISTS(SELECT 1 FROM job_feedback b WHERE b.job_id=m.job_id
                                AND b.label IN ('irrelevant','applied'))
                 AND NOT EXISTS(SELECT 1 FROM seen_jobs s WHERE s.job_id=m.job_id
                                AND s.is_active=0)
               ORDER BY m.action_priority DESC,m.first_seen_at DESC,m.job_id""",
            (settings.get("minimum_priority", 50), cutoff, wait_cutoff,
             current.isoformat()),
        ).fetchall()
        duplicates = connection.execute(
            """WITH decisions AS (
                 SELECT job_id,applied_at AS at FROM applications
                 UNION ALL SELECT job_id,updated_at FROM form_runs
                 UNION ALL SELECT job_id,updated_at FROM job_triage
                 UNION ALL SELECT job_id,updated_at FROM job_feedback
                   WHERE label IN ('irrelevant','applied')
                 UNION ALL SELECT job_id,updated_at FROM application_packets
                 UNION ALL SELECT s.job_id,
                   COALESCE(s.expired_at,s.first_seen_at,m.first_seen_at)
                   FROM seen_jobs s LEFT JOIN market_jobs m USING(job_id)
                   WHERE s.is_active=0
               )
               SELECT COALESCE(NULLIF(trim(m.company),''),s.company) AS company,
                      COALESCE(NULLIF(trim(m.title),''),s.title) AS title,d.job_id
               FROM decisions d LEFT JOIN market_jobs m USING(job_id)
               LEFT JOIN seen_jobs s USING(job_id)
               WHERE julianday(d.at)>=julianday(?)""",
            (recent,),
        ).fetchall()
        sent_urls = connection.execute(
            """SELECT job_id,form_url FROM form_runs
               WHERE sent_at IS NOT NULL OR status='unsure'
               UNION ALL
               SELECT a.job_id,m.job_url FROM applications a
               JOIN market_jobs m USING(job_id) WHERE a.status!='planned'
               UNION ALL
               SELECT a.job_id,json_extract(
                 CASE WHEN json_valid(s.notification_payload)
                   THEN s.notification_payload ELSE '{}' END,'$.job_url')
               FROM applications a JOIN seen_jobs s USING(job_id)
               WHERE a.status!='planned'"""
        ).fetchall()
        company_applications = connection.execute(
            """WITH sent AS (
                 SELECT job_id FROM applications WHERE status!='planned'
                   AND julianday(applied_at) BETWEEN julianday(?) AND julianday(?)
                 UNION SELECT job_id FROM form_runs
                   WHERE (sent_at IS NOT NULL OR status='unsure')
                     AND julianday(COALESCE(sent_at,updated_at))
                         BETWEEN julianday(?) AND julianday(?)
               )
               SELECT p.job_id,COALESCE(NULLIF(trim(m.company),''),s.company)
               FROM sent p LEFT JOIN market_jobs m USING(job_id)
               LEFT JOIN seen_jobs s USING(job_id)""",
            (recent, current.isoformat(), recent, current.isoformat()),
        ).fetchall() if company_limit else ()
    companies: dict[str, set[str]] = {}
    for identity, company in company_applications:
        if company:
            companies.setdefault(dedupe.normalize_company(company), set()).add(identity)
    postings: dict[str, set[str]] = {}
    for identity, url in sent_urls:
        if not isinstance(url, str):
            continue
        try:
            number = greenhouse_form._job_id(url)
        except ValueError:
            continue
        if number:
            postings.setdefault(number, set()).add(identity)
    openings: dict[tuple, set[str]] = {}
    for item in duplicates:
        if opening := _opening(item["company"], item["title"]):
            openings.setdefault(opening, set()).add(item["job_id"])
    never = {dedupe.normalize_company(name) for name in answers.never_apply}
    matching = config.get("matching", {})
    never.update(
        dedupe.normalize_company(name)
        for name in matching.get("company_blacklist", [])
    )
    allowed = {
        dedupe.normalize_company(name)
        for name in matching.get("company_allowlist", [])
    }
    boards = _boards(config)
    result = []
    explain = dropped is not None
    dropped = dropped if explain else {}
    repeated = _NEW, "The same job was handled in the last 30 days"
    for row in rows:
        job = _answer_job(row)
        if job["job_id"] in visited:
            continue
        # A better job found meanwhile must not push out the one being filled in.
        if filling_job is not None and job["job_id"] != filling_job:
            continue
        opening = _opening(job["company"], job["title"])
        if not opening:
            dropped[job["job_id"]] = _NEW, "Company or title is missing"
            continue
        if opening[0] in never:
            dropped[job["job_id"]] = _NEW, "On your never-apply list"
            continue
        if allowed and opening[0] not in allowed:
            dropped[job["job_id"]] = _NEW, "Not on your list of allowed companies"
            continue
        if company_limit and len(
            companies.get(opening[0], set()) - {job["job_id"]}
        ) >= company_limit:
            dropped[job["job_id"]] = (
                _NEW, f"Already applied to {company_limit} jobs at this company "
                "in the last 30 days",
            )
            continue
        if openings.get(opening, set()) - {job["job_id"]}:
            dropped[job["job_id"]] = repeated
            continue
        status = job.pop("form_status")
        if waiting_for_answers and status != "skipped":
            continue
        if status == "skipped":
            questions = _questions(job["questions"])
            if not questions or any(
                form_answers.blocked(question)
                for question in questions
            ):
                continue
            unanswered = []
            unfit = False
            for question in questions:
                found = form_answers.answer(question, answers, job)
                if found is None:
                    unanswered.append(question)
                elif not greenhouse_form._fits(question, found.value, -1):
                    unfit = True
            if waiting_for_answers:
                if not unanswered or unfit:
                    continue
                job["open_questions"] = {
                    _question_id(question, job)
                    for question in unanswered
                }
            elif unanswered or unfit:
                continue
        elif status is not None and not (
            status == "retry"
            and job["attempts"] < 2
            or status == "filling"
            and job["job_id"] == filling_job
        ):
            continue
        slugs = boards.get(opening[0], set())
        board = next(iter(slugs)) if len(slugs) == 1 else None
        try:
            payload = json.loads(job["raw_payload"] or "{}")
            kept = payload.get("greenhouse_board") if isinstance(payload, dict) else None
            if isinstance(kept, str):
                board = validate_slug(kept)
        except (ValueError, TypeError):
            pass
        url = job.pop("tried_form_url") or greenhouse_form.form_url(
            job["job_url"] or "", board
        )
        if not url:
            dropped[job["job_id"]] = _FORM, "The form's address is not recognised"
            continue
        if postings.get(greenhouse_form._job_id(url), set()) - {job["job_id"]}:
            dropped[job["job_id"]] = repeated
            continue
        job["form_url"] = url
        if waiting_for_answers or len(result) < remaining:
            result.append(job)
        if len(result) >= remaining and not explain and not waiting_for_answers:
            break
    return result


def _answer_day(config, created_at):
    deadline = datetime.fromisoformat(created_at) + timedelta(days=_wait_days(config))
    zone = ZoneInfo(config.get("notifications", {}).get("timezone", "Asia/Kolkata"))
    return deadline.astimezone(zone).strftime("%d %B")


def _answer_place(config):
    url = str(config.get("notifications", {}).get("ui_url", "http://127.0.0.1:8765"))
    return f"Answer in Applications > Auto-apply > Questions to answer: {url}"


def _answer_now(config):
    zone = ZoneInfo(config.get("notifications", {}).get("timezone", "Asia/Kolkata"))
    return _now().astimezone(zone)


def _remind_answers(config):
    now = _answer_now(config)
    today = now.date().isoformat()
    # No message in the night: wait for the first digest hour.
    if now.hour < market.digest_hours(config.get("notifications") or {})[0]:
        return
    if scrape_state.get_runtime_value(_ANSWER_REMINDER_DATE) == today:
        return
    jobs = _due(config, waiting_for_answers=True)
    if not jobs:
        return
    noun = "application" if len(jobs) == 1 else "applications"
    lines = [f"Answers needed: {len(jobs)} {noun} waiting.", _answer_place(config)]
    for job in jobs:
        count = len(job["open_questions"])
        noun = "question" if count == 1 else "questions"
        lines.append(
            f"{job['company']} - {job['title']}: {count} open {noun}; "
            f"last day {_answer_day(config, job['form_created_at'])}."
        )
    notifier.send_text("\n".join(lines))
    _retry_write(lambda: scrape_state.set_runtime_value(_ANSWER_REMINDER_DATE, today))


def _answer_message(config, job, unanswered):
    from . import form_answers

    if any(form_answers.blocked(question) for question in unanswered):
        return None
    answers = _answers(config)
    open_questions = {}
    for question in unanswered:
        if form_answers.answer(question, answers, job) is None:
            identity = _question_id(question, job)
            open_questions.setdefault(identity, question)
    if not open_questions:
        return None
    created_at = _read_runs(
        "SELECT created_at FROM form_runs WHERE job_id=?", (job["job_id"],)
    )[0][0]
    # Telegram cuts long messages at the end, so the questions come last.
    lines = [
        f"Answer needed: {job['company']} - {job['title']}",
        _answer_place(config),
        "The tool will then fill in this same form by itself.",
        f"Last day to answer: {_answer_day(config, created_at)}.",
        f"Or apply by hand and mark it as applied: {job['form_url']}",
    ]
    for number, question in enumerate(open_questions.values(), 1):
        label = " ".join(question.label.split())
        if len(label) > 150:
            label = label[:149] + "…"
        options = (
            f" [{', '.join(question.options)}]"
            if 0 < len(question.options) <= 6 else ""
        )
        lines.append(f"{number}. {label}{options}")
    return "\n".join(lines)


def _notify(
    job, status: str, reason: str = "", questions: int = 0, *, stopped=False,
    config=None, unanswered=(),
):
    if status == "retry":
        return
    opening = f"{job['company']} - {job['title']}"
    if status == "confirmed":
        detail = f"Applied: {opening}"
    elif status == "unsure":
        detail = (
            f"Not sure it was sent: {opening}. "
            "Check your mail before applying again."
        )
    else:
        detail = f"Skipped: {opening} ({reason})."
        if questions:
            noun = "question" if questions == 1 else "questions"
            detail += f" {questions} new {noun} on the dashboard."
    answer_needed = False
    if status == "skipped" and config is not None and unanswered:
        try:
            if message := _answer_message(config, job, unanswered):
                detail = message
                answer_needed = True
        except Exception as exc:
            logging.error("auto_apply_questions=failed error=%s", type(exc).__name__)
    if stopped:
        detail += " Auto apply switched off after two uncertain results."
    try:
        today = _answer_now(config).date().isoformat() if answer_needed else ""
        notifier.send_text(detail)
        if answer_needed:
            _retry_write(
                lambda: scrape_state.set_runtime_value(_ANSWER_REMINDER_DATE, today)
            )
    except Exception as exc:
        logging.error("auto_apply_notification=failed error=%s", type(exc).__name__)


def _stop_if_unsure(config) -> bool:
    with closing(_connect()) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")
        rows = connection.execute(
            "SELECT status FROM form_runs WHERE status NOT IN ('filling','sending') "
            "AND updated_at>(SELECT value FROM runtime_state WHERE key=?) "
            "AND EXISTS(SELECT 1 FROM runtime_state WHERE key=? AND value!='') "
            "ORDER BY updated_at DESC,job_id DESC LIMIT 2",
            (_SWITCH, _SWITCH),
        ).fetchall()
        if [row[0] for row in rows] == ["unsure", "unsure"]:
            connection.execute(
                "UPDATE runtime_state SET value='' WHERE key=?", (_SWITCH,)
            )
            return True
    return False


def _mark_applied(job_id: str) -> None:
    with closing(_connect()) as connection, connection:
        connection.execute(
            """INSERT OR IGNORE INTO seen_jobs
                   (job_id,title,company,site,first_seen_at,description,
                    normalized_company,notification_payload)
               SELECT job_id,title,company,site,first_seen_at,description,
                      normalized_company,json_object('title',title,'company',company,
                        'site',site,'job_url',job_url,'description',description)
               FROM market_jobs WHERE job_id=?""",
            (job_id,),
        )
    application_tracker.mark_applied(job_id, channel="greenhouse")


def _recover(config) -> None:
    with closing(_connect()) as connection, connection:
        uncertain = connection.execute(
            "SELECT f.job_id,m.title,m.company FROM form_runs f "
            "LEFT JOIN market_jobs m USING(job_id) WHERE f.status='sending'"
        ).fetchall()
        connection.execute(
            "UPDATE form_runs SET status='retry',reason='Interrupted before Submit',"
            "updated_at=? WHERE status='filling'",
            (_now().isoformat(),),
        )
        connection.execute(
            "UPDATE form_runs SET status='unsure',reason='Interrupted during Submit',"
            "updated_at=? WHERE status='sending'",
            (_now().isoformat(),),
        )
        connection.execute(
            "UPDATE form_runs SET status='confirmed',reason='',updated_at=? "
            "WHERE status='unsure' AND EXISTS(SELECT 1 FROM applications a "
            "WHERE a.job_id=form_runs.job_id AND a.status!='planned')",
            (_now().isoformat(),),
        )
        still_unsure = {
            row[0]
            for row in connection.execute(
                "SELECT job_id FROM form_runs WHERE status='unsure'"
            )
        }
        exhausted = connection.execute(
            "SELECT f.job_id,m.title,m.company FROM form_runs f "
            "LEFT JOIN market_jobs m USING(job_id) "
            "WHERE f.status='retry' AND f.attempts>=2"
        ).fetchall()
        connection.execute(
            "UPDATE form_runs SET status='skipped',reason=?,questions='[]',"
            "updated_at=? WHERE status='retry' AND attempts>=2",
            (_RETRIES_EXHAUSTED, _now().isoformat()),
        )
        confirmed = connection.execute(
            "SELECT job_id FROM form_runs f WHERE status='confirmed' "
            "AND NOT EXISTS(SELECT 1 FROM applications a WHERE a.job_id=f.job_id)"
        ).fetchall()
    for (job_id,) in confirmed:
        _retry_write(lambda: _mark_applied(job_id))
    stopped = _retry_write(lambda: _stop_if_unsure(config))
    for job_id, title, company in uncertain:
        if job_id in still_unsure:
            _notify({"title": title, "company": company}, "unsure", stopped=stopped)
    for job_id, title, company in exhausted:
        _notify({"title": title, "company": company}, "skipped", _RETRIES_EXHAUSTED)


def run(config) -> int:
    from .form_answers import AnswersError

    try:
        from . import greenhouse_form
    except ImportError:
        _cannot_start_chrome()
        raise
    try:
        with run_lock.single_instance(
            dedupe.DATABASE_PATH.with_suffix(".autoapply.lock")
        ):
            try:
                return _run(config)
            finally:
                faulthandler.cancel_dump_traceback_later()
    except run_lock.AlreadyRunningError:
        return 0
    except AnswersError:
        _alert_answers()
        return 0
    except greenhouse_form.BrowserUnavailable:
        _cannot_start_chrome()
        raise


def _cannot_start_chrome() -> None:
    global _paused_until
    from .main import _alert_once

    _paused_until = _now() + timedelta(minutes=30)
    _alert_once(
        "auto_apply_chrome",
        "Automatic applying cannot start Chrome. Check Playwright and Chrome. "
        "Paused for 30 minutes.",
    )


def _alert_answers() -> None:
    from .main import _alert_once

    _alert_once(
        "auto_apply_answers",
        "Auto apply is paused: saved answers are missing, invalid, or incomplete. "
        "Fix the answers file to continue.",
    )


def _save_result(job_id, status, reason, unanswered):
    with closing(_connect()) as connection, connection:
        if status == "retry":
            attempts = connection.execute(
                "SELECT attempts FROM form_runs WHERE job_id=?", (job_id,)
            ).fetchone()[0]
            if attempts >= 2:
                status, reason = "skipped", _RETRIES_EXHAUSTED
        connection.execute(
            "UPDATE form_runs SET status=?,reason=?,questions=?,updated_at=? "
            "WHERE job_id=?",
            (
                status, reason, json.dumps([asdict(q) for q in unanswered]),
                _now().isoformat(), job_id,
            ),
        )
    return status, reason


def _undo_attempt(job_id):
    with closing(_connect()) as connection, connection:
        connection.execute(
            "UPDATE form_runs SET status='retry',attempts=attempts-1,reason='' "
            "WHERE job_id=? AND status='filling'",
            (job_id,),
        )


def _run(config) -> int:
    from . import form_answers, form_questions, greenhouse_form, question_matcher
    from .sources.mail_alerts import greenhouse_code

    _recover(config)
    completed, visited = 0, set()
    while _on():
        if _problems(config):
            _alert_answers()
            break
        jobs = _due(config, visited=visited)
        if not jobs:
            break
        job = jobs[0]
        job_id = job["job_id"]
        visited.add(job_id)
        # A stuck Chrome would block every later job; recovery handles this one.
        faulthandler.dump_traceback_later(_JOB_SECONDS, exit=True, file=sys.__stderr__)
        answers = _answers(config)
        timestamp = _now().isoformat()
        known = {
            item["question_id"]
            for item in overview(config, suggestions=False)["questions"]
        }
        with closing(_connect()) as connection, connection:
            connection.execute(
                """INSERT INTO form_runs(job_id,system,form_url,status,attempts,
                                         created_at,updated_at)
                   VALUES(?,'greenhouse',?,'filling',1,?,?)
                   ON CONFLICT(job_id) DO UPDATE SET status='filling',reason='',
                     questions='[]',
                     attempts=CASE WHEN form_runs.status='skipped' THEN 1
                       ELSE form_runs.attempts+1 END,updated_at=excluded.updated_at""",
                (job_id, job["form_url"], timestamp, timestamp),
            )
        sent_at = None
        asked = []
        opened = False

        def resolve(question):
            asked.append(asdict(question))
            return _resolve(question, answers, job)

        def before_submit():
            nonlocal sent_at
            with closing(_connect()) as connection, connection:
                connection.execute("BEGIN IMMEDIATE")
                if not any(
                    item["job_id"] == job_id for item in _due(config, filling_job=job_id)
                ):
                    raise greenhouse_form.Skip("Job is no longer eligible")
                switch = connection.execute(
                    "SELECT value FROM runtime_state WHERE key=?", (_SWITCH,)
                ).fetchone()
                if not switch or switch[0] in {"", "0"}:
                    raise greenhouse_form.Skip("Auto apply is off")
                gate_time = _now()
                changed = connection.execute(
                    "UPDATE form_runs SET status='sending',sent_at=?,updated_at=? "
                    "WHERE job_id=? AND status='filling'",
                    (gate_time.isoformat(), gate_time.isoformat(), job_id),
                )
                if changed.rowcount != 1:
                    raise RuntimeError("Submit gate already used")
            sent_at = gate_time

        try:
            unanswered = []
            try:
                early = form_questions.required_questions(job["form_url"]) or ()
                # One model start for the whole form instead of one per question.
                question_matcher.kinds(
                    question.label for question in early
                    if form_answers.answer(question, answers, job) is None
                )
                for question in early:
                    answer = resolve(question)
                    if answer is None or not greenhouse_form._fits(
                        question, answer.value, -1
                    ):
                        unanswered.append(question)
            except greenhouse_form.Skip:
                raise
            except Exception:
                unanswered = []
            if unanswered:
                raise greenhouse_form.Skip(
                    "required questions have no answer", tuple(unanswered)
                )
            asked.clear()
            opened = True
            explicit = answers.resume_path
            resume = (
                Path(explicit).expanduser()
                if explicit
                else (
                    resume_profile.application_resume_path(
                        document_library.resume_paths(config.get("resume", {}))
                    )
                )
            )
            if not resume.is_file():
                raise ValueError("Application resume is unavailable")
            result = greenhouse_form.apply(
                job["form_url"],
                title=job["title"],
                company=job["company"],
                resolve=resolve,
                resume=resume,
                cover_letter=form_answers.cover_letter(answers, job),
                before_submit=before_submit,
                email_code=lambda: greenhouse_code(sent_at or _now()),
                profile_dir=_path(
                    config,
                    "profile_path",
                    "~/Library/Application Support/JobRadar/chrome",
                ),
                evidence_dir=_evidence_path(config, job_id).parent,
                headless=config.get("auto_apply", {}).get("headless", False),
            )
            status, reason = result.status, result.reason
            unanswered, sent = result.unanswered, result.sent
            for _, value in sent:
                if len(value) >= 4:
                    reason = reason.replace(value, "[redacted]")
            if status not in {"confirmed", "skipped", "unsure", "retry"}:
                raise ValueError("Invalid form result")
            if sent_at is not None and status == "retry":
                status = "unsure"
            elif sent_at is None and status in {"confirmed", "unsure"}:
                status, reason = "skipped", "Form did not reach Submit"
        except greenhouse_form.BrowserUnavailable:
            _retry_write(lambda: _undo_attempt(job_id))
            raise
        except greenhouse_form.Skip as exc:
            status = "unsure" if sent_at is not None else "skipped"
            reason = str(exc)
            unanswered, sent = exc.unanswered, ()
        except Exception as exc:
            status = (
                "unsure" if sent_at is not None
                else "retry" if isinstance(exc, sqlite3.OperationalError)
                else "skipped"
            )
            reason = f"Application stopped ({type(exc).__name__})"
            unanswered, sent = (), ()
            logging.error("auto_apply=failed error=%s", type(exc).__name__)
        status, reason = _retry_write(
            lambda: _save_result(job_id, status, reason, unanswered)
        )
        if sent or asked:
            try:
                if asked and not opened:
                    # The early check sees fewer questions than the form showed before.
                    keys = {question["key"] for question in asked}
                    asked.extend(
                        asdict(question) for question in _asked(config, job_id)
                        if question.key not in keys
                    )
                if asked:
                    _write_private(_asked_path(config, job_id), asked)
                if sent:
                    _write_evidence(config, job_id, sent)
            except OSError as exc:
                logging.error("auto_apply_evidence=failed error=%s", type(exc).__name__)
        if status == "confirmed":
            try:
                _retry_write(lambda: _mark_applied(job_id))
            except Exception as exc:
                logging.error("auto_apply_tracking=failed error=%s", type(exc).__name__)
        new = {
            _question_id(question, job)
            for question in unanswered
        } - known
        stopped = _retry_write(lambda: _stop_if_unsure(config))
        _notify(
            job, status, reason, len(new), stopped=stopped,
            config=config, unanswered=unanswered if sent_at is None else (),
        )
        completed += 1
    return completed


def maybe_start(config) -> None:
    """Check and launch away from the Telegram polling thread."""
    if not _starting.acquire(blocking=False):
        return

    def start():
        global _child, _paused_until
        from .form_answers import AnswersError

        try:
            if _child is not None:
                code = _child.poll()
                if code is None:
                    return
                _child = None
                if code not in {0, _DATABASE_BUSY}:
                    _paused_until = _now() + timedelta(minutes=30)
            if _paused_until is not None and _now() < _paused_until:
                return
            if not _on():
                return
            with closing(_connect(read_only=True)) as connection:
                recovery = connection.execute(
                    "SELECT 1 FROM form_runs f WHERE status IN ('filling','sending') "
                    "OR (status='unsure' AND EXISTS(SELECT 1 FROM applications a "
                    "WHERE a.job_id=f.job_id AND a.status!='planned')) "
                    "OR (status='confirmed' AND NOT EXISTS(SELECT 1 FROM "
                    "applications a WHERE a.job_id=f.job_id)) "
                    "OR (status='retry' AND attempts>=2) LIMIT 1"
                ).fetchone()
            ready = bool(recovery)
            if not ready:
                if _problems(config):
                    _alert_answers()
                    return
                ready = bool(due(config))
            if ready:
                _child = subprocess.Popen(
                    [sys.executable, "-m", "job_radar.auto_apply"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                )
            # Last and apart, so a failed reminder never holds up an application.
            try:
                _remind_answers(config)
            except Exception as exc:
                logging.error("auto_apply_reminder=failed error=%s", type(exc).__name__)
        except AnswersError:
            _alert_answers()
        except ImportError:
            _cannot_start_chrome()
        except sqlite3.OperationalError as exc:
            logging.error("auto_apply_start=failed error=%s", type(exc).__name__)
        except Exception as exc:
            _paused_until = _now() + timedelta(minutes=30)
            logging.error("auto_apply_start=failed error=%s", type(exc).__name__)
        finally:
            _starting.release()

    try:
        threading.Thread(target=start, name="auto-apply-start", daemon=True).start()
    except Exception as exc:
        _starting.release()
        logging.error("auto_apply_start=failed error=%s", type(exc).__name__)


def _chrome_starts() -> bool:
    from playwright.sync_api import Error, sync_playwright

    try:
        with sync_playwright() as playwright:
            playwright.chromium.launch(channel="chrome", headless=True).close()
        return True
    except (Error, OSError):
        return False


def _mail_codes_work(config) -> str:
    """Empty when the emailed Greenhouse code can be read, else what is wrong."""
    from .sources import mail_alerts

    user = os.environ.get("JOB_RADAR_SMTP_USER", "").strip().casefold()
    if user != str(_answers(config).values.get("email") or "").casefold():
        return "the mailbox is not the email address used in applications"
    try:
        with mail_alerts._mailbox(10) as (_mailbox, host, _state):
            if host.strip().lower().rstrip(".") != mail_alerts.DEFAULT_HOST:
                return "codes are read from Gmail only"
    except Exception as exc:
        return f"the mailbox did not open ({type(exc).__name__})"
    return ""


def check(config) -> list[tuple[bool, str]]:
    """Read-only health report without personal answers: (is fine, sentence)."""
    from . import question_matcher
    from .main import worker_heartbeat_path

    report = [(True, f"Switch is {'on' if _on() else 'off'}")]
    report.append((True, "Question suggestions: " + (
        "ready" if question_matcher.installed() else "not installed"
    )))
    problems = _problems(config)
    report += [(False, problem) for problem in problems] or [
        (True, "Answers file is complete")
    ]
    resume = "" if problems else _answers(config).resume_path or ""
    if resume:
        found = Path(resume).expanduser().is_file()
        report.append((found, f"Resume file is {'there' if found else 'missing'}"))
    chrome = _chrome_starts()
    report.append((chrome, f"Chrome {'starts' if chrome else 'does not start'}"))
    if not problems:
        mail = _mail_codes_work(config)
        report.append((not mail, f"Emailed codes: {mail or 'mailbox opens'}"))
    try:
        age = _now().timestamp() - worker_heartbeat_path().stat().st_mtime
        # One round can include a slow Telegram request.
        report.append((age < 300, f"Worker was last active {age / 60:.0f} min ago"))
    except OSError:
        report.append((False, "Worker has never run"))
    cutoff = (_now() - timedelta(days=7)).isoformat()
    rows = _read_runs(
        "SELECT f.status,f.reason,f.updated_at,m.company,m.title FROM form_runs f "
        "LEFT JOIN market_jobs m USING(job_id) "
        "WHERE julianday(f.updated_at)>=julianday(?) ORDER BY f.updated_at DESC",
        (cutoff,),
    )
    counts = Counter(row["status"] for row in rows)
    shown = ", ".join(f"{name} {count}" for name, count in sorted(counts.items()))
    report.append((True, f"Last 7 days: {shown or 'no applications tried'}"))
    stuck = (_now() - timedelta(seconds=2 * _JOB_SECONDS)).isoformat()
    for row in rows:
        job = f"{row['company']} - {row['title']} ({row['updated_at'][:16]})"
        if row["status"] == "unsure":
            report.append((False, f"Not sure it was sent: {job}: {row['reason']}"))
        elif row["status"] in {"filling", "sending"} and row["updated_at"] < stuck:
            report.append((False, f"Stuck while {row['status']}: {job}"))
    reasons = Counter(row["reason"] for row in rows if row["status"] == "skipped")
    report += [
        (True, f"Skipped {count}: {reason}") for reason, count in reasons.most_common(5)
    ]
    if not problems and dedupe.DATABASE_PATH.exists():
        report.append((True, f"Jobs ready to apply now: {len(due(config))}"))
    return report


def main() -> None:
    from . import environment
    from .main import load_config

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    try:
        environment.load_env_file()
        if sys.argv[1:] == ["--check"]:
            report = check(load_config())
            for fine, sentence in report:
                print("ok      " if fine else "PROBLEM ", sentence)
            raise SystemExit(0 if all(fine for fine, _ in report) else 1)
        run(load_config())
    except Exception as exc:
        logging.error("auto_apply=failed error=%s", type(exc).__name__)
        raise SystemExit(
            _DATABASE_BUSY if isinstance(exc, sqlite3.OperationalError) else 1
        ) from None


if __name__ == "__main__":
    main()
