"""Missing comparison fields must not become false claims about supplied context."""
from copy import deepcopy

import pytest

from mars.app.graph.builder import run_analytical
from mars.app.graph.nodes_resolver import resolver_node
from mars.app.graph.nodes_verifier import verifier_node
from mars.app.schemas.evaluation_models import AnalyticalPacket, TaskFamily, TaskSpec
from mars.app.schemas.service_composition import stable_hash
from mars.app.tools.analytical_rules import packet_evidence_gaps
from mars.app.tools.explanations import transfer_gap_context


def transfer_packet():
    uid = "ethereum:0xexample:bridge:sample:source"
    data = {"source_records": [{"source_id": "transfer", "source_row_id": uid,
        "source_row_refs": [uid], "chain": "ethereum", "source_chain": "ethereum",
        "tx_uid": "ethereum:0xexample", "source_tx": "0xexample", "transfer_uid": uid,
        "transfer_type": "bridge_source_transfer", "asset_id": "ASSET_A", "amount_usd": None,
        "raw_ref": "frozen_transfer:sample"}],
        "task_evidence": {"transfer_consistency": {"source_row_refs": [uid]}}}
    return AnalyticalPacket(query_id="transfer-review", query="Can the supplied transfer be evaluated for asset-and-amount consistency?",
        task_spec=TaskSpec(task_family=TaskFamily.ACCOUNT_PROFILE_SIMILARITY,
            target_transactions=["ethereum:0xexample"], thresholds={"transfer_consistency_threshold": .7}),
        evidence_packet=data, evidence_packet_hash=stable_hash(data))


@pytest.mark.parametrize("method", ["mars", "direct", "eager"])
def test_available_transfer_context_does_not_change_abstention_or_comparison_operands(method):
    packet = transfer_packet()
    before = packet.model_dump(mode="json")
    gaps = packet_evidence_gaps({"task_spec": packet.task_spec.model_dump(mode="json"), "evidence_packet": packet.evidence_packet})
    result = run_analytical(packet, method=method)
    decision = result["decision"]
    assert result["abstained"] and result["decision_label"] is None
    assert result["verification"]["accepted"] and result["explanation_contract_valid"]
    assert set(decision["gaps"]) == set(gaps)
    assert decision["observation"] == packet.evidence_packet["task_evidence"]["transfer_consistency"]
    assert decision["available_context"] == {"source_transfer_uid": packet.evidence_packet["source_records"][0]["transfer_uid"],
        "source_asset_id": "ASSET_A", "consistency_threshold": .7}
    assert "the source transfer is identified" in result["answer"]
    assert "the source asset is identified" in result["answer"]
    assert "the declared consistency cutoff is 0.7" in result["answer"]
    for line in result["answer"].splitlines():
        if line.startswith(("Missing evidence:", "Missing requirements:")):
            assert "source transfer identity" not in line
            assert "source asset identity" not in line
            assert "declared consistency cutoff" not in line
            assert "source transfer's USD valuation" in line
            assert "destination transfer identity" in line
            assert "asset-and-amount consistency measurement" in line
    assert packet.model_dump(mode="json") == before


@pytest.mark.parametrize("mutation", ["unreferenced", "untyped", "ambiguous", "mirrored_destination"])
def test_context_requires_a_unique_explicitly_bound_transfer_row(mutation):
    packet = transfer_packet()
    data = deepcopy(packet.evidence_packet)
    row = data["source_records"][0]
    if mutation == "unreferenced":
        data["task_evidence"]["transfer_consistency"]["source_row_refs"] = []
    elif mutation == "untyped":
        row.pop("transfer_type")
    elif mutation == "ambiguous":
        data["source_records"].append({**row, "asset_id": "CONFLICTING_ASSET"})
    else:
        row.update(destination_token="ASSET_A", destination_amount_usd=999., destination_chain="solana")
    gaps = packet_evidence_gaps({"task_spec": packet.task_spec.model_dump(mode="json"), "evidence_packet": data})
    description, context = transfer_gap_context(gaps, data, packet.task_spec.thresholds)
    assert "usable transfer comparison" in description
    if mutation == "mirrored_destination":
        assert "source_transfer_uid" in context
        assert not any(key.startswith("destination_") for key in context)
    else:
        assert context == {"consistency_threshold": .7}


@pytest.mark.parametrize("amount,available", [(0, True), (100., True), (None, False), ("NaN", False), (True, False)])
def test_raw_source_valuation_context_requires_a_usable_number(amount, available):
    packet = transfer_packet()
    packet.evidence_packet["source_records"][0]["amount_usd"] = amount
    description, context = transfer_gap_context(["task_evidence.transfer_consistency.source_amount_usd"],
        packet.evidence_packet, packet.task_spec.thresholds)
    assert ("source_amount_usd" in context) is available
    assert ("source transfer's USD valuation" in description) is (not available)


def test_context_uses_record_wrappers_without_global_retrieval_or_guessed_defaults():
    packet = transfer_packet()
    data = deepcopy(packet.evidence_packet)
    data["records"] = [{"fields": data.pop("source_records")[0]}]
    description, context = transfer_gap_context(["task_evidence.transfer_consistency.consistency_threshold"], data, {})
    assert "source_asset_id" in context
    assert "consistency_threshold" not in context and "declared consistency cutoff" in description


def test_verifier_recomputes_available_context_and_rejects_tampering():
    packet = transfer_packet()
    candidate = resolver_node(packet, {})
    candidate["available_context"]["consistency_threshold"] = .1
    result = verifier_node(packet, candidate, {})
    assert not result["accepted"] and "explanation_operand_mismatch" in result["reason_codes"]


def test_declared_zero_cutoff_is_not_treated_as_missing():
    packet = transfer_packet()
    description, context = transfer_gap_context(["task_evidence.transfer_consistency.consistency_threshold"],
        packet.evidence_packet, {"transfer_consistency_threshold": 0})
    assert context["consistency_threshold"] == 0 and "declared consistency cutoff" not in description
