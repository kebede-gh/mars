from __future__ import annotations
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from mars.app.api import app
from mars.app.schemas.service_composition import (
    CompositionEvaluatorCase, CompositionFamily, CompositionGold, CompositionGoldCase, CompositionTaskSpec,
    NoveltyStratum, ServiceCard, ServiceField, ServiceEdge, SemanticChoice, SemanticServiceSelection, stable_hash,
)
from mars.app.schemas.evaluation_models import TaskFamily, ExpectedAnswer
from mars.app.schemas.study import StudyConfig
from mars.app.storage.research_store import ResearchStore
from mars.app.tools import study
from mars.app.tools.engine import run_query, resolve, render, references
from mars.app.tools.research_scoring import score_prediction
from mars.app.tools.integrity import contained, manifest_files, sha256
from mars.app.tools.inputs import evaluator_view
from mars.app.tools.service_composition_registry import CompositionPlanValidator, SemanticPlanCompiler
from mars.app.tools.service_composition_adapters import FrozenServiceAdapterExecutor
from mars.app.tools.discovery import _governed_rule_selection
from mars.app.tools.statistics import _holm, joint_source_group_effect
from mars.app.tools.supervisor_rpc import SupervisorRPC


def predicates():
    return json.loads(Path("configs/predicates.json").read_text())


def case_fixture():
    specs = [
        ("mars.flow.window.read", "eth_analyst", "evidence_scope_ref", "flow_observation", "flow_observation", ["task_evidence.activity_shift"]),
        ("mars.flow.analyze", "resolver", "flow_observation", "analytical_decision", "analytical_decision", ["task_evidence.activity_shift"]),
        ("mars.evidence.verify", "verifier", "analytical_decision", "verified_decision", "evidence_verification", ["incoming_view"]),
        ("mars.answer.compose", "composer", "verified_decision", "analytical_outcome", "structured_answer", ["incoming_view"]),
    ]
    cards, offers = [], {}
    for sid, owner, input_type, output_type, capability, fields in specs:
        description = predicates()["services"].get(sid, {}).get("predicate", "Read or validate the declared frozen observations.")
        cards.append(ServiceCard(service_id=sid, adapter_id="frozen::"+sid, display_name=sid, description=description,
            owner_role=owner, chain="cross_chain", documentation_refs=["contract"], capability_phrases=[capability],
            inputs=[ServiceField(name="input", type=input_type)], outputs=[ServiceField(name="output", type=output_type)],
            median_latency_ms=1))
        offers[sid] = [{"capability": capability, "documentation_ref": "contract", "evidence_fields": fields}]
    contract = {"schema_version": "mars-semantic-composition-contract", "reviewed": True,
        "requirements": [{"requirement_id": capability, "capability": capability, "rationale": "Requested pipeline"}
                         for capability in ("flow_observation", "analytical_decision", "evidence_verification", "structured_answer")],
        "slots": [{"slot_id": "analysis", "request": "Compare completed event rates in consecutive windows.", "output_type": "analytical_decision"}],
        "service_capabilities": offers}
    observation = {"earlier_activity_rate_per_second": 1.0, "later_activity_rate_per_second": 2.0,
                   "relative_activity_shift": 1.0, "events_per_subwindow": 4, "aggregate_ref": "activity:sample",
                   "source_row_refs": ["aggregate_window:activity:sample"]}
    packet = {"composition_contract": contract, "task_evidence": {
        "source_records": [{"source_id": "aggregate_window", "source_row_id": "activity:sample"}],
        "task_evidence": {"activity_shift": observation}}}
    task = CompositionTaskSpec(request_id="request", base_case_id="base", request="Compare completed event rates in consecutive windows.",
        required_output_type="analytical_outcome", hard_constraints={"offline_replay": True, "evidence_scope_ref_available": True},
        evidence_scope_refs=["aggregate_window:activity:sample"], permitted_service_ids=[card.service_id for card in cards])
    return CompositionEvaluatorCase(case_id="case", split="dev", group_id="source", composition_family=CompositionFamily.CONSTRAINED_COMPOSITION,
        analytical_task_family=TaskFamily.DIRECTIONAL_BRIDGE_FLOW_SHIFT, novelty_stratum=NoveltyStratum.SEMANTIC,
        task_spec=task, service_cards=cards, evidence_packet=packet, evidence_packet_hash=stable_hash(packet), leakage_keys=["source:sample"])


def plan(case):
    selected = _governed_rule_selection(case, predicates())
    result = SemanticPlanCompiler().compile(case, selected)
    assert result.status == "compiled", result
    return result.proposal


def test_complete_pipeline_and_input_immutability():
    case = case_fixture()
    before = case.model_dump(mode="json")
    result = run_query(case, predicates())
    assert result["committed"] and result["decision_label"] is True
    assert result["claims"][0]["status"] == "accepted"
    assert "aggregate_window:activity:sample" in result["claims"][0]["citation_refs"]
    assert case.model_dump(mode="json") == before
    assert {row["agent"] for row in result["agent_contributions"]} == {"supervisor", "eth_analyst", "resolver", "verifier", "composer"}


@pytest.mark.parametrize("role", ["supervisor", "eth_analyst", "resolver", "verifier", "composer"])
def test_ablation_withholds_role_output(role):
    case = case_fixture()
    result = run_query(case, predicates(), omitted_role=role)
    assert role not in {row["agent"] for row in result["agent_contributions"]}
    if role == "supervisor":
        assert not result["committed"] and not result["executions"]
    elif role == "composer":
        assert result["answer"] == "" and result["decision_label"] is True
    elif role == "verifier":
        assert result["claims"][0]["status"] == "unresolved"
    else:
        assert result["abstained"]


@pytest.mark.parametrize("role", ["verifier", "composer"])
@pytest.mark.parametrize("outcome", ["positive", "negative", "insufficient"])
def test_downstream_role_ablation_preserves_upstream_results(role, outcome):
    case = case_fixture()
    packet = deepcopy(case.evidence_packet)
    observation = packet["task_evidence"]["task_evidence"]["activity_shift"]
    if outcome == "negative":
        observation.update(later_activity_rate_per_second=0.5, relative_activity_shift=-0.5)
    elif outcome == "insufficient":
        observation.pop("relative_activity_shift")
    case = case.model_copy(update={"evidence_packet": packet, "evidence_packet_hash": stable_hash(packet)})
    control = run_query(case, predicates())
    ablated = run_query(case, predicates(), omitted_role=role)
    assert control["decision_label"] is {"positive": True, "negative": False, "insufficient": None}[outcome]
    for field in ("committed", "proposal", "validation", "selection", "compilation",
                  "semantic_validation", "decision", "decision_label", "abstained"):
        assert ablated[field] == control[field], field
    control_traces = {row["agent"]: row["output_fingerprint"] for row in control["agent_contributions"]}
    ablated_traces = {row["agent"]: row["output_fingerprint"] for row in ablated["agent_contributions"]}
    retained_roles = ["supervisor", "eth_analyst", "resolver"]
    if role == "composer":
        retained_roles.append("verifier")
        assert ablated["answer"] == "" and ablated["claims"] == control["claims"]
    else:
        assert all(claim["status"] == "unresolved" for claim in ablated["claims"])
    for retained in retained_roles:
        assert ablated_traces[retained] == control_traces[retained], retained
    assert role not in ablated_traces
    assert stable_hash(case.evidence_packet) == case.evidence_packet_hash


@pytest.mark.parametrize("field", ["earlier_activity_rate_per_second", "later_activity_rate_per_second", "relative_activity_shift"])
def test_missing_operands_are_not_negative_answers(field):
    case = case_fixture()
    packet = deepcopy(case.evidence_packet)
    packet["task_evidence"]["task_evidence"]["activity_shift"].pop(field)
    case = case.model_copy(update={"evidence_packet": packet, "evidence_packet_hash": stable_hash(packet)})
    result = run_query(case, predicates())
    assert result["abstained"] and result["decision_label"] is None
    assert field in " ".join(result["decision"]["gaps"])


@pytest.mark.parametrize("amount,threshold,expected", [(10,10,True), (9,10,False), (0,0,True)])
def test_qualification_threshold_boundary(amount, threshold, expected):
    packet = {"source_records": [], "task_evidence": {"large_transfer_threshold": {"observed_amount": amount, "threshold": threshold}}}
    result = resolve(packet, "mars.large_transfer.analyze", {})
    assert result["value"] is expected


def test_nan_is_insufficiency():
    result = resolve({"task_evidence": {"large_transfer_threshold": {"observed_amount": float("nan"), "threshold": 10}}},
                     "mars.large_transfer.analyze", {})
    assert result["gaps"] and result["value"] is None


@pytest.mark.parametrize("identity", ["bridge:episode", "protocol_record:bridge:episode"])
def test_protocol_record_reference_has_one_namespace(identity):
    packet = {"source_records": [{"source_id": "protocol_record", "source_row_id": identity}]}
    assert references(packet, {}) == ["protocol_record:bridge:episode"]


def test_bridge_projection_keeps_citable_lineage_without_restoring_hidden_facts():
    source_record = {"source_id": "protocol_record", "source_row_id": "bridge:episode", "episode_id": "bridge:episode",
        "source_chain": "ethereum", "source_tx": "0xa", "source_tx_uid": "ethereum:0xa",
        "destination_chain": "solana", "destination_tx": "AbC", "destination_tx_uid": "solana:AbC",
        "protocol_message_id": "message", "source_ref": "provider.parquet:1",
        "destination_ref": "provider.parquet:1:destination"}
    source = {"source_records": [source_record]}
    source_before = deepcopy(source)
    incoming = FrozenServiceAdapterExecutor._chain_view(source, "ethereum", "ethereum.transaction.read")
    before = deepcopy(incoming)
    contract = SimpleNamespace(service_capabilities={"wormhole.transfer.status": [
        SimpleNamespace(evidence_fields=["protocol_message_id"])]})
    view = FrozenServiceAdapterExecutor._bridge_view(source, incoming,
        SimpleNamespace(service_id="wormhole.transfer.status"), contract)
    required = {"protocol_record:bridge:episode", "ethereum:0xa", "solana:AbC",
                "provider.parquet:1", "provider.parquet:1:destination"}
    assert required <= set(references(view, {}))
    assert "solana:abc" not in references(view, {})
    assert "destination_tx" not in view["source_records"][0]
    assert "destination_ref" not in view["source_records"][0]
    assert incoming == before and source == source_before


@pytest.mark.parametrize("operation,insufficient", [("mars.completion.analyze", False), ("mars.association.analyze", True)])
def test_protocol_citations_support_answer_and_insufficiency(operation, insufficient):
    row = {"source_id": "protocol_record", "source_row_id": "bridge:episode",
           "source_chain": "ethereum", "source_tx": "0xa", "protocol_message_id": "message"}
    packet = {"source_records": [row], "task_evidence": {}, "composition_execution": {}}
    if insufficient:
        packet["composition_execution"]["association_membership_contract"] = "delivered_protocol_memberships"
        packet["task_evidence"]["candidate_observation"] = {"transaction_pair": ["ethereum:0xa", None],
            "protocol_message_ids": ["message"], "source_row_refs": ["ethereum:0xa"]}
    else:
        packet["task_evidence"]["completion_latency"] = {"observed_completion_latency_seconds": 5,
            "median_completion_latency_seconds": 10, "completion_latency_rank": 1, "maximum_faster_half_rank": 6,
            "cohort_size": 12, "aggregate_ref": "cohort:sample"}
    decision = resolve(packet, operation, {"target_transactions": ["ethereum:0xa"]})
    assert decision["value"] is (None if insufficient else True)
    concept = decision["concept"]
    required = ["protocol_record:bridge:episode"]
    if not insufficient:
        required.append("aggregate_window:cohort:sample")
    expected = {"answerability": "abstain" if insufficient else "answerable", "decision_label": decision["value"],
                "required_concepts": [concept], "evidence_groups": {concept: [required]}}
    prediction = {"abstained": insufficient, "decision_label": decision["value"], "claims": [{"concept": concept,
                  "status": "accepted", "structured_value": True if insufficient else decision["value"],
                  "citation_refs": decision["evidence_refs"], "support_grade": "direct"}]}
    prediction.update(answer="A grounded explanation", explanation_contract_valid=True)
    assert score_prediction(expected, prediction)["strict_success"] == 1


def test_wrong_packet_hash_and_gold_subclass_rejected():
    case = case_fixture()
    with pytest.raises(RuntimeError, match="hash changed"):
        run_query(case.model_copy(update={"evidence_packet_hash": "0"*64}), predicates())
    with pytest.raises(ValueError):
        run_query(case, predicates(), oracle_selection=object())
    payload = case.model_dump(mode="json")
    payload["gold"] = {}
    with pytest.raises(ValidationError):
        CompositionEvaluatorCase.model_validate(payload)
    nested = case.model_dump(mode="json")
    nested["evidence_packet"]["expected_answer"] = {"decision_label": True}
    with pytest.raises(ValidationError, match="evaluator labels"):
        CompositionEvaluatorCase.model_validate(nested)
    payload = case.model_dump(mode="json")
    payload.update(schema_version="mars-service-composition-gold-v1", gold={"feasible": True,
        "required_service_ids": ["mars.flow.analyze"], "final_answer": {}}, annotator_a={}, annotator_b={}, adjudication={})
    with pytest.raises(TypeError, match="evaluator packets only"):
        run_query(CompositionGoldCase.model_validate(payload), predicates())


@pytest.mark.parametrize("violation", ["cycle", "binding", "unknown", "unavailable", "qos", "provenance"])
def test_commit_validator_rejects_invalid_plans(violation):
    case = case_fixture()
    proposal = plan(case)
    if violation == "cycle":
        proposal = proposal.model_copy(update={"dependency_edges": [*proposal.dependency_edges,
            ServiceEdge(source_service=proposal.ordered_service_ids[-1], target_service=proposal.ordered_service_ids[0])]})
    elif violation == "binding":
        proposal = proposal.model_copy(update={"bindings": [proposal.bindings[0].model_copy(update={"target_field": "missing"}), *proposal.bindings[1:]]})
    elif violation == "unknown":
        proposal = proposal.model_copy(update={"ordered_service_ids": ["unknown.service", *proposal.ordered_service_ids[1:]]})
    elif violation == "unavailable":
        case = case.model_copy(update={"task_spec": case.task_spec.model_copy(update={"unavailable_service_ids": [proposal.ordered_service_ids[0]]})})
    elif violation == "qos":
        case = case.model_copy(update={"task_spec": case.task_spec.model_copy(update={"maximum_latency_ms": 1})})
    else:
        proposal = proposal.model_copy(update={"capability_claims": []})
    validation = CompositionPlanValidator().validate(case.task_spec, case.service_cards, proposal)
    assert not validation.accepted and validation.canonical_plan_hash is None
    with pytest.raises(RuntimeError, match="rejected"):
        FrozenServiceAdapterExecutor().execute(case, validation, proposal)


def test_bound_search_never_certifies_exhaustion_as_infeasible():
    case = case_fixture()
    selection = _governed_rule_selection(case, predicates())
    result = SemanticPlanCompiler(node_limit=1).compile(case, selection)
    assert result.status == "unknown" and result.proof_hash is None


def test_unavailable_matching_operation_cannot_change_meaning():
    case = case_fixture()
    case = case.model_copy(update={"task_spec": case.task_spec.model_copy(update={"unavailable_service_ids": ["mars.flow.analyze"]})})
    result = run_query(case, predicates())
    assert not result["committed"] and result["abstained"]


def test_distinct_valid_bindings_are_accepted_without_gold():
    case = case_fixture()
    first = plan(case)
    alternate = case.service_cards[0].model_copy(update={"service_id": "ethereum.transaction.read", "adapter_id": "frozen::ethereum.transaction.read"})
    cards = [*case.service_cards, alternate]
    task = case.task_spec.model_copy(update={"permitted_service_ids": [card.service_id for card in cards]})
    original_id = case.service_cards[0].service_id
    payload = first.model_dump(mode="json")
    payload["ordered_service_ids"] = [alternate.service_id if sid == original_id else sid for sid in payload["ordered_service_ids"]]
    for binding in payload["bindings"]:
        if binding["source_service"] == original_id:
            binding["source_service"] = alternate.service_id
    for edge in payload["dependency_edges"]:
        if edge["source_service"] == original_id:
            edge["source_service"] = alternate.service_id
    for claim in payload["capability_claims"]:
        if claim["service_id"] == original_id:
            claim["service_id"] = alternate.service_id
    second = type(first).model_validate(payload)
    validator = CompositionPlanValidator()
    assert validator.validate(task, cards, first).accepted
    assert validator.validate(task, cards, second).accepted


def test_solana_alias_collisions_do_not_authorize_endpoint_validation():
    from mars.app.tools.engine import endpoint_validation
    receipt = {"owner_role": "sol_analyst", "delivered_view": {"source_records": [
        {"source_chain": "solana", "source_tx": "AbC"}, {"source_chain": "solana", "source_tx": "aBc"}]}}
    report = endpoint_validation([receipt], {"target_transactions": ["solana:abc"]})
    assert not report["complete"]
    assert report["identities"]["solana:abc"] == ["solana:AbC", "solana:aBc"]


def test_role_ablation_cannot_read_canonical_stores(monkeypatch):
    import builtins
    original = builtins.open
    def guarded(file, *args, **kwargs):
        assert "canonical" not in str(file)
        return original(file, *args, **kwargs)
    case, specifications = case_fixture(), predicates()
    monkeypatch.setattr(builtins, "open", guarded)
    result = run_query(case, specifications, omitted_role="eth_analyst")
    assert result["abstained"]


def test_documentation_reference_mismatch():
    case = case_fixture()
    packet = deepcopy(case.evidence_packet)
    packet["composition_contract"]["service_capabilities"]["mars.flow.analyze"][0]["documentation_ref"] = "wrong"
    with pytest.raises(ValueError, match="unknown service document"):
        SemanticPlanCompiler().slot_candidates(case.model_copy(update={"evidence_packet": packet}))


def test_presentation_missing_field_punctuation_and_protocol_identifiers():
    decision = {"concept": "evidence_insufficiency", "gaps": ["task_evidence.threshold."],
                "observation": {"protocol_message_ids": ["message-A"]}, "evidence_refs": ["record:A"]}
    before = deepcopy(decision)
    text = render(decision, verified=True)
    assert "cutoff" in text and "message-A" in text and "[record:A]" in text
    assert "The evidence is insufficient" in text
    assert "insufficient: ." not in text and ".." not in text
    assert decision == before


@pytest.mark.parametrize("value", [True, False])
def test_presentation_rejects_an_analytical_label_on_insufficiency(value):
    with pytest.raises(ValueError, match="cannot carry an analytical decision value"):
        render({"concept": "evidence_insufficiency", "value": value}, verified=True)


def test_presentation_requires_an_explicit_value_for_an_analytical_claim():
    with pytest.raises(ValueError, match="requires an explicit value"):
        render({"concept": "large_transfer", "observation": {}}, verified=True)


@pytest.mark.parametrize("value", [True, False])
def test_scoring_does_not_infer_a_missing_claim_value_from_the_answer(value):
    concept = "completion_in_faster_cohort_half"
    expected = {"answerability": "answerable", "decision_label": value,
                "required_concepts": [concept], "evidence_groups": {concept: [["record:A"]]}}
    claim = {"concept": concept, "status": "accepted", "citation_refs": ["record:A"], "support_grade": "direct"}
    prediction = {"abstained": False, "decision_label": value, "claims": [claim],
                  "answer": "A grounded explanation", "explanation_contract_valid": True}
    incomplete = score_prediction(expected, prediction)
    assert incomplete["strict_success"] == 0 and incomplete["unsupported_accepted_claim_rate"] == 1
    claim["structured_value"] = value
    assert score_prediction(expected, prediction)["strict_success"] == 1


def test_insufficiency_claim_is_true_while_the_analytical_decision_is_unanswered():
    case = case_fixture()
    packet = deepcopy(case.evidence_packet)
    packet["task_evidence"]["task_evidence"]["activity_shift"].pop("relative_activity_shift")
    case = case.model_copy(update={"evidence_packet": packet, "evidence_packet_hash": stable_hash(packet)})
    result = run_query(case, predicates())
    assert result["abstained"] and result["decision_label"] is None
    assert result["claims"][0]["status"] == "accepted"
    assert result["claims"][0]["structured_value"] is True
    expected = {"answerability": "abstain", "decision_label": None, "required_concepts": ["evidence_insufficiency"],
        "structured_labels": {"evidence_insufficiency": True},
        "evidence_groups": {"evidence_insufficiency": [["aggregate_window:activity:sample"]]}}
    assert score_prediction(expected, result)["strict_success"] == 1


def test_rpc_cannot_run_in_offline_mode():
    with pytest.raises(RuntimeError, match="explicit interactive"):
        SupervisorRPC().retrieve("ethereum", "tx")


def test_source_manifest_cannot_escape_or_hide_changed_bytes(tmp_path):
    target = tmp_path / "evidence"
    target.write_text("bound")
    manifest = tmp_path / "inputs.sha256"
    manifest.write_text(f"{sha256(target)}  evidence\n")
    assert manifest_files(manifest, tmp_path)
    target.write_text("changed")
    with pytest.raises(RuntimeError, match="checksum mismatch"):
        manifest_files(manifest, tmp_path)
    with pytest.raises(RuntimeError, match="contained"):
        contained(tmp_path, "../outside")


def test_private_settings_allow_only_populated_rpc_differences(tmp_path, monkeypatch):
    from mars.app.tools.inputs import verify_environment_template
    monkeypatch.chdir(tmp_path)
    Path(".env.example").write_text("MARS_ENV=production\nETH_RPC_URL=\nSOL_RPC_URL=\n")
    Path(".env").write_text("MARS_ENV=production\nETH_RPC_URL=https://rpc.invalid\nSOL_RPC_URL=\n")
    verify_environment_template()
    Path(".env").write_text("MARS_ENV=development\nETH_RPC_URL=\nSOL_RPC_URL=\n")
    with pytest.raises(RuntimeError, match="non-secret"):
        verify_environment_template()


def test_store_failure_diagnostics_and_integrity(tmp_path, monkeypatch):
    store = ResearchStore(tmp_path / "run.sqlite")
    payload = {"case_id": "case", "error_class": "ValueError", "error_message": "exact failure", "traceback": "trace"}
    store.record_failure(case_id="case", mode="mars", repetition=1, phase="pilot", payload=payload)
    events = store.failure_events()
    assert events[0]["error_message"] == "exact failure" and events[0]["integrity_verified"]
    store.put_observation(case_id="case", mode="mars", repetition=1, status="completed", payload={"result": "bound"})
    with sqlite3.connect(tmp_path / "run.sqlite") as connection:
        connection.execute("UPDATE observations SET payload_json='{}'")
    assert not store.observations()[0]["integrity_verified"]
    monkeypatch.setattr(study, "ResearchStore", lambda path: store)
    monkeypatch.setattr(study, "_identity", lambda config: {})
    with pytest.raises(RuntimeError, match="damaged"):
        study._records(StudyConfig(), "full")


def test_write_once_and_execution_lock(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    study._write_once(Path("checkpoint.json"), {"x": 1})
    with pytest.raises(RuntimeError, match="write-once"):
        study._write_once(Path("checkpoint.json"), {"x": 2})
    with study.study_lock(StudyConfig()):
        with pytest.raises(RuntimeError, match="another study"):
            with study.study_lock(StudyConfig()):
                pass


def test_output_symlinks_cannot_redirect_execution_into_evidence(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    (tmp_path / "storage").mkdir()
    (tmp_path / "storage/study").symlink_to(evidence, target_is_directory=True)
    with pytest.raises(ValidationError, match="must not follow links"):
        StudyConfig()


def test_schedule_counts_and_all_degradation_cases():
    from tests.test_integration import schedule_fixture
    primary, robustness = schedule_fixture()
    items = study.schedule(StudyConfig(), "full", primary, robustness)
    assert len(items) == len({item.key for item in items}) == 2870
    assert sum(item.case.robustness for item in items) == 420
    assert sum(item.diagnostic for item in items) == 140
    assert sum(item.mode.startswith("mars_no_") for item in items) == 750
    assert not any(item.mode == "mars_no_supervisor" for item in items)


def test_grouped_interval_and_zero_effect_not_claimed():
    import pandas as pd
    frame = pd.DataFrame([{"case_id": str(i), "group_id": str(i//2), "composition_family": "one", "mode": mode,
                           "success": 1.0} for i in range(6) for mode in ("mars", "bm25")])
    result = joint_source_group_effect(frame, treatment="mars", control="bm25", metric="success", seed=1, samples=100)
    assert result["source_groups"] == 3 and result["effect"] == 0 and result["p_value"] == 1
    assert _holm([{"p_value": 0.01}, {"p_value": 0.04}], p_field="p_value")[0]["holm_adjusted_p"] == 0.02


def test_api_accepts_only_typed_scoped_inputs():
    with TestClient(app) as client:
        assert client.get("/health").json()["roles"] == 6
        assert client.post("/query", json={"query": "unscoped"}).status_code == 422
        response = client.post("/query", json=case_fixture().model_dump(mode="json"))
        assert response.status_code == 200, response.text
        assert response.json()["decision_label"] is True
