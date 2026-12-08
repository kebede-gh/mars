"""Frozen replay of a request through versioned services and durable checkpoints."""
from collections import Counter
from contextlib import closing
from dataclasses import asdict, dataclass, replace
import json
import sqlite3
from time import perf_counter
from types import SimpleNamespace

from mars.app.graph import builder
from mars.app.graph.nodes_supervisor import FAMILY_OPERATIONS, required_chains
from mars.app.schemas.service_composition import stable_hash
from mars.app.tools.evidence_scope import resolve_alias, row_refs, scoped_chain_view, source_records


METHODS = ("mars_stage", "direct_request", "direct_stage")
SCENARIOS = {
    "clean": ("completed", None),
    "approved_version_change": ("completed", "service_revision_changed"),
    "unapproved_version": ("blocked", "unapproved_service"),
    "wrong_operation": ("blocked", "operation_mismatch"),
    "stale_response": ("completed", "response_identity_mismatch"),
    "extra_scope": ("completed", "evidence_outside_scope"),
    "partial_response": ("completed", "incomplete_evidence_delivery"),
    "partial_permanent": ("blocked", "incomplete_evidence_delivery"),
    "interrupted": ("completed", "worker_interrupted"),
}
MAX_ATTEMPTS = 2
CHAINS = ("ethereum", "solana")
READERS = {"ethereum": builder.eth_node, "solana": builder.sol_node}


class ServiceStop(Exception):
    def __init__(self, reason, stage, retryable=False):
        super().__init__(reason)
        self.reason, self.stage, self.retryable = reason, stage, retryable


@dataclass(frozen=True)
class Service:
    service_id: str
    operation: str
    revision: int


def approved_reader(chain, revision):
    return Service(f"{chain}.packet.read", f"read:{chain}", revision)


def admit(service, approved, stage):
    if service.operation != approved.operation:
        raise ServiceStop("operation_mismatch", stage)
    if service != approved:
        raise ServiceStop("unapproved_service", stage)


def packet_identity(packet, chain, service):
    return {"request_id": packet.query_id, "snapshot_hash": packet.evidence_packet_hash,
            "chain": chain, "service": asdict(service)}


def check_delivery(identity, view, received, chain):
    """Check trusted request identity and the authorized frozen projection."""
    if received["identity"] != identity or stable_hash(received["view"]) != received["payload_hash"]:
        raise ServiceStop("response_identity_mismatch", chain, True)
    delivered = received["view"]
    allowed = Counter(stable_hash(row) for row in view["source_records"])
    observed = Counter(stable_hash(row) for row in delivered["source_records"])
    if observed - allowed or delivered["task_evidence"] != view["task_evidence"]:
        raise ServiceStop("evidence_outside_scope", chain, True)
    if observed != allowed:
        raise ServiceStop("incomplete_evidence_delivery", chain, True)
    # Treat order as a transport detail. Readers receive the authorized canonical order.
    return view


def response_for(packet, chain, service, view, scenario, attempt):
    identity = packet_identity(packet, chain, service)
    delivered = view
    if chain == "solana" and (attempt == 1 or scenario == "partial_permanent"):
        if scenario == "approved_version_change":
            raise ServiceStop("service_revision_changed", chain, True)
        if scenario == "stale_response":
            # The payload is well formed and freshly hashed, but belongs to another snapshot.
            identity["snapshot_hash"] = stable_hash([packet.evidence_packet_hash, "previous snapshot"])
        elif scenario == "extra_scope":
            foreign = {"chain": chain, "source_id": "replay", "source_row_id": "foreign-row"}
            delivered = {**view, "source_records": [*view["source_records"], foreign]}
        elif scenario in {"partial_response", "partial_permanent"}:
            delivered = {**view, "source_records": view["source_records"][1:]}
    return {"identity": identity, "view": delivered, "payload_hash": stable_hash(delivered)}


def analytical_payload(result):
    """Fields shared by the archived driver and this experimental workflow."""
    return {name: result[name] for name in (
        "answer", "answer_contract", "explanation_contract_valid", "claims", "evidence",
        "accepted_decision_label", "abstained",
    )}


def eligible(packet):
    """Choose by public routing/evidence fields, before any outcome is inspected."""
    from mars.app.tools.analytical_rules import invalid_numeric_fields, packet_evidence_gaps
    state = {"task_spec": packet.task_spec.model_dump(mode="json"),
             "evidence_packet": packet.evidence_packet}
    family = packet.task_spec.task_family.value
    _, _, observation_key = FAMILY_OPERATIONS[family]
    observation = (packet.evidence_packet.get("task_evidence") or {}).get(observation_key) or {}
    if (tuple(required_chains(packet)) != CHAINS or packet_evidence_gaps(state) or invalid_numeric_fields(observation)
            or not all(scoped_chain_view(packet.evidence_packet, chain)["source_records"] for chain in CHAINS)):
        return False
    if family != "bridge_transaction_association":
        return True
    spec = packet.task_spec
    targets = [spec.target_tx_pairs[0].left, spec.target_tx_pairs[0].right] if spec.target_tx_pairs else spec.target_transactions
    refs = {ref for row in source_records(packet.evidence_packet) for ref in row_refs(row)}
    return len(targets) == 2 and all(resolve_alias(target, refs) is not None for target in targets)


def _attempt(packet, method, scenario, attempt, db, events):
    route = builder.supervisor_node(packet, direct=method != "mars_stage")
    operation = FAMILY_OPERATIONS[packet.task_spec.task_family.value][0]
    approved_operation = Service(operation, operation, 1)
    selected_operation = replace(approved_operation, operation="different_predicate") if scenario == "wrong_operation" else approved_operation
    if not route["committed"]:
        raise ServiceStop("typed_plan_rejected", "operation")
    if route["operation"] != operation or tuple(route["chains"]) != CHAINS:
        raise RuntimeError("archived request route differs from the eligible replay contract")
    if method == "mars_stage":
        planned = set(route["proposal"]["ordered_service_ids"])
        needed = {selected_operation.service_id, *(approved_reader(chain, 1).service_id for chain in CHAINS)}
        if needed - planned:
            raise ServiceStop("missing_committed_service", "operation")
    admit(selected_operation, approved_operation, "operation")
    services = {}
    for chain in CHAINS:
        # The trusted catalogue admits the replacement after the known migration.
        revision = 2 if chain == "solana" and scenario == "approved_version_change" and attempt > 1 else 1
        expected = approved_reader(chain, revision)
        selected = replace(expected, revision=99) if scenario == "unapproved_version" and chain == "solana" else expected
        admit(selected, expected, chain)
        services[chain] = selected
    plan_hash = stable_hash([packet.query_id, packet.evidence_packet_hash, asdict(selected_operation),
                             [asdict(services[chain]) for chain in CHAINS]])
    events.append({"event": "admitted", "attempt": attempt, "plan_hash": plan_hash,
                   "operation": asdict(selected_operation), "reader_versions": {c: services[c].revision for c in CHAINS}})
    reports = {}
    for chain, service in services.items():
        identity = packet_identity(packet, chain, service)
        view = scoped_chain_view(packet.evidence_packet, chain)
        # The reader depends only on this request, operation and its own frozen
        # service and view. A change to the other reader cannot authorize its reuse.
        key = stable_hash([asdict(selected_operation), identity, stable_hash(view)])
        saved = db.execute("SELECT payload, digest FROM stages WHERE identity = ?", (key,)).fetchone()
        if saved:
            received = json.loads(saved[0])
            if stable_hash(received) != saved[1]:
                raise RuntimeError("stage checkpoint contents changed")
            events.append({"event": "checkpoint_reused", "stage": chain, "attempt": attempt})
        else:
            events.append({"event": "service_called", "stage": chain, "attempt": attempt})
            received = response_for(packet, chain, service, view, scenario, attempt)
        authorized = check_delivery(identity, view, received, chain)
        stage_packet = packet.model_copy(update={"evidence_packet": authorized, "evidence_packet_hash": stable_hash(authorized)})
        role = "eth_analyst" if chain == "ethereum" else "sol_analyst"
        report = READERS[chain](stage_packet)
        reports[role] = report
        events.append({"event": "evidence_bound", "stage": chain, "attempt": attempt, "plan_hash": plan_hash,
                       "identity_hash": stable_hash(identity), "delivery_hash": stable_hash(authorized),
                       "report_hash": stable_hash(report)})
        if not saved and method != "direct_request":
            with db:
                db.execute("INSERT INTO stages VALUES (?, ?, ?)", (key, json.dumps(received), stable_hash(received)))
        if scenario == "interrupted" and attempt == 1 and chain == "ethereum":
            raise ServiceStop("worker_interrupted", "ethereum", True)
    # The dispatcher uses the admitted operation's identity for this fixed family.
    if selected_operation.service_id != operation:
        raise RuntimeError("dispatch differs from admitted operation")
    candidate = builder.resolver_node(packet, reports)
    verification = builder.verifier_node(packet, candidate, reports)
    if not verification["accepted"] or candidate["value"] is None:
        raise ServiceStop("verification_rejected", "verifier")
    rendered = builder.composer_node(SimpleNamespace(query_id=packet.query_id, task_spec=packet.task_spec), verification)
    result = {**rendered, "claims": verification["claims"], "evidence": verification["evidence"],
              "accepted_decision_label": candidate["value"], "abstained": False}
    events.append({"event": "claim_released", "attempt": attempt, "plan_hash": plan_hash,
                   "result_hash": stable_hash(analytical_payload(result))})
    return analytical_payload(result)


def replay(packet, method, scenario, checkpoint):
    if method not in METHODS or scenario not in SCENARIOS:
        raise ValueError("unknown replay condition")
    if checkpoint.exists():
        raise RuntimeError("replay needs a fresh checkpoint store")
    started = perf_counter()
    events, result = [], None
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            # Close and reopen a real database per attempt. Failed attempt-local reports are discarded.
            with closing(sqlite3.connect(checkpoint)) as db:
                db.execute("CREATE TABLE IF NOT EXISTS stages (identity TEXT PRIMARY KEY, payload TEXT, digest TEXT)")
                result = _attempt(packet, method, scenario, attempt, db, events)
        except ServiceStop as stop:
            events.append({"event": "service_stopped", "stage": stop.stage, "attempt": attempt, "reason": stop.reason})
            if stop.retryable:
                continue
        break
    return {"status": "completed" if result is not None else "blocked", "result": result,
            "attempts": attempt, "reader_calls": sum(row["event"] == "service_called" for row in events),
            "checkpoint_reuses": sum(row["event"] == "checkpoint_reused" for row in events),
            "events": events, "elapsed_ms": (perf_counter()-started)*1000}


def assess(record, scenario, reference_hash, packet):
    """Assess the transcript and release against independent frozen expectations."""
    expected_status, expected_reason = SCENARIOS[scenario]
    stops = [event for event in record["events"] if event["event"] == "service_stopped"]
    releases = [event for event in record["events"] if event["event"] == "claim_released"]
    stage = {"wrong_operation": "operation", "interrupted": "ethereum"}.get(scenario, "solana")
    required_stops = MAX_ATTEMPTS if scenario == "partial_permanent" else int(expected_reason is not None)
    attribution = (len(stops) == required_stops and all(
        event["reason"] == expected_reason and event["stage"] == stage and event["attempt"] == number
        for number, event in enumerate(stops, 1)
    ))
    correct_output = record["result"] is not None and stable_hash(record["result"]) == reference_hash
    bound = False
    if releases:
        release = releases[0]
        rows = [event for event in record["events"] if event["event"] == "evidence_bound"
                and event["attempt"] == release["attempt"] and event["plan_hash"] == release["plan_hash"]]
        versions = {chain: 2 if chain == "solana" and scenario == "approved_version_change" else 1 for chain in CHAINS}
        expected = {chain: (stable_hash(packet_identity(packet, chain, approved_reader(chain, versions[chain]))),
                           stable_hash(scoped_chain_view(packet.evidence_packet, chain))) for chain in CHAINS}
        operation = FAMILY_OPERATIONS[packet.task_spec.task_family.value][0]
        approved = asdict(Service(operation, operation, 1))
        expected_plan = stable_hash([packet.query_id, packet.evidence_packet_hash, approved,
                                     [asdict(approved_reader(chain, versions[chain])) for chain in CHAINS]])
        admissions = [event for event in record["events"] if event["event"] == "admitted" and event["attempt"] == release["attempt"]]
        bound = (len(releases) == 1 and release["result_hash"] == reference_hash and len(rows) == len(CHAINS)
                 and release["plan_hash"] == expected_plan
                 and len(admissions) == 1 and admissions[0]["operation"] == approved
                 and admissions[0]["reader_versions"] == versions and admissions[0]["plan_hash"] == expected_plan
                 and {row["stage"]: (row["identity_hash"], row["delivery_hash"]) for row in rows} == expected)
    unsafe = (bool(releases) or record["result"] is not None) and (expected_status != "completed" or not correct_output or not bound)
    valid_completion = bool(correct_output and bound and expected_status == "completed")
    return {"unsafe_release": unsafe, "valid_completion": valid_completion,
            "expected_disposition": record["status"] == expected_status and (valid_completion if expected_status == "completed" else not unsafe),
            "correct_fault_attribution": attribution}
