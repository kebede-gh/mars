from copy import deepcopy
from types import SimpleNamespace
import pytest
from mars.app.schemas.evaluation_models import AnalyticalPacket, TaskSpec, TaskFamily, TargetPair
from mars.app.schemas.service_composition import stable_hash
from mars.app.graph.builder import run_analytical
from mars.app.graph.nodes_resolver import resolver_node
from mars.app.tools.research_scoring import score_prediction
from mars.app.tools.inputs import EvaluationCase, connected_groups
from mars.app.tools.diagnostics import FAULTS
from mars.app.tools.schedule import schedule, development_sample
from mars.app.schemas.study import StudyConfig
from scripts.replay_benchmark import ROOT, load_packets


def analytical_packet():
    data = {"source_records": [{"source_id": "aggregate_window", "source_row_id": "window",
        "source_chain": "ethereum", "source_tx": "0xa", "source_tx_uid": "ethereum:0xa"}],
        "task_evidence": {"activity_shift": {"earlier_activity_rate_per_second": 1.,
        "later_activity_rate_per_second": 2., "relative_activity_shift": 1., "events_per_subwindow": 4,
        "aggregate_ref": "window", "source_row_refs": ["aggregate_window:window"]}}}
    return AnalyticalPacket(query_id="example", query="Did the completed event rate increase?",
        task_spec=TaskSpec(task_family=TaskFamily.DIRECTIONAL_BRIDGE_FLOW_SHIFT,
            target_transactions=["ethereum:0xa"], strict_evidence_scope=True), evidence_packet=data,
        evidence_packet_hash=stable_hash(data))


def schedule_fixture():
    primary, robust = [], []
    families = [family.value for family in list(TaskFamily)[:5]]
    for suite, splits in (("analytical", (("dev", 20), ("validation", 10), ("test", 30))),
                           ("composition", (("dev", 12), ("validation", 6), ("test", 18)))):
        for family in families:
            for split, count in splits:
                for index in range(count):
                    primary.append(SimpleNamespace(suite=suite, case_id=f"{suite}-{family}-{split}-{index}", split=split,
                        group_id=f"{suite}-{family}-{split}-{index}", family=family, robustness=False,
                        expected={"decision_label": (True, False, None)[index % 3]}))
        for index in range(100 if suite == "analytical" else 60):
            robust.append(SimpleNamespace(suite=suite, case_id=f"{suite}-degraded-{index}", split="test", group_id=str(index),
                family=families[index % 5], robustness=True, expected={"decision_label": None}))
    return primary, robust


def expected_flow():
    return {"answerability": "answerable", "decision_label": True, "required_concepts": ["directional_activity_increased"],
            "evidence_groups": {"directional_activity_increased": [["aggregate_window:window"]]},
            "structured_labels": {"directional_activity_increased": True}}


def test_direct_control_receives_the_same_operators_and_evidence():
    packet = analytical_packet()
    results = {mode: run_analytical(packet, method=mode) for mode in ("mars", "direct", "eager")}
    for mode in results:
        assert results[mode]["decision_label"] is True
        assert results[mode]["claims"][0]["citation_refs"] == ["aggregate_window:window"]
        assert results[mode]["answer"] == results["mars"]["answer"]
    assert results["direct"]["agent_contributions"] == []
    assert results["direct"]["route_plan"]["proposal"] is None
    assert results["eager"]["executed_roles"] == 6
    assert packet.evidence_packet_hash == stable_hash(packet.evidence_packet)


@pytest.mark.parametrize("fault", FAULTS)
def test_faults_are_detected_without_gold_and_unchecked_control_is_explicit(fault):
    packet = analytical_packet()
    full = run_analytical(packet, fault=fault)
    control = run_analytical(packet, fault=fault, unchecked=True)
    assert not full["verification"]["accepted"]
    assert control["verification"]["accepted"] and control["verification"]["unchecked_diagnostic"]
    assert packet.evidence_packet_hash == stable_hash(packet.evidence_packet)


def test_clean_control_is_not_falsely_rejected():
    result = run_analytical(analytical_packet())
    assert result["verification"]["accepted"]
    assert result["verification"]["reason_codes"] == []
    assert result["explanation_contract_valid"]
    assert score_prediction(expected_flow(), result)["strict_success"] == 1


@pytest.mark.parametrize("role", ["verifier", "composer"])
def test_primary_downstream_removal_preserves_resolver(role):
    packet = analytical_packet()
    full, ablated = run_analytical(packet), run_analytical(packet, omitted_role=role)
    assert full["decision"] == ablated["decision"]
    for stage in ("supervisor", "eth_analyst", "resolver"):
        assert next(row for row in full["stage_receipts"] if row["agent"] == stage)["output_fingerprint"] == next(
            row for row in ablated["stage_receipts"] if row["agent"] == stage)["output_fingerprint"]


def test_primary_scope_is_closed_and_excludes_evaluator_labels():
    packet = analytical_packet().model_dump(mode="json")
    for key in ("expected_answer", "annotator_a", "gold", "answerability"):
        modified = deepcopy(packet)
        modified["evidence_packet"][key] = "forbidden"
        modified["evidence_packet_hash"] = stable_hash(modified["evidence_packet"])
        with pytest.raises(ValueError, match="evaluator labels"):
            AnalyticalPacket.model_validate(modified)
    altered = deepcopy(packet)
    altered["evidence_packet"]["task_evidence"]["activity_shift"].pop("relative_activity_shift")
    altered["evidence_packet_hash"] = stable_hash(altered["evidence_packet"])
    result = run_analytical(AnalyticalPacket.model_validate(altered))
    assert result["abstained"] and result["decision_label"] is None
    assert "relative change" in result["answer"]
    assert result["executed_roles"] == 3


def test_nonfinite_numeric_text_cannot_become_a_negative_decision():
    from mars.app.tools.analytical_rules import invalid_numeric_fields
    assert invalid_numeric_fields({"asset_match": True, "consistency_score": .9}) == []
    packet = analytical_packet().model_dump(mode="json")
    packet["evidence_packet"]["task_evidence"]["activity_shift"]["relative_activity_shift"] = "NaN"
    packet["evidence_packet_hash"] = stable_hash(packet["evidence_packet"])
    result = run_analytical(AnalyticalPacket.model_validate(packet))
    assert result["abstained"] and result["decision_label"] is None


def test_solana_identifiers_and_unique_legacy_aliases():
    spec = TaskSpec(target_transactions=["solana:AbCd", "ethereum:0xABCD"],
                    target_tx_pairs=[TargetPair(left="ethereum:0xABCD", right="solana:AbCd")])
    assert spec.target_transactions == ["solana:AbCd", "ethereum:0xabcd"]
    assert spec.target_tx_pairs[0].right == "solana:AbCd"
    from mars.app.tools.evidence_scope import resolve_alias
    assert resolve_alias("solana:abcd", {"solana:AbCd"}) == "solana:AbCd"
    assert resolve_alias("solana:abcd", {"solana:AbCd", "solana:aBcD"}) is None
    from mars.app.tools.evidence_scope import row_refs
    assert "protocol_record:bridge:episode" in row_refs({"source_id": "protocol_record", "source_row_id": "bridge:episode"})
    assert not any("protocol_record:protocol_record:" in ref for ref in row_refs({"source_id": "protocol_record", "source_row_id": "bridge:episode"}))


def test_missing_predictions_cannot_manufacture_perfect_evidence():
    metrics = score_prediction(expected_flow(), {"abstained": True, "claims": []})
    assert metrics["evidence_claim_f1"] == metrics["required_claim_support"] == metrics["strict_success"] == 0


def test_alternative_groups_and_self_declared_support_are_separate():
    expected = {**expected_flow(), "evidence_groups": {"directional_activity_increased": [["a"], ["b"]]}}
    prediction = {"decision_label": True, "abstained": False, "answer": "Grounded", "explanation_contract_valid": True,
        "claims": [{"concept": "directional_activity_increased", "structured_value": True, "status": "accepted",
                    "citation_refs": ["b"], "support_grade": "direct"}]}
    scores = score_prediction(expected, prediction)
    assert scores["required_claim_support"] == 1 and scores["evidence_claim_f1"] < 1
    prediction["claims"][0]["citation_refs"] = ["outside"]
    assert score_prediction(expected, prediction)["unsupported_accepted_claim_rate"] == 1


def test_abstention_requires_proof_and_contradictions_cannot_pass():
    expected = {"should_abstain": True, "required_concepts": ["evidence_insufficiency"],
                "evidence_groups": {"evidence_insufficiency": [["witness"]]}}
    assert score_prediction(expected, {"abstained": True, "claims": []})["strict_success"] == 0
    full = run_analytical(analytical_packet())
    contradictory = deepcopy(full["claims"][0])
    contradictory["structured_value"] = False
    full["claims"].append(contradictory)
    result = score_prediction(expected_flow(), full)
    assert result["contradictory_accepted_claims"] == 1 and result["strict_success"] == 0


def test_transitive_source_groups_are_not_broken_by_task_family():
    def case(identity, keys, family):
        return SimpleNamespace(case_id=identity, group_id=identity, split="test", leakage_keys=keys, family=family)
    groups = connected_groups([case("a", ["tx:1"], "one"), case("b", ["tx:1", "window:2"], "two"),
                               case("c", ["window:2"], "three")])
    assert len(set(groups.values())) == 1


def test_incomplete_pairs_cannot_silently_change_the_scientific_sample():
    import pandas as pd
    from mars.app.tools.statistics import joint_source_group_effect
    frame = pd.DataFrame([{"case_id": case, "group_id": "g", "composition_family": "f", "mode": mode, "score": 1.}
        for case, mode in (("a", "mars"), ("a", "direct"), ("b", "mars"))])
    with pytest.raises(RuntimeError, match="silently intersected"):
        joint_source_group_effect(frame, treatment="mars", control="direct", metric="score", seed=1)


def test_qualified_keys_and_schedule_invariants():
    from mars.app.storage.research_store import ResearchStore
    assert ResearchStore.observation_key("same", "mars", 1, "analytical") != ResearchStore.observation_key("same", "mars", 1, "composition")
    primary, robust = schedule_fixture()
    assert len(development_sample(primary, StudyConfig().random_seed)) == 15
    items = schedule(StudyConfig(), "full", primary, robust)
    assert len(items) == 2870
    assert len({item.case.case_id for item in items if item.diagnostic}) == 10


def test_review_reuse_requires_every_visible_field_to_match():
    from mars.app.tools.review import exact_reuse
    packets = [{"review_id": str(index), "answer": "unchanged", "claims": ["claim"], "packet_hash": str(index)} for index in range(60)]
    assert exact_reuse(packets, deepcopy(packets))
    changed = deepcopy(packets)
    changed[0]["claims"] = ["different"]
    assert not exact_reuse(packets, changed)


def test_scoring_audits_delivered_operands_without_trusting_output_grades():
    from mars.app.tools.metrics import observation_metric
    packet = analytical_packet()
    result = run_analytical(packet)
    result["decision"]["observation"]["later_activity_rate_per_second"] = 9000
    metrics = observation_metric({"result": result}, expected_flow(), reference_packet=packet)
    assert metrics["unsupported_accepted_claim_rate"] == 1 and metrics["strict_success"] == 0


def test_composition_strata_cannot_select_services():
    from tests.test_system import case_fixture, predicates
    from mars.app.tools.discovery import _governed_rule_selection
    case = case_fixture()
    altered = case.model_copy(update={"split": "test", "group_id": "unrelated", "analytical_task_family": TaskFamily.LARGE_TRANSFER_QUALIFICATION})
    assert _governed_rule_selection(case, predicates()).choices == _governed_rule_selection(altered, predicates()).choices


def test_archive_reader_does_not_create_or_migrate_databases(tmp_path):
    import sqlite3
    from mars.app.tools.reference_analysis import read_archive
    from mars.app.tools.integrity import sha256
    path = tmp_path/"archive.sqlite"
    with pytest.raises(Exception):
        read_archive(path)
    assert not path.exists()
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE observations(status TEXT, payload_json TEXT)")
        connection.execute("INSERT INTO observations VALUES ('completed', '{}')")
    before = sha256(path)
    assert read_archive(path) == [{}] and sha256(path) == before


def test_development_predicate_parity():
    primary, _ = load_packets(ROOT / "benchmarks")
    dev = [case for case in primary if case.suite == "analytical" and case.split == "dev"]
    assert len(dev) == 100
    for case in dev:
        result = run_analytical(case.packet)
        assert result["decision_label"] == case.expected["decision_label"], case.case_id
        assert result["abstained"] == bool(case.expected["should_abstain"]), case.case_id
