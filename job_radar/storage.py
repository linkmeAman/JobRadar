"""Shared SQLite connection and schema migration helpers."""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

# Raise this with every schema or index change: current databases skip migrate().
SCHEMA_VERSION = 15

_TABLES = {
    "automations": """
        CREATE TABLE IF NOT EXISTS automations (
            automation_id TEXT PRIMARY KEY,
            name TEXT NOT NULL UNIQUE,
            filters TEXT NOT NULL,
            actions TEXT NOT NULL,
            enabled INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            start_at TEXT NOT NULL,
            last_run_at TEXT
        )
    """,
    "automation_runs": """
        CREATE TABLE IF NOT EXISTS automation_runs (
            automation_id TEXT NOT NULL,
            job_id TEXT NOT NULL,
            actions TEXT NOT NULL DEFAULT '[]',
            status TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT '',
            attempts INTEGER NOT NULL DEFAULT 0,
            failures TEXT NOT NULL DEFAULT '{}',
            ran_at TEXT NOT NULL,
            prepared_at TEXT,
            PRIMARY KEY(automation_id, job_id),
            FOREIGN KEY(automation_id) REFERENCES automations(automation_id)
                ON DELETE CASCADE,
            FOREIGN KEY(job_id) REFERENCES market_jobs(job_id) ON DELETE CASCADE
        )
    """,
    "seen_jobs": """
        CREATE TABLE IF NOT EXISTS seen_jobs (
            job_id TEXT PRIMARY KEY,
            title TEXT,
            company TEXT,
            site TEXT,
            first_seen_at TIMESTAMP,
            description TEXT,
            notification_payload TEXT,
            notified_at TIMESTAMP,
            expired_at TIMESTAMP,
            is_active INTEGER NOT NULL DEFAULT 1,
            normalized_company TEXT
        )
    """,
    "job_feedback": """
        CREATE TABLE IF NOT EXISTS job_feedback (
            job_id TEXT PRIMARY KEY,
            label TEXT NOT NULL CHECK(label IN ('relevant', 'irrelevant', 'applied')),
            updated_at TIMESTAMP NOT NULL,
            FOREIGN KEY(job_id) REFERENCES seen_jobs(job_id)
        )
    """,
    "applications": """
        CREATE TABLE IF NOT EXISTS applications (
            job_id TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL,
            status TEXT NOT NULL,
            last_contact TEXT NOT NULL,
            notes TEXT NOT NULL DEFAULT '',
            next_follow_up_at TEXT,
            interview_at TEXT,
            resume_version TEXT,
            cover_letter_version TEXT,
            description_snapshot TEXT,
            updated_at TEXT,
            FOREIGN KEY(job_id) REFERENCES seen_jobs(job_id)
        )
    """,
    "provider_state": """
        CREATE TABLE IF NOT EXISTS provider_state (
            provider TEXT PRIMARY KEY,
            blocked_until TEXT,
            consecutive_429 INTEGER NOT NULL DEFAULT 0,
            consecutive_failures INTEGER NOT NULL DEFAULT 0,
            failure_alert_sent INTEGER NOT NULL DEFAULT 0,
            consecutive_empty_results INTEGER NOT NULL DEFAULT 0,
            consecutive_empty_runs INTEGER NOT NULL DEFAULT 0,
            alert_state TEXT NOT NULL DEFAULT 'healthy',
            last_status TEXT,
            last_result_count INTEGER,
            updated_at TEXT NOT NULL
        )
    """,
    "runtime_state": """
        CREATE TABLE IF NOT EXISTS runtime_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """,
    "scrape_runs": """
        CREATE TABLE IF NOT EXISTS scrape_runs (
            run_id INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at TEXT NOT NULL,
            completed_at TEXT,
            duration_seconds REAL,
            mode TEXT NOT NULL,
            selected_searches TEXT NOT NULL,
            provider_status TEXT,
            scraped_count INTEGER NOT NULL DEFAULT 0,
            matched_count INTEGER NOT NULL DEFAULT 0,
            new_count INTEGER NOT NULL DEFAULT 0,
            pending_count INTEGER NOT NULL DEFAULT 0,
            queued_count INTEGER NOT NULL DEFAULT 0,
            deferred_count INTEGER NOT NULL DEFAULT 0,
            expired_count INTEGER NOT NULL DEFAULT 0,
            sent_count INTEGER NOT NULL DEFAULT 0,
            all_providers_failed INTEGER NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'running',
            error TEXT,
            health_alert_sent INTEGER NOT NULL DEFAULT 0
        )
    """,
    "web_trigger_history": """
        CREATE TABLE IF NOT EXISTS web_trigger_history (
            trigger_id INTEGER PRIMARY KEY AUTOINCREMENT,
            requested_at TEXT NOT NULL,
            started_at TEXT,
            completed_at TEXT,
            status TEXT NOT NULL,
            run_id INTEGER,
            error TEXT
        )
    """,
    "feedback_events": """
        CREATE TABLE IF NOT EXISTS feedback_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT NOT NULL,
            label TEXT NOT NULL CHECK(label IN ('relevant', 'irrelevant', 'applied')),
            source TEXT NOT NULL DEFAULT 'manual',
            created_at TEXT NOT NULL,
            match_score INTEGER,
            match_reasons TEXT,
            company TEXT,
            FOREIGN KEY(job_id) REFERENCES seen_jobs(job_id)
        )
    """,
    "application_events": """
        CREATE TABLE IF NOT EXISTS application_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT NOT NULL,
            event_type TEXT NOT NULL,
            old_status TEXT,
            new_status TEXT,
            note TEXT,
            occurred_at TEXT NOT NULL,
            FOREIGN KEY(job_id) REFERENCES seen_jobs(job_id)
        )
    """,
    "audit_log": """
        CREATE TABLE IF NOT EXISTS audit_log (
            audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
            action TEXT NOT NULL,
            job_id TEXT,
            actor TEXT NOT NULL,
            details TEXT,
            created_at TEXT NOT NULL
        )
    """,
    "dedupe_events": """
        CREATE TABLE IF NOT EXISTS dedupe_events (
            event_id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT NOT NULL,
            identity_type TEXT NOT NULL,
            detected_at TEXT NOT NULL,
            FOREIGN KEY(job_id) REFERENCES seen_jobs(job_id)
        )
    """,
    "scraper_health": """
        CREATE TABLE IF NOT EXISTS scraper_health (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            event TEXT NOT NULL,
            ts DATETIME NOT NULL
        )
    """,
    "discovered_companies": """
        CREATE TABLE IF NOT EXISTS discovered_companies (
            provider TEXT NOT NULL,
            slug TEXT NOT NULL,
            company_name TEXT,
            discovered_at TEXT NOT NULL,
            last_scraped_at TEXT,
            PRIMARY KEY(provider, slug)
        )
    """,
    "documents": """
        CREATE TABLE IF NOT EXISTS documents (
            document_id TEXT PRIMARY KEY,
            original_name TEXT NOT NULL,
            stored_name TEXT NOT NULL UNIQUE,
            media_type TEXT NOT NULL,
            content_hash TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            status TEXT NOT NULL
                CHECK(status IN ('queued', 'processing', 'ready', 'failed')),
            error TEXT,
            use_for_scraping INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            processed_at TEXT,
            resume_set_at TEXT
        )
    """,
    "document_keywords": """
        CREATE TABLE IF NOT EXISTS document_keywords (
            keyword_id INTEGER PRIMARY KEY AUTOINCREMENT,
            document_id TEXT NOT NULL,
            keyword TEXT NOT NULL,
            normalized_keyword TEXT NOT NULL,
            source TEXT NOT NULL CHECK(source IN ('extracted', 'manual')),
            score REAL,
            enabled INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(document_id, normalized_keyword),
            FOREIGN KEY(document_id) REFERENCES documents(document_id)
                ON DELETE CASCADE
        )
    """,
    "job_imports": """
        CREATE TABLE IF NOT EXISTS job_imports (
            import_id TEXT PRIMARY KEY,
            original_name TEXT NOT NULL,
            stored_name TEXT,
            origin TEXT NOT NULL CHECK(origin IN ('web', 'telegram')),
            status TEXT NOT NULL DEFAULT 'queued'
                CHECK(status IN ('queued', 'processing', 'needs_details',
                                 'added', 'failed')),
            error TEXT,
            caption TEXT NOT NULL DEFAULT '',
            text TEXT,
            fields TEXT,
            job_id TEXT,
            warning TEXT,
            note TEXT,
            prepare INTEGER NOT NULL DEFAULT 0,
            prepared INTEGER NOT NULL DEFAULT 0,
            update_id INTEGER,
            part INTEGER NOT NULL DEFAULT 0,
            file_id TEXT,
            replied INTEGER NOT NULL DEFAULT 0,
            interruptions INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(update_id, part)
        )
    """,
    "application_queue": """
        CREATE TABLE IF NOT EXISTS application_queue (
            job_id TEXT PRIMARY KEY,
            status TEXT NOT NULL
                CHECK(status IN ('queued', 'processing', 'retry', 'submitted',
                                 'needs_review', 'failed', 'cancelled')),
            priority INTEGER NOT NULL DEFAULT 0,
            source TEXT NOT NULL DEFAULT 'manual',
            attempts INTEGER NOT NULL DEFAULT 0,
            available_at TEXT NOT NULL,
            claimed_at TEXT,
            claim_token TEXT,
            submission_started_at TEXT,
            last_error TEXT,
            external_id TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(job_id) REFERENCES seen_jobs(job_id)
        )
    """,
    "application_attempts": """
        CREATE TABLE IF NOT EXISTS application_attempts (
            attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT NOT NULL,
            attempt_number INTEGER NOT NULL,
            status TEXT NOT NULL,
            message TEXT,
            external_id TEXT,
            screenshot_path TEXT,
            trace_path TEXT,
            error_ref TEXT,
            created_at TEXT NOT NULL,
            FOREIGN KEY(job_id) REFERENCES seen_jobs(job_id)
        )
    """,
    "market_jobs": """
        CREATE TABLE IF NOT EXISTS market_jobs (
            job_id TEXT PRIMARY KEY,
            title TEXT,
            company TEXT,
            normalized_company TEXT,
            site TEXT,
            job_url TEXT,
            description TEXT,
            city TEXT,
            state TEXT,
            country TEXT,
            is_remote INTEGER,
            date_posted TEXT,
            min_amount REAL,
            max_amount REAL,
            currency TEXT,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL,
            role_family TEXT,
            seniority TEXT,
            required_experience INTEGER,
            country_eligible INTEGER,
            country_eligibility TEXT,
            match_score REAL,
            match_reasons TEXT,
            opportunity_score REAL,
            opportunity_reasons TEXT,
            action_priority INTEGER NOT NULL DEFAULT 0,
            action_reasons TEXT,
            exclusion_reason TEXT,
            matched INTEGER NOT NULL DEFAULT 0,
            description_complete INTEGER NOT NULL DEFAULT 0,
            data_quality TEXT NOT NULL DEFAULT 'incomplete',
            extractor_version INTEGER,
            raw_payload TEXT
        )
    """,
    "job_sightings": """
        CREATE TABLE IF NOT EXISTS job_sightings (
            sighting_id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT NOT NULL,
            run_id INTEGER NOT NULL,
            search_name TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            match_score REAL,
            matched INTEGER NOT NULL DEFAULT 0,
            exclusion_reason TEXT,
            UNIQUE(job_id, run_id, search_name),
            FOREIGN KEY(job_id) REFERENCES market_jobs(job_id) ON DELETE CASCADE
        )
    """,
    "job_requirements": """
        CREATE TABLE IF NOT EXISTS job_requirements (
            requirement_id INTEGER PRIMARY KEY AUTOINCREMENT,
            job_id TEXT NOT NULL,
            normalized_term TEXT NOT NULL,
            category TEXT NOT NULL,
            requirement_type TEXT NOT NULL
                CHECK(requirement_type IN ('required', 'preferred', 'mentioned')),
            confidence REAL NOT NULL,
            evidence_excerpt TEXT NOT NULL,
            extractor_version INTEGER NOT NULL,
            UNIQUE(job_id, normalized_term),
            FOREIGN KEY(job_id) REFERENCES market_jobs(job_id) ON DELETE CASCADE
        )
    """,
    "job_triage": """
        CREATE TABLE IF NOT EXISTS job_triage (
            job_id TEXT PRIMARY KEY,
            decision TEXT NOT NULL
                CHECK(decision IN ('apply', 'network_first', 'save',
                                   'reject', 'ineligible')),
            reason TEXT,
            notes TEXT NOT NULL DEFAULT '',
            actor TEXT NOT NULL DEFAULT 'web',
            decided_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(job_id) REFERENCES market_jobs(job_id) ON DELETE CASCADE
        )
    """,
    "application_packets": """
        CREATE TABLE IF NOT EXISTS application_packets (
            packet_id TEXT PRIMARY KEY,
            job_id TEXT NOT NULL,
            status TEXT NOT NULL
                CHECK(status IN ('draft', 'approved', 'queued', 'submitted',
                                 'cancelled')),
            resume_version TEXT,
            resume_hash TEXT,
            resume_path TEXT,
            resume_checks TEXT,
            extractor_version INTEGER NOT NULL,
            introduction TEXT NOT NULL DEFAULT '',
            checklist TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            approved_at TEXT,
            submitted_at TEXT,
            UNIQUE(job_id),
            FOREIGN KEY(job_id) REFERENCES market_jobs(job_id) ON DELETE CASCADE
        )
    """,
    "application_packet_items": """
        CREATE TABLE IF NOT EXISTS application_packet_items (
            item_id INTEGER PRIMARY KEY AUTOINCREMENT,
            packet_id TEXT NOT NULL,
            normalized_term TEXT NOT NULL,
            requirement_type TEXT NOT NULL,
            evidence_status TEXT NOT NULL
                CHECK(evidence_status IN ('supported', 'related', 'missing')),
            evidence_excerpt TEXT NOT NULL DEFAULT '',
            confirmed INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL,
            UNIQUE(packet_id, normalized_term),
            FOREIGN KEY(packet_id) REFERENCES application_packets(packet_id)
                ON DELETE CASCADE
        )
    """,
}

_MISSING_COLUMNS = {
    "seen_jobs": {
        "description": "TEXT",
        "notification_payload": "TEXT",
        "notified_at": "TIMESTAMP",
        "expired_at": "TIMESTAMP",
        "is_active": "INTEGER NOT NULL DEFAULT 1",
        "normalized_company": "TEXT",
    },
    "applications": {
        "notes": "TEXT NOT NULL DEFAULT ''",
        "next_follow_up_at": "TEXT",
        "interview_at": "TEXT",
        "resume_version": "TEXT",
        "cover_letter_version": "TEXT",
        "description_snapshot": "TEXT",
        "updated_at": "TEXT",
        "channel": "TEXT",
        "rejection_reason": "TEXT",
        "submitted_at": "TEXT",
        "packet_id": "TEXT",
    },
    "application_packets": {
        "resume_hash": "TEXT",
        "resume_path": "TEXT",
        "resume_checks": "TEXT",
    },
    "documents": {"resume_set_at": "TEXT"},
    "application_queue": {
        "claim_token": "TEXT",
        "submission_started_at": "TEXT",
    },
    "application_attempts": {
        "screenshot_path": "TEXT",
        "trace_path": "TEXT",
        "error_ref": "TEXT",
    },
    "provider_state": {
        "consecutive_failures": "INTEGER NOT NULL DEFAULT 0",
        "failure_alert_sent": "INTEGER NOT NULL DEFAULT 0",
        "consecutive_empty_results": "INTEGER NOT NULL DEFAULT 0",
        "consecutive_empty_runs": "INTEGER NOT NULL DEFAULT 0",
        "alert_state": "TEXT NOT NULL DEFAULT 'healthy'",
    },
    "scrape_runs": {"health_alert_sent": "INTEGER NOT NULL DEFAULT 0"},
}


def _columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {
        str(row[1])
        for row in connection.execute(f"PRAGMA table_info({table})")
    }


def _is_current(connection: sqlite3.Connection) -> bool:
    try:
        row = connection.execute("SELECT MAX(version) FROM schema_version").fetchone()
    except sqlite3.OperationalError:
        return False
    return row[0] is not None and int(row[0]) >= SCHEMA_VERSION


def migrate(connection: sqlite3.Connection) -> None:
    """Create current tables and add compatible columns to older databases."""
    # Migrating takes the write lock, so readers would wait for a busy run.
    if _is_current(connection):
        return
    for statement in _TABLES.values():
        connection.execute(statement)
    for table, columns in _MISSING_COLUMNS.items():
        existing = _columns(connection, table)
        for name, definition in columns.items():
            if name not in existing:
                connection.execute(
                    f"ALTER TABLE {table} ADD COLUMN {name} {definition}"
                )
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_application_queue_due
        ON application_queue(status, available_at, priority DESC)
        """
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_market_jobs_today "
        "ON market_jobs(country_eligible, required_experience, action_priority DESC)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_market_jobs_seen "
        "ON market_jobs(last_seen_at, role_family)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_market_jobs_inbox "
        "ON market_jobs(country_eligible,julianday(first_seen_at),"
        "first_seen_at,job_id,site) WHERE matched=1 AND country_eligible=1"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_job_sightings_observed "
        "ON job_sightings(observed_at, job_id)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_job_requirements_term "
        "ON job_requirements(normalized_term, requirement_type)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_job_imports_job ON job_imports(job_id)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_application_events_stage "
        "ON application_events(new_status, occurred_at)"
    )
    connection.execute(
        "UPDATE applications SET status = CASE status "
        "WHEN 'applied' THEN 'submitted' "
        "WHEN 'screening' THEN 'recruiter_screen' "
        "WHEN 'interview' THEN 'technical_interview' ELSE status END"
    )
    connection.execute(
        """
        CREATE INDEX IF NOT EXISTS idx_application_attempts_job
        ON application_attempts(job_id, attempt_number)
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_version (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL
        )
        """
    )
    connection.execute(
        "INSERT OR IGNORE INTO schema_version(version, applied_at) "
        "VALUES (?, CURRENT_TIMESTAMP)",
        (SCHEMA_VERSION,),
    )


def connect(path: Path, *, read_only: bool = False) -> sqlite3.Connection:
    """Open SQLite with safe concurrency defaults and current schema."""
    if read_only:
        connection = sqlite3.connect(
            f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=10
        )
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path, timeout=10)
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 10000")
    if not read_only:
        if os.environ.get("JOB_RADAR_SQLITE_WAL", "1") != "0":
            try:
                connection.execute("PRAGMA journal_mode = WAL")
            except sqlite3.OperationalError:
                # ponytail: keep SQLite's native fallback for filesystems that cannot create WAL sidecars.
                pass
        connection.execute("PRAGMA synchronous = NORMAL")
        migrate(connection)
        connection.commit()
    return connection


def integrity_check(path: Path) -> str:
    """Return SQLite's integrity-check result."""
    connection = connect(path, read_only=True)
    try:
        result = connection.execute("PRAGMA integrity_check").fetchone()
        return str(result[0] if result else "unknown")
    finally:
        connection.close()
