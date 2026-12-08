"""Case-level scoring, source-group effects and fixed offline sensitivity."""
import json
from pathlib import Path
import pandas as pd
from mars.app.schemas.service_composition import stable_hash, SIX_AGENT_ORDER
from mars.app.tools.integrity import atomic_json, sha256, analysis_manifest
from mars.app.tools.inputs import load_inputs, connected_groups
from mars.app.tools.execution import observation_metric, mode_summary
from mars.app.tools.statistics import joint_source_group_effect, _holm
from mars.app.tools.research_scoring import WEIGHT_PROFILES, SUPPORT_MAPPINGS


def verify_scores(config):
    from mars.app.tools import study
    manifest = json.loads((Path(config.output_root)/"tables/manifest.json").read_text(encoding="utf-8"))
    if manifest["analysis_fingerprint"] != analysis_manifest()["analysis_fingerprint"]:
        raise RuntimeError("scoring changed without an explicit analysis record")
    _, rows = study._records(config, "full")
    if manifest["observation_digest"] != stable_hash(rows):
        raise RuntimeError("scored observations changed")
    for name, expected in manifest["files"].items():
        if sha256(Path(config.output_root)/"tables"/name) != expected:
            raise RuntimeError("scored table changed: "+name)
    return manifest


def effect(config, frame, control, metric, *, treatment="mars"):
    value = joint_source_group_effect(frame, treatment=treatment, control=control, metric=metric,
        seed=int(stable_hash([config.random_seed, treatment, control, metric])[:12], 16), samples=10000)
    paired = frame[frame["mode"].isin([treatment, control])].pivot(index="case_id", columns="mode", values=metric).dropna()
    value.update(wins=int((paired[treatment] > paired[control]+1e-9).sum()),
                 losses=int((paired[treatment] < paired[control]-1e-9).sum()))
    return value


def corrected(rows):
    rows = _holm(rows, p_field="p_value")
    return [{**row, "claim_eligible": row["ci_low"] > 0 and row["holm_adjusted_p"] < .05} for row in rows]


def score(config):
    from mars.app.tools import study
    study.verify_freeze(config)
    study.require_check(config, "full")
    _, primary, robust = load_inputs(config)
    items = study.schedule(config, "full", primary, robust)
    lookup = {item.key: item for item in items}
    _, records = study._records(config, "full")
    groups = {suite: connected_groups([case for case in primary if case.suite == suite]) for suite in ("analytical", "composition")}
    metrics, raw_predictions = [], []
    for record in records:
        key = study.record_key(record)
        if key not in lookup or record["status"] != "completed":
            continue
        item = lookup[key]
        group_id = groups[item.case.suite].get(item.case.case_id, item.case.group_id)
        values = observation_metric(record, item.case.expected, composition=item.case.suite == "composition", reference_packet=item.case.packet)
        row = {"suite": item.suite, "case_id": item.case_id, "parent_case_id": item.case.case_id, "group_id": group_id,
               "split": item.case.split, "family": item.case.family, "composition_family": item.case.family,
               "protocol": item.case.source.get("protocol") or "unspecified",
               "direction": item.case.packet.task_spec.direction if item.case.suite == "analytical" else
                   (item.case.packet.evidence_packet.get("base_task_spec") or {}).get("direction", "unspecified"),
               "temporal_stratum": item.case.source.get("shift_stratum") or "unspecified",
               "mode": item.mode, "diagnostic_robustness": item.case.robustness, "diagnostic_fault": item.diagnostic,
               "fault": item.fault, **values}
        metrics.append(row)
        raw_predictions.append((item, record))
    frame = pd.DataFrame(metrics)
    if len(frame) != 2870 or frame.duplicated(["suite", "case_id", "mode"]).any():
        raise RuntimeError("scoring did not cover the exact fixed schedule")
    test = frame[(frame.split == "test") & ~frame.diagnostic_robustness & ~frame.diagnostic_fault]
    analytical = test[test.suite == "analytical"]
    secondary = test[test.suite == "composition"]
    main = corrected([effect(config, analytical, control, metric) for control in ("direct", "eager")
                      for metric in ("strict_success", "required_claim_support", "explanation_completeness")])
    composition = corrected([effect(config, secondary, "bm25", metric) for metric in ("strict_success", "plan_valid", "required_claim_support")])
    full_records = {record["case_id"]: record for record in records
                    if record["suite"] == "analytical" and record["mode"] == "mars" and record["split"] == "test"
                    and not record["diagnostic_robustness"] and not record["diagnostic_fault"]}
    roles = []
    fault_frame = frame[(frame.suite == "verification") & frame.fault.notna()]
    diagnostic = fault_frame.groupby(["parent_case_id", "group_id", "composition_family", "mode"])["unsafe_rejection"].mean().reset_index().rename(columns={"parent_case_id": "case_id"})
    for role in SIX_AGENT_ORDER:
        metric = config.role_metrics[role]
        control = "eager" if role == "supervisor" else "mars_no_"+role
        subset = analytical
        if role == "verifier":
            subset = diagnostic
            control = "unchecked"
        selected_ids = {case_id for case_id, record in full_records.items()
                        if any(trace["agent"] == role for trace in record["result"]["agent_contributions"])}
        all_effect = effect(config, subset, control, metric)
        eligible_frame = subset if role == "verifier" else subset[subset.case_id.isin(selected_ids)]
        if eligible_frame.empty:
            selected_effect = {**all_effect, "n": 0, "effect": 0., "ci_low": 0., "ci_high": 0., "p_value": 1.}
        else:
            selected_effect = effect(config, eligible_frame, control, metric)
        traces = [trace for record in full_records.values() for trace in record["result"]["agent_contributions"] if trace["agent"] == role]
        traceable = bool(traces) and all(trace.get("output_fingerprint") and trace.get("consumer_receipts") for trace in traces)
        roles.append({**selected_effect, "role": role, "selected_cases": len(selected_ids), "traceable": traceable,
                      "all_test_effect": all_effect, "endpoint": metric})
    verifier = next(row for row in roles if row["role"] == "verifier")
    verifier.update(source_cases=10, fault_variants=60)
    clean = frame[(frame.suite == "verification") & frame.fault.isna()]
    verifier["clean_false_rejection_rate"] = float(clean[clean["mode"] == "mars"].unsafe_rejection.mean())
    roles = corrected(roles)
    for row in roles:
        row["claim_eligible"] &= bool(row["traceable"] and row["selected_cases"] >= 8 and row["effect"] >= .02)
        if row["role"] == "verifier":
            row["claim_eligible"] &= row["clean_false_rejection_rate"] == 0
    sensitivity = []
    for lineage, contextual in SUPPORT_MAPPINGS:
        components = []
        for item, record in raw_predictions:
            if item.case.split != "test" or item.case.robustness or item.diagnostic or item.case.suite != "analytical":
                continue
            value = observation_metric(record, item.case.expected, reference_packet=item.case.packet,
                support_scores={"direct": 1., "lineage": lineage, "contextual": contextual, "unsupported": 0.})
            components.append({"mode": item.mode, **value})
        for name, weights in WEIGHT_PROFILES.items():
            table = pd.DataFrame(components)
            table["sensitivity_utility"] = sum(weight*table[column] for weight, column in zip(weights,
                ("utility_structured_decision", "utility_evidence_support", "utility_explanation_quality", "utility_uncertainty_quality")))
            sensitivity.extend({"profile": name, "lineage": lineage, "contextual": contextual, "mode": mode,
                                "utility": float(group.sensitivity_utility.mean())} for mode, group in table.groupby("mode"))
    directory = Path(config.output_root)/"tables"
    directory.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(directory/"case_metrics.parquet", index=False)
    frame.to_parquet(directory/"observation_metrics.parquet", index=False)
    pd.DataFrame(sensitivity).to_parquet(directory/"sensitivity.parquet", index=False)
    atomic_json(directory/"diagnostic_derivations.json", [{"parent_case_id": item.case.case_id, "case_id": item.case_id,
        "fault": item.fault or "clean", "mode": item.mode, "source_hash": item.case.source_hash,
        "derivation": record["result"].get("diagnostic_derivation") or {"parent_packet_hash": item.case.packet.evidence_packet_hash,
            "verification_view_hash": item.case.packet.evidence_packet_hash, "candidate_fingerprint": stable_hash(record["result"]["decision"])}}
        for item, record in raw_predictions if item.diagnostic])
    report = {"valid": True, **study._identity(config), **analysis_manifest(), "summaries": mode_summary(frame[~frame.diagnostic_fault & ~frame.diagnostic_robustness]),
        "paired_comparisons": main, "secondary_comparisons": composition, "role_effects": roles,
        "family_metrics": analytical.groupby(["family", "mode"])[["strict_success", "decision_correct", "required_claim_support", "evidence_f1", "downstream_quality"]].mean().reset_index().to_dict("records"),
        "robustness_summaries": mode_summary(frame[frame.diagnostic_robustness]),
        "verification_diagnostics": frame[frame.suite == "verification"].groupby(["mode", "fault"], dropna=False)["unsafe_rejection"].mean().reset_index().fillna("clean").to_dict("records"),
        "descriptive_strata": test.groupby(["suite", "protocol", "direction", "temporal_stratum", "mode"]).agg(
            cases=("strict_success", "size"), strict_success=("strict_success", "mean"),
            required_claim_support=("required_claim_support", "mean"), decision_correct=("decision_correct", "mean")).reset_index().to_dict("records"),
        "sensitivity_configurations": 54, "primary_test_cases": 150, "secondary_test_cases": 90,
        "interpretation": "Effects concern fixed specification-defined tasks. Ties are not equivalence or general superiority."}
    atomic_json(directory/"scoring.json", study._clean(report))
    files = {name: sha256(directory/name) for name in ("case_metrics.parquet", "observation_metrics.parquet", "sensitivity.parquet", "diagnostic_derivations.json", "scoring.json")}
    atomic_json(directory/"manifest.json", {**analysis_manifest(), "files": files, "observation_digest": stable_hash(records)})
    return {"valid": True, "quality_observations": len(frame), "main_comparisons": main, "role_effects": roles}
