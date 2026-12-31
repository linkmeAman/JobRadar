# Question matcher

A small language model that reads the text of a form question and says which
known question it is. "How soon can you come on board?" and "Notice period
(days)" are both `notice_period`. Fixed rules then look up your own saved
answer. When the model is very sure, the whole question must match a known sentence
before that answer is filled in. Otherwise the dashboard shows a suggestion that
you confirm.

It is optional. Job Radar works the same without it.

## What it can and cannot do

- It sees question texts only. Your answers, resume and contact details are
  never given to it, in training or in use.
- It picks one of the types in `types.json`, or `none`. It writes no text and
  chooses no answer.
- By itself it answers only required questions about your LinkedIn profile, work
  permission, sponsorship, earlier work there, relatives working there, or an
  institution's name. It must be at least 85% sure, and the whole question must
  match a known sentence. A named country must be the job's own country, and a
  named employer must match the job's company. Additional clauses ask you. The
  answer comes from your saved facts; fixed rules still cover their usual plain
  wordings for other facts.
- Pay, start dates, promises and everything else wait for you: you press
  **Yes, use this** first.
- It works without a network. No account or API key is needed.
- It starts only when a form or the dashboard has open questions, at low priority, and
  stops again at once. Results are cached.

A suggestion is shown only when the model is at least 60% sure, the rules have
an answer for that type, and the answer fits the question's country, currency
and unit.

## Install

You need Python 3.14, about 2 GB of free disk during setup, and a network
connection for the downloads.

```bash
bash tools/question_matcher/setup.sh
```

It builds everything in `data/question-matcher/`, which git ignores:

1. a small Python environment to run the model (`venv`);
2. a second one to train it, removed at the end;
3. the base model, downloaded once (`base`), then trained on `questions.tsv`.

Nothing is installed anywhere else, and Job Radar's own `.venv` is not touched.
A working model is replaced only after the new one has been trained and has
answered a test question. Restart the dashboard afterwards, then check:

```bash
.venv/bin/python -m job_radar.auto_apply --check
```

It should print `Question suggestions: ready`.

**Remove it:** delete `data/question-matcher/`. Answers you confirmed stay,
because they are saved like any other answer.

## Why two setups give the same result

- The base model is one fixed revision, and each file must match its SHA-256.
- Every Python package has a fixed version and hash (`requirements-*.txt`).
- The training questions, their order and the random seed are fixed.
- `train.py` prints the SHA-256 of the model it made. The one for the current
  files is below. Another kind of processor can round differently, so there
  compare the scores instead.

## Results

Measured on `test.tsv`: 367 questions from 99 real forms, none of them in the
training data. 260 have a known type, 107 do not.

| | Questions |
|---|---|
| Right type first, of 260 | 233 |
| Right type among the first three, of 260 | 258 |
| Wrong type first, of 260 | 5 |
| A type given where there is none, of 107 | 17 |

With the 60% limit that Job Radar uses, 201 questions got a type and 5 of those
were wrong. That is why those wait for your confirmation. The answers it gives by
itself are far fewer: 10 of the 367 questions, none of them wrong, and none of the
96 trick questions in `bench/adversarial.tsv`.

The setup took about 7 minutes on a MacBook with an M1 chip and 8 GB of memory.
It keeps about 340 MB on disk; `base` (130 MB) is only needed to train again.
Model SHA-256 on that Mac, the same in two separate runs:
`1007a5cd6119e14b9e58c6d818329eefe2f8368e4e591a7717e4faf46c7cd516`

## Teach it something new

1. Add lines to `questions.tsv`: type, question, and `real` or `written`,
   separated by tabs. Use `none` for questions that must not get a suggestion.
   Replace company names with Acme, and never add an answer or a person's name.
2. For a new type, add it to `types.json` as well. `ask` is the standard
   wording that is given to the fixed rules, so they must already be able to
   answer it (`job_radar/form_answers.py`).
3. Never copy lines from `test.tsv`. They are there to measure the result.
4. Run `setup.sh` again and compare the numbers it prints with the ones above.

## Files

| File | Purpose |
|---|---|
| `types.json` | The known question types and their standard wording |
| `questions.tsv` | Training questions, from public forms or written for this |
| `test.tsv` | Labelled questions from other forms; `a\|b` means both are right |
| `train.py`, `predict.py` | Train and measure the model; use it |
| `setup.sh` | Does all of the above in one step |

The base model is [bge-small-en-v1.5](https://huggingface.co/BAAI/bge-small-en-v1.5)
by BAAI, under the MIT licence.
