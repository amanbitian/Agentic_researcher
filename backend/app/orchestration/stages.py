"""Handlers for the research stages. Each does its I/O outside any transaction and returns a
small JSON result. Writes are idempotent so a re-executed task cannot duplicate records."""
from __future__ import annotations

import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable

from app.db.database import dumps, now
from app.evidence.checks import borrowed_names, needs_unit_conversion, numeric_problems
from app.evidence.meaning import apparently_disagree, definitions, meaning_problems, versions
from app.evidence.quality import quality
from app.inference.contracts import (CONFLICT, EXTRACTOR, FOLLOWUP, PLANNER, PROMPT_VERSION, VERIFIER,
                                     ConflictJudgements, Extraction, FollowUp, Plan, PlanReview, PLAN_REVIEW, TRIAGE, Triage,
                                     Verdicts)
from app.inference.gateway import Envelope, InferenceError, untrusted
from app.ingest.chunker import estimate_tokens
from app.ingest.fetcher import Cancelled, FetchError
from app.ingest.discovery import access_level, primary_links, title_mismatch
from app.ingest.parsers import ParseError, Parsed, normalize, parse_isolated
from app.ingest.store import ARXIV_RE, canonical_key, save_document
from app.observability.events import cache_get, cache_put, emit
from app.orchestration.budgets import Budget, BudgetExhausted
from app.orchestration.intent import drift_problems, personal_subject
from app.orchestration.runs import RunRequest, current_plan, save_plan
from app.providers.base import ProviderError, Record
from app.providers.routing import route
from app.retrieval.service import terms
from app.security.urlguard import canonical_url
from app.synthesis import report, writer

SEARCH_TTL = 24 * 3600
EXTRACTION_TTL = 30 * 24 * 3600


@dataclass
class Context:
    svc: Any
    run: dict
    request: RunRequest
    limits: dict
    task: dict
    cancelled: Callable[[], bool]

    @property
    def db(self):
        return self.svc.db

    def budget(self, synthesis: bool = False) -> Budget:
        return Budget(self.db, self.run["id"], self.limits, synthesis=synthesis)

    def envelope(self, role: str, tier: str, max_output: int, **extra) -> Envelope:
        return Envelope(role=role, tier=tier, run_id=self.run["id"], task_id=self.task["id"],
                        priority=self.task["priority"], max_output_tokens=max_output, prompt_version=PROMPT_VERSION,
                        cancelled=self.cancelled, budget=self.budget(), aliases=self.request.role_aliases, **extra)

    def event(self, type_: str, **payload) -> None:
        emit(self.db, self.run["id"], type_, **payload)


def plan(ctx: Context) -> dict:
    existing = current_plan(ctx.svc, ctx.run["id"])
    if existing:
        return {"version": existing["version"]}
    limit = int(ctx.limits["max_objectives"])
    user = (f"Goal: {ctx.request.goal}\nReport type: {ctx.request.template}\n"
            f"Today is {now()[:10]}; 'current' and 'latest' mean as of today.\n"
            f"Use {'1 to ' + str(limit) if limit <= 3 else '3 to ' + str(limit)} objectives.")
    if ctx.request.date_from:
        user += f"\nOnly developments since {ctx.request.date_from} matter."
    if subject := personal_subject(ctx.request.goal):
        user += (f"\nThe goal is about the user's own {subject}, which web research cannot inspect. Ask what is "
                 "publicly known that bears on it and how the user can check their own; never plan as if it can be seen.")
    result, _ = ctx.svc.gateway.complete(ctx.envelope("planner", "reasoning", 3000), PLANNER, user, Plan)
    result.objectives = result.objectives[:limit]
    result = _audit_plan(ctx, user, result, limit)
    version = save_plan(ctx.svc, ctx.run["id"], result, "model")
    ctx.event("plan_ready", objectives=len(result.objectives), version=version)
    return {"version": version}


def _audit_plan(ctx: Context, user: str, plan: Plan, limit: int) -> Plan:
    """Check the plan against the goal before anything is searched; one revision if it drifted."""
    problems = drift_problems(ctx.request.goal, plan)
    outline = "\n".join(f"- {o.question} (needs: {'; '.join(o.requirements) or 'not stated'})" for o in plan.objectives)
    try:
        review, _ = ctx.svc.gateway.complete(ctx.envelope("review", "reasoning", 800), PLAN_REVIEW,
                                             f"Goal: {ctx.request.goal}\nPlan:\n{outline}", PlanReview)
        if not review.faithful:
            problems += review.problems
    except InferenceError as exc:
        if exc.kind not in ("invalid_output", "context_overflow"):
            raise
        ctx.event("plan_audit_skipped", reason=str(exc)[:200])
    if not problems:
        ctx.event("plan_audited", problems=0, revised=False)
        return plan
    revised, _ = ctx.svc.gateway.complete(
        ctx.envelope("planner", "reasoning", 3000), PLANNER,
        user + "\nA first plan had these problems; write it again without them:\n" + "\n".join(
            f"- {p}" for p in problems[:8]), Plan)
    revised.objectives = revised.objectives[:limit]
    better = len(drift_problems(ctx.request.goal, revised)) <= len(drift_problems(ctx.request.goal, plan))
    ctx.event("plan_audited", problems=len(problems), revised=better, first=[p[:160] for p in problems[:4]])
    return revised if better else plan


def _provider_search(ctx: Context, adapter, query: str, *, limit: int = 8, page: int = 1) -> tuple[str, dict, list[Record]]:
    key = "search:" + hashlib.sha256(dumps([adapter.name, adapter.config.base_url, " ".join(terms(query)),
                                            limit, page]).encode()).hexdigest()
    cached = cache_get(ctx.db, key, "search")
    if cached is not None:
        return adapter.name, {"status": "cached", "count": len(cached)}, [Record(**r) for r in cached]
    for attempt in (1, 2):
        try:
            records = adapter.search(query, limit, **({"page": page} if page > 1 else {}))
            break
        except ProviderError as exc:
            # One retry, and only for a failure that a short wait can cure.
            wait = exc.retry_after or 1.0
            if attempt == 1 and exc.retryable and exc.kind != "circuit" and wait <= 5 and not ctx.cancelled():
                time.sleep(wait)
                continue
            return adapter.name, {"status": exc.kind, "error": str(exc)[:200], "attempts": attempt,
                                  "reset_at": exc.reset_at or None}, []
    if records:  # an empty answer is often a passing refusal; saving it would repeat the miss for every later run
        cache_put(ctx.db, key, "search", "public", [r.as_dict() for r in records], SEARCH_TTL)
    return adapter.name, {"status": "ok", "count": len(records)}, records


def eligible_adapters(svc, intent: str) -> list:
    if svc.settings.local_only:
        return []
    return [a for a in svc.adapters.values() if not a.disabled_reason() and a.name != "unpaywall"
            and (not a.intents or intent in a.intents)]


def search(ctx: Context) -> dict:
    query = ctx.db.one("SELECT * FROM queries WHERE id=?", (ctx.task["payload"]["query_id"],))
    if query is None or query["status"] in ("done", "partial"):
        return {"skipped": True}
    adapters = eligible_adapters(ctx.svc, query["intent"])
    if not ctx.db.one("SELECT 1 FROM budget_reservations WHERE run_id=? AND resource='queries' AND ref=?",
                      (ctx.run["id"], query["id"])):
        ctx.budget().reserve("queries", 1, query["id"])
    routed = route(adapters, query["text"], query["intent"])
    limit = 10 if not ctx.task["round"] else 16  # gap-filling rounds look deeper
    ok = ("ok", "cached")
    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(lambda a: _provider_search(ctx, a, query["text"], limit=limit), routed))
        if not any(info["status"] in ok for _, info, _ in outcomes):
            spare = [a for a in adapters if a not in routed]  # fall back to the other free providers
            outcomes += list(pool.map(lambda a: _provider_search(ctx, a, query["text"], limit=limit), spare))
        found = {canonical_key(r.url, r.doi, r.arxiv_id) for _, _, records in outcomes for r in records}
        if len(found) < 5:  # thin results: ask for the next page where a provider has one
            paged = [a for a in routed if a.paged and any(n == a.name and i["status"] in ok and i["count"]
                                                          for n, i, _ in outcomes)]
            outcomes += [(f"{name} (page 2)", info, records) for name, info, records in pool.map(
                lambda a: _provider_search(ctx, a, query["text"], limit=limit, page=2), paged)]
    total = 0
    with ctx.db.tx():
        ctx.db.run("DELETE FROM search_results WHERE query_id=?", (query["id"],))
        for name, _, records in outcomes:
            name = name.removesuffix(" (page 2)")
            for record in records:
                if not (record.url or record.doi or record.arxiv_id):
                    continue
                if ctx.request.source_types and record.source_type not in ctx.request.source_types:
                    continue
                if ctx.request.date_from and record.published[:10] and len(record.published) >= 10 \
                        and record.published[:4].isdigit() and record.published[:10] < ctx.request.date_from \
                        and record.source_type != "paper":  # keep seminal papers
                    continue
                ctx.db.insert("search_results", {
                    "query_id": query["id"], "run_id": ctx.run["id"], "provider": name, "rank": record.rank,
                    "url": record.url or None, "doi": record.doi or None, "title": record.title,
                    "snippet": record.snippet[:1000], "published": record.published or None,
                    "record": dumps(record.as_dict()), "observed_at": record.observed_at,
                    "candidate_key": canonical_key(record.url, record.doi, record.arxiv_id)})
                total += 1
        status = {name: info for name, info, _ in outcomes}
        failed = [n for n, i in status.items() if i["status"] not in ok]
        state = "done" if not failed else "failed" if len(failed) == len(status) else "partial"
        ctx.db.run("UPDATE queries SET status=?,providers=?,result_count=? WHERE id=?",
                   (state, dumps(status), total, query["id"]))
    if ctx.svc.settings.retrieval.llm_rerank and not ctx.cancelled():
        _triage_results(ctx, query)
    ctx.event("search_done", query_id=query["id"], results=total, failed=failed, status=state)
    return {"results": total, "providers": len(status), "status": state}


def candidate_urls(svc, records: list[dict]) -> list[str]:
    urls: list[str] = []
    for record in records:
        if record.get("arxiv_id"):
            urls.append(f"https://export.arxiv.org/pdf/{record['arxiv_id']}")
        urls += [record.get("pdf_url", ""), record.get("url", "")]
    doi = next((r["doi"] for r in records if r.get("doi")), "")
    unpaywall = svc.adapters.get("unpaywall")
    if doi and unpaywall and not unpaywall.disabled_reason() and not svc.settings.local_only:
        try:
            urls.insert(0, unpaywall.open_access_url(doi))
        except ProviderError:
            pass
    if doi:
        urls.append(f"https://doi.org/{doi}")
    return list(dict.fromkeys(u for u in urls if u and u.startswith(("http://", "https://"))))


def _retraction(ctx: Context, doi: str, known: str) -> str:
    adapter = ctx.svc.adapters.get("crossref")
    if known or not doi or not adapter or adapter.disabled_reason() or ctx.svc.settings.local_only:
        return known
    try:
        found = adapter.lookup(doi)
    except ProviderError:
        return known
    return found.retraction if found else known


def fetch(ctx: Context) -> dict:
    key = ctx.task["payload"]["candidate_key"]
    rows = ctx.db.all("SELECT r.*,q.objective_id FROM search_results r JOIN queries q ON q.id=r.query_id "
                      "WHERE r.run_id=? AND r.candidate_key=? ORDER BY r.rank", (ctx.run["id"], key))
    if not rows or ctx.cancelled():
        return {"skipped": True}
    records = [json.loads(r["record"]) for r in rows]
    best = max(records, key=lambda r: (bool(r.get("abstract")), bool(r.get("doi")), len(r.get("title", ""))))
    doi = next((r["doi"] for r in records if r.get("doi")), "")
    arxiv_id = next((r["arxiv_id"] for r in records if r.get("arxiv_id")), "")
    retraction = next((r["retraction"] for r in records if r.get("retraction")), "")
    settings = ctx.svc.settings

    def link(version_id: str, source_id: str, status: str, note: str) -> None:
        with ctx.db.tx():
            ctx.db.insert("run_sources", {"run_id": ctx.run["id"], "source_version_id": version_id,
                                          "objective_id": rows[0]["objective_id"], "added_at": now()}, ignore=True)
            ctx.db.run("UPDATE search_results SET fetch_status=?,fetch_note=?,source_id=? WHERE run_id=? AND candidate_key=?",
                       (status, note[:300], source_id, ctx.run["id"], key))

    cache_key = "fetch:" + hashlib.sha256(key.encode()).hexdigest()
    cached = cache_get(ctx.db, cache_key, "fetch")
    if cached and ctx.db.one("SELECT 1 FROM source_versions WHERE id=?", (cached["source_version_id"],)):
        link(cached["source_version_id"], cached["source_id"], cached["status"], "from cache")
        return {"cached": True, **cached}

    budget = ctx.budget()
    if not ctx.db.one("SELECT 1 FROM budget_reservations WHERE run_id=? AND resource='sources' AND ref=?",
                      (ctx.run["id"], key)):
        budget.reserve("sources", 1, key)

    common = {"namespace": "public", "doi": doi, "arxiv_id": arxiv_id, "title": best.get("title", ""),
              "published": best.get("published", "")[:10], "source_type": best.get("source_type", "web"),
              "chunk_tokens": settings.retrieval.chunk_tokens, "overlap": settings.retrieval.chunk_overlap,
              "metadata": {"authors": best.get("authors", [])[:20], "providers": sorted({r["provider"] for r in records})}}
    landing = next((r["url"] for r in records if r.get("url")), "")
    note = "no retrievable URL"
    recoverable = False
    stub = None  # an abstract-level page, kept only if nothing fuller turns up
    for url in candidate_urls(ctx.svc, records)[:3]:
        allowance = int(min(budget.remaining("http_bytes"), settings.fetch.max_bytes))
        if allowance < 10_000:
            raise BudgetExhausted("http_bytes")
        reservation = budget.reserve("http_bytes", allowance, key)
        used = 0
        try:
            try:
                got = ctx.svc.fetcher.fetch(url, max_bytes=allowance, cancelled=ctx.cancelled)
            except FetchError as exc:
                if not exc.retryable or exc.retry_after > 5:
                    raise
                time.sleep(exc.retry_after or 1.0)
                got = ctx.svc.fetcher.fetch(url, max_bytes=allowance, cancelled=ctx.cancelled)
            used = len(got.body)
            parsed = parse_isolated(got.body, got.content_type, settings.fetch.max_pdf_pages,
                                    settings.fetch.parse_timeout_seconds)
        except (FetchError, ParseError) as exc:
            note = str(exc)
            recoverable = recoverable or getattr(exc, "retryable", False)
            continue
        finally:
            budget.reconcile(reservation, used)
        if len(parsed.text) < 200:
            note = "page had too little readable text"
            continue
        if problem := title_mismatch(best.get("title", ""), parsed.title, parsed.text, common["source_type"]):
            note = problem
            continue
        level = access_level(got.final_url, parsed.text, common["source_type"], got.content_type)
        if level != "full":
            if stub is None or len(parsed.text) > len(stub[0].text):
                stub = (parsed, got, url, level)
            note = "only an abstract or preview page was available"
            continue
        return _store(ctx, parsed, got, landing or url, level, doi, retraction, common, link, records, rows, cache_key)

    if stub:
        parsed, got, url, level = stub
        parsed.warnings.append("This page is an abstract or preview, not the whole document")
        return _store(ctx, parsed, got, landing or url, level, doi, retraction, common, link, records, rows, cache_key)

    abstract = next((r["abstract"] for r in records if len(r.get("abstract", "")) >= 200), "")
    if abstract:
        parsed = Parsed(title=best.get("title", ""), text=normalize(f"{best.get('title', '')}\n\n{abstract}"),
                        warnings=[f"Only the abstract was retrieved ({note})"])
        saved = save_document(ctx.db, ctx.svc.artifacts, parsed=parsed, raw=None, mime="text/plain", url=landing,
                              access_level="abstract_only", retraction=_retraction(ctx, doi, retraction), **common)
        link(saved["source_version_id"], saved["source_id"], "abstract_only", note)
        ctx.event("source_abstract_only", source_id=saved["source_id"], title=best.get("title", "")[:160])
        return {**saved, "status": "abstract_only", "note": note}

    state = "retry" if recoverable and not ctx.task["payload"].get("retry") else "failed"
    ctx.db.run("UPDATE search_results SET fetch_status=?,fetch_note=? WHERE run_id=? AND candidate_key=?",
               (state, note[:300], ctx.run["id"], key))
    ctx.event("source_failed", url=canonical_url(landing)[:200] if landing else key[:200], reason=note[:200])
    return {"status": state, "note": note}


def _store(ctx: Context, parsed, got, url: str, level: str, doi: str, retraction: str, common: dict, link,
           records: list[dict], rows: list[dict], cache_key: str) -> dict:
    status = "retrieved" if level == "full" else "abstract_only"
    saved = save_document(ctx.db, ctx.svc.artifacts, parsed=parsed, raw=got.body, mime=got.content_type, url=url,
                          final_url=got.final_url, access_level=level,
                          retraction=_retraction(ctx, doi, retraction), **common)
    link(saved["source_version_id"], saved["source_id"], status, "")
    cache_put(ctx.db, cache_key, "fetch", "public", {**saved, "status": status}, SEARCH_TTL)
    title = common["title"] or parsed.title
    ctx.event("source_retrieved", source_id=saved["source_id"], title=title[:160], access=level)
    references = primary_links(parsed.links, got.final_url)
    if newer := next((r["newer_doi"] for r in records if r.get("newer_doi")), ""):
        references.insert(0, (f"https://doi.org/{newer}", "published version", "doi"))
    if not any(r["provider"] == "reference" for r in records):  # one level only
        _add_references(ctx, references, rows[0], title)
    return {**saved, "status": status}


def _add_references(ctx: Context, references: list, parent: dict, title: str) -> None:
    """The sources a page rests on become candidates themselves."""
    added = 0
    for url, anchor, kind in references:
        key = canonical_key(url)
        if added >= 3 or ctx.db.one("SELECT 1 FROM search_results WHERE run_id=? AND candidate_key=?",
                                    (ctx.run["id"], key)):
            continue
        match = ARXIV_RE.search(url)
        record = Record("reference", parent["query_id"], added + 1, url=url,
                        arxiv_id=match.group(1) if match else "",
                        source_type="paper" if kind in ("doi", "paper") else "web")
        ctx.db.insert("search_results", {
            "query_id": parent["query_id"], "run_id": ctx.run["id"], "provider": "reference", "rank": added + 1,
            "url": url, "doi": None, "title": anchor or url, "published": None,
            "snippet": f"{kind} referenced by: {title}"[:1000], "record": dumps(record.as_dict()),
            "observed_at": record.observed_at, "candidate_key": key})
        added += 1


def run_source_versions(svc, run_id: str, request: RunRequest) -> tuple[list[str], list[str]]:
    ids = [r["source_version_id"] for r in svc.db.all("SELECT source_version_id FROM run_sources WHERE run_id=?", (run_id,))]
    namespaces = ["public"]
    for collection in request.collections if request.scope != "web" else []:
        namespaces.append(f"col:{collection}")
        ids += [r["id"] for r in svc.db.all(
            "SELECT v.id FROM collection_members m JOIN source_versions v ON v.source_id=m.source_id "
            "WHERE m.collection_id=? AND v.version=(SELECT MAX(version) FROM source_versions WHERE source_id=m.source_id)",
            (collection,))]
    return list(dict.fromkeys(ids)), namespaces


def retrieval_query(db, objective: dict, run_id: str, round_: int) -> str:
    """First round: the question. Later rounds: what is still unevidenced, so new passages are read for it."""
    coverage = json.loads(objective.get("coverage") or "{}")
    parts = [objective["question"]]
    if round_ and coverage.get("unmet"):
        parts = list(coverage["unmet"])
        parts += [r["text"] for r in db.all("SELECT text FROM queries WHERE run_id=? AND objective_id=? AND round=?",
                                            (run_id, objective["id"], round_))]
    else:
        parts += json.loads(objective.get("requirements") or "[]") + [objective.get("criteria") or ""]
    return " ".join(parts)


def _terms_line(found: dict[str, str], text: str) -> str:
    used = {short: long for short, long in found.items() if re.search(rf"\b{short}s?\b", text)}
    return "Terms: " + "; ".join(f"{k} = {v}" for k, v in sorted(used.items())) if used else ""


def table_header(text: str, start: int) -> str:
    """The heading rows of the table that position `start` falls inside, if it is below them."""
    lines = text[:text.find("\n", start) if "\n" in text[start:] else len(text)].split("\n")
    rows = []
    for line in reversed(lines):
        if not line.lstrip().startswith("|"):
            break
        rows.append(line)
    return "\n".join(reversed(rows[-2:])) if len(rows) > 2 else ""


def _with_terms(svc, passage: dict) -> str:
    """A passage read alone loses what the document said earlier: what its abbreviations mean, what its
    section set up (definitions, conditions), and what its table columns are."""
    row = svc.db.one("SELECT text_hash FROM source_versions WHERE id=?", (passage["source_version_id"],))
    if not row:
        return passage["text"]
    text = svc.artifacts.text(row["text_hash"])
    extra = []
    if passage.get("section"):
        first = svc.db.one("SELECT text,ord FROM passages WHERE source_version_id=? AND section=? ORDER BY ord LIMIT 1",
                           (passage["source_version_id"], passage["section"]))
        if first and first["text"] != passage["text"]:
            extra.append(f"Earlier in this section (context only, do not quote): {first['text'][:400]}")
    if header := table_header(text, passage.get("start") or 0):
        extra.append(f"Table heading (context only):\n{header}")
    if line := _terms_line(definitions(text), passage["text"]):
        extra.append(line)
    return "\n".join([passage["text"], *extra])


def _rate(ctx: Context, question: str, items: list[str]) -> dict[int, int]:
    """The local model's 0-3 judgement of each item against the question, by meaning rather than shared words."""
    user = f"Research question: {question}\n\n" + "\n\n".join(
        untrusted(f"S{i + 1}", text[:400]) for i, text in enumerate(items))
    try:
        result, _ = ctx.svc.gateway.complete(ctx.envelope("triage", "fast", 800), TRIAGE, user, Triage)
    except InferenceError as exc:
        if exc.kind not in ("invalid_output", "context_overflow"):
            raise
        return {}
    except BudgetExhausted:  # ranking is an aid; the word-overlap order still stands without it
        return {}
    return {int(r.candidate[1:]) - 1: r.score for r in result.ratings if 0 < int(r.candidate[1:]) <= len(items)}


def _triage_results(ctx: Context, query: dict) -> None:
    rows = ctx.db.all("SELECT candidate_key,title,snippet,record FROM search_results WHERE query_id=? ORDER BY rank",
                      (query["id"],))
    seen: dict[str, str] = {}
    for row in rows:
        abstract = json.loads(row["record"]).get("abstract", "")
        seen.setdefault(row["candidate_key"], f"{row['title']}\n{abstract or row['snippet'] or ''}")
    if len(seen) < 2:
        return
    keys = list(seen)[:24]
    objective = ctx.db.one("SELECT question FROM objectives WHERE id=?", (query["objective_id"],))
    for index, score in _rate(ctx, (objective or {}).get("question") or query["text"], [seen[k] for k in keys]).items():
        ctx.db.run("UPDATE search_results SET relevance=? WHERE run_id=? AND candidate_key=?",
                   (score, ctx.run["id"], keys[index]))


def blended_order(count: int, scores: dict[int, int]) -> list[int]:
    """Word-match rank and the model's rating together. Nothing is dropped on the rating alone: in our
    evaluation the model sometimes rated a relevant document 0."""
    return sorted(range(count), key=lambda i: (-(1 / (5 + i) + 0.06 * scores.get(i, 1)), i))


def _rerank(ctx: Context, question: str, passages: list[dict], wanted: int) -> list[dict]:
    """Passages that answer the question ahead of those that only share its topic words."""
    pool = passages[:24]
    scores = _rate(ctx, question, [p["text"] for p in pool])
    return [pool[i] for i in blended_order(len(pool), scores)][:wanted]


def model_rates_passages(cfg) -> bool:
    """The language model orders passages unless a cross-encoder is both configured and switched on."""
    return cfg.llm_rerank and not (cfg.rerank and cfg.reranker_model)


def extract(ctx: Context) -> dict:
    objective = ctx.db.one("SELECT * FROM objectives WHERE id=?", (ctx.task["objective_id"],))
    ids, namespaces = run_source_versions(ctx.svc, ctx.run["id"], ctx.request)
    seen: set[str] = set()
    for row in ctx.db.all("SELECT result FROM tasks WHERE run_id=? AND kind='extract' AND objective_id=? AND status='done'",
                          (ctx.run["id"], objective["id"])):
        seen |= set(json.loads(row["result"] or "{}").get("passages", []))
    wanted = int(ctx.limits["passages_per_objective"])
    ctx.svc.retriever.process_outbox(1000)
    query = retrieval_query(ctx.db, objective, ctx.run["id"], ctx.task["round"])
    cfg = ctx.svc.settings.retrieval
    by_model = model_rates_passages(cfg)
    found = ctx.svc.retriever.search(query, namespaces=namespaces, source_version_ids=ids,
                                     limit=wanted * (2 if by_model else 1) + len(seen), per_family=4)
    passages = [p for p in found["results"] if p["id"] not in seen]
    if by_model and len(passages) > 1:
        passages = _rerank(ctx, objective["question"], passages, wanted)
    passages = passages[:wanted]
    if not passages:
        return {"passages": [], "claims": 0, "mode": found["mode"]}

    capacity = min(ctx.svc.gateway.capacity("fast", 2200, ctx.request.role_aliases) - 700, 6000)
    batches: list[list[dict]] = [[]]
    size = 0
    for passage in passages:
        cost = estimate_tokens(passage["text"]) + 40
        if batches[-1] and (size + cost > capacity or len(batches[-1]) >= 5):
            batches.append([])
            size = 0
        batches[-1].append(passage)
        size += cost
    enough = wanted * (2 if not ctx.task["round"] else 1)  # later rounds only fill gaps
    added, rejected, processed = 0, 0, []
    model = ctx.svc.gateway.aliases(override=ctx.request.role_aliases)["fast"]["alias"]
    for batch in batches:
        if ctx.cancelled():
            raise Cancelled()
        if added >= enough:
            break
        labels = {f"P{i + 1}": p for i, p in enumerate(batch)}
        user = f"Research question: {objective['question']}\n\n" + "\n\n".join(
            untrusted(label, _with_terms(ctx.svc, p), " - ".join(filter(None, [p.get("title"), p.get("section")])))
            for label, p in labels.items())
        key = "extract:" + hashlib.sha256(dumps([PROMPT_VERSION, model, objective["question"],
                                                 [p["id"] for p in batch]]).encode()).hexdigest()
        data = cache_get(ctx.db, key, "extraction")
        if data is None:
            try:
                result, _ = ctx.svc.gateway.complete(ctx.envelope("extract", "fast", 2200), EXTRACTOR, user, Extraction)
            except InferenceError as exc:
                if exc.kind in ("invalid_output", "context_overflow"):
                    ctx.event("extraction_skipped", objective_id=objective["id"], reason=str(exc)[:200])
                    continue
                raise
            data = result.model_dump()
            private = any(p["namespace"] != "public" for p in batch)
            cache_put(ctx.db, key, "extraction", "private" if private else "public", data, EXTRACTION_TTL)
        for item in data["claims"]:
            label = item["passage"].strip("[] ")
            passage = labels.get(label)
            claim_id = passage and ctx.svc.ledger.add_claim(
                run_id=ctx.run["id"], objective_id=objective["id"], proposition=item["claim"],
                qualifiers=item["qualifiers"], claim_type=item["claim_type"], importance=objective["importance"],
                round_=ctx.task["round"], passage=passage, quote=item["quote"])
            if claim_id:
                added += 1
            else:
                rejected += 1
        processed += [p["id"] for p in batch]
    ctx.event("claims_extracted", objective_id=objective["id"], accepted=added, rejected_unlocatable=rejected)
    return {"passages": processed, "claims": added, "rejected_quotes": rejected, "mode": found["mode"]}


def _context_window(text: str, evidence: dict, radius: int = 550) -> str:
    """The surrounding sentences, with the section heading they sit under."""
    start, end = max(0, evidence["start"] - radius), min(len(text), evidence["end"] + radius)
    before = max(text.rfind(". ", max(0, start - 300), start), text.rfind("\n", max(0, start - 300), start))
    after = [i for i in (text.find(". ", end, end + 300), text.find("\n", end, end + 300)) if i >= 0]
    window = text[before + 1 if before >= 0 else start:min(after) + 1 if after else end]
    header = table_header(text, evidence["start"])
    if header and header not in window:
        window = f"{header}\n{window}"
    return f"[section: {evidence['section']}] {window}" if evidence.get("section") else window


def _verdicts(ctx: Context, tier: str, header: str, flat: list) -> dict[int, tuple]:
    """Ask one model about each (claim, evidence, window, terms) item. Returns index -> (verdict, alias)."""
    capacity = min(ctx.svc.gateway.capacity(tier, 1800, ctx.request.role_aliases) - 600, 6000)
    out: dict[int, tuple] = {}
    index = 0
    while index < len(flat):
        if ctx.cancelled():
            raise Cancelled()
        batch, size = [], 0
        while index < len(flat) and len(batch) < 6:
            claim, evidence, window, terms_line, *_ = flat[index]
            repeated = any(flat[i][2] == window for i in batch)
            cost = estimate_tokens(claim["proposition"] + terms_line + ("" if repeated else window)) + 60
            if batch and size + cost > capacity:
                break
            batch.append(index)
            size += cost
            index += 1
        blocks = []
        shown: dict[str, int] = {}
        for n, i in enumerate(batch, start=1):
            claim, evidence, window, terms_line, *_ = flat[i]
            context = f"context: same as for K{shown[window]}" if window in shown else f"context: {window}"
            shown.setdefault(window, n)
            blocks.append(f"Claim K{n}: {claim['proposition']} (qualifiers: {claim['qualifiers'] or 'none'})\n"
                          + untrusted(f"K{n}", "\n".join(filter(None, [f"quote: {evidence['quote']}", context,
                                                                       terms_line])), evidence["title"]))
        try:
            result, meta = ctx.svc.gateway.complete(ctx.envelope("verify", tier, 2200), VERIFIER,
                                                    header + "\n\n".join(blocks), Verdicts)
        except InferenceError as exc:
            if exc.kind in ("invalid_output", "context_overflow"):
                ctx.event("verification_skipped", reason=str(exc)[:200])
                continue
            raise
        verdicts = {v.claim: v for v in result.verdicts}
        missing = sum(1 for n in range(1, len(batch) + 1) if f"K{n}" not in verdicts)
        if missing:  # never silent: these claims stay unverified
            ctx.event("verification_skipped", reason=f"the model returned no verdict for {missing} of {len(batch)} claims")
        for n, i in enumerate(batch, start=1):
            if (verdict := verdicts.get(f"K{n}")) is not None:
                out[i] = (verdict, meta["alias"])
    return out


def verify(ctx: Context) -> dict:
    svc, ledger = ctx.svc, ctx.svc.ledger
    claims = ctx.db.all("SELECT * FROM claims WHERE run_id=? AND objective_id=? AND status='unverified' ORDER BY importance DESC,id",
                        (ctx.run["id"], ctx.task["objective_id"]))
    aliases = svc.gateway.aliases(override=ctx.request.role_aliases)
    objective = ctx.db.one("SELECT question,requirements FROM objectives WHERE id=?", (ctx.task["objective_id"],))
    question = objective["question"] if objective else ""
    requirements = json.loads((objective or {}).get("requirements") or "[]")
    header = f"Research question: {question}\n" + "".join(
        f"Requirement {n}: {text}\n" for n, text in enumerate(requirements, start=1)) + "\n"
    asked = f"{ctx.request.goal} {question}"
    two_models = aliases["fast"]["alias"] != aliases["reasoning"]["alias"]
    documents: dict[str, tuple[str, dict]] = {}
    pending: dict[str, list] = {"fast": [], "reasoning": []}
    for claim in claims:
        tier = "reasoning" if claim["importance"] == 3 else "fast"
        rejected = ledger.rejected_by_reviewer(claim["proposition"])
        for evidence in ledger.evidence_for(claim["id"]):
            # Two models must agree on figures, and on critical claims that rest on a less reliable source.
            second = two_models and (claim["claim_type"] == "measurement" or (claim["importance"] == 3 and quality(
                evidence["source_type"], evidence["url"] or "", access_level=evidence["access_level"])[0] < 0.7))
            if evidence["text_hash"] not in documents:
                text = svc.artifacts.text(evidence["text_hash"])
                documents[evidence["text_hash"]] = (text, definitions(text))
            text, defined = documents[evidence["text_hash"]]
            window = _context_window(text, evidence)
            if rejected:
                problems = [f"a reviewer rejected this statement in an earlier run: {rejected}"]
            elif evidence["quote"] not in text:
                problems = ["stored quote no longer matches the source text"]
            else:
                source = f"{evidence['title']} {evidence['url']} {evidence['quote']} {window}"
                problems = (numeric_problems(claim["proposition"], source)
                            + borrowed_names(claim["proposition"], asked, source)
                            + meaning_problems(claim["proposition"], evidence["quote"], window,
                                               f"{evidence['title']} {evidence['url']} {text}"))
            if problems:
                ctx.db.run("UPDATE evidence SET relation='neutral' WHERE id=?", (evidence["id"],))
                ledger.record_verification(claim["id"], method="deterministic", model="rules",
                                           input_hash=ledger.input_hash(claim, [evidence], "rules"),
                                           result="neutral", rationale="; ".join(problems))
                continue
            used = [tier] + ([("fast" if tier == "reasoning" else "reasoning")] if second else [])
            fingerprint = "|".join(f"{aliases[t]['alias']}:{aliases[t].get('model')}" for t in used) + PROMPT_VERSION
            digest = ledger.input_hash(claim, [evidence], fingerprint)
            cached = ctx.db.one("SELECT id,result FROM verifications WHERE input_hash=? AND method IN ('llm','nli') "
                                "ORDER BY id DESC LIMIT 1", (digest,))
            if cached:
                ctx.db.run("UPDATE evidence SET relation=?,verification_id=? WHERE id=?",
                           (cached["result"], cached["id"], evidence["id"]))
                continue
            # The classifier cannot convert units: it calls "1.5 GB" against "1500 MB" a contradiction.
            # It is given the quote alone: it learned from sentence pairs, and on whole passages it raised
            # false contradictions against claims that repeated their quote.
            nli = None if needs_unit_conversion(claim["proposition"], source) else svc.models.nli(
                " ".join(evidence["quote"].split()), claim["proposition"])
            line = _terms_line(defined, f"{evidence['quote']} {window} {claim['proposition']}")
            pending[tier].append((claim, evidence, window, line, digest, nli, second))

    for tier, flat in pending.items():
        if not flat:
            continue
        flat.sort(key=lambda item: (item[1]["source_version_id"], item[1]["start"]))
        first = _verdicts(ctx, tier, header, flat)
        other = "fast" if tier == "reasoning" else "reasoning"
        doubtful = [i for i, (verdict, _) in first.items() if flat[i][6] and verdict.verdict == "supports"]
        again = _verdicts(ctx, other, header, [flat[i] for i in doubtful]) if doubtful else {}
        opinion = {doubtful[k]: found for k, found in again.items()}
        for i, (verdict, alias) in first.items():
            claim, evidence, _, _, digest, nli, second = flat[i]
            result, reason, model = verdict.verdict, verdict.reason, alias
            note = "local model judgement; not independent ground truth"
            if i in opinion:
                model = f"{alias} + {opinion[i][1]}"
                if opinion[i][0].verdict != "supports":
                    result, reason = "partial", f"the two local models disagreed: {opinion[i][0].reason}"
            elif second and result == "supports":
                result, reason = "partial", "the required second model returned no verdict"
            if nli and nli["contradiction"] > 0.8 and result == "supports":
                result, reason = "partial", "the NLI classifier predicts a contradiction"
            vid = ledger.record_verification(claim["id"], method="llm", model=model, input_hash=digest,
                                             result=result, rationale=reason, limitations=note)
            ctx.db.run("UPDATE evidence SET relation=?,entailment_raw=?,verification_id=? WHERE id=?",
                       (result, (nli or {}).get("support"), vid, evidence["id"]))
            met = sorted({n for n in verdict.answers if 0 < n <= len(requirements)})
            # [] means off the question; [0] means on it but meeting no listed requirement.
            ctx.db.run("UPDATE claims SET answers=? WHERE id=?",
                       (dumps(met or [0]) if verdict.relevant else "[]", claim["id"]))

    counts: dict[str, int] = {}
    for claim in claims:
        evidence = ledger.evidence_for(claim["id"])
        retracted = any(e["retraction_status"] == "retracted" and e["relation"] in ("supports", "partial") for e in evidence)
        status, reason = ledger.decide([e["relation"] for e in evidence], retracted,
                                       weak_only=claim["importance"] == 3 and ledger.weak_only(claim["id"]))
        ledger.set_status(claim["id"], status, reason)
        counts[status] = counts.get(status, 0) + 1
    ctx.event("claims_verified", objective_id=ctx.task["objective_id"], **counts)
    return {"statuses": counts}


MAX_PAIRS = 30


def _conflict_pairs(claims: list[dict]) -> list[tuple[dict, dict]]:
    scored = []
    for i, a in enumerate(claims):
        for b in claims[i + 1:]:
            left, right = set(terms(a["proposition"])), set(terms(b["proposition"]))
            overlap = len(left & right) / max(1, len(left | right))
            differs = bool(numeric_problems(a["proposition"], b["proposition"]))
            negated = bool({"not", "no", "never"} & (set(a["norm"].split()) ^ set(b["norm"].split())))
            if overlap >= (0.25 if differs or negated else 0.45):
                scored.append((overlap + 0.2 * (differs or negated), a, b))
    return [(a, b) for _, a, b in sorted(scored, key=lambda x: (-max(x[1]["importance"], x[2]["importance"]),
                                                                -x[0], x[1]["id"]))[:MAX_PAIRS]]


def _record_conflict(ctx: Context, objective_id: str, a: dict, b: dict, relation: str, reason: str) -> None:
    ctx.db.insert("conflicts", {"id": f"cf_{a['id'][4:12]}_{b['id'][4:12]}", "run_id": ctx.run["id"],
                                "objective_id": objective_id, "claim_a": a["id"], "claim_b": b["id"],
                                "kind": relation, "reason": reason,
                                "status": "unresolved" if relation == "conflict" else "explained",
                                "created_at": now()}, ignore=True)
    if relation == "conflict":
        for claim in (a, b):
            ctx.svc.ledger.set_status(claim["id"], "disputed", f"conflicts with another claim: {reason}")


def _described(ctx: Context, claim: dict) -> str:
    evidence = next(iter(ctx.svc.ledger.evidence_for(claim["id"])), None)
    where = (f" [from {evidence['title']}, {evidence['published_at'] or 'undated'}: \u201c{evidence['quote'][:240]}\u201d]"
             if evidence else "")
    return f"{claim['proposition']} ({claim['qualifiers']}){where}"


def _find_conflicts(ctx: Context) -> None:
    svc = ctx.svc
    for objective in ctx.db.all("SELECT id FROM objectives WHERE run_id=?", (ctx.run["id"],)):
        claims = ctx.db.all("SELECT * FROM claims WHERE objective_id=? AND status IN ('supported','partially_supported','disputed') ORDER BY id",
                            (objective["id"],))
        pairs = []
        for a, b in _conflict_pairs(claims):
            if ctx.db.one("SELECT 1 FROM conflicts WHERE claim_a=? AND claim_b=?", (a["id"], b["id"])):
                continue
            left, right = versions(a["proposition"]), versions(b["proposition"])
            if left and right and not left & right:  # different versions cannot contradict each other
                if apparently_disagree(a["proposition"], b["proposition"]):
                    _record_conflict(ctx, objective["id"], a, b, "different_conditions", "they describe different versions")
                continue
            pairs.append((a, b))
        for start in range(0, len(pairs), 10):
            batch = pairs[start:start + 10]
            if ctx.budget().remaining("llm_output_tokens") < 1500:
                return
            user = "\n\n".join(f"Pair N{i + 1}:\n" + untrusted(
                f"N{i + 1}", f"A: {_described(ctx, a)}\nB: {_described(ctx, b)}") for i, (a, b) in enumerate(batch))
            try:
                result, _ = svc.gateway.complete(ctx.envelope("conflict", "reasoning", 1500), CONFLICT, user,
                                                 ConflictJudgements)
            except InferenceError as exc:
                if exc.kind in ("invalid_output", "context_overflow"):
                    continue
                raise
            for judgement in result.judgements:
                label = judgement.pair.strip("[] ").lstrip("N")
                if not label.isdigit() or not 0 < int(label) <= len(batch) or judgement.relation in ("agree", "unrelated"):
                    continue
                a, b = batch[int(label) - 1]
                if judgement.relation == "different_conditions" and not apparently_disagree(a["proposition"], b["proposition"]):
                    continue
                _record_conflict(ctx, objective["id"], a, b, judgement.relation, judgement.reason)


def progress_score(coverage: list[dict]) -> int:
    """What has actually been settled: requirements evidenced, independent accounts, and objectives covered.
    Extra claims that settle nothing do not count."""
    return sum(o["coverage"].get("requirements", 0) - len(o["coverage"].get("unmet", []))
               + min(o["coverage"]["independent_families"], 3) + min(o["coverage"]["supported"], 4)
               + (5 if o["status"] == "covered" else 0) for o in coverage)


def assess(ctx: Context) -> dict:
    """Conflicts, coverage and the continue/stop decision."""
    svc, run_id = ctx.svc, ctx.run["id"]
    _find_conflicts(ctx)
    coverage = svc.ledger.coverage(run_id, ctx.run["mode"])
    previous = ctx.db.one("SELECT payload FROM events WHERE run_id=? AND type='assessed' ORDER BY seq DESC LIMIT 1", (run_id,))
    score = progress_score(coverage)
    gained = score - (json.loads(previous["payload"]).get("score", 0) if previous else 0)
    no_progress = 0 if gained > 0 else ctx.run["no_progress"] + 1
    ctx.db.run("UPDATE runs SET no_progress=? WHERE id=?", (no_progress, run_id))

    order = ["unanswered", "weak", "contested", "partial"]
    gaps = sorted((o for o in coverage if o["status"] in order),
                  key=lambda o: (-o["importance"], order.index(o["status"])))
    budget = ctx.budget()
    critical = [o for o in gaps if o["importance"] == 3]
    reason = ""
    if not gaps:
        reason = "coverage_met"
    elif ctx.run["round"] + 1 >= ctx.limits["rounds"]:
        reason = "max_rounds"
    elif budget.remaining("queries") < 1:
        reason = "budget_queries"
    elif budget.remaining("sources") < 1:
        reason = "budget_sources"
    elif no_progress >= 2 and not critical:
        reason = "no_progress"
    elif no_progress >= 3:
        reason = "no_progress"
    elif ctx.request.scope == "local":
        reason = "local_corpus_exhausted"
    queries: list[dict] = []
    if not reason:
        tried = [r["text"] for r in ctx.db.all("SELECT text FROM queries WHERE run_id=?", (run_id,))]
        for objective in gaps[:4]:
            proposed: list[dict] = []
            user = (f"Question: {objective['question']}\nGaps: {', '.join(objective['coverage']['gaps'])}\n"
                    f"Today is {now()[:10]}.\nQueries already tried:\n" + "\n".join(f"- {t}" for t in tried[-20:]))
            disputed = ctx.db.all("SELECT a.proposition AS a,b.proposition AS b FROM conflicts x JOIN claims a ON a.id=x.claim_a "
                                  "JOIN claims b ON b.id=x.claim_b WHERE x.objective_id=? AND x.kind='conflict' LIMIT 3",
                                  (objective["id"],))
            if disputed:
                user += "\nSources disagree; search for what would settle it:\n" + "\n".join(
                    untrusted(f"N{i + 1}", f"{d['a']} / {d['b']}") for i, d in enumerate(disputed))
            try:
                result, _ = svc.gateway.complete(ctx.envelope("followup", "fast", 600), FOLLOWUP, user, FollowUp)
                proposed = [q.model_dump() for q in result.queries]
            except InferenceError as exc:
                if exc.kind not in ("invalid_output", "context_overflow"):
                    raise
            if not proposed:  # deterministic fallback keeps the search for counter-evidence alive
                base = " ".join(terms(objective["question"])[:8])
                proposed = [{"text": f"{base} limitations criticism", "intent": "counter"},
                            {"text": f"{base} independent evaluation", "intent": "primary"}]
            queries += [{**q, "objective_id": objective["id"]} for q in proposed[:2]]
    new_claims = ctx.db.scalar("SELECT COUNT(*) FROM claims WHERE run_id=? AND round=? AND status IN ('supported','partially_supported','disputed')",
                               (run_id, ctx.task["round"]))
    ctx.event("assessed", round=ctx.run["round"] + 1, gaps=len(gaps), new_claims=new_claims, score=score,
              stop=reason or None)
    return {"stop": reason, "queries": queries, "gaps": len(gaps)}


def synthesize(ctx: Context) -> dict:
    objective = ctx.db.one("SELECT * FROM objectives WHERE id=?", (ctx.task["objective_id"],))
    section = writer.write_section(ctx.svc, ctx.run["id"], objective, ctx.limits, cancelled=ctx.cancelled,
                                   task_id=ctx.task["id"], role_aliases=ctx.request.role_aliases)
    ctx.event("section_drafted", objective_id=objective["id"], paragraphs=len(section["paragraphs"]),
              removed_by_audit=len(section["audit"]["removed"]), assembly=section["audit"]["assembly"])
    return {"section_id": objective["id"], "objective_id": objective["id"], "title": objective["question"], **section}


def build_limitations(svc, run_id: str, stop_reason: str, request: RunRequest) -> list[str]:
    db = svc.db
    out = []
    reasons = {"max_rounds": "The round limit was reached with open gaps.",
               "no_progress": "Further searching stopped yielding new supported claims.",
               "no_new_queries": "No materially new queries could be formed.",
               "no_search_available": "No search provider was available.",
               "local_corpus_exhausted": "Only the selected local collections were searched.",
               "cancelled_by_user": "The run was cancelled before completion."}
    if stop_reason.startswith("budget_"):
        out.append(f"The {stop_reason[7:].replace('_', ' ')} budget was exhausted.")
    elif stop_reason in reasons:
        out.append(reasons[stop_reason])
    for objective in db.all("SELECT question,status,coverage FROM objectives WHERE run_id=? AND status!='covered' ORDER BY ord", (run_id,)):
        gaps = ", ".join(json.loads(objective["coverage"] or "{}").get("gaps", [])) or "not assessed"
        out.append(f"{objective['question']} — {objective['status']} ({gaps}).")
    fetched = {r["fetch_status"]: r["n"] for r in db.all(
        "SELECT fetch_status,COUNT(DISTINCT candidate_key) AS n FROM search_results WHERE run_id=? GROUP BY fetch_status", (run_id,))}
    if unread := fetched.get("failed", 0) + fetched.get("retry", 0):
        out.append(f"{unread} discovered source(s) could not be retrieved and were not used.")
    if fetched.get("abstract_only"):
        out.append(f"{fetched['abstract_only']} source(s) were available as abstract only.")
    failed_providers = set()
    for row in db.all("SELECT providers FROM queries WHERE run_id=?", (run_id,)):
        for name, info in json.loads(row["providers"] or "{}").items():
            name = name.removesuffix(" (page 2)")
            if info["status"] not in ("ok", "cached"):
                failed_providers.add(f"{name} ({info['status']}{', resets ' + info['reset_at'] if info.get('reset_at') else ''})")
    if failed_providers:
        out.append("Some searches failed: " + ", ".join(sorted(failed_providers)) + ".")
    if subject := personal_subject(request.goal):
        out.insert(0, f"This research cannot see your own {subject}. It reports only what is publicly documented; "
                      "whether that applies to yours has to be checked there.")
    if svc.retriever.status()["degraded"]:
        out.append("Retrieval was lexical only (no local embedding model), so relevant passages may have been missed.")
    return out


def report_status(coverage: list[dict], sections: list[dict], *, disputed: int, stop_reason: str,
                  cancelled_run: bool = False) -> tuple[str, dict]:
    """(status, gate counts). Recomputed on every publish, so a revision cannot keep an outdated verdict."""
    removed = sum(len(s.get("audit", {}).get("removed", [])) for s in sections)
    deterministic = any(s.get("audit", {}).get("assembly") == "deterministic" for s in sections)
    written = {s.get("objective_id") for s in sections if s.get("paragraphs")}
    missing = [o for o in coverage if o["id"] not in written]
    critical_open = [o for o in coverage if o["importance"] == 3 and o["status"] != "covered"]
    unmet = sum(len(o["coverage"].get("unmet", [])) for o in coverage)
    if cancelled_run:
        status = "cancelled_with_results"
    elif removed or disputed:
        status = "needs_review"
    elif (critical_open or missing or unmet or deterministic or stop_reason != "coverage_met"
          or any(o["status"] == "unanswered" for o in coverage)):
        status = "partial"
    else:
        status = "complete_under_rubric"
    return status, {"paragraphs_removed": removed, "critical_objectives_open": len(critical_open),
                    "sections_missing": len(missing), "requirements_unmet": unmet,
                    "disputed_critical_claims": disputed, "stop_reason": stop_reason}


def _disputed_critical(db, run_id: str) -> int:
    return db.scalar("SELECT COUNT(*) FROM claims WHERE run_id=? AND status='disputed' AND importance=3", (run_id,))


def assemble(svc, run: dict, sections: list[dict], stop_reason: str, *, cancelled_run: bool = False,
             answer: dict | None = None, ratings: dict[str, int] | None = None) -> dict:
    run_id = run["id"]
    request = RunRequest.model_validate(json.loads(run["request"]))
    coverage = svc.ledger.coverage(run_id, run["mode"])
    status, gates = report_status(coverage, sections, disputed=_disputed_critical(svc.db, run_id),
                                  stop_reason=stop_reason, cancelled_run=cancelled_run)
    written = {s.get("objective_id") for s in sections if s.get("paragraphs") or s.get("limitations")}
    sections = sections + [  # a section that could not be written is shown as missing, never silently dropped
        {"section_id": o["id"], "objective_id": o["id"], "title": o["question"], "paragraphs": [],
         "limitations": ["This section could not be written."], "input_hash": "missing"}
        for o in coverage if o["id"] not in written]
    parts = ([answer] if answer else []) + [report.key_findings(svc, run_id, ratings)] + [
        s for s in sections if s.get("paragraphs") or s.get("limitations")]
    conflicts = report.disputes_section(svc, run_id)
    if conflicts:
        parts.append(conflicts)
    cited = {c for part in parts for p in part["paragraphs"] for c in p["claim_ids"]}
    audit = {**gates, **source_metrics(svc.db, run_id, cited),
             "sentences_removed": sum(s.get("audit", {}).get("sentences_removed", 0) for s in parts if s.get("audit")),
             "queries": svc.db.scalar("SELECT COUNT(*) FROM queries WHERE run_id=?", (run_id,)),
             "rounds": run["round"] + 1, "fixture_data": bool(run["fixture"]), "template": request.template}
    limitations = build_limitations(svc, run_id, stop_reason, request)
    result = report.publish(svc, run_id, parts, status=status, limitations=limitations, audit=audit)
    record_relations(svc, run_id)
    return result


def source_metrics(db, run_id: str, cited_claims: set[str]) -> dict:
    """What was found, what was judged worth reading, what was read and what the report cites."""
    one = lambda sql: db.scalar(sql, (run_id,))
    marks = ",".join("?" for _ in cited_claims) or "NULL"
    cited = db.scalar(f"SELECT COUNT(DISTINCT v.source_id) FROM evidence e JOIN source_versions v "
                      f"ON v.id=e.source_version_id WHERE e.claim_id IN ({marks})", tuple(cited_claims))
    return {"sources_discovered": one("SELECT COUNT(DISTINCT candidate_key) FROM search_results WHERE run_id=?"),
            "sources_screened": one("SELECT COUNT(DISTINCT candidate_key) FROM search_results WHERE run_id=? "
                                    "AND (relevance IS NOT NULL OR fetch_status!='discovered')"),
            "sources_retrieved": one("SELECT COUNT(*) FROM run_sources WHERE run_id=?"), "sources_cited": cited}


def record_relations(svc, run_id: str) -> None:
    db = svc.db
    rows = db.all("SELECT c.id AS claim_id,e.id AS evidence_id,e.relation,s.id AS source_id,s.doi,v.published_at FROM claims c "
                  "JOIN evidence e ON e.claim_id=c.id JOIN source_versions v ON v.id=e.source_version_id "
                  "JOIN sources s ON s.id=v.source_id WHERE c.run_id=?", (run_id,))
    with db.tx():
        for row in rows:
            if row["relation"] in ("supports", "partial", "contradicts"):
                db.insert("relations", {"src": row["claim_id"], "rel": "contradicted_by" if row["relation"] == "contradicts" else "supported_by",
                                        "dst": row["source_id"], "evidence_id": row["evidence_id"], "observed_at": now(),
                                        "valid_as_of": row["published_at"]}, ignore=True)
        for row in db.all("SELECT claim_a,claim_b,kind FROM conflicts WHERE run_id=?", (run_id,)):
            db.insert("relations", {"src": row["claim_a"], "rel": "conflicts_with" if row["kind"] == "conflict" else "refines",
                                    "dst": row["claim_b"], "observed_at": now()}, ignore=True)


def publish(ctx: Context) -> dict:
    sections = [json.loads(r["result"]) for r in ctx.db.all(
        "SELECT t.result FROM tasks t JOIN objectives o ON o.id=t.objective_id WHERE t.run_id=? AND t.kind='synthesize' "
        "AND t.status='done' AND t.round=? ORDER BY o.ord", (ctx.run["id"], ctx.task["round"]))]
    existing = ctx.db.one("SELECT 1 FROM report_versions v JOIN reports r ON r.id=v.report_id WHERE r.run_id=? AND v.note=?",
                          (ctx.run["id"], ctx.task["id"]))
    if existing:
        return {"already_published": True}
    ratings = writer.rate_findings(ctx.svc, ctx.run["id"], ctx.request.goal, ctx.limits, cancelled=ctx.cancelled,
                                   task_id=ctx.task["id"], role_aliases=ctx.request.role_aliases)
    answer = writer.write_answer(ctx.svc, ctx.run["id"], ctx.request.goal, ctx.limits, cancelled=ctx.cancelled,
                                 task_id=ctx.task["id"], role_aliases=ctx.request.role_aliases, ratings=ratings)
    with ctx.db.tx():
        result = assemble(ctx.svc, ctx.run, sections, ctx.run["stop_reason"] or "coverage_met", answer=answer,
                          ratings=ratings)
        ctx.db.run("UPDATE report_versions SET note=? WHERE report_id=? AND version=?",
                   (ctx.task["id"], result["report_id"], result["version"]))
    ctx.event("report_ready", **result)
    return result


def _stored_sections(svc, run_id: str, sections: list[dict]) -> list[dict]:
    """Published sections keep no audit record; restore what each draft recorded."""
    out = []
    for section in sections:
        if "audit" not in section and section.get("objective_id"):
            row = svc.db.one("SELECT content FROM section_drafts WHERE run_id=? AND section_id=? "
                             "ORDER BY created_at DESC LIMIT 1", (run_id, section["objective_id"]))
            section = {**section, "audit": json.loads(row["content"])["audit"] if row else {}}
        out.append(section)
    return out


def revise(ctx: Context) -> dict:
    payload = ctx.task["payload"]
    current = report.load(ctx.svc, payload["report_id"])
    target = next((s for s in current["sections"] if s["section_id"] == payload["section_id"]), None)
    if target is None or not target.get("objective_id"):
        raise ValueError("only objective sections can be regenerated")
    objective = ctx.db.one("SELECT * FROM objectives WHERE id=?", (target["objective_id"],))
    ctx.db.run("DELETE FROM section_drafts WHERE run_id=? AND section_id=?", (ctx.run["id"], objective["id"]))
    fresh = writer.write_section(ctx.svc, ctx.run["id"], objective, ctx.limits, cancelled=ctx.cancelled,
                                 role_aliases=ctx.request.role_aliases,
                                 task_id=ctx.task["id"], instruction=payload.get("instruction", ""))
    ratings = writer.rate_findings(ctx.svc, ctx.run["id"], ctx.request.goal, ctx.limits, cancelled=ctx.cancelled,
                                   task_id=ctx.task["id"], role_aliases=ctx.request.role_aliases)
    sections = []
    for section in current["sections"]:
        if section["section_id"] == objective["id"]:
            sections.append({**section, **fresh})
        elif section["section_id"] == "key_findings":
            sections.append(report.key_findings(ctx.svc, ctx.run["id"], ratings))
        else:
            sections.append(section)
    status, gates = report_status(
        ctx.svc.ledger.coverage(ctx.run["id"], ctx.run["mode"]), _stored_sections(ctx.svc, ctx.run["id"], sections),
        disputed=_disputed_critical(ctx.db, ctx.run["id"]),
        stop_reason=current["audit"].get("stop_reason", "coverage_met"))
    result = report.publish(ctx.svc, ctx.run["id"], sections, status=status, limitations=current["limitations"],
                            audit={**current["audit"], **gates, "revised_section": objective["id"]},
                            note=ctx.task["id"])
    ctx.event("report_revised", **result)
    return result


HANDLERS = {"plan": plan, "search": search, "fetch": fetch, "extract": extract, "verify": verify, "assess": assess,
            "synthesize": synthesize, "publish": publish, "revise": revise}
