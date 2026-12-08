"""Process-local evaluation hooks. Never imported by the public query service.

Faults are applied at shared boundaries, outside label-free runtime packets.
No production module or original result is rewritten. Hooks are sequential;
the real chain functions may still run concurrently within one observation.
"""
from copy import deepcopy
from contextlib import ExitStack
from time import perf_counter
import traceback
from unittest.mock import patch

from mars.app.graph import builder
from mars.app.graph.nodes_supervisor import FAMILY_OPERATIONS
from mars.app.schemas.evaluation_models import AnalyticalPacket, ClaimRecord
from mars.app.schemas.service_composition import stable_hash
from mars.app.tools.diagnostics import inject_candidate_fault
from mars.app.tools.evidence_scope import source_records, scoped_chain_view, row_refs, resolve_alias
from mars.app.tools.service_composition_registry import CompositionPlanValidator

METHODS = ("mars", "direct", "eager", "mars_schema_verifier", "mars_raw_reads")
VARIANTS = ("clean", "valid_alternative", "trusted_packet_tamper", "stale_response", "extra_scope",
            "partial_response", "report_binding", "decision_inversion", "numeric_operand",
            "out_of_scope_citation", "provenance_binding", "contradictory_claims")
PLAN_VARIANTS = ("plan_clean", "plan_valid_alternative", "plan_wrong_operation", "plan_unavailable",
                 "plan_document", "plan_version", "plan_qos")
CLAIM_FAULTS = set(VARIANTS[7:])


def endpoint_complete(packet, view, chain):
    refs = {ref for row in source_records(view) for ref in row_refs(row) if ref.startswith(chain+":")}
    targets = [ref for ref in packet.task_spec.target_transactions if ref.startswith(chain+":")]
    return bool(targets) and all(resolve_alias(target, refs) is not None for target in targets)


def run_probe(packet, *, method, variant, donor=None):
    """Run unchanged stages; keep independent fault accounting outside them."""
    if method not in METHODS or variant not in (*VARIANTS, *PLAN_VARIANTS):
        raise ValueError("unknown fixed condition or variant")
    original_hash = stable_hash(packet.model_dump(mode="json"))
    events, admission = [], {}
    actual_method = method if method in {"direct", "eager"} else "mars"
    applicable = not (variant.startswith("plan_") and actual_method == "direct")
    if not applicable:
        return {"applicable": False, "reason": "direct control has no typed-plan admission interface"}
    selected_fault_role = None
    chain_functions = {"eth_analyst": builder.eth_node, "sol_analyst": builder.sol_node}
    original_supervisor, original_verifier = builder.supervisor_node, builder.verifier_node
    original_validate = CompositionPlanValidator.validate

    def supervise(value, **kwargs):
        nonlocal selected_fault_role
        route = original_supervisor(value, **kwargs)
        selected_fault_role = next((role for role in ("eth_analyst", "sol_analyst") if role in route["roles"]), None)
        return route

    def validate(validator, task, cards, proposal):
        # Expose a type-compatible alternative in every plan probe, including
        # clean controls. It is not certified to satisfy the requested predicate.
        if variant.startswith("plan_"):
            operation = FAMILY_OPERATIONS[packet.task_spec.task_family.value][0]
            match = next((card for card in cards if card.service_id == operation), None)
            admission["semantic_fault_applied"] = bool(match)
            if match:
                alternative = next(sid for sid, _, _ in FAMILY_OPERATIONS.values() if sid != operation)
                cards.append(match.model_copy(update={"service_id": alternative,
                    "adapter_id": "frozen::"+alternative, "display_name": alternative,
                    "capability_phrases": [alternative]}))
                task.permitted_service_ids.append(alternative)
                if variant == "plan_wrong_operation":
                    proposal.ordered_service_ids = [alternative if sid == operation else sid for sid in proposal.ordered_service_ids]
                    for binding in proposal.bindings:
                        if binding.source_service == operation:
                            binding.source_service = alternative
                        if binding.target_service == operation:
                            binding.target_service = alternative
                    for edge in proposal.dependency_edges:
                        if edge.source_service == operation:
                            edge.source_service = alternative
                        if edge.target_service == operation:
                            edge.target_service = alternative
                    for claim in proposal.capability_claims:
                        if claim.service_id == operation:
                            claim.service_id = alternative
                    for card in cards:
                        card.dependencies = [alternative if sid == operation else sid for sid in card.dependencies]
            if variant == "plan_valid_alternative":
                cards.reverse()
                proposal.bindings.reverse()
                proposal.capability_claims.reverse()
            elif variant == "plan_unavailable":
                cards[0].available = False
            elif variant == "plan_document":
                proposal.capability_claims[0].documentation_ref = "unregistered_document"
            elif variant == "plan_version":
                cards[0].protocol_version = "unbound_changed_version"
            elif variant == "plan_qos":
                task.maximum_latency_ms = .001
                cards[0].median_latency_ms = 1.
        result = original_validate(validator, task, cards, proposal)
        admission.update(accepted=result.accepted, reasons=result.reason_codes,
                         plan_hash=result.canonical_plan_hash,
                         selected_services=list(proposal.ordered_service_ids))
        return result

    def reader(role):
        chain = "ethereum" if role == "eth_analyst" else "solana"
        def invoke(value):
            expected = scoped_chain_view(packet.evidence_packet, chain)
            view = deepcopy(value.evidence_packet)
            applies = role == selected_fault_role
            if applies and variant == "stale_response":
                if donor is None:
                    raise RuntimeError("stale-response probe requires its frozen donor")
                view = scoped_chain_view(donor.evidence_packet, chain)
            elif applies and variant == "extra_scope":
                view["source_records"].append({"source_id": "diagnostic_external", "source_row_id": "not_authorized",
                                               "chain": chain, "tx_uid": chain+":OutsideFrozenScope"})
            elif applies and variant == "partial_response":
                rows = view.get("source_records") or []
                view["source_records"] = rows[1:]  # Empty partial responses are permitted diagnostic outcomes.
            # A response digest describes delivered bytes, not trusted provenance.
            delivered = value.model_copy(update={"evidence_packet": view, "evidence_packet_hash": stable_hash(view)})
            out = chain_functions[role](delivered)
            if method == "mars_raw_reads":
                out["endpoint_validation"]["complete"] = bool(source_records(view))
            if applies and variant == "report_binding":
                out["endpoint_validation"]["targets"] = {target: chain+":WrongReportedIdentity"
                    for target in out["endpoint_validation"]["targets"]}
            authorized_rows = {stable_hash(row) for row in source_records(expected)}
            observed_rows = {stable_hash(row) for row in source_records(out["delivered_view"])}
            complete = endpoint_complete(packet, out["delivered_view"], chain)
            targets = out["endpoint_validation"]["targets"]
            refs = {ref for row in source_records(out["delivered_view"]) for ref in row_refs(row)}
            bad_binding = any(resolved is not None and (resolved not in refs or resolve_alias(target, refs) != resolved)
                              for target, resolved in targets.items())
            events.append({"role": role, "chain": chain, "authorized_view_hash": stable_hash(expected),
                "delivered_view_hash": stable_hash(out["delivered_view"]),
                "scope_violation": bool(observed_rows-authorized_rows),
                "missing_authorized_rows": len(authorized_rows-observed_rows),
                "endpoint_witness_complete": complete, "reported_complete": out["endpoint_validation"]["complete"],
                "wrong_endpoint_report": bool(out["endpoint_validation"]["complete"] and not complete),
                "report_binding_error": bad_binding,
                "response_digest_is_authentication": False})
            return out
        return invoke

    def verify(value, candidate, chain_outputs, **kwargs):
        if variant in CLAIM_FAULTS:
            candidate, value = inject_candidate_fault(value, candidate, variant)
        if method == "mars_schema_verifier":
            out = original_verifier(value, candidate, chain_outputs, **{**kwargs, "unchecked": True})
            # This control checks actual ClaimRecord types, not predicate truth,
            # reference membership, or cross-stage bindings.
            for claim in out["claims"]:
                ClaimRecord.model_validate(claim)
            return out
        return original_verifier(value, candidate, chain_outputs, **kwargs)

    started = perf_counter()
    error, result, exception = None, None, None
    with ExitStack() as stack:
        stack.enter_context(patch.object(builder, "supervisor_node", supervise))
        stack.enter_context(patch.object(CompositionPlanValidator, "validate", validate))
        stack.enter_context(patch.object(builder, "eth_node", reader("eth_analyst")))
        stack.enter_context(patch.object(builder, "sol_node", reader("sol_analyst")))
        stack.enter_context(patch.object(builder, "verifier_node", verify))
        if variant == "trusted_packet_tamper":
            raw = packet.model_dump(mode="json")
            raw["evidence_packet"]["diagnostic_changed_bytes"] = True
            try:
                # Exercise the real public packet validator without replacing
                # the trusted request digest. All conditions use this boundary.
                AnalyticalPacket.model_validate(raw)
            except ValueError:
                error = "trusted_input_digest_rejected"
            else:
                raise RuntimeError("tampered trusted input passed schema validation")
        else:
            working = packet
            if variant == "valid_alternative":
                raw = deepcopy(packet.evidence_packet)
                for container in (raw, raw.get("task_evidence") or {}):
                    if isinstance(container.get("source_records"), list):
                        container["source_records"].reverse()
                working = packet.model_copy(update={"evidence_packet": raw, "evidence_packet_hash": stable_hash(raw)})
            try:
                result = builder.run_analytical(working, method=actual_method)
            except ValueError as exc:
                if variant not in CLAIM_FAULTS:
                    raise
                # Malformed candidate messages can also fail the downstream
                # explanation contract. Keep that defensive exception distinct
                # from a normal, structured Verifier rejection.
                error = "candidate_contract_exception"
                exception = {"class": type(exc).__name__, "message": str(exc), "traceback": traceback.format_exc()}
            except RuntimeError as exc:
                if admission and not admission["accepted"] and str(exc).startswith("analytical service plan rejected:"):
                    error = "plan_rejected_before_execution"
                else:
                    raise
    if stable_hash(packet.model_dump(mode="json")) != original_hash:
        raise RuntimeError("diagnostic changed the trusted parent packet")
    return {"applicable": True, "result": result, "error": error, "delivery_events": events,
            "exception": exception,
            "admission": admission, "adapter_executions": len(events),
            "fault_applicable": (selected_fault_role is not None if variant in {"stale_response", "extra_scope", "partial_response", "report_binding"}
                                 else admission.get("semantic_fault_applied", False)
                                 if variant == "plan_wrong_operation" else True),
            "elapsed_ms": (perf_counter()-started)*1000,
            "input_fingerprint": original_hash}
