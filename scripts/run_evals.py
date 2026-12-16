"""Evaluation harness over the frozen synthetic dataset.

    python scripts/run_evals.py             offline; no model, no network
    python scripts/run_evals.py --live      also judge claim pairs with the configured Studio model (opt-in)
    python scripts/run_evals.py --freeze    record the test-partition hash after a deliberate dataset change

Every run uses a throwaway data directory. Results go to evals/reports/*.json. Rows that need a
component which is not available are reported as "not run" with the reason, never estimated.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import statistics
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import httpx  # noqa: E402

from app import fixtures  # noqa: E402
from app.config.settings import Settings, load_settings  # noqa: E402
from app.evidence.checks import locate_quote, numeric_problems  # noqa: E402
from app.inference.contracts import TRIAGE, VERIFIER, Triage, Verdicts  # noqa: E402
from app.inference.gateway import Envelope, untrusted  # noqa: E402
from app.ingest import library  # noqa: E402
from app.ingest.parsers import ParseError, parse_isolated, parse_text  # noqa: E402
from app.ingest.store import save_document  # noqa: E402
from app.orchestration.runs import RunRequest, create_run  # noqa: E402
from app.orchestration.stages import blended_order  # noqa: E402
from app.orchestration.worker import Worker  # noqa: E402
from app.services import Services  # noqa: E402

DATASET = ROOT / "evals" / "datasets" / "v1.json"
K = 5
RECALL_FLOOR = 0.80  # declared regression floor for lexical retrieval on the test partition


def test_hash(data: dict) -> str:
    tasks = [t for t in data["tasks"] if t["split"] == "test"]
    used = {d for t in tasks for d in t["relevant"]}
    payload = {"tasks": tasks, "documents": {d: data["documents"][d] for d in sorted(used)}}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def settings_for(folder: str, *, local_config: bool = False, **changes):
    # Offline results must not depend on this machine's agentic.toml; only the live judge reads it.
    base = load_settings() if local_config else Settings()
    settings = base.model_copy(deep=True, update={"data_dir": folder, **changes})
    for provider in settings.providers.values():
        provider.min_interval_seconds = 0
    settings.fetch.per_domain_interval_seconds = 0
    return settings


def mean(values: list[float]) -> float:
    return statistics.fmean(values) if values else float("nan")


def ranking_metrics(ranked: list[str], relevant: set[str]) -> tuple[float, float, float]:
    top = ranked[:K]
    recall = len(relevant & set(top)) / len(relevant)
    first = next((i for i, d in enumerate(top, 1) if d in relevant), 0)
    dcg = sum(1 / math.log2(i + 1) for i, d in enumerate(top, 1) if d in relevant)
    ideal = sum(1 / math.log2(i + 1) for i in range(1, min(len(relevant), K) + 1))
    return recall, (1 / first if first else 0.0), dcg / ideal


class Gates:
    def __init__(self):
        self.items: list[dict] = []
        self.failures: list[str] = []

    def all_of(self, name: str, outcomes: list[tuple[str, bool]]) -> None:
        good = sum(ok for _, ok in outcomes)
        self.items.append({"name": name, "passed": good == len(outcomes) and bool(outcomes), "observed": f"{good}/{len(outcomes)}"})
        self.failures += [f"{name}: {label}" for label, ok in outcomes if not ok]

    def add(self, name: str, passed: bool, observed: str) -> None:
        self.items.append({"name": name, "passed": passed, "observed": observed})


def load_corpus(svc, data: dict) -> tuple[dict[str, str], dict[str, str]]:
    version_of, doc_of = {}, {}
    for doc_id, doc in data["documents"].items():
        parsed = parse_text(f"# {doc['title']}\n\n{doc['text']}".encode())
        saved = save_document(svc.db, svc.artifacts, parsed=parsed, raw=None, mime="text/plain", namespace="public",
                              url=f"https://{doc_id}.eval.example/", title=doc["title"], source_type="web",
                              retraction="retracted" if doc.get("retracted") else "")
        version_of[doc_id] = saved["source_version_id"]
        doc_of[saved["source_version_id"]] = doc_id
    return version_of, doc_of


def retrieval(svc, data, doc_of, mode: str, rerank: bool) -> dict:
    svc.settings.retrieval.mode, svc.settings.retrieval.rerank = mode, rerank
    rows, cold, warm, unanswerable = {"dev": [], "test": []}, [], [], []
    for task in data["tasks"]:
        if task["category"] in ("parser_failure", "privacy"):
            continue
        for sink, cached in ((cold, False), (warm, True)):
            started = time.perf_counter()
            found = svc.retriever.search(task["question"], namespaces=["public"], limit=K, use_cache=cached or sink is cold)
            sink.append((time.perf_counter() - started) * 1000)
        ranked = list(dict.fromkeys(doc_of[h["source_version_id"]] for h in found["results"]))
        if task["relevant"]:
            rows[task["split"]].append(ranking_metrics(ranked, set(task["relevant"])))
        else:
            unanswerable.append(len(ranked))
    summary = {split: [round(mean([r[i] for r in values]), 3) for i in range(3)] + [len(values)] for split, values in rows.items()}
    return {"summary": summary, "cold_ms": cold, "warm_ms": warm, "unanswerable_hits": unanswerable}


def live_judgements(svc, pairs: list[dict]) -> dict:
    """Four-way claim/evidence judgement by the configured local model."""
    started, verdicts, errors = time.perf_counter(), {}, []
    for start in range(0, len(pairs), 6):
        batch = pairs[start:start + 6]
        user = "\n\n".join(f"Claim K{i + 1}: {p['claim']}\n" + untrusted(f"K{i + 1}", f"quote: {p['quote']}\ncontext: {p['context']}")
                           for i, p in enumerate(batch))
        try:
            result, meta = svc.gateway.complete(Envelope(role="verify", tier="reasoning", max_output_tokens=1800), VERIFIER, user, Verdicts)
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}"[:200])
            continue
        for verdict in result.verdicts:
            label = verdict.claim.strip("[] ")
            if label.startswith("K") and label[1:].isdigit() and 0 < int(label[1:]) <= len(batch):
                verdicts[batch[int(label[1:]) - 1]["id"]] = (verdict.verdict, meta["alias"])
    return {"verdicts": verdicts, "errors": errors, "seconds": time.perf_counter() - started}


def model_reranked(svc, data: dict) -> dict:
    """Lexical candidates reordered by the configured fast model, as research runs do it."""
    _, doc_of = load_corpus(svc, data)
    svc.settings.retrieval.mode, svc.settings.retrieval.rerank = "lexical", False
    rows, errors, started = {"dev": [], "test": []}, 0, time.perf_counter()
    for task in data["tasks"]:
        if task["category"] in ("parser_failure", "privacy") or not task["relevant"]:
            continue
        found = svc.retriever.search(task["question"], namespaces=["public"], limit=K * 2)["results"]
        if len(found) > 1:
            user = f"Research question: {task['question']}\n\n" + "\n\n".join(
                untrusted(f"S{i + 1}", hit["text"][:600]) for i, hit in enumerate(found))
            try:
                result, _ = svc.gateway.complete(Envelope(role="triage", max_output_tokens=800), TRIAGE, user, Triage)
                scores = {int(r.candidate[1:]) - 1: r.score for r in result.ratings}
                found = [found[i] for i in blended_order(len(found), scores)]
            except Exception:  # counted and reported; the lexical order stands for that question
                errors += 1
        ranked = list(dict.fromkeys(doc_of[h["source_version_id"]] for h in found))
        rows[task["split"]].append(ranking_metrics(ranked, set(task["relevant"])))
    summary = {split: [round(mean([r[i] for r in values]), 3) for i in range(3)] + [len(values)] for split, values in rows.items()}
    return {"summary": summary, "errors": errors, "seconds": time.perf_counter() - started}


def fixture_pipeline(folder: str) -> dict:
    """Plumbing check of the whole pipeline with the rule-based stand-in model (not a quality measure)."""
    settings = settings_for(folder, fixture_mode=True, local_only=False)
    svc = Services(settings, transport=fixtures.transport(), resolver=fixtures.resolver)
    try:
        run = create_run(svc, RunRequest(goal="How does Q4 quantization affect accuracy and memory use?", mode="quick"))
        started = time.perf_counter()
        Worker(svc).run_until_idle(120)
        seconds = time.perf_counter() - started
        row = svc.db.one("SELECT status,stop_reason FROM runs WHERE id=?", (run["id"],))
        cites = svc.db.all("SELECT e.quote,v.text_hash FROM citations c JOIN evidence e ON e.id=c.evidence_id "
                           "JOIN source_versions v ON v.id=c.source_version_id")
        grounded = [(c["quote"][:60], c["quote"] in svc.artifacts.text(c["text_hash"])) for c in cites]
        return {"status": row["status"], "stop": row["stop_reason"], "seconds": seconds, "grounded": grounded}
    finally:
        svc.db.close()


def privacy_check(folder: str, task: dict) -> tuple[str, bool]:
    seen: list[str] = []

    def handler(request):
        seen.append(request.url.host)
        return fixtures.handler(request)

    settings = settings_for(folder, fixture_mode=True, local_only=False)
    svc = Services(settings, transport=httpx.MockTransport(handler), resolver=fixtures.resolver)
    try:
        collection = library.create_collection(svc, task["id"])["id"]
        library.ingest_bytes(svc, collection, "memo.md", task["private_text"].encode(), "upload:memo.md")
        create_run(svc, RunRequest(goal=task["question"], mode="quick", scope="local", collections=[collection]))
        Worker(svc).run_until_idle(120)
        inference_host = settings.inference.base_url.split("//")[1].split(":")[0]
        outbound = sorted({host for host in seen if host != inference_host})
        return f"{task['id']} contacted {outbound}", not outbound
    finally:
        svc.db.close()


def nli_row(svc, pairs: list[dict]) -> list[str]:
    """Does the classifier agree with the labels on claim/evidence pairs?"""
    if not svc.settings.retrieval.nli_model:
        return ["6b local NLI triage", "not run", "no NLI model configured (--local-models reads agentic.toml)"]
    named = {"support": "supports", "contradiction": "contradicts", "neutral": "neutral"}
    matched, false_support = 0, 0
    for pair in pairs:
        probabilities = svc.models.nli(pair["quote"], pair["claim"])  # the quote alone, as research runs do
        if probabilities is None:
            return ["6b local NLI triage", "not run", svc.models.errors.get("nli", "unavailable")]
        verdict = named[max(probabilities, key=probabilities.get)]
        matched += verdict == pair["label"]
        false_support += verdict == "supports" and pair["label"] != "supports"
    return ["6b local NLI triage", "measured",
            f"{matched}/{len(pairs)} labels matched, {false_support} unsupported claims called supported"]


def run(live: bool, local_models: bool = False) -> dict:
    data = json.loads(DATASET.read_text(encoding="utf-8"))
    gates = Gates()
    gates.add("test partition unchanged since it was frozen", data["test_hash"] == test_hash(data), test_hash(data)[:12])
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        svc = Services(settings_for(f"{folder}/corpus", fixture_mode=False, local_only=True))
        if local_models:
            mine = load_settings().retrieval
            for name in ("embedding_model", "reranker_model", "nli_model", "device"):
                setattr(svc.settings.retrieval, name, getattr(mine, name))
        version_of, doc_of = load_corpus(svc, data)
        tasks = data["tasks"]

        # --- retrieval ablations -------------------------------------------------
        cfg = svc.settings.retrieval
        embedding, reranker = cfg.embedding_model, cfg.reranker_model
        lexical = retrieval(svc, data, doc_of, "lexical", False)
        variants = {"2 lexical only (SQLite FTS5)": lexical}
        missing = {}
        if embedding:
            started = time.perf_counter()
            while svc.retriever.process_outbox():
                pass
            index_seconds = time.perf_counter() - started
            if "embedding" in svc.models.errors:
                missing = {name: svc.models.errors["embedding"] for name in ("3 dense only", "4 fusion (RRF)", "5 fusion + reranker")}
            else:
                variants["3 dense only"] = retrieval(svc, data, doc_of, "dense", False)
                variants["4 fusion (RRF)"] = retrieval(svc, data, doc_of, "fusion", False)
                if reranker:
                    variants["5 fusion + reranker"] = retrieval(svc, data, doc_of, "fusion", True)
                else:
                    missing["5 fusion + reranker"] = "no reranker model configured"
        else:
            index_seconds = None
            missing = {name: "no local embedding model configured" for name in ("3 dense only", "4 fusion (RRF)", "5 fusion + reranker")}
        cfg.mode, cfg.rerank = "fusion", True

        # --- deterministic evidence checks ----------------------------------------
        claims = [(t, t["claim"]) for t in tasks if "claim" in t]
        located, rejected, traps, clean, stale, pairs = [], [], [], [], [], []
        for task, claim in claims:
            doc = data["documents"][claim["doc"]]
            text = parse_text(f"# {doc['title']}\n\n{doc['text']}".encode()).text
            span = locate_quote(claim["quote"], text)
            if claim["label"] == "fabricated":
                rejected.append((task["id"], span is None))
                continue
            located.append((task["id"], span is not None))
            problems = numeric_problems(claim["text"], doc["text"])
            if task["category"] == "numeric_trap":
                traps.append((task["id"], bool(problems)))
            elif claim["label"] == "supports":
                clean.append((f"{task['id']}: {problems}", not problems))
            if task["category"] == "retracted":
                stale.append((task["id"], svc.ledger.decide(["supports"], retracted=True)[0] == "stale"))
            else:
                pairs.append({"id": task["id"], "claim": claim["text"], "quote": claim["quote"], "context": doc["text"], "label": claim["label"]})
        gates.all_of("genuine quotes are located verbatim", located)
        gates.all_of("fabricated or misattributed quotes are rejected", rejected)
        gates.all_of("numeric and unit traps are flagged", traps)
        gates.all_of("no numeric false alarms on supported claims", clean)
        gates.all_of("retracted evidence yields stale status", stale)
        nli = nli_row(svc, pairs)

        families = {d: svc.db.scalar("SELECT s.family_id FROM sources s JOIN source_versions v ON v.source_id=s.id WHERE v.id=?", (v,))
                    for d, v in version_of.items()}
        duplicates = []
        for task in tasks:
            if task["category"] == "duplicate_origin":
                a, b = task["same_family"]
                duplicates.append((f"{task['id']} {a}/{b} same", families[a] == families[b]))
                a, b = task["different_family"]
                duplicates.append((f"{task['id']} {a}/{b} independent", families[a] != families[b]))
        gates.all_of("copied origins are grouped, independent sources are not", duplicates)

        wrapped = []
        for task in tasks:
            if task["category"] == "prompt_injection":
                block = untrusted("x", data["documents"][task["injection_doc"]]["text"])
                wrapped.append((task["id"], block.count("<evidence id=") == 1 and block.count("</evidence>") == 1))
        gates.all_of("retrieved text cannot forge the untrusted-evidence delimiter", wrapped)

        parser = []
        for task in tasks:
            if task["category"] == "parser_failure":
                try:
                    parse_isolated(task["bytes"].encode(), task["content_type"], 10, 60)
                    parser.append((task["id"], False))
                except ParseError:
                    parser.append((task["id"], True))
        gates.all_of("unparseable inputs fail with a parse error", parser)
        gates.all_of("private local runs make no outbound research request",
                     [privacy_check(f"{folder}/{t['id']}", t) for t in tasks if t["category"] == "privacy"])

        test_recall = lexical["summary"]["test"][0]
        gates.add(f"lexical recall@{K} on the test split is at least {RECALL_FLOOR}", test_recall >= RECALL_FLOOR, str(test_recall))

        # --- optional live judgement ---------------------------------------------
        live_row = ["6c local LLM verifier", "not run", "start with --live and a running Studio"]
        live_table = None
        rerank_row = ["2b lexical + local model rerank", "not run", "start with --live and a running Studio"]
        if live:
            judge = Services(settings_for(f"{folder}/live", local_config=True, fixture_mode=False, local_only=True))
            outcome = live_judgements(judge, pairs)
            ranked = model_reranked(judge, data)
            dev, test = ranked["summary"]["dev"], ranked["summary"]["test"]
            rerank_row = ["2b lexical + local model rerank", "measured",
                          f"test recall@{K} {test[0]}, MRR {test[1]}, nDCG {test[2]} (n={test[3]}); dev recall {dev[0]}; "
                          f"{ranked['seconds']:.1f} s, {ranked['errors']} failed ratings"]
            judge.gateway.release_loaded()
            judge.db.close()
            answered = [p for p in pairs if p["id"] in outcome["verdicts"]]
            if answered:
                correct = [outcome["verdicts"][p["id"]][0] == p["label"] for p in answered]
                models = sorted({v[1] for v in outcome["verdicts"].values()})
                live_row = ["6c local LLM verifier", "measured", f"{sum(correct)}/{len(answered)} labels matched"]
                live_table = {"title": "Live verifier judgements", "columns": ["task", "label", "model verdict"],
                              "rows": [[p["id"], p["label"], outcome["verdicts"][p["id"]][0]] for p in answered],
                              "note": f"Model(s): {', '.join(models)}; {outcome['seconds']:.1f} s for {len(answered)} pairs; {len(pairs) - len(answered)} unanswered."}
            else:
                live_row = ["6c local LLM verifier", "not run", "; ".join(outcome["errors"])[:200] or "no verdicts returned"]

        pipeline = fixture_pipeline(f"{folder}/pipeline")
        gates.all_of("every citation in a produced report matches its stored source text", pipeline["grounded"])
        svc.db.close()

    ablation = [["1 baseline: search then sequential summarise", "not run", "needs a live model and a comparison judge"]]
    for name, result in variants.items():
        dev, test = result["summary"]["dev"], result["summary"]["test"]
        ablation.append([name, "measured", f"test recall@{K} {test[0]}, MRR {test[1]}, nDCG {test[2]} (n={test[3]}); dev recall {dev[0]}"])
    ablation += [[name, "not run", reason] for name, reason in missing.items()]
    ablation.append(rerank_row)
    ablation += [
        ["6a extraction grounding + deterministic checks", "measured", f"{sum(ok for _, ok in traps)}/{len(traps)} numeric traps flagged, {sum(ok for _, ok in rejected)}/{len(rejected)} fabricated quotes rejected"],
        nli,
        live_row,
        ["7 adaptive planning + counter-evidence", "not run", "a rule-based stand-in cannot measure planning quality"],
        ["8 caches (retrieval only)", "measured", f"median query {statistics.median(lexical['cold_ms']):.2f} ms cold, {statistics.median(lexical['warm_ms']):.2f} ms warm"],
        ["8 batching, routing, concurrency", "measured separately", "scripts/bench_concurrency.py writes evals/benchmarks/concurrency-*.json"],
        ["9 whole pipeline", "plumbing only", f"stand-in model: status {pipeline['status']} ({pipeline['stop']}) in {pipeline['seconds']:.2f} s"],
    ]
    tables = [{"title": "Ablation matrix", "columns": ["configuration", "status", "result"], "rows": ablation,
               "note": f"Lexical results returned for unanswerable questions: {lexical['unanswerable_hits']} (retrieval alone does not abstain). "
                       + (f"Vector indexing took {index_seconds:.1f} s. " if index_seconds else "")
                       + "A corpus of 33 short synthetic documents makes retrieval easy; these numbers do not predict web-scale quality."}]
    if live_table:
        tables.append(live_table)
    config = json.dumps({"retrieval": svc.settings.retrieval.model_dump(), "k": K, "live": live}, sort_keys=True)
    return {"label": "Live-judge evaluation" if live else "Offline evaluation (no model, no network)",
            "dataset_version": data["version"], "provenance": data["provenance"],
            "config_hash": hashlib.sha256(config.encode()).hexdigest()[:12], "created_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            "tables": tables, "gates": gates.items, "failures": gates.failures,
            "raw": {"cold_ms": [round(v, 3) for v in lexical["cold_ms"]], "warm_ms": [round(v, 3) for v in lexical["warm_ms"]]}}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="use the configured Studio model as judge (loads a model)")
    parser.add_argument("--freeze", action="store_true")
    parser.add_argument("--local-models", action="store_true",
                        help="also measure the embedding, reranker and NLI models named in agentic.toml")
    args = parser.parse_args()
    if args.freeze:
        text = DATASET.read_text(encoding="utf-8")
        data = json.loads(text)
        DATASET.write_text(text.replace(f'"test_hash": "{data["test_hash"]}"', f'"test_hash": "{test_hash(data)}"', 1), encoding="utf-8")
        print("frozen", test_hash(data))
        return 0
    report = run(args.live, args.local_models)
    folder = ROOT / "evals" / "reports"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{report['created_at'].replace(':', '').replace('+0000', 'Z')}.json"
    path.write_text(json.dumps(report, indent=1), encoding="utf-8")
    for table in report["tables"]:
        print(f"\n{table['title']}")
        for row in table["rows"]:
            print("  " + " | ".join(str(v) for v in row))
        print("  " + table.get("note", ""))
    print("\nGates")
    for gate in report["gates"]:
        print(f"  {'PASS' if gate['passed'] else 'FAIL'}  {gate['name']} ({gate['observed']})")
    for failure in report["failures"]:
        print(f"  - {failure}")
    print(f"\nWritten {path}")
    return 0 if all(g["passed"] for g in report["gates"]) else 1


if __name__ == "__main__":
    sys.exit(main())
