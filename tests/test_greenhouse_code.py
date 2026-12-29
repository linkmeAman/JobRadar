"""Security codes are read only from fresh, authenticated Greenhouse mail."""

from contextlib import contextmanager
from datetime import datetime, timezone
from email.message import EmailMessage
from itertools import count
from unittest.mock import Mock

import pytest

from job_radar.sources import mail_alerts

AFTER = datetime(2026, 12, 29, 8, tzinfo=timezone.utc)


def message(
    sender="verify@greenhouse.io",
    text=(
        "Copy and paste this code into the security code field on your application: "
        "aB3dE6gH. After you enter the code, resubmit your application."
    ),
    authenticated=True,
):
    mail = EmailMessage()
    mail["From"] = sender
    mail["To"] = "Asha Example <asha@example.com>"
    mail["Subject"] = "Verification code"
    if authenticated:
        domain = sender.rpartition("@")[2]
        mail["Authentication-Results"] = (
            f"mx.google.com; dmarc=pass header.from={domain}"
        )
    mail.set_content(text)
    return mail.as_bytes()


@pytest.fixture
def mailbox(monkeypatch):
    connection = Mock()
    connection.host = mail_alerts.DEFAULT_HOST
    connection.messages = {1: message()}
    connection.stamps = {1: b"29-Dec-2026 08:00:01 +0000"}

    def uid(operation, identity, query):
        if query == "(RFC822.SIZE)":
            return "OK", [b"1 (RFC822.SIZE 1000)"]
        assert query == "(INTERNALDATE BODY.PEEK[])"
        number = int(identity)
        return "OK", [
            (
                b'1 (INTERNALDATE "' + connection.stamps[number] + b'")',
                connection.messages[number],
            )
        ]

    connection.uid.side_effect = uid

    @contextmanager
    def opened(timeout):
        assert timeout <= 10
        yield connection, connection.host, "unused"

    monkeypatch.setattr(mail_alerts, "_mailbox", opened)
    monkeypatch.setattr(
        mail_alerts, "_search", lambda box, criteria: list(box.messages)
    )
    monkeypatch.setattr(mail_alerts.time, "monotonic", Mock(side_effect=count()))
    monkeypatch.setattr(mail_alerts.time, "sleep", lambda seconds: None)
    return connection


def test_fresh_code_is_returned_without_checkpoint_or_read_flag(mailbox):
    assert mail_alerts.greenhouse_code(AFTER) == "aB3dE6gH"
    assert mailbox.uid.call_args.args[-1] == "(INTERNALDATE BODY.PEEK[])"


@pytest.mark.parametrize(
    "sender,authenticated",
    [
        ("verify@greenhouse.io.attacker.example", True),
        ("verify@evilgreenhouse.io", True),
        ("verify@lever.co", True),
        ("verify@greenhouse.io", False),
    ],
)
def test_sender_domain_and_authentication_are_checked(mailbox, sender, authenticated):
    mailbox.messages[1] = message(sender=sender, authenticated=authenticated)
    assert mail_alerts.greenhouse_code(AFTER) is None


def test_greenhouse_subdomain_is_accepted(mailbox):
    mailbox.messages[1] = message(sender="verify@notifications.greenhouse-mail.io")
    assert mail_alerts.greenhouse_code(AFTER) == "aB3dE6gH"


@pytest.mark.parametrize("host", ["imap.example.com", "imap.gmail.com.example.com"])
def test_code_requires_gmail_host(mailbox, host):
    mailbox.host = host
    mailbox.messages[1] = message(authenticated=False)
    assert mail_alerts.greenhouse_code(AFTER) is None
    mailbox.uid.assert_not_called()


@pytest.mark.parametrize("authenticated", [True, False])
def test_gmail_host_is_normalized_before_authentication(mailbox, authenticated):
    mailbox.host = " IMAP.GMAIL.COM. "
    mailbox.messages[1] = message(authenticated=authenticated)
    expected = "aB3dE6gH" if authenticated else None
    assert mail_alerts.greenhouse_code(AFTER) == expected


def test_dmarc_pass_cannot_borrow_from_another_clause(mailbox):
    parsed = mail_alerts._parse(message())
    parsed.replace_header(
        "Authentication-Results",
        "mx.google.com; dmarc=pass header.from=example.com; "
        "spf=pass header.from=greenhouse.io",
    )
    mailbox.messages[1] = parsed.as_bytes()
    assert mail_alerts.greenhouse_code(AFTER) is None
    parsed.replace_header(
        "Authentication-Results",
        "mx.google.com; dmarc=pass; spf=pass header.from=greenhouse.io",
    )
    mailbox.messages[1] = parsed.as_bytes()
    assert mail_alerts.greenhouse_code(AFTER) is None


def test_other_hosts_keep_existing_alert_authentication():
    parsed = mail_alerts._parse(message(authenticated=False))
    assert mail_alerts._authentic(parsed, "imap.example.com")


def test_old_and_unlabelled_numbers_are_not_codes(mailbox):
    mailbox.stamps[1] = b"29-Dec-2026 07:59:59 +0000"
    assert mail_alerts.greenhouse_code(AFTER) is None


def test_multiple_codes_are_not_guessed(mailbox):
    mailbox.messages[1] = message(text="Code: aB3dE6gH. Security code: iJ7kL8mN.")
    assert mail_alerts.greenhouse_code(AFTER) is None


def test_newest_code_wins(mailbox):
    mailbox.messages[2] = message(text="Security code: iJ7kL8mN")
    mailbox.stamps[2] = b"29-Dec-2026 08:00:02 +0000"
    assert mail_alerts.greenhouse_code(AFTER) == "iJ7kL8mN"


def test_inaccessible_mailbox_returns_none(monkeypatch):
    monkeypatch.setattr(mail_alerts, "_mailbox", Mock(side_effect=RuntimeError))
    assert mail_alerts.greenhouse_code(AFTER) is None


def test_polling_can_find_a_later_message(mailbox, monkeypatch):
    searches = Mock(side_effect=[[], [1]])
    monkeypatch.setattr(mail_alerts, "_search", searches)
    assert mail_alerts.greenhouse_code(AFTER) == "aB3dE6gH"
    assert searches.call_count == 2


def test_polling_stops_at_deadline_and_bounds_logout(mailbox):
    mailbox.messages.clear()
    assert mail_alerts.greenhouse_code(AFTER) is None
    assert mailbox.sock.settimeout.call_args.args[0] == 0.001


def test_unlabelled_numbers_are_not_codes(mailbox):
    mailbox.messages[1] = message(text="Your application number is 12345678")
    parsed = mail_alerts._parse(mailbox.messages[1])
    parsed.replace_header("Subject", "Application number")
    mailbox.messages[1] = parsed.as_bytes()
    assert mail_alerts.greenhouse_code(AFTER) is None


@pytest.mark.parametrize(
    "token",
    ["12345678", "abCdefgh", "ABCDEFGH", "a1cdefgh"],
)
def test_exactly_eight_ascii_characters_with_digit_or_inner_capital(mailbox, token):
    mailbox.messages[1] = message(text=f"Security code: {token}.")
    assert mail_alerts.greenhouse_code(AFTER) == token


@pytest.mark.parametrize(
    "token",
    [
        "123456", "1234567", "123456789", "aB3dE6gHi", "security", "Greenhou",
        "abcdefgh", "aB3dE6g_", "aB3dE6gé", "aB3dE6gHé", "éaB3dE6gH",
        "１２３４５６７８",
    ],
)
def test_invalid_tokens_are_not_codes(mailbox, token):
    mailbox.messages[1] = message(text=f"Security code: {token}.")
    assert mail_alerts.greenhouse_code(AFTER) is None


def test_repeated_token_is_ambiguous(mailbox):
    mailbox.messages[1] = message(text="Security code: aB3dE6gH. Repeat: aB3dE6gH.")
    assert mail_alerts.greenhouse_code(AFTER) is None


def test_token_before_word_code_is_not_accepted(mailbox):
    parsed = mail_alerts._parse(message(text="aB3dE6gH is your code."))
    parsed.replace_header("Subject", "Application verification")
    mailbox.messages[1] = parsed.as_bytes()
    assert mail_alerts.greenhouse_code(AFTER) is None


def test_mail_in_the_clicks_second_is_accepted(mailbox):
    mailbox.stamps[1] = b"29-Dec-2026 08:00:00 +0000"
    assert mail_alerts.greenhouse_code(AFTER.replace(microsecond=900000)) == "aB3dE6gH"
