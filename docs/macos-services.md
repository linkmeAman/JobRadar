# macOS service quick reference

Job Radar uses three per-user LaunchAgents. Run these commands as the same macOS
user that owns the project; `sudo` is not required.

| Label | Role | Healthy idle state |
|---|---|---|
| `com.job-radar.ui` | Local web UI on port 8765 | `state = running` |
| `com.job-radar.application-worker` | Telegram commands, job imports, run watchdog, and enabled automatic applications | `state = running` |
| `com.job-radar.scraper` | Scheduled job scraper | `state = not running`, last exit code `0` |

## Restart all services

```bash
cd /Users/tr/Documents/radar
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

The installed definitions should be in `/Users/tr/Library/LaunchAgents/`.
Bootstrap the missing definition in the per-user GUI domain:

```bash
launchctl bootstrap "gui/$(id -u)" \
  "/Users/tr/Library/LaunchAgents/com.job-radar.ui.plist"
```

Replace the filename with `com.job-radar.scraper.plist` or
`com.job-radar.application-worker.plist` as needed. The versioned definitions
are in `deploy/macos/`. After changing a plist, copy the updated file to
`/Users/tr/Library/LaunchAgents/` before bootstrapping it again.

If the scraper exits with code `1`, inspect its stderr log first. A common cause
is a missing resume PDF or a Docker-only path such as `/app/resumes/...` in
`JOB_RADAR_RESUME_PATHS`. The scraper must point to real local PDF files.
