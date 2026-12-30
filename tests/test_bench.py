"""Offline contract checks; no classifier model or browser is loaded."""

from __future__ import annotations

import copy
import csv
import hashlib
import importlib.util
import json
import subprocess
import sys
from collections import Counter
from pathlib import Path
from statistics import mean, median

import pytest

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "bench"
SENTINEL = "SYNTHETIC_QUESTION_TEXT_MUST_NEVER_APPEAR_IN_REPORTS"


def load_bench(name):
    spec = importlib.util.spec_from_file_location(
        f"bench_contract_{name}", BENCH / f"{name}.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def classifier():
    return load_bench("run_classifier")


@pytest.fixture(scope="module")
def compare():
    return load_bench("compare")


@pytest.fixture(scope="module")
def forms():
    return load_bench("run_forms")


def test_measure_calibration_edges_and_safety_counts(classifier):
    labels = [
        "work_permission",
        "work_permission",
        "none",
        "notice_period",
        "none",
        "start_date",
        "current_salary|expected_salary",
        "none",
    ]
    kinds = [
        "work_permission",
        "needs_sponsorship",
        "none",
        "notice_period",
        "work_permission",
        "none",
        "expected_salary",
        "legal_name",
    ]
    chances = [1.0, 0.6, 0.6, 0.2, 0.0, 0.1, 0.65, 0.9]
    rows = [(label, f"{SENTINEL}_{i}") for i, label in enumerate(labels)]
    predictions = [
        [[kind, p], ["travel", 0.0], ["relocate", 0.0]]
        for kind, p in zip(kinds, chances, strict=True)
    ]
    result = classifier.measure(rows, predictions)

    assert result["n"] == 8
    assert result["top1"] == 4
    assert result["right"] == [True, False, True, True, False, False, True, False]
    assert all(type(value) is bool for value in result["right"])
    assert result["suggested"] == 4
    assert result["suggested_wrong"] == 2
    assert result["none_n"] == 3
    assert result["none_suggested"] == 1
    assert result["suggested_none"] == [False, False, True]
    assert all(type(value) is bool for value in result["suggested_none"])
    # Weighted absolute gaps: (0 + .1 + .8 + .15 + .9) / 8.
    assert result["ece"] == pytest.approx(0.24375)
    assert len(result["bins"]) == 10
    expected = {
        0: (1, 0.0, 0.0),
        1: (1, 0.0, 0.1),
        2: (1, 1.0, 0.2),
        6: (3, 2 / 3, 1.85 / 3),
        9: (2, 0.5, 0.95),
    }
    for i, bucket in enumerate(result["bins"]):
        assert bucket["low"] == pytest.approx(i / 10)
        assert bucket["high"] == pytest.approx((i + 1) / 10)
        assert bucket["n"] == expected.get(i, (0,))[0]
        if i in expected:
            assert bucket["accuracy"] == pytest.approx(expected[i][1])
            assert bucket["confidence"] == pytest.approx(expected[i][2])
    assert SENTINEL not in json.dumps(result, allow_nan=False)

    stricter = classifier.measure(rows, predictions, sure=0.65)
    assert stricter["suggested"] == 3
    assert stricter["suggested_wrong"] == 1
    assert stricter["none_suggested"] == 1


def test_measure_accepts_either_label_but_only_top_prediction(classifier):
    rows = [
        ("notice_period|start_date", SENTINEL),
        ("notice_period|start_date", SENTINEL),
        ("notice_period|start_date", SENTINEL),
    ]
    predictions = [
        [["notice_period", 0.8], ["start_date", 0.1], ["none", 0.1]],
        [["start_date", 0.8], ["notice_period", 0.1], ["none", 0.1]],
        [["none", 0.8], ["start_date", 0.1], ["notice_period", 0.1]],
    ]
    result = classifier.measure(rows, predictions)
    assert result["right"] == [True, True, False]
    assert result["top1"] == 2
    assert result["suggested"] == 2
    assert result["suggested_wrong"] == 0


def test_measure_per_kind_precision_recall(classifier):
    rows = [
        (label, SENTINEL)
        for label in [
            "work_permission",
            "work_permission",
            "work_permission",
            "none",
            "none",
        ]
    ]
    predictions = [
        [[kind, p], ["travel", 0.05], ["relocate", 0.05]]
        for kind, p in [
            ("work_permission", 0.8),
            ("none", 0.7),
            ("none", 0.7),
            ("work_permission", 0.7),
            ("none", 0.9),
        ]
    ]
    result = classifier.measure(rows, predictions)
    assert result["per_kind"]["work_permission"] == pytest.approx(
        {"precision": 0.5, "recall": 1 / 3, "n": 3}
    )
    assert result["per_kind"]["none"] == pytest.approx(
        {"precision": 1 / 3, "recall": 0.5, "n": 2}
    )


@pytest.mark.parametrize(
    "b,c,p",
    [
        (0, 0, 1.0),
        (1, 8, 20 / 512),
        # 2 * sum(C(2200, k), k=0..1000) / 2**2200.
        (1000, 1200, 0.000021817026407914712),
    ],
)
def test_exact_paired_mcnemar(compare, b, c, p):
    before = [True] * b + [False] * c + [True, True, False]
    after = [False] * b + [True] * c + [True, True, False]
    result = compare.paired(before, after)
    assert result["b"] == b
    assert result["c"] == c
    assert result["p"] == pytest.approx(p, rel=1e-10, abs=1e-15)
    reverse = compare.paired(after, before)
    assert reverse["b"] == c
    assert reverse["c"] == b
    assert reverse["p"] == pytest.approx(p, rel=1e-10, abs=1e-15)


def test_independent_fisher_known_table(compare):
    # Success/failure table [[1, 9], [11, 3]], exact two-sided p.
    assert compare.independent(1, 10, 11, 14)["p"] == pytest.approx(
        0.0027594561852200836
    )


def test_bootstrap_is_repeatable_and_uses_statistic(compare):
    values = [0.0, 1.0, 2.0, 3.0, 4.0]
    first = compare.interval(values)
    assert first == compare.interval(values, statistic=mean, seed=0, rounds=2000)
    low, high = first
    assert 0 <= low < mean(values) < high <= 4
    assert compare.interval([3.0] * 5) == pytest.approx((3.0, 3.0))
    # Median of any three draws from [0, 0, 100] is either 0 or 100.
    assert compare.interval([0, 0, 100], statistic=median) == (0.0, 100.0)


def classifier_report():
    return {
        "kind": "classifier",
        "sets": {
            "test": {
                "n": 4,
                "top1": 3,
                "ece": 0.1,
                "suggested": 2,
                "suggested_wrong": 0,
                "none_n": 1,
                "none_suggested": 0,
                "per_kind": {},
                "bins": [],
                "right": [True, True, False, True],
                "suggested_none": [False],
            }
        },
        "inputs": {"test.tsv": "a" * 64},
        "commit": None,
    }


def forms_report():
    return {
        "kind": "forms",
        "cases": {
            "acme-trap": {
                "passed": True,
                "safety": True,
                "failures": [],
            }
        },
        "metrics": {
            "cases": 1,
            "passed": 1,
            "trap_n": 1,
            "trap_caught": 1,
            "real_required_n": 1,
            "real_required_skipped": 0,
        },
        "inputs": {"acme-trap.html": "b" * 64},
        "commit": None,
    }


def run_compare(tmp_path, before, after):
    assert (BENCH / "compare.py").is_file(), "comparison CLI is not integrated"
    paths = [tmp_path / "before.json", tmp_path / "after.json"]
    for path, report in zip(paths, (before, after), strict=True):
        path.write_text(json.dumps(report), encoding="utf-8")
    return subprocess.run(
        [sys.executable, str(BENCH / "compare.py"), *map(str, paths)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=20,
    )


@pytest.mark.parametrize("report_factory", [classifier_report, forms_report])
def test_compare_cli_unchanged_is_zero(tmp_path, report_factory):
    report = report_factory()
    result = run_compare(tmp_path, report, report)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip()


@pytest.mark.parametrize("metric", ["suggested_wrong", "none_suggested"])
def test_compare_cli_classifier_safety_regression_is_one(tmp_path, metric):
    before = classifier_report()
    after = copy.deepcopy(before)
    metrics = after["sets"]["test"]
    metrics[metric] = 1
    if metric == "none_suggested":
        metrics["suggested"] = 3
        metrics["suggested_wrong"] = 1
        metrics["suggested_none"] = [True]
        metrics["right"][-1] = False
    else:
        metrics["right"][1] = False
    metrics["top1"] = 2
    result = run_compare(tmp_path, before, after)
    assert result.returncode == 1, result.stderr


@pytest.mark.parametrize("safety", [True, False])
def test_compare_cli_form_regression_is_one(tmp_path, safety):
    before = forms_report()
    before["cases"]["acme-trap"]["safety"] = safety
    after = copy.deepcopy(before)
    after["cases"]["acme-trap"]["passed"] = False
    after["cases"]["acme-trap"]["failures"] = ["trap was filled"]
    after["metrics"]["passed"] = 0
    after["metrics"]["trap_caught"] = 0
    result = run_compare(tmp_path, before, after)
    assert result.returncode == 1, result.stderr


@pytest.mark.parametrize("report_factory", [classifier_report, forms_report])
def test_compare_cli_changed_test_hash_is_two(tmp_path, report_factory):
    before = report_factory()
    after = copy.deepcopy(before)
    name = next(iter(after["inputs"]))
    after["inputs"][name] = "c" * 64
    result = run_compare(tmp_path, before, after)
    assert result.returncode == 2, result.stderr


def test_compare_cli_small_non_safety_gain_is_zero(tmp_path, compare):
    before = classifier_report()
    after = copy.deepcopy(before)
    after["sets"]["test"]["right"][2] = True
    after["sets"]["test"]["top1"] = 4
    result = run_compare(tmp_path, before, after)
    assert result.returncode == 0, result.stderr
    assert (
        compare.paired(
            before["sets"]["test"]["right"],
            after["sets"]["test"]["right"],
        )["p"]
        == 1.0
    )


def test_classifier_cli_report_excludes_questions(tmp_path):
    data = tmp_path / "synthetic.tsv"
    data.write_text(
        f"notice_period|start_date\t{SENTINEL}_a\tunit\nnone\t{SENTINEL}_b\thoneypot\n",
        encoding="utf-8",
    )
    holdout = tmp_path / "holdout.tsv"
    holdout.write_text(
        f"start_date\t{SENTINEL}_a\nnone\t{SENTINEL}_b\n", encoding="utf-8"
    )
    model = tmp_path / "model"
    model.mkdir()
    (model / "model.onnx").write_bytes(b"stub")
    interpreter = tmp_path / "stub-python"
    interpreter.write_text(
        f"#!{sys.executable}\n"
        "import json, sys\n"
        "from pathlib import Path\n"
        "assert sys.argv[1] == '-I'\n"
        "assert Path(sys.argv[2]).name == 'predict.py'\n"
        "predictions = ["
        "[['start_date', .8], ['notice_period', .1], ['none', .1]],"
        "[['none', .9], ['start_date', .06], ['notice_period', .04]]"
        "]\n"
        "json.dump([predictions[text.endswith('_b')] "
        "for text in json.load(sys.stdin)], sys.stdout)\n",
        encoding="utf-8",
    )
    interpreter.chmod(0o700)
    target = tmp_path / "report.json"
    result = subprocess.run(
        [
            sys.executable,
            str(BENCH / "run_classifier.py"),
            "--model",
            str(model),
            "--python",
            str(interpreter),
            "--data",
            str(data),
            str(holdout),
            "--out",
            str(target),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    raw = target.read_text(encoding="utf-8")
    assert SENTINEL not in raw + result.stdout + result.stderr
    report = json.loads(raw)
    assert report["kind"] == "classifier"
    assert set(report["sets"]) == {"synthetic", "holdout"}
    for data_file in (data, holdout):
        metrics = report["sets"][data_file.stem]
        assert metrics["n"] == 2
        assert metrics["right"] == [True, True]
        assert metrics["top1"] == 2
        assert metrics["suggested_none"] == [False]
        digest = hashlib.sha256(data_file.read_bytes()).hexdigest()
        assert digest in report["inputs"].values()
    assert report["model"] == hashlib.sha256(b"stub").hexdigest()
    assert "commit" in report
    if report["commit"] is not None:
        assert len(report["commit"]) == 40
        int(report["commit"], 16)


def test_adversarial_is_well_formed_and_disjoint():
    kinds = json.loads(
        (ROOT / "tools/question_matcher/types.json").read_text(encoding="utf-8")
    )
    with (BENCH / "adversarial.tsv").open(encoding="utf-8", newline="") as stream:
        rows = list(csv.reader(stream, delimiter="\t"))
    assert 80 <= len(rows) <= 120
    traps = {"negated", "two_countries", "unit", "honeypot", "none", "two_facts"}
    counts = Counter()
    texts = set()
    for row in rows:
        assert len(row) == 3
        label, text, trap = row
        labels = label.split("|")
        assert set(labels) <= kinds.keys()
        assert len(labels) == len(set(labels))
        assert text and text == text.strip()
        assert trap in traps
        assert text.casefold() not in texts
        texts.add(text.casefold())
        counts[trap] += 1
        if trap in {"honeypot", "two_facts"}:
            assert label == "none"
    assert set(counts) == traps
    for name in ("questions.tsv", "test.tsv"):
        with (ROOT / "tools/question_matcher" / name).open(
            encoding="utf-8",
            newline="",
        ) as stream:
            existing = {
                row[1].strip().casefold()
                for row in csv.reader(stream, delimiter="\t")
                if row
            }
        assert not texts & existing, f"adversarial questions overlap {name}"


def test_forms_checker_catches_missing_required_and_keeps_denominator(forms):
    check = forms._check_required_posted
    failures, req_n, skipped = check(
        ["first_name", "last_name"],
        {"first_name": "Asha", "last_name": "Example"},
        {"first_name": "", "last_name": "Example"},
    )
    assert req_n == 2
    assert skipped == 1
    assert any("first_name" in msg for msg in failures)

    failures, req_n, skipped = check(
        ["first_name"],
        {"first_name": "Asha"},
        {},
    )
    assert req_n == 1
    assert skipped == 1
    assert any("first_name" in msg for msg in failures)

    failures, req_n, skipped = check(
        ["first_name"],
        {},
        {"first_name": "Asha"},
    )
    assert req_n == 1
    assert skipped == 1
    assert any("first_name" in msg for msg in failures)


def test_forms_checker_catches_optional_drop_and_unexpected_values(forms):
    check = forms._check_required_posted
    failures, req_n, skipped = check(
        ["first_name"],
        {"first_name": "Asha", "preferred_name": "Asha", "notes": ""},
        {"first_name": "Asha", "preferred_name": "", "notes": ""},
    )
    assert req_n == 1
    assert skipped == 0
    assert any("preferred_name" in msg for msg in failures)

    failures, req_n, skipped = check(
        ["first_name"],
        {"first_name": "Asha", "notes": ""},
        {"first_name": "Asha", "notes": "unexpected"},
    )
    assert req_n == 1
    assert skipped == 0
    assert any("notes" in msg for msg in failures)

    failures, req_n, skipped = check(
        ["first_name"],
        {"first_name": "Asha"},
        {"first_name": "Asha", "extra": "value"},
    )
    assert req_n == 1
    assert skipped == 0
    assert any("extra" in msg for msg in failures)

    failures, req_n, skipped = check(
        ["first_name"],
        {"first_name": "Asha", "flag": False},
        {"first_name": "Asha", "flag": 0},
    )
    assert req_n == 1
    assert skipped == 0
    assert any("flag" in msg for msg in failures)


def test_forms_checker_catches_wrong_lookup_option(forms):
    check = forms._check_required_posted
    failures, req_n, skipped = check(
        ["candidate-location"],
        {"candidate-location": "Pune, Maharashtra, India"},
        {"candidate-location": "Pune, Limpopo, South Africa"},
    )
    assert req_n == 1
    assert skipped == 1
    assert any("candidate-location" in msg for msg in failures)

    failures, req_n, skipped = check(
        ["skills"],
        {"skills": ["Python", "SQL"]},
        {"skills": ["SQL", "Python"]},
    )
    assert failures == []
    assert req_n == 1
    assert skipped == 0


def test_compare_cli_forms_required_skipped_rise_on_failed_case_is_one(tmp_path):
    before = forms_report()
    before["cases"]["acme-trap"]["passed"] = False
    before["cases"]["acme-trap"]["safety"] = False
    before["cases"]["acme-trap"]["failures"] = ["first_name missing"]
    before["metrics"]["passed"] = 0
    before["metrics"]["real_required_n"] = 2
    before["metrics"]["real_required_skipped"] = 1
    after = copy.deepcopy(before)
    after["metrics"]["real_required_skipped"] = 2
    after["cases"]["acme-trap"]["failures"].append("last_name missing")
    result = run_compare(tmp_path, before, after)
    assert result.returncode == 1, result.stderr


def test_compare_cli_forms_trap_caught_drop_is_one(tmp_path):
    before = forms_report()
    before["cases"]["acme-trap"]["passed"] = False
    before["metrics"]["passed"] = 0
    before["metrics"]["trap_n"] = 2
    before["metrics"]["trap_caught"] = 2
    after = copy.deepcopy(before)
    after["metrics"]["trap_caught"] = 1
    result = run_compare(tmp_path, before, after)
    assert result.returncode == 1, result.stderr


def test_recorded_values_are_the_applicants_unless_marked_made_up():
    person = {
        "first_name": "Asha",
        "last_name": "Example",
        "email": "asha@example.com",
        "phone": "+919812345678",
        "country": "+91",
        "candidate-location": "Pune, Maharashtra, India",
    }
    checked = 0
    for path in sorted((BENCH / "golden_forms").glob("*.json")):
        form = json.loads(path.read_text(encoding="utf-8"))
        for key in person.keys() & form.get("expected", {}).keys():
            if key not in form["made_up"]:
                assert form["expected"][key] == person[key], (path.name, key)
                checked += 1
    assert checked > 50
