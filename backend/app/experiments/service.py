"""Experiments: immutable plan -> digest-bound approval -> container with no network.
Disabled unless switched on and a container runtime with the image already present is available."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from app.db.database import dumps, new_id, now


class ExperimentPlan(BaseModel):
    """Everything the operator approves. Changing any field changes the digest."""
    model_config = ConfigDict(extra="forbid")
    hypothesis: str = Field(min_length=5, max_length=2000)
    baseline: str = Field("", max_length=2000)
    data_provenance: str = Field("", max_length=2000)
    code: str = Field(min_length=1, max_length=100_000)  # a single Python script
    expected_outputs: str = Field("", max_length=2000)
    seed: int = 0
    max_seconds: int = Field(60, ge=1, le=3600)
    max_memory_mb: int = Field(512, ge=64, le=16384)
    max_cpus: float = Field(1.0, gt=0, le=16)


class ExperimentError(Exception):
    pass


def digest(plan: ExperimentPlan, image: str) -> str:
    return hashlib.sha256(dumps({**plan.model_dump(), "image": image}).encode()).hexdigest()


def availability(svc) -> dict:
    cfg = svc.settings.experiments
    if not cfg.enabled:
        return {"available": False, "reason": "experiments are disabled in Settings"}
    binary = shutil.which(cfg.runtime)
    if not binary:
        return {"available": False, "reason": f"{cfg.runtime} is not installed"}
    try:
        found = subprocess.run([binary, "image", "inspect", cfg.image], capture_output=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return {"available": False, "reason": f"{cfg.runtime} did not respond"}
    if found.returncode:
        return {"available": False, "reason": f"{cfg.runtime} is not running or image '{cfg.image}' is not present locally"}
    return {"available": True, "reason": None, "image": cfg.image, "network": "none", "gpu": False}


def create(svc, plan: ExperimentPlan, run_id: str | None = None) -> dict:
    row = {"id": new_id("xp"), "run_id": run_id, "digest": digest(plan, svc.settings.experiments.image),
           "plan": dumps(plan.model_dump()), "status": "awaiting_approval", "created_at": now(), "updated_at": now()}
    svc.db.insert("experiment_plans", row)
    return get(svc, row["id"])


def get(svc, experiment_id: str) -> dict:
    row = svc.db.one("SELECT * FROM experiment_plans WHERE id=?", (experiment_id,))
    if row is None:
        raise KeyError(experiment_id)
    return {**row, "plan": json.loads(row["plan"]), "image": svc.settings.experiments.image,
            "approvals": svc.db.all("SELECT * FROM experiment_approvals WHERE experiment_id=?", (experiment_id,)),
            "results": [json.loads(r["record"]) for r in svc.db.all(
                "SELECT record FROM experiment_artifacts WHERE experiment_id=? ORDER BY id", (experiment_id,))]}


def approve(svc, experiment_id: str, approved_digest: str, operator: str) -> dict:
    row = get(svc, experiment_id)
    current = digest(ExperimentPlan(**row["plan"]), svc.settings.experiments.image)
    if approved_digest != row["digest"] or current != row["digest"]:
        raise ExperimentError("the digest does not match the plan as it stands; review it again")
    if not operator.strip():
        raise ExperimentError("an operator name is required")
    if row["status"] != "awaiting_approval":
        raise ExperimentError(f"experiment is {row['status']}")
    with svc.db.tx():
        svc.db.insert("experiment_approvals", {"experiment_id": experiment_id, "digest": approved_digest,
                                               "operator": operator.strip()[:80], "created_at": now()})
        svc.db.run("UPDATE experiment_plans SET status='approved',updated_at=? WHERE id=?", (now(), experiment_id))
        svc.db.insert("audit_log", {"ts": now(), "actor": operator[:80], "action": "experiment_approved",
                                    "detail": dumps({"id": experiment_id, "digest": approved_digest})})
    return get(svc, experiment_id)


def container_command(binary: str, name: str, image: str, plan: ExperimentPlan, code_dir: str, out_dir: str) -> list[str]:
    return [binary, "run", "--rm", "--pull", "never", "--name", name, "--network", "none", "--read-only",
            "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--user", "65534:65534",
            "--pids-limit", "128", "--memory", f"{plan.max_memory_mb}m", "--memory-swap", f"{plan.max_memory_mb}m",
            "--cpus", str(plan.max_cpus), "--tmpfs", "/tmp:rw,noexec,nosuid,size=64m",
            "-v", f"{code_dir}:/code:ro", "-v", f"{out_dir}:/out:rw", "-e", f"SEED={plan.seed}",
            image, "python", "-I", "/code/experiment.py"]


def start(svc, experiment_id: str) -> dict:
    row = get(svc, experiment_id)
    plan = ExperimentPlan(**row["plan"])
    if row["status"] != "approved" or not any(a["digest"] == digest(plan, svc.settings.experiments.image) for a in row["approvals"]):
        raise ExperimentError("only the exact approved plan can run")
    state = availability(svc)
    if not state["available"]:
        raise ExperimentError(state["reason"])
    if not svc.db.run("UPDATE experiment_plans SET status='running',updated_at=? WHERE id=? AND status='approved'",
                      (now(), experiment_id)):
        raise ExperimentError("already started")
    threading.Thread(target=_execute, args=(svc, experiment_id, plan), daemon=True).start()
    return get(svc, experiment_id)


def _execute(svc, experiment_id: str, plan: ExperimentPlan) -> None:
    cfg = svc.settings.experiments
    binary = shutil.which(cfg.runtime)
    record: dict = {"started_at": now(), "image": cfg.image, "seed": plan.seed,
                    "code_sha256": hashlib.sha256(plan.code.encode()).hexdigest()}
    status = "failed"
    with tempfile.TemporaryDirectory() as workspace:
        code_dir, out_dir = Path(workspace, "code"), Path(workspace, "out")
        code_dir.mkdir()
        out_dir.mkdir()
        out_dir.chmod(0o777)
        (code_dir / "experiment.py").write_text(plan.code, encoding="utf-8")
        command = container_command(binary, experiment_id, cfg.image, plan, str(code_dir), str(out_dir))
        record["command"] = " ".join(command[1:])
        try:
            done = subprocess.run(command, capture_output=True, timeout=plan.max_seconds + 30)
            record.update(exit_code=done.returncode, stdout=done.stdout[-20000:].decode("utf-8", "replace"),
                          stderr=done.stderr[-20000:].decode("utf-8", "replace"))
            status = "completed" if done.returncode == 0 else "failed"
        except subprocess.TimeoutExpired:
            subprocess.run([binary, "kill", experiment_id], capture_output=True, timeout=30)
            record["error"] = "time limit exceeded"
        except OSError as exc:
            record["error"] = str(exc)
        files = []
        for path in sorted(out_dir.rglob("*"))[:100]:
            if path.is_file() and not path.is_symlink() and path.stat().st_size <= 5_000_000:
                files.append({"name": path.relative_to(out_dir).as_posix(), "size": path.stat().st_size,
                              "sha256": svc.artifacts.put(path.read_bytes(), "application/octet-stream")})
        record["outputs"] = files
    record["finished_at"] = now()
    with svc.db.tx():
        current = svc.db.scalar("SELECT status FROM experiment_plans WHERE id=?", (experiment_id,))
        svc.db.insert("experiment_artifacts", {"experiment_id": experiment_id, "record": dumps(record), "created_at": now()})
        svc.db.run("UPDATE experiment_plans SET status=?,updated_at=? WHERE id=?",
                   ("cancelled" if current == "cancelling" else status, now(), experiment_id))


def cancel(svc, experiment_id: str) -> dict:
    row = get(svc, experiment_id)
    if row["status"] == "running":
        svc.db.run("UPDATE experiment_plans SET status='cancelling' WHERE id=?", (experiment_id,))
        binary = shutil.which(svc.settings.experiments.runtime)
        if binary:
            subprocess.run([binary, "kill", experiment_id], capture_output=True, timeout=30)
    elif row["status"] in ("awaiting_approval", "approved"):
        svc.db.run("UPDATE experiment_plans SET status='cancelled' WHERE id=?", (experiment_id,))
    return get(svc, experiment_id)
