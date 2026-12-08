from mars.app.schemas.evaluation_models import AnswerContract
from mars.app.tools.explanations import render, explanation_valid, principal_statement


def composer_node(packet, verification):
    decision = verification["decision"]
    if not verification["accepted"]:
        decision = {**decision, "concept": "evidence_insufficiency", "value": None,
                    "gaps": decision["gaps"] or verification["reason_codes"] or ["delivered_citation_support"]}
    abstained = decision["value"] is None or not verification["accepted"]
    status = "evidence_insufficient" if abstained else "completed"
    contract = AnswerContract(query_id=packet.query_id, task_family=packet.task_spec.task_family,
        output_kind=packet.task_spec.expected_output_kind, execution_status=status, abstained=abstained,
        abstention_reason="; ".join(decision["gaps"] or verification["reason_codes"]) if abstained else None,
        summary=principal_statement(decision), structured_fields={"decision_label": decision["value"],
            "observation": decision["observation"], "missing_requirements": decision["gaps"],
            "missing_evidence_description": decision.get("gap_description"),
            "available_context": decision.get("available_context", {}),
            "chain_validation": decision.get("chain_validation", {})},
        claims=verification["claims"], evidence=verification["evidence"],
        unresolved_questions=decision["gaps"], confidence=.90 if verification["accepted"] else .20)
    answer = render(decision, verified=verification["accepted"], evidence_ids=[row["evidence_id"] for row in verification["evidence"]])
    if verification["accepted"] and any(row["support_grade"] == "lineage" for row in verification["evidence"]):
        answer = answer.replace("The claim is supported by the delivered observations.",
            "The claim has packet-lineage support. The requested chain endpoints were not all independently validated within the supplied scope.")
    # Keep complete source provenance in the contract, with a concise, meaningful
    # mapping after each evidence ID in the displayed explanation.
    mapping = "\n".join("- ["+row["evidence_id"]+"]: "+row["explanation"]+" Sources: "+
                        ", ".join(verification["claims"][i]["citation_refs"][:4])
                        for i, row in enumerate(verification["evidence"]))
    answer = answer.replace("\n\nScope:", "\n"+mapping+"\n\nScope:")
    valid = explanation_valid(answer, verification["claims"])
    if not valid:
        raise RuntimeError("analytical explanation contract failed")
    return {"answer": answer, "answer_contract": contract.model_dump(mode="json"), "explanation_contract_valid": valid}
