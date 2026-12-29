#!/bin/bash
# Wrapper to run Job Radar scraper with the project's virtual environment.

CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" || exit

exec .venv/bin/python -m job_radar.main
