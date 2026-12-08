from copy import deepcopy
from itertools import product
from types import SimpleNamespace

import pytest

from followup_evaluation import pilot, recovery
from followup_evaluation.study import read, save
from mars.app.graph.builder import run_analytical
from mars.app.schemas.evaluation_models import AnalyticalPacket
from mars.app.schemas.service_composition import stable_hash
from tests.test_integration import analytical_packet


def dual_packet():
    raw = analytical_packet().model_dump(mode="json")
    raw["task_spec"]["target_transactions"].append("solana:End")
    raw["evidence_packet"]["source_records"][0].update(
        destination_chain="solana", destination_tx="End", destination_tx_uid="solana:End"
    )
    raw["evidence_packet_hash"] = stable_hash(raw["evidence_packet"])
    return AnalyticalPacket.model_validate(raw)


@pytest.mark.parametrize("method,scenario", list(product(recovery.METHODS, recovery.SCENARIOS)))
def test_recovery_conformance(tmp_path, method, scenario):
    packet = dual_packet()
    assert recovery.eligible(packet)
    original = stable_hash(packet.model_dump(mode="json"))
    reference = recovery.analytical_payload(run_analytical(packet, method="direct"))
    row = recovery.replay(packet, method, scenario, tmp_path/"replay.sqlite")
    metrics = recovery.assess(row, scenario, stable_hash(reference), packet)
    assert metrics["expected_disposition"] and metrics["correct_fault_attribution"]
    assert not metrics["unsafe_release"]
    if scenario in {"unapproved_version", "wrong_operation"}:
        assert row["reader_calls"] == 0
    elif scenario in {"approved_version_change", "stale_response", "extra_scope", "partial_response", "interrupted"}:
        assert row["attempts"] == 2
        assert row["checkpoint_reuses"] == (0 if method == "direct_request" else 1)
    assert stable_hash(packet.model_dump(mode="json")) == original


def test_assessor_detects_wrongly_bound_release_even_with_correct_decision(tmp_path):
    packet = dual_packet()
    reference = recovery.analytical_payload(run_analytical(packet, method="direct"))
    row = recovery.replay(packet, "mars_stage", "clean", tmp_path/"replay.sqlite")
    corrupt = deepcopy(row)
    next(event for event in corrupt["events"] if event["event"] == "evidence_bound")["delivery_hash"] = "foreign"
    assert recovery.assess(corrupt, "clean", stable_hash(reference), packet)["unsafe_release"]


@pytest.mark.parametrize("method,policy", pilot.TREATMENTS)
def test_pilot_preserves_all_analytical_and_receipt_fields(method, policy):
    single, dual = analytical_packet(), dual_packet()
    raw_gap = single.model_dump(mode="json")
    raw_gap["evidence_packet"]["task_evidence"] = {}
    raw_gap["evidence_packet_hash"] = stable_hash(raw_gap["evidence_packet"])
    gap = AnalyticalPacket.model_validate(raw_gap)
    cases = [SimpleNamespace(case_id=str(i), packet=packet) for i, packet in enumerate((single, dual, gap))]
    original = [pilot.output_digest(run_analytical(case.packet, method=method)) for case in cases]
    record = pilot.measure_batch(cases, method, policy, 2)
    assert [row["output_hash"] for row in record["rows"]] == original
    assert {row["stratum"] for row in record["rows"]} == {"single", "dual", "gap"}


def test_checked_output_rejects_tampered_json(tmp_path):
    path = tmp_path/"result.json"
    save(path, {"status": "blocked"})
    assert read(path) == {"status": "blocked"}
    path.write_text(path.read_text().replace("blocked", "changed"))
    with pytest.raises(RuntimeError, match="record changed"):
        read(path)
