CREATE TABLE settings_versions (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL, overrides TEXT NOT NULL, note TEXT);

CREATE TABLE runs (
  id TEXT PRIMARY KEY, goal TEXT NOT NULL, mode TEXT NOT NULL, status TEXT NOT NULL,
  stop_reason TEXT, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  started_at TEXT, finished_at TEXT, settings_version INTEGER, fixture INTEGER NOT NULL DEFAULT 0,
  request TEXT NOT NULL, round INTEGER NOT NULL DEFAULT 0, stage TEXT NOT NULL DEFAULT 'plan',
  no_progress INTEGER NOT NULL DEFAULT 0, active_seconds REAL NOT NULL DEFAULT 0,
  idempotency_key TEXT UNIQUE, parent_run_id TEXT REFERENCES runs(id), watchlist_id TEXT);
CREATE INDEX ix_runs_status ON runs(status, created_at);

CREATE TABLE run_versions (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  version INTEGER NOT NULL, request TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(run_id, version));

CREATE TABLE plans (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  version INTEGER NOT NULL, plan TEXT NOT NULL, created_at TEXT NOT NULL, author TEXT NOT NULL, UNIQUE(run_id, version));

CREATE TABLE objectives (id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  ord INTEGER NOT NULL, question TEXT NOT NULL, importance INTEGER NOT NULL, criteria TEXT,
  status TEXT NOT NULL DEFAULT 'unanswered', coverage TEXT);
CREATE INDEX ix_obj_run ON objectives(run_id);

CREATE TABLE tasks (
  id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE, kind TEXT NOT NULL,
  key TEXT NOT NULL UNIQUE, round INTEGER NOT NULL DEFAULT 0, objective_id TEXT, payload TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'pending', priority INTEGER NOT NULL DEFAULT 100, attempts INTEGER NOT NULL DEFAULT 0,
  max_attempts INTEGER NOT NULL DEFAULT 3, available_at REAL NOT NULL DEFAULT 0, lease_owner TEXT, lease_expires REAL,
  result TEXT, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE INDEX ix_tasks_claim ON tasks(status, priority, available_at);
CREATE INDEX ix_tasks_run ON tasks(run_id, status);

CREATE TABLE task_attempts (id INTEGER PRIMARY KEY AUTOINCREMENT, task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
  attempt INTEGER NOT NULL, owner TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT, outcome TEXT, error TEXT, duration_ms REAL);

CREATE TABLE events (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  seq INTEGER NOT NULL, type TEXT NOT NULL, ts TEXT NOT NULL, payload TEXT NOT NULL, UNIQUE(run_id, seq));

CREATE TABLE budget_reservations (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  resource TEXT NOT NULL, reserved REAL NOT NULL, actual REAL, ref TEXT, created_at TEXT NOT NULL);
CREATE INDEX ix_budget ON budget_reservations(run_id, resource);

CREATE TABLE provider_state (provider TEXT PRIMARY KEY, window TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0,
  reset_at TEXT, open_until REAL NOT NULL DEFAULT 0, failures INTEGER NOT NULL DEFAULT 0, last_error TEXT,
  last_ok_at TEXT, last_request REAL NOT NULL DEFAULT 0);

CREATE TABLE caches (key TEXT PRIMARY KEY, kind TEXT NOT NULL, namespace TEXT NOT NULL, value TEXT NOT NULL,
  created_at REAL NOT NULL, expires_at REAL, hits INTEGER NOT NULL DEFAULT 0);
CREATE INDEX ix_caches_kind ON caches(kind);
CREATE TABLE cache_stats (kind TEXT PRIMARY KEY, hits INTEGER NOT NULL DEFAULT 0, misses INTEGER NOT NULL DEFAULT 0);

CREATE TABLE queries (id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  objective_id TEXT, round INTEGER NOT NULL, text TEXT NOT NULL, intent TEXT NOT NULL, norm TEXT NOT NULL,
  status TEXT NOT NULL, providers TEXT, result_count INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL);
CREATE INDEX ix_queries_run ON queries(run_id);

CREATE TABLE search_results (id INTEGER PRIMARY KEY AUTOINCREMENT, query_id TEXT NOT NULL REFERENCES queries(id) ON DELETE CASCADE,
  run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE, provider TEXT NOT NULL, rank INTEGER NOT NULL,
  url TEXT, doi TEXT, title TEXT, snippet TEXT, published TEXT, record TEXT NOT NULL, candidate_key TEXT NOT NULL,
  fetch_status TEXT NOT NULL DEFAULT 'discovered', fetch_note TEXT, source_id TEXT, observed_at TEXT NOT NULL);
CREATE INDEX ix_sr_run ON search_results(run_id, candidate_key);

CREATE TABLE collections (id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, private INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL);

CREATE TABLE sources (id TEXT PRIMARY KEY, namespace TEXT NOT NULL, canonical_key TEXT NOT NULL, url TEXT, doi TEXT, arxiv_id TEXT,
  title TEXT, source_type TEXT NOT NULL, family_id TEXT NOT NULL, simhash TEXT, metadata TEXT, created_at TEXT NOT NULL,
  UNIQUE(namespace, canonical_key));
CREATE INDEX ix_sources_family ON sources(family_id);
CREATE INDEX ix_sources_doi ON sources(doi);

CREATE TABLE artifacts (hash TEXT PRIMARY KEY, size INTEGER NOT NULL, mime TEXT NOT NULL, created_at TEXT NOT NULL, refcount INTEGER NOT NULL DEFAULT 0);

CREATE TABLE source_versions (id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
  version INTEGER NOT NULL, raw_hash TEXT REFERENCES artifacts(hash), text_hash TEXT NOT NULL REFERENCES artifacts(hash),
  requested_url TEXT, final_url TEXT, fetched_at TEXT NOT NULL, published_at TEXT, access_level TEXT NOT NULL,
  parser_version TEXT NOT NULL, mime TEXT, license TEXT, retraction_status TEXT, warnings TEXT, pages INTEGER,
  UNIQUE(source_id, version), UNIQUE(source_id, text_hash));

CREATE TABLE collection_members (collection_id TEXT NOT NULL REFERENCES collections(id) ON DELETE CASCADE,
  source_id TEXT NOT NULL REFERENCES sources(id) ON DELETE CASCADE, path TEXT, added_at TEXT NOT NULL,
  PRIMARY KEY(collection_id, source_id));

CREATE TABLE run_sources (run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  source_version_id TEXT NOT NULL REFERENCES source_versions(id) ON DELETE CASCADE, objective_id TEXT, added_at TEXT NOT NULL,
  PRIMARY KEY(run_id, source_version_id));

CREATE TABLE passages (rowid INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE,
  source_version_id TEXT NOT NULL REFERENCES source_versions(id) ON DELETE CASCADE, ord INTEGER NOT NULL,
  start INTEGER NOT NULL, end INTEGER NOT NULL, page INTEGER, section TEXT, text TEXT NOT NULL, hash TEXT NOT NULL,
  tokens INTEGER NOT NULL, chunker_version TEXT NOT NULL);
CREATE INDEX ix_passages_sv ON passages(source_version_id, ord);

CREATE VIRTUAL TABLE passages_fts USING fts5(text, title, content='', contentless_delete=1, tokenize='porter unicode61');

CREATE TABLE index_outbox (id INTEGER PRIMARY KEY AUTOINCREMENT, passage_id TEXT NOT NULL, op TEXT NOT NULL,
  created_at TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, error TEXT);
CREATE TABLE index_versions (id TEXT PRIMARY KEY, model TEXT NOT NULL, dimension INTEGER NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE embeddings (passage_hash TEXT NOT NULL, index_id TEXT NOT NULL REFERENCES index_versions(id) ON DELETE CASCADE,
  vector BLOB NOT NULL, PRIMARY KEY(passage_hash, index_id));

CREATE TABLE claims (id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  objective_id TEXT, proposition TEXT NOT NULL, norm TEXT NOT NULL, qualifiers TEXT, claim_type TEXT NOT NULL,
  importance INTEGER NOT NULL, status TEXT NOT NULL, uncertainty TEXT, version INTEGER NOT NULL DEFAULT 1,
  round INTEGER NOT NULL, created_at TEXT NOT NULL, UNIQUE(run_id, objective_id, norm));
CREATE INDEX ix_claims_run ON claims(run_id, objective_id, status);

CREATE TABLE claim_versions (id INTEGER PRIMARY KEY AUTOINCREMENT, claim_id TEXT NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
  version INTEGER NOT NULL, proposition TEXT NOT NULL, status TEXT NOT NULL, reason TEXT, actor TEXT NOT NULL, created_at TEXT NOT NULL);

CREATE TABLE evidence (id TEXT PRIMARY KEY, claim_id TEXT NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
  source_version_id TEXT NOT NULL REFERENCES source_versions(id), passage_id TEXT NOT NULL,
  quote TEXT NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL, page INTEGER, section TEXT,
  relation TEXT NOT NULL, relevance_raw REAL, entailment_raw REAL, verification_id INTEGER, created_at TEXT NOT NULL,
  UNIQUE(claim_id, source_version_id, start, end));
CREATE INDEX ix_evidence_claim ON evidence(claim_id);

CREATE TABLE verifications (id INTEGER PRIMARY KEY AUTOINCREMENT, claim_id TEXT NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
  method TEXT NOT NULL, model TEXT, input_hash TEXT NOT NULL, result TEXT NOT NULL, rationale TEXT,
  limitations TEXT, created_at TEXT NOT NULL);
CREATE INDEX ix_verif_claim ON verifications(claim_id);

CREATE TABLE conflicts (id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  objective_id TEXT, claim_a TEXT NOT NULL REFERENCES claims(id) ON DELETE CASCADE,
  claim_b TEXT NOT NULL REFERENCES claims(id) ON DELETE CASCADE, kind TEXT NOT NULL, reason TEXT, status TEXT NOT NULL,
  created_at TEXT NOT NULL, UNIQUE(claim_a, claim_b));

CREATE TABLE entities (id TEXT PRIMARY KEY, type TEXT NOT NULL, name TEXT NOT NULL, identifier TEXT, UNIQUE(type, name));
CREATE TABLE relations (id INTEGER PRIMARY KEY AUTOINCREMENT, src TEXT NOT NULL, rel TEXT NOT NULL, dst TEXT NOT NULL,
  evidence_id TEXT, observed_at TEXT NOT NULL, valid_as_of TEXT, UNIQUE(src, rel, dst));
CREATE INDEX ix_rel_src ON relations(src);
CREATE INDEX ix_rel_dst ON relations(dst);

CREATE TABLE reports (id TEXT PRIMARY KEY, run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  title TEXT NOT NULL, template TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(run_id));
CREATE TABLE report_versions (id INTEGER PRIMARY KEY AUTOINCREMENT, report_id TEXT NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
  version INTEGER NOT NULL, status TEXT NOT NULL, audit TEXT NOT NULL, limitations TEXT NOT NULL, created_at TEXT NOT NULL,
  note TEXT, UNIQUE(report_id, version));
CREATE TABLE report_sections (id INTEGER PRIMARY KEY AUTOINCREMENT, report_version_id INTEGER NOT NULL REFERENCES report_versions(id) ON DELETE CASCADE,
  section_id TEXT NOT NULL, ord INTEGER NOT NULL, title TEXT NOT NULL, objective_id TEXT, content TEXT NOT NULL,
  input_hash TEXT NOT NULL, UNIQUE(report_version_id, section_id));
CREATE TABLE citations (id INTEGER PRIMARY KEY AUTOINCREMENT, report_version_id INTEGER NOT NULL REFERENCES report_versions(id) ON DELETE CASCADE,
  number INTEGER NOT NULL, source_version_id TEXT NOT NULL REFERENCES source_versions(id), evidence_id TEXT NOT NULL, claim_id TEXT NOT NULL);
CREATE TABLE section_drafts (run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE, section_id TEXT NOT NULL,
  input_hash TEXT NOT NULL, content TEXT NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(run_id, section_id));
CREATE TABLE exports (id TEXT PRIMARY KEY, report_id TEXT NOT NULL REFERENCES reports(id) ON DELETE CASCADE,
  version INTEGER NOT NULL, format TEXT NOT NULL, path TEXT NOT NULL, sha256 TEXT NOT NULL, size INTEGER NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE analysis_artifacts (id TEXT PRIMARY KEY, run_id TEXT REFERENCES runs(id) ON DELETE CASCADE, kind TEXT NOT NULL,
  inputs TEXT NOT NULL, result TEXT NOT NULL, created_at TEXT NOT NULL);

CREATE TABLE feedback (id INTEGER PRIMARY KEY AUTOINCREMENT, target_type TEXT NOT NULL, target_id TEXT NOT NULL,
  version INTEGER, label TEXT NOT NULL, rating INTEGER, reason TEXT, created_at TEXT NOT NULL);
CREATE INDEX ix_feedback ON feedback(target_type, target_id);

CREATE TABLE watchlists (id TEXT PRIMARY KEY, name TEXT NOT NULL, goal TEXT NOT NULL, mode TEXT NOT NULL,
  interval_hours INTEGER NOT NULL, catch_up TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 0, next_run_at TEXT,
  last_run_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE schedule_runs (id INTEGER PRIMARY KEY AUTOINCREMENT, watchlist_id TEXT NOT NULL REFERENCES watchlists(id) ON DELETE CASCADE,
  occurrence TEXT NOT NULL, run_id TEXT, outcome TEXT NOT NULL, missed INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL,
  UNIQUE(watchlist_id, occurrence));

CREATE TABLE experiment_plans (id TEXT PRIMARY KEY, run_id TEXT, digest TEXT NOT NULL, plan TEXT NOT NULL, status TEXT NOT NULL,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE experiment_approvals (id INTEGER PRIMARY KEY AUTOINCREMENT, experiment_id TEXT NOT NULL REFERENCES experiment_plans(id) ON DELETE CASCADE,
  digest TEXT NOT NULL, operator TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE experiment_artifacts (id INTEGER PRIMARY KEY AUTOINCREMENT, experiment_id TEXT NOT NULL REFERENCES experiment_plans(id) ON DELETE CASCADE,
  record TEXT NOT NULL, created_at TEXT NOT NULL);

CREATE TABLE llm_calls (id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT, task_id TEXT, trace_id TEXT, role TEXT NOT NULL,
  alias TEXT NOT NULL, model TEXT, prompt_version TEXT, status TEXT NOT NULL, error TEXT, input_tokens INTEGER,
  output_tokens INTEGER, estimated INTEGER NOT NULL DEFAULT 0, queue_ms REAL, ttft_ms REAL, latency_ms REAL,
  prefill_ms REAL, decode_ms REAL, created_at TEXT NOT NULL);
CREATE INDEX ix_llm_run ON llm_calls(run_id);

CREATE TABLE audit_log (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL, detail TEXT);
