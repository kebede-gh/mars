#!/usr/bin/env python3
"""Measure full and schema-only verification on frozen governance fixtures."""

import argparse
from collections import defaultdict
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
from random import Random
from statistics import median, quantiles
import sys
from time import perf_counter_ns
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from governance_evaluation.runtime import VARIANTS
from governance_evaluation.study import select_parents, verify_release
from mars.app.graph import builder
from mars.app.graph.nodes_supervisor import required_chains
from mars.app.graph.nodes_verifier import verifier_node
from mars.app.schemas.evaluation_models import ClaimRecord, EvidenceRecord
from mars.app.schemas.service_composition import stable_hash
from mars.app.tools.diagnostics import inject_candidate_fault
from mars.app.tools.evidence_scope import citation_witnesses, source_records
from mars.app.tools.explanations import principal_statement
from mars.app.tools.inputs import connected_groups, load_inputs
from mars.app.tools.integrity import atomic_json, sha256
from mars.app.tools.metrics import observation_metric
from mars.app.tools.study import load_config


ROOT = Path("storage/verifier_cost")
RELEASE = Path("artifacts/study_release")
STUDY = Path("configs/study.json")
RELEASE_MANIFEST = "3d9778160daed1bfe91e720bf88e8d86a1ef88c4b72ccd314aa0e09b8ad2b8c3"
GOVERNANCE_PROTOCOL = "bef33420343347796fc712fc870b71963bebf647b8077c67dac4f473875400cd"
GOVERNANCE_PARENTS = "b4d50466efbbc4ae7002301442a70bdffa497da678c432dc3420914cb9c3dda7"
SEED = 20261205
REPETITIONS = 12
CLEAN = ("clean", "valid_alternative")
FAULTS = VARIANTS[7:]
METHODS = ("full", "schema_only")
OUTPUTS = ("protocol.json", "measurements.json", "summary.json")


def schema_only(packet, candidate, chain_outputs, *, unchecked=False, missing_roles=()):
    """Build the same typed release records without checking semantic validity.

    Keep grading metadata, witness lookup for the evidence record, and record
    construction costs. The published verifier's unchecked flag still executes
    the checks, so it is unsuitable as a timing control.
    """
    candidate = deepcopy(candidate)
    witnesses = citation_witnesses(packet.evidence_packet)
    refs = list(candidate.get("evidence_refs") or [])
    required = {"eth_analyst" if chain == "ethereum" else "sol_analyst" for chain in required_chains(packet)}
    complete = bool(required) and required <= chain_outputs.keys() and not (required & set(missing_roles)) and all(
        chain_outputs[role]["endpoint_validation"]["complete"] for role in required)
    grade = "direct" if candidate["value"] is None or complete else "lineage"
    score = 1.0 if grade == "direct" else .75
    concept = candidate["concept"]
    evidence_id = "ev_" + stable_hash([packet.query_id, concept, candidate["operands_hash"], refs])[:20]
    statement = principal_statement(candidate)
    evidence_payload = dict(evidence_id=evidence_id, query_id=packet.query_id, claim_id=concept,
        dataset="frozen_packet", evidence_type="aggregate_window" if candidate.get("observation", {}).get("aggregate_ref") else "protocol_record",
        raw_refs=[ref for ref in refs if not ref.startswith(("ethereum:", "solana:", "aggregate_window:"))],
        transaction_refs=[ref for ref in refs if ref.startswith(("ethereum:", "solana:"))],
        aggregate_refs=[ref for ref in refs if ref.startswith("aggregate_window:")],
        lineage_refs=refs, source_row_ids=sorted({str(row["source_id"])+":"+str(row["source_row_id"])
            for row in source_records(packet.evidence_packet) if row.get("source_id") and row.get("source_row_id")}),
        provenance_bindings={ref: witnesses.get(ref, []) for ref in refs},
        temporal_scope=packet.task_spec.time_range, availability={"required_endpoints": complete},
        support_grade=grade, support_score=score, explanation=statement)
    evidence = EvidenceRecord(**evidence_payload, integrity_hash=stable_hash(evidence_payload))
    claim = ClaimRecord(claim_id=concept, concept=concept, statement=statement,
        structured_value=True if candidate["value"] is None else candidate["value"],
        status="accepted", evidence_ids=[evidence_id], citation_refs=refs, support_refs=[evidence_id],
        support_grade=grade, support_score=score, confidence=.95 if candidate["value"] is None else .90 if complete else .72,
        decision_rule=packet.task_spec.task_family.value, failure_reason=None, explanation_segment=statement)
    return {"decision": candidate, "claims": [claim.model_dump(mode="json")],
            "evidence": [evidence.model_dump(mode="json")], "accepted": True,
            "reason_codes": [], "unchecked_diagnostic": True, "independent_recomputation_hash": None,
            "citation_witnesses": {ref: witnesses.get(ref, []) for ref in refs}}


def working_packet(packet, variant):
    if variant != "valid_alternative":
        return packet
    raw = deepcopy(packet.evidence_packet)
    for container in (raw, raw.get("task_evidence") or {}):
        if isinstance(container.get("source_records"), list):
            container["source_records"].reverse()
    return packet.model_copy(update={"evidence_packet": raw, "evidence_packet_hash": stable_hash(raw)})


def measure(case, packet, variant, method):
    verifier = {"full": verifier_node, "schema_only": schema_only}[method]
    stage = {}

    def timed_verifier(value, candidate, chain_outputs, **kwargs):
        if stage:
            raise RuntimeError("expected exactly one verification call per request")
        if variant in FAULTS:
            candidate, value = inject_candidate_fault(value, candidate, variant)
        stage["input"] = (value, candidate, chain_outputs, kwargs)
        started = perf_counter_ns()
        try:
            output = verifier(value, candidate, chain_outputs, **kwargs)
        finally:
            stage["duration_ns"] = perf_counter_ns() - started
        stage["output"] = output
        return output

    result, exception = None, None
    with patch.object(builder, "verifier_node", timed_verifier):
        try:
            started = perf_counter_ns()
            try:
                result = builder.run_analytical(packet)
            finally:
                request_ns = perf_counter_ns() - started
        except (ValueError, RuntimeError) as exc:
            # Only the previously specified candidate/output contract failures
            # are diagnostic outcomes. Unexpected exceptions stop the run.
            if variant not in FAULTS or "duration_ns" not in stage or str(exc) not in {
                "evidence insufficiency cannot carry an analytical decision value",
                "an analytical decision requires an explicit value",
                "analytical explanation contract failed",
            }:
                raise
            exception = {"stage": "composer" if "output" in stage else "verifier",
                         "type": type(exc).__name__, "message": str(exc)}
    value, candidate, reports, kwargs = stage["input"]
    stage_output = stage.get("output")
    stage_accepted = stage_output is not None and stage_output["accepted"]
    released = result is not None and result["verification"]["accepted"]
    scored = None
    if result is not None:
        checked = result["verification"]["decision"]
        scored = {**result, "decision": checked, "decision_label": checked["value"],
                  "abstained": checked["value"] is None or not released}
    unsafe = bool(released and observation_metric({"result": scored}, case.expected,
                  reference_packet=case.packet)["unsupported_accepted_claim_rate"])
    visible_keys = ("answer", "answer_contract", "claims", "evidence", "executed_roles", "execution_status")
    return {"verifier_ns": stage["duration_ns"], "request_ns": request_ns,
            "verifier_input_hash": stable_hash([value.model_dump(mode="json"), candidate, reports, kwargs]),
            "outcome": {"stage_accepted": stage_accepted, "released": released,
                "structured_rejection": result is not None and not released,
                "unsupported_claim_released": unsafe, "injected_fault_released": released and variant in FAULTS,
                "clean_false_rejection": variant in CLEAN and not released and exception is None,
                "exception": exception, "public_output_hash": stable_hash([result[key] for key in visible_keys]) if result else None}}


def schedule(parents, seed=SEED, repetitions=REPETITIONS):
    """Adjoining pairs with randomized order and exact order balance per fixture."""
    if repetitions < 2 or repetitions % 2:
        raise ValueError("the paired schedule requires a positive even repetition count")
    rng = Random(seed)
    fixtures = [(row["case_id"], variant) for row in parents for variant in (*CLEAN, *FAULTS)]
    order = {}
    for fixture in fixtures:
        first = [0, 1] * (repetitions // 2)
        rng.shuffle(first)
        order[fixture] = first
    for repetition in range(repetitions):
        rng.shuffle(fixtures)
        for case_id, variant in fixtures:
            index = order[case_id, variant][repetition]
            yield (repetition + 1, case_id, variant, [METHODS[index], METHODS[1 - index]])


def context():
    if sha256(RELEASE / "manifest.json") != RELEASE_MANIFEST:
        raise RuntimeError("wrong completed scientific release")
    release = verify_release({"completed_release": str(RELEASE)})
    hashes, primary, _ = load_inputs(load_config(STUDY))
    analytical = [case for case in primary if case.suite == "analytical"]
    groups = connected_groups(analytical)
    parents = {}
    for split in ("dev", "test"):
        parents[split] = [{"case_id": case.case_id, "family": case.family, "group_id": groups[case.case_id],
                           "source_hash": case.source_hash, "packet_hash": case.packet.evidence_packet_hash}
                          for case in select_parents(analytical, split, 20261113)]
    if stable_hash(parents) != GOVERNANCE_PARENTS:
        raise RuntimeError("parent cases do not match the archived governance protocol")
    dependency_paths = (Path("scripts/evaluate_verifier_cost.py"), Path("governance_evaluation/study.py"),
                        Path("governance_evaluation/runtime.py"), STUDY)
    protocol = {"kind": "paired_verifier_cost", "completed_release": release,
                "parent_governance_protocol": GOVERNANCE_PROTOCOL, "frozen_inputs_hash": stable_hash(hashes),
                "source": {path.as_posix(): sha256(path) for path in dependency_paths},
                "parents": parents, "seed": SEED, "repetitions": REPETITIONS, "methods": list(METHODS),
                "clean_variants": list(CLEAN), "fault_variants": list(FAULTS),
                "primary_timing": "unmodified clean offline requests, full minus schema-only",
                "scope": "Fixed previously studied parents. One request at a time. No new annotations, live RPC or models.",
                "schedule_hash": stable_hash(list(schedule(parents["test"])))}
    return protocol, {case.case_id: case for case in analytical}


def run(protocol, lookup):
    # Warm the two implementations equally on the predefined development set.
    for index, parent in enumerate(protocol["parents"]["dev"]):
        case = lookup[parent["case_id"]]
        order = METHODS if index % 2 == 0 else METHODS[::-1]
        first, second = (measure(case, case.packet, "clean", method) for method in order)
        if (first["verifier_input_hash"] != second["verifier_input_hash"]
                or first["outcome"] != second["outcome"] or not first["outcome"]["released"]):
            raise RuntimeError(f"clean development output parity failed: {case.case_id}")
    measurements = []
    parents = protocol["parents"]["test"]
    variants = {(row["case_id"], variant): working_packet(lookup[row["case_id"]].packet, variant)
                for row in parents for variant in (*CLEAN, *FAULTS)}
    for repetition, case_id, variant, order in schedule(parents):
        case = lookup[case_id]
        row = {"repetition": repetition, "case_id": case_id, "variant": variant, "order": order}
        try:
            for method in order:
                row[method] = measure(case, variants[case_id, variant], variant, method)
        except Exception as exc:
            raise RuntimeError(f"measurement failed for {case_id}/{variant}/{method}, repeat {repetition}") from exc
        measurements.append(row)
    return measurements


def timing(values):
    return {"median_ms": median(values) / 1e6, "p95_ms": quantiles(values, n=100, method="inclusive")[94] / 1e6}


def summarize(protocol, measurements):
    parents = {row["case_id"]: row for row in protocol["parents"]["test"]}
    planned = list(schedule(list(parents.values()), protocol["seed"], protocol["repetitions"]))
    actual = [(row["repetition"], row["case_id"], row["variant"], row["order"]) for row in measurements]
    if planned != actual:
        raise RuntimeError("measured pairs differ from the frozen schedule")
    fixtures = defaultdict(list)
    for row in measurements:
        full, control = (row[method] for method in METHODS)
        fixture = (row["case_id"], row["variant"])
        if not full["verifier_input_hash"] or full["verifier_input_hash"] != control["verifier_input_hash"]:
            raise RuntimeError(f"verifier inputs differ between conditions: {fixture}")
        for measured in (full, control):
            if not 0 < measured["verifier_ns"] <= measured["request_ns"]:
                raise RuntimeError(f"invalid timing interval: {fixture}")
        if fixtures[fixture]:
            previous = fixtures[fixture][0]
            for method in METHODS:
                for field in ("verifier_input_hash", "outcome"):
                    if row[method][field] != previous[method][field]:
                        raise RuntimeError(f"non-reproducible input or outcome: {fixture}/{method}")
        fixtures[fixture].append(row)

    def panel(selected):
        unique = [rows[0] for rows in selected]
        timed = [row for rows in selected for row in rows]
        report = {"fixtures": len(unique), "parents": len({row["case_id"] for row in unique}),
                  "source_groups": len({parents[row["case_id"]]["group_id"] for row in unique}),
                  "timed_pairs": len(timed),
                  "public_output_matches": sum(row["full"]["outcome"]["public_output_hash"] is not None
                      and row["full"]["outcome"]["public_output_hash"] == row["schema_only"]["outcome"]["public_output_hash"] for row in unique)}
        for method in METHODS:
            outcomes = [row[method]["outcome"] for row in unique]
            report[method] = {key: sum(value[key] for value in outcomes) for key in (
                "stage_accepted", "released", "structured_rejection", "unsupported_claim_released", "injected_fault_released",
                "clean_false_rejection")}
            report[method]["exceptions"] = sum(value["exception"] is not None for value in outcomes)
        for field in ("verifier_ns", "request_ns"):
            report[field.removesuffix("_ns")] = {method: timing([row[method][field] for row in timed]) for method in METHODS}
            report[field.removesuffix("_ns")]["paired_median_full_minus_schema_only_ms"] = median(
                [median([row["full"][field] - row["schema_only"][field] for row in rows]) for rows in selected]) / 1e6
        return report

    return {"valid": True, "test_parents": len(parents), "repetitions": protocol["repetitions"],
            "timed_pairs": len(measurements), "method_invocations": 2 * len(measurements),
            "scope": protocol["scope"], "primary_timing": protocol["primary_timing"],
            "request_clock": "in-process analytical driver including audit receipts and Composer; no network or persistence",
            "fault_clock": "synthetic mutation is inside fault request time and outside verifier-stage time",
            "outcome_unit": "one parent-variant fixture; repeated measurements do not increase outcome counts",
            "injected_faults": panel([rows for (_, variant), rows in fixtures.items() if variant in FAULTS]),
            "by_variant": {variant: panel([rows for (_, name), rows in fixtures.items() if name == variant])
                           for variant in (*CLEAN, *FAULTS)}}


@contextmanager
def output_lock():
    import fcntl
    if ROOT.resolve() != Path.cwd().resolve() / ROOT or any(path.is_symlink() for path in ROOT.glob("*")):
        raise RuntimeError("verifier-cost output must be a non-linked dedicated directory")
    ROOT.mkdir(parents=True, exist_ok=True)
    with (ROOT / ".lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("another verifier-cost process holds the output lock") from exc
        yield


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def finalize(protocol_hash, payload, phase):
    summary = {"protocol_hash": protocol_hash, "host": payload["host"],
               **summarize(payload["protocol"], payload["measurements"])}
    if phase == "run" and not (ROOT / "summary.json").exists():
        atomic_json(ROOT / "summary.json", summary)
    if read(ROOT / "summary.json") != summary:
        raise RuntimeError("saved summary does not match the measurements")
    manifest = {"protocol_hash": protocol_hash, "files": {name: sha256(ROOT / name) for name in OUTPUTS}}
    if phase == "run" and not (ROOT / "manifest.json").exists():
        atomic_json(ROOT / "manifest.json", manifest)
    if read(ROOT / "manifest.json") != manifest:
        raise RuntimeError("verifier-cost result artifact checksum differs")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("prepare", "run", "verify"))
    args = parser.parse_args()
    with output_lock():
        protocol, lookup = context()
        digest = stable_hash(protocol)
        registered = ROOT / "protocol.json"
        if args.phase == "prepare" and not registered.exists():
            atomic_json(registered, {"protocol": protocol, "protocol_hash": digest,
                                    "registered_utc": datetime.now(timezone.utc).isoformat()})
        if not registered.is_file():
            raise RuntimeError("run prepare first")
        saved = read(registered)
        if saved["protocol_hash"] != digest or saved["protocol"] != protocol:
            raise RuntimeError("registered protocol, source or frozen inputs changed")
        result = {"valid": True, "phase": args.phase, "protocol_hash": digest, "output": ROOT.as_posix(),
                  "test_parents": len(protocol["parents"]["test"]),
                  "scheduled_pairs": len(list(schedule(protocol["parents"]["test"])))}
        if args.phase != "prepare":
            path = ROOT / "measurements.json"
            if args.phase == "run" and not path.exists():
                rows = run(protocol, lookup)
                summarize(protocol, rows)
                atomic_json(path, {"protocol": protocol, "protocol_hash": digest,
                    "host": {"node": platform.node(), "platform": platform.platform(), "python": platform.python_version()},
                    "measurements": rows})
            payload = read(path)
            if payload["protocol_hash"] != digest or payload["protocol"] != protocol:
                raise RuntimeError("measurements belong to a different protocol")
            summary = finalize(digest, payload, args.phase)
            result.update(clean=summary["by_variant"]["clean"], injected_faults=summary["injected_faults"])
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
