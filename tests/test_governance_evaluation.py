from copy import deepcopy
import json
from types import SimpleNamespace

import pytest
from mars.app.graph.builder import run_analytical
from mars.app.schemas.service_composition import stable_hash
from governance_evaluation.runtime import run_probe, METHODS
from governance_evaluation.study import Store, select_parents, metric_rows, paired_effect
from governance_evaluation.timing import decision_hash, SerialExecutor, validate_batch
from tests.test_integration import analytical_packet


@pytest.mark.parametrize("method", ["mars", "direct", "eager"])
def test_hooks_preserve_the_original_clean_computation(method):
    packet = analytical_packet()
    before = packet.model_dump(mode="json")
    actual = run_probe(packet, method=method, variant="clean")
    expected = run_analytical(packet, method=method)
    assert decision_hash(actual["result"]) == decision_hash(expected)
    assert actual["result"]["executed_roles"] == expected["executed_roles"]
    assert not any(event["scope_violation"] or event["report_binding_error"] for event in actual["delivery_events"])
    assert packet.model_dump(mode="json") == before


@pytest.mark.parametrize("method", METHODS)
def test_trusted_digest_corruption_is_a_shared_input_rejection(method):
    result = run_probe(analytical_packet(), method=method, variant="trusted_packet_tamper")
    assert result["error"] == "trusted_input_digest_rejected"
    assert result["adapter_executions"] == 0 and result["result"] is None


@pytest.mark.parametrize("variant", ["plan_unavailable", "plan_document", "plan_qos"])
def test_native_rejection_precedes_any_adapter(variant):
    result = run_probe(analytical_packet(), method="mars", variant=variant)
    assert result["error"] == "plan_rejected_before_execution"
    assert not result["admission"]["accepted"] and result["adapter_executions"] == 0


def test_direct_does_not_get_an_invented_plan_interface():
    result = run_probe(analytical_packet(), method="direct", variant="plan_qos")
    assert not result["applicable"]


@pytest.mark.parametrize("variant", ["plan_wrong_operation", "plan_version"])
def test_structural_checks_are_not_claimed_to_validate_semantics_or_versions(variant):
    result = run_probe(analytical_packet(), method="mars", variant=variant)
    assert result["admission"]["accepted"]  # Report the real validator's blind spots.
    assert result["result"]["committed"]


def test_valid_plan_alternative_is_not_rejected():
    packet = analytical_packet()
    result = run_probe(packet, method="mars", variant="plan_valid_alternative")
    assert result["admission"]["accepted"]
    assert decision_hash(result["result"]) == decision_hash(run_analytical(packet))


def test_stale_delivery_is_not_authenticated_by_rehashing():
    packet = analytical_packet()
    raw = deepcopy(packet.evidence_packet)
    raw["source_records"][0]["source_tx"] = "Other"
    raw["source_records"][0]["source_tx_uid"] = "ethereum:Other"
    raw["source_records"][0]["source_row_id"] = "other-window"
    donor = packet.model_copy(update={"evidence_packet": raw, "evidence_packet_hash": stable_hash(raw)})
    full = run_probe(packet, method="mars", variant="stale_response", donor=donor)
    raw_control = run_probe(packet, method="mars_raw_reads", variant="stale_response", donor=donor)
    assert full["delivery_events"][0]["scope_violation"]
    assert not full["delivery_events"][0]["reported_complete"]
    assert raw_control["delivery_events"][0]["wrong_endpoint_report"]
    assert not full["delivery_events"][0]["response_digest_is_authentication"]


def test_out_of_scope_delivery_is_measured_independently_of_self_report():
    probe = run_probe(analytical_packet(), method="mars", variant="extra_scope")
    assert probe["delivery_events"][0]["scope_violation"]


def test_invalid_insufficiency_value_retains_defensive_exception_trace():
    packet = analytical_packet()
    data = deepcopy(packet.evidence_packet)
    data["task_evidence"].pop("activity_shift")
    packet = packet.model_copy(update={"evidence_packet": data, "evidence_packet_hash": stable_hash(data)})
    probe = run_probe(packet, method="mars", variant="decision_inversion")
    assert probe["result"] is None and probe["error"] == "candidate_contract_exception"
    assert "evidence insufficiency" in probe["exception"]["traceback"]


@pytest.mark.parametrize("variant", ["decision_inversion", "numeric_operand", "out_of_scope_citation", "provenance_binding", "contradictory_claims"])
def test_release_checks_and_schema_control_have_different_responsibilities(variant):
    packet = analytical_packet()
    full = run_probe(packet, method="mars", variant=variant)
    schema = run_probe(packet, method="mars_schema_verifier", variant=variant)
    assert not full["result"]["verification"]["accepted"]
    assert schema["result"]["verification"]["accepted"]
    assert full["input_fingerprint"] == schema["input_fingerprint"]


def test_resume_refuses_tampered_records_and_preserves_failure_events(tmp_path):
    store = Store(tmp_path/"records.sqlite")
    try:
        store.put("key", {"status": "failed", "traceback": "original"})
        with pytest.raises(RuntimeError, match="overwritten"):
            store.put("key", {"status": "completed"})
        store.put("key", {"status": "completed"}, retry_failed=True)
        assert store.conn.execute("SELECT COUNT(*) FROM failures").fetchone()[0] == 1
        store.conn.execute("UPDATE observations SET payload='{}'")
        with pytest.raises(RuntimeError, match="tampered"):
            store.rows()
    finally:
        store.close()


def test_parent_selection_does_not_depend_on_a_condition_result():
    cases = [SimpleNamespace(case_id=f"{split}-{family}-{label}", split=split, family=family,
        group_id=str(label), expected={"decision_label": label})
        for split in ("dev", "test") for family in ("a", "b") for label in (True, False, None)]
    selected = select_parents(cases, "dev", 42)
    assert len(selected) == 6 and all(case.split == "dev" for case in selected)
    assert [case.case_id for case in selected] == [case.case_id for case in select_parents(list(reversed(cases)), "dev", 42)]


def test_inference_averages_faults_within_parent_cases():
    rows = [{"parent_case_id": f"case-{parent}", "group_id": "shared", "family": str(parent % 2),
             "method": method, "value": 1. if method == "mars" else 0.}
            for parent in range(4) for method in ("mars", "direct") for _ in range(6)]
    result = paired_effect(rows, "mars", "direct", "value", 42)
    assert result["n"] == 4 and result["source_groups"] == 1 and result["parent_wins"] == 4


def test_fresh_timing_resume_checks_identity_and_all_cases(tmp_path):
    path = tmp_path/"batch.json"
    value = {"protocol_hash": "hash", "observations": [{"case_id": str(i)} for i in range(150)]}
    value["batch_hash"] = stable_hash(value)
    path.write_text(json.dumps(value))
    assert validate_batch(path, {"protocol_hash": "hash", "timing_cases": [str(i) for i in range(150)]})
    with pytest.raises(RuntimeError, match="identity"):
        validate_batch(path, {"protocol_hash": "different"})


def test_pairing_discloses_routing_specific_fault_opportunities():
    rows = [{"parent_case_id": "one", "group_id": "shared", "family": "a", "variant": "common",
             "method": method, "value": 0.} for method in ("mars", "eager")]
    rows.append({**rows[-1], "variant": "eager_only_reader", "value": 1.})
    report = paired_effect(rows, "mars", "eager", "value", 42)
    assert report["effect"] == 0 and report["excluded_unshared_opportunities"] == [["one", "eager_only_reader"]]


def test_serial_thread_sensitivity_reexecutes_functions():
    calls = []
    with SerialExecutor() as pool:
        result = pool.submit(lambda: calls.append("ran") or 7).result()
    assert result == 7 and calls == ["ran"]
