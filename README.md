# Agentic Researcher

A local-first research and evidence-verification workbench. It plans an investigation, searches free sources,
retrieves and stores what it actually read, extracts claims with exact quotes, checks them, and writes a report
whose citations open the quoted passage. Inference goes to your own
[Dual GPU Studio](docs/operations.md#dual-gpu-studio) over its OpenAI-compatible API. External spend is ₹0.

**State of verification (16 Dec 2026).** Tested offline against synthetic fixtures, and run live on Windows 11
against Dual GPU Studio on two AMD GPUs with keyless scholarly APIs and web search through SearXNG in Docker.
The experiment sandbox, Ubuntu and WSL are **not** verified. See [known limitations and blockers](docs/limitations.md).

## Requirements

- Python 3.11+ (tested: 3.12.10) with SQLite 3.43+ (FTS5)
- Node.js 20+ to build the web UI (tested: 26.12.1)
- Dual GPU Studio running on `http://127.0.0.1:8090` for real research
- Optional: Docker for SearXNG and sandboxed experiments

## Setup

Ubuntu or WSL2:

```bash
python3 scripts/bootstrap.py
```

```bash
.venv/bin/python scripts/serve.py
```

Windows 11 (PowerShell):

```powershell
py scripts\bootstrap.py
```

```powershell
.\.venv\Scripts\python.exe scripts\serve.py
```

Open the link it prints. With WSL2, run the backend inside WSL and open the link in a Windows browser.

There is no sign-in: anything running on this computer can use the app. A token is required only in LAN mode.

To look around without Studio or network, add `--fixture`: synthetic sources and a rule-based stand-in model,
labelled on every screen and kept in `data-fixture/`.

## Check the installation

```powershell
.\.venv\Scripts\python.exe scripts\doctor.py
```

```powershell
.\.venv\Scripts\python.exe scripts\smoke_studio.py --yes
```

The second command is the opt-in live test of the model integration. It may load a model.

## Test and evaluate

```powershell
.\.venv\Scripts\python.exe -m pytest backend/tests -q
```

```powershell
npm --prefix frontend run e2e
```

```powershell
.\.venv\Scripts\python.exe scripts\run_evals.py
```

## Documentation

- [docs/quality-fixes.md](docs/quality-fixes.md): research-quality defects and what was done about each

| Topic | File |
| --- | --- |
| Architecture, component contracts, schema, caches | [docs/architecture.md](docs/architecture.md) |
| HTTP API and MCP server | [docs/api.md](docs/api.md), [docs/openapi.json](docs/openapi.json) |
| Operations: config, providers, models, backup, health | [docs/operations.md](docs/operations.md) |
| Provider terms and limits | [docs/providers.md](docs/providers.md) |
| Security and threat model | [docs/security.md](docs/security.md) |
| Evaluation method and measured results | [docs/evaluation.md](docs/evaluation.md) |
| Requirement to implementation to test | [docs/traceability.md](docs/traceability.md) |
| Known limitations and blockers | [docs/limitations.md](docs/limitations.md) |
| Dependencies and licences | [docs/dependencies.md](docs/dependencies.md) |
