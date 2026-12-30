"""Compare two benchmark JSON reports with paired/exact statistical tests."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Callable

import numpy as np
from scipy.stats import binomtest, fisher_exact

_ALPHA = 0.05


def paired(before: Any, after: Any) -> dict[str, int | float]:
    """Exact two-sided McNemar test on paired boolean outcomes."""
    before_list = [bool(x) for x in before]
    after_list = [bool(x) for x in after]
    if len(before_list) != len(after_list):
        raise ValueError("before and after must have the same length")
    b = sum(x and not y for x, y in zip(before_list, after_list))
    c = sum(not x and y for x, y in zip(before_list, after_list))
    discordant = b + c
    p = (
        1.0
        if discordant == 0
        else float(binomtest(b, discordant, 0.5, alternative="two-sided").pvalue)
    )
    return {"b": b, "c": c, "p": p}


def independent(k1: int, n1: int, k2: int, n2: int) -> dict[str, float]:
    """Two-sided Fisher exact test for two independent binomial arms."""
    if not (0 <= k1 <= n1 and 0 <= k2 <= n2):
        raise ValueError("Counts must satisfy 0 <= k <= n")
    table = [[k1, n1 - k1], [k2, n2 - k2]]
    return {"p": float(fisher_exact(table, alternative="two-sided").pvalue)}


def interval(
    values: Any,
    statistic: Callable[[Any], Any] = np.mean,
    seed: int = 0,
    rounds: int = 2000,
) -> tuple[float, float]:
    """95% percentile bootstrap confidence interval."""
    arr = np.asarray(values, dtype=float)
    if arr.size == 0:
        raise ValueError("values must not be empty")
    if rounds <= 0:
        raise ValueError("rounds must be positive")
    rng = np.random.default_rng(seed)
    samples = [
        float(statistic(arr[rng.integers(0, arr.size, size=arr.size)]))
        for _ in range(rounds)
    ]
    low, high = np.percentile(samples, [2.5, 97.5])
    return (float(low), float(high))


def _verdict(b: int, c: int, p: float, lower_is_better: bool = False) -> str:
    if p >= _ALPHA:
        return "no clear change"
    improved = b > c if lower_is_better else c > b
    return "improved" if improved else "worse"


def _compare_classifier(
    before: dict[str, Any], after: dict[str, Any]
) -> tuple[list[str], bool]:
    b_sets = before.get("sets", {})
    a_sets = after.get("sets", {})
    lines = [
        "| Set / Metric | Before | After | Delta | Test | Result |",
        "| --- | ---: | ---: | ---: | --- | --- |",
    ]
    safety_worse = False
    for name in sorted(set(b_sets) | set(a_sets)):
        if name not in b_sets or name not in a_sets:
            lines.append(f"| {name} | — | — | — | missing set | mismatch |")
            continue
        bm = b_sets[name]
        am = a_sets[name]

        top_test = paired(bm["right"], am["right"])
        lines.append(
            f"| {name}: top1 | {bm['top1']}/{bm['n']} | {am['top1']}/{am['n']} "
            f"| {am['top1'] - bm['top1']:+d} "
            f"| McNemar b={top_test['b']} c={top_test['c']} p={top_test['p']:.4f} "
            f"| {_verdict(top_test['b'], top_test['c'], top_test['p'])} |"
        )

        ece_delta = am["ece"] - bm["ece"]
        lines.append(
            f"| {name}: ece | {bm['ece']:.4f} | {am['ece']:.4f} "
            f"| {ece_delta:+.4f} | — | — |"
        )

        sug_delta = am["suggested"] - bm["suggested"]
        lines.append(
            f"| {name}: suggested | {bm['suggested']} | {am['suggested']} "
            f"| {sug_delta:+d} | — | — |"
        )

        wrong_delta = am["suggested_wrong"] - bm["suggested_wrong"]
        wrong_worse = wrong_delta > 0
        safety_worse = safety_worse or wrong_worse
        lines.append(
            f"| {name}: suggested_wrong (safety) | {bm['suggested_wrong']} "
            f"| {am['suggested_wrong']} | {wrong_delta:+d} | count "
            f"| {'worse' if wrong_worse else 'ok'} |"
        )

        none_delta = am["none_suggested"] - bm["none_suggested"]
        none_worse = none_delta > 0
        safety_worse = safety_worse or none_worse
        if "suggested_none" in bm and "suggested_none" in am:
            nt = paired(bm["suggested_none"], am["suggested_none"])
            nt_text = f"McNemar b={nt['b']} c={nt['c']} p={nt['p']:.4f}"
            nt_result = (
                "worse"
                if none_worse
                else _verdict(nt["b"], nt["c"], nt["p"], lower_is_better=True)
            )
        else:
            nt_text = "count"
            nt_result = "worse" if none_worse else "ok"
        lines.append(
            f"| {name}: none_suggested (safety) "
            f"| {bm['none_suggested']}/{bm['none_n']} "
            f"| {am['none_suggested']}/{am['none_n']} "
            f"| {none_delta:+d} | {nt_text} | {nt_result} |"
        )
    return lines, safety_worse


def _compare_forms(
    before: dict[str, Any], after: dict[str, Any]
) -> tuple[list[str], bool]:
    b_cases = before.get("cases", {})
    a_cases = after.get("cases", {})
    bm = before.get("metrics", {})
    am = after.get("metrics", {})
    lines = [
        "| Metric | Before | After | Delta | Test | Result |",
        "| --- | ---: | ---: | ---: | --- | --- |",
    ]

    names = sorted(set(b_cases) | set(a_cases))
    b_pass = [bool(b_cases.get(name, {}).get("passed", False)) for name in names]
    a_pass = [bool(a_cases.get(name, {}).get("passed", False)) for name in names]
    pass_test = paired(b_pass, a_pass)
    lines.append(
        f"| passed | {bm.get('passed', sum(b_pass))}/{bm.get('cases', len(names))} "
        f"| {am.get('passed', sum(a_pass))}/{am.get('cases', len(names))} "
        f"| {sum(a_pass) - sum(b_pass):+d} "
        f"| McNemar b={pass_test['b']} c={pass_test['c']} p={pass_test['p']:.4f} "
        f"| {_verdict(pass_test['b'], pass_test['c'], pass_test['p'])} |"
    )

    trap_before = bm.get("trap_caught", 0)
    trap_after = am.get("trap_caught", 0)
    trap_n_b = bm.get("trap_n", 0)
    trap_n_a = am.get("trap_n", 0)
    trap_worse = trap_after < trap_before
    lines.append(
        f"| trap_caught (safety) | {trap_before}/{trap_n_b} | {trap_after}/{trap_n_a} "
        f"| {trap_after - trap_before:+d} | count "
        f"| {'worse' if trap_worse else 'ok'} |"
    )

    skip_before = bm.get("real_required_skipped", 0)
    skip_after = am.get("real_required_skipped", 0)
    req_n_b = bm.get("real_required_n", 0)
    req_n_a = am.get("real_required_n", 0)
    skip_worse = skip_after > skip_before
    lines.append(
        f"| real_required_skipped (safety) | {skip_before}/{req_n_b} "
        f"| {skip_after}/{req_n_a} "
        f"| {skip_after - skip_before:+d} | count "
        f"| {'worse' if skip_worse else 'ok'} |"
    )

    regressed = [
        name
        for name in names
        if b_cases.get(name, {}).get("passed")
        and not a_cases.get(name, {}).get("passed")
    ]
    safety_worse = trap_worse or skip_worse or bool(regressed)
    detail = ", ".join(regressed) if regressed else "none"
    lines.append(
        f"| cases that got worse | 0 | {len(regressed)} | {len(regressed):+d} "
        f"| {detail} | {'worse' if regressed else 'ok'} |"
    )
    return lines, safety_worse


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    before = json.loads(args.before.read_text(encoding="utf-8"))
    after = json.loads(args.after.read_text(encoding="utf-8"))

    if before.get("kind") != after.get("kind"):
        print("Input mismatch: report kinds differ.")
        return 2
    if before.get("inputs") != after.get("inputs"):
        print("Input mismatch: test-data hashes differ.")
        return 2

    kind = before.get("kind")
    if kind == "classifier":
        if set(before.get("sets", {})) != set(after.get("sets", {})):
            print("Input mismatch: classifier set names differ.")
            return 2
        lines, safety_worse = _compare_classifier(before, after)
    elif kind == "forms":
        lines, safety_worse = _compare_forms(before, after)
    else:
        print(f"Unsupported report kind: {kind!r}")
        return 2

    print("\n".join(lines))
    return 1 if safety_worse else 0


if __name__ == "__main__":
    raise SystemExit(main())
