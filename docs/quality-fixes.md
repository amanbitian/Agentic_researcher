# Research-quality defects: status of the 65 reported items

Status: **Fixed** = implemented and covered by a test or a measured run. **Partly** = the main failure is addressed,
with the stated gap. **Blocked** = needs something not on this machine.

Tests are in `backend/tests/`, mostly `test_quality.py`, `test_discovery.py`, `test_retrieval_quality.py`,
`test_report_quality.py` and `test_model_use.py`.

## Planning and intent

| # | Status | What changed |
| --- | --- | --- |
| 01 | Fixed | A plan is checked against the goal (named things, shared subject, and a model review) and rewritten once if it drifted |
| 02 | Partly | A question about your own project or device is recognised; the planner is told and the report says it cannot see it. Private evidence still has to be attached by you |
| 03 | Fixed | Plan audit before any search |
| 04 | Fixed | Each objective lists requirements; it is covered only when each has a supported claim |
| 05 | Partly | Up to five competing hypotheses are planned and up to three searched; no verdict is recorded per hypothesis |
| 06 | Fixed | A query with a different intent is not a duplicate unless its words are identical |

## Search and discovery

| # | Status | What changed |
| --- | --- | --- |
| 07 | Fixed | Queries are routed to providers by topic (keyword rules) |
| 08 | Partly | The local model rates search results by meaning; fetched passages are also searched by meaning (BGE-M3) |
| 09 | Partly | Deeper in later rounds; a second page from SearXNG and OpenAlex when results are thin |
| 10 | Fixed | A query is `done`, `partial` or `failed`, with each provider's outcome |
| 11 | Fixed | One retry after a short wait, then the other free providers |
| 12 | Fixed | A recoverable download failure is tried again, once now and once later |
| 13 | Fixed | Outgoing links are kept and classified; the readable text is unchanged |
| 14 | Fixed | Up to three primary sources per page are followed, one level deep |
| 15 | Partly | Crossref preprint-to-published DOI is followed; there is no separate freshness search |

## Documents

| # | Status | What changed |
| --- | --- | --- |
| 16 | Fixed | Abstract and paywall pages are marked as such (heuristic) |
| 17 | Partly | The page's title is checked against the search result; DOI and document version are not compared |
| 18 | Partly | Layout extraction for broken PDF tables and table headings carried with rows; no table parser |
| 19 | Partly | The section's opening and the document's abbreviations travel with a passage; chunking is unchanged |
| 20 | Partly | Metadata and retraction are refreshed when a source is fetched again; nothing re-checks on a schedule |

## Retrieval

| # | Status | What changed |
| --- | --- | --- |
| 21 | Fixed | BGE-M3 runs locally and is combined with word search. Measured gain on the real library is modest (`evaluation.md`) |
| 22 | Fixed | BGE reranker configured and benchmarked. It is off by default: no clear gain over the model rating, at about 14 s more per question |
| 23 | Fixed | Ranking is weighted by the kind of source; retracted work is excluded |
| 24 | Fixed | Later rounds retrieve for the unmet requirements and new queries |
| 25 | Fixed | Changing the embedding model queues old passages; `scripts/build_index.py` indexed 5,561 with BGE-M3 |
| 26 | Fixed | Exact search in batches, with no corpus cap; no approximate index |
| 27 | Fixed | The verifier marks claims that are off the question; they are not written up |

## Claims and verification

| # | Status | What changed |
| --- | --- | --- |
| 28 | Fixed | A figure the source gives for a different subject is rejected |
| 29 | Fixed | Abbreviations are read as the document defines them |
| 30 | Fixed | Units must be of the same kind; 1.5 GB and 1500 MB match |
| 31 | Fixed | A count cannot become a percentage. Denominators are judged by the models only |
| 32 | Fixed | As 28 |
| 33 | Fixed | A reversed direction is rejected |
| 34 | Fixed | Sentences that differ in negation, direction, figures, version or code are never merged |
| 35 | Fixed | A version the source never names is rejected |
| 36 | Fixed | Figures, and critical claims on weaker sources, need both models; one weak source does not settle a critical claim |
| 37 | Partly | Opinions and hypotheses are labelled and the writer is told; they are not in a separate section |
| 38 | Fixed | Wider context with section, table heading and abbreviations |
| 39 | Partly | An NLI model can veto a supporting verdict. Threshold 0.8 checked on 24 unreviewed cases and 261 real pieces of evidence; not calibrated on human labels |
| 40 | Fixed | Disagreement between models, or with NLI, downgrades the claim |
| 41 | Partly | Sources that copy the same words or link to each other count once; paraphrased syndication is missed |
| 42 | Fixed | Verification cache keys include the models and prompt version |

## Completion

| # | Status | What changed |
| --- | --- | --- |
| 43 | Fixed | Coverage follows requirements, not claim counts |
| 44 | Fixed | Contested objectives get follow-up searches that describe the disagreement |
| 45 | Fixed | Different versions cannot contradict; the model is told to check conditions |
| 46 | Fixed | 30 pairs per objective, most important first, in batches (still a limit) |
| 47 | Fixed | Progress counts requirements met, independent sources and objectives covered |
| 48 | Fixed | A report cannot be `complete` with a requirement or section missing; follow-up is bounded by the round limit |
| 49 | Fixed | A section that could not be written is shown as missing |

## Reports

| # | Status | What changed |
| --- | --- | --- |
| 50, 51 | Fixed | Every sentence of every paragraph kind is checked by rules and by a model |
| 52 | Fixed | Contradicting evidence is marked in the page and exports |
| 53 | Fixed | Findings are ranked by what the question asked, independence and source quality |
| 54 | Fixed | The report opens with a checked direct answer |
| 55 | Fixed | One mark per reference and role |
| 56 | Fixed | Discovered, screened, retrieved and cited are counted separately |
| 57 | Fixed | A revision recomputes the status |

## Models, budgets, evaluation

| # | Status | What changed |
| --- | --- | --- |
| 58 | Partly | Automatic choice uses context size and model size, not a capability test |
| 59 | Fixed | `inference.thinking_budgets` per role; off by default and not tried on the real models |
| 60 | Fixed | A run's chosen models and their context sizes apply at every stage |
| 61 | Fixed | Measured: two requests in flight gave about 70% more throughput, four only 8% more; the setting is 2 |
| 62 | Fixed | Input and output are reserved together and settled on cancellation |
| 63 | Partly | 24 adversarial cases; written by the AI agent, **not reviewed by a person** |
| 64 | Fixed | Lexical, dense, fused, reranked, NLI and model-verified configurations are measured; the test corpus is too easy to separate the retrieval ones |
| 65 | Partly | A claim you reject is refused later, a source you rate 1 or 2 ranks lower, reviews export as test cases; nothing is calibrated automatically |

## Found by rerunning the same question

| Defect seen in a report | Change | Checked how |
|---|---|---|
| The question's own allegation was never searched, so reports of it were missed | The question is always the first query and its best results are read first; the planner must name competing explanations | Unit tests; **not yet seen working in a live run**: the search engines were refusing |
| Key findings came mostly from one support page, repeated each other | The local model rates findings against the question; near-repeats and more than two per source are left out | Unit tests; live run gave 5 findings from 4 sources |
| "These reports" with the sentence that introduced them removed | A sentence after a removed one is replaced by the claim it came from, or dropped | Unit tests; the live runs since removed no sentence |
| Unrelated facts listed as disagreements | Both must be about the same thing and differ in a figure or a negation; version numbers are not figures | Unit tests and the stored claims of two runs (none listed) |
| A search every engine refused was recorded as finding nothing | It is a failed search and the report says so | Unit test and a live run |
| That empty answer was saved and reused by later runs | Empty answers are not saved | Unit test |
