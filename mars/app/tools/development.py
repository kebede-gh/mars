"""One explicit development-only revision, preserving every previous artifact."""
import json
import shutil
from pathlib import Path
from mars.app.schemas.service_composition import stable_hash
from mars.app.tools.integrity import atomic_json, sha256, contained


def amend(config, *, reviewer, disclosure):
    from mars.app.tools import study
    if config.development_revision != 1:
        raise RuntimeError("set development_revision to one for the single permitted revision")
    if not reviewer or not disclosure or len(disclosure.strip()) < 20:
        raise RuntimeError("the revision needs its coordinator and a substantive description")
    root = Path(config.output_root)
    if (root/"run/freeze.json").exists() or (root/"run/registration_before_development.json").exists():
        raise RuntimeError("the revision is unavailable after freeze or a previous revision")
    prior = json.loads((root/"run/registration.json").read_text(encoding="utf-8"))
    if prior["configuration"].get("development_revision") != 0:
        raise RuntimeError("the development revision has already been used")
    before_config = dict(prior["configuration"], development_revision=1)
    if before_config != config.model_dump(mode="json"):
        raise RuntimeError("the development revision cannot change other study settings")
    from mars.app.tools.inputs import load_inputs
    hashes, _, _ = load_inputs(config)
    if prior["input_hashes"] != hashes:
        raise RuntimeError("a development revision cannot change the frozen source cases")
    destination = Path(config.completed_root).parent/"development_screen"
    if destination.exists():
        raise RuntimeError("development preservation destination already exists")
    review_path = root/"development_review/validation.json"
    if not review_path.is_file():
        raise RuntimeError("complete the initial independent development review before revising")
    review = json.loads(review_path.read_text(encoding="utf-8"))
    if not review.get("valid") or review.get("sample_count") != 15 or review.get("rating_count") != 30:
        raise RuntimeError("the initial development review must be complete and valid")
    if any(review.get(key) != prior[key] for key in ("configuration_fingerprint", "implementation_fingerprint")):
        raise RuntimeError("the initial development review belongs to a different registration")
    bound = review.get("input_hashes", {})
    if not {"packets.jsonl", "rater_a.jsonl", "rater_b.jsonl"} <= bound.keys():
        raise RuntimeError("the development review must bind both returned ratings and packets")
    if any(sha256(contained(review_path.parent, name)) != digest for name, digest in bound.items()):
        raise RuntimeError("review materials or returned ratings changed after validation")
    if any(path.is_symlink() for path in root.rglob("*")):
        raise RuntimeError("development preservation cannot follow symbolic links")
    if any(path.is_dir() for path in (root/"run").iterdir()):
        raise RuntimeError("unexpected nested execution output during development revision")
    original = {path.relative_to(root).as_posix(): sha256(path) for path in root.rglob("*")
                if path.is_file() and path != root/"run/.execution.lock"}
    # Preserve both returned reviews and all observations before changing the
    # effective registration. No prior return or failed screen is discarded.
    shutil.copytree(root, destination)
    if any(sha256(destination/name) != digest or sha256(root/name) != digest for name, digest in original.items()):
        raise RuntimeError("development preservation differs; active files have not been moved")
    atomic_json(destination/"preservation.json", {"files": original, "prior_registration_hash": stable_hash(prior),
        "reason": disclosure, "reviewer": reviewer, "frozen_inputs_changed": False})
    for name in ("run",):
        folder = root/name
        if folder.exists():
            for path in folder.iterdir():
                if path.name != ".execution.lock":
                    # Move the original file, retaining the verified complete
                    # copy above. Its destination is a dedicated private area.
                    moved = destination/("original_"+name)/path.name
                    moved.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(path), str(moved))
    shutil.move(str(root/"development_review"), str(destination/"original_development_review"))
    atomic_json(root/"run/registration_before_development.json", prior)
    # The amendment reason is distinct from the benchmark exposure disclosure.
    result = study.register(config, reviewer=reviewer, disclosure=prior["disclosure"])
    record = {"valid": True, "prior_registration_hash": stable_hash(prior), "new_registration_hash": result["registration_hash"],
        "preserved_directory": str(destination), "review_before_sha256": sha256(destination/"development_review/validation.json"),
        "reason": disclosure, "reviewer": reviewer, "permitted_revisions_remaining": 0,
        "original_exposure_disclosure_preserved": True, "frozen_inputs_changed": False}
    atomic_json(root/"run/development_amendment.json", record)
    return record
