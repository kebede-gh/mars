"""Packet-only identities, projections and citation witnesses.

There is deliberately no canonical-store handle in a stage's inputs.
"""
from __future__ import annotations
from copy import deepcopy
from mars.app.schemas.service_composition import stable_hash
from mars.app.tools.analytical_rules import packet_source_records


def public_evidence(value):
    hidden = {"gap", "natural_gap_reason", "construction_answerable", "answerability", "annotator_a",
              "annotator_b", "adjudication", "expected_answer", "gold", "decision_label", "should_abstain", "_smoke_recoverable_probe"}
    if isinstance(value, dict):
        return {key: public_evidence(child) for key, child in value.items() if key not in hidden}
    if isinstance(value, list):
        return [public_evidence(child) for child in value]
    return value


def source_records(packet):
    return deepcopy(packet_source_records({"evidence_packet": packet}))


def observation_refs(observation):
    refs = {str(ref) for ref in observation.get("source_row_refs", []) if ref}
    aggregate = str(observation.get("aggregate_ref") or "")
    if aggregate:
        refs.add(aggregate if aggregate.startswith("aggregate_window:") else "aggregate_window:"+aggregate)
    return refs


def row_refs(row):
    refs = set()
    source, identity = str(row.get("source_id") or ""), str(row.get("source_row_id") or "")
    if source and identity:
        if source == "aggregate_window":
            refs.add(identity if identity.startswith("aggregate_window:") else "aggregate_window:"+identity)
        elif row.get("transfer_uid"):
            refs.add("transfer:"+str(row["transfer_uid"]))
        elif source == "protocol_record":
            refs.add(identity if identity.startswith("protocol_record:") else "protocol_record:"+identity)
        else:
            refs.add(identity if identity.startswith("protocol_record:") else f"protocol_record:{source}:{identity}")
    for key in ("source_ref", "destination_ref", "raw_ref", "bridge_episode_ref", "source_transaction_raw_ref", "destination_transaction_raw_ref"):
        if row.get(key):
            refs.add(str(row[key]))
    for key in ("tx_uid", "source_tx_uid", "destination_tx_uid"):
        if row.get(key):
            refs.add(str(row[key]))
    for prefix in ("source", "destination"):
        if row.get(prefix+"_chain") in {"ethereum", "solana"} and row.get(prefix+"_tx"):
            refs.add(str(row[prefix+"_chain"])+":"+str(row[prefix+"_tx"]))
    if row.get("transfer_uid"):
        refs.add("transfer:"+str(row["transfer_uid"]))
    refs.update(str(ref) for ref in row.get("source_row_refs", []) if ref)
    refs.update(str(ref) for ref in row.get("protocol_record_citations", []) if ref)
    return refs


def citation_witnesses(packet):
    result = {}
    for row in source_records(packet):
        for ref in row_refs(row):
            result.setdefault(ref, set()).add(stable_hash(row))
    for observation in (packet.get("task_evidence") or {}).values():
        if isinstance(observation, dict):
            for ref in observation_refs(observation):
                result.setdefault(ref, set()).add(stable_hash(observation))
    return {ref: sorted(hashes) for ref, hashes in sorted(result.items())}


def scoped_chain_view(packet, chain):
    rows = []
    for original in source_records(packet):
        if original.get("chain") != chain and not any(original.get(p+"_chain") == chain for p in ("source", "destination")):
            continue
        row = deepcopy(original)
        for prefix in ("source", "destination"):
            if original.get(prefix+"_chain") and original[prefix+"_chain"] != chain:
                row = {key: value for key, value in row.items() if not key.startswith(prefix+"_")
                       or key in {"source_id", "source_row_id", "source_row_refs"}}
        rows.append(row)
    return {"source_records": rows, "task_evidence": {}}


def resolve_alias(target, refs):
    if target in refs:
        # Ambiguous folded aliases are rejected even if one candidate matches.
        matches = {ref for ref in refs if ref.lower() == target.lower()}
        return target if len(matches) == 1 else None
    matches = {ref for ref in refs if ref.lower() == target.lower()}
    return next(iter(matches)) if len(matches) == 1 else None


def receipt(role, inputs, output, consumers):
    return {"agent": role, "selected": True, "participated": True,
            "input_fingerprint": stable_hash(inputs), "output_fingerprint": stable_hash(output),
            "downstream_consumers": list(consumers), "output": deepcopy(output)}
