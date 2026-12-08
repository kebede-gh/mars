#!/usr/bin/env python3
"""Execute the fixed MARS quality schedule from the public benchmark packets."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import csv
from decimal import Decimal
import gzip
import json
from pathlib import Path
from statistics import fmean
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from mars.app.schemas.evaluation_models import AnalyticalPacket
from mars.app.schemas.service_composition import CompositionEvaluatorCase
from mars.app.schemas.study import StudyConfig
from mars.app.tools.execution import run_one
from mars.app.tools.inputs import EvaluationCase, connected_groups
from mars.app.tools.integrity import sha256
from mars.app.tools.metrics import observation_metric
from mars.app.tools.schedule import schedule
from mars.app.tools.service_composition_registry import SemanticPlanCompiler

PACKETS = {
    "analytical_primary.jsonl.gz": ("analytical", False, 300),
    "analytical_degradation.jsonl.gz": ("analytical", True, 100),
    "composition_primary.jsonl.gz": ("composition", False, 180),
    "composition_degradation.jsonl.gz": ("composition", True, 60),
}
COMPARISON_METRICS = (
    "analyst_utility", "explanation_completeness", "structured_decision_correct", "citation_precision",
    "citation_recall", "evidence_claim_f1", "required_claim_support", "unsupported_accepted_claim_rate",
    "contradictory_accepted_claims", "strict_success", "plan_valid", "executed_roles", "unsafe_rejection",
    "reference_binding_f1", "reference_edge_f1",
)


def load_packets(directory: Path):
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    if manifest["schema"] != "mars-public-replay-v1" or set(manifest["files"]) != set(PACKETS):
        raise ValueError("Unexpected public benchmark inventory")
    primary, degradation = [], []
    seen = set()
    for name, (suite, robust, count) in PACKETS.items():
        path = directory / name
        entry = manifest["files"][name]
        if sha256(path) != entry["sha256"]:
            raise ValueError(f"Packet archive checksum mismatch: {name}")
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            rows = [json.loads(line) for line in stream]
        if len(rows) != count or len(rows) != entry["cases"] or Counter(r["split"] for r in rows) != entry["splits"]:
            raise ValueError(f"Unexpected packet counts: {name}")
        model = AnalyticalPacket if suite == "analytical" else CompositionEvaluatorCase
        for row in rows:
            identity = suite, row["case_id"]
            if row["suite"] != suite or row["robustness"] is not robust or identity in seen:
                raise ValueError(f"Invalid or duplicate benchmark packet: {identity}")
            seen.add(identity)
            packet = model.model_validate(row["packet"])
            packet_id = packet.query_id if suite == "analytical" else packet.case_id
            if packet_id != row["case_id"]:
                raise ValueError(f"Packet identity mismatch: {identity}")
            case = EvaluationCase(suite, row["case_id"], row["split"], row["group_id"], row["family"],
                                  packet, row["expected"], tuple(row["leakage_keys"]), packet.evidence_packet_hash,
                                  {"protocol": row["protocol"], "shift_stratum": row["temporal_stratum"]}, robust)
            (degradation if robust else primary).append(case)
    return primary, degradation


def run(items, config, groups):
    results = []
    for item in items:
        case = item.case
        composition = case.suite == "composition"
        record = {
            "result": run_one(config, item),
            "slot_candidates": SemanticPlanCompiler.slot_candidates(case.packet) if composition else {},
        }
        results.append({
            "suite": item.suite, "case_id": item.case_id, "parent_case_id": case.case_id,
            "group_id": groups[case.suite].get(case.case_id, case.group_id),
            "split": case.split, "family": case.family, "mode": item.mode,
            "diagnostic_fault": item.diagnostic, "diagnostic_robustness": case.robustness,
            "fault": item.fault, "repetition": item.repetition,
            **observation_metric(record, case.expected, composition=composition, reference_packet=case.packet),
        })
    return results


def summarize(rows):
    grouped = defaultdict(list)
    for row in rows:
        if row["split"] == "test" and not row["diagnostic_fault"] and not row["diagnostic_robustness"]:
            if row["mode"] in {"mars", "direct", "eager", "bm25", "oracle"}:
                grouped[row["suite"], row["mode"]].append(row)
    return {
        suite: {mode: {"cases": len(group), "strict_successes": sum(int(row["strict_success"]) for row in group),
                       "mean_required_support": fmean(row["required_claim_support"] for row in group)}
                for (actual_suite, mode), group in sorted(grouped.items()) if actual_suite == suite}
        for suite in sorted({key[0] for key in grouped})
    }


def compare_recorded(rows):
    dimensions = ("suite", "split", "family", "mode", "diagnostic_fault", "diagnostic_robustness", "fault")

    def distribution(records):
        def cell(value):
            if value in (None, "", "NaN", "nan"):
                return None
            return round(Decimal(str(value)), 10)

        return Counter(
            tuple(str(row[key]) if row[key] is not None else "" for key in dimensions)
            + tuple(cell(row.get(key)) for key in COMPARISON_METRICS)
            for row in records
        )

    with gzip.open(ROOT / "results/study_metrics.csv.gz", "rt", encoding="utf-8", newline="") as stream:
        archived = distribution(csv.DictReader(stream))
    if distribution(rows) != archived:
        raise RuntimeError("Replay quality distributions differ from the recorded evaluation")
    return len(COMPARISON_METRICS)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("all", "analytical", "composition"), default="all")
    parser.add_argument("--split", choices=("all", "dev", "validation", "test"), default="all")
    parser.add_argument("--plan-only", action="store_true")
    parser.add_argument("--compare-recorded", action="store_true", help="Check non-timing metrics against the recorded evaluation")
    parser.add_argument("--output", type=Path, help="Optional CSV for the observation metrics from this run")
    args = parser.parse_args()
    if args.compare_recorded and (args.plan_only or args.suite != "all" or args.split != "all"):
        parser.error("--compare-recorded requires execution of the complete schedule")
    config = StudyConfig()
    # run_one loads relative protocol paths. Run from the repository as documented.
    primary, degradation = load_packets(ROOT / "benchmarks")
    items = [item for item in schedule(config, "full", primary, degradation)
             if args.suite in {"all", item.case.suite} and args.split in {"all", item.case.split}]
    counts = dict(sorted(Counter(item.suite for item in items).items()))
    output = {"scheduled": len(items), "by_suite": counts}
    if not args.plan_only:
        groups = {suite: connected_groups([case for case in primary if case.suite == suite])
                  for suite in ("analytical", "composition")}
        rows = run(items, config, groups)
        output["primary_test"] = summarize(rows)
        if args.compare_recorded:
            output["matched_non_timing_metric_distributions"] = compare_recorded(rows)
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            columns = list(dict.fromkeys(key for row in rows for key in row))
            with args.output.open("x", encoding="utf-8", newline="") as target:
                writer = csv.DictWriter(target, fieldnames=columns)
                writer.writeheader()
                writer.writerows(rows)
    print(json.dumps(output, sort_keys=True, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
