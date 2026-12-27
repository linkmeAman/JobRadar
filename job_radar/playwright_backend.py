"""Fail-closed Playwright submission for approved Greenhouse packets."""

from __future__ import annotations

import os
import re
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from . import auto_apply, document_library, resume_profile


class BrowserWorkflowError(Exception):
    """An expected browser failure with an explicit safe queue outcome."""

    def __init__(self, message: str, *, status: str = "needs_review") -> None:
        super().__init__(message)
        self.status = status


_CONFIRMATION_TEXT = re.compile(
    r"thank(?:s| you)|application (?:has been )?submitted|successfully submitted",
    re.IGNORECASE,
)
_DEFAULT_SELECTORS = {
    "first_name": "#first_name",
    "last_name": "#last_name",
    "email": "#email",
    "phone": "#phone",
    "resume": "input[type='file']",
    "cover_letter": "#cover_letter_text",
    "submit": "#submit_app",
    "confirmation": "#application_confirmation",
}


def _safe_evidence_root(settings: dict[str, Any]) -> Path:
    configured = os.environ.get("JOB_RADAR_APPLICATION_EVIDENCE_PATH", "").strip()
    if not configured:
        configured = str(
            (settings.get("playwright") or {}).get(
                "evidence_path", "data/application-evidence"
            )
        ).strip()
    if not configured:
        configured = "data/application-evidence"
    root = Path(configured).expanduser()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(root, 0o700)
    except OSError:
        pass
    return root


def _attempt_paths(
    item: dict[str, Any], settings: dict[str, Any]
) -> tuple[Path, Path, str, str]:
    root = _safe_evidence_root(settings)
    job_id = str(item["job_id"])
    attempt = int(item.get("attempts") or 1)
    folder = root / job_id / f"attempt-{attempt:02d}"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(folder, 0o700)
    except OSError:
        pass
    screenshot = folder / "failure.png"
    trace = folder / "trace.zip"
    relative_screenshot = str(screenshot.relative_to(root))
    relative_trace = str(trace.relative_to(root))
    return screenshot, trace, relative_screenshot, relative_trace


def _candidate(settings: dict[str, Any]) -> dict[str, str]:
    full_name = os.environ.get("JOB_RADAR_APPLICATION_FULL_NAME", "").strip()
    email = os.environ.get("JOB_RADAR_APPLICATION_EMAIL", "").strip()
    phone = os.environ.get("JOB_RADAR_APPLICATION_PHONE", "").strip()
    if not full_name or not email:
        raise BrowserWorkflowError(
            "JOB_RADAR_APPLICATION_FULL_NAME and JOB_RADAR_APPLICATION_EMAIL "
            "are required"
        )
    pieces = full_name.split()
    if len(pieces) < 2:
        raise BrowserWorkflowError("application full name must include first and last name")
    resume_settings = settings.get("resume") or {}
    try:
        resume_path = resume_profile.application_resume_path(
            document_library.resume_paths(resume_settings)
        )
    except RuntimeError as exc:
        raise BrowserWorkflowError(str(exc)) from exc
    return {
        "first_name": pieces[0],
        "last_name": " ".join(pieces[1:]),
        "email": email,
        "phone": phone,
        "resume": str(resume_path),
    }


def _check_pinned_resume(packet: dict[str, Any], resume_path: str) -> None:
    """Upload only the exact resume file whose evidence the human approved."""
    pinned = str(packet.get("resume_hash") or "")
    if not pinned:
        raise BrowserWorkflowError(
            "approved packet is not tied to a resume file; prepare and approve it again"
        )
    if resume_profile.file_hash(resume_path) != pinned:
        raise BrowserWorkflowError(
            "resume file changed after approval; prepare and approve the packet again"
        )


def _selectors(settings: dict[str, Any]) -> dict[str, str]:
    configured = (settings.get("playwright") or {}).get("selectors") or {}
    selectors = dict(_DEFAULT_SELECTORS)
    for key, value in configured.items():
        if key in selectors and str(value).strip():
            selectors[key] = str(value).strip()
    return selectors


def _visible(locator: Any) -> bool:
    try:
        return bool(locator.is_visible(timeout=500))
    except (PlaywrightError, TypeError):
        return False


def _fill_required(page: Any, selector: str, value: str, label: str) -> None:
    locator = page.locator(selector).first
    if not _visible(locator):
        raise BrowserWorkflowError(f"required application field is missing: {label}")
    locator.fill(value)


def _fill_optional(page: Any, selector: str, value: str) -> None:
    if not value:
        return
    locator = page.locator(selector).first
    if _visible(locator):
        locator.fill(value)


def _check_unknown_required_fields(page: Any, selectors: dict[str, str]) -> None:
    known = {
        "first_name",
        "last_name",
        "email",
        "phone",
        "resume",
        "cover_letter",
        "submit",
        "application_confirmation",
    }
    known.update(selector.lstrip("#") for selector in selectors.values())
    required = page.locator("form input[required], form textarea[required], form select[required]")
    for index in range(required.count()):
        field = required.nth(index)
        if not _visible(field):
            continue
        identity = field.get_attribute("id") or field.get_attribute("name") or "unknown"
        if identity.lstrip("#") not in known:
            raise BrowserWorkflowError(
                f"unknown required application question: {identity}"
            )


def _confirmation(page: Any, settings: dict[str, Any]) -> bool:
    playwright_settings = settings.get("playwright") or {}
    selector = str(
        playwright_settings.get("confirmation_selector")
        or _DEFAULT_SELECTORS["confirmation"]
    ).strip()
    if selector and _visible(page.locator(selector).first):
        return True
    fragments = playwright_settings.get("confirmation_url_fragments") or ["confirmation"]
    current_url = str(getattr(page, "url", "")).lower()
    if any(str(fragment).lower() in current_url for fragment in fragments):
        return True
    try:
        body = page.locator("body").inner_text(timeout=2000)
    except PlaywrightError:
        return False
    return bool(_CONFIRMATION_TEXT.search(body))


def submit_playwright(
    item: dict[str, Any],
    settings: dict[str, Any],
    *,
    playwright_factory: Callable[[], AbstractContextManager[Any]] = sync_playwright,
) -> auto_apply.SubmissionResult:
    """Submit one approved packet and require an independent confirmation state."""
    packet = item.get("packet") or {}
    url = str(packet.get("job_url") or item.get("job", {}).get("job_url") or "").strip()
    if not url:
        return _result("needs_review", "approved packet has no application URL")
    playwright_settings = settings.get("playwright") or {}
    allowed_hosts = {
        str(value).strip().lower()
        for value in playwright_settings.get(
            "allowed_hosts", ["boards.greenhouse.io", "job-boards.greenhouse.io"]
        )
        if str(value).strip()
    }
    host = (urlsplit(url).hostname or "").lower()
    if urlsplit(url).scheme != "https" or host not in allowed_hosts:
        return _result("needs_review", "application URL is outside the allowed host policy")
    try:
        candidate = _candidate(settings)
        pinned_path = str(packet.get("resume_path") or "").strip()
        if pinned_path:
            # Upload the exact file the packet was approved with, such as a
            # per-job tailored resume, rather than the configured default.
            if not Path(pinned_path).is_file():
                raise BrowserWorkflowError(
                    "approved resume file is missing; prepare and approve the packet again"
                )
            candidate["resume"] = pinned_path
        _check_pinned_resume(packet, candidate["resume"])
        resume_file: Any = candidate["resume"]
        if document_library.original_name(resume_file):
            # Uploads are stored under a random name that employers must not see.
            resume_file = {
                "name": document_library.attachment_name(resume_file),
                "mimeType": "application/pdf",
                "buffer": Path(resume_file).read_bytes(),
            }
    except BrowserWorkflowError as exc:
        return _result(exc.status, str(exc))

    screenshot, trace, relative_screenshot, relative_trace = _attempt_paths(item, settings)
    selectors = _selectors(settings)
    context = None
    browser = None
    page = None
    tracing_started = False
    clicked = False
    try:
        with playwright_factory() as playwright:
            browser_name = str(playwright_settings.get("browser", "chromium"))
            browser_type = getattr(playwright, browser_name)
            launch_kwargs = {
                "headless": bool(playwright_settings.get("headless", True))
            }
            browser = browser_type.launch(**launch_kwargs)
            context_kwargs: dict[str, Any] = {}
            storage_state = str(
                os.environ.get("JOB_RADAR_APPLICATION_STORAGE_STATE", "")
            ).strip()
            if storage_state:
                if Path(storage_state).expanduser().is_file():
                    context_kwargs["storage_state"] = str(
                        Path(storage_state).expanduser()
                    )
            context = browser.new_context(**context_kwargs)
            context.tracing.start(screenshots=True, snapshots=True, sources=True)
            tracing_started = True
            page = context.new_page()
            timeout = max(1000, int(playwright_settings.get("timeout_ms", 30000)))
            page.goto(url, wait_until="domcontentloaded", timeout=timeout)
            title = str(page.title() or "").lower()
            expected_title = str(packet.get("title") or item.get("title") or "").lower()
            if expected_title and expected_title not in title and expected_title not in str(page.locator("body").inner_text()).lower():
                raise BrowserWorkflowError("opened application page does not match the approved job")
            _fill_required(page, selectors["first_name"], candidate["first_name"], "first name")
            _fill_required(page, selectors["last_name"], candidate["last_name"], "last name")
            _fill_required(page, selectors["email"], candidate["email"], "email")
            _fill_optional(page, selectors["phone"], candidate["phone"])
            upload = page.locator(selectors["resume"]).first
            if not upload.count():
                raise BrowserWorkflowError("resume upload control is missing")
            upload.set_input_files(resume_file)
            _fill_optional(page, selectors["cover_letter"], str(packet.get("introduction") or ""))
            _check_unknown_required_fields(page, selectors)
            submit = page.locator(selectors["submit"]).first
            if not _visible(submit):
                raise BrowserWorkflowError("application submit control is missing")
            clicked = True
            auto_apply.mark_submission_started(
                str(item["job_id"]),
                int(item.get("attempts") or 1),
                claim_token=str(item.get("claim_token") or "") or None,
                screenshot_path=relative_screenshot,
                trace_path=relative_trace,
            )
            submit.click(timeout=timeout)
            try:
                page.wait_for_load_state("domcontentloaded", timeout=timeout)
            except PlaywrightTimeoutError:
                pass
            if not _confirmation(page, settings):
                raise BrowserWorkflowError("application submission confirmation was not verified")
            if tracing_started:
                context.tracing.stop()
                tracing_started = False
            return auto_apply.SubmissionResult("submitted", "Greenhouse confirmation verified")
    except BrowserWorkflowError as exc:
        status = "needs_review" if clicked else exc.status
        return _failure_with_artifacts(status, str(exc), page, context, tracing_started, screenshot, trace, relative_screenshot, relative_trace)
    except PlaywrightTimeoutError as exc:
        status = "needs_review" if clicked else "retry"
        return _failure_with_artifacts(status, f"browser timeout: {exc}", page, context, tracing_started, screenshot, trace, relative_screenshot, relative_trace)
    except PlaywrightError as exc:
        status = "needs_review" if clicked else "retry"
        return _failure_with_artifacts(status, f"browser error: {exc}", page, context, tracing_started, screenshot, trace, relative_screenshot, relative_trace)
    except Exception as exc:
        return _failure_with_artifacts("needs_review" if clicked else "retry", f"browser failure: {exc}", page, context, tracing_started, screenshot, trace, relative_screenshot, relative_trace)
    finally:
        if context is not None and tracing_started:
            try:
                context.tracing.stop(path=str(trace))
            except Exception:
                pass
        if context is not None:
            try:
                context.close()
            except Exception:
                pass
        if browser is not None:
            try:
                browser.close()
            except Exception:
                pass


def _result(status: str, message: str) -> auto_apply.SubmissionResult:
    safe, reference = auto_apply._safe_error(message)
    return auto_apply.SubmissionResult(status, safe, error_ref=reference)


def _failure_with_artifacts(
    status: str,
    message: str,
    page: Any,
    context: Any,
    tracing_started: bool,
    screenshot: Path,
    trace: Path,
    relative_screenshot: str,
    relative_trace: str,
) -> auto_apply.SubmissionResult:
    screenshot_path: str | None = None
    trace_path: str | None = None
    if page is not None:
        try:
            page.screenshot(path=str(screenshot), full_page=True)
            os.chmod(screenshot, 0o600)
            screenshot_path = relative_screenshot
        except Exception:
            pass
    if context is not None and tracing_started:
        try:
            context.tracing.stop(path=str(trace))
            os.chmod(trace, 0o600)
            trace_path = relative_trace
        except Exception:
            pass
    safe, reference = auto_apply._safe_error(message)
    return auto_apply.SubmissionResult(
        status,
        safe,
        screenshot_path=screenshot_path,
        trace_path=trace_path,
        error_ref=reference,
    )
