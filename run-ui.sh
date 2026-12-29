#!/bin/bash
# Wrapper to run Job Radar UI server with the project's virtual environment.

CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")" || exit
export PATH="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"

exec .venv/bin/python -m job_radar.web.server
