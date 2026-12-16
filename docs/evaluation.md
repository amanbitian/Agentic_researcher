# Evaluation

## Method

`python scripts/run_evals.py` uses `evals/datasets/v1.json`: 34 synthetic tasks over 33 invented documents,
covering support, contradiction, neutral evidence, numeric traps, retractions, incorrect citations, duplicate
origins, unanswerable questions, prompt injection, parser failures and privacy. The test partition (20 tasks) is
frozen by hash; change it only deliberately, with `--freeze`.

**The labels were written by the AI agent that built the app and have not been checked by a person.** Treat the
suite as a regression test, not as evidence of research quality. Judges are local only; `--live` adds your Studio
model as a claim verifier.

Rows that need something unavailable say `not run`. Nothing is estimated.

## Measured results

Windows 11, Ryzen 9 9950X3D, offline run of 16 December 2026 (raw JSON in `evals/reports/`).

| Configuration | Status | Result |
| --- | --- | --- |
| 1 baseline: search then summarise | not run | needs a live model |
| 2 lexical only | measured | test recall@5 1.00, MRR 1.00, nDCG 0.995 (17 queries) |
| 3 dense, 4 fusion, 5 reranker | not run | no local embedding model |
| 6a grounding and deterministic checks | measured | 5/5 numeric traps flagged, 3/3 fabricated quotes rejected, 0/8 false numeric alarms |
| 6b NLI triage | not run | no NLI model |
| 6c LLM verifier | not run | Studio was not running |
| 7 adaptive planning and counter-evidence | not run | needs a real model |
| 8 caches (retrieval) | measured | median query 0.76 ms cold, 0.31 ms warm |
| 8 batching, routing, concurrency | not run | needs real throughput |
| 9 whole pipeline | plumbing only | stand-in model completes in about 0.8 s; says nothing about quality |

All 12 regression gates passed (quote location, fabricated-quote rejection, numeric checks, retraction,
source-family grouping, delimiter forging, parser failures, no outbound requests for private runs, recall floor,
citation grounding, frozen split).

A recall of 1.00 on 33 short documents means the corpus is easy, not that retrieval is solved. For unanswerable
questions lexical search still returned up to two passages: abstaining depends on verification, not retrieval.

## Live runs, 16 December 2026

Qwen3.8-27B (reasoning, R9700) and Qwen3.5-9B (fast, RX 9070 XT), keyless scholarly APIs, no web search.
These are single runs, not benchmarks.

| Question | Outcome |
| --- | --- |
| Portable monitor buying guide | No relevant evidence in scholarly sources; reported as partial, nothing invented |
| SpeedyBee AIO wiring diagram | Same: nothing found, reported as partial |
| OLED vs IPS LCD for a portable monitor | Completed with cited sections; 55 claims, all judged supported |

Defects found only by live runs, now fixed and covered by tests: verdicts dropped because the model returned
claim text instead of ids; quotes rejected over PDF line-break hyphenation; internal claim ids in report prose;
over-strict arXiv, GitHub and Hugging Face queries; off-topic pages fetched.

## Targets

No speed-up or quality target from the specification is claimed. To measure them: start Studio, run with `--live`,
configure the embedding and reranker models, add human-labelled tasks, and compare reports with the same
`dataset_version`.

## Other checks

| Suite | Result on 16 December 2026 |
| --- | --- |
| `pytest backend/tests` | 91 passed (offline, fixtures) |
| `npm run e2e` | 12 passed: 6 journeys on desktop and mobile viewports in Edge, with axe WCAG 2 A/AA checks |
