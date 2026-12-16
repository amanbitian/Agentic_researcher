"""How many requests at once does each configured Studio model serve best? (opt-in; loads the models)

    python scripts/bench_concurrency.py

Sends the same eight verification-sized prompts at 1, 2 and 4 in flight and records wall time and throughput.
Results go to evals/benchmarks/. Nothing is changed: set inference.max_concurrency_per_alias yourself.
"""
from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.config.settings import load_settings  # noqa: E402
from app.inference.contracts import VERIFIER, Verdicts  # noqa: E402
from app.inference.gateway import Envelope, untrusted  # noqa: E402
from app.services import Services  # noqa: E402

REQUESTS, LEVELS = 8, (1, 2, 4)


def prompt(n: int) -> str:
    facts = [f"Board {n}-{i} drew {100 + 7 * i} watts while decoding at batch size {i + 1}." for i in range(5)]
    return "\n\n".join(f"Claim K{i + 1}: {f}\n" + untrusted(f"K{i + 1}", f"quote: {f}") for i, f in enumerate(facts))


def main() -> int:
    report = {"created_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), "requests": REQUESTS, "rows": []}
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        base = load_settings()
        for tier in ("fast", "reasoning"):
            for level in LEVELS:
                settings = base.model_copy(deep=True, update={"data_dir": folder, "fixture_mode": False})
                settings.inference.max_concurrency_per_alias = level
                svc = Services(settings)
                try:
                    alias = svc.gateway.aliases(refresh=True)[tier]["alias"]

                    def call(n: int):
                        return svc.gateway.complete(Envelope(role="verify", tier=tier, max_output_tokens=700),
                                                    VERIFIER, prompt(n), Verdicts, escalate=False)[1]

                    call(99)  # load the model before timing
                    started = time.perf_counter()
                    with ThreadPoolExecutor(max_workers=level) as pool:
                        metas = list(pool.map(call, range(REQUESTS)))
                    seconds = time.perf_counter() - started
                    tokens = sum(m.get("output_tokens") or 0 for m in metas)
                    row = {"tier": tier, "alias": alias, "in_flight": level, "seconds": round(seconds, 2),
                           "output_tokens": tokens, "tokens_per_second": round(tokens / seconds, 1)}
                except Exception as exc:  # recorded, so a failed level is not read as a fast one
                    row = {"tier": tier, "in_flight": level, "error": f"{type(exc).__name__}: {exc}"[:200]}
                finally:
                    svc.db.close()
                report["rows"].append(row)
                print(row, flush=True)
    (ROOT / "evals" / "benchmarks").mkdir(parents=True, exist_ok=True)
    path = ROOT / "evals" / "benchmarks" / f"concurrency-{report['created_at'].replace(':', '').replace('+0000', 'Z')}.json"
    path.write_text(json.dumps(report, indent=1), encoding="utf-8")
    print(f"Written {path}")
    return 1 if any("error" in r for r in report["rows"]) else 0


if __name__ == "__main__":
    sys.exit(main())
