from copy import deepcopy
from types import SimpleNamespace

import pytest

from governance_evaluation.runtime import run_probe
from mars.app.graph import builder
from scripts import evaluate_reader_audit as audit
from tests.test_integration import analytical_packet


def test_public_reports_cannot_establish_exact_inventory():
    packet = analytical_packet()
    expected = audit.authorized_readers(packet)
    roles = ["eth_analyst"]
    report = builder.eth_node(packet)["endpoint_validation"]
    assert audit.diagnose(expected, roles, {roles[0]: report}) == {"localized_readers": None, "rows": None}
    changed = {**report, "targets": {"ethereum:0xa": "ethereum:different"}}
    assert audit.diagnose(expected, roles, {roles[0]: changed}) == {"localized_readers": roles, "rows": None}
    assert audit.diagnose(expected, [], {}) == {"localized_readers": [], "rows": {}}


def test_inventory_preserves_multiplicity_but_ignores_row_order():
    report = builder.eth_node(analytical_packet())
    rows = report["delivered_view"]["source_records"]
    rows.append({"source_row_id": "second"})
    original = audit.compact({"eth_analyst": report})
    rows.reverse()
    assert original == audit.compact({"eth_analyst": report})
    rows.append(deepcopy(rows[0]))
    assert original != audit.compact({"eth_analyst": report})


@pytest.mark.parametrize("variant", ["clean", "partial_response", "report_binding", "numeric_operand"])
def test_three_modes_observe_the_same_verified_result(variant):
    packet = analytical_packet()
    inputs = SimpleNamespace(packet=packet)
    archived = {mode: run_probe(packet, method=mode, variant=variant) for mode in ("mars", "direct")}
    row = audit.evaluate_trial({"case_id": "request", "group_id": "group"}, variant, archived, inputs, inputs,
                               audit.authorized_readers(packet))
    roles = ["eth_analyst"] if variant in audit.DELIVERY else []
    assert row["expected_readers"] == roles
    assert row["native_receipts_bind"]
    for mode, evidence in row["results"].items():
        assert evidence["final"] == {"localized_readers": roles, "rows": row["rows_received"]}
        assert evidence["replays"] == int(mode == "direct")


def test_native_receipt_mismatch_is_detected():
    result = builder.run_analytical(analytical_packet())
    verifier = next(stage for stage in result["stage_receipts"] if stage["agent"] == "verifier")
    verifier["input_fingerprint"] = "different"
    with pytest.raises(ValueError, match="do not bind"):
        audit.receipt_reports(result)
