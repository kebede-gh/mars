"""The five preserved public predicates over delivered observations."""
from copy import deepcopy
from math import isfinite
from mars.app.schemas.service_composition import stable_hash
from mars.app.graph.nodes_supervisor import FAMILY_OPERATIONS
from mars.app.tools.analytical_rules import packet_evidence_gaps, _packet_rule_observation, invalid_numeric_fields
from mars.app.tools.evidence_scope import citation_witnesses, source_records, row_refs, observation_refs, resolve_alias
from mars.app.tools.explanations import missing_description, transfer_gap_context


def resolver_node(packet, chain_outputs, *, force_gap=False):
    spec = packet.task_spec
    _, concept, key = FAMILY_OPERATIONS[spec.task_family.value]
    data = packet.evidence_packet
    chain_validation = {role: deepcopy(output["endpoint_validation"]) for role, output in chain_outputs.items()}
    observation = deepcopy((data.get("task_evidence") or {}).get(key) or {})
    gaps = packet_evidence_gaps({"task_spec": spec.model_dump(mode="json"), "evidence_packet": data})
    gaps += ["task_evidence."+key+"."+name for name in invalid_numeric_fields(observation)]
    state = {"task_spec": spec.model_dump(mode="json"), "evidence_packet": data}
    if gaps or force_gap:
        gap_fields = sorted(set(gaps or ["resolver.output"]))
        description = missing_description(gap_fields, data)
        context = {}
        if key == "transfer_consistency":
            description, context = transfer_gap_context(gap_fields, data, spec.thresholds)
        return {"concept": "evidence_insufficiency", "value": None, "gaps": sorted(set(gaps or ["resolver.output"])),
                "observation": observation, "evidence_refs": sorted(citation_witnesses(data)),
                "operands_hash": stable_hash(observation), "chain_validation": chain_validation,
                "gap_description": description, "available_context": context,
                "thresholds": dict(spec.thresholds)}
    result = _packet_rule_observation(state, spec)
    if result is None:
        raise RuntimeError("the supplied predicate has no executable observation")
    # The frozen TaskSpec can carry a folded legacy Solana alias. Compare only
    # against a unique exact identity in this packet, preserving the packet.
    memberships = []
    if spec.task_family.value == "bridge_transaction_association":
        targets = [spec.target_tx_pairs[0].left, spec.target_tx_pairs[0].right] if spec.target_tx_pairs else spec.target_transactions
        refs = {ref for row in source_records(data) for ref in row_refs(row)}
        if len(targets) != 2 or any(resolve_alias(target, refs) is None for target in targets):
            return {"concept": "evidence_insufficiency", "value": None,
                    "gaps": ["association.unique_packet_identities"], "observation": observation,
                    "evidence_refs": sorted(citation_witnesses(data)), "operands_hash": stable_hash(observation),
                    "chain_validation": chain_validation, "thresholds": dict(spec.thresholds),
                    "gap_description": "the unique identities of the two queried transactions"}
        left, right = (resolve_alias(target, refs) for target in targets)
        result["accepted"] = any(
            resolve_alias(str(row.get("source_tx_uid") or ""), refs) == left
            and resolve_alias(str(row.get("destination_tx_uid") or ""), refs) == right
            for row in source_records(data))
        for target in (left, right):
            episodes = sorted({str(row.get("episode_id") or row.get("source_row_id")) for row in source_records(data)
                               if target in {row.get("source_tx_uid"), row.get("destination_tx_uid")}})
            memberships.append({"transaction": target, "recorded_episodes": episodes})
    refs = observation_refs(observation)
    if key != "activity_shift":
        refs.update(ref for row in source_records(data) for ref in row_refs(row))
    return {"concept": concept, "value": bool(result["accepted"]), "gaps": [], "observation": observation,
            "decision_margin": result["decision_margin"], "evidence_refs": sorted(refs),
            "operands_hash": stable_hash(observation), "chain_validation": chain_validation,
            "thresholds": dict(spec.thresholds), "association_memberships": memberships}
