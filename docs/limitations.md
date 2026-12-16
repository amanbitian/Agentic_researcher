# Known limitations and blockers

## Not verified (needs your machine, account or permission)

1. **General web search** needs SearXNG. Without it only scholarly and code APIs are searched, which found
   nothing about consumer or hobby hardware. It ran live in Docker Desktop on Windows; its search engines vary
   in what they return from one run to the next.
2. **Other providers.** SearXNG, arXiv, OpenAlex, Crossref, GitHub and page fetches were used live. Semantic Scholar, Unpaywall,
   Europe PMC, Tavily and RSS were not. See `providers.md` for unverified terms.
3. **Embedding, reranker and NLI models** run on this machine's CPU only (Windows, Zen 5 with native bfloat16).
   Not tried on a GPU, on Linux, or on a CPU without bfloat16, where indexing will be slower.
4. **GPU behaviour.** Throughput at 1, 2 and 4 requests in flight was measured once per model
   (`evals/benchmarks/`); VRAM was not.
5. **Experiment sandbox:** the container command and approval flow are tested; no container was ever run.
6. **Ubuntu and WSL2, the systemd unit, LAN/TLS mode:** not tried. Only Windows 11 was tested.
7. **Evaluation labels** are AI-written and unreviewed; several ablation rows are not measured.

## Differences from the specification

- No Qdrant backend. Vectors live in SQLite and are compared exactly, a batch at a time, so search slows as the
  library grows.
- No OCR: scanned PDFs are rejected with a message. PDF parsing uses pypdf (PyMuPDF's licence did not fit), so
  multi-column layouts and tables extract worse.
- No PyMuPDF/Docling layout anchors: PDF locators are page and character offsets.
- The model cannot call a calculator during research; arithmetic checking is the deterministic number match, and
  the calculator is available through the API and MCP.

## Behavioural limits

- Source quality is judged only from the kind of page (official, paper, news, forum, shop), not its content.
- "Supported" means the model agreed that the quote supports the claim. It rejects little, so do not read it as
  independent confirmation. It does not mean the source is right.
- **Similar products get mixed.** A report can gather facts about several variants of a board or model. A rule
  rejects a claim that borrows a product name from your question when its source never says it, but it cannot
  tell variants apart when the source does. Check the cited source before wiring or buying anything.
- The model sometimes marks compatible statements as contradicting ("all five outputs support DShot" against
  "outputs 1 to 4 support bidirectional DShot"), which shows both as disputed.
- Sites that refuse automated fetches (HTTP 403) are not read. PDFs with broken font encoding yield garbled
  text, and quotes from the garbled parts are rejected.
- In one live session the API once did not answer for over 20 seconds during a run. The cause was not found.
- Text only: the app cannot read or produce diagrams, schematics or other images.
- Models are released when no run is active, by the worker that loaded them. Stopping the app mid-run leaves
  them loaded in Studio.
- Verification is one or two local models' judgement plus rules; it is not ground truth. The rules alone let
  through 10 of 16 twisted claims in the adversarial set, so the models carry most of the check.
- The fast model's verdicts vary between identical runs: alone it refused 14 to 15 of 16 twisted claims.
- Independence detection (DOI/arXiv origin, copied words, links between pages) misses paraphrased syndication.
- The same proposition under two objectives is stored as two claims; the summary states it once.
- Cancel and pause are cooperative: a request already in flight finishes.
- A section is written from its own claims and up to 8 related ones picked by shared words, so it can still miss
  evidence filed elsewhere. The check against "there is no such evidence" sentences matches English phrasings
  only, and does not cover a section's list of gaps, which is labelled as being about that section's evidence.
- One worker process; the rate limiter is per process and in memory.
- Parsing runs in a child process, not an OS sandbox.
- The UI needs a JavaScript build (`frontend/dist`); the API works without it.
- Feedback acts narrowly: rejected statements are refused later and poorly rated sources rank lower. Nothing is
  trained or calibrated.
- Indexing passages for search by meaning takes CPU time during a run: about 6 passages a second, roughly 3 to 4
  minutes for a standard web run.
- The NLI classifier is shown the quote alone. On whole passages it raised 9 false contradictions in 261; on quotes
  it raised none, but it cannot then notice a contradiction that depends on the surrounding text.
- The sentence checker is a small model and varies between runs. It removed "the evidence does not establish..."
  from a direct answer until its instructions were changed; removed sentences are now kept in the section's audit.
- A research run now makes about three times as many model calls as before (result rating, plan review, second
  opinions, sentence checks). One standard run took about 16 minutes and used 410k of 600k input tokens.
- Status of each reported research-quality defect: `quality-fixes.md`.
- Web search depends on the engines SearXNG has enabled (DuckDuckGo and Google in this setup). Several runs in a
  few hours got both refusing for an hour or more, and arXiv and OpenAlex reached their daily limits (200 and 90).
  Such a run still publishes, lists the failed searches, and has much weaker evidence.
- Findings can concern a different model or version from the one you use; the report names it but does not
  filter it out.
- A disagreement found by rules alone needs similar wording, so two contradicting statements phrased very
  differently are listed only if a model judged them in conflict.
