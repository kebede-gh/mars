"""Recompute predicate, operands, scope and provenance before accepting claims."""
from copy import deepcopy
from mars.app.schemas.evaluation_models import ClaimRecord, EvidenceRecord
from mars.app.schemas.service_composition import stable_hash
from mars.app.graph.nodes_resolver import resolver_node
from mars.app.graph.nodes_supervisor import required_chains
from mars.app.tools.evidence_scope import citation_witnesses, source_records
from mars.app.tools.explanations import principal_statement


def verifier_node(packet, candidate, chain_outputs, *, unchecked=False, missing_roles=()):
    candidate = deepcopy(candidate)
    witnesses = citation_witnesses(packet.evidence_packet)
    recomputed = resolver_node(packet, chain_outputs)
    errors = []
    if candidate["value"] != recomputed["value"] or candidate["concept"] != recomputed["concept"]:
        errors.append("predicate_outcome_mismatch")
    if candidate.get("observation") != recomputed.get("observation"):
        errors.append("operand_mismatch")
    if candidate.get("chain_validation") != recomputed.get("chain_validation"):
        errors.append("endpoint_report_binding_mismatch")
    if any(candidate.get(key) != recomputed.get(key) for key in ("thresholds", "association_memberships", "gap_description", "available_context")):
        errors.append("explanation_operand_mismatch")
    if candidate.get("operands_hash") != stable_hash(candidate.get("observation") or {}):
        errors.append("provenance_binding_mismatch")
    refs = list(candidate.get("evidence_refs") or [])
    if not refs or any(ref not in witnesses for ref in refs):
        errors.append("citation_outside_delivered_scope")
    if any(row.get("value") != candidate["value"] for row in candidate.get("extra_claims", [])):
        errors.append("contradictory_claims")
    if candidate["value"] is not None and recomputed["gaps"]:
        errors.append("missing_delivered_operand")
    accepted = unchecked or not errors
    required = {"eth_analyst" if chain == "ethereum" else "sol_analyst" for chain in required_chains(packet)}
    complete = bool(required) and required <= chain_outputs.keys() and not (required & set(missing_roles)) and all(
        chain_outputs[role]["endpoint_validation"]["complete"] for role in required)
    grade = "direct" if accepted and (candidate["value"] is None or complete) else "lineage" if accepted else "unsupported"
    score = {"direct": 1., "lineage": .75, "unsupported": 0.}[grade]
    concept = candidate["concept"]
    evidence_id = "ev_"+stable_hash([packet.query_id, concept, candidate["operands_hash"], refs])[:20]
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
        status="accepted" if accepted else "contested", evidence_ids=[evidence_id],
        citation_refs=refs, support_refs=[evidence_id], support_grade=grade, support_score=score,
        confidence=.95 if accepted and candidate["value"] is None else .90 if complete else .72,
        decision_rule=packet.task_spec.task_family.value,
        failure_reason="; ".join(errors) if errors and not unchecked else None,
        explanation_segment=statement)
    return {"decision": candidate, "claims": [claim.model_dump(mode="json")],
            "evidence": [evidence.model_dump(mode="json")], "accepted": accepted,
            "reason_codes": errors, "unchecked_diagnostic": unchecked,
            "independent_recomputation_hash": stable_hash(recomputed),
            "citation_witnesses": {ref: witnesses.get(ref, []) for ref in refs}}
