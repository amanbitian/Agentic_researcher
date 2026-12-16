# Operations

## Configuration

Lowest to highest precedence: built-in defaults, `agentic.toml` (copy `agentic.example.toml`), `AR_*`
environment variables, then changes saved in the Settings screen (versioned in the database; only edited keys
are stored). Network binding, TLS and remote-endpoint trust can only be set in the file.

Keys go in the environment or `data/secrets.env` (see `.env.example`). They are never shown in the UI.

## Dual GPU Studio

The app is a client of Studio. By default you start Studio yourself; it can also start it for you.

### Let the app start Studio

Copy `deploy/studio/agentic.dual_gpu.example.toml`, set your paths, GPUs and two models (`ar-reasoning`,
`ar-fast`), then in `agentic.toml`:

```toml
[inference]
autostart = true
studio_dir = "C:/path/to/Dual_gpu_setup"
studio_config = "C:/path/to/your/agentic.dual_gpu.toml"
fast_alias = "ar-fast"
reasoning_alias = "ar-reasoning"
default_context_window = 32768
max_concurrency_per_alias = 2
```

At start-up `scripts/serve.py` runs Studio's own launcher if nothing is listening. A Studio that is already
running is left as it is. The app refuses a Studio config unless `cleanup_ports_on_start` and `kill_busy_ports`
are both `false`, so starting it never ends other processes. Studio keeps running after the app exits; stop it
from its Service page. These four settings can only be set in the file.

### Or start it yourself

1. Start Studio the way you normally do (its `launch_service.py --start --config <your toml>`).
2. Load the models you want, or let Studio load them on demand.
3. In **Models & GPU**, check both roles show `ok`, then press **Test roles**.

Roles: `fast` (extraction, triage, follow-up) and `reasoning` (planning, important verification, synthesis).
Blank aliases are filled from the models Studio reports as loaded, by size. Set aliases in Settings or per run.
The app unloads only models that its own requests caused to load. Requests turn model thinking off and ask Studio
not to archive prompts. If Studio is unreachable a run pauses at planning without using up its retries; resume it
when Studio is back. There is no fallback to any other model server.

## Model use and measurement

- `inference.max_concurrency_per_alias = 2` is what the measurement below supported on this machine.
- `inference.thinking_budgets = { conflict = 1500 }` lets one role reason before answering, with that many extra
  output tokens. All roles answer directly by default.
- `retrieval.llm_rerank = false` turns off the model's rating of search results and passages (fewer calls).
- `python scripts/bench_concurrency.py`, `python scripts/run_verifier_bench.py --live` and
  `python scripts/export_reviews.py` measure throughput, verification, and export your reviews as test cases.

## Search providers

General web search needs a SearXNG instance with the JSON format enabled (`deploy/compose.yml`). To run the
bundled one, create `deploy/.env` with `SEARXNG_TAG=` (an image tag) and `SEARXNG_SECRET=` (a long random
string), then `docker compose -f deploy/compose.yml up -d searxng`. It listens on `127.0.0.1:8888` only and does
not restart with Docker unless you change `restart` in the compose file. Without it,
runs use the scholarly and code APIs only. Enable, disable, cap and test providers in Settings. Paid plans are
not supported. See `providers.md`.

## Retrieval models

Without local models retrieval is lexical (BM25) and the UI says `degraded`. To add search by meaning, a reranker
and an NLI classifier (about 5.5 GB):

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-models.txt
```

```powershell
.\.venv\Scripts\python.exe scripts\download_models.py
```

The second command downloads pinned revisions of `BAAI/bge-m3`, `BAAI/bge-reranker-v2-m3` and
`cross-encoder/nli-deberta-v3-base` into the Hugging Face cache (`~/.cache/huggingface`, or `HF_HOME`) and prints
the `[retrieval]` lines to add to `agentic.toml`. Models load from disk only (`HF_HUB_OFFLINE`), on the device in
`retrieval.device` (default `cpu`, so they take no GPU memory from Studio). Then index what is already in the
library (about 6 passages a second on a fast desktop CPU):

```powershell
.\.venv\Scripts\python.exe scripts\build_index.py
```

Set `retrieval.rerank = false` to keep the reranker installed but unused; the measurements in `evaluation.md` are why
this machine does. Remove a model line from `agentic.toml` to go back.

## Running

`python scripts/serve.py` starts the API and one worker. `--no-worker` runs the API only; start the worker with
`python -m app.worker` from `backend/`. Ubuntu service file: `deploy/systemd/`. Watchlists run only while the
worker is running.

## Health and troubleshooting

- `python scripts/doctor.py` — local checks, no research requests.
- `GET /healthz` — liveness. **Overview** and **Models & GPU** show component state, queue and provider errors.
- Run paused, reason plan review: approve the plan on its page.
- Run paused, model unavailable: start Studio, then Resume.
- Run partial: read “Limitations and gaps” in the report; raise the budget and rerun if needed.
- Task failed: **Retry** rewinds to the failed stage and keeps completed work.

## Backup and restore

```powershell
.\.venv\Scripts\python.exe scripts\backup.py D:\backups
```

```powershell
.\.venv\Scripts\python.exe scripts\restore.py D:\backups\agentic-<timestamp> --replace
```

Backup is safe while the app runs; stop the app before restoring. Every file is checksum-verified before anything
is written, and `--replace` renames the old data folder aside instead of deleting it. Tokens and keys are not
included.

## Upgrades

The database is migrated on start. Back up first. Prompt, parser, chunker and ranking versions are part of cache
keys, so upgrades do not reuse stale derived results.
