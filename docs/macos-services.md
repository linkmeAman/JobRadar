# macOS service quick reference

Job Radar uses three per-user LaunchAgents. Run these commands as the same macOS
user that owns the project; `sudo` is not required.

| Label | Role | Healthy idle state |
|---|---|---|
| `com.job-radar.ui` | Local web UI on port 8765 | `state = running` |
| `com.job-radar.application-worker` | Telegram commands, job imports, run watchdog, and enabled automatic applications | `state = running` |
| `com.job-radar.scraper` | Scheduled job scraper | `state = not running`, last exit code `0` |

## Install or update services

After [setting up your copy](../README.md#set-up-your-own-copy), run:

```bash
cd /path/to/JobRadar
deploy/macos/install.sh
```

The installer fills `__PROJECT__` and `__HOME__` in the versioned templates,
validates each filled plist, writes it atomically to `~/Library/LaunchAgents/`,
and reloads all three services. It requires macOS, `.venv`, and `.env`.
To inspect filled files without installing or reloading anything (also on
other systems), use `deploy/macos/install.sh --print /path/to/preview`.

## Restart all services

```bash
cd /path/to/JobRadar
for service_label in \
  com.job-radar.ui \
  com.job-radar.scraper \
  com.job-radar.application-worker; do
  launchctl kickstart -k "gui/$(id -u)/$service_label"
done
```

The scraper runs to completion and then exits normally. It starts again at its
configured 15-minute interval. The UI and application worker remain running.
Run this after any code change that affects Telegram buttons, callbacks, or
message formatting so the LaunchAgents load the new Python modules.

## Check status

```bash
for service_label in \
  com.job-radar.ui \
  com.job-radar.scraper \
  com.job-radar.application-worker; do
  echo "--- $service_label ---"
  launchctl print "gui/$(id -u)/$service_label" \
    | rg 'state =|pid =|last exit code|job state'
done
```

For the UI, confirm the health endpoint:

```bash
curl -fsS http://127.0.0.1:8765/health
```

## View logs

```bash
tail -f data/ui-stdout.log data/ui-stderr.log
tail -f data/scraper-stdout.log data/scraper-stderr.log
tail -f data/application-worker-stdout.log data/application-worker-stderr.log
```

## If a service is not loaded

Run `deploy/macos/install.sh` again to render and reload the definitions in
`~/Library/LaunchAgents/`. Re-run it after changing a template or moving the
repository; do not copy the placeholder templates directly into LaunchAgents.

If the scraper exits with code `1`, inspect its stderr log first. A common cause
is a missing resume PDF or a Docker-only path such as `/app/resumes/...` in
`JOB_RADAR_RESUME_PATHS`. The scraper must point to real local PDF files.
