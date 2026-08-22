#!/bin/bash
# Wrapper to run the durable Job Radar application worker.

cd /Users/tr/Documents/radar
export HOME="/Users/tr"

source /Users/tr/Documents/radar/.venv/bin/activate

exec python -m job_radar.application_worker
