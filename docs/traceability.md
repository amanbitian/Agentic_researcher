# Traceability: requirement → implementation → test

Tests are in `backend/tests/` unless marked E2E (`frontend/e2e/workbench.spec.ts`). All use fixtures; "live" gaps
are in `limitations.md`.

| Requirement (phase) | Implementation | Test or check |
| --- | --- | --- |
| Only inference path is Studio; typed envelopes, bounded queues (1) | `inference/gateway.py` | `test_no_model_means_unavailable_never_a_fallback`, `test_context_budget_and_cancellation`, `test_headers_protect_privacy_and_thinking_is_off` |
| Schema validation, corrective retry, escalation (1) | gateway `complete` | `test_invalid_output_is_corrected_then_escalated`, `test_unsupported_response_format_is_dropped`, `test_truncated_stream_is_not_accepted` |
| Optional Studio start that cannot end processes | `inference/studio.py` | `test_studio.py`; used live |
| Do not disturb Studio's models (1) | `release_loaded` | `test_releases_only_models_it_caused_to_load` |
| Durable tasks, leases, idempotency (1) | `orchestration/queue.py`, `worker.py` | `test_crashed_worker_lease_is_reclaimed_without_duplicates`, `test_crash_between_artifact_and_commit_is_retried`, `test_restart_persists_state`, `test_idempotency_key` |
| Pause, resume, cancel, retry, partial report (1) | `orchestration/runs.py`, `coordinator.py` | `test_pause_*`, `test_cancel_*`, `test_retry_after_failed_stage`, `test_model_unavailable_pauses_without_consuming_attempts` |
| SSE replay (1) | `api/v1/runs.py`, `api/client.ts` | `test_events_replay_in_order`, E2E run journey |
| Deterministic budgets (1) | `orchestration/budgets.py` | `test_budget_reserve_reconcile_and_hard_stop`, `test_source_budget_exhaustion_yields_partial` |
| Free-only providers, quotas (2) | `providers/` | `test_free_only_fails_closed`, `test_tavily_refuses_an_account_with_pay_as_you_go`, `test_daily_cap_local_only_and_circuit_breaker` |
| SSRF-safe acquisition (2) | `security/urlguard.py`, `ingest/fetcher.py` | `test_unsafe_urls_are_rejected`, `test_any_private_answer_rejects_the_host_and_ip_is_pinned`, `test_redirect_to_private_address_is_blocked`, `test_hostile_responses`, `test_decompression_bomb_and_robots` |
| Parsing, immutable artifacts, locators (2) | `ingest/` | `test_parser_failures_are_contained`, `test_chunks_are_exact_slices_with_pages`, evaluation parser gate |
| Private library and boundaries (2) | `ingest/library.py` | `test_import_boundary_and_symlink_escape`, `test_private_library_never_reaches_search_providers`, `test_local_scope_makes_no_outbound_research_request` |
| Hybrid retrieval, degradation shown (3) | `retrieval/` | `test_rrf_and_fts_query`, evaluation recall gate, E2E library journey (lexical only) |
| Claim ledger, verbatim evidence, statuses (3) | `evidence/` | `test_quote_location_is_exact_not_paraphrase`, `test_numeric_checks`, `test_status_policy`, evaluation gates |
| Independence, duplicate origins (3) | `ingest/store.py` | `test_family_grouping_signals`, evaluation gate |
| Planning, gaps, new queries, stop rules (4) | `orchestration/stages.py` | `test_end_to_end_run_produces_grounded_report`, `test_query_deduplication`, `test_plan_review_and_edit` |
| Prompt-injection isolation (4) | `untrusted()` | `test_evidence_wrapper_cannot_be_closed_from_inside`, evaluation gate |
| Sectioned reports, revision, citations, exports (5) | `synthesis/` | `test_section_revision_creates_a_new_version`, `test_key_findings_state_a_repeated_claim_once`, `test_a_section_may_not_say_that_something_does_not_exist`, `test_a_question_with_no_claims_of_its_own_is_answered_from_related_ones`, E2E export hashes and diff |
| Workbench screens, review, accessibility (5) | `frontend/src/` | E2E all six journeys, desktop and mobile |
| Host/Origin checks, token in LAN mode, LAN opt-in with TLS (5) | `main.py`, `security/auth.py` | `test_local_use_needs_no_token_but_keeps_host_and_origin_checks`, `test_lan_mode_needs_the_token`, `test_settings_refuse_remote_inference_and_lan_without_opt_in`, `test_lan_binding_requires_opt_in_and_tls` |
| Redaction (5) | `observability/events.py` | `test_secrets_are_redacted` |
| Calculator, experiments with approval (6) | `evidence/checks.py`, `experiments/` | `test_calculator_accepts_arithmetic_only`, `test_experiment_needs_exact_approval_and_sandbox` |
| Watchlists and deltas (6) | `memory/watchlists.py` | `test_watchlist_runs_once_per_occurrence`, E2E |
| Relation graph (6) | `memory/graph.py` | library Relations view (manual check only) |
| Narrow MCP server (6) | `mcp_server.py` | `test_defaults_are_read_only_and_audited`, `test_private_runs_and_library_stay_hidden`, `test_stdio_protocol` |
| Deletion, backup, restore (6) | `memory/cleanup.py`, `scripts/` | `test_deleting_*`, `test_backup_restores_and_rejects_tampering` |
| Evaluation harness, frozen split (7) | `scripts/run_evals.py` | 12 gates, `evals/reports/` |
| Research-quality defects 01–65 | see `quality-fixes.md` | `test_quality.py`, `test_discovery.py`, `test_retrieval_quality.py`, `test_report_quality.py`, `test_model_use.py` |
