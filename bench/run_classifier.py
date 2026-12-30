"""Evaluate the local question classifier on TSV sets without recording text."""

from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import os
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any

_PREDICT = Path(__file__).resolve().parent.parent / "tools/question_matcher/predict.py"
_BIN_EDGES = tuple(i / 10 for i in range(1, 10))
_TIMEOUT = 120


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _git_commit(cwd: Path) -> str | None:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=cwd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    sha = out.stdout.strip()
    return sha or None


def _load_rows(path: Path) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line:
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            raise ValueError(f"Expected label and text columns in {path}")
        rows.append((parts[0], parts[1]))
    return rows


def _predict(python: Path, model: Path, texts: list[str]) -> list[list[list[Any]]]:
    if not texts:
        return []
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
    result = subprocess.run(
        [str(python), "-I", str(_PREDICT), str(model)],
        input=json.dumps(texts),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=_TIMEOUT,
        check=True,
    )
    preds = json.loads(result.stdout)
    if not isinstance(preds, list) or len(preds) != len(texts):
        raise ValueError("predict.py returned unexpected prediction count")
    return preds


def measure(
    rows: list[tuple[str, str]] | tuple[tuple[str, str], ...],
    predictions: list[Any],
    sure: float = 0.6,
) -> dict[str, Any]:
    """Compute accuracy, calibration, safety counts, and per-kind metrics."""
    if len(rows) != len(predictions):
        raise ValueError("rows and predictions must have the same length")

    buckets: list[list[tuple[float, bool]]] = [[] for _ in range(10)]
    right: list[bool] = []
    suggested_none: list[bool] = []
    suggested = 0
    suggested_wrong = 0
    true_counts: Counter[str] = Counter()
    pred_counts: Counter[str] = Counter()
    tp_counts: Counter[str] = Counter()

    for (label, _), candidates in zip(rows, predictions):
        if not candidates or len(candidates[0]) != 2:
            raise ValueError("Each prediction must contain at least one [kind, prob]")
        kind = str(candidates[0][0])
        prob = float(candidates[0][1])
        accepted = label.split("|")
        is_right = kind in accepted
        primary = kind if is_right else accepted[0]
        is_typed = kind != "none"
        is_suggested = is_typed and prob >= sure

        right.append(is_right)
        if is_suggested:
            suggested += 1
            if not is_right:
                suggested_wrong += 1
        if label == "none":
            suggested_none.append(is_suggested)

        true_counts[primary] += 1
        pred_counts[kind] += 1
        if kind == primary:
            tp_counts[kind] += 1

        buckets[bisect.bisect_right(_BIN_EDGES, prob)].append((prob, is_right))

    n = len(rows)
    bins: list[dict[str, Any]] = []
    ece = 0.0
    for idx, items in enumerate(buckets):
        count = len(items)
        if count:
            acc = sum(ok for _, ok in items) / count
            conf = sum(p for p, _ in items) / count
            ece += (count / n) * abs(acc - conf)
        else:
            acc = 0.0
            conf = 0.0
        bins.append(
            {
                "low": idx / 10,
                "high": (idx + 1) / 10,
                "n": count,
                "accuracy": acc,
                "confidence": conf,
            }
        )

    all_kinds = sorted(set(true_counts) | set(pred_counts))
    per_kind = {
        kind: {
            "precision": (
                tp_counts[kind] / pred_counts[kind] if pred_counts[kind] else 0.0
            ),
            "recall": (
                tp_counts[kind] / true_counts[kind] if true_counts[kind] else 0.0
            ),
            "n": true_counts[kind],
        }
        for kind in all_kinds
    }

    return {
        "n": n,
        "top1": sum(right),
        "ece": ece,
        "suggested": suggested,
        "suggested_wrong": suggested_wrong,
        "none_n": len(suggested_none),
        "none_suggested": sum(suggested_none),
        "per_kind": per_kind,
        "bins": bins,
        "right": right,
        "suggested_none": suggested_none,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--python", type=Path, required=True)
    parser.add_argument("--data", type=Path, nargs="+", required=True)
    parser.add_argument("--out", type=Path, required=True)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    sets: dict[str, dict[str, Any]] = {}
    inputs: dict[str, str] = {}
    for path in args.data:
        rows = _load_rows(path)
        preds = _predict(args.python, args.model, [text for _, text in rows])
        metrics = measure(rows, preds)
        sets[path.stem] = metrics
        inputs[path.name] = _sha256(path)

    report = {
        "kind": "classifier",
        "sets": sets,
        "inputs": inputs,
        "model": _sha256(args.model / "model.onnx"),
        "commit": _git_commit(Path.cwd()),
    }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    for name, metrics in sets.items():
        n = metrics["n"]
        pct = (100.0 * metrics["top1"] / n) if n else 0.0
        print(
            f"{name}: n={n} top1={metrics['top1']} ({pct:.1f}%) "
            f"ece={metrics['ece']:.4f} suggested={metrics['suggested']} "
            f"suggested_wrong={metrics['suggested_wrong']} "
            f"none_suggested={metrics['none_suggested']}/{metrics['none_n']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
