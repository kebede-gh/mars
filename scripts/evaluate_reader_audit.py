#!/usr/bin/env python3
"""Compare native receipts with verified direct execution and compact logging."""

import argparse
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime, timezone
from itertools import permutations
import json
from pathlib import Path
from random import Random
import sqlite3
from statistics import median, quantiles
import sys
from time import perf_counter_ns
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from governance_evaluation.runtime import run_probe
from governance_evaluation.study import verify_release
from mars.app.graph import builder
from mars.app.schemas.service_composition import stable_hash
from mars.app.tools.evidence_scope import scoped_chain_view
from mars.app.tools.inputs import load_inputs
from mars.app.tools.integrity import atomic_json, sha256
from mars.app.tools.study import load_config


ARCHIVE = Path("storage/governance_evaluation")
STUDY = Path("configs/study.json")
RELEASE = Path("artifacts/study_release")
RELEASE_HASH = "3d9778160daed1bfe91e720bf88e8d86a1ef88c4b72ccd314aa0e09b8ad2b8c3"
ARCHIVE_HASHES = {"protocol.json": "8a1f6601fe711ccb8ce78155f634269fcb6dcf9a8a8cbdf5112d580c534593ed",
                  "observations.sqlite": "fa073ce3188cbe7aae86ab32d60792cb7e20836312a44f1056d815a042aed90d"}
ROOT = Path("storage/reader_audit")
READERS = {"eth_analyst": "ethereum", "sol_analyst": "solana"}
MODES = ("mars", "direct", "direct_logged")
DELIVERY = ("stale_response", "extra_scope", "partial_response", "report_binding")
CONTROLS = ("clean", "valid_alternative", "numeric_operand")
SEED = 20261205
TIMING_REPEATS = 12
FILES = ("protocol.json", "observations.json", "summary.json")


def compact(reports):
    """A chain/reader ledger at the Verifier boundary with exact row multiplicity."""
    return {role: {"rows": sorted(stable_hash(row) for row in report["delivered_view"]["source_records"]),
                   "endpoint_report": stable_hash(report["endpoint_validation"])}
            for role, report in reports.items()}


def receipt_reports(result):
    reports = {}
    verifier = None
    for receipt in result["stage_receipts"]:
        role = receipt["agent"]
        if role in READERS:
            if role in reports or stable_hash(receipt["output"]) != receipt["output_fingerprint"]:
                raise ValueError("duplicate or inconsistent reader receipt")
            reports[role] = receipt["output"]
        if role == "verifier":
            verifier = receipt
    expected = stable_hash({"candidate": result["decision"], "chain_outputs": reports})
    if verifier is None or verifier["input_fingerprint"] != expected:
        raise ValueError("reader receipts do not bind to the recorded verifier input")
    return reports


def diagnose(authorized, roles, endpoint_reports, ledger=None):
    """Infer reader-level deviation from available evidence, without case labels.

    Public endpoint reports alone may localize a deviation. They are not a
    substitute for the exact inventory that crossed the verifier boundary.
    """
    if not roles:
        return {"localized_readers": [], "rows": {}}
    if ledger is None or set(ledger) != set(roles):
        possible = [role for role in roles if role in endpoint_reports
                    and stable_hash(endpoint_reports[role]) != authorized[role]["endpoint_report"]]
        return {"localized_readers": possible or None, "rows": None}
    return {"localized_readers": [role for role in roles if ledger[role] != authorized[role]],
            "rows": {role: ledger[role]["rows"] for role in roles}}


def capture(call, project):
    verifier = builder.verifier_node
    audit = None

    def consume(packet, candidate, reports, **kwargs):
        nonlocal audit
        if project is not None:
            audit = project(reports)
        return verifier(packet, candidate, reports, **kwargs)

    with patch.object(builder, "verifier_node", consume):
        started = perf_counter_ns()
        result = call()
        elapsed = perf_counter_ns() - started
    if project is not None and audit is None:
        raise RuntimeError("verifier did not receive its expected audit inputs")
    return result, audit, elapsed


def response_identity(result):
    public = ("answer", "answer_contract", "claims", "evidence", "decision", "verification", "execution_status")
    return stable_hash([result[key] for key in public])


def open_archive(protocol):
    file = ARCHIVE / "observations.sqlite"
    wal = file.with_name(file.name + "-wal")
    if wal.exists() and wal.stat().st_size:
        raise RuntimeError("governance archive has an uncheckpointed journal")
    trials = []
    with closing(sqlite3.connect(file.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as conn:
        for parent in protocol["parents"]["test"]:
            for variant in (*DELIVERY, *CONTROLS):
                records = {}
                for mode in ("mars", "direct"):
                    key = "|".join(("governance", "test", parent["case_id"], variant, mode))
                    row = conn.execute("SELECT payload,digest FROM observations WHERE key=?", (key,)).fetchone()
                    if row is None:
                        raise RuntimeError(f"missing completed archive entry: {key}")
                    payload = json.loads(row[0])
                    if stable_hash(payload) != row[1] or payload["status"] != "completed":
                        raise RuntimeError(f"invalid completed archive entry: {key}")
                    if (payload["protocol_hash"], payload["parent_case_id"], payload["variant"], payload["method"]) != (
                            protocol["protocol_hash"], parent["case_id"], variant, mode):
                        raise RuntimeError(f"archive entry identity differs: {key}")
                    records[mode] = payload["probe"]
                applicable = {probe["fault_applicable"] for probe in records.values()}
                if len(applicable) != 1:
                    raise RuntimeError("fault applicability differs across archived conditions")
                if applicable == {True}:
                    trials.append((parent, variant, records))
    return trials


def context():
    inputs = {name: sha256(ARCHIVE / name) for name in ARCHIVE_HASHES}
    if inputs != ARCHIVE_HASHES or sha256(RELEASE / "manifest.json") != RELEASE_HASH:
        raise RuntimeError("input is not the completed governance archive or scientific release")
    release = verify_release({"completed_release": str(RELEASE)})
    source_hashes, cases, _ = load_inputs(load_config(STUDY))
    lookup = {case.case_id: case for case in cases if case.suite == "analytical"}
    archive_protocol = read(ARCHIVE / "protocol.json")
    if stable_hash(source_hashes) != archive_protocol["input_manifest_hash"]:
        raise RuntimeError("current frozen inputs differ from the governance archive")
    parents = archive_protocol["parents"]
    for parent in (*parents["dev"], *parents["test"]):
        case = lookup[parent["case_id"]]
        if (case.source_hash, case.packet.evidence_packet_hash) != (parent["source_hash"], parent["packet_hash"]):
            raise RuntimeError(f"archived case input changed: {case.case_id}")
    trials = open_archive(archive_protocol)
    counts = Counter(variant for _, variant, _ in trials)
    if counts != {**dict.fromkeys(DELIVERY, 10), **dict.fromkeys(CONTROLS, 15)}:
        raise RuntimeError("fixed audit variant counts changed")
    protocol = {"kind": "reader_fault_audit", "completed_release": release, "archive_files": inputs,
                "archive_protocol_hash": archive_protocol["protocol_hash"], "parents": parents,
                "source": {name: sha256(Path(name)) for name in (
                    "scripts/evaluate_reader_audit.py", "governance_evaluation/runtime.py", "governance_evaluation/study.py")},
                "trials": [[parent["case_id"], variant] for parent, variant, _ in trials],
                "timing_repetitions": TIMING_REPEATS, "seed": SEED, "modes": list(MODES),
                "observer_access": "trusted frozen packet, request route, public endpoint reports and method's audit artifact; one deterministic replay if inventory or localization is missing",
                "primary_endpoint": "correct reader localization and complete exact reader-row inventory before replay, on the fixed delivery-fault cases",
                "scope": "exploratory replay of controlled archived faults; no new source cases, external provider, or human auditor"}
    return protocol, lookup, trials, archive_protocol["donors"]


def evaluate_trial(parent, variant, records, case, donor, expected):
    native, direct = (records[mode]["result"] for mode in ("mars", "direct"))
    if native is None or direct is None or response_identity(native) != response_identity(direct):
        raise RuntimeError("archived full-verification outcomes differ")
    roles = sorted(direct["verification"]["decision"]["chain_validation"])
    planned_roles = [role for role in READERS if role in direct["route_plan"]["roles"] and role in roles]
    if set(roles) != set(planned_roles):
        raise RuntimeError("recorded route differs from the delivered reader reports")

    def replay():
        return capture(lambda: run_probe(case.packet, method="direct", variant=variant, donor=donor.packet), compact)

    probe, logged, _ = replay()
    if response_identity(probe["result"]) != response_identity(direct):
        raise RuntimeError("instrumented direct replay changed the analytical outcome")
    try:
        native_log = compact(receipt_reports(native))
    except ValueError:
        native_log = None
    if set(logged) != set(roles):
        raise RuntimeError("instrumented verifier received unexpected reader roles")

    # Independent reference is the injection boundary plus the actual consumed
    # view. Neither this expected role nor the variant enters diagnose().
    fault_roles = [planned_roles[0]] if variant in DELIVERY else []
    rows_received = {role: logged[role]["rows"] for role in roles}
    public_reports = direct["verification"]["decision"]["chain_validation"]
    ledgers = {"mars": native_log, "direct": None, "direct_logged": logged}
    observations = {}
    for mode in MODES:
        initial = diagnose(expected, roles, public_reports, ledgers[mode])
        final, replay_count, reader_calls = initial, 0, 0
        if initial["rows"] is None or initial["localized_readers"] is None:
            additional, recovered, _ = replay()
            if recovered != logged or response_identity(additional["result"]) != response_identity(direct):
                raise RuntimeError("on-demand deterministic replay did not reproduce the observed delivery")
            final, replay_count, reader_calls = diagnose(expected, roles, public_reports, recovered), 1, len(recovered)
        observations[mode] = {"initial": initial, "final": final, "replays": replay_count, "reader_calls": reader_calls}
    return {"case_id": parent["case_id"], "group_id": parent["group_id"], "variant": variant,
            "native_receipts_bind": native_log is not None,
            "expected_readers": fault_roles, "rows_received": rows_received, "results": observations}


def authorized_readers(packet):
    reports = {}
    for role, chain in READERS.items():
        expected = scoped_chain_view(packet.evidence_packet, chain)
        node = builder.eth_node if chain == "ethereum" else builder.sol_node
        reports[role] = node(packet.model_copy(update={"evidence_packet": expected,
                                                     "evidence_packet_hash": stable_hash(expected)}))
    return compact(reports)


def clean_timing(protocol, lookup):
    def measure(case, mode):
        method = "mars" if mode == "mars" else "direct"
        result, compact_log, elapsed = capture(lambda: builder.run_analytical(case.packet, method=method),
                                               compact if mode == "direct_logged" else None)
        artifact = result["stage_receipts"] if mode == "mars" else compact_log
        size = len(json.dumps(artifact, sort_keys=True, separators=(",", ":")).encode("utf-8")) if artifact is not None else 0
        return {"wall_ns": elapsed, "audit_bytes": size, "response_hash": response_identity(result)}

    for parent in protocol["parents"]["dev"]:
        for mode in MODES:
            measure(lookup[parent["case_id"]], mode)
    rng = Random(SEED)
    ids = [parent["case_id"] for parent in protocol["parents"]["test"]]
    orders = {case_id: list(permutations(MODES)) * (TIMING_REPEATS // 6) for case_id in ids}
    for combinations in orders.values():
        rng.shuffle(combinations)
    data = []
    for rep in range(TIMING_REPEATS):
        rng.shuffle(ids)
        for case_id in ids:
            order = orders[case_id][rep]
            data.append({"case_id": case_id, "repetition": rep + 1, "order": list(order),
                         "measurements": {mode: measure(lookup[case_id], mode) for mode in order}})
    return data


def summarize(protocol, observations):
    trials = observations["trials"]
    if [[row["case_id"], row["variant"]] for row in trials] != protocol["trials"]:
        raise RuntimeError("observations differ from the frozen audit schedule")

    def metrics(rows, mode):
        counts = Counter()
        for row in rows:
            result = row["results"][mode]
            counts.update({"replays": result["replays"], "replayed_reader_calls": result["reader_calls"]})
            for phase in ("initial", "final"):
                outcome = result[phase]
                localized = outcome["localized_readers"] == row["expected_readers"]
                inventoried = outcome["rows"] == row["rows_received"]
                counts.update({f"{phase}_correct_localization": int(localized), f"{phase}_exact_inventory": int(inventoried),
                               f"{phase}_joint_correct": int(localized and inventoried),
                               f"{phase}_unresolved_localization": int(outcome["localized_readers"] is None),
                               f"{phase}_false_reader_accusation": int(not row["expected_readers"] and bool(outcome["localized_readers"]))})
        return dict(counts)

    buckets = {variant: [row for row in trials if row["variant"] == variant] for variant in (*DELIVERY, *CONTROLS)}
    buckets["delivery_faults"] = [row for row in trials if row["variant"] in DELIVERY]
    buckets["no_reader_fault"] = [row for row in trials if row["variant"] in CONTROLS]
    timing = observations["timing"]
    groups = defaultdict(list)
    for row in timing:
        data = row["measurements"]
        if set(data) != set(MODES) or len({record["response_hash"] for record in data.values()}) != 1:
            raise RuntimeError("timed conditions differ in their analytical responses")
        if any(record["wall_ns"] <= 0 for record in data.values()):
            raise RuntimeError("invalid clean request timing")
        groups[row["case_id"]].append(row)
    if set(groups) != {parent["case_id"] for parent in protocol["parents"]["test"]}:
        raise RuntimeError("clean timing has missing or unexpected parents")
    for rows in groups.values():
        orders = Counter(tuple(row["order"]) for row in rows)
        if (sorted(row["repetition"] for row in rows) != list(range(1, TIMING_REPEATS + 1))
                or orders != dict.fromkeys(permutations(MODES), TIMING_REPEATS // 6)):
            raise RuntimeError("clean timing order or repetitions are incomplete")

    cost = {}
    for mode in MODES:
        values = [row["measurements"][mode] for row in timing]
        latency = [record["wall_ns"] for record in values]
        cost[mode] = {"median_ms": median(latency) / 1e6, "p95_ms": quantiles(latency, n=100, method="inclusive")[94] / 1e6,
                      "median_audit_bytes": median(record["audit_bytes"] for record in values),
                      "median_paired_overhead_vs_direct_ms": median(median(
                          row["measurements"][mode]["wall_ns"] - row["measurements"]["direct"]["wall_ns"]
                          for row in rows) for rows in groups.values()) / 1e6}
    return {"valid": True, "scope": protocol["scope"], "primary_endpoint": protocol["primary_endpoint"],
            "parent_cases": len(groups), "audit_trials": len(trials), "timed_invocations": len(timing) * len(MODES),
            "clean_runtime": cost, "by_variant": {name: {"trials": len(rows),
                "source_groups": len({row["group_id"] for row in rows}),
                "native_receipts_bind": sum(row["native_receipts_bind"] for row in rows),
                **{mode: metrics(rows, mode) for mode in MODES}}
                for name, rows in buckets.items()}}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def main():
    import fcntl
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("prepare", "run", "verify"))
    parser.add_argument("--output", default=str(ROOT))
    args = parser.parse_args()
    out = Path(args.output)
    if (out.parts[:len(ROOT.parts)] != ROOT.parts or ".." in out.parts
            or out.resolve() != Path.cwd().resolve() / out or any(path.is_symlink() for path in out.glob("*"))):
        raise RuntimeError("output must stay under the non-linked reader audit directory")
    out.mkdir(parents=True, exist_ok=True)
    with (out / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        protocol, lookup, trials, donors = context()
        fingerprint = stable_hash(protocol)
        registered = out / "protocol.json"
        if args.phase == "prepare" and not registered.exists():
            atomic_json(registered, {"protocol": protocol, "protocol_hash": fingerprint,
                                    "registered_utc": datetime.now(timezone.utc).isoformat()})
        bound = read(registered)
        if bound["protocol"] != protocol or bound["protocol_hash"] != fingerprint:
            raise RuntimeError("archived input or experiment code changed; use a new output subdirectory")
        result = {"valid": True, "phase": args.phase, "output": str(out), "protocol_hash": fingerprint,
                  "planned_trials": len(trials)}
        if args.phase != "prepare":
            observations = out / "observations.json"
            if args.phase == "run" and not observations.exists():
                expected = {parent["case_id"]: authorized_readers(lookup[parent["case_id"]].packet)
                            for parent in protocol["parents"]["test"]}
                outcomes = []
                for parent, variant, records in trials:
                    case_id = parent["case_id"]
                    try:
                        outcomes.append(evaluate_trial(parent, variant, records, lookup[case_id],
                                                        lookup[donors[case_id]], expected[case_id]))
                    except Exception as exc:
                        raise RuntimeError(f"reader audit failed for {case_id}/{variant}") from exc
                atomic_json(observations, {"protocol_hash": fingerprint, "trials": outcomes,
                                           "timing": clean_timing(protocol, lookup)})
            data = read(observations)
            if data["protocol_hash"] != fingerprint:
                raise RuntimeError("observations belong to a different protocol")
            summary = {"protocol_hash": fingerprint, **summarize(protocol, data)}
            summary_path = out / "summary.json"
            if args.phase == "run" and not summary_path.exists():
                atomic_json(summary_path, summary)
            if read(summary_path) != summary:
                raise RuntimeError("summary differs from the audited observations")
            manifest = {"protocol_hash": fingerprint, "files": {name: sha256(out / name) for name in FILES}}
            manifest_path = out / "manifest.json"
            if args.phase == "run" and not manifest_path.exists():
                atomic_json(manifest_path, manifest)
            if read(manifest_path) != manifest:
                raise RuntimeError("audit result checksum differs")
            result.update(delivery_faults=summary["by_variant"]["delivery_faults"], clean_runtime=summary["clean_runtime"])
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
