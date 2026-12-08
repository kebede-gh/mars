from __future__ import annotations
from collections import Counter, defaultdict, deque
from typing import Any
from mars.app.schemas.service_composition import (
    CompositionTaskSpec, CompositionValidation, ServiceCard,
    ServiceCompositionProposal, ServiceField, stable_hash,
)

def _has_cycle(nodes: set[str], edges: list[tuple[str, str]]) -> bool:
    outgoing: dict[str, set[str]] = defaultdict(set)
    indegree = {node: 0 for node in nodes}
    for source, target in edges:
        if target not in outgoing[source]:
            outgoing[source].add(target)
            indegree[target] += 1
    queue = deque(sorted(node for node, degree in indegree.items() if degree == 0))
    visited = 0
    while queue:
        node = queue.popleft()
        visited += 1
        for target in sorted(outgoing.get(node, set())):
            indegree[target] -= 1
            if indegree[target] == 0:
                queue.append(target)
    return visited != len(nodes)


class CompositionPlanValidator:
    """Supervisor-owned deterministic commit authority."""

    def validate(
        self,
        task: CompositionTaskSpec,
        cards: list[ServiceCard],
        proposal: ServiceCompositionProposal,
    ) -> CompositionValidation:
        if proposal.request_id != task.request_id:
            return self._rejected("request_mismatch")
        if proposal.abstain:
            return self._rejected("declared_abstention")
        catalog = {card.service_id: card for card in cards}
        if len(catalog) != len(cards):
            return self._rejected("provenance_gap")
        selected = list(proposal.ordered_service_ids)
        selected_set = set(selected)
        if len(selected) > task.maximum_services:
            return self._rejected("too_many_services")
        minimum_services = int(task.hard_constraints.get("minimum_services") or 1)
        if len(selected) < minimum_services:
            return self._rejected("too_few_services")
        if not selected_set <= set(task.permitted_service_ids):
            return self._rejected("unknown_service")
        if selected_set & set(task.unavailable_service_ids):
            return self._rejected("unavailable_service")
        if any(service_id not in catalog for service_id in selected):
            return self._rejected("unknown_service")
        if any(not catalog[service_id].available for service_id in selected):
            return self._rejected("unavailable_service")
        if bool(task.hard_constraints.get("offline_replay", False)) and any(
            catalog[service_id].adapter_id != f"frozen::{service_id}"
            for service_id in selected
        ):
            return self._rejected("offline_adapter_required")
        required_protocol = str(task.hard_constraints.get("protocol") or "").lower()
        protocol_cards = [
            catalog[service_id]
            for service_id in selected
            if catalog[service_id].protocol
        ]
        if required_protocol not in {"", "unknown", "none"} and protocol_cards:
            if any(
                str(card.protocol).lower() not in required_protocol
                and required_protocol not in str(card.protocol).lower()
                for card in protocol_cards
            ):
                return self._rejected("protocol_mismatch")

        binding_keys = [binding.key for binding in proposal.bindings]
        if len(binding_keys) != len(set(binding_keys)):
            return self._rejected("duplicate_binding")
        edge_keys = [edge.key for edge in proposal.dependency_edges]
        if len(edge_keys) != len(set(edge_keys)):
            return self._rejected("duplicate_edge")
        edges = [(edge.source_service, edge.target_service) for edge in proposal.dependency_edges]
        if any(source not in selected_set or target not in selected_set for source, target in edges):
            return self._rejected("dependency_not_selected")
        if _has_cycle(selected_set, edges):
            return self._rejected("cycle_detected")

        for service_id in selected:
            if not set(catalog[service_id].dependencies) <= selected_set:
                return self._rejected("missing_declared_dependency")
        edge_set = set(edges)
        for service_id in selected:
            if any(
                (dependency, service_id) not in edge_set
                for dependency in catalog[service_id].dependencies
            ):
                return self._rejected("missing_dependency_edge")
        service_position = {
            service_id: index for index, service_id in enumerate(selected)
        }
        if any(
            service_position[source] >= service_position[target]
            for source, target in edges
        ):
            return self._rejected("service_order_violation")
        for binding in proposal.bindings:
            if (
                binding.source_service not in selected_set
                or binding.target_service not in selected_set
            ):
                return self._rejected("binding_service_not_selected")
            source_fields = {
                field.name: field.type
                for field in catalog[binding.source_service].outputs
            }
            target_fields = {
                field.name: field.type
                for field in catalog[binding.target_service].inputs
            }
            if (
                binding.source_field not in source_fields
                or binding.target_field not in target_fields
            ):
                return self._rejected("binding_field_unknown")
            if source_fields[binding.source_field] != target_fields[binding.target_field]:
                return self._rejected("binding_type_mismatch")
            if (binding.source_service, binding.target_service) not in edge_set:
                return self._rejected("missing_binding_edge")
        externally_bound_types = {
            "evidence_scope_ref",
            "ethereum_tx_id",
            "solana_signature",
        }
        external_availability_keys = {
            "evidence_scope_ref": "evidence_scope_ref_available",
            "ethereum_tx_id": "ethereum_tx_id_available",
            "solana_signature": "solana_signature_available",
        }
        input_binding_counts = Counter(
            (binding.target_service, binding.target_field)
            for binding in proposal.bindings
        )
        for service_id in selected:
            for field in catalog[service_id].inputs:
                binding_count = input_binding_counts[(service_id, field.name)]
                if binding_count > 1 and not field.allow_multiple:
                    return self._rejected("ambiguous_input_binding")
                if (
                    field.required
                    and field.type in externally_bound_types
                    and task.hard_constraints.get(
                        external_availability_keys[field.type]
                    )
                    is not True
                ):
                    return self._rejected("external_input_unavailable")
                if (
                    field.required
                    and field.type not in externally_bound_types
                    and binding_count == 0
                ):
                    return self._rejected("required_input_unbound")
        if not any(
            output.type == task.required_output_type
            for service_id in selected
            for output in catalog[service_id].outputs
        ):
            return self._rejected("required_output_missing")
        binding_producers = {
            binding.source_service for binding in proposal.bindings
        }
        dependency_producers = {
            dependency
            for service_id in selected
            for dependency in catalog[service_id].dependencies
        }
        terminal_services = {
            service_id
            for service_id in selected
            if any(
                output.type == task.required_output_type
                for output in catalog[service_id].outputs
            )
        }
        if selected_set - (
            binding_producers | dependency_producers | terminal_services
        ):
            return self._rejected("extraneous_service")
        latency = sum(catalog[service_id].median_latency_ms for service_id in selected)
        cost = sum(catalog[service_id].estimated_cost_usd for service_id in selected)
        if task.maximum_latency_ms is not None and latency > task.maximum_latency_ms:
            return self._rejected("qos_latency_violation")
        if task.maximum_cost_usd is not None and cost > task.maximum_cost_usd:
            return self._rejected("qos_cost_violation")
        rejected_claims: list[str] = []
        for claim in proposal.capability_claims:
            card = catalog.get(claim.service_id)
            if claim.service_id not in selected_set or card is None:
                rejected_claims.append(claim.requirement_id)
                continue
            if claim.documentation_ref not in card.documentation_refs:
                rejected_claims.append(claim.requirement_id)
        if rejected_claims:
            return self._rejected(
                "documentation_ref_unknown", rejected_claims=rejected_claims
            )
        claimed_services = {claim.service_id for claim in proposal.capability_claims}
        if not proposal.capability_claims or claimed_services != selected_set:
            return self._rejected("provenance_gap")
        canonical = {
            "request_id": task.request_id,
            "ordered_service_ids": selected,
            "bindings": sorted(binding_keys),
            "dependency_edges": sorted(edge_keys),
            "capability_claims": sorted(
                (
                    claim.requirement_id,
                    claim.service_id,
                    claim.documentation_ref,
                )
                for claim in proposal.capability_claims
            ),
        }
        return CompositionValidation(
            accepted=True,
            reason_codes=["accepted"],
            canonical_service_ids=selected,
            canonical_plan_hash=stable_hash(canonical),
            total_latency_ms=latency,
            total_cost_usd=cost,
        )

    @staticmethod
    def _rejected(
        reason: str,
        *,
        rejected_claims: list[str] | None = None,
    ) -> CompositionValidation:
        return CompositionValidation(
            accepted=False,
            reason_codes=[reason],
            rejected_claims=rejected_claims or [],
        )


def semantic_contract(case: Any) -> Any:
    from mars.app.schemas.service_composition import SemanticCompositionContract
    contract = SemanticCompositionContract.model_validate(case.evidence_packet["composition_contract"])
    cards = {card.service_id: card for card in case.service_cards}
    if set(contract.service_capabilities) != set(cards):
        raise ValueError("capability catalog must describe every and only visible service")
    for sid, offers in contract.service_capabilities.items():
        if any(offer.documentation_ref not in cards[sid].documentation_refs for offer in offers):
            raise ValueError("capability offer cites an unknown service document")
    return contract


class SemanticPlanCompiler:
    """One bounded, deterministic compiler shared by all discovery methods.

    Exhaustion is UNKNOWN, never an infeasibility certificate. Semantic choices
    are fixed inputs, not inferred from evaluator labels or gold service IDs.
    """

    def __init__(self, node_limit: int = 200_000) -> None:
        self.node_limit = node_limit

    @staticmethod
    def slot_candidates(case: Any) -> dict[str, list[str]]:
        contract = semantic_contract(case)
        return {slot.slot_id: sorted(
            card.service_id for card in case.service_cards
            if any(field.type == slot.output_type for field in card.outputs)
        ) for slot in contract.slots}

    @staticmethod
    def covers_requirements(case: Any, proposal: ServiceCompositionProposal) -> bool:
        contract = semantic_contract(case)
        selected = set(proposal.ordered_service_ids)
        offered = {offer.capability for sid in selected
                   for offer in contract.service_capabilities.get(sid, [])}
        return all(req.capability in offered for req in contract.requirements)

    @staticmethod
    def _connected(proposal: ServiceCompositionProposal, terminal: set[str]) -> bool:
        reachable = set(terminal)
        while True:
            enlarged = reachable | {b.source_service for b in proposal.bindings if b.target_service in reachable}
            enlarged |= {e.source_service for e in proposal.dependency_edges if e.target_service in reachable}
            if enlarged == reachable:
                return set(proposal.ordered_service_ids) <= reachable
            reachable = enlarged

    @staticmethod
    def _scalar_compatible(case: Any, source: ServiceCard, output: ServiceField, target: ServiceField) -> bool:
        if not output.allow_multiple or target.allow_multiple:
            return True
        rows = (case.evidence_packet.get("task_evidence") or {}).get("source_records") or []
        identities = {str(row["transfer_uid"]) for row in rows if row.get("chain") == source.chain and row.get("transfer_uid")}
        return source.service_id.endswith(".transfer.read") and len(identities) == 1

    def accepts(self, case: Any, proposal: ServiceCompositionProposal) -> bool:
        if any(len(set(options) & set(proposal.ordered_service_ids)) != 1
               for options in self.slot_candidates(case).values()):
            return False
        validator = CompositionPlanValidator().validate(case.task_spec, case.service_cards, proposal)
        if not validator.accepted or not self.covers_requirements(case, proposal):
            return False
        cards = {card.service_id: card for card in case.service_cards}
        justified_edges = {(binding.source_service, binding.target_service) for binding in proposal.bindings}
        justified_edges |= {(dependency, sid) for sid in proposal.ordered_service_ids for dependency in cards[sid].dependencies}
        if {(edge.source_service, edge.target_service) for edge in proposal.dependency_edges} != justified_edges:
            return False
        for binding in proposal.bindings:
            source = cards[binding.source_service]
            output = next(field for field in source.outputs if field.name == binding.source_field)
            target = next(field for field in cards[binding.target_service].inputs if field.name == binding.target_field)
            if not self._scalar_compatible(case, source, output, target):
                return False
        terminal = {card.service_id for card in case.service_cards if card.service_id in proposal.ordered_service_ids
                    and any(f.type == case.task_spec.required_output_type for f in card.outputs)}
        return self._connected(proposal, terminal)

    def compile(self, case: Any, selection: Any) -> Any:
        from itertools import combinations, product
        from mars.app.schemas.service_composition import CompositionCompilation, CapabilityClaim, ServiceBinding, ServiceEdge
        contract = semantic_contract(case)
        candidates = self.slot_candidates(case)
        cards = {card.service_id: card for card in case.service_cards}
        input_hash = stable_hash({"task": case.task_spec.model_dump(mode="json"),
                                  "cards": [card.model_dump(mode="json") for card in case.service_cards],
                                  "contract": contract.model_dump(mode="json"),
                                  "selection": selection.model_dump(mode="json"), "node_limit": self.node_limit})
        nodes = 0

        def result(status: str, reason: str, proposal: Any = None) -> Any:
            proof = stable_hash({"input": input_hash, "status": status, "nodes": nodes, "reason": reason})
            return CompositionCompilation(status=status, proposal=proposal, reason_codes=[reason], explored_nodes=nodes,
                                          compiler_input_hash=input_hash, proof_hash=proof if status == "infeasible" else None)

        if selection.request_id != case.task_spec.request_id:
            return result("rejected", "request_mismatch")
        if selection.abstain:
            return result("declared_abstention", "planner_declared_abstention")
        chosen = {choice.slot_id: choice.service_id for choice in selection.choices}
        if set(chosen) != set(candidates):
            return result("rejected", "semantic_slot_missing_or_unknown")
        if any(chosen[key] not in values for key, values in candidates.items()):
            return result("rejected", "semantic_slot_output_type_mismatch")
        if any(choice.documentation_ref not in cards[choice.service_id].documentation_refs for choice in selection.choices):
            return result("rejected", "selection_documentation_unknown")
        unavailable = set(case.task_spec.unavailable_service_ids)
        protocol = str(case.task_spec.hard_constraints.get("protocol") or "unknown").lower()
        forbidden_slot_choices = {sid for values in candidates.values() for sid in values} - set(chosen.values())
        available = sorted(sid for sid, card in cards.items()
                           if card.available and sid not in unavailable and sid not in forbidden_slot_choices
                           and sid in case.task_spec.permitted_service_ids
                           and (not card.protocol or protocol in {"", "unknown", "none"}
                                or card.protocol.lower() in protocol or protocol in card.protocol.lower()))
        required = set(chosen.values())
        if not required <= set(available):
            return result("infeasible", "selected_service_unavailable")
        offered = {offer.capability for sid in available for offer in contract.service_capabilities.get(sid, [])}
        if any(req.capability not in offered for req in contract.requirements):
            return result("infeasible", "required_capability_unavailable")
        if len(available) > 24:
            return result("unknown", "catalog_search_bound_exceeded")
        optional = [sid for sid in available if sid not in required]
        # Enumerate service sets by the preregistered cost order. Input/edge
        # Enumerate binding alternatives within the same bounded search.
        for size in range(max(len(required), int(case.task_spec.hard_constraints.get("minimum_services") or 1)),
                          min(case.task_spec.maximum_services, len(available)) + 1):
            sets = []
            for extra in combinations(optional, size - len(required)):
                nodes += 1
                if nodes > self.node_limit:
                    return result("unknown", "compiler_search_limit")
                subset = tuple(sorted(required | set(extra)))
                if any(not set(cards[sid].dependencies) <= set(subset) for sid in subset):
                    continue
                declared_edges = {(dependency, sid) for sid in subset for dependency in cards[sid].dependencies}
                if _has_cycle(set(subset), list(declared_edges)):
                    continue
                if not any(f.type == case.task_spec.required_output_type for sid in subset for f in cards[sid].outputs):
                    continue
                caps = {offer.capability for sid in subset for offer in contract.service_capabilities.get(sid, [])}
                if any(req.capability not in caps for req in contract.requirements):
                    continue
                latency = sum(cards[sid].median_latency_ms for sid in subset)
                cost = sum(cards[sid].estimated_cost_usd for sid in subset)
                if case.task_spec.maximum_latency_ms is not None and latency > case.task_spec.maximum_latency_ms:
                    continue
                if case.task_spec.maximum_cost_usd is not None and cost > case.task_spec.maximum_cost_usd:
                    continue
                # Reachability in the over-approximated typed graph is a
                # necessary condition. It is not a semantic oracle or a proof
                # that any particular binding assignment works.
                possible_edges = declared_edges | {(source, target) for source in subset for target in subset if source != target
                    for out in cards[source].outputs for inp in cards[target].inputs
                    if out.type == inp.type and self._scalar_compatible(case, cards[source], out, inp)}
                reachable = {sid for sid in subset if any(out.type == case.task_spec.required_output_type for out in cards[sid].outputs)}
                while True:
                    enlarged = reachable | {src for src, dst in possible_edges if dst in reachable}
                    if enlarged == reachable:
                        break
                    reachable = enlarged
                if not set(subset) <= reachable:
                    continue
                sets.append((latency, subset))
            for _, subset in sorted(sets):
                options: list[list[list[Any]]] = []
                possible = True
                for sid in subset:
                    for field in cards[sid].inputs:
                        external = {"ethereum_tx_id": "ethereum_tx_id_available", "solana_signature": "solana_signature_available",
                                    "evidence_scope_ref": "evidence_scope_ref_available"}
                        if field.type in external:
                            if field.required and case.task_spec.hard_constraints.get(external[field.type]) is not True:
                                possible = False
                            continue
                        producers = [ServiceBinding(source_service=source, source_field=out.name, target_service=sid, target_field=field.name)
                                     for source in subset if source != sid for out in cards[source].outputs
                                     if out.type == field.type and self._scalar_compatible(case, cards[source], out, field)]
                        if not producers and field.required:
                            possible = False
                            break
                        if field.allow_multiple:
                            if len(producers) > 16:
                                return result("unknown", "binding_search_bound_exceeded")
                            options.append([list(group) for count in range(len(producers), 0, -1)
                                            for group in combinations(producers, count)] + ([[]] if not field.required else []))
                        else:
                            options.append([[b] for b in producers] + ([[]] if not field.required else []))
                    if not possible:
                        break
                if not possible:
                    continue
                for binding_lists in product(*options):
                    nodes += 1
                    if nodes > self.node_limit:
                        return result("unknown", "compiler_search_limit")
                    bindings = [b for group in binding_lists for b in group]
                    edges = {(b.source_service, b.target_service) for b in bindings}
                    edges |= {(dep, sid) for sid in subset for dep in cards[sid].dependencies}
                    if len(bindings) > 24 or len(edges) > 24:
                        continue
                    if _has_cycle(set(subset), list(edges)):
                        continue
                    order: list[str] = []
                    pending = set(subset)
                    while pending:
                        ready = sorted(sid for sid in pending if all(src in order for src, dst in edges if dst == sid))
                        if not ready:
                            break
                        order.append(ready[0])
                        pending.remove(ready[0])
                    proposal = ServiceCompositionProposal(
                        request_id=case.task_spec.request_id, ordered_service_ids=order, bindings=bindings,
                        dependency_edges=[ServiceEdge(source_service=src, target_service=dst) for src, dst in sorted(edges)],
                        capability_claims=[CapabilityClaim(requirement_id=f"compiled:{sid}", service_id=sid,
                                                          documentation_ref=cards[sid].documentation_refs[0]) for sid in order],
                        confidence=selection.confidence,
                    )
                    if self.accepts(case, proposal):
                        return result("compiled", "capability_and_typed_constraints_satisfied", proposal)
        return result("infeasible", "exhaustive_typed_capability_search")

    def probe(self, case: Any) -> Any:
        """A proof of NO structural plan is sound; a witness is not an NL oracle."""
        from itertools import product
        from mars.app.schemas.service_composition import SemanticChoice, SemanticServiceSelection, CompositionCompilation
        slots = self.slot_candidates(case)
        cards = {card.service_id: card for card in case.service_cards}
        results = []
        total = 0
        for ids in product(*(slots[key] for key in slots)):
            selection = SemanticServiceSelection(request_id=case.task_spec.request_id, confidence=1.0,
                choices=[SemanticChoice(slot_id=key, service_id=sid, documentation_ref=cards[sid].documentation_refs[0])
                         for key, sid in zip(slots, ids)])
            result = SemanticPlanCompiler(max(1, self.node_limit - total)).compile(case, selection)
            total += result.explored_nodes
            if result.status == "compiled":
                return result.model_copy(update={"explored_nodes": total})
            results.append(result.model_dump(mode="json"))
            if result.status == "unknown" or total >= self.node_limit:
                return CompositionCompilation(status="unknown", reason_codes=["compiler_search_limit"], explored_nodes=total,
                                              compiler_input_hash=stable_hash(results))
        digest = stable_hash({"task": case.task_spec.model_dump(mode="json"),
                              "cards": [card.model_dump(mode="json") for card in case.service_cards],
                              "contract": semantic_contract(case).model_dump(mode="json"), "results": results})
        return CompositionCompilation(status="infeasible", reason_codes=["all_semantic_choices_infeasible"],
                                      explored_nodes=total, proof_hash=digest, compiler_input_hash=digest)

