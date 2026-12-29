"""Offline checks that tracked examples stay portable and contain no private files."""

from __future__ import annotations

import os
import plistlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
NEUTRAL_USERS = {"you", "user", "username", "your-user", "jobradar", "job-radar"}
NEUTRAL_EMAILS = {"you", "your.email", "your.name", "yourname", "example", "user"}


def _tracked_files(root: Path) -> list[str]:
    if not shutil.which("git") or not (root / ".git").exists():
        pytest.skip("Public repository check requires git and .git")
    result = subprocess.run(
        ["git", "ls-files", "-z"], cwd=root, check=True, capture_output=True
    )
    return result.stdout.decode().split("\0")[:-1]


def _secrets(root: Path) -> dict[str, str]:
    path = root / ".env"
    if not path.is_file():
        return {}
    pairs = re.findall(
        r"^(\w*(?:TOKEN|PASSWORD|KEY|CHAT_ID|SMTP_USER|EMAIL_TO|CSE_ID))=(.*)$",
        path.read_text(encoding="utf-8"), re.M,
    )
    values = {key: value.strip().strip("\"'") for key, value in pairs}
    # The copied example still holds its placeholders.
    return {
        key: value for key, value in values.items()
        if len(value) >= 6 and not value.startswith("replace_with")
    }


def _personal_values(root: Path) -> dict[str, str]:
    path = root / "resumes" / "answers.yaml"
    if not path.is_file():
        return {}
    try:
        answers = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeError, yaml.YAMLError):
        pytest.fail("Cannot inspect local answers.yaml", pytrace=False)
    if not isinstance(answers, dict):
        pytest.fail("Cannot inspect local answers.yaml", pytrace=False)
    values = {
        key: str(answers.get(key) or "").strip()
        for key in ("email", "phone", "address_line")
    }
    values["phone"] = re.sub(r"\D", "", values["phone"])[-10:]
    values["legal_full_name"] = " ".join(
        str(answers.get(key) or "").strip()
        for key in ("legal_first_name", "legal_last_name")
    ).strip()
    values["resume_path"] = Path(str(answers.get("resume_path") or "")).name
    if values["resume_path"].casefold() in {"resume.pdf", "cv.pdf"}:
        del values["resume_path"]
    return {key: value for key, value in values.items() if value}


def _violations(
    root: Path, files: list[str], personal: dict[str, str]
) -> list[str]:
    violations = []
    for name in files:
        path = Path(name)
        if (
            path.parts[0] in {"resumes", "data", "output"}
            or path.name in {".env", "config.local.yaml"}
            or ".db" in path.name.lower()
            or path.suffix.lower() == ".pdf"
        ):
            violations.append(f"private file: {name}")
            continue
        content = (root / path).read_bytes()
        if b"\0" in content:
            continue
        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            continue
        if any(
            user.lower() not in NEUTRAL_USERS
            for user in re.findall(r"/(?:Users|home)/([\w.-]+)", text)
        ):
            violations.append(f"personal home: {name}")
        if any(
            local.lower() not in NEUTRAL_EMAILS
            for local in re.findall(r"([\w.+-]+)@gmail\.com\b", text, re.I)
        ):
            violations.append(f"personal email: {name}")
        for key, value in personal.items():
            haystack = re.sub(r"\D", "", text) if key == "phone" else text.casefold()
            pattern = re.escape(value.casefold())
            if key == "legal_full_name":
                pattern = pattern.replace(r"\ ", r"[\W_]+")
            if re.search(pattern, haystack):
                violations.append(f"{key}: {name}")
    return violations


def test_public_repository() -> None:
    files = _tracked_files(ROOT)
    violations = _violations(ROOT, files, _personal_values(ROOT) | _secrets(ROOT))
    assert not violations, "\n".join(violations)


def test_scanner_rejects_private_files_without_reading_them(tmp_path):
    names = [
        "resumes/resume.txt", "data/cache.json", "output/draft.txt", ".env",
        "nested/config.local.yaml", "jobs.db-wal", "document.PDF",
    ]
    assert _violations(tmp_path, names, {}) == [
        f"private file: {name}" for name in names
    ]


@pytest.mark.parametrize("prefix", ["/Users/", "/home/"])
def test_scanner_detects_personal_homes_and_gmail(tmp_path, prefix):
    path = tmp_path / "example.txt"
    path.write_text(
        prefix + "asha/project\n" + "asha@example.com".replace("example", "gmail")
    )
    assert _violations(tmp_path, [path.name], {}) == [
        "personal home: example.txt", "personal email: example.txt"
    ]


def test_scanner_allows_neutral_examples_and_skips_binary(tmp_path):
    (tmp_path / "example.txt").write_text(
        "/Users/you/JobRadar /home/jobradar/app you@gmail.com asha@example.com"
    )
    (tmp_path / "binary").write_bytes(b"\0" + b"/Users/" + b"asha/project")
    (tmp_path / "non-utf8").write_bytes(b"\xff")
    assert not _violations(tmp_path, ["example.txt", "binary", "non-utf8"], {})


def test_scanner_uses_local_answers_without_disclosing_values(tmp_path):
    answers = {
        "email": "asha@example.com", "phone": "+1 (202) 555-0199",
        "address_line": "42 Example Street", "legal_first_name": "Asha",
        "legal_last_name": "Example", "resume_path": "resumes/asha-example.pdf",
    }
    directory = tmp_path / "resumes"
    directory.mkdir()
    (directory / "answers.yaml").write_text(yaml.safe_dump(answers))
    (tmp_path / "example.txt").write_text(
        "ASHA@EXAMPLE.COM\n202.555.0199\n42 Example Street\n"
        "Asha Example\nasha-example.pdf"
    )
    assert _violations(tmp_path, ["example.txt"], _personal_values(tmp_path)) == [
        f"{key}: example.txt"
        for key in ("email", "phone", "address_line", "legal_full_name", "resume_path")
    ]


def test_scanner_uses_only_git_tracked_files_and_skips_without_git(tmp_path, monkeypatch):
    with pytest.raises(pytest.skip.Exception):
        _tracked_files(tmp_path)
    if not shutil.which("git"):
        pytest.skip("git is unavailable")
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "tracked.txt").write_text("neutral")
    (tmp_path / "private.txt").write_text("untracked")
    subprocess.run(["git", "add", "tracked.txt"], cwd=tmp_path, check=True)
    assert _tracked_files(tmp_path) == ["tracked.txt"]
    monkeypatch.setattr(shutil, "which", lambda command: None)
    with pytest.raises(pytest.skip.Exception):
        _tracked_files(tmp_path)


@pytest.mark.parametrize(
    ("script", "module"),
    [
        ("run-ui.sh", "job_radar.web.server"),
        ("run-scraper.sh", "job_radar.main"),
        ("run-application-worker.sh", "job_radar.application_worker"),
    ],
)
def test_wrappers_use_their_own_venv_from_any_directory(tmp_path, script, module):
    project = tmp_path / "project with spaces"
    binary = project / ".venv" / "bin"
    binary.mkdir(parents=True)
    shutil.copyfile(ROOT / script, project / script)
    python = binary / "python"
    python.write_text(
        '#!/bin/bash\nprintf "%s\\n" "$PWD" "$HOME" "$@" > "$CAPTURE"\n'
    )
    python.chmod(0o755)
    capture = tmp_path / "invocation"
    home = tmp_path / "home"
    subprocess.run(
        ["/bin/bash", str(project / script)], cwd=tmp_path, check=True,
        env={**os.environ, "CAPTURE": str(capture), "HOME": str(home)},
    )
    assert capture.read_text().splitlines() == [str(project), str(home), "-m", module]


def _installer_project(tmp_path):
    project = tmp_path / 'project & <example> "quoted"'
    templates = project / "deploy" / "macos"
    shutil.copytree(ROOT / "deploy" / "macos", templates)
    binary = project / ".venv" / "bin"
    binary.mkdir(parents=True)
    (binary / "python").symlink_to(sys.executable)
    (project / ".env").touch()
    return project


def test_macos_print_renders_valid_xml_without_installing(tmp_path):
    project = _installer_project(tmp_path)
    home = tmp_path / 'home & <example> "quoted"'
    destination = tmp_path / "rendered"
    subprocess.run(
        ["/bin/bash", str(project / "deploy/macos/install.sh"),
         "--print", str(destination)],
        cwd=tmp_path, env={**os.environ, "HOME": str(home)}, check=True,
        capture_output=True,
    )
    plists = sorted(destination.glob("*.plist"))
    assert len(plists) == 3
    for path in plists:
        data = plistlib.loads(path.read_bytes())
        assert data["WorkingDirectory"] == str(project)
        assert data["EnvironmentVariables"]["HOME"] == str(home)
        assert data["ProgramArguments"][0] == "/bin/bash"
        assert data["ProgramArguments"][1].startswith(str(project) + "/run-")
        assert "__PROJECT__" not in path.read_text()
        assert "__HOME__" not in path.read_text()
    assert not home.exists()


@pytest.mark.parametrize("missing", [".env", ".venv"])
def test_macos_print_requires_local_setup(tmp_path, missing):
    project = _installer_project(tmp_path)
    path = project / missing
    shutil.rmtree(path) if path.is_dir() else path.unlink()
    destination = tmp_path / "rendered"
    result = subprocess.run(
        ["/bin/bash", str(project / "deploy/macos/install.sh"),
         "--print", str(destination)],
        capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert missing in result.stderr
    assert not destination.exists()


@pytest.mark.parametrize("arguments", [["--print"], ["--print", ""]])
def test_macos_installer_rejects_invalid_print_arguments(tmp_path, arguments):
    project = _installer_project(tmp_path)
    result = subprocess.run(
        ["/bin/bash", str(project / "deploy/macos/install.sh"), *arguments],
        capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert "Usage:" in result.stderr


def test_scanner_finds_secrets_names_and_short_home_paths(tmp_path):
    (tmp_path / ".env").write_text(
        "TELEGRAM_BOT_TOKEN=replace_with_botfather_token\n"
        "JOB_RADAR_SMTP_USER=asha@example.com\nJOB_RADAR_UI_TOKEN='made-up-token'\n"
    )
    secrets = _secrets(tmp_path)
    assert set(secrets) == {"JOB_RADAR_SMTP_USER", "JOB_RADAR_UI_TOKEN"}
    (tmp_path / "a.txt").write_text(
        "made-up-token Asha_Example.pdf HOME=/Users/" + "asha\n"
    )
    personal = secrets | {"legal_full_name": "Asha Example"}
    assert _violations(tmp_path, ["a.txt"], personal) == [
        "personal home: a.txt", "JOB_RADAR_UI_TOKEN: a.txt", "legal_full_name: a.txt"
    ]


def test_scanner_accepts_the_example_resume_name(tmp_path):
    (tmp_path / "resumes").mkdir()
    (tmp_path / "resumes" / "answers.yaml").write_text("resume_path: resumes/resume.pdf")
    assert _personal_values(tmp_path) == {}
