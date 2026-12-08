"""Registration, checked output, and paired analysis for the follow-up."""
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from itertools import product
import json
from pathlib import Path
import platform
import subprocess
import sys
from tempfile import TemporaryDirectory

import pandas as pd

from followup_evaluation import pilot, recovery
from governance_evaluation.study import verify_release
from mars.app.graph.builder import run_analytical
from mars.app.schemas.service_composition import stable_hash
from mars.app.tools.inputs import connected_groups, load_inputs
from mars.app.tools.integrity import atomic_json, sha256
from mars.app.tools.statistics import _holm, joint_source_group_effect
from mars.app.tools.study import load_config


SEED = 20261127
RELEASE_MANIFEST = "3d9778160daed1bfe91e720bf88e8d86a1ef88c4b72ccd314aa0e09b8ad2b8c3"
SPLITS = ("dev", "test")


def output_root(path):
    relative = Path(path)
    allowed = Path("storage/followup_evaluation")
    if (relative.is_absolute() or relative.parts[:len(allowed.parts)] != allowed.parts or ".." in relative.parts
            or relative.resolve() != Path.cwd().resolve()/relative):
        raise RuntimeError("output must use a non-linked path under storage/followup_evaluation")
    relative.mkdir(parents=True, exist_ok=True)
    return relative


@contextmanager
def lock(root):
    import fcntl
    with (root/".lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError("follow-up output directory is already in use") from error
        yield


def save(path, value):
    atomic_json(path, {"record": value, "sha256": stable_hash(value)})


def read(path):
    payload = json.loads(path.read_text(encoding="utf-8"))
    if stable_hash(payload["record"]) != payload["sha256"]:
        raise RuntimeError(f"record changed: {path}")
    return payload["record"]


def context(args):
    release = verify_release({"completed_release": args.completed_release})
    if release["manifest_sha256"] != RELEASE_MANIFEST:
        raise RuntimeError("completed release is not the study cited in the manuscript")
    hashes, cases, _ = load_inputs(load_config(args.study_config))
    analytical = [case for case in cases if case.suite == "analytical"]
    groups = connected_groups(analytical)
    lookup = {case.case_id: case for case in analytical}
    order = lambda case: (case.family, stable_hash([SEED, case.case_id]))
    dev = sorted((case for case in analytical if case.split == "dev"), key=order)
    eligible = {split: [case for case in sorted(analytical, key=order)
                        if case.split == split and recovery.eligible(case.packet)] for split in SPLITS}
    smoke = {}
    for case in eligible["dev"]:
        smoke.setdefault(case.family, case)
    if not smoke or not eligible["test"]:
        raise RuntimeError("approved profile requires eligible development and test requests")
    dev_groups = {groups[case.case_id] for case in dev}
    test_groups = {groups[case.case_id] for case in eligible["test"]}
    if dev_groups & test_groups:
        raise RuntimeError("development and evaluation groups overlap")
    paths = sorted([*Path("followup_evaluation").glob("*.py"), Path("scripts/evaluate_followup.py"),
                    Path("governance_evaluation/study.py"), Path(args.study_config)])
    protocol = {"seed": SEED, "completed_release": release, "input_hash": stable_hash(hashes),
                "source": {path.as_posix(): sha256(path) for path in paths},
                "pilot_cases": [case.case_id for case in dev],
                "smoke_cases": [case.case_id for case in smoke.values()],
                "evaluation_cases": [{"case_id": case.case_id, "family": case.family, "source_group": groups[case.case_id]}
                                     for case in eligible["test"]],
                "pilot_treatments": [list(row) for row in pilot.TREATMENTS], "pilot_repetitions": pilot.REPETITIONS,
                "methods": list(recovery.METHODS), "scenarios": {key: list(value) for key, value in recovery.SCENARIOS.items()},
                "max_attempts": recovery.MAX_ATTEMPTS,
                "primary_control": "direct_stage", "primary_metrics": ["valid_completion", "unsafe_release"],
                "scope": "New frozen-replay diagnostics over previously studied analytical cases; no new corpus or labels",
                "pilot_scope": "Archived analytical driver, development only; scheduling changes do not enter the recovery comparison"}
    return protocol, lookup


def registration(root, protocol, phase):
    target = root/"protocol.json"
    if target.exists():
        record = read(target)
        if record["protocol"] != protocol:
            raise RuntimeError("registered inputs, source, or schedule changed; use a separate output directory")
        return record
    if phase != "prepare":
        raise RuntimeError("run prepare before this phase")
    record = {"protocol": protocol, "protocol_hash": stable_hash(protocol), "registered_utc": datetime.now(timezone.utc).isoformat()}
    save(target, record)
    return record


def pilot_path(root, method, policy, workers, repetition):
    return root/"pilot"/f"{method}_{policy}_{workers}_{repetition}.json"


def run_timing_worker(root, reg, lookup, args):
    method, policy, workers, repetition = args.method, args.policy, args.workers, args.repetition
    if (method, policy) not in pilot.TREATMENTS or workers not in pilot.supported_workers() or not 1 <= repetition <= pilot.REPETITIONS:
        raise RuntimeError("timing worker outside the registered schedule")
    path = pilot_path(root, method, policy, workers, repetition)
    if path.exists():
        raise RuntimeError("timing worker refuses to overwrite a batch")
    ids = sorted(reg["protocol"]["pilot_cases"], key=lambda key: stable_hash([SEED, repetition, key]))
    result = pilot.measure_batch([lookup[key] for key in ids], method, policy, workers)
    save(path, {**result, "protocol_hash": reg["protocol_hash"], "method": method, "policy": policy,
                "workers": workers, "repetition": repetition})


def run_pilot(root, reg, args):
    directory = root/"pilot"
    directory.mkdir(exist_ok=True)
    manifest = directory/"schedule.json"
    workers = pilot.supported_workers()
    measurement = {"workers": workers, "protocol_hash": reg["protocol_hash"], "host_id": stable_hash(platform.node()),
                   "platform": platform.platform(), "python": sys.version}
    if manifest.exists():
        if read(manifest) != measurement:
            raise RuntimeError("pilot environment changed; use a separate output directory")
    else:
        save(manifest, measurement)
    batches = []
    for count, repetition in product(workers, range(1, pilot.REPETITIONS+1)):
        treatments = sorted(pilot.TREATMENTS, key=lambda key: stable_hash([SEED, count, repetition, *key]))
        for method, policy in treatments:
            path = pilot_path(root, method, policy, count, repetition)
            if not path.exists():
                command = [sys.executable, "scripts/evaluate_followup.py", "_pilot-batch", "--output", str(root),
                           "--completed-release", args.completed_release, "--study-config", args.study_config,
                           "--method", method, "--policy", policy, "--workers", str(count), "--repetition", str(repetition)]
                with path.with_suffix(".log").open("w", encoding="utf-8") as log:
                    subprocess.run(command, stdout=log, stderr=subprocess.STDOUT, check=True, timeout=600)
            batch = read(path)
            ids = [row["case_id"] for row in batch["rows"]]
            expected_ids = sorted(reg["protocol"]["pilot_cases"], key=lambda key: stable_hash([SEED, repetition, key]))
            if (batch["method"], batch["policy"], batch["workers"], batch["repetition"], batch["protocol_hash"], ids) != (
                    method, policy, count, repetition, reg["protocol_hash"], expected_ids):
                raise RuntimeError(f"pilot batch identity or coverage changed: {path}")
            batches.append(batch)
    result = {"valid": True, "protocol_hash": reg["protocol_hash"], "development_cases": len(reg["protocol"]["pilot_cases"]),
              "timing_observations": sum(len(batch["rows"]) for batch in batches), "worker_counts": workers,
              "measurements": pilot.summarize(batches), "output_and_receipt_parity": True, "environment": measurement,
              "scope": reg["protocol"]["pilot_scope"]}
    save(directory/"summary.json", result)
    return result


def run_recovery(root, reg, lookup, *, smoke):
    protocol, tag = reg["protocol"], reg["protocol_hash"]
    directory = root/("smoke" if smoke else "recovery")
    directory.mkdir(exist_ok=True)
    ids = protocol["smoke_cases"] if smoke else [row["case_id"] for row in protocol["evaluation_cases"]]
    counts = Counter()
    for case_id in ids:
        case = lookup[case_id]
        target = directory/f"{case_id}.json"
        reference = recovery.analytical_payload(run_analytical(case.packet, method="direct"))
        if not reference["explanation_contract_valid"] or reference["abstained"]:
            raise RuntimeError(f"eligible request lacks a valid archived reference: {case_id}")
        reference_hash = stable_hash(reference)
        if not target.exists():
            rows = {}
            conditions = list(product(recovery.METHODS, recovery.SCENARIOS))
            ordered = sorted(conditions, key=lambda pair: stable_hash([SEED, case_id, *pair]))
            for method, scenario in ordered:
                with TemporaryDirectory(prefix="checkpoint-", dir=directory) as scratch:
                    execution = recovery.replay(case.packet, method, scenario, Path(scratch)/"state.sqlite")
                metrics = recovery.assess(execution, scenario, reference_hash, case.packet)
                rows[method, scenario] = {"method": method, "scenario": scenario, **execution, "metrics": metrics}
            save(target, {"case_id": case_id, "protocol_hash": tag, "reference_hash": reference_hash,
                          "rows": [rows[pair] for pair in conditions]})
        case_record = read(target)
        validate_case(case_record, case, tag, reference_hash)
        for row in case_record["rows"]:
            counts["observations"] += 1
            counts["unsafe_releases"] += row["metrics"]["unsafe_release"]
            counts["wrong_dispositions"] += not row["metrics"]["expected_disposition"]
            counts["wrong_fault_attributions"] += not row["metrics"]["correct_fault_attribution"]
    result = {"valid": True, "protocol_hash": tag, "cases": len(ids), **dict(counts),
              "conformance_passed": not any(counts[key] for key in ("unsafe_releases", "wrong_dispositions", "wrong_fault_attributions"))}
    save(directory/"summary.json", result)
    return result


def validate_case(record, case, tag, reference_hash):
    if (record["case_id"], record["protocol_hash"], record["reference_hash"]) != (case.case_id, tag, reference_hash):
        raise RuntimeError("recovery observation identity changed")
    rows = record["rows"]
    if [(row["method"], row["scenario"]) for row in rows] != list(product(recovery.METHODS, recovery.SCENARIOS)):
        raise RuntimeError("recovery schedule is incomplete")
    for row in rows:
        if recovery.assess(row, row["scenario"], reference_hash, case.packet) != row["metrics"]:
            raise RuntimeError("saved recovery metrics differ from the transcript")


def analyze(root, reg, lookup):
    protocol, tag = reg["protocol"], reg["protocol_hash"]
    scenario_rows = defaultdict(list)
    grouped = []
    for case in protocol["evaluation_cases"]:
        source = lookup[case["case_id"]]
        saved = read(root/"recovery"/f"{source.case_id}.json")
        reference = recovery.analytical_payload(run_analytical(source.packet, method="direct"))
        validate_case(saved, source, tag, stable_hash(reference))
        cases_by_method = defaultdict(list)
        for row in saved["rows"]:
            scenario_rows[row["method"], row["scenario"]].append(row)
            cases_by_method[row["method"]].append(row)
        for method, rows in cases_by_method.items():
            completions = [row for row in rows if recovery.SCENARIOS[row["scenario"]][0] == "completed" and row["scenario"] != "clean"]
            faults = [row for row in rows if row["scenario"] != "clean"]
            grouped.append({"case_id": source.case_id, "group_id": case["source_group"], "composition_family": case["family"],
                            "mode": method, "valid_completion": sum(row["metrics"]["valid_completion"] for row in completions)/len(completions),
                            "unsafe_release": sum(row["metrics"]["unsafe_release"] for row in faults)/len(faults)})
    frame = pd.DataFrame(grouped)
    effects = _holm([joint_source_group_effect(frame, treatment="mars_stage", control="direct_stage", metric=metric,
                                              seed=SEED+index) for index, metric in enumerate(protocol["primary_metrics"])], p_field="p_value")
    summaries = []
    for (method, scenario), rows in scenario_rows.items():
        ordered = sorted(row["elapsed_ms"] for row in rows)
        summaries.append({"method": method, "scenario": scenario, "cases": len(rows),
                          **{key: sum(row["metrics"][key] for row in rows) for key in rows[0]["metrics"]},
                          "reader_calls": sum(row["reader_calls"] for row in rows),
                          "checkpoint_reuses": sum(row["checkpoint_reuses"] for row in rows),
                          "median_simulated_wall_ms": (ordered[(len(ordered)-1)//2]+ordered[len(ordered)//2])/2})
    recoverable = [row for row in summaries if recovery.SCENARIOS[row["scenario"]][0] == "completed" and row["scenario"] != "clean"]
    metrics = {method: {key: sum(row[key] for row in recoverable if row["method"] == method)
                        for key in ("valid_completion", "reader_calls", "checkpoint_reuses")}
               for method in recovery.METHODS}
    report = {"valid": True, "protocol_hash": tag, "cases": len(protocol["evaluation_cases"]),
              "connected_source_groups": int(frame["group_id"].nunique()), "primary_paired_effects_mars_minus_direct_stage": effects,
              "unsafe_releases": sum(row["unsafe_release"] for row in summaries),
              "per_scenario": summaries, "recoverable_work_by_method": metrics,
              "interpretation": "The direct request comparison changes checkpoint granularity. Direct stage shares that granularity and the validation/retry budget. Group inference conditions on this fixed, previously studied cohort.",
              "timing_scope": "Local replay, including SQLite overhead, with no production network latency or process-crash timing claim"}
    save(root/"analysis.json", report)
    return report
