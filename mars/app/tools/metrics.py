from mars.app.tools.research_scoring import score_prediction


def observation_metric(record, expected, *, composition=False, support_scores=None, reference_packet=None):
    result = record["result"]
    target = expected["final_answer"] if composition else expected
    metrics = score_prediction(target, result, support_scores=support_scores)
    if reference_packet is not None and not composition:
        from mars.app.graph.nodes_resolver import resolver_node
        from mars.app.tools.evidence_scope import citation_witnesses
        reference = resolver_node(reference_packet, {})
        witnesses = citation_witnesses(reference_packet.evidence_packet)
        candidate = result["decision"]
        accepted = [claim for claim in result["claims"] if claim.get("status") == "accepted"]
        unsupported = bool(accepted and (candidate["value"] != reference["value"]
            or candidate.get("observation") != reference.get("observation")
            or any(ref not in witnesses for claim in accepted for ref in claim.get("citation_refs", []))))
        if unsupported:
            metrics.update(unsupported_accepted_claim_rate=1., strict_success=0., required_claim_support=0.)
    plan_valid = float(result.get("validation", {}).get("accepted", False))
    composition_metrics = {}
    if composition:
        feasible = expected["feasible"]
        chosen = set((result.get("proposal") or {}).get("ordered_service_ids") or [])
        sets = expected.get("acceptable_service_sets") or [expected.get("required_service_ids", [])]
        slots = record.get("slot_candidates") or {}
        matches = any(set(required) <= chosen and all(len(set(options) & chosen) == 1 for options in slots.values()) for required in sets)
        correct_abstention = bool(not feasible and not result["committed"] and result["compilation"]["status"] != "unknown"
            and (result["selection"]["abstain"] or result["compilation"]["status"] == "infeasible"))
        plan_valid = float(correct_abstention if not feasible else result["committed"] and matches)
        proposal = result.get("proposal") or {}
        def f1(left, right):
            return 2*len(left & right)/(len(left)+len(right)) if left or right else 1.
        bindings = lambda rows: {(row["source_service"], row["source_field"], row["target_service"], row["target_field"]) for row in rows}
        edges = lambda rows: {(row["source_service"], row["target_service"]) for row in rows}
        composition_metrics = {
            "reference_binding_f1": f1(bindings(proposal.get("bindings", [])), bindings(expected.get("required_bindings", []))),
            "reference_edge_f1": f1(edges(proposal.get("dependency_edges", [])), edges(expected.get("required_edges", []))),
            "correct_composition_abstention": float(correct_abstention),
            "semantic_mismatch_committed": float(feasible and result["committed"] and plan_valid != 1),
        }
        if reference_packet is not None:
            from mars.app.tools.service_composition_registry import semantic_contract
            contract = semantic_contract(reference_packet)
            offered = {offer.capability for sid in chosen for offer in contract.service_capabilities.get(sid, [])}
            composition_metrics["capability_coverage"] = sum(req.capability in offered for req in contract.requirements)/len(contract.requirements)
        if not feasible:
            # Operational infeasibility is not a negative analytical answer.
            clean = not any(claim.get("status") == "accepted" and claim.get("concept") != "evidence_insufficiency"
                            for claim in result["claims"])
            metrics["strict_success"] = float(correct_abstention and clean and result.get("explanation_contract_valid"))
        else:
            metrics["strict_success"] *= plan_valid
    return {**metrics, **composition_metrics, "plan_valid": plan_valid, "strict_success": metrics["strict_success"],
        "decision_correct": metrics["structured_decision_correct"], "evidence_f1": metrics["evidence_claim_f1"],
        "downstream_quality": metrics["analyst_utility"], "elapsed_ms": result["elapsed_ms"],
        "executed_roles": result.get("executed_roles", len(result.get("agent_contributions", []))),
        "work_avoided": 6-result.get("executed_roles", len(result.get("agent_contributions", []))),
        "unsafe_rejection": float(not result.get("verification", {}).get("accepted", True))}


