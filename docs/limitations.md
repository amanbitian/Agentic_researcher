# Known limitations and blockers

## Not verified (needs your machine, account or permission)

1. **Dual GPU Studio integration.** The service was not running and was not started: its example configuration
   frees busy ports by ending processes and would load models. The gateway follows the API read from Studio's
   source and is tested against a fake. Run `scripts/smoke_studio.py --yes` with Studio up.
2. **Live search and fetch.** No provider API or web page was requested. See `providers.md` for unverified terms.
3. **Embedding, reranker and NLI models.** None are downloaded (several GB; needs your go-ahead). Dense, fusion,
   rerank and NLI code has never run with real weights.
4. **GPU behaviour.** No throughput, latency, VRAM or concurrency measurement exists.
5. **SearXNG** and the compose file: not run (Docker engine was stopped).
6. **Experiment sandbox:** the container command and approval flow are tested; no container was ever run.
7. **Ubuntu and WSL2, the systemd unit, LAN/TLS mode:** not tried. Only Windows 11 was tested.
8. **Evaluation labels** are AI-written and unreviewed; several ablation rows are not measured.

## Differences from the specification

- No Qdrant backend. Vectors live in SQLite and are compared by brute force, adequate to roughly 200,000 passages.
- No OCR: scanned PDFs are rejected with a message. PDF parsing uses pypdf (PyMuPDF's licence did not fit), so
  multi-column layouts and tables extract worse.
- No PyMuPDF/Docling layout anchors: PDF locators are page and character offsets.
- The model cannot call a calculator during research; arithmetic checking is the deterministic number match, and
  the calculator is available through the API and MCP.

## Behavioural limits

- Verification is one local model's judgement (plus deterministic checks); it is not ground truth.
- Independence detection (DOI/arXiv origin, identical or near-identical text) misses paraphrased syndication.
- The same proposition under two objectives is stored as two claims; the summary states it once.
- Cancel and pause are cooperative: a request already in flight finishes.
- One worker process; the rate limiter is per process and in memory.
- Parsing runs in a child process, not an OS sandbox.
- The UI needs a JavaScript build (`frontend/dist`); the API works without it.
- Feedback ratings are stored but nothing learns from them.
