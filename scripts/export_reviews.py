"""Turn human reviews into benchmark cases and a failure summary, so checks can be tuned against real mistakes.

    python scripts/export_reviews.py
    python scripts/run_verifier_bench.py --live --cases data/evals/reviewed-cases.json

Writes under the data directory (private, not committed): it contains claims and quotes from your own runs.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config.settings import load_settings  # noqa: E402
from app.services import Services  # noqa: E402


def export(svc) -> dict:
    cases = []
    rows = svc.db.all("SELECT c.id,c.proposition,v.result FROM verifications v JOIN claims c ON c.id=v.claim_id "
                      "WHERE v.method='human' AND v.id IN (SELECT MAX(id) FROM verifications WHERE method='human' "
                      "GROUP BY claim_id) ORDER BY v.id")
    for row in rows:
        evidence = next(iter(svc.ledger.evidence_for(row["id"])), None)
        if evidence and row["result"] in ("human_reviewed", "unsupported"):
            cases.append({"id": row["id"], "category": "reviewed", "claim": row["proposition"],
                          "quote": evidence["quote"], "supported": row["result"] == "human_reviewed"})
    feedback = {f"{r['target_type']}: {r['label']}": r["n"] for r in svc.db.all(
        "SELECT target_type,label,COUNT(*) AS n FROM feedback GROUP BY target_type,label")}
    return {"version": "reviewed", "provenance": "Claims a person accepted or rejected in this installation.",
            "cases": cases, "feedback_counts": feedback}


def main() -> int:
    svc = Services(load_settings())
    try:
        data = export(svc)
        folder = Path(svc.settings.data_dir) / "evals"
    finally:
        svc.db.close()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / "reviewed-cases.json"
    path.write_text(json.dumps(data, indent=1), encoding="utf-8")
    print(f"{len(data['cases'])} reviewed claim(s); feedback: {data['feedback_counts'] or 'none'}. Written {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
