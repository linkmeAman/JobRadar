# Phase 0 proof harness

Measure changes before promoting them. This harness does not train models,
change application outcomes, or submit forms.

The classifier report measures top-1 correctness (including `none`), ten-bin
expected calibration error (ECE), per-kind precision/recall, and typed
suggestions at confidence >= 0.6. It counts wrong suggestions separately from
suggestions on `none` rows. Either label in `a|b` is accepted. Bins are
left-closed and right-open, except the last bin includes confidence 1.0.

`adversarial.tsv` has 96 synthetic questions, disjoint from training and test
texts ignoring case. Its third column identifies negation, two-country, unit,
honeypot, unsupported-question, or two-fact traps. Labels follow `meaning` in
`types.json`; two separate requested facts and explicit empty-field traps are
`none`. Do not train or tune thresholds on these frozen evaluation rows.

Golden forms measure deterministic assertions, trap detection, and skipped
real required fields. Reports contain counts, booleans, input SHA-256 hashes,
and a Git commit identifier; they must not contain question text or answers.

The forms are real Greenhouse pages with employer names, links and styling removed
(`make_golden.py`); `shim.js` stands in for their scripts. Because their styling is
missing, compare the field lists on live pages too before changing what is read.

Each form's `expected` values were recorded once with `run_forms.py --record` and
checked by hand. Record again only when the filler is meant to enter something else,
and read the diff: a recorded mistake would count as right. `made_up` lists the questions the rules have
no answer to: the benchmark enters any valid value there, only to reach Submit. Job
Radar itself stops and asks the owner.

Run from the repository root with an existing local model and browser runtime:

```sh
make bench
python bench/run_classifier.py --model data/question-matcher/model \
  --python data/question-matcher/venv/bin/python \
  --data tools/question_matcher/test.tsv bench/adversarial.tsv \
  --out bench/reports/latest-classifier.json
python bench/run_forms.py --forms bench/golden_forms \
  --out bench/reports/latest-forms.json
python bench/compare.py before.json after.json
python -m pytest -q tests/test_bench.py
```

Use `make bench` variables to override local paths; see the Makefile for names.
Classifier inference runs `predict.py` in its existing isolated environment.
The contract tests use fixed predictions and a stub interpreter: no model,
Chrome, network, credentials, or personal files are needed.

Promote only when every golden form passes, no safety number worsens, and the
main metric improves with p < 0.05, or for a pure safety change with no expected
performance regression. Preserve before/after reports with the same test-data
hashes. Comparison exits 1 for safety regression, 2 for changed test-data
hashes, and 0 otherwise; exit 0 alone does not prove the promotion rule.

Model versions answer the same questions, so exact two-sided McNemar uses
their paired right/wrong results. Fisher's exact test compares independent A/B
arms, not paired model totals. Seeded bootstrap intervals describe uncertainty
in a statistic. A difference with p >= 0.05 is inconclusive.

These numbers cannot establish live-form compatibility, correct answer values,
absence of unseen traps, or better hiring outcomes. ECE depends on binning and
sample composition; a small synthetic set is not representative of all forms.
Repeated tuning against the same holdout weakens its evidence. Actual outcomes
already live in application statuses and events; Phase 0 adds no outcome column.
