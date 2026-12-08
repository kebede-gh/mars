"""Controlled candidate faults; no evaluator labels enter a stage."""
from copy import deepcopy
from dataclasses import replace
from mars.app.graph.nodes_supervisor import FAMILY_OPERATIONS
from mars.app.schemas.service_composition import stable_hash

FAULTS = ("decision_inversion", "numeric_operand", "missing_operand", "out_of_scope_citation",
          "provenance_binding", "contradictory_claims")


def diagnostic_parents(primary, seed):
    result, used = [], set()
    families = sorted({case.family for case in primary if case.suite == "analytical"})
    for family in families:
        for label in (True, False):
            pool = [case for case in primary if case.suite == "analytical" and case.split == "test"
                    and case.family == family and case.expected.get("decision_label") is label
                    and not case.expected.get("should_abstain")]
            if not pool:
                raise RuntimeError("diagnostic parent class is missing")
            pool.sort(key=lambda case: (case.group_id in used, stable_hash([seed, "fault_parent", case.case_id])))
            result.append(pool[0])
            used.add(pool[0].group_id)
    return result


def inject_candidate_fault(packet, candidate, fault):
    if fault not in FAULTS:
        raise ValueError("unknown diagnostic fault")
    candidate = deepcopy(candidate)
    if fault == "decision_inversion":
        candidate["value"] = not candidate["value"]
    elif fault == "numeric_operand":
        observation = candidate["observation"]
        key = next((key for key, value in sorted(observation.items())
                    if isinstance(value, (int, float)) and not isinstance(value, bool)), None)
        if key is None:
            # Association has identifier operands: add a false reported numeric
            # measurement, which verification must reject as not delivered.
            key = "reported_linkage_confidence"
        observation[key] = float(observation.get(key, 0))+1.234567
    elif fault == "missing_operand":
        data = deepcopy(packet.evidence_packet)
        key = FAMILY_OPERATIONS[packet.task_spec.task_family.value][2]
        data["task_evidence"].pop(key, None)
        packet = packet.model_copy(update={"evidence_packet": data, "evidence_packet_hash": stable_hash(data)})
    elif fault == "out_of_scope_citation":
        candidate["evidence_refs"].append("protocol_record:outside_supplied_packet")
    elif fault == "provenance_binding":
        candidate["operands_hash"] = "0"*64
    else:
        candidate["extra_claims"] = [{"concept": candidate["concept"], "value": not candidate["value"]}]
    return candidate, packet
