#!/bin/bash
set -euo pipefail

project=$(CDPATH= cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.." && pwd)
install=0
if [[ $# -eq 2 && $1 == --print && -n $2 ]]; then
    destination=$2
elif [[ $# -eq 0 ]]; then
    if [[ $(uname -s) != Darwin ]]; then
        echo "Installing LaunchAgents requires macOS; use --print <dir> to preview." >&2
        exit 1
    fi
    destination="$HOME/Library/LaunchAgents"
    install=1
else
    echo "Usage: deploy/macos/install.sh [--print <dir>]" >&2
    exit 1
fi

if [[ ! -x "$project/.venv/bin/python" ]]; then
    echo "Missing .venv/bin/python; create the project virtual environment first." >&2
    exit 1
fi
if [[ ! -f "$project/.env" ]]; then
    echo "Missing .env; copy .env.example to .env and configure it first." >&2
    exit 1
fi

mkdir -p -- "$destination"
staging=$(mktemp -d -- "$destination/.job-radar.XXXXXX")
trap 'rm -rf -- "$staging"' EXIT
"$project/.venv/bin/python" - "$project" "$HOME" "$staging" <<'PY'
from pathlib import Path
import plistlib
import re
import sys
from xml.sax.saxutils import escape

project, home, staging = sys.argv[1:]
values = {"__PROJECT__": project, "__HOME__": home}
for template in sorted((Path(project) / "deploy/macos").glob("*.plist")):
    rendered = re.sub(
        r"__PROJECT__|__HOME__",
        lambda match: escape(values[match[0]], {'"': "&quot;", "'": "&apos;"}),
        template.read_text(),
    )
    plistlib.loads(rendered.encode())
    (Path(staging) / template.name).write_text(rendered)
PY

if [[ $install -eq 1 ]]; then
    for plist in "$staging"/*.plist; do
        plutil -lint "$plist"
    done
    mkdir -p -- "$project/data"
    domain="gui/$(id -u)"
    if ! launchctl print "$domain" >/dev/null 2>&1; then
        echo "Log in to the Mac's desktop first; nothing was changed." >&2
        exit 1
    fi
fi
for plist in "$staging"/*.plist; do
    mv -f -- "$plist" "$destination/$(basename "$plist")"
done

if [[ $install -eq 1 ]]; then
    failed=0
    for template in "$project"/deploy/macos/*.plist; do
        label=$(basename "$template" .plist)
        plist="$destination/$label.plist"
        if launchctl bootout "$domain/$label" 2>"$staging/bootout-error"; then
            :
        elif ! grep -Eiq 'No such process|Could not find (specified )?service|not loaded' \
            "$staging/bootout-error"; then
            echo "Could not unload $label:" >&2
            cat "$staging/bootout-error" >&2
            failed=1
            continue
        fi
        # bootout returns before the old service is gone; bootstrap fails until then.
        for attempt in 1 2 3 4 5 6 7 8 9 10; do
            launchctl bootstrap "$domain" "$plist" 2>"$staging/bootstrap-error" && break
            if [[ $attempt -eq 10 ]]; then
                echo "Could not start $label:" >&2
                cat "$staging/bootstrap-error" >&2
                failed=1
            fi
            sleep 1
        done
    done
    exit "$failed"
fi
