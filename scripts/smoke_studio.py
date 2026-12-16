"""Opt-in live test of the Dual GPU Studio integration: `python scripts/smoke_studio.py --yes`.

It uses only the OpenAI-compatible API. It may load a model (and Studio may evict an idle one);
anything this script loaded is unloaded again. It does not start, stop or reconfigure Studio.
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from typing import Literal

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from pydantic import BaseModel  # noqa: E402

from app.config.settings import load_settings  # noqa: E402
from app.inference.gateway import Envelope, untrusted  # noqa: E402
from app.services import Services  # noqa: E402


class Answer(BaseModel):
    verdict: Literal["supports", "contradicts", "neutral"]


def main() -> int:
    if "--yes" not in sys.argv:
        print(__doc__)
        return 2
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        svc = Services(load_settings().model_copy(deep=True, update={"data_dir": folder, "fixture_mode": False}))
        capabilities = svc.gateway.capabilities(refresh=True)
        if not capabilities["reachable"]:
            print(f"NOT VERIFIED: Studio is not reachable at {svc.settings.inference.base_url}")
            return 1
        print("models:", ", ".join(m["id"] for m in capabilities["models"]))
        ok = True
        try:
            for tier in ("fast", "reasoning"):
                try:
                    answer, meta = svc.gateway.complete(
                        Envelope(role="verify", tier=tier, max_output_tokens=200),
                        "Judge whether the evidence supports the claim.",
                        "Claim: the card drew 210 watts.\n" + untrusted("e1", "The card drew 210 watts while decoding."),
                        Answer, escalate=False)
                    call = svc.db.one("SELECT * FROM llm_calls ORDER BY id DESC LIMIT 1")
                    print(f"{tier}: {meta['alias']} -> {answer.verdict} | latency {call['latency_ms']} ms, "
                          f"first token {call['ttft_ms']} ms, tokens {call['input_tokens']}/{call['output_tokens']}")
                    ok = ok and answer.verdict == "supports"
                except Exception as exc:
                    print(f"{tier}: FAILED {type(exc).__name__}: {exc}")
                    ok = False
        finally:
            svc.gateway.release_loaded()
            svc.db.close()
        print("VERIFIED" if ok else "NOT VERIFIED")
        return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
