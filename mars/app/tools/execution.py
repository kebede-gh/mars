from __future__ import annotations
import json
import traceback
from pathlib import Path
from mars.app.schemas.service_composition import SemanticChoice, SemanticServiceSelection, stable_hash, CompositionGold
from mars.app.storage.research_store import ResearchStore
from mars.app.tools.engine import run_query
from mars.app.graph.builder import run_analytical
from mars.app.tools.inputs import load_inputs
from mars.app.tools.integrity import atomic_json
from mars.app.tools.metrics import observation_metric
from mars.app.tools.service_composition_registry import SemanticPlanCompiler
from mars.app.tools.association_baselines import run_association


def oracle_selection(case, gold):
    if not gold.feasible:
        return SemanticServiceSelection(request_id=case.task_spec.request_id, abstain=True,
            unresolved_requirements=[gold.abstention_reason or "No plan satisfies the reviewed constraints."], confidence=1.)
    required = set(gold.required_service_ids or (gold.acceptable_service_sets[0] if gold.acceptable_service_sets else []))
    cards = {card.service_id: card for card in case.service_cards}
    choices = []
    for slot, options in SemanticPlanCompiler.slot_candidates(case).items():
        matches = sorted(required & set(options))
        if len(matches) != 1:
            raise RuntimeError("reference selection must identify one operation per slot")
        choices.append(SemanticChoice(slot_id=slot, service_id=matches[0], documentation_ref=cards[matches[0]].documentation_refs[0]))
    return SemanticServiceSelection(request_id=case.task_spec.request_id, choices=choices, confidence=1.)


def run_one(config, item):
    if item.case.suite == "analytical":
        if item.mode.startswith("association_"):
            return run_association(item.case.packet, item.mode)
        role = item.mode.removeprefix("mars_no_") if item.mode.startswith("mars_no_") else None
        method = item.mode if item.mode in {"direct", "eager"} else "mars"
        return run_analytical(item.case.packet, method=method, omitted_role=role,
                              fault=item.fault, unchecked=item.mode == "unchecked")
    predicates = json.loads(Path(config.predicate_contracts).read_text(encoding="utf-8"))
    gold = CompositionGold.model_validate(item.case.expected)
    return run_query(item.case.packet, predicates, method=item.mode, node_limit=config.compiler_node_limit,
                     oracle_selection=oracle_selection(item.case.packet, gold) if item.mode == "oracle" else None)


def execute(config, phase, *, plan_only=False, retry_failed=False):
    from mars.app.tools import study
    study.verify_registration(config)
    _, primary, robust = load_inputs(config)
    items = study.schedule(config, phase, primary, robust)
    if plan_only:
        return {"valid": True, "phase": phase, "plan_only": True, "scheduled": len(items),
            "observations": [{"key": item.key, "suite": item.suite, "case_id": item.case_id, "mode": item.mode,
                              "robustness": item.case.robustness, "fault": item.fault} for item in items]}
    if phase == "full":
        study.verify_freeze(config)
    store, rows = study._records(config, phase)
    existing = {study.record_key(row): row for row in rows}
    completed = 0
    for item in items:
        if item.key in existing:
            if existing[item.key]["status"] == "completed":
                continue
            if not retry_failed:
                raise RuntimeError("inspect the original failure and use --retry-failed explicitly")
        identity = {**study._identity(config), "suite": item.suite, "case_id": item.case_id, "mode": item.mode, "repetition": 1}
        try:
            result = run_one(config, item)
            payload = {**identity, "status": "completed", "parent_case_id": item.case.case_id,
                "split": item.case.split, "group_id": item.case.group_id, "family": item.case.family,
                "source_hash": item.case.source_hash, "evidence_packet_hash": item.case.packet.evidence_packet_hash,
                "diagnostic_robustness": item.case.robustness, "diagnostic_fault": item.diagnostic,
                "fault": item.fault, "result": result,
                "slot_candidates": SemanticPlanCompiler.slot_candidates(item.case.packet) if item.case.suite == "composition" else {}}
            store.put_observation(case_id=item.case_id, mode=item.mode, repetition=1, status="completed", payload=payload)
            completed += 1
        except Exception as exc:
            payload = {**identity, "status": "failed", "error_class": type(exc).__name__, "error_message": str(exc),
                       "traceback": traceback.format_exc()}
            store.put_observation(case_id=item.case_id, mode=item.mode, repetition=1, status="failed", payload=payload)
            store.record_failure(case_id=item.case_id, mode=item.mode, repetition=1, phase=phase, payload=payload)
            store.checkpoint_database()
            raise
        store.set_progress(phase, {"completed_now": completed, "scheduled": len(items)})
    store.checkpoint_database()
    return {**check(config, phase), "completed_now": completed}


def check(config, phase):
    from mars.app.tools import study
    study.verify_registration(config)
    _, primary, robust = load_inputs(config)
    items = {item.key: item for item in study.schedule(config, phase, primary, robust)}
    store, rows = study._records(config, phase)
    available = {study.record_key(row): row for row in rows if row["status"] == "completed"}
    missing = sorted(items.keys()-available.keys())
    allowed = {item.key for item in study.schedule(config, "smoke" if phase == "smoke" else "full", primary, robust)}
    errors = ["observation outside the fixed schedule: "+key for key in available.keys()-allowed]
    violations = []
    for key in items.keys() & available.keys():
        item, row = items[key], available[key]
        if row["source_hash"] != item.case.source_hash or row["evidence_packet_hash"] != item.case.packet.evidence_packet_hash:
            errors.append("input identity mismatch: "+key)
        metric = observation_metric(row, item.case.expected, composition=item.case.suite == "composition", reference_packet=item.case.packet)
        if row["mode"] == "mars" and not item.diagnostic:
            if metric["unsupported_accepted_claim_rate"] > 0:
                violations.append(key)
            if row["result"].get("committed") and not row["result"].get("validation", {}).get("accepted"):
                violations.append(key)
            if item.case.suite == "composition" and item.case.expected["feasible"] and row["result"]["committed"] and metric["plan_valid"] != 1:
                violations.append(key)
            if not row["result"].get("explanation_contract_valid"):
                errors.append("invalid explanation contract: "+key)
        # The oracle checks composition feasibility, not a manufactured perfect
        # evidence grade. Report unattained strict upper bounds without tuning.
        if phase == "oracle" and metric["plan_valid"] != 1:
            errors.append("reference plan did not replay: "+key)
    if any(not row["integrity_verified"] for row in store.failure_events()):
        errors.append("damaged historical failure event")
    report = {"valid": not missing and not errors and not violations, **study._identity(config), "phase": phase,
        "scheduled": len(items), "completed": len(items)-len(missing), "missing": missing[:20], "errors": errors[:20],
        "deployed_safety_violations": violations, "historical_failure_events": len(store.failure_events()),
        "scientific_effect_required_for_execution_validity": False}
    atomic_json(study._root(config)/f"{phase}_check.json", report)
    return report


def mode_summary(frame):
    names = [name for name in ("strict_success", "decision_correct", "required_claim_support", "evidence_f1",
             "explanation_completeness", "downstream_quality", "elapsed_ms", "executed_roles", "plan_valid") if name in frame]
    return [{"suite": suite, "split": split, "mode": mode, "cases": len(group),
             **{name: float(group[name].mean()) for name in names}, "median_elapsed_ms": float(group.elapsed_ms.median())}
            for (suite, split, mode), group in frame.groupby(["suite", "split", "mode"])]
