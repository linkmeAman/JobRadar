"""Tests for recoverable SQLite backups."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from job_radar import backup
from job_radar.backup import backup_database, restore_database


class BackupTests(unittest.TestCase):
    def test_backup_copies_sqlite_state_and_prunes_old_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "jobs.db"
            destination = root / "backups"
            connection = sqlite3.connect(source)
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, title TEXT)")
            connection.execute("INSERT INTO jobs (title) VALUES ('Backend Engineer')")
            connection.commit()
            connection.close()

            old = destination / "jobs-old.db"
            destination.mkdir()
            old.write_bytes(b"old")
            old.touch()
            old_timestamp = datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp()
            import os

            os.utime(old, (old_timestamp, old_timestamp))

            target = backup_database(
                destination,
                retention_days=14,
                source=source,
                now=datetime(2026, 7, 27, tzinfo=timezone.utc),
            )
            self.assertTrue(target.exists())
            self.assertFalse(old.exists())
            # Backups hold application history; they must stay private even
            # when the process umask would normally create group-readable files.
            import stat

            self.assertEqual(
                [path.name for path in destination.iterdir()], [target.name]
            )
            mode = stat.S_IMODE(target.stat().st_mode)
            self.assertEqual(mode, 0o600)
            copy = sqlite3.connect(target)
            self.assertEqual(
                copy.execute("SELECT title FROM jobs").fetchone()[0],
                "Backend Engineer",
            )
            copy.close()

    def test_restore_database_verifies_and_replaces_target(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "source.db"
            backup = root / "backup.db"
            target = root / "target.db"
            for path, title in ((source, "Original"), (target, "Old")):
                connection = sqlite3.connect(path)
                connection.execute("CREATE TABLE jobs (title TEXT)")
                connection.execute("INSERT INTO jobs VALUES (?)", (title,))
                connection.commit()
                connection.close()
            backup_database(root, source=source, now=datetime(2026, 7, 27, tzinfo=timezone.utc))
            created = next(root.glob("jobs-*.db"))
            created.replace(backup)

            restored = restore_database(backup, target)

            self.assertEqual(restored, target)
            connection = sqlite3.connect(target)
            self.assertEqual(connection.execute("SELECT title FROM jobs").fetchone()[0], "Original")
            connection.close()


@pytest.mark.parametrize("enabled", [True, False])
def test_backup_cli_uses_merged_config(tmp_path, enabled):
    config = tmp_path / "settings.yaml"
    config.write_text(
        "backups:\n  path: base-backups\n  retention_days: 5\n", encoding="utf-8"
    )
    config.with_name("settings.local.yaml").write_text(
        f"backups:\n  path: local-backups\n  enabled: {str(enabled).lower()}\n",
        encoding="utf-8",
    )
    with (
        patch("sys.argv", ["backup", "--config", str(config)]),
        patch.object(backup, "backup_database") as create,
        patch("builtins.print"),
    ):
        backup.main()
    if enabled:
        create.assert_called_once_with(Path("local-backups"), 5)
    else:
        create.assert_not_called()


def test_backup_cli_missing_config_keeps_defaults(tmp_path):
    config = tmp_path / "missing.yaml"
    config.with_name("missing.local.yaml").write_text(
        "backups:\n  enabled: false\n", encoding="utf-8"
    )
    with (
        patch("sys.argv", ["backup", "--config", str(config)]),
        patch.object(backup, "backup_database") as create,
        patch("builtins.print"),
    ):
        backup.main()
    create.assert_called_once_with(Path("data/backups"), 14)
