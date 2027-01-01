"""Offline checks for persistent alert switches and Telegram controls."""

from __future__ import annotations

import importlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from threading import Barrier

import pytest

from job_radar import application_tracker, dedupe, emailer, job_alerts, storage


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setattr(dedupe, "DATABASE_PATH", tmp_path / "jobs.db")
    monkeypatch.setattr(emailer, "configured", lambda: True)
    return dedupe.DATABASE_PATH


def test_default_read_does_not_create_database(database):
    assert job_alerts.state() == {"telegram": True, "email": True}
    assert not database.exists()


def test_switches_persist_and_reads_do_not_write(database, monkeypatch):
    job_alerts.turn("telegram", False)
    importlib.reload(job_alerts)
    assert job_alerts.state() == {"telegram": False, "email": True}
    job_alerts.turn("email", False)
    job_alerts.turn("telegram", True)
    connect = storage.connect
    statements = []

    def read_only(path, *, read_only=False):
        assert read_only
        connection = connect(path, read_only=True)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(storage, "connect", read_only)
    assert job_alerts.state() == {"telegram": True, "email": False}
    assert all(statement.startswith("SELECT") for statement in statements)


@pytest.mark.parametrize("value", [
    "broken", "null", "true", "1", '"email"', '{}', '["unknown"]',
    '["email", 1]', '["telegram", {}]',
])
def test_malformed_value_means_both_on(database, value):
    with closing(storage.connect(database)) as connection, connection:
        connection.execute("INSERT INTO runtime_state VALUES (?,?)", (
            "job_alerts_off", value,
        ))
    assert job_alerts.state() == {"telegram": True, "email": True}
    job_alerts.turn("email", False)
    assert job_alerts.state() == {"telegram": True, "email": False}


def test_old_database_is_on_and_an_unreadable_one_is_reported(database, monkeypatch):
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("SELECT name FROM sqlite_master").fetchall() == []
    assert job_alerts.state() == {"telegram": True, "email": True}
    with closing(sqlite3.connect(database)) as connection:
        assert connection.execute("SELECT name FROM sqlite_master").fetchall() == []

    def unavailable(*args, **kwargs):
        raise sqlite3.OperationalError("unavailable")

    monkeypatch.setattr(storage, "connect", unavailable)
    with pytest.raises(sqlite3.OperationalError):
        job_alerts.state()


@pytest.mark.parametrize("channel,on", [
    ("other", True), (None, True), ([], True), ("Telegram", True),
    ("email", 1), ("email", "false"), ("email", None),
])
def test_invalid_turn_does_not_write(database, channel, on):
    with pytest.raises(ValueError):
        job_alerts.turn(channel, on)
    assert not database.exists()


def test_concurrent_turns_preserve_both_changes(database, monkeypatch):
    job_alerts.turn("telegram", True)
    connect = storage.connect
    statements = []

    def traced(*args, **kwargs):
        connection = connect(*args, **kwargs)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(storage, "connect", traced)
    with ThreadPoolExecutor(max_workers=2) as executor:
        for on in (False, True, False):
            barrier = Barrier(2)

            def change(channel):
                barrier.wait(timeout=5)
                job_alerts.turn(channel, on)

            list(executor.map(change, ("telegram", "email")))
            assert job_alerts.state() == {"telegram": on, "email": on}
    assert statements.count("BEGIN IMMEDIATE") == 6
    with closing(connect(database, read_only=True)) as connection:
        stored = connection.execute(
            "SELECT value FROM runtime_state WHERE key='job_alerts_off'"
        ).fetchone()[0]
    assert json.loads(stored) == ["email", "telegram"]


@pytest.mark.parametrize("command,expected", [
    ("/alerts", (True, True)),
    ("/alerts OFF", (False, False)),
    ("/AlErTs@InventedBot TeLeGrAm oFf", (False, True)),
    ("/alerts email off", (True, False)),
])
def test_alert_commands(database, command, expected):
    reply = application_tracker._command_reply(command)
    assert job_alerts.state() == dict(zip(("telegram", "email"), expected))
    for channel, on in zip(("Telegram", "Email"), expected):
        assert f"{channel} job alerts: {'on' if on else 'off'}" in reply
    assert "/alerts" in application_tracker._command_reply("/help")


def test_commands_work_while_paused_and_report_missing_email(database, monkeypatch):
    monkeypatch.setattr(emailer, "configured", lambda: False)
    application_tracker._command_reply("/alerts off")
    reply = application_tracker._command_reply("/alerts telegram ON")
    assert "Telegram job alerts: on" in reply
    assert "Email job alerts: off" in reply
    assert "Email is not set up" in reply
    assert "Email job alerts: on" in application_tracker._command_reply("/alerts on")


@pytest.mark.parametrize("arguments", [
    "yes", "email", "other off", "email yes", "off extra", "email on extra",
])
def test_bad_command_arguments_do_not_change_switches(database, arguments):
    assert "Usage:" in application_tracker._command_reply(f"/alerts {arguments}")
    assert not database.exists()


def test_command_write_failure_gets_a_reply(database, monkeypatch):
    def busy(*args):
        raise sqlite3.OperationalError("busy")

    monkeypatch.setattr(job_alerts, "turn", busy)
    assert "busy" in application_tracker._command_reply("/alerts off")


def test_paused_telegram_still_replies_only_to_owner(database, monkeypatch):
    job_alerts.turn("telegram", False)
    job_alerts.turn("email", False)
    notifier = application_tracker.notifier
    monkeypatch.setattr(notifier, "get_credentials", lambda: ("invented-token", "101"))
    updates = [
        {"update_id": index, "message": {"chat": {"id": chat}, "text": text}}
        for index, (chat, text) in enumerate([
            (202, "/alerts on"), (101, "/alerts"), (101, "/alerts telegram ON"),
        ])
    ]
    monkeypatch.setattr(notifier, "fetch_updates", lambda **kwargs: updates)
    replies = []
    monkeypatch.setattr(notifier, "send_text", replies.append)
    assert application_tracker.process_telegram_commands() == 2
    assert "Telegram job alerts: off" in replies[0]
    assert "Telegram job alerts: on" in replies[1]
    assert job_alerts.state() == {"telegram": True, "email": False}
