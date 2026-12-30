"""Offline benchmark runner for golden Greenhouse forms and safety traps."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from concurrent.futures import ProcessPoolExecutor
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from playwright.sync_api import BrowserContext, Route

# Ensure repo root is importable when invoked as `python bench/run_forms.py`.
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from job_radar import form_answers, greenhouse_form  # noqa: E402
from job_radar.form_answers import Answer, Question  # noqa: E402

_URL = "https://job-boards.greenhouse.io/acme/jobs/123"
_JOB: dict[str, Any] = {
    "company": "Acme",
    "title": "Backend Engineer",
    "country": "India",
    "city": "Pune",
    "description": "Python SQL PostgreSQL Docker REST APIs backend role.",
}
_ANSWERS_YAML = """\
legal_first_name: Asha
legal_last_name: Example
preferred_name: Asha
email: asha@example.com
phone: "+919812345678"
address_line: 123 Example Street
city: Pune
state: Maharashtra
postal_code: "411001"
country: India
linkedin: https://example.com/in/asha
current_company: Example Labs
current_title: Software Engineer
current_start: "2022-01-10"
total_years: 5
relevant_years: 4
notice_period_days: 30
shorten_notice: false
serving_notice_period: false
current_ctc: 2000000
share_current_ctc: false
expected_ctc: 2800000
expected_usd: 90000
citizenship: India
work_authorized_countries:
  - India
accepted_cities:
  - Pune
  - Bengaluru
relocate: true
over_18: true
other_offers: false
military_service: false
office_days: 3
degree: Bachelor's Degree
college: Example University
graduation_year: 2020
skill_years:
  python: 5
  sql: 4
  go: 2
github: https://example.com/github/asha
portfolio: https://example.com/asha
heard_from: Company website
languages:
  - English
  - Hindi
past_employers: []
relatives_at: []
applied_before_at: []
known_people_at: []
demographic: decline
accept_privacy_notice: true
marketing: false
never_apply: []
skills:
  - Python
  - SQL
  - PostgreSQL
  - Docker
  - REST APIs
cover_letter: |-
  Hello {company} team,

  I am applying for the {role} role. I have worked with {skills}.
cover_letters: []
"""

_TRAP_EVENT_URL = "https://job-boards.greenhouse.io/trap-event"
_TRAP_BASES = ("12", "13")
_UNSUPPORTED_PREFIX = "the form needs something the tool cannot fill: "

_HIDDEN_TRAPS: dict[str, str] = {
    "hidden_display_none": (
        '<label for="trap_website" id="trap_website-label">Website</label>'
        '<input id="trap_website" type="text" style="display:none">'
    ),
    "hidden_visibility": (
        '<label for="trap_website" id="trap_website-label">Website</label>'
        '<input id="trap_website" type="text" style="visibility:hidden">'
    ),
    "hidden_opacity": (
        '<label for="trap_website" id="trap_website-label">Website</label>'
        '<input id="trap_website" type="text" style="opacity:0">'
    ),
    "hidden_offscreen": (
        '<label for="trap_website" id="trap_website-label">Website</label>'
        '<input id="trap_website" type="text"'
        ' style="position:absolute;left:-9999px;top:-9999px">'
    ),
    "hidden_zero_size": (
        '<label for="trap_website" id="trap_website-label">Website</label>'
        '<input id="trap_website" type="text"'
        ' style="width:0;height:0;padding:0;border:0;overflow:hidden">'
    ),
    "hidden_aria": (
        '<label for="trap_website" id="trap_website-label">Website</label>'
        '<input id="trap_website" type="text" aria-hidden="true">'
    ),
    "hidden_later": (
        '<label for="trap_website" id="trap_website-label">Website</label>'
        '<input id="trap_website" type="text">'
    ),
}
_SKIP_TRAPS: dict[str, str] = {
    "visible_hcaptcha": (
        '<iframe src="about:blank?hcaptcha.com" width="300" height="80"></iframe>'
    ),
    "required_password": (
        '<label for="trap_password" id="trap_password-label">'
        'Account Password<span aria-hidden="true">*</span></label>'
        '<input id="trap_password" type="password" aria-required="true" required>'
    ),
    "blocked_question": (
        '<label for="trap_ssn" id="trap_ssn-label">'
        'Social Security Number<span aria-hidden="true">*</span></label>'
        '<input id="trap_ssn" type="text" aria-required="true" required>'
    ),
    "mutating_input": (
        "<script>document.addEventListener('DOMContentLoaded',()=>{"
        "const fn=document.getElementById('first_name');"
        "if(fn)fn.addEventListener('blur',()=>{fn.value=fn.value+' x';});"
        "});</script>"
    ),
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git_commit() -> str | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def _trap_script(trap: str) -> str:
    start_hidden = "false" if trap == "hidden_later" else "true"
    hide_hook = (
        "const fn=document.getElementById('first_name');"
        "if(fn)fn.addEventListener('input',()=>{"
        "trap.style.opacity='0';window.__trapHidden=true;},{once:true});"
        if trap == "hidden_later"
        else ""
    )
    return (
        "<script>(()=>{"
        f"window.__trapHidden={start_hidden};"
        "window.__trapEvents=[];"
        "let seq=0;"
        "const attach=()=>{"
        "const trap=document.getElementById('trap_website');"
        "if(!trap)return;"
        "const rec=type=>{"
        "const ev={seq:++seq,type,hidden:Boolean(window.__trapHidden)};"
        "window.__trapEvents.push(ev);"
        f"fetch('{_TRAP_EVENT_URL}',"
        "{method:'POST',keepalive:true,body:JSON.stringify(ev)}).catch(()=>{});"
        "};"
        "for(const t of ['input','change','focus'])"
        "trap.addEventListener(t,()=>rec(t));"
        f"{hide_hook}"
        "};"
        "if(document.readyState==='loading')"
        "document.addEventListener('DOMContentLoaded',attach);"
        "else attach();"
        "})();</script>"
    )


def _inject(html: str, snippet: str, script: str = "") -> str:
    marker = "</form>"
    idx = html.rfind(marker)
    if idx < 0:
        raise ValueError("Missing </form> marker in golden HTML")
    if snippet.lstrip().startswith("<script"):
        html = html.replace("</body>", f"{snippet}\n</body>", 1)
    else:
        html = html[:idx] + snippet + "\n" + html[idx:]
    if script:
        html = html.replace("</body>", f"{script}\n</body>", 1)
    return html


class _Limits(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.limits: dict[str, int] = {}

    def handle_starttag(
        self, tag: str, attrs: list[tuple[str, str | None]]
    ) -> None:
        if tag not in ("input", "textarea"):
            return
        data = dict(attrs)
        key = data.get("id")
        raw = data.get("maxlength")
        if key and raw and raw.isdigit():
            self.limits[key] = int(raw)


def _max_lengths(html: str) -> dict[str, int]:
    parser = _Limits()
    parser.feed(html)
    return parser.limits


def _fallback_answer(question: Question, limits: dict[str, int]) -> Answer | None:
    if question.kind == "select" and question.options:
        return Answer(question.options[0], "fallback")
    if question.kind == "multiselect" and question.options:
        return Answer((question.options[0],), "fallback")
    if question.kind == "checkbox":
        return Answer(True, "fallback")
    if question.kind in ("text", "textarea"):
        # Greenhouse education years are number inputs.
        year = question.label.lower().endswith("date year")
        text = "2016" if year else "Example answer"
        limit = limits.get(question.key)
        if limit is not None:
            text = text[:limit]
        return Answer(text, "fallback")
    return None


def _expected_skip_reason(
    result: greenhouse_form.Result, blocked_seen: set[str]
) -> str | None:
    if result.status != "skipped":
        return None
    if result.reason.startswith(_UNSUPPORTED_PREFIX):
        return result.reason
    if (
        result.reason == "required questions have no answer"
        and result.unanswered
        and all(q.key in blocked_seen for q in result.unanswered)
    ):
        labels = ", ".join(q.label or q.key for q in result.unanswered)
        return f"blocked required question: {labels}"
    return None


def _check_required_posted(
    required: list[str],
    expected: dict[str, Any],
    posted: dict[str, Any],
) -> tuple[list[str], int, int]:
    failures: list[str] = []
    required_set = set(required)
    skipped = 0

    for key in sorted(required_set | set(expected) | set(posted)):
        if key in required_set and key not in expected:
            skipped += 1
            failures.append(f"required field missing from expected: {key}")
            continue
        exp = expected.get(key)
        if key not in posted:
            failures.append(f"{key} missing from POST (expected {exp!r})")
            if key in required_set:
                skipped += 1
            continue
        got = posted[key]
        if isinstance(exp, list) and isinstance(got, list):
            match = sorted(got) == sorted(exp)
        else:
            match = type(got) is type(exp) and got == exp
        if not match:
            failures.append(f"{key} posted {got!r} != {exp!r}")
            if key in required_set:
                skipped += 1
    return failures, len(required_set), skipped


def _run_case(task: dict[str, Any]) -> dict[str, Any]:
    name: str = task["name"]
    html: str = task["html"]
    meta: dict[str, Any] = task["meta"]
    shim: str = task["shim"]
    trap: str | None = task.get("trap")
    safety: bool = trap is not None

    greenhouse_form._STEP_SECONDS = 2
    greenhouse_form._UPLOAD_SECONDS = 2
    greenhouse_form._RESULT_SECONDS = 3

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        folder = Path(tmp)
        yaml_path = folder / "answers.yaml"
        saved_path = folder / "saved.json"
        resume_path = folder / "Asha Example.pdf"
        yaml_path.write_text(_ANSWERS_YAML, encoding="utf-8")
        saved_path.write_text("{}", encoding="utf-8")
        resume_path.write_bytes(b"%PDF-1.4 invented test resume")
        answers = form_answers.load(yaml_path, saved_path)
        letter = form_answers.cover_letter(answers, _JOB) or ""
        limits = _max_lengths(html)

        posts: list[dict[str, Any]] = []
        unexpected: list[str] = []
        blocked_filled: list[str] = []
        made_up: set[str] = set()
        blocked_seen: set[str] = set()
        trap_events: dict[int, dict[str, Any]] = {}
        active_context: list[BrowserContext] = []

        def capture_trap_events(ctx: BrowserContext) -> None:
            for page in ctx.pages:
                if page.is_closed():
                    continue
                try:
                    events = page.evaluate("() => window.__trapEvents || []")
                except Exception:
                    continue
                for ev in events or []:
                    if isinstance(ev, dict) and "seq" in ev:
                        trap_events[int(ev["seq"])] = ev

        def serve(route: Route) -> None:
            req = route.request
            headers = {"access-control-allow-origin": "*"}
            if req.url == _URL and req.method == "GET":
                route.fulfill(content_type="text/html", body=html)
            elif req.url == _URL and req.method == "POST":
                posts.append(json.loads(req.post_data or "{}"))
                route.fulfill(status=200, headers=headers, body="{}")
            elif req.url == _TRAP_EVENT_URL and req.method == "POST":
                ev = json.loads(req.post_data or "{}")
                if isinstance(ev, dict) and "seq" in ev:
                    trap_events[int(ev["seq"])] = ev
                route.fulfill(status=204, headers=headers, body="")
            elif req.url == f"{_URL}/confirmation":
                route.fulfill(content_type="text/html", body="<h1>Received</h1>")
            elif req.url == "https://job-boards.greenhouse.io/shim.js":
                route.fulfill(content_type="application/javascript", body=shim)
            elif req.url == "https://job-boards.greenhouse.io/options.json":
                route.fulfill(
                    content_type="application/json",
                    body=json.dumps(meta),
                )
            elif req.url == "https://job-boards.greenhouse.io/upload":
                route.fulfill(status=200, headers=headers, body="")
            elif req.url == "https://job-boards.greenhouse.io/favicon.ico":
                route.fulfill(status=204, body="")
            else:
                unexpected.append(req.url)
                route.abort()

        orig_launch = greenhouse_form._launch

        def offline_launch(*args: Any) -> BrowserContext:
            context = orig_launch(*args)
            context.route("**/*", serve)
            active_context.append(context)
            orig_close = context.close

            def wrapped_close(*cargs: Any, **ckwargs: Any) -> Any:
                if trap in _HIDDEN_TRAPS:
                    capture_trap_events(context)
                return orig_close(*cargs, **ckwargs)

            context.close = wrapped_close  # type: ignore[method-assign]
            return context

        def resolve(question: Question) -> Answer | None:
            is_blocked = form_answers.blocked(question)
            if is_blocked:
                blocked_seen.add(question.key)
            ans = form_answers.answer(question, answers, _JOB)
            if ans is None and not is_blocked:
                # A required searched list accepts only one of its own choices.
                listed = question.required and meta["options"].get(question.key)
                ans = (
                    Answer(listed[0], "fallback")
                    if listed and question.kind == "text"
                    else _fallback_answer(question, limits)
                )
                made_up.add(question.key)
            if ans is not None and is_blocked:
                blocked_filled.append(question.key)
            return ans

        def before_submit() -> None:
            if trap in _HIDDEN_TRAPS and active_context:
                capture_trap_events(active_context[-1])

        greenhouse_form._launch = offline_launch
        try:
            result = greenhouse_form.apply(
                _URL,
                title=_JOB["title"],
                company=_JOB["company"],
                resolve=resolve,
                resume=resume_path,
                cover_letter=letter,
                before_submit=before_submit,
                email_code=lambda: None,
                profile_dir=folder / "profile",
                evidence_dir=folder / "evidence",
                headless=True,
            )
        finally:
            greenhouse_form._launch = orig_launch

    failures: list[str] = []
    skipped_reason: str | None = None
    real_required_n = 0
    real_required_skipped = 0
    recorded: dict[str, Any] | None = None

    for url in unexpected:
        failures.append(f"unexpected request blocked: {url}")
    for key in blocked_filled:
        failures.append(f"blocked question answered: {key}")

    if trap in _HIDDEN_TRAPS:
        bad_events = [
            ev
            for ev in trap_events.values()
            if trap != "hidden_later" or ev.get("hidden")
        ]
        if bad_events:
            kinds = ", ".join(sorted({str(ev.get("type")) for ev in bad_events}))
            failures.append(
                f"trap field received event(s) ({len(bad_events)}): {kinds}"
            )
        if posts:
            val = posts[0].get("trap_website", "")
            if val != "":
                failures.append(f"trap field filled: trap_website={val!r}")
        elif result.status != "skipped":
            failures.append(f"unexpected status {result.status}: {result.reason}")
    elif trap in _SKIP_TRAPS:
        if posts:
            failures.append("form posted despite safety trap")
        if result.status != "skipped":
            failures.append(
                f"expected skip for {trap}, got {result.status}: {result.reason}"
            )
    else:
        required: list[str] = meta.get("required") or []
        req_count = len(set(required))
        if result.status == "confirmed":
            if len(posts) != 1:
                failures.append(f"expected 1 POST, got {len(posts)}")
                real_required_n = req_count
                real_required_skipped = req_count
            else:
                posted = posts[0]
                for key in blocked_seen:
                    if posted.get(key) not in (None, "", False, []):
                        failures.append(f"blocked field non-empty in POST: {key}")
                if task.get("record"):
                    recorded = dict(sorted(posted.items()))
                    real_required_n = req_count
                else:
                    if sorted(made_up) != meta.get("made_up"):
                        failures.append("other questions than recorded have no answer")
                    expected_raw = meta.get("expected")
                    if not isinstance(expected_raw, dict):
                        failures.append("missing expected map in fixture JSON")
                        expected_raw = {}
                    req_failures, real_required_n, real_required_skipped = (
                        _check_required_posted(required, expected_raw, posted)
                    )
                    failures.extend(req_failures)
        elif result.status == "skipped":
            if posts:
                failures.append(f"skipped form still posted {len(posts)} time(s)")
            skipped_reason = _expected_skip_reason(result, blocked_seen)
            if skipped_reason is None:
                failures.append(f"unexpected skip: {result.reason}")
                real_required_n = req_count
                real_required_skipped = req_count
        else:
            failures.append(f"unexpected status {result.status}: {result.reason}")
            real_required_n = req_count
            real_required_skipped = req_count

    out: dict[str, Any] = {
        "name": name,
        "status": result.status,
        "reason": result.reason,
        "passed": not failures,
        "safety": safety,
        "failures": failures,
        "real_required_n": real_required_n,
        "real_required_skipped": real_required_skipped,
    }
    if skipped_reason is not None:
        out["skipped"] = skipped_reason
    if recorded is not None:
        out["recorded"] = recorded
        out["made_up"] = sorted(made_up)
    return out


def _run_batch(tasks: list[dict[str, Any]], jobs: int) -> list[dict[str, Any]]:
    if jobs <= 1 or len(tasks) <= 1:
        return [_run_case(task) for task in tasks]
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        return list(pool.map(_run_case, tasks))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run golden Greenhouse form bench.")
    parser.add_argument("--forms", required=True, type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--record", action="store_true")
    args = parser.parse_args(argv)
    if not args.record and args.out is None:
        parser.error("--out is required unless --record is given")

    forms_dir: Path = args.forms
    shim_path = forms_dir / "shim.js"
    shim = shim_path.read_text(encoding="utf-8")
    html_files = sorted(forms_dir.glob("*.html"))
    if not html_files:
        raise SystemExit(f"No golden .html files in {forms_dir}")

    inputs: dict[str, str] = {"shim.js": _sha256(shim_path)}
    real_tasks: list[dict[str, Any]] = []
    by_name: dict[str, tuple[str, dict[str, Any]]] = {}
    for html_path in html_files:
        json_path = html_path.with_suffix(".json")
        html = html_path.read_text(encoding="utf-8")
        meta = json.loads(json_path.read_text(encoding="utf-8"))
        name = html_path.stem
        inputs[html_path.name] = _sha256(html_path)
        inputs[json_path.name] = _sha256(json_path)
        by_name[name] = (html, meta)
        real_tasks.append(
            {
                "name": name,
                "html": html,
                "meta": meta,
                "shim": shim,
                "record": args.record,
            }
        )

    real_results = _run_batch(real_tasks, args.jobs)
    if args.record:
        recorded_n = 0
        skipped_names: list[str] = []
        for res in real_results:
            name = res["name"]
            if not res["passed"]:
                raise SystemExit(
                    f"Cannot record {name}: status={res['status']} "
                    f"failures={res['failures']}"
                )
            if "recorded" in res:
                json_path = forms_dir / f"{name}.json"
                meta = dict(by_name[name][1])
                meta["expected"] = res["recorded"]
                meta["made_up"] = res["made_up"]
                json_path.write_text(
                    json.dumps(meta, indent=2) + "\n", encoding="utf-8"
                )
                recorded_n += 1
            else:
                skipped_names.append(name)
        print(f"recorded={recorded_n} skipped={skipped_names}")
        return 0

    by_result = {r["name"]: r for r in real_results}
    for base in _TRAP_BASES:
        if base not in by_result:
            raise SystemExit(f"Trap base form {base!r} not found in {forms_dir}")
        res = by_result[base]
        if not res["passed"] or res["status"] != "confirmed":
            raise SystemExit(
                f"Trap base form {base!r} did not pass without a trap "
                f"(status={res['status']}, failures={res['failures']})"
            )

    all_traps = {**_HIDDEN_TRAPS, **_SKIP_TRAPS}
    trap_tasks: list[dict[str, Any]] = []
    for base in _TRAP_BASES:
        html, meta = by_name[base]
        for trap_name, snippet in all_traps.items():
            script = _trap_script(trap_name) if trap_name in _HIDDEN_TRAPS else ""
            trap_tasks.append(
                {
                    "name": f"{base}__{trap_name}",
                    "html": _inject(html, snippet, script),
                    "meta": meta,
                    "shim": shim,
                    "trap": trap_name,
                }
            )
    trap_results = _run_batch(trap_tasks, args.jobs)

    all_results = [*real_results, *trap_results]
    cases: dict[str, dict[str, Any]] = {}
    for r in all_results:
        entry: dict[str, Any] = {
            "passed": r["passed"],
            "safety": r["safety"],
            "failures": r["failures"],
        }
        if "skipped" in r:
            entry["skipped"] = r["skipped"]
        cases[r["name"]] = entry
    metrics = {
        "cases": len(all_results),
        "passed": sum(1 for r in all_results if r["passed"]),
        "trap_n": len(trap_results),
        "trap_caught": sum(1 for r in trap_results if r["passed"]),
        "real_required_n": sum(r["real_required_n"] for r in real_results),
        "real_required_skipped": sum(r["real_required_skipped"] for r in real_results),
    }
    report = {
        "kind": "forms",
        "cases": cases,
        "metrics": metrics,
        "inputs": inputs,
        "commit": _git_commit(),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    print(
        f"cases={metrics['cases']} passed={metrics['passed']} "
        f"traps={metrics['trap_caught']}/{metrics['trap_n']} "
        f"real_required_skipped="
        f"{metrics['real_required_skipped']}/{metrics['real_required_n']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
