"""Both matching controls must retain incomplete cases without inventing endpoints."""
from copy import deepcopy
import math

import pytest

from mars.app.schemas.evaluation_models import AnalyticalPacket, TargetPair, TaskFamily, TaskSpec
from mars.app.schemas.service_composition import stable_hash
from mars.app.tools.association_baselines import PARAMETERS, run_association
from scripts.replay_benchmark import ROOT, load_packets


MODES = ("association_time_amount", "association_calibrated")


def packet_fixture():
    evidence = {"source_records": [{"source_id": "protocol_record", "source_row_id": "episode",
        "source_chain": "ethereum", "source_tx": "0xa", "source_tx_uid": "ethereum:0xa",
        "destination_chain": "solana", "destination_tx": "AbCd", "destination_tx_uid": "solana:AbCd",
        "source_amount_usd": 100., "destination_amount_usd": 98.,
        "source_observed_at": "2023-02-04T01:00:00+00:00",
        "destination_observed_at": "2023-02-04T02:00:00+00:00"}], "task_evidence": {}}
    return AnalyticalPacket(query_id="association", query="Are the two transactions associated?",
        task_spec=TaskSpec(task_family=TaskFamily.BRIDGE_TRANSACTION_ASSOCIATION,
            target_transactions=["ethereum:0xa", "solana:AbCd"],
            target_tx_pairs=[TargetPair(left="ethereum:0xa", right="solana:AbCd")]),
        evidence_packet=evidence, evidence_packet_hash=stable_hash(evidence))


def with_evidence(packet, evidence):
    return packet.model_copy(update={"evidence_packet": evidence, "evidence_packet_hash": stable_hash(evidence)})


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("targets", [[], ["ethereum:0xa"], ["ethereum:0xa", "ethereum:0xa"],
                                    ["ethereum:0xa", "solana:AbCd", "solana:Other"]])
def test_incomplete_or_ambiguous_request_abstains_even_with_other_packet_endpoints(mode, targets):
    packet = packet_fixture()
    packet = packet.model_copy(update={"task_spec": packet.task_spec.model_copy(
        update={"target_tx_pairs": [], "target_transactions": targets})})
    before = packet.model_dump(mode="json")
    result = run_association(packet, mode)
    assert result["abstained"] and result["decision_label"] is None
    assert result["decision"]["gaps"] == ["transaction_pair"]
    assert result["claims"][0]["status"] == "unresolved"
    assert result["explanation_contract_valid"] and "insufficient" in result["answer"]
    assert packet.model_dump(mode="json") == before


@pytest.mark.parametrize("mode", MODES)
def test_complete_pair_preserves_registered_formula_and_declared_target_fallback(mode):
    packet = packet_fixture()
    before = packet.model_dump(mode="json")
    result = run_association(packet, mode)
    observation = result["decision"]["observation"]
    assert result["decision_label"] is True and not result["abstained"]
    assert observation["time_score"] == pytest.approx(math.exp(-1/24))
    assert observation["amount_score"] == pytest.approx(.98)
    assert observation["matching_score"] == pytest.approx(.4*math.exp(-1/24)+.6*.98)
    assert result["parameters"] == PARAMETERS
    assert "solana:AbCd" in result["claims"][0]["citation_refs"]
    fallback = packet.model_copy(update={"task_spec": packet.task_spec.model_copy(update={"target_tx_pairs": []})})
    assert run_association(fallback, mode)["decision"] == result["decision"]
    assert packet.model_dump(mode="json") == before


def test_distinct_registered_thresholds_are_retained():
    packet = packet_fixture()
    evidence = deepcopy(packet.evidence_packet)
    evidence["source_records"][0].update(destination_amount_usd=100/3,
        destination_observed_at="2023-02-04T01:00:00+00:00")
    packet = with_evidence(packet, evidence)
    assert run_association(packet, MODES[0])["decision_label"] is True
    assert run_association(packet, MODES[1])["decision_label"] is False
    evidence["source_records"][0].update(destination_amount_usd=1,
        destination_observed_at="2023-03-06T01:00:00+00:00")
    for mode in MODES:
        result = run_association(with_evidence(packet, evidence), mode)
        assert result["decision_label"] is False and not result["abstained"]


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("field,value", [("destination_amount_usd", None), ("destination_amount_usd", "NaN"),
    ("destination_amount_usd", "Infinity"), ("destination_amount_usd", True),
    ("destination_observed_at", "NaT"), ("destination_observed_at", None),
    ("destination_observed_at", "2023-02-04T02:00:00")])
def test_unusable_operands_are_insufficiency_not_negative(mode, field, value):
    packet = packet_fixture()
    evidence = deepcopy(packet.evidence_packet)
    evidence["source_records"][0][field] = value
    result = run_association(with_evidence(packet, evidence), mode)
    assert result["abstained"] and result["decision_label"] is None
    assert "second_transaction_time_and_usd_amount" in result["decision"]["gaps"]


@pytest.mark.parametrize("mode", MODES)
def test_conflicting_operands_and_ambiguous_legacy_aliases_are_not_cherry_picked(mode):
    packet = packet_fixture()
    evidence = deepcopy(packet.evidence_packet)
    evidence["source_records"].append({**evidence["source_records"][0], "destination_amount_usd": 12.})
    assert run_association(with_evidence(packet, evidence), mode)["abstained"]
    evidence["source_records"][1].update(destination_tx="aBcD", destination_tx_uid="solana:aBcD")
    result = run_association(with_evidence(packet, evidence), mode)
    assert result["abstained"] and result["decision"]["gaps"] == ["target_transaction_identity"]


@pytest.mark.parametrize("mode", MODES)
def test_no_target_is_recovered_from_outside_the_declared_scope(mode):
    packet = packet_fixture()
    evidence = deepcopy(packet.evidence_packet)
    evidence["source_records"] = []
    assert run_association(with_evidence(packet, evidence), mode)["abstained"]
    packet.task_spec.target_tx_pairs.append(TargetPair(left="ethereum:0xb", right="solana:Other"))
    assert run_association(packet, mode)["decision"]["gaps"] == ["transaction_pair"]


def test_all_frozen_association_cases_remain_executable_without_changing_inputs():
    directory = ROOT / "benchmarks"
    path = directory / "analytical_primary.jsonl.gz"
    before = path.read_bytes()
    primary, _ = load_packets(directory)
    cases = [
        case.packet for case in primary
        if case.suite == "analytical" and case.family == "bridge_transaction_association"
    ]
    assert len(cases) == 60
    for packet in cases:
        for mode in MODES:
            result = run_association(packet, mode)
            assert result["explanation_contract_valid"], packet.query_id
            if not packet.task_spec.target_tx_pairs and len(packet.task_spec.target_transactions) != 2:
                assert result["abstained"] and result["decision_label"] is None, packet.query_id
    assert path.read_bytes() == before
