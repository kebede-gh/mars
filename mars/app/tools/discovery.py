from __future__ import annotations
import json
import math
import re
from collections import Counter
from typing import Any
from mars.app.schemas.service_composition import (
    CompositionEvaluatorCase, SemanticChoice, SemanticServiceSelection,
    GroundedSemanticChoice, GroundedSemanticSelection, SemanticGrounding,
)
from mars.app.tools.service_composition_registry import SemanticPlanCompiler, semantic_contract

def _request_operations(request: str, contracts: dict[str, Any]) -> set[str]:
    # Conservative contradiction detection, not a general NL entailment oracle.
    return {row["operation"] for row in contracts["services"].values()
            if any(re.search(pattern, request, re.IGNORECASE) for pattern in row["request_patterns"])}


def _ground_selection(case: CompositionEvaluatorCase, selection: SemanticServiceSelection,
                      contracts: dict[str, Any]) -> GroundedSemanticSelection:
    cards = {card.service_id: card for card in case.service_cards}
    slots = {slot.slot_id: slot for slot in semantic_contract(case).slots}
    choices = []
    for choice in selection.choices:
        spec = contracts["services"].get(choice.service_id)
        if spec is None or choice.slot_id not in slots:
            raise RuntimeError("grounding requires a documented analytical operation")
        request = slots[choice.slot_id].request
        choices.append(GroundedSemanticChoice(**choice.model_dump(mode="json"), grounding=SemanticGrounding(
            operation=spec["operation"], request_quote=request,
            documentation_quote=cards[choice.service_id].description,
            operand_quotes=[])))
    return GroundedSemanticSelection(request_id=selection.request_id, choices=choices,
        abstain=selection.abstain, unresolved_requirements=selection.unresolved_requirements,
        confidence=selection.confidence)


def semantic_commit_check(case: CompositionEvaluatorCase, selection: SemanticServiceSelection | None,
                          contracts: dict[str, Any]) -> dict[str, Any]:
    errors: list[str] = []
    slots = {slot.slot_id: slot for slot in semantic_contract(case).slots}
    cards = {card.service_id: card for card in case.service_cards}
    choices = selection.choices if selection else []
    if selection is None:
        errors.append("missing_selection")
    elif selection.request_id != case.task_spec.request_id:
        errors.append("request_mismatch")
    elif not selection.abstain and {choice.slot_id for choice in choices} != set(slots):
        errors.append("incomplete_semantic_slots")
    evidence = []
    for choice in choices:
        card, slot = cards.get(choice.service_id), slots.get(choice.slot_id)
        spec = contracts["services"].get(choice.service_id)
        witness = getattr(choice, "grounding", None)
        if card is None or slot is None or spec is None or witness is None:
            errors.append("missing_public_semantic_grounding")
            continue
        if witness.operation != spec["operation"]:
            errors.append("operation_contract_mismatch")
        if choice.documentation_ref not in card.documentation_refs:
            errors.append("unknown_documentation_reference")
        if witness.request_quote not in slot.request:
            errors.append("request_quote_not_found")
        if witness.documentation_quote not in card.description:
            errors.append("documentation_quote_not_found")
        if any(not quote.strip() or quote not in slot.request for quote in witness.operand_quotes):
            errors.append("operand_quote_not_found")
        signals = _request_operations(slot.request, contracts)
        if len(signals) == 1 and witness.operation not in signals:
            errors.append("requested_predicate_contradiction")
        evidence.append({"slot_id": choice.slot_id, "operation": witness.operation,
                         "request_signals": sorted(signals), "grounding": witness.model_dump(mode="json")})
    return {"accepted": not errors, "reason_codes": sorted(set(errors)), "witnesses": evidence,
            "assurance": "exact_grounding_and_known_contradictions_only",
            "semantic_entailment_proven": False}


def _governed_rule_selection(case: CompositionEvaluatorCase, config: Any,
                             *, lexical: bool = False) -> GroundedSemanticSelection:
    contracts = config
    visible = case
    if lexical:
        visible = case.model_copy(update={"service_cards": [card.model_copy(update={
            "capability_phrases": [*card.capability_phrases,
                json.dumps(contracts["services"].get(card.service_id, {}), sort_keys=True)]})
            for card in case.service_cards]})
    selection = _semantic_rule_selection(visible, lexical=lexical)
    if not lexical and not selection.abstain and not case.task_spec.hard_constraints.get("capability_profile"):
        slots = {slot.slot_id: slot for slot in semantic_contract(case).slots}
        options = SemanticPlanCompiler.slot_candidates(case)
        cards = {card.service_id: card for card in case.service_cards}
        choices = []
        for choice in selection.choices:
            signals = _request_operations(slots[choice.slot_id].request, contracts)
            matches = [sid for sid in options[choice.slot_id]
                       if contracts["services"].get(sid, {}).get("operation") in signals]
            sid = matches[0] if len(matches) == 1 else choice.service_id
            choices.append(SemanticChoice(slot_id=choice.slot_id, service_id=sid,
                                          documentation_ref=cards[sid].documentation_refs[0]))
        selection = selection.model_copy(update={"choices": choices})
    for slot in semantic_contract(case).slots:
        signals = _request_operations(slot.request, contracts)
        if len(signals) != 1:
            continue
        matching = [card for card in case.service_cards
                    if card.service_id in SemanticPlanCompiler.slot_candidates(case)[slot.slot_id]
                    and contracts["services"].get(card.service_id, {}).get("operation") in signals]
        if matching and all(not card.available or card.service_id in case.task_spec.unavailable_service_ids
                            for card in matching):
            selection = SemanticServiceSelection(request_id=case.task_spec.request_id, abstain=True,
                unresolved_requirements=["The matching documented operation is unavailable; no different meaning is substituted."],
                confidence=1.0)
            break
    return _ground_selection(case, selection, contracts)


def _bm25_tokens(value: object) -> list[str]:
    return [
        token
        for token in re.findall(r"[a-z0-9]+", str(value).lower())
        if len(token) > 1
    ]


def _bm25_service_ranking(case: CompositionEvaluatorCase) -> list[str]:
    """Rank visible service cards with deterministic Okapi BM25."""

    documents: dict[str, list[str]] = {}
    for card in case.service_cards:
        fields = [
            card.service_id,
            card.display_name,
            card.description,
            card.chain,
            card.protocol or "",
            card.protocol_version,
            *card.documentation_refs,
            *card.dependencies,
            *card.capability_phrases,
            *(f"{field.name} {field.type} {field.description}" for field in card.inputs),
            *(f"{field.name} {field.type} {field.description}" for field in card.outputs),
        ]
        documents[card.service_id] = _bm25_tokens(" ".join(fields))
    query = _bm25_tokens(
        " ".join(
            [
                case.task_spec.request,
                case.task_spec.required_output_type,
                json.dumps(
                    case.task_spec.hard_constraints,
                    sort_keys=True,
                    default=str,
                ),
            ]
        )
    )
    if not query or not documents:
        return []
    document_count = len(documents)
    average_length = sum(len(tokens) for tokens in documents.values()) / document_count
    document_frequency = Counter(
        token for tokens in documents.values() for token in set(tokens)
    )
    query_frequency = Counter(query)
    k1 = 1.5
    b = 0.75
    scores: list[tuple[float, str]] = []
    for service_id, tokens in documents.items():
        term_frequency = Counter(tokens)
        length_normalizer = k1 * (
            1.0 - b + b * len(tokens) / max(average_length, 1.0)
        )
        score = 0.0
        for token, query_count in query_frequency.items():
            frequency = term_frequency.get(token, 0)
            if frequency <= 0:
                continue
            document_hits = document_frequency[token]
            inverse_document_frequency = math.log(
                1.0
                + (document_count - document_hits + 0.5)
                / (document_hits + 0.5)
            )
            score += (
                inverse_document_frequency
                * frequency
                * (k1 + 1.0)
                / (frequency + length_normalizer)
                * query_count
            )
        scores.append((score, service_id))
    return [
        service_id
        for score, service_id in sorted(
            scores,
            key=lambda item: (-item[0], item[1]),
        )
        if score > 0.0
    ]


def _semantic_rule_selection(case: CompositionEvaluatorCase, *, lexical: bool = False) -> SemanticServiceSelection:
    """Gold-free deterministic comparators; missing a profile is not infeasibility."""
    contract = semantic_contract(case)
    candidates = SemanticPlanCompiler.slot_candidates(case)
    cards = {card.service_id: card for card in case.service_cards}
    ranked = _bm25_service_ranking(case) if lexical else []
    profile = str(case.task_spec.hard_constraints.get("capability_profile") or "")
    family_service = {
        "bridge_transaction_association": "mars.association.analyze",
        "bridge_completion_verification": "mars.completion.analyze",
        "account_profile_similarity": "mars.profile.analyze",
        "directional_bridge_flow_shift": "mars.flow.analyze",
        "large_transfer_qualification": "mars.large_transfer.analyze",
    }
    vocabulary = {
        "mars.association.analyze": ("association", "associate", "linked", "candidate", "correspond", "same episode"),
        "mars.completion.analyze": ("faster half", "completion", "latency", "completed"),
        "mars.profile.analyze": ("profile", "similar", "consistency", "consistent", "account"),
        "mars.flow.analyze": ("activity", "flow", "window", "shift", "directional"),
        "mars.large_transfer.analyze": ("large", "threshold", "usd", "value", "amount"),
    }
    choices = []
    for slot in contract.slots:
        options = candidates[slot.slot_id]
        if not options:
            return SemanticServiceSelection(request_id=case.task_spec.request_id, abstain=True,
                unresolved_requirements=[f"no service provides slot {slot.slot_id}"], confidence=1.0)
        if lexical:
            sid = next((sid for sid in ranked if sid in options), sorted(options)[0])
        elif family_service.get(profile) in options:
            sid = family_service[profile]
        else:
            text = slot.request.lower()
            sid = min(options, key=lambda candidate: (-sum(term in text for term in vocabulary.get(candidate, ())), candidate))
        choices.append(SemanticChoice(slot_id=slot.slot_id, service_id=sid, documentation_ref=cards[sid].documentation_refs[0]))
    return SemanticServiceSelection(request_id=case.task_spec.request_id, choices=choices, confidence=1.0)

