"""Fill and submit one Greenhouse application form in real Chrome, fail-closed.

Everything up to the click may only end in "skipped" or "retry"; from the click on,
only Greenhouse's own confirmation page counts as sent and any doubt is "unsure".
"""

from __future__ import annotations

import contextlib
import os
import re
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import (
    BrowserContext,
    Locator,
    Page,
    Playwright,
    sync_playwright,
)
from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from . import document_library
from .form_answers import Answer, Question

_HOSTS = {
    "job-boards.greenhouse.io",
    "boards.greenhouse.io",
    "job-boards.eu.greenhouse.io",
    "boards.eu.greenhouse.io",
}
_STEP_SECONDS = 30
_HIDDEN_WAIT_SECONDS = 3
_UPLOAD_SECONDS = 60
_RESULT_SECONDS = 120
_CLOSED = re.compile(
    r"no longer (?:open|available|accepting|active)|page not found"
    r"|(?:job|position|role) (?:is|has been) (?:closed|filled)",
    re.IGNORECASE,
)
# Greenhouse's invisible reCAPTCHA always has frames; only a visible one is a puzzle.
_PUZZLE = (
    'iframe[src*="/bframe"]:visible, iframe[src*="hcaptcha.com"]:visible, '
    'iframe[src*="recaptcha"][src*="size=normal"]:visible'
)
_HIDDEN_TEXT = r"""input => {
  if (!input.checkVisibility({opacityProperty: true, visibilityProperty: true}))
    return true;
  const rect = input.getBoundingClientRect();
  if (rect.width <= 0 || rect.height <= 0
      || rect.right + window.scrollX <= 0
      || rect.bottom + window.scrollY <= 0) return true;
  for (let el = input.parentElement; el && el !== document.documentElement;
       el = el.parentElement) {
    const style = getComputedStyle(el);
    if (style.display === 'contents') continue;
    const box = el.getBoundingClientRect();
    if ((box.width <= 0 && style.overflowX !== 'visible')
        || (box.height <= 0 && style.overflowY !== 'visible')) return true;
  }
  return false;
}"""
_READ_FIELDS = (
    r"""form => {
  const flat = text => text.replace(/\s+/g, ' ').trim();
  const label = element => {
    if (!element) return '';
    const copy = element.cloneNode(true);
    copy.querySelectorAll('[aria-hidden=true], .required').forEach(x => x.remove());
    return flat(copy.textContent).replace(/[\s*]+$/, '');
  };
  const starred = element => !!element && /\*\s*$/.test(element.textContent);
  const hiddenText = """
    + _HIDDEN_TEXT
    + r""";
  const texts = (root, css) => [...root.querySelectorAll(css)]
    .map(x => flat(x.textContent));
  const fields = new Map();
  const seen = 'input, textarea, select, .file-upload';
  for (const input of form.querySelectorAll(seen)) {
    if (input.matches('.file-upload')) {
      const title = input.querySelector('.upload-label');
      const name = input.querySelector('.file-upload__filename');
      const typed = input.querySelector('textarea');
      const key = title.id.replace('upload-label-', '');
      fields.set(key, {
        key, kind: 'file', label: label(title),
        required: input.getAttribute('aria-required') === 'true' || starred(title),
        value: name ? flat(name.textContent) : typed ? typed.value : '',
      });
      continue;
    }
    if (input.closest('.file-upload, .iti__dropdown-content, .email-verification')
        || input.getAttribute('aria-hidden') === 'true' || input.type === 'hidden'
        || input.disabled || !input.checkVisibility()) continue;
    const required = input.required || input.getAttribute('aria-required') === 'true';
    const own = document.querySelector(`label[for="${CSS.escape(input.id)}"]`);
    if (input.type === 'checkbox') {
      const group = input.closest('fieldset');
      const box = {id: input.id, text: label(own)};
      if (!group) {
        fields.set(input.id, {
          key: input.id, kind: 'checkbox', label: box.text, boxes: [box],
          required: required || starred(own), value: input.checked,
        });
        continue;
      }
      const legend = group.querySelector('legend');
      const key = group.id
        || `fieldset-${[...form.querySelectorAll('fieldset')].indexOf(group)}`;
      const field = fields.get(key) || {
        key, kind: 'multiselect', label: label(legend), boxes: [],
        required: group.getAttribute('aria-required') === 'true' || starred(legend),
        value: [],
      };
      field.required = field.required || required || starred(own);
      field.boxes.push(box);
      if (input.checked) field.value.push(box.text);
      fields.set(key, field);
      continue;
    }
    const group = input.type === 'radio' ? input.closest('fieldset') : null;
    const legend = group?.querySelector('legend');
    const groupRequired = !!group
      && (group.getAttribute('aria-required') === 'true' || starred(legend));
    const field = {
      key: input.id,
      label: (group && label(legend)) || label(own) || input.getAttribute('aria-label')
        || '',
      required: required || starred(own) || groupRequired,
      value: input.value, limit: input.maxLength,
    };
    if (input.getAttribute('role') === 'combobox') {
      const shell = input.closest('.select-shell');
      const many = shell.querySelector('.select__value-container--is-multi');
      field.kind = many ? 'multiselect' : 'select';
      field.value = many ? texts(shell, '.select__multi-value__label')
        : texts(shell, '.select__single-value')[0] || '';
      field.lookup = /^(candidate-location|(school|degree|discipline)--\d+)$/
        .test(input.id);
      if (field.lookup) field.kind = 'text';
    } else if (input.tagName === 'TEXTAREA') field.kind = 'textarea';
    else if (['text', 'tel', 'email', 'number', 'url'].includes(input.type)
        && input.tagName === 'INPUT') field.kind = 'text';
    else Object.assign(field, {kind: 'unknown', value: ''});
    if (input.getAttribute('role') !== 'combobox'
        && (field.kind === 'text' || field.kind === 'textarea')
        && hiddenText(input)) {
      if (!field.required) continue;
      Object.assign(field, {kind: 'unknown', value: '', hidden: true});
    }
    fields.set(input.id, field);
  }
  return [...fields.values()];
}"""
)
_READ_ERRORS = r"""(form, fields) => {
  const keys = [...form.querySelectorAll('.helper-text--error')]
    .filter(error => error.id !== 'submit-error' && error.checkVisibility())
    .map(error => error.id.replace(/-error$/, ''));
  for (const input of form.querySelectorAll('[aria-invalid=true], [data-error=true]'))
    keys.push(input.id);
  return [...new Set(keys)].map(key => {
    const name = fields.find(field => field.key === key)?.label;
    return name ? `${name} was not accepted` : 'a field was not accepted';
  });
}"""


@dataclass(frozen=True)
class Result:
    """How one attempt ended: confirmed, skipped, unsure or retry."""

    status: str
    reason: str = ""
    unanswered: tuple[Question, ...] = ()
    sent: tuple[tuple[str, str], ...] = ()


class Skip(Exception):
    """This job cannot be applied to automatically; the text says why."""

    def __init__(self, reason: str, unanswered: tuple[Question, ...] = ()) -> None:
        super().__init__(reason)
        self.unanswered = unanswered


class _Retry(Exception):
    """A temporary problem before Submit was pressed."""


class BrowserUnavailable(RuntimeError):
    """Chrome could not start; no job attempt was made."""


def _job_id(url: str) -> str | None:
    parts = urlsplit(url)
    found = re.search(r"/jobs/(\d+)(?:/|$)", parts.path)
    if found:
        return found[1]
    query = parse_qs(parts.query)
    number = (query.get("token") or query.get("gh_jid") or [""])[0]
    return number if re.fullmatch(r"[0-9]+", number) else None


def _trusted_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return (
            parts.scheme == "https"
            and parts.hostname in _HOSTS
            and parts.username is None
            and parts.password is None
            and parts.port in (None, 443)
        )
    except ValueError:
        return False


def form_url(job_url: str, board: str | None) -> str | None:
    """Return the Greenhouse page that holds this job's form, if there is one."""
    try:
        parts = urlsplit(job_url.strip())
        host = parts.hostname
        if (
            parts.scheme != "https"
            or parts.username is not None
            or parts.password is not None
            or parts.port not in (None, 443)
        ):
            return None
    except ValueError:
        return None
    if host in _HOSTS:
        url_board = parts.path.strip("/").split("/")[0]
        if url_board.casefold() == "embed":
            url_board = parse_qs(parts.query).get("for", [""])[0]
        # The address names its own board; an employer can have more than one.
        return job_url.strip() if url_board and _job_id(job_url.strip()) else None
    number = parse_qs(parts.query).get("gh_jid", [""])[0]
    if not re.fullmatch(r"[0-9]+", number):
        return None
    if not re.fullmatch(r"[A-Za-z0-9_-]+", board or ""):
        return None
    return f"https://job-boards.greenhouse.io/embed/job_app?for={board}&token={number}"


def apply(
    url: str,
    *,
    title: str,
    company: str,
    resolve: Callable[[Question], Answer | None],
    resume: str | Path,
    cover_letter: str | None,
    before_submit: Callable[[], None],
    email_code: Callable[[], str | None],
    profile_dir: str | Path,
    evidence_dir: str | Path,
    headless: bool = False,
) -> Result:
    """Fill the form at `url` and press Submit once, if every answer is known."""
    evidence = Path(evidence_dir)
    with contextlib.ExitStack() as stack:
        try:
            for folder in (evidence, Path(profile_dir)):
                folder.mkdir(parents=True, exist_ok=True)
                folder.chmod(0o700)
            playwright = stack.enter_context(sync_playwright())
            context = _launch(playwright, Path(profile_dir), headless)
        except (PlaywrightError, OSError):
            raise BrowserUnavailable("Chrome did not start") from None
        try:
            try:
                page = context.pages[0] if context.pages else context.new_page()
                page.set_default_timeout(_STEP_SECONDS * 1000)
                _open(page, url, title, company)
                sent = _fill_form(page, resolve, Path(resume), cover_letter)
                _wait_until_ready(page)
                _screenshot(page, evidence / "before-submit.png")
                if not _trusted_url(page.url):
                    raise Skip("the page left the application form")
            except Skip as stop:
                return Result("skipped", str(stop), stop.unanswered)
            except _Retry as stop:
                return Result("retry", str(stop))
            except PlaywrightError as stop:
                if not context.pages or page.is_closed():
                    return Result("retry", "the browser closed before Submit")
                if isinstance(stop, PlaywrightTimeout):
                    return Result("retry", "the form was too slow")
                return Result("skipped", "the form did not behave as expected")
            before_submit()
            result = _submit(page, email_code)
            _screenshot(page, evidence / "after-submit.png")
            return Result(result.status, result.reason, sent=sent)
        finally:
            with contextlib.suppress(PlaywrightError):
                context.close()


def _launch(playwright: Playwright, profile: Path, headless: bool) -> BrowserContext:
    return playwright.chromium.launch_persistent_context(
        profile, channel="chrome", headless=headless
    )


def _screenshot(page: Page, path: Path) -> None:
    # Evidence only: a failed picture must not change what happened to the job.
    with contextlib.suppress(PlaywrightError, OSError):
        picture = page.screenshot(full_page=True)
        path.unlink(missing_ok=True)
        with open(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600), "wb") as file:
            file.write(picture)


def _plain(text: str) -> str:
    folded = unicodedata.normalize("NFKC", text).casefold()
    return "".join(
        character for character in folded if character.isalnum() or character in "+#"
    )


def _form(page: Page) -> Locator:
    return page.locator("#application-form")


def _input(page: Page, key: str) -> Locator:
    return page.locator(f'[id="{key}"]')


def _fields(page: Page, timeout: float | None = None) -> list[dict[str, Any]]:
    return _form(page).evaluate(_READ_FIELDS, timeout=timeout)


def _open(page: Page, url: str, title: str, company: str) -> None:
    try:
        response = page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    except PlaywrightError:
        raise _Retry("the job page did not load") from None
    if not _trusted_url(page.url):
        raise Skip("the page left the application form")
    status = response.status if response else 0
    if status in (404, 410):
        raise Skip("job is closed")
    if status in (0, 408, 429) or status >= 500:
        raise _Retry(f"the job page answered {status}")
    if _job_id(page.url) != _job_id(url):
        raise Skip("job is closed")
    try:
        _form(page).wait_for()
    except PlaywrightTimeout:
        if _CLOSED.search(page.locator("body").inner_text()):
            raise Skip("job is closed") from None
        if page.locator("input[type=password]:visible").count():
            raise Skip("the site wants a login") from None
        raise _Retry("the application form did not appear") from None
    shown = {_plain(text) for text in page.locator("h1").all_inner_texts()} - {""}
    if not shown:
        # The embedded form names the job only in the page title.
        named = page.title().removeprefix("Job Application for ")
        shown = {_plain(named.removesuffix(f" at {company}"))}
        shown.add(_plain(named.rpartition(" at ")[0]))
    if not _plain(title) or _plain(title) not in shown:
        raise Skip("different job")
    try:
        # Text typed before React takes over the server's page would be lost.
        page.wait_for_function(
            """() => Object.keys(document.querySelector('#application-form'))
              .some(key => key.startsWith('__react'))"""
        )
    except PlaywrightTimeout:
        raise _Retry("the form did not finish loading") from None


def _read_new_fields(page: Page, asked: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Fields not seen before; a form may fade in, so wait for its required ones."""
    deadline = time.monotonic() + _HIDDEN_WAIT_SECONDS
    while True:
        new = [field for field in _fields(page) if field["key"] not in asked]
        if not any(field["required"] and field.get("hidden") for field in new):
            return new
        if time.monotonic() >= deadline:
            raise _Retry("a required field is hidden")
        page.wait_for_timeout(100)


def _fill_form(
    page: Page,
    resolve: Callable[[Question], Answer | None],
    resume: Path,
    cover_letter: str | None,
) -> tuple[tuple[str, str], ...]:
    """Answer every question, attach the documents and read everything back."""
    cover_letter = cover_letter.strip() or None if cover_letter else None
    asked: dict[str, dict[str, Any]] = {}
    expected: dict[str, Any] = {}
    # An answer can reveal more questions, so read until nothing new appears.
    while new := _read_new_fields(page, asked):
        asked.update({field["key"]: field for field in new})
        for field in new:
            _check_supported(field, cover_letter)
        answers = _answers(page, new, resolve)
        for field in new:
            if field["key"] in answers:
                value = answers[field["key"]]
                entered = _enter(page, field, value)
                if entered is not None:
                    expected[field["key"]] = entered
    if "resume" not in asked:
        raise Skip("the form has no resume field")
    name = document_library.attachment_name(resume)
    try:
        content = resume.read_bytes()
    except OSError:
        raise Skip("the resume file cannot be read") from None
    if not _trusted_url(page.url):
        raise Skip("the page left the application form")
    expected["resume"] = _upload(page, "resume", name, content)
    if cover_letter and "cover_letter" in asked:
        expected["cover_letter"] = _write_cover_letter(page, cover_letter)
    _check_entries(page, asked, expected)
    return tuple(
        (asked[key]["label"], _as_text(value)) for key, value in expected.items()
    )


def _check_supported(field: Mapping[str, Any], cover_letter: str | None) -> None:
    if not field["required"]:
        return
    if field["key"] == "cover_letter":
        if not cover_letter:
            raise Skip("the form needs a cover letter")
    elif field["kind"] == "unknown" or (
        field["kind"] == "file" and field["key"] != "resume"
    ):
        raise Skip(f"the form needs something the tool cannot fill: {field['label']}")


def _answers(
    page: Page,
    fields: list[dict[str, Any]],
    resolve: Callable[[Question], Answer | None],
) -> dict[str, Any]:
    answers: dict[str, Any] = {}
    unanswered = []
    has_phone = any(field["key"] == "phone" for field in fields)
    # Phone first: a number that starts with + chooses the phone country itself.
    for field in sorted(fields, key=lambda field: field["key"] != "phone"):
        key = field["key"]
        if field["kind"] in ("file", "unknown"):
            continue
        if key == "country" and has_phone:
            if str(answers.get("phone", "")).startswith("+"):
                continue
        question = Question(
            key, field["label"], field["kind"], field["required"], _options(page, field)
        )
        answer = resolve(question)
        if answer is not None and _fits(question, answer.value, field.get("limit", -1)):
            answers[key] = answer.value
        elif question.required:
            unanswered.append(question)
    if unanswered:
        raise Skip("required questions have no answer", tuple(unanswered))
    return answers


def _fits(question: Question, value: Any, limit: int) -> bool:
    if question.kind == "checkbox":
        return value is True or (value is False and not question.required)
    if question.kind == "select":
        return value in question.options
    if question.kind == "multiselect":
        return (
            isinstance(value, tuple)
            and bool(value)
            and set(value) <= set(question.options)
        )
    return (
        isinstance(value, str)
        and bool(value.strip())
        and (limit < 0 or len(value.strip()) <= limit)
    )


def _menu(page: Page, field: Mapping[str, Any]) -> Locator:
    """Open a dropdown and return its options."""
    _input(page, field["key"]).click()
    return page.locator(f'[id^="react-select-{field["key"]}-option-"]')


def _texts(options: Locator) -> tuple[str, ...]:
    return tuple(" ".join(text.split()) for text in options.all_inner_texts())


def _options(page: Page, field: Mapping[str, Any]) -> tuple[str, ...]:
    if "boxes" in field:
        return tuple(
            box["text"] for box in field["boxes"] if field["kind"] == "multiselect"
        )
    if field["kind"] not in ("select", "multiselect"):
        return ()
    options = _menu(page, field)
    options.first.wait_for()
    texts = _texts(options)
    _input(page, field["key"]).press("Escape")
    options.first.wait_for(state="hidden")
    return texts


def _enter(page: Page, field: Mapping[str, Any], value: Any) -> Any:
    """Enter one answer and return what the form must show for it."""
    key = field["key"]
    if "boxes" in field:
        wanted = value if isinstance(value, tuple) else (field["label"],) * value
        for box in field["boxes"]:
            # The keyboard, because a click could land on a link in the label.
            if box["text"] in wanted:
                _input(page, box["id"]).press("Space")
        return sorted(wanted) if field["kind"] == "multiselect" else value
    if field.get("lookup"):
        return _look_up(page, field, value.strip())
    if field["kind"] in ("select", "multiselect"):
        for choice in value if isinstance(value, tuple) else (value,):
            options = _menu(page, field)
            options.first.wait_for()
            options.nth(_texts(options).index(choice)).click()
        if isinstance(value, tuple):
            return sorted(value)
        # The phone country shows only its dial code once chosen.
        return value.rsplit(" ", 1)[-1] if key == "country" else value
    if key == "phone":
        page.locator(".iti #phone").wait_for()
    if _input(page, key).evaluate(_HIDDEN_TEXT):
        raise Skip("the form changed while it was filled")
    if _input(page, key).get_attribute("type") == "number" and not re.fullmatch(
        r"-?\d+(\.\d+)?", value.strip()
    ):
        raise Skip(f"the form wants a number for: {field['label']}")
    _input(page, key).fill(value.strip())
    return value.strip()


# Greenhouse's usual list of disciplines lacks these: what to type, and what to take.
_NEAREST = {"informationtechnology": ("Information", "Information Systems")}


def _look_up(page: Page, field: Mapping[str, Any], value: str) -> str | None:
    """Take the one suggestion that means `value`; None leaves an optional box empty."""
    is_place = field["key"] == "candidate-location"
    typed, nearest = value.split(",")[0] if is_place else value, ""
    if field["key"].startswith("discipline--"):
        typed, nearest = _NEAREST.get(_plain(value), (value, ""))
    options = _menu(page, field)
    # The list hides places that do not contain the typed text, so "Pune, India"
    # would hide "Pune, Maharashtra, India": type the city and compare the rest here.
    _input(page, field["key"]).fill(typed)
    parts = [_plain(part) for part in value.split(",") if _plain(part)]
    deadline = time.monotonic() + _STEP_SECONDS
    while time.monotonic() < deadline:
        texts = _texts(options)
        matches = [
            text for text in texts
            if _plain(text).removesuffix("degree") == _plain(value).removesuffix("degree")
        ]
        if not matches and nearest:
            matches = [text for text in texts if text == nearest]
        if not matches and is_place:
            for text in texts:
                names = [_plain(part) for part in text.split(",")]
                if parts and names[0] == parts[0] and Counter(parts) <= Counter(names):
                    matches.append(text)
        if len(matches) == 1:
            options.nth(texts.index(matches[0])).click()
            shell = page.locator(".select-shell").filter(has=_input(page, field["key"]))
            # The form saves all answers again when the place arrives, so wait for it.
            shell.locator(".select__single-value").wait_for()
            return matches[0]
        page.wait_for_timeout(200)
    if field["required"]:
        raise Skip(f"the form's list has no single match for: {field['label']}")
    _input(page, field["key"]).fill("")
    _input(page, field["key"]).press("Escape")
    return None


def _upload(page: Page, key: str, name: str, content: bytes) -> str:
    kinds = {".pdf": "application/pdf", ".txt": "text/plain"}
    kind = kinds.get(Path(name).suffix.lower(), "application/octet-stream")
    _input(page, key).set_input_files(
        {"name": name, "mimeType": kind, "buffer": content}
    )
    group = page.locator(f'[aria-labelledby="upload-label-{key}"]')
    done = group.locator(".file-upload__filename")
    failed = group.locator(".helper-text--error")
    try:
        done.or_(failed).first.wait_for(timeout=_UPLOAD_SECONDS * 1000)
    except PlaywrightTimeout:
        raise Skip("the resume upload failed") from None
    if failed.count():
        raise Skip("the resume upload failed")
    return name


def _write_cover_letter(page: Page, text: str) -> str:
    manual = page.get_by_test_id("cover_letter-text")
    if not manual.count():
        return _upload(page, "cover_letter", "Cover Letter.txt", text.encode())
    manual.click()
    _input(page, "cover_letter_text").fill(text)
    return text


def _check_entries(
    page: Page, asked: Mapping[str, Any], expected: Mapping[str, Any]
) -> None:
    """Compare the whole form with what was entered, also the fields left empty."""
    fields = {field["key"]: field for field in _fields(page)}
    if (
        fields.keys() - asked.keys()
        or expected.keys() - fields.keys()
        or any(field.get("hidden") for field in fields.values())
    ):
        raise Skip("the form changed while it was filled")
    for key, field in fields.items():
        shown = field["value"]
        if isinstance(shown, list):
            shown = sorted(shown)
        if key == "phone" and key in expected:
            code = fields.get("country", {}).get("value", "")
            same = _same_phone(expected[key], shown, code)
        elif key == "country" and key not in expected:
            same = not shown or "phone" in expected
        else:
            same = shown == expected.get(key, shown if not shown else None)
        if not same or (field["required"] and not shown):
            raise Skip(f"the form did not keep the answer to: {field['label']}")


def _same_phone(wanted: str, shown: str, code: str) -> bool:
    """The form may space the number or move its country code to the flag."""
    number, entered, dial = (re.sub(r"\D", "", text) for text in (wanted, shown, code))
    if not wanted.startswith("+"):
        return entered == number
    return bool(dial) and number.startswith(dial) and (
        entered == number or dial + entered.lstrip("0") == number
    )


def _as_text(value: Any) -> str:
    if isinstance(value, bool):
        return "Yes" if value else "No"
    return ", ".join(value) if isinstance(value, list) else value


def _button(page: Page) -> Locator:
    return _form(page).locator("button[type=submit]")


def _wait_until_ready(page: Page) -> None:
    if errors := _form(page).evaluate(_READ_ERRORS, _fields(page)):
        raise Skip("; ".join(errors))
    if page.locator(_PUZZLE).count():
        raise Skip("the site shows a CAPTCHA")
    try:
        # A trial run finds a covered or disabled button without pressing it.
        _button(page).click(trial=True, timeout=30_000)
    except PlaywrightTimeout:
        raise Skip("the Submit button stayed blocked, maybe by a CAPTCHA") from None


def _submit(page: Page, email_code: Callable[[], str | None]) -> Result:
    start = page.url
    try:
        _button(page).click()
        result = _outcome(page, start, code_sent=False)
        if result is not None:
            return result
        code = (email_code() or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9]{8}", code):
            return Result("unsure", "the emailed security code did not arrive")
        if not _trusted_url(page.url):
            return Result("unsure", "the page left the application form")
        for index, character in enumerate(code):
            _input(page, f"security-input-{index}").fill(character)
        if not _trusted_url(page.url):
            return Result("unsure", "the page left the application form")
        _button(page).click()
        return _outcome(page, start, code_sent=True) or Result("unsure")
    except Exception as error:  # after the click nothing may look like "not sent"
        return Result("unsure", f"stopped after Submit: {type(error).__name__}")


def _outcome(page: Page, start: str, *, code_sent: bool) -> Result | None:
    """Wait for the site's reaction; None means it asks for the emailed code."""
    path = urlsplit(start).path.rstrip("/").casefold() + "/confirmation"
    paths = {path}
    embedded = path == "/embed/job_app/confirmation"
    board = ""
    if embedded:
        board = parse_qs(urlsplit(start).query).get("for", [""])[0]
        if re.fullmatch(r"[A-Za-z0-9_-]+", board):
            paths.add(f"/{board}/jobs/{_job_id(start)}/confirmation".casefold())
    deadline = time.monotonic() + _RESULT_SECONDS
    while time.monotonic() < deadline:
        if not _trusted_url(page.url):
            return Result("unsure", "the page left the application form")
        now = urlsplit(page.url)
        now_path = now.path.rstrip("/").casefold()
        now_query = parse_qs(now.query, keep_blank_values=True)
        same_board = (
            not embedded
            or now_path != path
            or not now_query.get("for")
            or [item.casefold() for item in now_query["for"]] == [board.casefold()]
        )
        if (
            now_path in paths
            and same_board
            and (
                _job_id(page.url) == _job_id(start)
                or (
                    embedded
                    and now_path == path
                    and not {"token", "gh_jid"} & now_query.keys()
                )
            )
        ):
            return Result("confirmed")
        try:
            if page.locator(_PUZZLE).count():
                return Result("unsure", "the site shows a CAPTCHA")
            if not code_sent and page.locator("#security-input-0").is_visible():
                return None
            if _form(page).count():
                if errors := _form(page).evaluate(
                    _READ_ERRORS, _fields(page, timeout=1000), timeout=1000
                ):
                    return Result("skipped", "; ".join(errors))
                general = page.locator("#submit-error")
                if general.is_visible():
                    return Result("unsure", "the site reported an error after Submit")
        except PlaywrightError:
            # The page changes under these reads when the confirmation loads.
            if page.is_closed():
                raise
        page.wait_for_timeout(200)
    return Result("unsure", "no confirmation after Submit")
