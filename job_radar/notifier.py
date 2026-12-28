"""Telegram Bot API notifications for new Job Radar listings."""

from __future__ import annotations

import json
import math
import os
import re
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

import pandas as pd
import requests

from . import contacts, opportunity
from .environment import load_env_file

TELEGRAM_API_URL = "https://api.telegram.org/bot{token}/sendMessage"
TELEGRAM_UPDATES_URL = "https://api.telegram.org/bot{token}/getUpdates"
TELEGRAM_FILE_INFO_URL = "https://api.telegram.org/bot{token}/getFile"
TELEGRAM_FILE_URL = "https://api.telegram.org/file/bot{token}/{path}"
MAX_DOWNLOAD_BYTES = 20 * 1024 * 1024
TELEGRAM_DOCUMENT_URL = "https://api.telegram.org/bot{token}/sendDocument"
TELEGRAM_CALLBACK_URL = "https://api.telegram.org/bot{token}/answerCallbackQuery"
SEND_DELAY_SECONDS = 0.3
# Telegram refuses more than 4096, where an emoji counts as two.
MAX_TEXT_LENGTH = 4000
MAX_SEND_ATTEMPTS = 3
RETRY_BACKOFF_SECONDS = 1.0
# Unsent jobs stay pending, so a long pause is left to the next run.
MAX_RETRY_SECONDS = 60.0
_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}
_BOT_TOKEN_PATTERN = re.compile(r"^\d+:[A-Za-z0-9_-]+$")
_CHAT_ID_PATTERN = re.compile(r"^-?\d+$")


def get_credentials() -> tuple[str, str]:
    """Read and validate Telegram credentials without exposing their values."""
    load_env_file()
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

    if not token or not chat_id:
        raise RuntimeError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set")
    if not _BOT_TOKEN_PATTERN.fullmatch(token):
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN is invalid. Copy the complete BotFather token "
            "in the form <numeric_bot_id>:<secret>."
        )
    if not _CHAT_ID_PATTERN.fullmatch(chat_id):
        raise RuntimeError("TELEGRAM_CHAT_ID must be a numeric Telegram chat ID")

    return token, chat_id


def validate_delivery_target() -> None:
    """Confirm the configured chat is reachable before a scrape starts."""
    token, chat_id = get_credentials()
    try:
        response = requests.get(
            f"https://api.telegram.org/bot{token}/getMe", timeout=20
        )
        response.raise_for_status()
        bot = response.json()
    except (requests.RequestException, ValueError):
        raise RuntimeError("Telegram could not validate TELEGRAM_BOT_TOKEN") from None

    if bot.get("ok") is not True:
        raise RuntimeError("Telegram rejected TELEGRAM_BOT_TOKEN")
    if str(bot["result"]["id"]) == chat_id:
        raise RuntimeError(
            "TELEGRAM_CHAT_ID is the bot's own ID. Set it to the chat.id from "
            "a message you send to the bot, not the id returned by getMe."
        )

    try:
        response = requests.get(
            f"https://api.telegram.org/bot{token}/getChat",
            params={"chat_id": chat_id},
            timeout=20,
        )
        response.raise_for_status()
        chat = response.json()
    except (requests.RequestException, ValueError):
        raise RuntimeError(
            "Telegram could not access TELEGRAM_CHAT_ID. Open the bot, send /start, "
            "then use that conversation's chat.id from getUpdates."
        ) from None

    if chat.get("ok") is not True:
        raise RuntimeError(
            "Telegram could not access TELEGRAM_CHAT_ID. Open the bot, send /start, "
            "then use that conversation's chat.id from getUpdates."
        )


def _is_present(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, float) and math.isnan(value):
        return False
    return not pd.isna(value)


def _value(row: pd.Series, field: str) -> Any:
    return row.get(field)


def _display(value: Any, fallback: str) -> str:
    return str(value) if _is_present(value) else fallback


def place(value: Any) -> str:
    """Collapse a location and summarize long country lists."""
    text = " ".join(str(value).split()) if _is_present(value) else ""
    parts = [part.strip() for part in text.split(",") if part.strip()]
    if len(parts) > 4:
        if any(part.casefold() == "india" for part in parts):
            return f"India + {len(parts) - 1} more places"
        return f"{parts[0]} + {len(parts) - 1} more places"
    return text


def _source_name(value: Any) -> str:
    source = str(value).strip() if _is_present(value) else "Unknown"
    if source.startswith("ats:"):
        source = f"ATS · {source.removeprefix('ats:')}"
    return source.replace("linkedin", "LinkedIn").replace("naukri", "Naukri")


def _posted_age(value: Any) -> str | None:
    if not _is_present(value):
        return None
    try:
        posted = pd.to_datetime(value, utc=True).to_pydatetime()
    except (TypeError, ValueError, OverflowError):
        return None
    age_hours = max(
        0.0, (datetime.now(timezone.utc) - posted).total_seconds() / 3600
    )
    if age_hours < 1:
        return "just now"
    if age_hours < 24:
        return f"{int(age_hours)}h ago"
    return f"{int(age_hours // 24)}d ago"


def format_job_message(row: pd.Series) -> str:
    """Format one listing as a compact decision-ready Telegram card."""
    title = _display(_value(row, "title"), "Untitled role")
    company = _display(_value(row, "company"), "Unknown company")
    city = _value(row, "city")
    state = _value(row, "state")
    is_remote = _value(row, "is_remote")

    if _is_present(is_remote) and bool(is_remote):
        location = "Remote"
    else:
        location_parts = [str(value) for value in (city, state) if _is_present(value)]
        location = place(", ".join(location_parts)) or "Location not listed"

    lines = [f"🆕 {title}", f"🏢 {company} · 📍 {location}"]

    known = contacts.line(_value(row, "company"))
    if known:
        lines.append(f"🤝 {known}")

    match_score = _value(row, "match_score")
    match_reasons = _value(row, "match_reasons")
    if _is_present(match_score):
        lines.append(f"🎯 Fit score: {match_score}")
    if _is_present(match_reasons):
        lines.append(f"🧩 Match: {match_reasons}")

    action_priority = _value(row, "action_priority")
    if _is_present(action_priority):
        lines.append(f"⚡ Action priority: {action_priority}/100")
    lines.extend(
        f"⚠️ Check first: {warning}"
        for warning in opportunity.warnings(_value(row, "opportunity_reasons"))
    )

    source_line = f"🔎 {_source_name(_value(row, 'site'))}"
    posted = _posted_age(_value(row, "date_posted"))
    if posted:
        source_line += f" · 🕒 {posted}"
    lines.append(source_line)

    required_experience = _value(row, "required_experience")
    if _is_present(required_experience):
        lines.append(f"💼 Experience: {required_experience}+ years")

    min_amount = _value(row, "min_amount")
    max_amount = _value(row, "max_amount")
    currency = _value(row, "currency")
    if _is_present(min_amount) or _is_present(max_amount):
        minimum = str(min_amount) if _is_present(min_amount) else ""
        maximum = str(max_amount) if _is_present(max_amount) else ""
        currency_text = f" {currency}" if _is_present(currency) else ""
        lines.append(f"💰 Salary: {minimum}-{maximum}{currency_text}")

    job_url = _display(_value(row, "job_url"), "")
    if job_url:
        lines.append(f"🔗 {job_url}")
    job_id = _value(row, "job_id")
    if _is_present(job_id):
        lines.append(f"🆔 {str(job_id)[:12]}")
    return "\n".join(lines)


def _retry_delay(response: requests.Response | None, attempt: int) -> float:
    """Use Telegram's retry hint when available, otherwise exponential backoff."""
    if response is not None:
        retry_after = response.headers.get("Retry-After")
        if retry_after is None:
            try:
                retry_after = response.json().get("parameters", {}).get("retry_after")
            except ValueError:
                pass
        if retry_after is not None:
            try:
                return min(MAX_RETRY_SECONDS, max(0.0, float(retry_after)))
            except ValueError:
                pass
    return RETRY_BACKOFF_SECONDS * (2**attempt)


def job_reply_markup(row: pd.Series) -> dict[str, Any] | None:
    """Return inline actions that map to the review and application funnel."""
    job_id = _value(row, "job_id")
    if not _is_present(job_id):
        return None
    prefix = str(job_id)[:12]
    keyboard = [
        [
            {"text": "✅ Prepare", "callback_data": f"jr:apply:{prefix}"},
            {"text": "💾 Save", "callback_data": f"jr:save:{prefix}"},
            {"text": "⏭️ Skip", "callback_data": f"jr:skip:{prefix}"},
        ],
    ]
    job_url = _value(row, "job_url")
    if _is_present(job_url):
        keyboard.append(
            [
                {
                    "text": "🤝 Network first",
                    "callback_data": f"jr:network:{prefix}",
                },
                {"text": "🔗 Open job", "url": str(job_url)},
            ]
        )
    else:
        keyboard.append(
            [{"text": "🤝 Network first", "callback_data": f"jr:network:{prefix}"}]
        )
    keyboard.append(
        [
            {"text": "📝 I applied", "callback_data": f"jr:applied:{prefix}"},
            {"text": "📩 Contacted", "callback_data": f"jr:contacted:{prefix}"},
        ]
    )
    keyboard.append(
        [{"text": "🙅 Show fewer like this", "callback_data": f"jr:less:{prefix}"}]
    )
    return {"inline_keyboard": keyboard}


def _send_message(
    url: str,
    chat_id: str,
    text: str,
    reply_markup: dict[str, Any] | None = None,
    *,
    disable_web_page_preview: bool = False,
) -> None:
    """Send one message, retrying only temporary Telegram/network failures."""
    response: requests.Response | None = None
    for attempt in range(MAX_SEND_ATTEMPTS):
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
        if reply_markup is not None:
            payload["reply_markup"] = reply_markup
        if disable_web_page_preview:
            payload["disable_web_page_preview"] = True
        try:
            response = requests.post(
                url,
                json=payload,
                timeout=20,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            failed_response = exc.response
            status = getattr(failed_response, "status_code", None)
            is_retryable = status is None or status in _RETRYABLE_STATUS_CODES
            if is_retryable and attempt < MAX_SEND_ATTEMPTS - 1:
                delay = _retry_delay(failed_response, attempt)
                print(
                    f"telegram retry={attempt + 1}/{MAX_SEND_ATTEMPTS - 1} "
                    f"status={status or 'network'} delay={delay:.1f}s"
                )
                time.sleep(delay)
                continue

            detail = f" (HTTP {status})" if status is not None else ""
            raise RuntimeError(f"Telegram notification request failed{detail}") from None

        assert response is not None
        try:
            if response.json().get("ok") is not True:
                raise RuntimeError("Telegram rejected the notification")
        except ValueError:
            raise RuntimeError("Telegram returned an invalid response") from None
        return


def send_all(
    df: pd.DataFrame, on_sent: Callable[[str], None] | None = None
) -> int:
    """Send one Telegram notification per row and return the number sent.

    When supplied, ``on_sent`` is called after each accepted Telegram message
    with that row's ``job_id``. This keeps failed messages pending for retry.
    """
    if df.empty:
        return 0

    token, chat_id = get_credentials()

    sent = 0
    url = TELEGRAM_API_URL.format(token=token)
    rows = list(df.iterrows())
    for position, (_, row) in enumerate(rows):
        _send_message(
            url,
            chat_id,
            format_job_message(row),
            job_reply_markup(row),
            disable_web_page_preview=True,
        )

        sent += 1
        if on_sent is not None:
            on_sent(str(row["job_id"]))
        if position < len(rows) - 1:
            time.sleep(SEND_DELAY_SECONDS)

    return sent


def send_text(text: str, *, reply_markup: dict[str, Any] | None = None) -> None:
    """Send one non-job message to the configured Telegram chat."""
    token, chat_id = get_credentials()
    if len(text) > MAX_TEXT_LENGTH:
        text = text[: MAX_TEXT_LENGTH - 1] + "…"
    _send_message(
        TELEGRAM_API_URL.format(token=token),
        chat_id,
        text,
        reply_markup,
        disable_web_page_preview=True,
    )


def send_document(name: str, content: bytes) -> None:
    """Send one PDF to the configured Telegram chat, trying only once."""
    token, chat_id = get_credentials()
    try:
        response = requests.post(
            TELEGRAM_DOCUMENT_URL.format(token=token),
            data={"chat_id": chat_id},
            files={"document": (name, content, "application/pdf")},
            timeout=60,
        )
        response.raise_for_status()
        accepted = response.json().get("ok") is True
    except (requests.RequestException, ValueError):
        # The request URL holds the bot token, so its error must not escape.
        raise RuntimeError("Telegram document upload failed") from None
    if not accepted:
        raise RuntimeError("Telegram rejected the document")


def download_file(file_id: str) -> bytes:
    """Download one file sent to the bot, refusing redirects and large files."""
    token, _ = get_credentials()
    try:
        response = requests.get(
            TELEGRAM_FILE_INFO_URL.format(token=token),
            params={"file_id": file_id},
            timeout=20,
            allow_redirects=False,
        )
        response.raise_for_status()
        path = str(response.json()["result"]["file_path"])
        if not re.fullmatch(r"[\w./-]+", path) or ".." in path:
            raise ValueError("unexpected file path")
        content = bytearray()
        with requests.get(
            TELEGRAM_FILE_URL.format(token=token, path=path),
            timeout=60,
            stream=True,
            allow_redirects=False,
        ) as download:
            if download.status_code != 200:
                raise ValueError("unexpected status")
            for chunk in download.iter_content(65536):
                content.extend(chunk)
                if len(content) > MAX_DOWNLOAD_BYTES:
                    raise ValueError("file is too large")
    except (requests.RequestException, KeyError, TypeError, ValueError):
        # The request URL holds the bot token, so its error must not escape.
        raise RuntimeError("Telegram file download failed") from None
    return bytes(content)


def answer_callback_query(callback_query_id: str, text: str) -> None:
    """Acknowledge one inline button press."""
    token, _ = get_credentials()
    try:
        response = requests.post(
            TELEGRAM_CALLBACK_URL.format(token=token),
            json={"callback_query_id": callback_query_id, "text": text},
            timeout=20,
        )
        response.raise_for_status()
        if response.json().get("ok") is not True:
            raise RuntimeError("Telegram rejected the callback answer")
    except (requests.RequestException, ValueError):
        raise RuntimeError("Telegram callback answer failed") from None


def fetch_updates(offset: int | None = None) -> list[dict[str, Any]]:
    """Fetch pending message updates without using a Telegram SDK."""
    token, _ = get_credentials()
    params: dict[str, Any] = {
        "timeout": 0,
        "allowed_updates": json.dumps(["message", "callback_query"]),
    }
    if offset is not None:
        params["offset"] = offset
    try:
        response = requests.get(
            TELEGRAM_UPDATES_URL.format(token=token),
            params=params,
            timeout=20,
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError):
        raise RuntimeError("Telegram command polling failed") from None
    if payload.get("ok") is not True or not isinstance(
        payload.get("result"), list
    ):
        raise RuntimeError("Telegram returned invalid command updates")
    return payload["result"]


def send_health_alert(message: str) -> None:
    """Send one operational alert through the configured Telegram chat."""
    send_text(f"⚠️ Job Radar health alert\n{message}")


def send_provider_degradation_alert(details: str) -> None:
    """Send a provider degradation alert on transition from healthy to degraded."""
    send_health_alert(f"Provider degradation: {details}")


def send_provider_recovery_alert(provider_names: list[str]) -> None:
    """Send a single provider recovered message on transition from degraded to healthy."""
    names = ", ".join(sorted(provider_names))
    send_health_alert(f"Provider recovered: {names}")
