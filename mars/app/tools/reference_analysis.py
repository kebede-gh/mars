"""Read archived observations with SQLite read-only mode; never migrate them."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from mars.app.tools.integrity import sha256, atomic_json
from mars.app.tools.inputs import load_inputs, evidence_root
from mars.app.tools.research_scoring import score_prediction
from mars.app.schemas.service_composition import stable_hash


def read_archive(path, modes=None):
    path = Path(path).resolve()
    before = sha256(path)
    if path.with_name(path.name+"-wal").exists() and path.with_name(path.name+"-wal").stat().st_size:
        raise RuntimeError("archived database has an uncheckpointed journal; do not mutate or silently ignore it")
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1", uri=True)) as connection:
        connection.execute("PRAGMA query_only=ON")
        query = "SELECT payload_json FROM observations WHERE status='completed'"
        if modes:
            query += " AND mode IN ("+",".join("?" for _ in modes)+")"
        rows = connection.execute(query, tuple(modes or ())).fetchall()
    if sha256(path) != before:
        raise RuntimeError("archived database changed while being read")
    return [json.loads(row[0]) for row in rows]


def rescore(config):
    _, primary, _ = load_inputs(config)
    lookup = {(case.suite, case.case_id): case for case in primary}
    root = evidence_root(config)
    paths = {"analytical": root/"storage/run/results.sqlite",
             "composition": Path(config.completed_root)/"artifacts/study_release/run/results.sqlite"}
    result, source_hashes = [], {}
    for suite, path in paths.items():
        source_hashes[suite] = sha256(path)
        roles = ("supervisor", "eth_analyst", "sol_analyst", "resolver", "verifier", "composer")
        modes = ["deterministic", *("ablation_no_"+role for role in roles)] if suite == "analytical" else ["mars", "bm25", "oracle", *("mars_no_"+role for role in roles)]
        for row in read_archive(path, modes):
            case = lookup.get((suite, row.get("case_id")))
            if case is None or case.split != "test":
                continue
            response = row.get("result", row)
            contract = response.get("answer_contract") or {}
            decision = response.get("decision") or (response.get("findings") or {}).get("decision") or {}
            text = str(response.get("answer") or row.get("presentation_answer") or "")
            prediction = {**contract, "claims": response.get("claims", contract.get("claims", [])),
                "abstained": response.get("abstained", contract.get("abstained", False)),
                "decision_label": response.get("decision_label", decision.get("label")), "answer": text,
                "explanation_contract_valid": bool(text and all(section in text for section in ("Observed facts", "Verification", "Answer", "Evidence references", "Confidence")))}
            expected = case.expected["final_answer"] if suite == "composition" else case.expected
            if suite == "composition":
                from mars.app.tools.metrics import observation_metric
                updated = {**response, **prediction}
                metrics = observation_metric({**row, "result": updated}, case.expected, composition=True)
            else:
                metrics = score_prediction(expected, prediction)
            result.append({"suite": suite, "case_id": case.case_id, "mode": row["mode"], "repetition": row["repetition"],
                           **metrics})
    if not result or any(not any(row["suite"] == suite for row in result) for suite in paths):
        raise RuntimeError("both preserved reference suites must be available for rescoring")
    from mars.app.tools.integrity import analysis_manifest
    report = {"valid": True, **analysis_manifest(), "sources": source_hashes, "rows": result,
              "policy": "Analysis correction only. Archived observations, labels, ratings and inventories remain unchanged."}
    directory = Path(config.output_root)/"reference_analysis"
    atomic_json(directory/"rescoring.json", report)
    atomic_json(directory/"analysis_record.json", {"valid": True, **analysis_manifest(), "sources": source_hashes,
        "scoring_corrections": ["gold_side_required_evidence", "missing_required_claim_zero", "independent_support_and_conflict_audit",
                                "nonempty_explanation", "primary_counts_exclude_diagnostics"],
        "outputs_changed": False, "rescoring_sha256": sha256(directory/"rescoring.json")})
    return {"valid": True, "observations_rescored": len(result), "source_databases_unchanged": True}
