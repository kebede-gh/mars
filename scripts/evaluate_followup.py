#!/usr/bin/env python3
"""Run the isolated MARS service-recovery and runtime follow-up."""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from followup_evaluation import study


def require(root, relative, registration, *, conformance=False):
    result = study.read(root/relative)
    if (not result["valid"] or result["protocol_hash"] != registration["protocol_hash"]
            or (conformance and not result["conformance_passed"])):
        raise RuntimeError(f"review {relative} before proceeding")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("prepare", "pilot", "smoke", "recovery", "report", "_pilot-batch"))
    parser.add_argument("--output", default="storage/followup_evaluation")
    parser.add_argument("--completed-release", default="artifacts/study_release")
    parser.add_argument("--study-config", default="configs/study.json")
    parser.add_argument("--method")
    parser.add_argument("--policy")
    parser.add_argument("--workers", type=int, default=0)
    parser.add_argument("--repetition", type=int, default=0)
    args = parser.parse_args()
    root = study.output_root(args.output)
    if args.phase == "_pilot-batch":
        protocol, lookup = study.context(args)
        reg = study.registration(root, protocol, args.phase)
        study.run_timing_worker(root, reg, lookup, args)
        return 0
    with study.lock(root):
        protocol, lookup = study.context(args)
        reg = study.registration(root, protocol, args.phase)
        if args.phase == "prepare":
            result = {"valid": True, "protocol_hash": reg["protocol_hash"],
                      "pilot_cases": len(protocol["pilot_cases"]), "smoke_cases": len(protocol["smoke_cases"]),
                      "evaluation_cases": len(protocol["evaluation_cases"]),
                      "evaluation_groups": len({row["source_group"] for row in protocol["evaluation_cases"]}),
                      "recovery_observations": len(protocol["evaluation_cases"])*len(protocol["methods"])*len(protocol["scenarios"]),
                      "cases_by_family": dict(Counter(row["family"] for row in protocol["evaluation_cases"])),
                      "completed_release": protocol["completed_release"], "scope": protocol["scope"]}
        elif args.phase == "pilot":
            result = study.run_pilot(root, reg, args)
        elif args.phase == "smoke":
            result = study.run_recovery(root, reg, lookup, smoke=True)
        elif args.phase == "recovery":
            require(root, "pilot/summary.json", reg)
            require(root, "smoke/summary.json", reg, conformance=True)
            result = study.run_recovery(root, reg, lookup, smoke=False)
        else:
            require(root, "recovery/summary.json", reg)
            result = study.analyze(root, reg, lookup)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 1 if args.phase == "smoke" and not result["conformance_passed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
