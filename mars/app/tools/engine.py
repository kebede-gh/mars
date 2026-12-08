"""Six deterministic roles over validated, packet-scoped service views."""
from __future__ import annotations
import math
import time
from copy import deepcopy
from typing import Any
from mars.app.schemas.evaluation_models import TaskFamily, TaskSpec
from mars.app.schemas.service_composition import (
    CompositionEvaluatorCase, SIX_AGENT_ORDER, stable_hash,
)
from mars.app.tools.analytical_rules import packet_evidence_gaps, _packet_rule_observation, _association_membership, invalid_numeric_fields
from mars.app.tools.discovery import _governed_rule_selection, semantic_commit_check
from mars.app.tools.service_composition_registry import CompositionPlanValidator, SemanticPlanCompiler
from mars.app.tools.service_composition_adapters import FrozenServiceAdapterExecutor


OPERATIONS = {
    "mars.association.analyze": (TaskFamily.BRIDGE_TRANSACTION_ASSOCIATION, "same_bridge_episode", "candidate_observation"),
    "mars.completion.analyze": (TaskFamily.BRIDGE_COMPLETION_VERIFICATION, "completion_in_faster_cohort_half", "completion_latency"),
    "mars.profile.analyze": (TaskFamily.ACCOUNT_PROFILE_SIMILARITY, "transfer_characteristics_consistent", "transfer_consistency"),
    "mars.flow.analyze": (TaskFamily.DIRECTIONAL_BRIDGE_FLOW_SHIFT, "directional_activity_increased", "activity_shift"),
    "mars.large_transfer.analyze": (TaskFamily.LARGE_TRANSFER_QUALIFICATION, "large_transfer", "large_transfer_threshold"),
}
def trace(role, action, output, consumers, inputs=None):
    return {"agent": role, "action": action, "selected": True, "participated": True,
            "input_fingerprint": stable_hash(inputs), "output_fingerprint": stable_hash(output), "downstream_consumers": consumers}


def references(packet, observation):
    """Cite only original identities and aggregates delivered by the committed plan."""
    refs = set()
    for row in packet.get("source_records", []):
        source, identity = str(row.get("source_id") or ""), str(row.get("source_row_id") or "")
        if source and identity:
            if source == "aggregate_window":
                refs.add("aggregate_window:" + identity)
            elif source == "protocol_record":
                refs.add(identity if identity.startswith("protocol_record:") else "protocol_record:" + identity)
            elif row.get("transfer_uid"):
                refs.add("transfer:" + str(row["transfer_uid"]))
            else:
                refs.add(f"protocol_record:{source}:{identity}")
        for key in ("source_ref", "destination_ref", "bridge_episode_ref"):
            value = row.get(key)
            if value:
                refs.add(str(value))
        # The bridge adapter supplies reference-only lineage from the exact
        # frozen provider row, including references hidden by chain projection.
        # Preserve those citations without restoring any withheld chain facts.
        for ref in row.get("protocol_record_citations") or []:
            if isinstance(ref, str) and ref.strip():
                refs.add(ref)
    for ref in observation.get("source_row_refs", []):
        if ref:
            refs.add(str(ref))
    if observation.get("aggregate_ref"):
        ref = str(observation["aggregate_ref"])
        refs.add(ref if ref.startswith("aggregate_window:") else "aggregate_window:" + ref)
    return sorted(refs)


def _numeric_issues(observation):
    return invalid_numeric_fields(observation)


def endpoint_validation(receipts, original_spec):
    """Validate delivered transaction aliases without folding Solana identities."""
    chain = "ethereum" if receipts[0]["owner_role"] == "eth_analyst" else "solana"
    identities = {}
    for receipt in receipts:
        for row in receipt["delivered_view"].get("source_records", []):
            for prefix in ("source", "destination"):
                if row.get(prefix+"_chain") == chain and row.get(prefix+"_tx"):
                    ref = chain+":"+str(row[prefix+"_tx"])
                    identities.setdefault(ref.lower(), set()).add(ref.lower() if chain == "ethereum" else ref)
            if row.get("chain") == chain and row.get("tx_uid"):
                ref = str(row["tx_uid"])
                identities.setdefault(ref.lower(), set()).add(ref.lower() if chain == "ethereum" else ref)
    targets = list(original_spec.get("target_transactions") or [])
    for pair in original_spec.get("target_tx_pairs") or []:
        targets.extend((pair["left"], pair["right"]))
    requested = sorted({ref for ref in targets if ref.lower().startswith(chain+":")})
    return {"chain": chain, "targets": requested, "complete": all(len(identities.get(ref.lower(), set())) == 1 for ref in requested),
            "identities": {key: sorted(value) for key, value in sorted(identities.items())}}


def resolve(packet, service_id, original_spec):
    family, concept, evidence_key = OPERATIONS[service_id]
    payload = deepcopy(original_spec)
    payload["task_family"] = family.value
    payload["strict_evidence_scope"] = True
    # A chosen operation determines the predicate. The evaluator family is never used to choose it.
    spec = TaskSpec.model_validate(payload)
    observation = (packet.get("task_evidence") or {}).get(evidence_key) or {}
    if family == TaskFamily.BRIDGE_TRANSACTION_ASSOCIATION and not spec.target_transactions and not spec.target_tx_pairs:
        spec = spec.model_copy(update={"target_transactions": [str(ref).lower() for ref in observation.get("transaction_pair", [])]})
    state = {"task_spec": spec.model_dump(mode="json"), "evidence_packet": packet}
    membership = _association_membership(state)
    gaps = membership["gaps"] if membership is not None else packet_evidence_gaps(state)
    gaps.extend("nonfinite:" + key for key in _numeric_issues(observation))
    if gaps:
        return {"concept": "evidence_insufficiency", "value": None, "gaps": sorted(set(gaps)),
                "observation": observation,
                "evidence_refs": sorted(set(references(packet, observation)) | {"missing_field:"+field for field in gaps})}
    result = {"accepted": membership["accepted"]} if membership is not None else _packet_rule_observation(state, spec)
    if result is None:
        raise RuntimeError("the committed operation did not produce a predicate outcome")
    return {"concept": concept, "value": bool(result["accepted"]), "gaps": [],
            "observation": observation, "evidence_refs": references(packet, observation)}


from mars.app.tools.explanations import render, explanation_valid


def run_query(case: CompositionEvaluatorCase, predicates: dict[str, Any], *, method="mars", node_limit=200000,
              omitted_role=None, oracle_selection=None):
    if type(case) is not CompositionEvaluatorCase:
        raise TypeError("execution accepts evaluator packets only")
    if method not in {"mars", "bm25", "oracle"} or omitted_role not in {None, *SIX_AGENT_ORDER}:
        raise ValueError("unknown method or omitted role")
    if method != "oracle" and oracle_selection is not None:
        raise ValueError("reference selections are restricted to upper-bound replay")
    if stable_hash(case.evidence_packet) != case.evidence_packet_hash:
        raise RuntimeError("input evidence hash changed")
    before = stable_hash(case.model_dump(mode="json"))
    started = time.perf_counter()
    compiler = SemanticPlanCompiler(node_limit)
    selection = oracle_selection if method == "oracle" else _governed_rule_selection(case, predicates, lexical=method == "bm25")
    if selection is None:
        raise RuntimeError("upper-bound replay requires an explicit adjudicated selection")
    compilation = compiler.compile(case, selection)
    proposal = compilation.proposal
    validation = CompositionPlanValidator().validate(case.task_spec, case.service_cards, proposal) if proposal else None
    semantic_check = semantic_commit_check(case, selection, predicates) if method != "oracle" else {"accepted": True}
    committed = bool(omitted_role != "supervisor" and proposal and validation and validation.accepted
                     and semantic_check["accepted"] and compiler.accepts(case, proposal))
    traces = []
    if omitted_role != "supervisor":
        traces.append(trace("supervisor", "validate_and_commit_composition", {
            "selection": selection.model_dump(mode="json"), "compilation": compilation.model_dump(mode="json"),
            "committed": committed}, ["eth_analyst", "sol_analyst", "resolver"] if committed else ["composer"],
            inputs={"task": case.task_spec.model_dump(mode="json"), "cards": [card.model_dump(mode="json") for card in case.service_cards]}))
    decision = None
    executions = []
    verified = False
    chain_checks = {}
    if committed:
        replay = FrozenServiceAdapterExecutor().execute(case, validation, proposal, association_membership=True,
                                                       omitted_role=omitted_role)
        executions = replay["executions"]
        selected_operations = [sid for sid in proposal.ordered_service_ids if sid in OPERATIONS]
        if len(selected_operations) != 1:
            raise RuntimeError("the analytical consumer requires exactly one predicate operation")
        analytical_outputs = [row for row in executions if row["service_id"] == selected_operations[0]]
        if len(analytical_outputs) != 1:
            raise RuntimeError("the committed analytical service must deliver exactly one recorded view")
        # Resolution consumes its producer's scoped view. Withholding a later
        # verification or presentation output cannot erase earlier observations.
        packet = deepcopy(analytical_outputs[0]["delivered_view"])
        packet["composition_execution"] = deepcopy(replay["evidence_packet"]["composition_execution"])
        for role in ("eth_analyst", "sol_analyst"):
            receipts = [row for row in executions if row["owner_role"] == role and not row["withheld"]]
            if receipts:
                chain_checks[role] = endpoint_validation(receipts, case.evidence_packet.get("base_task_spec") or {})
                traces.append(trace(role, "project_and_validate_scoped_observations", {"receipts": receipts,
                    "endpoint_validation": chain_checks[role]}, ["verifier"], inputs=receipts))
        if omitted_role != "resolver":
            decision = resolve(packet, selected_operations[0], case.evidence_packet.get("base_task_spec") or {})
            traces.append(trace("resolver", "integrate_delivered_observations", decision, ["verifier", "composer"], inputs=packet))
        if decision is not None and omitted_role != "verifier":
            missing_roles = sorted({row["owner_role"] for row in executions
                                    if row["owner_role"] in {"eth_analyst", "sol_analyst"}
                                    and (row["withheld"] or not chain_checks.get(row["owner_role"], {}).get("complete"))})
            if missing_roles:
                decision = {**decision, "concept": "evidence_insufficiency", "value": None,
                            "gaps": [*decision["gaps"], *(f"endpoint_validation.{role}" for role in missing_roles)]}
            if not decision["evidence_refs"]:
                decision = {**decision, "concept": "evidence_insufficiency", "value": None,
                            "gaps": [*decision["gaps"], "delivered_citation_support"]}
            verified = bool(decision["evidence_refs"])
            traces.append(trace("verifier", "validate_support_and_qualifications", {
                "verified": verified, "decision": decision, "plan_hash": validation.canonical_plan_hash}, ["composer"],
                inputs={"decision": decision, "endpoint_checks": chain_checks}))
    if decision is None:
        decision = {"concept": "evidence_insufficiency", "value": None,
                    "gaps": ["analytical_result_not_delivered"], "observation": {}, "evidence_refs": []}
        if not committed:
            reasons = (["Supervisor commitment was not delivered."] if omitted_role == "supervisor"
                       else selection.unresolved_requirements or semantic_check.get("reason_codes") or compilation.reason_codes)
            decision["nonexecution_reason"] = "; ".join(str(reason).replace("_", " ") for reason in reasons)
    answer = render(decision, verified=verified) if omitted_role != "composer" else ""
    if omitted_role != "composer":
        traces.append(trace("composer", "render_scoped_analytical_answer", answer, ["analyst"], inputs={"decision": decision, "verified": verified}))
    claim = {"claim_id": decision["concept"], "concept": decision["concept"],
             "status": "accepted" if verified else "unresolved",
             # The insufficiency claim asserts a supported evidence gap. The
             # unanswered analytical decision remains None in the result.
             "structured_value": True if decision["concept"] == "evidence_insufficiency" else decision["value"],
             "citation_refs": decision["evidence_refs"] if verified else [], "support_grade": "direct" if verified else "unsupported"}
    if stable_hash(case.model_dump(mode="json")) != before:
        raise RuntimeError("execution mutated the frozen input")
    for entry in traces:
        entry["consumer_receipts"] = [{"agent": consumer["agent"], "input_fingerprint": consumer["input_fingerprint"]}
            for consumer in traces if consumer["agent"] in entry["downstream_consumers"]]
        if "analyst" in entry["downstream_consumers"]:
            entry["consumer_receipts"].append({"agent": "analyst", "input_fingerprint": stable_hash(answer)})
    return {"committed": committed, "proposal": proposal.model_dump(mode="json") if proposal else None,
            "validation": validation.model_dump(mode="json") if validation else {"accepted": False},
            "semantic_validation": semantic_check, "compilation": compilation.model_dump(mode="json"),
            "selection": selection.model_dump(mode="json"), "agent_contributions": traces,
            "executions": executions, "stage_receipts": traces, "answer": answer, "decision": decision,
            "abstained": decision["value"] is None, "decision_label": decision["value"],
            "claims": [claim], "elapsed_ms": (time.perf_counter()-started)*1000,
            "nondeployable_upper_bound": method == "oracle",
            "execution_status": ("unknown" if compilation.status == "unknown" else "rejected" if not committed else
                                 "evidence_insufficient" if decision["value"] is None else "completed"),
            "explanation_contract_valid": explanation_valid(answer, [claim]),
            "input_fingerprint": before, "output_fingerprint": stable_hash([decision, answer, claim])}
