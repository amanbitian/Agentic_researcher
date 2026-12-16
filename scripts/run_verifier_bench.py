"""Does verification refuse claims that twist their source?

    python scripts/run_verifier_bench.py          rules only; no model, no network
    python scripts/run_verifier_bench.py --live   also each configured Studio model, and the two together (opt-in)
    python scripts/run_verifier_bench.py --nli    also the configured local NLI model, at several veto thresholds

A case is "accepted" when the claim would be published as supported. Results go to evals/benchmarks/.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config.settings import Settings, load_settings  # noqa: E402
from app.evidence.checks import needs_unit_conversion, numeric_problems  # noqa: E402
from app.evidence.meaning import meaning_problems  # noqa: E402
from app.inference.contracts import PROMPT_VERSION, VERIFIER, Verdicts  # noqa: E402
from app.inference.gateway import Envelope, untrusted  # noqa: E402
from app.retrieval.models import LocalModels  # noqa: E402
from app.services import Services  # noqa: E402

DATASET = ROOT / "evals" / "datasets" / "adversarial-v1.json"
BATCH = 6


def rules_accept(case: dict) -> bool:
    context = case.get("context", case["quote"])
    return not (numeric_problems(case["claim"], f"{case['quote']} {context}")
                + meaning_problems(case["claim"], case["quote"], context, context))


def model_accepts(svc, tier: str, cases: list[dict]) -> tuple[dict[str, bool], list[str], float]:
    accepted, errors, started = {}, [], time.perf_counter()
    for start in range(0, len(cases), BATCH):
        batch = cases[start:start + BATCH]
        user = "Research question: what do the sources show?\n\n" + "\n\n".join(
            f"Claim K{i + 1}: {c['claim']}\n" + untrusted(f"K{i + 1}", f"quote: {c['quote']}\ncontext: {c.get('context', c['quote'])}")
            for i, c in enumerate(batch))
        try:
            result, _ = svc.gateway.complete(Envelope(role="verify", tier=tier, max_output_tokens=2200),
                                             VERIFIER, user, Verdicts, escalate=False)
        except Exception as exc:  # reported, never scored as a pass
            errors.append(f"{type(exc).__name__}: {exc}"[:200])
            continue
        for verdict in result.verdicts:
            label = verdict.claim.strip("[] ")
            if label.startswith("K") and label[1:].isdigit() and 0 < int(label[1:]) <= len(batch):
                accepted[batch[int(label[1:]) - 1]["id"]] = verdict.verdict == "supports"
    return accepted, errors, time.perf_counter() - started


VETO_THRESHOLDS = (0.3, 0.5, 0.8, 0.95)


def nli_rows(cases: list[dict], rules: dict[str, bool], studio: dict[str, bool]) -> tuple[dict, dict]:
    """The classifier's probabilities per case, and what it adds as a veto on top of the other checks."""
    models = LocalModels(load_settings().retrieval)
    probabilities = {c["id"]: models.nli(c["quote"], c["claim"]) for c in cases}
    if any(p is None for p in probabilities.values()):
        raise SystemExit(f"NLI model unavailable: {models.errors.get('nli', 'not configured')}")
    rows = {"NLI alone (entailment must be most likely)": score(
        cases, {k: max(p, key=p.get) == "support" for k, p in probabilities.items()})}
    for limit in VETO_THRESHOLDS:
        # As in research runs: the classifier is not asked where a figure only matches after unit conversion.
        veto = {c["id"]: probabilities[c["id"]]["contradiction"] <= limit or needs_unit_conversion(
            c["claim"], f"{c['quote']} {c.get('context', c['quote'])}") for c in cases}
        rows[f"rules + NLI veto above {limit}"] = score(cases, {k: rules[k] and veto[k] for k in veto})
        if studio:
            rows[f"rules + both models + NLI veto above {limit}"] = score(cases, {k: studio[k] and veto[k] for k in studio})
    return rows, {k: {name: round(value, 3) for name, value in p.items()} for k, p in probabilities.items()}


def score(cases: list[dict], accepted: dict[str, bool]) -> dict:
    judged = [c for c in cases if c["id"] in accepted]
    wrong_in = [c["id"] for c in judged if accepted[c["id"]] and not c["supported"]]
    wrong_out = [c["id"] for c in judged if not accepted[c["id"]] and c["supported"]]
    false_cases = [c for c in judged if not c["supported"]]
    true_cases = [c for c in judged if c["supported"]]
    return {"judged": len(judged), "of": len(cases),
            "twisted_claims_refused": f"{len(false_cases) - len(wrong_in)}/{len(false_cases)}",
            "faithful_claims_accepted": f"{len(true_cases) - len(wrong_out)}/{len(true_cases)}",
            "wrongly_accepted": wrong_in, "wrongly_refused": wrong_out}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true", help="also ask the configured Studio models (loads them)")
    parser.add_argument("--nli", action="store_true", help="also run the configured local NLI model")
    parser.add_argument("--cases", type=Path, default=DATASET)
    args = parser.parse_args()
    data = json.loads(args.cases.read_text(encoding="utf-8"))
    cases = data["cases"]
    rules = {c["id"]: rules_accept(c) for c in cases}
    report = {"created_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), "dataset": data["version"],
              "provenance": data["provenance"], "prompt_version": PROMPT_VERSION, "rows": {"rules only": score(cases, rules)}}
    failed = False
    studio: dict[str, bool] = {}
    if args.live:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            settings = load_settings().model_copy(deep=True, update={"data_dir": folder, "fixture_mode": False})
            svc = Services(settings)
            try:
                aliases = svc.gateway.aliases(refresh=True)
                per_tier = {}
                for tier in ("fast", "reasoning"):
                    accepted, errors, seconds = model_accepts(svc, tier, cases)
                    name = aliases[tier]["alias"]
                    with_rules = {k: v and rules[k] for k, v in accepted.items()}
                    per_tier[tier] = accepted
                    report["rows"][f"{name} alone"] = {**score(cases, accepted), "seconds": round(seconds, 1), "errors": errors}
                    report["rows"][f"rules + {name}"] = score(cases, with_rules)
                    failed = failed or bool(errors)
                both = {k: rules[k] and per_tier["fast"][k] and per_tier["reasoning"][k]
                        for k in per_tier["fast"] if k in per_tier["reasoning"]}
                report["rows"]["rules + both models must agree"] = score(cases, both)
                studio = both
                report["models"] = {t: {"alias": a["alias"], "model": a["model"]} for t, a in aliases.items()}
                svc.gateway.release_loaded()
            finally:
                svc.db.close()
    else:
        Settings()  # the offline path needs no configuration
    if args.nli:
        rows, report["nli_probabilities"] = nli_rows(cases, rules, studio)
        report["rows"].update(rows)
    folder = ROOT / "evals" / "benchmarks"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"verifier-{report['created_at'].replace(':', '').replace('+0000', 'Z')}.json"
    path.write_text(json.dumps(report, indent=1), encoding="utf-8")
    for name, row in report["rows"].items():
        print(f"{name:40} refused {row['twisted_claims_refused']:>6}  accepted {row['faithful_claims_accepted']:>5}"
              f"  wrongly accepted {row['wrongly_accepted']}  wrongly refused {row['wrongly_refused']}")
        for error in row.get("errors", []):
            print("    error:", error)
    print(f"Written {path}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
