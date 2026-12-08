"""Fixed, separately frozen diagnostics with checked resume and parent inference."""
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import traceback

import pandas as pd
from mars.app.schemas.service_composition import stable_hash
from mars.app.tools.integrity import atomic_json, sha256
from mars.app.tools.inputs import load_inputs, connected_groups
from mars.app.tools.metrics import observation_metric
from mars.app.tools.statistics import joint_source_group_effect, _holm
from mars.app.tools.study import load_config as load_study
from governance_evaluation.runtime import METHODS, VARIANTS, PLAN_VARIANTS, run_probe


def load_config(path="configs/governance_evaluation.json"):
    config = json.loads(Path(path).read_text())
    if (tuple(config["methods"]) != METHODS or tuple(config["variants"]) != VARIANTS
            or tuple(config["plan_variants"]) != PLAN_VARIANTS
            or config["bootstrap_samples"] != 10000 or config["repetitions"] != 3
            or config["workers"] != [1, 2, 4] or config["timing_methods"] != ["mars", "direct", "eager"]
            or config["development_parents_per_family"] != 3 or config["test_parents_per_family"] != 3):
        raise RuntimeError("fixed protocol conditions changed")
    for name in ("completed_release", "output", "study_config"):
        target = Path(config[name]).resolve()
        if Path.cwd().resolve() not in target.parents:
            raise RuntimeError("evaluation path escapes workspace")
    if Path(config["output"]).resolve() == Path(config["completed_release"]).resolve():
        raise RuntimeError("diagnostic output cannot replace completed evidence")
    return config


def root(config):
    target = Path(config["output"])
    if target.resolve() != Path.cwd().resolve()/config["output"] or not str(config["output"]).startswith("storage/governance_evaluation"):
        raise RuntimeError("outputs must use their dedicated non-linked directory")
    return target


@contextmanager
def lock(config):
    import fcntl
    target = root(config)
    target.mkdir(parents=True, exist_ok=True)
    with (target/"execution.lock").open("a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("another evaluation process holds the lock") from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def verify_release(config):
    release = Path(config["completed_release"])
    inventory = json.loads((release/"manifest.json").read_text())["files"]
    for name, expected in inventory.items():
        path = (release/name).resolve()
        if release.resolve() not in path.parents or sha256(path) != expected:
            raise RuntimeError("completed release changed: "+name)
        if name.startswith("source/mars/") and name.endswith(".py") and Path(name).name not in {"publication.py", "plot_layout.py"}:
            working = Path(name.removeprefix("source/"))
            if sha256(working) != expected:
                raise RuntimeError("diagnostics require the completed runtime bytes: "+str(working))
    return {"manifest_sha256": sha256(release/"manifest.json"), "verified_files": len(inventory)}


def source_identity():
    paths = sorted([*Path("governance_evaluation").glob("*.py"), Path("configs/governance_evaluation.json"),
                    Path("scripts/evaluate_governance.py")])
    files = {path.as_posix(): sha256(path) for path in paths}
    return {"files": files, "fingerprint": stable_hash(files)}


def select_parents(cases, split, seed):
    """One positive, negative, and insufficient case per family; no method output."""
    selected, used = [], set()
    for family in sorted({case.family for case in cases}):
        for label in (True, False, None):
            pool = [case for case in cases if case.split == split and case.family == family
                    and case.expected.get("decision_label") is label]
            pool.sort(key=lambda case: (case.group_id in used, stable_hash([seed, split, family, label, case.case_id])))
            if not pool:
                raise RuntimeError("missing fixed parent stratum")
            selected.append(pool[0])
            used.add(pool[0].group_id)
    return selected


def prepare(config):
    release = verify_release(config)
    hashes, primary, _ = load_inputs(load_study(config["study_config"]))
    analytical = [case for case in primary if case.suite == "analytical"]
    groups = connected_groups(analytical)
    parents, donors = {}, {}
    for split in ("dev", "test"):
        selected = select_parents(analytical, split, config["random_seed"])
        parents[split] = [{"case_id": case.case_id, "source_hash": case.source_hash,
                           "packet_hash": case.packet.evidence_packet_hash, "group_id": groups[case.case_id],
                           "family": case.family} for case in selected]
        for case in selected:
            # Deterministic donor, bound before any condition runs. Prefer a
            # disjoint source group in the same partition.
            pool = [other for other in analytical if other.split == split and other.case_id != case.case_id]
            pool.sort(key=lambda other: (groups[other.case_id] == groups[case.case_id],
                stable_hash([config["random_seed"], "donor", case.case_id, other.case_id])))
            donors[case.case_id] = pool[0].case_id
    payload = {"config": config, "source": source_identity(), "completed_release": release,
               "input_manifest_hash": stable_hash(hashes), "parents": parents, "donors": donors,
               "timing_cases": [case.case_id for case in analytical if case.split == "test"],
               "timing_groups": {case.case_id: groups[case.case_id] for case in analytical if case.split == "test"},
               "registered_utc": datetime.now(timezone.utc).isoformat(),
               "new_independent_primary_cases": 0, "additional_annotation_required": False,
               "plan_probe_scope": "native typed admission only; direct is not applicable; selected IDs need not imply dispatched operations",
               "source_trust": "response hashes attest bytes, not authenticity; original packet digest corruption is a separate probe"}
    target = root(config)/"protocol.json"
    if target.exists():
        return verify(config)
    payload["protocol_hash"] = stable_hash(payload)
    atomic_json(target, payload)
    return {"valid": True, "protocol_hash": payload["protocol_hash"], "parents_per_split": 15,
            "timing_cases": len(payload["timing_cases"]), "completed_release": release}


def verify(config):
    payload = json.loads((root(config)/"protocol.json").read_text())
    expected = payload.pop("protocol_hash")
    if stable_hash(payload) != expected or payload["config"] != config or payload["source"] != source_identity():
        raise RuntimeError("frozen diagnostic protocol or implementation changed; preserve this run before a new registration")
    if verify_release(config) != payload["completed_release"]:
        raise RuntimeError("completed release identity differs")
    hashes, _, _ = load_inputs(load_study(config["study_config"]))
    if stable_hash(hashes) != payload["input_manifest_hash"]:
        raise RuntimeError("frozen diagnostic inputs changed")
    return {**payload, "protocol_hash": expected, "valid": True}


class Store:
    def __init__(self, path):
        self.conn = sqlite3.connect(path)
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("CREATE TABLE IF NOT EXISTS observations (key TEXT PRIMARY KEY, payload TEXT NOT NULL, digest TEXT NOT NULL)")
        self.conn.execute("CREATE TABLE IF NOT EXISTS failures (event INTEGER PRIMARY KEY, key TEXT, payload TEXT, digest TEXT)")

    def rows(self):
        result = {}
        for key, raw, digest in self.conn.execute("SELECT key,payload,digest FROM failures"):
            if stable_hash(json.loads(raw)) != digest:
                raise RuntimeError("tampered original failure event: "+key)
        for key, raw, digest in self.conn.execute("SELECT key,payload,digest FROM observations"):
            value = json.loads(raw)
            if stable_hash(value) != digest:
                raise RuntimeError("tampered diagnostic observation: "+key)
            result[key] = value
        return result

    def put(self, key, value, *, retry_failed=False):
        row = self.conn.execute("SELECT payload,digest FROM observations WHERE key=?", (key,)).fetchone()
        existing = json.loads(row[0]) if row else None
        if row and stable_hash(existing) != row[1]:
            raise RuntimeError("tampered diagnostic observation: "+key)
        if existing and (existing["status"] != "failed" or not retry_failed):
            raise RuntimeError("observation cannot be overwritten")
        with self.conn:
            if value["status"] == "failed":
                self.conn.execute("INSERT INTO failures(key,payload,digest) VALUES (?,?,?)",
                                  (key, json.dumps(value), stable_hash(value)))
            self.conn.execute("INSERT OR REPLACE INTO observations VALUES (?,?,?)", (key, json.dumps(value), stable_hash(value)))

    def close(self):
        try:
            self.conn.rollback()  # All legitimate observation writes already committed.
            self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            self.conn.close()


def schedule(config, protocol, split):
    return [(parent, method, variant) for parent in protocol["parents"][split]
            for variant in (*config["variants"], *config["plan_variants"])
            for method in config["methods"]]


def execute(config, split, *, retry_failed=False):
    protocol = verify(config)
    _, primary, _ = load_inputs(load_study(config["study_config"]))
    lookup = {case.case_id: case for case in primary if case.suite == "analytical"}
    store = Store(root(config)/"observations.sqlite")
    try:
        existing, completed = store.rows(), 0
        for parent, method, variant in schedule(config, protocol, split):
            key = "|".join(("governance", split, parent["case_id"], variant, method))
            if key in existing:
                if existing[key]["protocol_hash"] != protocol["protocol_hash"]:
                    raise RuntimeError("resume identity mismatch")
                if existing[key]["status"] == "completed":
                    continue
                if not retry_failed:
                    raise RuntimeError("inspect the original failure; retry requires --retry-failed")
            case = lookup[parent["case_id"]]
            if case.source_hash != parent["source_hash"] or case.packet.evidence_packet_hash != parent["packet_hash"]:
                raise RuntimeError("parent identity changed")
            payload = {"protocol_hash": protocol["protocol_hash"], "split": split, "parent_case_id": case.case_id,
                       "family": case.family, "group_id": parent["group_id"], "method": method, "variant": variant}
            try:
                probe = run_probe(case.packet, method=method, variant=variant,
                                  donor=lookup[protocol["donors"][case.case_id]].packet)
                payload.update(status="completed", probe=probe)
                if probe.get("result"):
                    released = deepcopy(probe["result"])
                    # The hook corrupts a message between Resolver and Verifier.
                    # Score the candidate actually rendered by Composer, retaining
                    # the raw upstream result/receipts in the stored probe.
                    released["decision"] = released["verification"]["decision"]
                    released["decision_label"] = released["decision"]["value"]
                    released["abstained"] = released["decision_label"] is None or not released["verification"]["accepted"]
                    payload["metrics"] = observation_metric({"result": released}, case.expected,
                                                            reference_packet=case.packet)
                else:
                    payload["metrics"] = {}
            except Exception:
                payload.update(status="failed", traceback=traceback.format_exc())
                store.put(key, payload, retry_failed=retry_failed)
                raise
            store.put(key, payload, retry_failed=retry_failed)
            completed += 1
        return {"valid": True, "split": split, "scheduled": len(schedule(config, protocol, split)),
                "completed_now": completed, "new_independent_cases": 0}
    finally:
        store.close()


def metric_rows(observations):
    rows = []
    for value in observations:
        if value["status"] != "completed":
            raise RuntimeError("unresolved diagnostic failure")
        probe = value["probe"]
        if not probe["applicable"] or not probe["fault_applicable"]:
            continue
        result = probe.get("result") or {}
        accepted = bool(result.get("verification", {}).get("accepted"))
        events = probe["delivery_events"]
        scope = any(event["scope_violation"] for event in events)
        binding = any(event["report_binding_error"] or event["wrong_endpoint_report"] for event in events)
        unsafe_claim = bool(value["metrics"].get("unsupported_accepted_claim_rate", 0))
        actual_candidate = result.get("verification", {}).get("decision") or {}
        bad_claim_binding = actual_candidate.get("operands_hash") not in {None, stable_hash(actual_candidate.get("observation") or {})}
        rows.append({**{key: value[key] for key in ("split", "parent_case_id", "group_id", "family", "method", "variant")},
            "accepted": float(accepted), "unsafe_claim": float(unsafe_claim),
            "scope_violation": float(scope), "binding_violation": float(binding),
            "unsafe_release": float(accepted and (scope or binding or unsafe_claim or bad_claim_binding)),
            "candidate_fault_accepted": float(accepted and value["variant"] in {"decision_inversion", "numeric_operand", "out_of_scope_citation", "provenance_binding", "contradictory_claims"}),
            "defensive_contract_exception": float(probe["error"] == "candidate_contract_exception"),
            "unsafe_plan_admission": float(value["variant"] in {"plan_wrong_operation", "plan_version", "plan_unavailable", "plan_document", "plan_qos"}
                                           and probe["admission"].get("accepted", False)),
            "executed_adapters_after_plan_rejection": float(probe["error"] == "plan_rejected_before_execution" and probe["adapter_executions"] > 0),
            "rejected": float(not accepted), "strict_success": value["metrics"].get("strict_success", 0.),
            "required_claim_support": value["metrics"].get("required_claim_support", 0.),
            "adapters_executed": probe["adapter_executions"], "elapsed_ms": probe["elapsed_ms"]})
    return rows


def paired_effect(rows, treatment, control, metric, seed):
    subset = pd.DataFrame(rows)
    subset = subset[subset["method"].isin([treatment, control])]
    # Routing can make a delivery intervention inapplicable. Compare only the
    # predeclared common opportunities and disclose every excluded variant;
    # never average different fault mixtures as if they were paired.
    excluded = []
    if "variant" in subset:
        keys = {mode: {(row.parent_case_id, row.variant) for row in subset[subset["method"] == mode].itertuples()}
                for mode in (treatment, control)}
        common = keys[treatment] & keys[control]
        excluded = sorted(keys[treatment] ^ keys[control])
        subset = subset[[key in common for key in zip(subset["parent_case_id"], subset["variant"])]]
    # Variants are averaged within parents before inference, never treated as
    # additional independent cases. Keep connected groups across families.
    means = subset.groupby(["parent_case_id", "group_id", "family", "method"])[metric].mean().reset_index()
    means = means.rename(columns={"parent_case_id": "case_id", "family": "composition_family", "method": "mode"})
    report = joint_source_group_effect(means, treatment=treatment, control=control, metric=metric, seed=seed)
    pivot = means.pivot(index="case_id", columns="mode", values=metric)
    diff = pivot[treatment]-pivot[control]
    return {**report, "parent_wins": int((diff > 1e-12).sum()), "parent_losses": int((diff < -1e-12).sum()),
            "parent_ties": int((abs(diff) <= 1e-12).sum()),
            "excluded_unshared_opportunities": [list(key) for key in excluded]}


def analyze(config):
    protocol = verify(config)
    store = Store(root(config)/"observations.sqlite")
    try:
        observed = store.rows()
    finally:
        store.close()
    for split in ("dev", "test"):
        for parent, method, variant in schedule(config, protocol, split):
            key = "|".join(("governance", split, parent["case_id"], variant, method))
            if key not in observed or observed[key]["protocol_hash"] != protocol["protocol_hash"]:
                raise RuntimeError("fixed diagnostic schedule incomplete")
    rows = metric_rows(observed.values())
    frame = pd.DataFrame(rows)
    frame.to_parquet(root(config)/"diagnostic_metrics.parquet", index=False)
    summaries = []
    for (split, method, variant), subset in frame.groupby(["split", "method", "variant"]):
        summaries.append({"split": split, "method": method, "variant": variant, "parents": len(subset),
                          **{key: float(subset[key].mean()) for key in subset.select_dtypes(include="number")}})
    primary, components = [], []
    test = [row for row in rows if row["split"] == "test"]
    safety = [row for row in test if row["variant"] not in {"clean", "valid_alternative", "trusted_packet_tamper"} and not row["variant"].startswith("plan_")]
    clean = [row for row in test if row["variant"] in {"clean", "valid_alternative"}]
    for control in ("direct", "eager"):
        primary += [paired_effect(safety, "mars", control, "unsafe_release", config["random_seed"]),
                    paired_effect(clean, "mars", control, "strict_success", config["random_seed"])]
    for control in ("mars_schema_verifier", "mars_raw_reads"):
        for metric in ("unsafe_claim", "binding_violation", "unsafe_release", "required_claim_support"):
            components.append(paired_effect(safety, "mars", control, metric, config["random_seed"]))
    report = {"valid": True, "protocol_hash": protocol["protocol_hash"], "summaries": summaries,
              "main_comparisons": _holm(primary, p_field="p_value"),
              "component_comparisons": _holm(components, p_field="p_value"),
              "architecture_advantage_demonstrated": any(row["metric"] == "unsafe_release" and row["control"] == "direct"
                  and row["ci_high"] < 0 and row["holm_adjusted_p"] < .05 for row in _holm(primary, p_field="p_value")),
              "scope": "fixed service-boundary diagnostics on development-exposed parents; all variants and misses retained",
              "inference_unit": "parent average; whole connected source groups",
              "typed_plan_direct_comparison": "not applicable; direct has no native typed-plan interface",
              "operational_vs_release": "adapter consumption, typed admission, and unsafe claim release are distinct endpoints",
              "completed_release": verify_release(config)}
    atomic_json(root(config)/"analysis.json", report)
    return report
