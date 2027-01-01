"""Persistent, independent switches for messages about found jobs."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing

from . import dedupe, storage

_KEY = "job_alerts_off"
CHANNELS = ("telegram", "email")


def _off(connection: sqlite3.Connection) -> set[str]:
    row = connection.execute(
        "SELECT value FROM runtime_state WHERE key=?", (_KEY,)
    ).fetchone()
    try:
        value = json.loads(row[0]) if row else []
    except (ValueError, TypeError):
        return set()
    if not isinstance(value, list) or any(item not in CHANNELS for item in value):
        return set()
    return set(value)


def state() -> dict[str, bool]:
    """Read without creating state; raise when the switches cannot be read."""
    off = set()
    if dedupe.DATABASE_PATH.exists():
        with closing(storage.connect(dedupe.DATABASE_PATH, read_only=True)) as conn:
            try:
                off = _off(conn)
            except sqlite3.OperationalError as exc:
                if "no such table" not in str(exc):  # Never set: both are on.
                    raise
    return {channel: channel not in off for channel in CHANNELS}


def turn(channel: str | tuple[str, str], on: bool) -> None:
    """Change one channel, or CHANNELS at once, keeping concurrent changes."""
    if channel not in (*CHANNELS, CHANNELS) or type(on) is not bool:
        raise ValueError("channel must be telegram or email; on must be true or false")
    with closing(storage.connect(dedupe.DATABASE_PATH)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        off = _off(conn)
        chosen = {channel} if isinstance(channel, str) else set(channel)
        off = off - chosen if on else off | chosen
        conn.execute(
            """INSERT INTO runtime_state(key,value) VALUES (?,?)
               ON CONFLICT(key) DO UPDATE SET value=excluded.value""",
            (_KEY, json.dumps(sorted(off))),
        )
