from __future__ import annotations
from copy import deepcopy
from typing import Any
from mars.app.schemas.service_composition import (
    CompositionEvaluatorCase, CompositionValidation, ServiceCompositionProposal, stable_hash,
)
from mars.app.tools.service_composition_registry import CompositionPlanValidator, SemanticPlanCompiler, semantic_contract

def _merge_views(views: list[dict[str, Any]]) -> dict[str, Any]:
    """Union only facts produced along incoming typed bindings."""
    result: dict[str, Any] = {"source_records": [], "records": [], "task_evidence": {}}
    records: dict[str, dict[str, Any]] = {}
    for view in views:
        for row in view.get("source_records") or []:
            key = (
                f"{row['source_id']}:{row['source_row_id']}"
                if row.get("source_id") and row.get("source_row_id")
                else stable_hash(row)
            )
            records.setdefault(key, {}).update(deepcopy(row))
        result["task_evidence"].update(deepcopy(view.get("task_evidence") or {}))
    result["source_records"] = list(records.values())
    return result


def _transfer_ids(view: dict[str, Any]) -> set[str]:
    return {
        str(row["transfer_uid"]) for row in view.get("source_records") or []
        if row.get("transfer_uid")
    }


def _protocol_record_citations(row: dict[str, Any]) -> list[str]:
    """Citable lineage of this exact frozen record, not retrieval authority."""
    refs = set()
    if row.get("source_id") and row.get("source_row_id"):
        refs.add(f"{row['source_id']}:{row['source_row_id']}")
    for prefix in ("source", "destination"):
        chain, tx = row.get(f"{prefix}_chain"), row.get(f"{prefix}_tx")
        uid = row.get(f"{prefix}_tx_uid")
        if chain in {"ethereum", "solana"}:
            if tx:
                ref = f"{chain}:{tx}"
                if uid and (str(uid).lower() != ref.lower() or (chain == "solana" and uid != ref)):
                    raise RuntimeError("frozen protocol record has conflicting transaction identities")
                refs.add(str(uid or ref))
            elif uid and str(uid).startswith(f"{chain}:"):
                refs.add(str(uid))
        for key in (f"{prefix}_ref", f"{prefix}_transaction_raw_ref"):
            if row.get(key):
                refs.add(str(row[key]))
    return sorted(refs)


class FrozenServiceAdapterExecutor:
    """Replay selected services, propagating frozen views through their bindings."""

    def execute(
        self, case: CompositionEvaluatorCase, validation: CompositionValidation,
        proposal: ServiceCompositionProposal,
        *, association_membership: bool = False, omitted_role: str | None = None,
    ) -> dict[str, Any]:
        if not validation.accepted or not validation.canonical_plan_hash:
            raise RuntimeError("a rejected composition cannot execute service adapters")
        checked = CompositionPlanValidator().validate(case.task_spec, case.service_cards, proposal)
        if not checked.accepted or checked.canonical_plan_hash != validation.canonical_plan_hash:
            raise RuntimeError("adapter proposal does not match the committed plan")
        contract = semantic_contract(case) if "composition_contract" in case.evidence_packet else None
        if contract is not None and (not contract.reviewed or not SemanticPlanCompiler().accepts(case, proposal)):
            raise RuntimeError("adapter execution requires the reviewed capability/terminal contract")
        catalog = {card.service_id: card for card in case.service_cards}
        membership_enabled = bool(association_membership and contract is not None
                                  and "mars.association.analyze" in validation.canonical_service_ids)
        source = deepcopy(case.evidence_packet.get("task_evidence") or {})
        outputs: dict[tuple[str, str], dict[str, Any]] = {}
        executions: list[dict[str, Any]] = []
        terminals: list[dict[str, Any]] = []
        for service_id in validation.canonical_service_ids:
            card = catalog[service_id]
            if card.adapter_id != f"frozen::{service_id}":
                raise RuntimeError("service card is not bound to its frozen local adapter")
            inputs = [
                outputs[(binding.source_service, binding.source_field)]
                for binding in proposal.bindings if binding.target_service == service_id
            ]
            incoming = _merge_views(inputs)
            if service_id.endswith(".read") and card.chain in {"ethereum", "solana"}:
                view = (
                    incoming if card.dependencies
                    else self._chain_view(source, card.chain, service_id)
                )
            elif service_id == "mars.flow.window.read":
                view = self._observation_view(source, "activity_shift")
            elif service_id in {"wormhole.transfer.status", "allbridge.transfer.status"}:
                view = (self._bridge_view(source, incoming, card, contract)
                        if membership_enabled else incoming)
            elif service_id.startswith("mars.") and service_id.endswith(".analyze"):
                view = self._analysis_view(source, incoming, service_id)
            elif service_id in {"mars.evidence.verify", "mars.answer.compose"}:
                view = incoming
            else:
                raise RuntimeError(f"no frozen adapter implementation: {service_id}")
            if contract is not None and card.chain in {"ethereum", "solana"}:
                view = self._semantic_reader_view(source, incoming, card, contract)
            if card.owner_role == omitted_role:
                view = {"source_records": [], "records": [], "task_evidence": {}}
            for field in card.outputs:
                outputs[(service_id, field.name)] = deepcopy(view)
                if field.type == case.task_spec.required_output_type:
                    terminals.append(view)
            executions.append({
                "service_id": service_id, "adapter_id": card.adapter_id,
                "owner_role": card.owner_role,
                "withheld": card.owner_role == omitted_role,
                "documentation_refs": list(card.documentation_refs),
                "protocol_version": card.protocol_version,
                "read_only": True, "live_rpc_used": False, "internet_retrieval_used": False,
                "input_fingerprint": stable_hash(inputs),
                "output_fingerprint": stable_hash(view),
                "delivered_view": deepcopy(view),
                "output_record_count": len(view.get("source_records") or []),
                "output_observation_keys": sorted(view.get("task_evidence") or {}),
                **({"capabilities": [offer.capability for offer in contract.service_capabilities[service_id]],
                    "projection_fields": sorted({field for offer in contract.service_capabilities[service_id] for field in offer.evidence_fields}),
                    "evidence_semantics": contract.evidence_semantics} if contract else {}),
            })
        packet = _merge_views(terminals)
        packet["composition_execution"] = {
            "canonical_plan_hash": validation.canonical_plan_hash,
            "evidence_packet_hash": case.evidence_packet_hash,
            "strict_evidence_scope": True,
            "live_rpc_used": False, "internet_retrieval_used": False,
            "executions": executions,
            "evidence_scope_refs": list(case.task_spec.evidence_scope_refs),
        }
        if membership_enabled:
            packet["composition_execution"]["association_membership_contract"] = "delivered_protocol_memberships"
        return {
            "evidence_packet": packet, "executions": executions,
            "canonical_plan_hash": validation.canonical_plan_hash,
            "source_packet_hash": stable_hash(source),
        }

    @staticmethod
    def _semantic_reader_view(source: dict[str, Any], incoming: dict[str, Any], card: Any, contract: Any) -> dict[str, Any]:
        """Project service-specific facts, retaining exact packet provenance.

        Dependent adapters may inspect only rows whose identities their parents
        delivered. Missing receipt/instruction/finality facts remain missing.
        """
        fields = {field for offer in contract.service_capabilities[card.service_id] for field in offer.evidence_fields}
        provenance = {"source_id", "source_row_id", "source_row_refs", "source_ref", "destination_ref",
                      "source_transaction_raw_ref", "destination_transaction_raw_ref", "source_tx", "destination_tx",
                      "source_tx_uid", "destination_tx_uid", "source_chain", "destination_chain", "chain", "tx_uid",
                      "episode_id", "protocol", "transfer_uid", "raw_ref", "bridge_episode_ref"}
        allowed = fields | provenance
        chain_view = FrozenServiceAdapterExecutor._chain_view(source, card.chain, card.service_id)
        if card.dependencies:
            delivered = {(str(row.get("source_id")), str(row.get("source_row_id"))) for row in incoming.get("source_records", [])}
            chain_view["source_records"] = [row for row in chain_view["source_records"]
                if (str(row.get("source_id")), str(row.get("source_row_id"))) in delivered]
        result = {"source_records": [{key: deepcopy(value) for key, value in row.items() if key in allowed}
                                     for row in chain_view["source_records"]], "records": [], "task_evidence": {}}
        return result

    @staticmethod
    def _bridge_view(source: dict[str, Any], incoming: dict[str, Any], card: Any, contract: Any) -> dict[str, Any]:
        """Read declared protocol facts for exact rows delivered by bound readers.

        Do not add rows, counterparty observations, or undeclared analytical
        fields. Reference-only lineage may cite both sides of the same frozen
        provider record; it never authorizes chain retrieval. Duplicate
        identities cannot authorize a lookup.
        """
        fields = {field for offer in contract.service_capabilities[card.service_id] for field in offer.evidence_fields}
        by_identity: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for row in source.get("source_records") or []:
            identity = (str(row.get("source_id") or ""), str(row.get("source_row_id") or ""))
            if all(identity):
                by_identity.setdefault(identity, []).append(row)
        result = deepcopy(incoming)
        for row in result["source_records"]:
            identity = (str(row.get("source_id") or ""), str(row.get("source_row_id") or ""))
            originals = by_identity.get(identity, [])
            if len(originals) == 1:
                for field in fields & originals[0].keys():
                    row[field] = deepcopy(originals[0][field])
                row["protocol_record_citations"] = _protocol_record_citations(originals[0])
        return result

    @staticmethod
    def _chain_view(source: dict[str, Any], chain: str, service_id: str) -> dict[str, Any]:
        records = []
        transfer_reader = service_id.endswith(".transfer.read")
        for original in source.get("source_records") or []:
            if transfer_reader:
                if original.get("chain") != chain or not original.get("transfer_uid"):
                    continue
            elif not any(original.get(f"{prefix}_chain") == chain for prefix in ("source", "destination")):
                continue
            row = deepcopy(original)
            for prefix in ("source", "destination"):
                if original.get(f"{prefix}_chain") and original[f"{prefix}_chain"] != chain:
                    row = {
                        key: value for key, value in row.items()
                        if not key.startswith(f"{prefix}_")
                        or key in {"source_id", "source_row_id", "source_row_refs"}
                    }
            records.append(row)
        return {"source_records": records, "records": [], "task_evidence": {}}

    @staticmethod
    def _observation_view(source: dict[str, Any], key: str) -> dict[str, Any]:
        observation = (source.get("task_evidence") or {}).get(key)
        view: dict[str, Any] = {"source_records": [], "records": [], "task_evidence": {}}
        if isinstance(observation, dict):
            view["task_evidence"][key] = deepcopy(observation)
            aggregate = str(observation.get("aggregate_ref") or "")
            for record in source.get("source_records") or []:
                row_id = str(record.get("source_row_id") or "")
                qualified = f"{record.get('source_id', '')}:{row_id}"
                # Frozen observations use both source-qualified and bare
                # aggregate IDs. Match the exact declared row in this packet;
                # a bare ID is an alias only for an aggregate-window row.
                if aggregate and (
                    aggregate == qualified
                    or (record.get("source_id") == "aggregate_window" and aggregate == row_id)
                ):
                    view["source_records"].append(deepcopy(record))
        flow_missing = not isinstance(observation, dict) or any(
            observation.get(field) is None for field in (
                "earlier_activity_rate_per_second", "later_activity_rate_per_second", "relative_activity_shift",
            )
        )
        if key == "activity_shift" and flow_missing:
            # The flow reader also returns the packet's grounded absence
            # witnesses, including a partial observation with no aggregate.
            # It cannot reconstruct a window or fill a missing field.
            view["source_records"] = deepcopy(source.get("source_records") or [])
        return view

    def _analysis_view(
        self, source: dict[str, Any], incoming: dict[str, Any], service_id: str
    ) -> dict[str, Any]:
        if service_id == "mars.flow.analyze":
            return incoming
        key = {
            "mars.association.analyze": "candidate_observation",
            "mars.completion.analyze": "completion_latency",
            "mars.profile.analyze": "transfer_consistency",
            "mars.large_transfer.analyze": "large_transfer_threshold",
        }[service_id]
        observation = (source.get("task_evidence") or {}).get(key)
        view = deepcopy(incoming)
        if not isinstance(observation, dict) or not incoming["source_records"]:
            return view
        if key == "transfer_consistency":
            required = {
                str(observation[field]) for field in ("source_transfer_uid", "destination_transfer_uid")
                if observation.get(field)
            }
            if not required <= _transfer_ids(incoming):
                return view
        view["task_evidence"][key] = deepcopy(observation)
        return _merge_views([view, self._observation_view(source, key)])

