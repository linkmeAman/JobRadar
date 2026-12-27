"""Long-running worker for the durable autonomous application queue."""

from __future__ import annotations

import logging
import os
import sqlite3
import threading
import time

from . import application_tracker, auto_apply, environment, job_import, scrape_state
from .main import _alert_once, load_config, worker_heartbeat_path

STALE_SECONDS = 2 * 60 * 60


class RunWatchdog:
    """Notice when scheduled searches stop completing, for whatever reason."""

    def __init__(self) -> None:
        self.latest: int | None = None
        self.changed_at = time.monotonic()

    def check(self) -> None:
        try:
            worker_heartbeat_path().touch()
            latest = scrape_state.latest_completed_run()
        except (OSError, sqlite3.Error) as exc:
            # An unreadable database must let the alarm come, not prevent it.
            logging.error("run_watchdog=failed error=%s", type(exc).__name__)
            latest = self.latest
        if latest != self.latest:
            self.latest, self.changed_at = latest, time.monotonic()
        # macOS pauses the monotonic clock during sleep, so only awake time counts.
        elif time.monotonic() - self.changed_at > STALE_SECONDS:
            _alert_once("stale", "No job search has completed for 2 hours.")


def run_forever() -> None:
    environment.load_env_file()
    poll_seconds = max(
        5, int(os.environ.get("JOB_RADAR_APPLICATION_POLL_SECONDS", "30"))
    )
    logging.info("application_worker=started poll_seconds=%d", poll_seconds)
    # Its own thread: reading a picture must not hold up the buttons.
    threading.Thread(
        target=job_import.run_telegram_imports, name="telegram-imports", daemon=True
    ).start()
    watchdog = RunWatchdog()
    while True:
        try:
            watchdog.check()
            config = load_config()
            settings = dict(config.get("applications", {}))
            settings["resume"] = config.get("resume", {})
            if settings.get("enabled"):
                try:
                    commands = application_tracker.process_telegram_commands()
                    if commands:
                        logging.info("application_commands=%d", commands)
                except (RuntimeError, ValueError, sqlite3.Error) as exc:
                    logging.error("application_commands=failed error=%s", exc)
            processed = auto_apply.process_one(settings)
            if processed:
                logging.info(
                    "application_worker=processed job_id=%s status=%s attempts=%s",
                    str(processed["job_id"])[:12],
                    processed["status"],
                    processed["attempts"],
                )
                continue
        except Exception:
            logging.exception("application_worker=failed")
        time.sleep(poll_seconds)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    run_forever()


if __name__ == "__main__":
    main()
