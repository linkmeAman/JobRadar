#!/bin/bash
# Wrapper to run Job Radar UI server with the project's virtual environment.

cd /Users/tr/Documents/radar
export HOME="/Users/tr"

source /Users/tr/Documents/radar/.venv/bin/activate

exec python -m job_radar.web.server
