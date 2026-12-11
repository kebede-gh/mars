#!/usr/bin/env python3
"""Verify the public files and recalculate headline statistics from released tables."""
from __future__ import annotations

import argparse
from collections import Counter
import csv
import gzip
import hashlib
import json
from pathlib import Path
from statistics import fmean, median

ROOT = Path(__file__).resolve().parents[1]


def verify(root: Path):
    seen = set()
    for line in (root / "SHA256SUMS").read_text(encoding="utf-8").splitlines():
        expected, name = line.split("  ", maxsplit=1)
        target = (root / name).resolve()
        if root not in target.parents or target in seen:
            raise ValueError(f"Invalid inventory entry: {name}")
        seen.add(target)
        digest = hashlib.sha256()
        with target.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != expected:
            raise ValueError(f"Checksum mismatch: {name}")
    if not seen:
        raise ValueError("Empty release inventory")
    return len(seen)


def report(results: Path):
    with gzip.open(results / "study_metrics.csv.gz", "rt", encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    keys = {(row["suite"], row["case_id"], row["mode"]) for row in rows}
    if len(rows) != 2870 or len(keys) != len(rows):
        raise ValueError("The released quality schedule is incomplete or contains duplicate observations")
    test = [row for row in rows if row["split"] == "test" and row["diagnostic_fault"] == "False"
            and row["diagnostic_robustness"] == "False"]
    suites = {"analytical": ("direct", "eager", "mars"), "composition": ("bm25", "mars", "oracle")}
    summary = {}
    for suite, modes in suites.items():
        entries = [row for row in test if row["suite"] == suite]
        summary[suite] = {}
        for mode in modes:
            group = [row for row in entries if row["mode"] == mode]
            summary[suite][mode] = {
                "cases": len(group),
                "strict_successes": sum(int(float(row["strict_success"])) for row in group),
                "mean_required_support": fmean(float(row["required_claim_support"]) for row in group),
                "macro_exact_citation_f1": fmean(float(row["evidence_f1"]) for row in group),
            }
    analytical = [row for row in test if row["suite"] == "analytical" and row["mode"] == "mars"]
    work = Counter(int(row["executed_roles"]) for row in analytical)
    measurements = json.loads((results / "verifier_measurements.json").read_text(encoding="utf-8"))
    clean = [row for row in measurements if row["variant"] == "clean"]
    overhead = median(row["full"]["request_ns"] - row["schema_only"]["request_ns"] for row in clean) / 1_000_000
    reader = json.loads((results / "reader_audit_measurements.json").read_text(encoding="utf-8"))
    delivery = [row for row in reader["trials"] if row["variant"] in {
        "stale_response", "extra_scope", "partial_response", "report_binding"}]
    handoff = json.loads((results / "audit_comparisons.json").read_text(encoding="utf-8"))["handoff"]
    handoff_faults = handoff["fault_results"]["all_faults"]
    return {"scheduled_quality_observations": len(rows), "primary_test": summary,
            "analytical_mars_roles_per_request": dict(sorted(work.items())),
            "analytical_role_executions_avoided_vs_eager": sum((6 - roles) * count for roles, count in work.items()),
            "median_paired_clean_request_verification_overhead_ms": overhead,
            "delivery_fault_audit": {mode: {
                "trials": len(delivery),
                "initial_joint_correct": sum(row["results"][mode]["initial_joint_correct"] for row in delivery),
                "replays": sum(row["results"][mode]["replays"] for row in delivery),
            } for mode in ("mars", "direct", "direct_logged")},
            "handoff_fault_audit": {
                "source_requests": handoff["cohort"]["parents"],
                "source_groups": handoff["cohort"]["groups"],
                "conditions": {mode: {key: row[key] for key in (
                    "trials", "exact_before_replay", "recovery_reads")}
                    for mode, row in handoff_faults.items()},
            }}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()
    result = {"verified_files": verify(ROOT)}
    if not args.verify_only:
        result.update(report(ROOT / "results"))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
