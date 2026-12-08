"""Read-only import of trusted inputs. No acquisition or reconstruction."""
from __future__ import annotations
import json
import os
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from dotenv import load_dotenv, dotenv_values
from mars.app.schemas.evaluation_models import AnalyticalPacket
from mars.app.schemas.service_composition import CompositionEvaluatorCase, CompositionGoldCase, CompositionGold, stable_hash
from mars.app.tools.integrity import contained, manifest_files, read_jsonl, sha256
from mars.app.tools.evidence_scope import public_evidence


@dataclass(frozen=True)
class EvaluationCase:
    suite: str
    case_id: str
    split: str
    group_id: str
    family: str
    packet: object
    expected: dict
    leakage_keys: tuple
    source_hash: str
    source: dict
    robustness: bool = False


def verify_environment_template():
    if not Path(".env.example").is_file():
        raise RuntimeError("the complete .env.example template is missing")
    template = dotenv_values(".env.example")
    if template.get("ETH_RPC_URL") or template.get("SOL_RPC_URL"):
        raise RuntimeError("the public template must contain empty RPC URLs")
    if Path(".env").exists():
        private = dotenv_values(".env")
        if set(private) != set(template):
            raise RuntimeError("private settings keys differ from the public template")
        if any(private[key] != template[key] for key in template if key not in {"ETH_RPC_URL", "SOL_RPC_URL"}):
            raise RuntimeError("private non-secret settings differ from the public template")


def evidence_root(config):
    load_dotenv(override=False)
    root = Path(os.environ.get("MARS_EVIDENCE_ROOT", config.evidence_root)).resolve()
    current = Path.cwd().resolve()
    if root == current or current in root.parents or not root.is_dir():
        raise RuntimeError("immutable evidence must exist outside the execution repository")
    return root


def audit_inputs(config):
    verify_environment_template()
    root = evidence_root(config)
    inventory_path = Path(config.input_inventory)
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    missing, changed, hashes = [], [], {}
    for relative, expected in inventory["required"].items():
        target = contained(root, relative)
        if not target.is_file():
            missing.append(relative)
        elif sha256(target) != expected:
            changed.append(relative)
        else:
            hashes[relative] = expected
    discrepancies = []
    for item in inventory["release_inventory"]:
        target = contained(root, item["path"])
        actual = sha256(target) if target.is_file() else None
        if actual != item["expected_sha256"]:
            discrepancies.append({**item, "actual_sha256": actual,
                                  "status": "missing_derivative" if actual is None else "changed_inventory_entry"})
    if not missing and not changed:
        frozen = manifest_files(root / "storage/benchmark/benchmark_freeze.sha256", root)
        if len(frozen) != 12:
            raise RuntimeError("analytical freeze must bind exactly twelve files")
        manifest_files(root / config.source_bundle / "benchmark/composition_freeze.sha256", root)
        source = json.loads((root / "storage/source/source_manifest.json").read_text(encoding="utf-8"))
        for relative, expected in source["files"].items():
            if hashes.get(relative) != expected:
                changed.append(relative)
        normalization = json.loads((root / inventory["canonical_binding_manifest"]).read_text(encoding="utf-8"))
        if normalization["source_manifest_sha256"] != hashes["storage/source/source_manifest.json"]:
            changed.append("normalization_source_binding")
        for output in normalization["outputs"].values():
            if hashes.get(output["path"]) != output["sha256"]:
                changed.append("canonical_binding:"+output["path"])
    return {"valid": not missing and not changed, "missing_required": missing, "changed_required": changed,
            "verified_inputs": hashes, "inventory_sha256": sha256(inventory_path),
            "reference_release_discrepancies": discrepancies,
            "reference_manifest_rewritten": False, "reconstruction_permitted": False}


def evaluator_view(case):
    payload = case.model_dump(mode="json")
    for key in ("gold", "annotator_a", "annotator_b", "adjudication"):
        payload.pop(key, None)
    payload["schema_version"] = "mars-service-composition-case-v1"
    if stable_hash(payload["evidence_packet"]) != payload["evidence_packet_hash"]:
        raise RuntimeError("frozen composition packet hash changed")
    payload["evidence_packet"] = public_evidence(payload["evidence_packet"])
    payload["evidence_packet_hash"] = stable_hash(payload["evidence_packet"])
    return CompositionEvaluatorCase.model_validate(payload)


def analytical_view(row):
    data = public_evidence(row["evidence_packet"])
    return AnalyticalPacket(query_id=row["case_id"], query=row["query"], task_spec=row["task_spec"],
                            evidence_packet=data, evidence_packet_hash=stable_hash(data))


def _analytical(row, robustness=False):
    if row.get("evidence_packet_hash") and row["evidence_packet_hash"] != stable_hash(row["evidence_packet"]):
        raise RuntimeError("frozen analytical packet hash mismatch: "+row["case_id"])
    return EvaluationCase("analytical", row["case_id"], row["split"], row["group_id"], row["task_family"],
        analytical_view(row), row["expected_answer"], tuple(row.get("leakage_keys") or []), stable_hash(row), row, robustness)


def load_inputs(config):
    audit = audit_inputs(config)
    if not audit["valid"]:
        raise RuntimeError("required frozen inputs unavailable or changed: "+json.dumps({key: audit[key] for key in ("missing_required", "changed_required")}))
    root = evidence_root(config)
    primary = [_analytical(row) for row in read_jsonl(root / "storage/benchmark/gold/gold_cases.jsonl")]
    robust = [_analytical(row, True) for row in read_jsonl(root / "storage/benchmark/robustness/coordinator_only/cases.jsonl")]
    if Counter(row.split for row in primary) != {"dev": 100, "validation": 50, "test": 150}:
        raise RuntimeError("analytical frozen 100/50/150 split counts changed")
    if len(read_jsonl(root / "storage/benchmark/training/cases.jsonl")) != 25 or len(robust) != 100:
        raise RuntimeError("analytical training/degradation count changed")
    source = root / config.source_bundle / "benchmark"
    composition = [CompositionGoldCase.model_validate(row) for row in read_jsonl(source / "gold/gold_cases.jsonl")]
    if Counter(row.split for row in composition) != {"dev": 60, "validation": 30, "test": 90}:
        raise RuntimeError("composition frozen 60/30/90 split counts changed")
    for row in composition:
        packet = evaluator_view(row)
        primary.append(EvaluationCase("composition", row.case_id, row.split, row.group_id, row.analytical_task_family.value,
            packet, row.gold.model_dump(mode="json"), tuple(row.leakage_keys), stable_hash(row.model_dump(mode="json")), row.model_dump(mode="json")))
    gold = {row["case_id"]: row["gold"] for row in read_jsonl(source / "robustness/coordinator_only/gold.jsonl")}
    for payload in read_jsonl(source / "robustness/cases.jsonl"):
        raw = payload
        if stable_hash(raw["evidence_packet"]) != raw["evidence_packet_hash"]:
            raise RuntimeError("frozen degradation packet hash changed")
        payload = {**raw, "evidence_packet": public_evidence(raw["evidence_packet"])}
        payload["evidence_packet_hash"] = stable_hash(payload["evidence_packet"])
        case = CompositionEvaluatorCase.model_validate(payload)
        robust.append(EvaluationCase("composition", case.case_id, case.split, case.group_id, case.analytical_task_family.value,
            case, gold.pop(case.case_id), tuple(case.leakage_keys), stable_hash(raw), raw, True))
    if gold or len(robust) != 160 or len({(row.suite, row.case_id) for row in [*primary, *robust]}) != 640:
        raise RuntimeError("case identities or degradation coverage changed")
    for suite in ("analytical", "composition"):
        selected = [case for case in primary if case.suite == suite]
        if sorted(Counter(case.family for case in selected).values()) != ([60]*5 if suite == "analytical" else [36]*5):
            raise RuntimeError("analytical-family balance changed")
    hashes = {**audit["verified_inputs"], "input_inventory": audit["inventory_sha256"]}
    return hashes, primary, robust


def connected_groups(cases):
    """Transitive identity groups remain whole, even across task families."""
    parent = {case.case_id: case.case_id for case in cases}
    def find(key):
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key
    owners = {}
    for case in cases:
        for key in ("group:"+case.group_id, *case.leakage_keys):
            if key in owners:
                parent[find(case.case_id)] = find(owners[key])
            owners[key] = case.case_id
    members = {}
    for case in cases:
        members.setdefault(find(case.case_id), []).append(case)
    for group in members.values():
        if len({case.split for case in group}) != 1:
            raise RuntimeError("shared source identities cross primary splits")
    return {case.case_id: stable_hash(sorted(row.case_id for row in members[find(case.case_id)]))[:20] for case in cases}
