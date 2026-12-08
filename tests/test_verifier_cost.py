from collections import Counter
from copy import deepcopy
from types import SimpleNamespace

import pytest

from mars.app.graph import nodes_verifier
from scripts import evaluate_verifier_cost as experiment
from tests.test_integration import analytical_packet, expected_flow


@pytest.mark.parametrize("variant", experiment.CLEAN)
def test_clean_control_preserves_typed_output(variant):
    case = SimpleNamespace(packet=analytical_packet(), expected=expected_flow())
    frozen = case.packet.model_dump(mode="json")
    packet = experiment.working_packet(case.packet, variant)
    full = experiment.measure(case, packet, variant, "full")
    schema = experiment.measure(case, packet, variant, "schema_only")
    assert full["verifier_input_hash"] == schema["verifier_input_hash"]
    assert full["outcome"] == schema["outcome"]
    assert full["outcome"]["released"]
    assert case.packet.model_dump(mode="json") == frozen
    assert 0 < schema["verifier_ns"] <= schema["request_ns"]


def test_control_skips_semantic_recomputation(monkeypatch):
    def unexpected_call(*args, **kwargs):
        pytest.fail("schema-only timing path called the full predicate recomputation")

    monkeypatch.setattr(nodes_verifier, "resolver_node", unexpected_call)
    case = SimpleNamespace(packet=analytical_packet(), expected=expected_flow())
    schema = experiment.measure(case, case.packet, "decision_inversion", "schema_only")
    assert schema["outcome"]["released"]
    assert schema["outcome"]["unsupported_claim_released"]


def test_fault_acceptance_is_separate_from_the_unsupported_claim_metric():
    case = SimpleNamespace(packet=analytical_packet(), expected=expected_flow())
    full = experiment.measure(case, case.packet, "provenance_binding", "full")
    schema = experiment.measure(case, case.packet, "provenance_binding", "schema_only")
    assert full["verifier_input_hash"] == schema["verifier_input_hash"]
    assert not full["outcome"]["released"]
    assert schema["outcome"]["injected_fault_released"]
    assert not schema["outcome"]["unsupported_claim_released"]


def test_malformed_insufficiency_is_counted_separately_from_rejection():
    packet = analytical_packet()
    raw = deepcopy(packet.evidence_packet)
    raw["task_evidence"] = {}
    packet = packet.model_copy(update={"evidence_packet": raw, "evidence_packet_hash": experiment.stable_hash(raw)})
    case = SimpleNamespace(packet=packet, expected={})
    for method in experiment.METHODS:
        outcome = experiment.measure(case, packet, "decision_inversion", method)["outcome"]
        assert outcome["exception"]["stage"] == "verifier"
        assert not outcome["structured_rejection"]
        assert not outcome["released"]


def sample_measurements():
    parents = [{"case_id": "case1", "group_id": "g"}]
    protocol = {"parents": {"test": parents}, "seed": 7, "repetitions": 2,
                "scope": "fixture", "primary_timing": "clean"}
    rows = []
    for rep, case_id, variant, order in experiment.schedule(parents, 7, 2):
        row = {"repetition": rep, "case_id": case_id, "variant": variant, "order": order}
        for method, verifier_ns in (("full", 200_000), ("schema_only", 100_000)):
            accepted = variant in experiment.CLEAN or method == "schema_only"
            row[method] = {"verifier_input_hash": variant, "verifier_ns": verifier_ns, "request_ns": verifier_ns + 250_000,
                "outcome": {"stage_accepted": accepted, "released": accepted, "structured_rejection": not accepted, "exception": None,
                            "public_output_hash": "visible" if accepted else None,
                            "unsupported_claim_released": accepted and variant in experiment.FAULTS,
                            "injected_fault_released": accepted and variant in experiment.FAULTS, "clean_false_rejection": False}}
        rows.append(row)
    return protocol, rows


def test_balanced_pairs_and_counts_exclude_repeated_outcomes():
    protocol, rows = sample_measurements()
    order_counts = Counter((row["variant"], row["order"][0]) for row in rows)
    assert len(order_counts) == len(rows) and set(order_counts.values()) == {1}
    report = experiment.summarize(protocol, rows)
    assert report["timed_pairs"] == 14
    assert report["injected_faults"]["schema_only"]["injected_fault_released"] == 5
    assert report["injected_faults"]["full"]["released"] == 0
    assert report["by_variant"]["clean"]["verifier"]["paired_median_full_minus_schema_only_ms"] == .1


def test_pairing_rejects_missing_rows_and_divergent_inputs():
    protocol, rows = sample_measurements()
    with pytest.raises(RuntimeError, match="frozen schedule"):
        experiment.summarize(protocol, rows[1:])
    altered = deepcopy(rows)
    altered[0]["schema_only"]["verifier_input_hash"] = "other"
    with pytest.raises(RuntimeError, match="inputs differ"):
        experiment.summarize(protocol, altered)
