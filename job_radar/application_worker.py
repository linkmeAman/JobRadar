"""Long-running worker for the durable autonomous application queue."""

from __future__ import annotations

import logging
import os
import time

from . import auto_apply, environment
from .main import load_config


def run_forever() -> None:
    environment.load_env_file()
    poll_seconds = max(
        5, int(os.environ.get("JOB_RADAR_APPLICATION_POLL_SECONDS", "30"))
    )
    logging.info("application_worker=started poll_seconds=%d", poll_seconds)
    while True:
        try:
            config = load_config()
            settings = dict(config.get("applications", {}))
            settings["resume"] = config.get("resume", {})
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
