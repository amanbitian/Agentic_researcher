# API

Base URL `http://127.0.0.1:8765`. No authentication on loopback. In LAN mode (`allow_lan`) every `/api` route
needs `Authorization: Bearer <token>` (the token is in `data/auth_token`). Errors are `{"error": {"type", "message"}}`. Lists take `limit` and `offset`. Full schemas:
[openapi.json](openapi.json), also served at `/api/v1/openapi.json`.

- `POST /api/v1/runs` returns 202; send `Idempotency-Key` to make retries safe.
- `GET /api/v1/runs/{id}/stream` is server-sent events (`event: run`, then `event: end`); resume with `Last-Event-ID`.
- Exports: create with `POST /api/v1/reports/{id}/export`, then download `GET /api/v1/exports/{id}`.

## MCP server (optional)

`python -m app.mcp_server` from `backend/`, stdio transport. Tools: `list_runs`, `get_report`, `get_claim`,
`search_sources`, `calculate`, and `start_research` only with `AR_MCP_ALLOW_RUNS=1`. Local-library and private-run
content needs `AR_MCP_ALLOW_PRIVATE=1`. Not tried with a real MCP client; the protocol is tested over stdio.

## Endpoints

| Method | Path |
| --- | --- |
| POST | `/api/v1/analysis/calculate` |
| GET | `/api/v1/claims/{claim_id}/evidence` |
| POST | `/api/v1/claims/{claim_id}/review` |
| GET | `/api/v1/collections` |
| POST | `/api/v1/collections` |
| DELETE | `/api/v1/collections/{collection_id}` |
| POST | `/api/v1/collections/{collection_id}/imports` |
| GET | `/api/v1/collections/{collection_id}/sources` |
| POST | `/api/v1/collections/{collection_id}/upload` |
| GET | `/api/v1/evals/runs` |
| POST | `/api/v1/evals/runs` |
| GET | `/api/v1/evidence/{evidence_id}/context` |
| GET | `/api/v1/experiments` |
| POST | `/api/v1/experiments/plan` |
| GET | `/api/v1/experiments/{experiment_id}` |
| POST | `/api/v1/experiments/{experiment_id}/approve` |
| POST | `/api/v1/experiments/{experiment_id}/cancel` |
| POST | `/api/v1/experiments/{experiment_id}/run` |
| GET | `/api/v1/exports/{export_id}` |
| GET | `/api/v1/feedback` |
| POST | `/api/v1/feedback` |
| GET | `/api/v1/inference/aliases` |
| GET | `/api/v1/inference/capabilities` |
| POST | `/api/v1/inference/probe` |
| GET | `/api/v1/library/graph` |
| GET | `/api/v1/library/search` |
| GET | `/api/v1/passages/{passage_id}` |
| GET | `/api/v1/presets` |
| GET | `/api/v1/providers` |
| GET | `/api/v1/providers/health` |
| POST | `/api/v1/providers/{provider_id}/test` |
| GET | `/api/v1/reports` |
| GET | `/api/v1/reports/{report_id}` |
| GET | `/api/v1/reports/{report_id}/diff` |
| POST | `/api/v1/reports/{report_id}/export` |
| GET | `/api/v1/reports/{report_id}/sections` |
| POST | `/api/v1/reports/{report_id}/sections/{section_id}/revise` |
| GET | `/api/v1/reports/{report_id}/versions/{version}` |
| GET | `/api/v1/runs` |
| POST | `/api/v1/runs` |
| DELETE | `/api/v1/runs/{run_id}` |
| GET | `/api/v1/runs/{run_id}` |
| GET | `/api/v1/runs/{run_id}/budget` |
| POST | `/api/v1/runs/{run_id}/cancel` |
| GET | `/api/v1/runs/{run_id}/claims` |
| GET | `/api/v1/runs/{run_id}/conflicts` |
| GET | `/api/v1/runs/{run_id}/events` |
| GET | `/api/v1/runs/{run_id}/objectives` |
| POST | `/api/v1/runs/{run_id}/pause` |
| GET | `/api/v1/runs/{run_id}/plan` |
| PATCH | `/api/v1/runs/{run_id}/plan` |
| GET | `/api/v1/runs/{run_id}/queries` |
| POST | `/api/v1/runs/{run_id}/rerun` |
| POST | `/api/v1/runs/{run_id}/resume` |
| POST | `/api/v1/runs/{run_id}/retry` |
| GET | `/api/v1/runs/{run_id}/sources` |
| GET | `/api/v1/runs/{run_id}/stream` |
| GET | `/api/v1/runs/{run_id}/tasks` |
| GET | `/api/v1/settings` |
| PUT | `/api/v1/settings` |
| DELETE | `/api/v1/sources/{source_id}` |
| GET | `/api/v1/sources/{source_id}/versions/{version}` |
| GET | `/api/v1/system/health` |
| GET | `/api/v1/system/metrics` |
| GET | `/api/v1/watchlists` |
| POST | `/api/v1/watchlists` |
| PATCH | `/api/v1/watchlists/{watchlist_id}` |
| GET | `/api/v1/watchlists/{watchlist_id}/history` |
| POST | `/api/v1/watchlists/{watchlist_id}/run` |
| GET | `/healthz` |
| GET | `/{path}` |
