"""Blinded development calibration and immutable final review/reuse."""
import json
import random
from pathlib import Path
from mars.app.schemas.service_composition import stable_hash
from mars.app.tools.integrity import atomic_json, read_jsonl, sha256
from mars.app.tools.inputs import load_inputs, evidence_root, connected_groups
from mars.app.tools.schedule import development_sample

CRITERIA = ("correctness", "coverage", "qualification", "citation_relevance", "clarity", "analytical_usefulness")


def visible_material(packet):
    return {key: value for key, value in packet.items() if key not in {"packet_hash", "review_id"}}


def exact_reuse(old_packets, new_packets):
    old = {row["review_id"]: visible_material(row) for row in old_packets}
    new = {row["review_id"]: visible_material(row) for row in new_packets}
    return len(old_packets) == len(new_packets) == len(old) == len(new) == 60 and old == new


def _write_jsonl_once(path, rows):
    content = "".join(json.dumps(row, sort_keys=True, allow_nan=False)+"\n" for row in rows)
    if path.exists():
        if path.read_text(encoding="utf-8") != content:
            raise RuntimeError("review materials or returns already exist; refusing to overwrite: "+str(path))
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("x", encoding="utf-8") as handle:
            handle.write(content)


def prepare_review(config, *, development=False):
    from mars.app.tools import study
    study.require_check(config, "development" if development else "full")
    _, primary, _ = load_inputs(config)
    _, records = study._records(config, "full")
    by_case = {row["case_id"]: row for row in records if row["suite"] == "analytical" and row["mode"] == "mars"
               and row["status"] == "completed" and not row["diagnostic_robustness"] and not row["diagnostic_fault"]}
    reference = evidence_root(config)/"storage/benchmark/explanation_review"
    originals = [] if development else read_jsonl(reference/"explanation_review_packets.jsonl")
    if development:
        selected = [(stable_hash(["development", case.case_id])[:16], case) for case in development_sample(primary, config.random_seed)]
    else:
        mapping = read_jsonl(reference/"coordinator_only/explanation_review_manifest.jsonl")
        cases = {case.case_id: case for case in primary if case.suite == "analytical" and case.split == "test"}
        selected = [(row["review_id"], cases[row["observation_key"].split("|")[0]]) for row in mapping]
    if len(selected) != (15 if development else 60):
        raise RuntimeError("fixed human review sample count changed")
    groups = connected_groups([case for case in primary if case.suite == "analytical"])
    directory = Path(config.output_root)/("development_review" if development else "review")
    packets = []
    for review_id, case in selected:
        result = by_case[case.case_id]["result"]
        packet = {"review_id": review_id, "query": case.packet.query, "task_family": case.family,
            "answer": result["answer"], "claims": result["claims"], "evidence": result["evidence"],
            "structured_decision": {"decision_label": result["decision_label"], "abstained": result["abstained"]},
            "task_spec": case.packet.task_spec.model_dump(mode="json"), "source_evidence": case.packet.evidence_packet}
        packet["packet_hash"] = stable_hash(packet)
        packets.append(packet)
    study._write_once(directory/"manifest.json", {**study._identity(config), "development": development,
        "packet_hashes": {packet["review_id"]: packet["packet_hash"] for packet in packets},
        "selected_case_hash": stable_hash(sorted(case.case_id for _, case in selected)),
        "source_groups": {review_id: groups[case.case_id] for review_id, case in selected},
        "sample_composition": {family: {label: sum(case.family == family and
            ("insufficient" if case.expected.get("should_abstain") else "positive" if case.expected.get("decision_label") else "negative") == label
            for _, case in selected) for label in ("positive", "negative", "insufficient")}
            for family in sorted({case.family for _, case in selected})}})
    _write_jsonl_once(directory/"packets.jsonl", packets)
    reuse = not development and exact_reuse(originals, packets)
    for rater in ("a", "b"):
        if reuse:
            ratings = [row for row in read_jsonl(reference/"explanation_human_ratings.jsonl") if row["rater_id"] == "rater_"+rater]
        else:
            ratings = [{"review_id": packet["review_id"], "packet_hash": packet["packet_hash"], "rater_id": "rater_"+rater,
                **dict.fromkeys(CRITERIA), "principal_support": None, "unsupported_concepts": [], "notes": ""} for packet in packets]
        target = directory/f"rater_{rater}.jsonl"
        # A repeated prepare must preserve completed returns.
        if not target.exists():
            _write_jsonl_once(target, ratings)
    study._write_once(directory/"reuse.json", {"reused": reuse, "all_visible_materials_equal": reuse,
        "original_packets_sha256": sha256(reference/"explanation_review_packets.jsonl") if not development else None,
        "policy": "One changed visible field requires fresh review of the complete fixed sample."})
    package_root = directory/"packages"
    guide = Path("Runbooks/study_review_guide.md").read_text(encoding="utf-8")
    if not reuse:
        for rater in ("a", "b"):
            package = package_root/f"rater_{rater}"
            package.mkdir(parents=True, exist_ok=True)
            for name, text in {
                "README.md": f"Read study_review_guide.md first, then packets.jsonl. Independently complete only rater_{rater}.jsonl and return that file. This is a {'development calibration' if development else 'final explanation review'} package. Do not consult other raters or outside sources.\n",
                "study_review_guide.md": guide,
                "packets.jsonl": (directory/"packets.jsonl").read_text(encoding="utf-8"),
                f"rater_{rater}.jsonl": (directory/f"rater_{rater}.jsonl").read_text(encoding="utf-8"),
            }.items():
                target = package/name
                if not target.exists():
                    target.write_text(text, encoding="utf-8")
                elif target.read_text(encoding="utf-8") != text:
                    raise RuntimeError("a prepared reviewer package already differs; inspect it before distribution")
    return {"valid": True, "samples": len(packets), "ratings": 2*len(packets), "ratings_reused": reuse,
            "directory": directory.as_posix(), "packages": package_root.as_posix() if not reuse else None}


def validate_review(config, *, development=False):
    from mars.app.tools import study
    directory = Path(config.output_root)/("development_review" if development else "review")
    manifest = json.loads((directory/"manifest.json").read_text(encoding="utf-8"))
    if any(manifest.get(key) != value for key, value in study._identity(config).items()):
        raise RuntimeError("review belongs to a different execution")
    expected = manifest["packet_hashes"]
    count = 15 if development else 60
    packets = read_jsonl(directory/"packets.jsonl")
    if len(packets) != count or len(expected) != count:
        raise RuntimeError("review packet count changed")
    for packet in packets:
        unsigned = {key: value for key, value in packet.items() if key != "packet_hash"}
        if stable_hash(unsigned) != packet["packet_hash"] or expected.get(packet["review_id"]) != packet["packet_hash"]:
            raise RuntimeError("review packet contents changed")
    reuse = json.loads((directory/"reuse.json").read_text(encoding="utf-8"))["reused"]
    if reuse:
        reference = evidence_root(config)/"storage/benchmark/explanation_review"
        if not exact_reuse(read_jsonl(reference/"explanation_review_packets.jsonl"), packets):
            raise RuntimeError("reused review materials changed")
    raters = {}
    for rater in ("a", "b"):
        rows = read_jsonl(directory/f"rater_{rater}.jsonl")
        if len(rows) != count or {row["review_id"] for row in rows} != set(expected):
            raise RuntimeError("rater must return every fixed unique case exactly once")
        for row in rows:
            if row["rater_id"] != "rater_"+rater or row["packet_hash"] != expected[row["review_id"]]:
                raise RuntimeError("rater or packet binding changed")
            if any(type(row.get(key)) is not int or not 1 <= row[key] <= 5 for key in CRITERIA):
                raise RuntimeError("complete all six scores with integers from one through five")
            if not reuse and row.get("principal_support") not in {"supported", "unsupported", "uncertain"}:
                raise RuntimeError("complete the principal-claim support assessment")
            if not isinstance(row.get("notes"), str) or not isinstance(row.get("unsupported_concepts"), list):
                raise RuntimeError("invalid review notes or concept list")
            if not reuse and (min(row[key] for key in CRITERIA) <= 3 or row["principal_support"] != "supported") and not row["notes"].strip():
                raise RuntimeError("material deductions need an evidence-specific explanation")
        raters[rater] = {row["review_id"]: row for row in rows}
    case_means = {key: sum((raters[r][key][criterion]-1)/4 for r in raters for criterion in CRITERIA)/12 for key in expected}
    differences = [abs(raters["a"][key][criterion]-raters["b"][key][criterion])/4 for key in expected for criterion in CRITERIA]
    mean, mae = sum(case_means.values())/count, sum(differences)/len(differences)
    rng = random.Random(config.random_seed)
    groups = {}
    for key, group in manifest["source_groups"].items():
        groups.setdefault(group, []).append(case_means[key])
    samples = []
    for _ in range(10000):
        draw = [value for _ in groups for value in rng.choice(list(groups.values()))]
        samples.append(sum(draw)/len(draw))
    samples.sort()
    unsupported = [key for key in expected if any(raters[r][key].get("unsupported_concepts") or raters[r][key].get("principal_support") == "unsupported" for r in raters)]
    eligible = mean >= .80 and mae <= .25 and not unsupported
    report = {"valid": True, **study._identity(config), "sample_count": count, "rating_count": 2*count,
        "normalized_mean_quality": mean, "interrater_normalized_mae": mae,
        "mean_scores_1_to_5": {criterion: sum(raters[r][key][criterion] for r in raters for key in expected)/(2*count) for criterion in CRITERIA},
        "source_group_bootstrap_95_ci": [samples[249], samples[9749]], "source_group_count": len(groups),
        "uncertainty_scope": "whole-source-group bootstrap conditional on two fixed raters", "sample_composition": manifest["sample_composition"],
        "unsupported_case_ids": unsupported, "human_quality_claim_eligible": eligible,
        "progression_allowed": eligible if development else True,
        "review_materials_reused": reuse, "thresholds": {"normalized_quality": .80, "normalized_mae": .25},
        "input_hashes": {path.name: sha256(path) for path in directory.glob("*.jsonl")}}
    atomic_json(directory/"validation.json", report)
    return report
