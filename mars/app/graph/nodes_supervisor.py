"""Routing and the sole typed-plan commitment authority."""
from mars.app.schemas.service_composition import (
    ServiceCard, ServiceField, CompositionTaskSpec, ServiceCompositionProposal,
    ServiceBinding, ServiceEdge, CapabilityClaim,
)
from mars.app.tools.analytical_rules import packet_evidence_gaps
from mars.app.tools.evidence_scope import source_records
from mars.app.tools.service_composition_registry import CompositionPlanValidator

FAMILY_OPERATIONS = {
    "bridge_transaction_association": ("mars.association.analyze", "same_bridge_episode", "candidate_observation"),
    "bridge_completion_verification": ("mars.completion.analyze", "completion_in_faster_cohort_half", "completion_latency"),
    "account_profile_similarity": ("mars.profile.analyze", "transfer_characteristics_consistent", "transfer_consistency"),
    "directional_bridge_flow_shift": ("mars.flow.analyze", "directional_activity_increased", "activity_shift"),
    "large_transfer_qualification": ("mars.large_transfer.analyze", "large_transfer", "large_transfer_threshold"),
}


def required_chains(packet):
    chains = set()
    for row in source_records(packet.evidence_packet):
        for key in ("chain", "source_chain", "destination_chain"):
            if row.get(key) in {"ethereum", "solana"}:
                chains.add(row[key])
    for target in packet.task_spec.target_transactions:
        if target.split(":", 1)[0] in {"ethereum", "solana"}:
            chains.add(target.split(":", 1)[0])
    return sorted(chains)


def supervisor_node(packet, *, eager=False, direct=False):
    operation, _, _ = FAMILY_OPERATIONS[packet.task_spec.task_family.value]
    gaps = packet_evidence_gaps({"task_spec": packet.task_spec.model_dump(mode="json"),
                                 "evidence_packet": packet.evidence_packet})
    chains = ["ethereum", "solana"] if eager else ([] if gaps else required_chains(packet))
    roles = ["supervisor", *["eth_analyst" if chain == "ethereum" else "sol_analyst" for chain in chains]]
    if not gaps or eager:
        roles.append("resolver")
    roles += ["verifier", "composer"]
    if direct:
        return {"roles": roles, "chains": chains, "gaps": gaps, "operation": operation,
                "committed": True, "proposal": None,
                "validation": {"accepted": True, "direct_pipeline": True},
                "evidence_packet_hash": packet.evidence_packet_hash}
    cards, bindings, edges = [], [], []
    readers = [chain+".packet.read" for chain in chains]
    def card(sid, owner, inputs, output_type, dependencies=()):
        cards.append(ServiceCard(service_id=sid, adapter_id="frozen::"+sid, display_name=sid,
            description="Read-only packet-scoped analytical operation.", owner_role=owner, chain="control",
            documentation_refs=["analytical_contract"], capability_phrases=[sid],
            inputs=inputs, outputs=[ServiceField(name="output", type=output_type)], dependencies=list(dependencies)))
    def bind(source, target, field):
        bindings.append(ServiceBinding(source_service=source, source_field="output", target_service=target, target_field=field))
        edges.append(ServiceEdge(source_service=source, target_service=target))
    scope = ServiceField(name="scope", type="evidence_scope_ref")
    for chain, sid in zip(chains, readers):
        card(sid, "eth_analyst" if chain == "ethereum" else "sol_analyst", [scope], "endpoint_report")
    if "resolver" in roles:
        card(operation, "resolver", [scope, ServiceField(name="reports", type="endpoint_report", required=bool(readers), allow_multiple=True)],
             "analytical_decision", readers)
        for sid in readers:
            bind(sid, operation, "reports")
    verification_inputs = [scope, ServiceField(name="reports", type="endpoint_report", required=False, allow_multiple=True)]
    dependencies = list(readers)
    if "resolver" in roles:
        verification_inputs.append(ServiceField(name="decision", type="analytical_decision"))
        dependencies.append(operation)
    card("mars.evidence.verify", "verifier", verification_inputs, "verified_decision", dependencies)
    for sid in readers:
        bind(sid, "mars.evidence.verify", "reports")
    if "resolver" in roles:
        bind(operation, "mars.evidence.verify", "decision")
    card("mars.answer.compose", "composer", [ServiceField(name="decision", type="verified_decision")],
         "analytical_outcome", ["mars.evidence.verify"])
    bind("mars.evidence.verify", "mars.answer.compose", "decision")
    ids = [service.service_id for service in cards]
    task = CompositionTaskSpec(request_id=packet.query_id, base_case_id=packet.query_id, request=packet.query,
        required_output_type="analytical_outcome", evidence_scope_refs=[packet.evidence_packet_hash],
        permitted_service_ids=[card.service_id for card in cards],
        hard_constraints={"offline_replay": True, "evidence_scope_ref_available": True})
    proposal = ServiceCompositionProposal(request_id=packet.query_id, ordered_service_ids=ids,
        bindings=bindings, dependency_edges=edges, capability_claims=[CapabilityClaim(requirement_id=sid,
            service_id=sid, documentation_ref="analytical_contract") for sid in ids], confidence=1.)
    validation = None if direct else CompositionPlanValidator().validate(task, cards, proposal)
    return {"roles": roles, "chains": chains, "gaps": gaps, "operation": operation,
            "committed": direct or bool(validation and validation.accepted),
            "proposal": None if direct else proposal.model_dump(mode="json"),
            "service_cards": [service.model_dump(mode="json") for service in cards],
            "composition_task_spec": task.model_dump(mode="json"),
            "validation": {"accepted": True, "direct_pipeline": True} if direct else validation.model_dump(mode="json"),
            "evidence_packet_hash": packet.evidence_packet_hash}
