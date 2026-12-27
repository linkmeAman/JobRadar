"""Entrypoint for scheduled and diagnostic Job Radar runs."""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import smtplib
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

import pandas as pd
import yaml

from . import (
    application_tracker,
    auto_apply,
    automations,
    backup,
    dedupe,
    document_library,
    emailer,
    enrich,
    environment,
    job_filters,
    mail_applications,
    market,
    matcher,
    notifier,
    outreach,
    resume_profile,
    run_lock,
    scrape_state,
    scraper,
    search_generator,
    semantic,
)
from .sources import ats_apis, mail_alerts
from .sources import runner as source_runner

CONFIG_PATH = Path(os.environ.get("JOB_RADAR_CONFIG_PATH", "config.yaml"))
RUN_LIMIT_SECONDS = 20 * 60
BACKUP_INTERVAL_SECONDS = 23 * 60 * 60
WORKER_SILENCE = timedelta(minutes=15)
_alerted: dict[str, str] = {}


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    """Load and validate the Job Radar configuration shape."""
    with path.open(encoding="utf-8") as config_file:
        config = yaml.safe_load(config_file) or {}

    if not isinstance(config.get("searches"), list):
        raise ValueError("config.yaml must define searches as a list")
    for section in ("resume", "scraping", "matching"):
        if not isinstance(config.get(section), dict):
            raise ValueError(f"config.yaml must define {section} settings")
    resume_override = os.environ.get("JOB_RADAR_RESUME_PATHS", "")
    if resume_override.strip():
        paths = [item.strip() for item in resume_override.split(",") if item.strip()]
        if not paths:
            raise ValueError("JOB_RADAR_RESUME_PATHS must contain a PDF path")
        config["resume"]["paths"] = paths
    applications = config.setdefault("applications", {})
    if "submission_mode" not in applications:
        if (applications.get("autonomous") or {}).get("enabled", False):
            logging.warning(
                "legacy autonomous application setting detected; "
                "defaulting to review_required"
            )
        applications["submission_mode"] = "review_required"
    if applications["submission_mode"] not in {
        "disabled", "review_required", "autonomous"
    }:
        raise ValueError("applications.submission_mode is invalid")
    market.digest_hours(config.get("notifications") or {})
    return config


def _matching_options(
    config: dict[str, Any], profile: dict[str, Any] | None = None
) -> dict[str, Any]:
    matching = config["matching"]
    years = (profile or {}).get("years_of_experience")
    has_years = type(years) is int
    return {
        "minimum_score": int(matching.get("minimum_score", 6)),
        "excluded_title_terms": list(
            matching.get("excluded_title_terms", [])
        ),
        "seniority_penalty_terms": list(
            matching.get("seniority_penalty_terms", [])
        ),
        "excluded_seniority_title_terms": list(
            matching.get(
                "excluded_seniority_title_terms",
                [
                    "senior",
                    "sr",
                    "lead",
                    "principal",
                    "staff",
                    "manager",
                    "director",
                    "head",
                    "vp",
                    "architect",
                ],
            )
        ),
        "maximum_required_years": (
            years + 2 if has_years else int(matching.get("maximum_required_years", 5))
        ),
        "allowed_countries": list(
            matching.get("allowed_countries", ["India"])
        ),
        "company_blacklist": list(matching.get("company_blacklist", [])),
        "company_allowlist": list(matching.get("company_allowlist", [])),
        "minimum_salary": float(matching.get("minimum_salary", 0)),
        "allow_global_remote": bool(matching.get("allow_global_remote", False)),
        "allow_relocation": bool(matching.get("allow_relocation", False)),
        "other_stack_title_terms": list(
            matching.get("other_stack_title_terms", [])
        ),
        "years_of_experience": (
            years if has_years else int(matching.get("years_of_experience", 0))
        ),
    }


def _print_explanations(evaluated: pd.DataFrame) -> None:
    """Print one compact, tuneable decision record per scraped job."""
    if evaluated.empty:
        print("explain=no_jobs")
        return
    seen = dedupe.seen_status(evaluated)
    for position, (_, row) in enumerate(evaluated.iterrows(), start=1):
        required = row.get("required_experience")
        required_text = (
            "not_detected" if pd.isna(required) else str(int(required))
        )
        exclusion = row.get("exclusion_reason")
        exclusion_text = (
            "none" if exclusion is None or pd.isna(exclusion) else str(exclusion)
        )
        print(
            "explain={position} job_id={job_id} title={title!r} company={company!r} "
            "score={score} reasons={reasons!r} excluded={excluded!r} "
            "required_years={required} country_eligible={country} "
            "country_reason={country_reason!r} seen={seen}".format(
                position=position,
                job_id=dedupe.job_id_for(row)[:12],
                title=str(row.get("title", "")),
                company=str(row.get("company", "")),
                score=row.get("match_score", 0),
                reasons=str(row.get("match_reasons", "")),
                excluded=exclusion_text,
                required=required_text,
                country=bool(row.get("country_eligible", False)),
                country_reason=str(row.get("country_eligibility", "")),
                seen=bool(seen.iloc[position - 1]),
            )
        )


def _selected_searches(
    config: dict[str, Any],
    profile: dict[str, Any],
    *,
    advance: bool,
) -> list[dict[str, Any]]:
    searches = search_generator.generate_searches(
        profile,
        config.get("dynamic_searches", {}),
        config["searches"],
    )
    scraping = config["scraping"]
    return [
        dict(search)
        for search in scrape_state.select_searches(
            searches,
            int(scraping.get("searches_per_run", 2)),
            advance=advance,
        )
    ]


def _add_document_keywords(profile: dict[str, Any]) -> dict[str, Any]:
    """Merge reviewed document terms into the current in-memory profile."""
    keywords = document_library.active_keywords()
    if not keywords:
        return profile
    augmented = dict(profile)
    skills = [str(value) for value in profile.get("skills", [])]
    seen = {value.strip().lower() for value in skills}
    for keyword in keywords:
        if keyword.strip().lower() not in seen:
            skills.append(keyword)
            seen.add(keyword.strip().lower())
    augmented["skills"] = skills
    augmented["document_keywords"] = keywords
    return augmented


def _rejudge_batch(
    connection: sqlite3.Connection,
    condition: str,
    parameters: Sequence[Any],
    profile: dict[str, Any],
    options: dict[str, Any],
    feedback: dict[str, Any],
    pending_expiry_days: int,
) -> tuple[str, int, int, int]:
    """Rejudge up to 200 stored jobs; return the last ID, judged, gained, removed.

    Runs in the caller's transaction and leaves sightings and seen times alone.
    """
    fields = (
        "match_score",
        "match_reasons",
        "required_experience",
        "country_eligible",
        "country_eligibility",
        "opportunity_score",
        "opportunity_reasons",
        "action_priority",
        "action_reasons",
        "exclusion_reason",
        "matched",
    )
    rows = connection.execute(
        f"""SELECT m.*, {job_filters.owner_added()} AS owner_added,
               (julianday(m.first_seen_at) >= julianday('now', ?))
                   AS fresh,
               (t.job_id IS NOT NULL OR a.job_id IS NOT NULL)
                   AS reviewed
           FROM market_jobs m
           LEFT JOIN job_triage t ON t.job_id = m.job_id
           LEFT JOIN applications a ON a.job_id = m.job_id
           WHERE {condition}
           ORDER BY m.job_id LIMIT 200""",
        (f"-{pending_expiry_days} days", *parameters),
    ).fetchall()
    if not rows:
        return "", 0, 0, 0
    gained = removed = 0
    payloads = []
    for stored in rows:
        payload = json.loads(stored["raw_payload"] or "{}")
        for key in (
            "title",
            "company",
            "site",
            "job_url",
            "description",
            "country",
            "is_remote",
            "date_posted",
        ):
            if market._present(stored[key]):
                payload[key] = stored[key]
        payloads.append(payload)
    evaluated = matcher.evaluate_jobs(
        pd.DataFrame(payloads), profile, feedback=feedback, **options
    )
    evaluated = market.rank(evaluated)
    alerts = []
    for stored, (_, row) in zip(rows, evaluated.iterrows(), strict=True):
        job_id = stored["job_id"]
        owner_added = bool(stored["owner_added"])
        matched = owner_added or bool(row["matched"])
        newly_matched = matched and not stored["matched"]
        gained += int(newly_matched)
        removed += int(not matched and bool(stored["matched"]))
        values = [market._json_value(row.get(key)) for key in fields]
        values[fields.index("country_eligible")] = int(
            owner_added or row["country_eligible"]
        )
        values[fields.index("matched")] = int(matched)
        connection.execute(
            "UPDATE market_jobs SET "
            + ",".join(f"{key} = ?" for key in fields)
            + ", seniority = ?, role_family = ? WHERE job_id = ?",
            (
                *values,
                market.seniority(row.get("title")),
                market.role_family(row.get("title")),
                job_id,
            ),
        )
        if not matched or stored["reviewed"]:
            connection.execute(
                """UPDATE seen_jobs SET expired_at = CURRENT_TIMESTAMP
                   WHERE job_id = ? AND notified_at IS NULL
                       AND expired_at IS NULL""",
                (job_id,),
            )
        else:
            connection.execute(
                """UPDATE seen_jobs SET notification_payload = ?
                   WHERE job_id = ? AND notified_at IS NULL
                       AND expired_at IS NULL""",
                (dedupe._notification_payload(row), job_id),
            )
            if newly_matched and stored["fresh"]:
                alerts.append(
                    {
                        **row.to_dict(),
                        "_first_seen_at": stored["first_seen_at"],
                    }
                )
            elif newly_matched:
                # Later sightings must not alert an old CV-switch gain.
                connection.execute(
                    """INSERT OR IGNORE INTO seen_jobs
                       (job_id, title, company, site, first_seen_at,
                        notification_payload, expired_at)
                       VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)""",
                    (
                        job_id,
                        row.get("title"),
                        row.get("company"),
                        row.get("site"),
                        stored["first_seen_at"],
                        dedupe._notification_payload(row),
                    ),
                )
        if (
            stored["description_complete"]
            and stored["extractor_version"] != market.EXTRACTOR_VERSION
        ):
            connection.execute(
                "DELETE FROM job_requirements WHERE job_id = ?", (job_id,)
            )
            connection.executemany(
                """INSERT INTO job_requirements
                   (job_id, normalized_term, category, requirement_type,
                    confidence, evidence_excerpt, extractor_version)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        job_id,
                        item["normalized_term"],
                        item["category"],
                        item["requirement_type"],
                        item["confidence"],
                        item["evidence_excerpt"],
                        market.EXTRACTOR_VERSION,
                    )
                    for item in market.extract_requirements(
                        row.get("description")
                    )
                ],
            )
            connection.execute(
                "UPDATE market_jobs SET extractor_version = ? "
                "WHERE job_id = ?",
                (market.EXTRACTOR_VERSION, job_id),
            )
    if alerts:
        dedupe.filter_new(
            pd.DataFrame(alerts), connection=connection, revive_expired=True
        )
    return str(rows[-1]["job_id"]), len(rows), gained, removed


def _rejudge_stored(
    profile: dict[str, Any],
    options: dict[str, Any],
    feedback: dict[str, Any],
    pending_expiry_days: int,
) -> None:
    """Refresh stored decisions when the CV or local rules change."""
    fingerprint = hashlib.sha256()
    fingerprint.update(
        json.dumps(
            {
                "profile": {
                    key: profile.get(key)
                    for key in (
                        "skills",
                        "primary_languages",
                        "named_roles",
                        "years_of_experience",
                    )
                },
                "options": options,
                "feedback": feedback,
                "extractor_version": market.EXTRACTOR_VERSION,
            },
            sort_keys=True,
        ).encode()
    )
    for filename in ("matcher.py", "skills.py"):
        fingerprint.update(Path(__file__).with_name(filename).read_bytes())
    judged_with = fingerprint.hexdigest()
    if dedupe.DATABASE_PATH.exists():
        connection = market._connection(read_only=True)
        try:
            previous = connection.execute(
                "SELECT value FROM runtime_state WHERE key = 'judged_with'"
            ).fetchone()
            if previous and previous[0] == judged_with:
                return
        finally:
            connection.close()
    connection = market._connection()
    connection.row_factory = sqlite3.Row
    judged = gained = removed = 0
    try:
        with connection:
            # An interrupted pass must run again, even after switching back.
            connection.execute("DELETE FROM runtime_state WHERE key = 'judged_with'")
        after = ""
        while True:
            # Commit each batch, so the dashboard never waits for the whole pass.
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                after, *counts = _rejudge_batch(
                    connection,
                    """m.job_id > ? AND
                       (julianday(m.last_seen_at) >= julianday('now', '-30 days')
                        OR m.matched = 1)""",
                    (after,),
                    profile,
                    options,
                    feedback,
                    pending_expiry_days,
                )
            if not after:
                break
            judged, gained, removed = (
                total + count
                for total, count in zip((judged, gained, removed), counts, strict=True)
            )
        with connection:
            connection.execute(
                """INSERT INTO runtime_state(key, value) VALUES ('judged_with', ?)
                   ON CONFLICT(key) DO UPDATE SET value = excluded.value""",
                (judged_with,),
            )
    finally:
        connection.close()
    logging.info("rejudge=done judged=%d gained=%d removed=%d", judged, gained, removed)


def _describe_stored(
    budget: dict[str, int],
    profile: dict[str, Any],
    options: dict[str, Any],
    feedback: dict[str, Any],
    pending_expiry_days: int,
) -> None:
    """Read missing descriptions of recent stored jobs and judge those jobs again."""
    described = enrich.fetch_stored(budget)
    if not described:
        return
    connection = market._connection()
    connection.row_factory = sqlite3.Row
    try:
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            for job_id, (text, applicants) in described.items():
                # No extractor version yet, so the batch also reads its requirements.
                connection.execute(
                    """UPDATE market_jobs SET description = ?, description_complete = 1,
                           data_quality = 'complete', extractor_version = NULL,
                           raw_payload = json_set(COALESCE(raw_payload, '{}'),
                                                  '$.applicants', ?)
                       WHERE job_id = ?""",
                    (text, applicants, job_id),
                )
                connection.execute(
                    """UPDATE seen_jobs SET description = ? WHERE job_id = ?
                           AND length(COALESCE(description, '')) < ?""",
                    (text, job_id, len(text)),
                )
            _, judged, gained, removed = _rejudge_batch(
                connection,
                f"m.job_id IN ({','.join('?' * len(described))})",
                list(described),
                profile,
                options,
                feedback,
                pending_expiry_days,
            )
    finally:
        connection.close()
    logging.info(
        "stored_descriptions=%d gained=%d removed=%d", judged, gained, removed
    )


def run(
    *, dry_run: bool = False, explain: bool = False, mode: str = "normal"
) -> dict[str, Any] | None:
    """Execute one locked scrape; diagnostic runs make no SQLite changes."""
    environment.load_env_file()
    config = load_config()
    # Dry runs are watched by whoever started them.
    limit = nullcontext() if dry_run else _time_limit()
    with run_lock.single_instance(), limit:
        semantic.validate_settings(config.get("semantic", {}))
        if not dry_run:
            try:
                notifier.validate_delivery_target()
            except RuntimeError as exc:
                # Jobs stay pending and are retried; keep collecting them.
                logging.error("telegram=unavailable error=%s", exc)
            reminders = application_tracker.run_automation(
                config.get("applications", {})
            )
            logging.info("stale_applications=%d", reminders)

        resume = config["resume"]
        resume_paths = document_library.resume_paths(resume)
        profile = resume_profile.load_or_refresh(
            resume_paths,
            resume.get("cache_path", "data/resume_profile.json"),
            write_cache=not dry_run,
        )
        if profile.get("missing_resumes") and not dry_run:
            _alert_once(
                "resume",
                "Resume PDF not found, using the last saved profile: "
                + ", ".join(profile["missing_resumes"]),
            )
        profile = _add_document_keywords(profile)
        options = _matching_options(config, profile)
        feedback = dedupe.feedback_adjustments(read_only=dry_run)
        if not dry_run:
            try:
                _rejudge_stored(
                    profile, options, feedback,
                    int(config["matching"].get("pending_expiry_days", 7)),
                )
            except Exception:
                logging.exception("rejudge=failed")
        selected = _selected_searches(config, profile, advance=not dry_run)
        selected.extend(
            market.selected_market_searches(
                config.get("market_intelligence", {}), advance=not dry_run
            )
        )
        external_names = source_runner.configured_names(
            config.get("external_sources", {})
        )
        logging.info(
            "selected_searches=%s",
            ",".join(str(search.get("name", "unnamed")) for search in selected),
        )
        logging.info(
            "external_sources=%s",
            ",".join(external_names) if external_names else "none",
        )

        started_at = datetime.now(timezone.utc)
        history_selections = [
            *selected,
            *[
                {"name": f"source:{source_name}"}
                for source_name in external_names
            ],
        ]
        run_id = (
            None
            if dry_run
            else scrape_state.start_run(history_selections, mode=mode)
        )
        provider_status: dict[str, Any] = {}
        counts = {
            "scraped_count": 0,
            "matched_count": 0,
            "new_count": 0,
            "pending_count": 0,
            "queued_count": 0,
            "deferred_count": 0,
            "expired_count": 0,
            "sent_count": 0,
        }
        all_failed = False
        application_queued_count = 0
        try:
            scraping = config["scraping"]
            max_age_days = int(scraping.get("max_posting_age_days", 14))
            outcome = scraper.run_all(
                selected,
                cooldown_minutes=int(
                    scraping.get("cooldown_minutes", 120)
                ),
                max_cooldown_minutes=int(
                    scraping.get("max_cooldown_minutes", 720)
                ),
                max_posting_age_days=max_age_days,
                empty_run_circuit_breaker=int(
                    scraping.get("empty_run_circuit_breaker", 6)
                ),
                persist_state=not dry_run,
                return_report=True,
            )
            if isinstance(outcome, pd.DataFrame):
                outcome = scraper.ScrapeOutcome(
                    jobs=outcome, provider_status={}
                )
            external_config = dict(config.get("external_sources", {}))
            if "ats_companies" in config:
                external_config["ats_companies"] = config["ats_companies"]
            if "searches" in config:
                external_config["searches"] = config["searches"]
            external_config["max_posting_age_days"] = max_age_days
            external_outcome = source_runner.run_all(
                external_config,
                persist_state=not dry_run,
                force=dry_run,
            )
            if not external_outcome.jobs.empty:
                external_outcome.jobs = external_outcome.jobs.copy()
                if "_search_name" not in external_outcome.jobs.columns:
                    external_outcome.jobs["_search_name"] = external_outcome.jobs.get(
                        "site", pd.Series(index=external_outcome.jobs.index, dtype="object")
                    ).fillna("external").map(lambda value: f"source:{value}")
            frames = [
                frame
                for frame in (outcome.jobs, external_outcome.jobs)
                if not frame.empty
            ]
            scraped = (
                pd.concat(
                    [
                        frame.dropna(axis=1, how="all")
                        for frame in frames
                    ],
                    ignore_index=True,
                    sort=False,
                )
                if frames
                else pd.DataFrame()
            )
            # LinkedIn, Indeed, and remote feeds report only a combined location.
            if {"city", "location"} <= set(scraped.columns):
                scraped["city"] = scraped["city"].fillna(scraped["location"])
            elif "location" in scraped:
                scraped["city"] = scraped["location"]
            provider_status = {
                **outcome.provider_status,
                **external_outcome.provider_status,
            }
            all_failed = scraper.ScrapeOutcome(
                scraped, provider_status
            ).all_providers_failed
            counts["scraped_count"] = len(scraped)

            evaluated = matcher.evaluate_jobs(
                scraped, profile, feedback=feedback, **options
            )
            fetch_descriptions = config["scraping"].get("fetch_descriptions", False)
            description_budget = enrich.new_budget()
            if fetch_descriptions:
                evaluated = matcher.evaluate_jobs(
                    enrich.add_descriptions(
                        evaluated,
                        budget=description_budget,
                        persist_state=not dry_run,
                    ),
                    profile,
                    feedback=feedback,
                    **options,
                )
            semantic_settings = config.get("semantic", {})
            if semantic_settings.get("enabled", False):
                try:
                    evaluated = semantic.apply_semantic_scoring(
                        evaluated, profile, semantic_settings
                    )
                except Exception as exc:
                    if not semantic_settings.get("fail_open", True):
                        raise
                    logging.error(
                        "semantic_scoring=failed error=%s: %s",
                        type(exc).__name__,
                        exc,
                    )

            evaluated = market.rank(evaluated)

            if dry_run or explain:
                _print_explanations(evaluated)
            matched = matcher.select_matches(
                evaluated, options["minimum_score"]
            )
            counts["matched_count"] = len(matched)

            if dry_run:
                logging.info(
                    "dry_run=true scraped=%d matched=%d writes=0 sent=0",
                    len(scraped),
                    len(matched),
                )
                return None

            assert run_id is not None
            if config.get("market_intelligence", {}).get("enabled", False):
                market.persist_evaluated(evaluated, run_id)
                market.prune_sightings(
                    int(config.get("market_intelligence", {}).get("retention_days", 180))
                )

            new_jobs = dedupe.filter_new(matched)
            counts["new_count"] = len(new_jobs)
            # Only now are the jobs safe; an earlier crash must search again.
            for site, search_name in outcome.completed_searches:
                scrape_state.record_search_success(site, search_name, now=started_at)
            if external_outcome.provider_status.get("ats_apis", {}).get("status") in {
                "success", "partial_success"
            }:
                ats_apis.commit_etags(enrich.undescribed_urls(evaluated))
            if external_outcome.provider_status.get("mail_alerts", {}).get("status") in {
                "success", "partial_success"
            }:
                try:
                    mail_applications.process(mail_alerts.pending_events())
                    for text in mail_alerts.format_replies():
                        notifier.send_text(text)
                    mail_alerts.commit_uids()
                except (RuntimeError, sqlite3.Error) as exc:
                    # Not committed, so the next run reads and sends them again.
                    logging.error("mail_replies=failed error=%s", exc)
            if fetch_descriptions:
                try:
                    _describe_stored(
                        description_budget, profile, options, feedback,
                        int(config["matching"].get("pending_expiry_days", 7)),
                    )
                except Exception:
                    logging.exception("stored_descriptions=failed")
            application_queued_count = len(
                auto_apply.enqueue_eligible(
                    new_jobs, config.get("applications", {})
                )
            )
            counts["expired_count"] = dedupe.expire_pending(
                int(config["matching"].get("pending_expiry_days", 7))
            )
            automations.run_for_new_jobs(config)
            logging.info("repeat_alerts_skipped=%d", market.skip_repeat_alerts())
            all_pending = market.without_hidden_jobs(dedupe.pending_notifications())
            counts["pending_count"] = len(all_pending)
            max_alerts = int(
                config["matching"].get("max_alerts_per_run", 10)
            )
            notification_settings = config.get("notifications", {})
            notification_mode = str(notification_settings.get("mode", "realtime"))
            if notification_mode == "digest_urgent":
                urgent = market.pending_urgent_jobs(
                    int(notification_settings.get("urgent_priority", 75)),
                    company_limit=int(
                        config.get("workflow", {}).get("company_limit", 2)
                    ),
                ).head(max_alerts)
                counts["queued_count"] = len(urgent)
                counts["deferred_count"] = max(0, len(all_pending) - len(urgent))
                delivered: set[str] = set()

                def urgent_sent(job_id: str) -> None:
                    delivered.add(job_id)
                    dedupe.mark_notified(job_id)

                try:
                    counts["sent_count"] = notifier.send_all(
                        urgent, on_sent=urgent_sent
                    )
                finally:
                    # A later Telegram failure must not lose the email copies.
                    _email_jobs(
                        [
                            job
                            for job in urgent.to_dict("records")
                            if str(job["job_id"]) in delivered
                        ],
                        "New match",
                    )
                digest_hours = market.digest_hours(notification_settings)
                digest_timezone = str(
                    notification_settings.get("timezone", "Asia/Kolkata")
                )
                slot = market.digest_due(
                    hours=digest_hours, timezone_name=digest_timezone
                )
                # Everything waiting, so nothing expires unseen.
                daily = (
                    market.today(
                        50,
                        int(config.get("workflow", {}).get("company_limit", 2)),
                        pending_only=True,
                    )
                    if slot
                    else []
                )
                if slot and not daily and not slot.endswith(f" {digest_hours[0]:02}"):
                    market.mark_digest_sent(slot)  # Nothing new since the first digest.
                elif slot:
                    shown = daily[
                        : int(config.get("workflow", {}).get("daily_capacity", 8))
                    ]
                    followups = len(
                        application_tracker.stale_applications(
                            int(config.get("applications", {}).get("stale_after_days", 7))
                        )
                    )
                    notifier.send_text(
                        market.format_digest(
                            shown,
                            followups,
                            str(notification_settings.get("ui_url", "http://127.0.0.1:8765")),
                            more=len(daily) - len(shown),
                        )
                    )
                    if not _email_jobs(daily, "Today's best jobs"):
                        daily = shown  # The rest were never sent; keep them pending.
                    # Mark the slot only after Telegram accepts the digest. A
                    # failed send must remain eligible for the next run.
                    market.mark_digest_sent(slot)
                    for item in daily:
                        try:
                            dedupe.mark_notified(str(item["job_id"]))
                        except (ValueError, sqlite3.Error):
                            pass
                    counts["sent_count"] += len(daily)
            else:
                pending = all_pending.head(max_alerts)
                counts["queued_count"] = len(pending)
                counts["deferred_count"] = max(0, len(all_pending) - len(pending))
                counts["sent_count"] = notifier.send_all(
                    pending, on_sent=dedupe.mark_notified
                )

            scrape_state.complete_run(
                run_id,
                started_at=started_at,
                provider_status=provider_status,
                all_providers_failed=all_failed,
                scraped_count=counts["scraped_count"],
                matched_count=counts["matched_count"],
                new_count=counts["new_count"],
                pending_count=counts["pending_count"],
                queued_count=counts["queued_count"],
                deferred_count=counts["deferred_count"],
                expired_count=counts["expired_count"],
                sent_count=counts["sent_count"],
            )
            _maybe_send_health_alert(config, run_id, all_failed)
            _maybe_send_provider_alert(config, provider_status)
        except Exception as exc:
            if run_id is not None:
                scrape_state.complete_run(
                    run_id,
                    started_at=started_at,
                    provider_status=provider_status,
                    all_providers_failed=all_failed,
                    status="failed",
                    error=f"{type(exc).__name__}: {exc}",
                    scraped_count=counts["scraped_count"],
                    matched_count=counts["matched_count"],
                    new_count=counts["new_count"],
                    pending_count=counts["pending_count"],
                    queued_count=counts["queued_count"],
                    deferred_count=counts["deferred_count"],
                    expired_count=counts["expired_count"],
                    sent_count=counts["sent_count"],
                )
            raise

        logging.info(
            "scraped=%d matched=%d new=%d pending=%d queued=%d "
            "deferred=%d expired=%d sent=%d applications_queued=%d",
            counts["scraped_count"],
            counts["matched_count"],
            counts["new_count"],
            counts["pending_count"],
            counts["queued_count"],
            counts["deferred_count"],
            counts["expired_count"],
            counts["sent_count"],
            application_queued_count,
        )
        return {
            "run_id": run_id,
            **counts,
            "application_queued_count": application_queued_count,
        }


def _email_jobs(jobs: list[dict[str, Any]], heading: str) -> bool:
    """Copy delivered alerts to email; Telegram remains the delivery record."""
    try:
        skills = resume_profile.saved_skills(
            load_config()["resume"].get("cache_path", "data/resume_profile.json")
        )
        prepared = []
        for position, job in enumerate(jobs):
            if position < 10:
                job = dict(job)
                try:
                    job["outreach"] = outreach.draft(str(job["job_id"]), skills)
                except (ValueError, sqlite3.Error):
                    pass
            prepared.append(job)
        return emailer.send_jobs(prepared, heading)
    except (OSError, smtplib.SMTPException, ValueError) as exc:
        logging.error("email=failed error=%s", type(exc).__name__)
        _alert_once("email", f"Alert email failed: {type(exc).__name__}")
        return False


def _alert_marker(key: str) -> Path:
    # Beside the database but not in it: a broken database must still be reported.
    return dedupe.DATABASE_PATH.parent / f"alert-{key}.txt"


def _alerted_today(key: str) -> bool:
    today = datetime.now(timezone.utc).date().isoformat()
    if _alerted.get(key) == today:
        return True
    try:
        return _alert_marker(key).read_text(encoding="utf-8") == today
    except OSError:
        return False


def _remember_alert(key: str) -> None:
    today = datetime.now(timezone.utc).date().isoformat()
    _alerted[key] = today
    try:
        _alert_marker(key).write_text(today, encoding="utf-8")
    except OSError as exc:
        logging.error("alert_marker=failed error=%s", type(exc).__name__)


def _alert_once(key: str, message: str) -> None:
    """Warn on every available channel, at most once a day per problem."""
    if _alerted_today(key):
        return
    text = scrape_state.redact_secrets(message) or ""
    delivered = False
    try:
        notifier.send_health_alert(text)
        delivered = True
    except Exception as exc:
        logging.error("alert_telegram=failed error=%s", type(exc).__name__)
    if key != "email":
        try:
            delivered = emailer.send_text("Job Radar needs attention", text) or delivered
        except Exception as exc:
            logging.error("alert_email=failed error=%s", type(exc).__name__)
    if delivered:
        _remember_alert(key)


def worker_heartbeat_path() -> Path:
    """Return the file the Telegram and application worker touches while alive."""
    return dedupe.DATABASE_PATH.parent / "worker.alive"


def _check_worker() -> None:
    """Report a worker that has been silent since before the previous run."""
    try:
        seen = datetime.fromtimestamp(
            worker_heartbeat_path().stat().st_mtime, tz=timezone.utc
        )
    except FileNotFoundError:
        return  # Not every installation runs the worker.
    previous = scrape_state.previous_run_completed_at()
    # Comparing with a run, not with the clock, ignores time spent asleep.
    if previous and seen < previous - WORKER_SILENCE:
        _alert_once(
            "worker",
            "The Telegram and application worker has stopped. Buttons and "
            "commands will not answer until it runs again.",
        )


def _daily_backup(config: dict[str, Any]) -> None:
    """Back up the database when the newest copy is about a day old."""
    settings = config.get("backups") or {}
    if settings.get("enabled", True) is False:
        return
    destination = Path(str(settings.get("path", "data/backups")))
    try:
        newest = max(
            (path.stat().st_mtime for path in destination.glob("jobs-*.db")), default=0
        )
        if time.time() - newest < BACKUP_INTERVAL_SECONDS:
            return
        target = backup.backup_database(
            destination, int(settings.get("retention_days", 7))
        )
        logging.info("backup_created=%s", target)
    except (OSError, ValueError, sqlite3.Error) as exc:
        logging.error("backup=failed error=%s", type(exc).__name__)
        _alert_once("backup", f"Daily database backup failed: {type(exc).__name__}")


def _report_stuck_run() -> None:
    message = f"Job search stopped after {RUN_LIMIT_SECONDS // 60} minutes without finishing."
    logging.error("run=stuck")
    # The alarm goes first: the stuck part may be holding the database.
    _alert_once("stuck", message)
    try:
        scrape_state.fail_unfinished_run(message)
    except (OSError, sqlite3.Error) as exc:
        logging.error("stuck_run_record=failed error=%s", type(exc).__name__)


def _stop_stuck_run() -> None:
    report = threading.Thread(target=_report_stuck_run, daemon=True)
    report.start()
    # Telegram may ask for two 60-second waits before the email copy is tried.
    report.join(300)
    # A hung network call cannot be interrupted, only ended. launchd starts the next run.
    os._exit(1)


@contextmanager
def _time_limit() -> Iterator[None]:
    """End the process when a run hangs, because its lock blocks every later run."""
    finished = threading.Event()

    def watch() -> None:
        # macOS pauses the monotonic clock during sleep, so only awake time counts.
        deadline = time.monotonic() + RUN_LIMIT_SECONDS
        while not finished.wait(min(5, RUN_LIMIT_SECONDS)):
            if time.monotonic() >= deadline:
                _stop_stuck_run()
                return

    threading.Thread(target=watch, daemon=True).start()
    try:
        yield
    finally:
        finished.set()


def _maybe_send_health_alert(
    config: dict[str, Any], run_id: int, all_failed: bool
) -> None:
    if not all_failed:
        return
    threshold = int(
        config.get("monitoring", {}).get(
            "all_provider_failure_alert_runs", 3
        )
    )
    streak = scrape_state.consecutive_all_failed_runs()
    if streak < threshold or scrape_state.current_failure_streak_alerted():
        return
    try:
        notifier.send_health_alert(
            f"Every selected provider failed for {streak} consecutive runs."
        )
    except RuntimeError as exc:
        logging.error("health_alert=failed error=%s", exc)
        return
    scrape_state.mark_health_alert_sent(run_id)


def _maybe_send_provider_alert(
    config: dict[str, Any], provider_status: dict[str, Any]
) -> None:
    failure_threshold = int(
        config.get("monitoring", {}).get("provider_failure_alert_runs", 3)
    )
    empty_threshold = int(
        config.get("scraping", {}).get(
            "empty_run_circuit_breaker",
            config.get("monitoring", {}).get("empty_run_circuit_breaker", 6),
        )
    )
    degraded = scrape_state.degraded_providers(
        provider_status, failure_threshold, empty_threshold=empty_threshold
    )
    _, recovered = scrape_state.evaluate_provider_alert_transitions(
        provider_status, failure_threshold, empty_threshold=empty_threshold
    )

    if degraded:
        details = "; ".join(
            f"{item['provider']} ({item['failures']} runs, {item['status']})"
            + (f": {item['error']}" if item.get("error") else "")
            for item in degraded
        )
        try:
            notifier.send_health_alert(f"Provider degradation: {details}")
            scrape_state.mark_provider_alert_sent(
                [str(item["provider"]) for item in degraded]
            )
            _remember_alert("providers")
        except RuntimeError as exc:
            logging.error("provider_health_alert=failed error=%s", exc)

    if recovered:
        names = ", ".join(sorted(str(name) for name in recovered))
        try:
            notifier.send_health_alert(f"Provider recovered: {names}")
            scrape_state.mark_provider_recovered(recovered)
        except RuntimeError as exc:
            logging.error("provider_recovery_alert=failed error=%s", exc)

    ended = {*recovered, *(str(item["provider"]) for item in degraded)}
    still_down = [
        name for name in scrape_state.known_degraded(provider_status) if name not in ended
    ]
    if still_down:
        _alert_once("providers", f"Still not working: {', '.join(sorted(still_down))}")


def _mail_days(value: str) -> int:
    days = int(value)
    if not 1 <= days <= 180:
        raise argparse.ArgumentTypeError("use 1 to 180 days")
    return days


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="job-radar", description="Resume-aware job scraping"
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="scrape and explain without SQLite writes or Telegram sends",
    )
    parser.add_argument(
        "--backfill-market",
        action="store_true",
        help="idempotently import existing delivered jobs into market intelligence",
    )
    parser.add_argument(
        "--explain",
        action="store_true",
        help="alias for --dry-run with per-job decision output",
    )
    parser.add_argument(
        "--feedback",
        nargs=2,
        metavar=("JOB_ID", "LABEL"),
        help="label one job as relevant, irrelevant, or applied",
    )
    parser.add_argument(
        "--queue-application",
        metavar="JOB_ID",
        help="durably queue one stored job for the application worker",
    )
    parser.add_argument(
        "--application-worker-once",
        action="store_true",
        help="process at most one due application queue item",
    )
    parser.add_argument(
        "--retry-application",
        metavar="JOB_ID",
        help="requeue a needs-review, failed, or cancelled application",
    )
    parser.add_argument(
        "--record-mail-applications",
        type=_mail_days,
        metavar="DAYS",
        help="record applications from older mail once; with --dry-run only count",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    args = _parser().parse_args(argv)
    if args.backfill_market:
        imported = market.backfill_seen_jobs()
        print(f"market_backfill imported={imported}")
        return
    if args.queue_application:
        environment.load_env_file()
        if load_config().get("applications", {}).get("submission_mode") != "autonomous":
            raise SystemExit("application queue requires an approved packet")
        queued_item = auto_apply.queue_job(args.queue_application, source="cli")
        print(
            "application_queued job_id={} status={}".format(
                queued_item["job_id"], queued_item["status"]
            )
        )
        return
    if args.retry_application:
        retried_item = auto_apply.retry_job(args.retry_application)
        print(
            "application_retried job_id={} status={}".format(
                retried_item["job_id"], retried_item["status"]
            )
        )
        return
    if args.application_worker_once:
        environment.load_env_file()
        config = load_config()
        settings = dict(config.get("applications", {}))
        settings["resume"] = config.get("resume", {})
        processed_item = auto_apply.process_one(
            settings
        )
        if processed_item is None:
            print("application_worker idle=true")
        else:
            print(
                "application_worker job_id={} status={} attempts={}".format(
                    processed_item["job_id"],
                    processed_item["status"],
                    processed_item["attempts"],
                )
            )
        return
    if args.record_mail_applications:
        environment.load_env_file()
        # No search may alert or run rules on a job that is being recorded.
        with run_lock.single_instance():
            mail_counts = mail_applications.backfill(
                args.record_mail_applications, dry_run=args.dry_run
            )
        for (provider, outcome), count in sorted(mail_counts.items()):
            print(f"mail_applications provider={provider} {outcome}={count}")
        if not mail_counts:
            print("mail_applications none=0")
        return
    if args.feedback:
        job_id, label = args.feedback
        if label == "applied":
            change = application_tracker.mark_applied(job_id)
            saved = change.job_id
        else:
            saved = dedupe.record_feedback(job_id, label)
        print(f"feedback_saved job_id={saved} label={label}")
        return
    dry_run = args.dry_run or args.explain
    try:
        if dry_run:
            run(dry_run=True, explain=args.explain)
            return
        run()
        _check_worker()
        _daily_backup(load_config())
    except run_lock.AlreadyRunningError:
        raise
    except Exception as exc:
        if not dry_run:
            _alert_once("crash", f"Job search crashed: {type(exc).__name__}: {exc}")
        raise


if __name__ == "__main__":
    main()
