"""Run from backend: python -m scripts.replay_practice snapshot.json [--output replay.json]."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from app.schemas import PracticeRequest
from app.services.execution import engine_version, signal_impact, simulate_execution
from app.services.execution_walkforward import run_execution_walk_forward
from app.services.practice import engine_fingerprint, inspect_snapshot, snapshot_digest


def replay_bundle(bundle: dict) -> dict:
    snapshot = bundle["snapshot"]
    if snapshot_digest(snapshot) != bundle["snapshot_hash"]:
        raise ValueError("快照 SHA-256 不匹配")
    request = PracticeRequest(**snapshot["request"])
    if snapshot["engine_version"] != engine_version(request):
        raise ValueError("执行引擎版本不匹配，请检出对应 Git 版本后复现")
    if snapshot["engine_fingerprint"] != engine_fingerprint():
        raise ValueError("执行源码指纹不匹配，请检出生成快照时的 Git 版本")
    quality = inspect_snapshot(snapshot, request)
    if not quality["passed"]:
        return {"status": "blocked", "data_quality": quality}
    execution = simulate_execution(snapshot, request, explain_signals=True)
    return {"status": "completed", "execution": execution,
            "signal_impact": signal_impact(execution["signal_audit"]),
            "without_ai": simulate_execution(snapshot, request, use_sentiment=False)["metrics"],
            "double_cost": simulate_execution(snapshot, request, cost_multiplier=2)["metrics"],
            "walk_forward": run_execution_walk_forward(snapshot, request)
            if request.walk_forward else None}


def main():
    parser = argparse.ArgumentParser(description="离线复现执行研究；不调用网络或模型")
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = replay_bundle(json.loads(args.snapshot.read_text(encoding="utf-8")))
    if args.output:
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"status": result["status"],
                      "metrics": result.get("execution", {}).get("metrics"),
                      "problems": result.get("data_quality", {}).get("problems", [])},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
