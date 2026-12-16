"""Deterministic per-run budgets. Reservations are atomic; limits are hard stops."""
from __future__ import annotations

from typing import Any

from app.db.database import Database, now
from app.observability.events import emit

PRESETS: dict[str, dict[str, float]] = {
    "quick": {"sources": 15, "queries": 8, "rounds": 2, "llm_input_tokens": 150_000, "llm_output_tokens": 40_000,
              "http_bytes": 100_000_000, "wall_seconds": 1800, "max_objectives": 3, "passages_per_objective": 8},
    "standard": {"sources": 40, "queries": 25, "rounds": 4, "llm_input_tokens": 600_000,
                 "llm_output_tokens": 140_000, "http_bytes": 300_000_000, "wall_seconds": 5400,
                 "max_objectives": 6, "passages_per_objective": 12},
    "deep": {"sources": 100, "queries": 60, "rounds": 6, "llm_input_tokens": 1_800_000, "llm_output_tokens": 400_000,
             "http_bytes": 800_000_000, "wall_seconds": 14400, "max_objectives": 9, "passages_per_objective": 18},
    "exhaustive": {"sources": 250, "queries": 150, "rounds": 12, "llm_input_tokens": 6_000_000,
                   "llm_output_tokens": 1_200_000, "http_bytes": 2_000_000_000, "wall_seconds": 43200,
                   "max_objectives": 12, "passages_per_objective": 24},
}
METERED = ("sources", "queries", "llm_input_tokens", "llm_output_tokens", "http_bytes")
SYNTHESIS_RESERVE = 0.25  # share of LLM budget that research stages may not consume


class BudgetExhausted(Exception):
    def __init__(self, resource: str):
        super().__init__(f"budget exhausted: {resource}")
        self.resource = resource


def limits_for(mode: str, overrides: dict[str, float] | None = None) -> dict[str, float]:
    limits = dict(PRESETS[mode])
    for key, value in (overrides or {}).items():
        if key not in limits or value is None:
            continue
        # A user may tighten any budget, or raise it up to the largest preset.
        limits[key] = max(1, min(float(value), PRESETS["exhaustive"][key]))
    return limits


class Budget:
    def __init__(self, db: Database, run_id: str, limits: dict[str, float], *, synthesis: bool = False):
        self.db, self.run_id, self.limits, self.synthesis = db, run_id, limits, synthesis

    def used(self, resource: str) -> float:
        return self.db.scalar("SELECT COALESCE(SUM(COALESCE(actual,reserved)),0) FROM budget_reservations "
                              "WHERE run_id=? AND resource=?", (self.run_id, resource))

    def limit(self, resource: str) -> float:
        value = self.limits[resource]
        if resource.startswith("llm_") and not self.synthesis:
            value *= 1 - SYNTHESIS_RESERVE
        return value

    def remaining(self, resource: str) -> float:
        return max(0.0, self.limit(resource) - self.used(resource))

    def reserve(self, resource: str, amount: float, ref: str = "") -> int:
        with self.db.tx():
            before = self.used(resource)
            if before + amount > self.limit(resource):
                raise BudgetExhausted(resource)
            row = self.db.insert("budget_reservations", {"run_id": self.run_id, "resource": resource,
                                                         "reserved": amount, "ref": ref, "created_at": now()})
            total = self.limits[resource]
            for threshold in (0.75, 0.9):
                if before < total * threshold <= before + amount:
                    emit(self.db, self.run_id, "budget_warning", resource=resource, percent=int(threshold * 100))
        return row

    def reserve_all(self, wanted: list[tuple[str, float]], ref: str = "") -> list[int]:
        """All of them or none: a refused second reservation must not leave the first one charged."""
        with self.db.tx():
            return [self.reserve(resource, amount, ref) for resource, amount in wanted]

    def reconcile(self, reservation: int, actual: float) -> None:
        self.db.run("UPDATE budget_reservations SET actual=? WHERE id=?", (actual, reservation))

    def snapshot(self) -> dict[str, Any]:
        out = {name: {"used": self.used(name), "limit": self.limits[name]} for name in METERED}
        run = self.db.one("SELECT round,active_seconds FROM runs WHERE id=?", (self.run_id,))
        out["rounds"] = {"used": run["round"] + 1, "limit": self.limits["rounds"]}
        out["wall_seconds"] = {"used": round(run["active_seconds"]), "limit": self.limits["wall_seconds"]}
        return out
