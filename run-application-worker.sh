#!/bin/bash
# Wrapper to run the durable Job Radar application worker.

cd -- "$(dirname -- "${BASH_SOURCE[0]}")" || exit

exec .venv/bin/python -m job_radar.application_worker
