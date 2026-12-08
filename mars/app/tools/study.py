"""Coordinator, write-once checkpoints, execution freeze and release."""
from __future__ import annotations
import json
import math
import shutil
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from mars.app.schemas.study import StudyConfig
from mars.app.schemas.service_composition import stable_hash, SIX_AGENT_ORDER
from mars.app.storage.research_store import ResearchStore
from mars.app.tools.inputs import load_inputs as _inputs, audit_inputs
from mars.app.tools.integrity import atomic_json as _atomic_json, sha256 as _sha256, implementation_manifest, analysis_manifest
from mars.app.tools.schedule import schedule, PHASES
from mars.app.tools.execution import execute, check

ROLES = SIX_AGENT_ORDER
CRITERIA = ("correctness", "coverage", "qualification", "citation_relevance", "clarity", "analytical_usefulness")


def load_config(path):
    return StudyConfig.model_validate(json.loads(Path(path).read_text(encoding="utf-8")))


def _root(config):
    return Path(config.output_root)/"run"


def _identity(config):
    return {"configuration_fingerprint": config.config_hash,
            "implementation_fingerprint": implementation_manifest()["implementation_fingerprint"]}


def _write_once(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        current = json.loads(path.read_text(encoding="utf-8"))
        if stable_hash(current) != stable_hash(payload):
            raise RuntimeError(f"write-once checkpoint differs: {path}")
        return current
    with path.open("x", encoding="utf-8") as handle:
        json.dump(payload, handle, sort_keys=True, indent=2, allow_nan=False)
        handle.write("\n")
    return payload


def _clean(value):
    if isinstance(value, dict):
        return {str(key): _clean(child) for key, child in value.items()}
    if isinstance(value, (tuple, list)):
        return [_clean(child) for child in value]
    return None if isinstance(value, float) and not math.isfinite(value) else value


@contextmanager
def study_lock(config):
    import fcntl
    _root(config).mkdir(parents=True, exist_ok=True)
    with (_root(config)/".execution.lock").open("a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("another study command is active") from exc
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def doctor(config):
    audit = audit_inputs(config)
    _atomic_json(_root(config)/"input_audit.json", audit)
    if not audit["valid"]:
        return {"valid": False, "audit": audit, "next": "Restore exact required bytes from the authoritative archive; do not reconstruct inputs."}
    hashes, primary, robust = _inputs(config)
    from mars.app.tools.inputs import connected_groups
    counts = {suite: len({connected_groups([case for case in primary if case.suite == suite])[case.case_id]
                         for case in primary if case.suite == suite and case.split == "test"}) for suite in ("analytical", "composition")}
    report = {"valid": True, **_identity(config), "primary_cases": len(primary), "robustness_cases": len(robust),
        "quality_observations": len(schedule(config, "full", primary, robust)), "source_groups_test": counts,
        "input_manifest_hash": stable_hash(hashes), "reference_release_discrepancies": audit["reference_release_discrepancies"],
        "live_rpc_permitted": False, "evidence_status": config.evidence_status}
    _atomic_json(_root(config)/"doctor.json", report)
    return report


def register(config, *, reviewer, disclosure):
    if not reviewer.strip() or len(disclosure.strip()) < 20:
        raise ValueError("registration requires an accountable coordinator and exposure disclosure")
    hashes, _, _ = _inputs(config)
    payload = {"schema": "mars-study-registration", **_identity(config), "configuration": config.model_dump(mode="json"),
        "implementation": implementation_manifest(), "input_hashes": hashes, "reviewer": reviewer.strip(),
        "disclosure": disclosure.strip(), "evidence_status": config.evidence_status,
        "policy": "Fixed cases, controls and thresholds; all scientifically valid effects remain reportable."}
    _write_once(_root(config)/"registration.json", payload)
    return {"valid": True, "registration_hash": stable_hash(payload), **_identity(config)}


def verify_registration(config):
    payload = json.loads((_root(config)/"registration.json").read_text(encoding="utf-8"))
    if any(payload.get(key) != value for key, value in _identity(config).items()):
        raise RuntimeError("registered execution code/configuration changed")
    hashes, _, _ = _inputs(config)
    if payload["input_hashes"] != hashes:
        raise RuntimeError("registered frozen input changed")
    return payload


def record_key(row):
    return ResearchStore.observation_key(row["case_id"], row["mode"], row["repetition"], row.get("suite"))


def _records(config, phase):
    store = ResearchStore(_root(config)/("smoke.sqlite" if phase == "smoke" else "results.sqlite"))
    rows = store.observations()
    for row in [*rows, *store.failure_events()]:
        if not row.get("integrity_verified") or any(row.get(key) != value for key, value in _identity(config).items()):
            raise RuntimeError("mixed execution identities or damaged observation/failure record")
    return store, rows


def require_check(config, phase):
    report = check(config, phase)
    if not report["valid"]:
        raise RuntimeError(f"{phase} incomplete or unsafe; inspect its check report")
    return report


def freeze(config):
    registration = verify_registration(config)
    for phase in ("oracle", "smoke", "pilot", "development", "validation"):
        require_check(config, phase)
    from mars.app.tools.review import validate_review
    quality = validate_review(config, development=True)
    if not quality["progression_allowed"]:
        raise RuntimeError("development explanation quality blocks progression")
    analysis = analysis_manifest()
    payload = {**_identity(config), **analysis, "registration_hash": stable_hash(registration),
               "development_review_sha256": _sha256(Path(config.output_root)/"development_review/validation.json")}
    for name, digest in analysis["files"].items():
        target = Path(config.output_root)/"analysis_source"/name
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and _sha256(target) != digest:
            raise RuntimeError("frozen analysis source changed")
        if not target.exists():
            shutil.copy2(name, target)
    _write_once(_root(config)/"freeze.json", payload)
    return {"valid": True, **payload}


def verify_freeze(config):
    registration = verify_registration(config)
    payload = json.loads((_root(config)/"freeze.json").read_text(encoding="utf-8"))
    if any(payload.get(key) != value for key, value in _identity(config).items()):
        raise RuntimeError("frozen execution identity changed")
    analysis = analysis_manifest()
    if payload["analysis_fingerprint"] != analysis["analysis_fingerprint"]:
        amendment_path = _root(config)/"analysis_amendment.json"
        if not amendment_path.is_file():
            raise RuntimeError("scoring changed; record an explicit --phase amend-analysis before rescoring")
        amendment = json.loads(amendment_path.read_text(encoding="utf-8"))
        unsigned = {key: value for key, value in amendment.items() if key != "record_hash"}
        if (stable_hash(unsigned) != amendment["record_hash"] or amendment["freeze_sha256"] != _sha256(path)
                or amendment["analysis"] != analysis):
            raise RuntimeError("analysis amendment or frozen identity changed")
    if payload["registration_hash"] != stable_hash(registration):
        raise RuntimeError("frozen registration changed")
    if payload["development_review_sha256"] != _sha256(Path(config.output_root)/"development_review/validation.json"):
        raise RuntimeError("frozen development review changed")
    return payload


def amend_analysis(config, *, reviewer, disclosure):
    verify_registration(config)
    if not reviewer or not disclosure or len(disclosure.strip()) < 20:
        raise RuntimeError("analysis amendment needs an accountable coordinator and specific correction")
    freeze_path = _root(config)/"freeze.json"
    frozen = json.loads(freeze_path.read_text(encoding="utf-8"))
    if any(frozen.get(key) != value for key, value in _identity(config).items()):
        raise RuntimeError("an analysis amendment cannot change execution")
    analysis = analysis_manifest()
    if frozen["analysis_fingerprint"] == analysis["analysis_fingerprint"]:
        raise RuntimeError("analysis identity has not changed")
    store, records = _records(config, "full")
    require_check(config, "full")
    destination = Path(config.completed_root).parent/"analysis_record"
    if destination.exists() or (_root(config)/"analysis_amendment.json").exists():
        raise RuntimeError("an analysis amendment is already preserved; inspect it before another correction")
    destination.mkdir(parents=True)
    for name in ("tables", "reference_analysis", "Figures"):
        source = Path(config.output_root)/name
        if source.exists():
            shutil.move(str(source), str(destination/name))
    record = {"reviewer": reviewer, "reason": disclosure, "analysis": analysis,
        "freeze_sha256": _sha256(freeze_path), "frozen_analysis_fingerprint": frozen["analysis_fingerprint"],
        "observation_digest": stable_hash(records), "preserved_derivatives": str(destination)}
    record["record_hash"] = stable_hash(record)
    _write_once(_root(config)/"analysis_amendment.json", record)
    return {"valid": True, **record, "observations_modified": False}


def score(config):
    from mars.app.tools.analysis import score as action
    return action(config)


def prepare_review(config):
    from mars.app.tools.review import prepare_review as action
    return action(config)


def validate_review(config):
    from mars.app.tools.review import validate_review as action
    return action(config)


def figures(config):
    from mars.app.tools.publication import generate
    return generate(config)


def release(config):
    verify_freeze(config)
    require_check(config, "full")
    from mars.app.tools.analysis import verify_scores
    from mars.app.tools.review import validate_review
    verify_scores(config)
    review = validate_review(config)
    if not review["valid"]:
        raise RuntimeError("human review is incomplete")
    figure_report = figures(config)
    from mars.app.tools.performance import verify_performance
    verify_performance(config)
    store, _ = _records(config, "full")
    store.checkpoint_database()
    root, destination = Path(config.output_root), Path(config.release_root)
    files = {path.relative_to(root).as_posix(): _sha256(path) for path in root.rglob("*") if path.is_file()
             and not any(part.startswith(".plotting-") for part in path.relative_to(root).parts)
             and path.name != ".execution.lock" and path.suffix not in {".log", ".tmp"} and not path.name.endswith(("-wal", "-shm"))}
    source_files = [path for folder in ("mars", "scripts", "tests", "configs", "Runbooks") for path in Path(folder).rglob("*")
                    if path.is_file() and path.suffix in {".py", ".json", ".sha256", ".sh", ".md"}]
    source_files += [Path(name) for name in ("README.md", "Makefile", ".env.example", ".gitignore", "pyproject.toml", "requirements.txt", "requirements-linux-py310.lock")]
    files.update({"source/"+path.as_posix(): _sha256(path) for path in source_files})
    manifest = {"schema": "mars-service-study-release", **_identity(config), **analysis_manifest(), "files": files,
        "human_quality_claim_eligible": review["human_quality_claim_eligible"], "scientific_claims": "Comparator-specific effects and uncertainty are in tables/scoring.json."}
    if destination.exists() and any(destination.iterdir()):
        if json.loads((destination/"manifest.json").read_text(encoding="utf-8")) != manifest:
            raise RuntimeError("release differs; existing releases cannot be overwritten")
    else:
        destination.mkdir(parents=True, exist_ok=True)
        for name in files:
            original = Path(name.removeprefix("source/")) if name.startswith("source/") else root/name
            target = destination/name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(original, target)
        _write_once(destination/"manifest.json", manifest)
        checksums = {**files, "manifest.json": _sha256(destination/"manifest.json")}
        with (destination/"release.sha256").open("x", encoding="utf-8") as handle:
            handle.write("".join(f"{digest}  {name}\n" for name, digest in sorted(checksums.items())))
    if any(_sha256(destination/name) != digest for name, digest in files.items()):
        raise RuntimeError("release checksum mismatch")
    return {"valid": True, "release": destination.as_posix(), "files": len(files),
            "human_quality_claim_eligible": review["human_quality_claim_eligible"], "figures": figure_report}
