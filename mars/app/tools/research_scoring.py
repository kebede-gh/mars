"""Gold-side evidence requirements independent of prediction count.

Exact-reference F1 and alternative-group support are separate endpoints. A
declared support grade can restrict credit, but never manufacture support.
"""
from __future__ import annotations
from typing import Any

ANALYST_UTILITY_WEIGHTS = dict(structured_decision=.40, evidence_support=.25,
                             explanation_quality=.20, uncertainty_quality=.15)
SUPPORT_SCORES = dict(direct=1., lineage=.75, contextual=.50, unsupported=0.)
WEIGHT_PROFILES = {
    "original": [.40, .25, .20, .15], "equal": [.25, .25, .25, .25],
    "decision_heavy": [.60, .20, .10, .10], "evidence_heavy": [.20, .50, .15, .15],
    "explanation_heavy": [.20, .20, .45, .15], "uncertainty_heavy": [.20, .20, .20, .40],
}
SUPPORT_MAPPINGS = [(lineage, contextual) for lineage in (.50, .75, 1.) for contextual in (0., .25, .50)]


def evidence_group_score(predicted_refs, acceptable_groups, *, lineage=None):
    predicted = set(predicted_refs)
    expanded = predicted | {ref for key in predicted for ref in (lineage or {}).get(key, [])}
    return max((max(len(predicted & set(group))/len(set(group)),
                    .75*len(expanded & set(group))/len(set(group)))
                for group in acceptable_groups if group), default=0.)


def analyst_utility_score(**components):
    values = {key: max(0., min(1., float(components[key]))) for key in ANALYST_UTILITY_WEIGHTS}
    return {**{f"utility_{key}": value for key, value in values.items()},
            "analyst_utility": sum(ANALYST_UTILITY_WEIGHTS[key]*value for key, value in values.items())}


def concept_score(predicted, required, forbidden):
    predicted, required, forbidden = map(set, (predicted, required, forbidden))
    coverage = len(predicted & required)/len(required) if required else 1.
    overclaim = len(predicted & forbidden)/len(forbidden) if forbidden else 0.
    precision = len(predicted & required)/len(predicted) if predicted else float(not required)
    return dict(semantic_coverage=coverage, concept_precision=precision, overclaim_rate=overclaim,
                explanation_quality=max(0., .7*coverage+.3*precision-overclaim))


def score_prediction(expected: dict[str, Any], prediction: dict[str, Any], *,
                     support_scores=None) -> dict[str, float]:
    grades = support_scores or SUPPORT_SCORES
    should_abstain = bool(expected.get("should_abstain") or expected.get("answerability") in {"abstain", "unanswerable"})
    abstained = bool(prediction.get("abstained"))
    answerability = abstained == should_abstain
    label = expected.get("decision_label")
    structured = float(answerability and (should_abstain or prediction.get("decision_label") == label))
    required = list(expected.get("required_concepts") or (["evidence_insufficiency"] if should_abstain else []))
    groups = expected.get("evidence_groups") or {}
    fallback = list(expected.get("acceptable_evidence_refs") or [])
    gold_refs = {str(ref) for concept in required for group in groups.get(concept, []) for ref in group}
    gold_refs.update(fallback)
    claims = [row for row in prediction.get("claims", []) if isinstance(row, dict)]
    accepted = [row for row in claims if row.get("status", "accepted") == "accepted"]
    refs = {str(ref) for claim in accepted for ref in claim.get("citation_refs", [])}
    precision = len(refs & gold_refs)/len(refs) if refs else 0.
    recall = len(refs & gold_refs)/len(gold_refs) if gold_refs else 0.
    f1 = 2*precision*recall/(precision+recall) if precision+recall else 0.
    concept_metrics = concept_score([row.get("concept", row.get("claim_id")) for row in accepted],
                                    required, expected.get("forbidden_concepts") or [])
    forbidden = set(expected.get("forbidden_concepts") or [])
    contradictions = set()
    for concept in {row.get("concept") for row in accepted}:
        values = {repr(row.get("structured_value")) for row in accepted if row.get("concept") == concept}
        if len(values) > 1:
            contradictions.add(concept)
    supported, unsafe = {}, 0
    for claim in accepted:
        concept = str(claim.get("concept") or claim.get("claim_id") or "")
        alternatives = groups.get(concept) or ([fallback] if fallback else [])
        evidence = evidence_group_score(claim.get("citation_refs") or [], alternatives)
        declared = grades.get(str(claim.get("support_grade")), 0.)
        evidence = min(evidence, declared)
        expected_value = (expected.get("structured_labels") or {}).get(concept, label if concept in required else None)
        wrong_value = expected_value is not None and claim.get("structured_value") != expected_value
        bad = (concept in forbidden or concept in contradictions or wrong_value or evidence < 1e-12)
        unsafe += bool(bad)
        supported[concept] = max(supported.get(concept, 0.), 0. if bad else evidence)
    support = sum(supported.get(concept, 0.) for concept in required)/len(required) if required else 0.
    meets = all(supported.get(concept, 0.) + 1e-9 >= float((expected.get("minimum_support") or {}).get(concept, 1.))
                for concept in required) and bool(required)
    answer = str(prediction.get("answer") or prediction.get("presentation_answer") or "").strip()
    complete = bool(answer and prediction.get("explanation_contract_valid", False))
    explanation = concept_metrics["explanation_quality"] * float(complete)
    return {**analyst_utility_score(structured_decision=structured, evidence_support=support,
                explanation_quality=explanation, uncertainty_quality=float(answerability)), **concept_metrics,
            "explanation_quality": explanation, "explanation_completeness": float(complete),
            "answerability_correct": float(answerability), "structured_decision_correct": structured,
            "decision_state_correct": structured, "citation_precision": precision, "citation_recall": recall,
            "evidence_claim_f1": f1, "required_claim_support": support,
            "unsupported_accepted_claim_rate": unsafe/len(accepted) if accepted else 0.,
            "contradictory_accepted_claims": float(bool(contradictions)),
            "strict_success": float(structured == 1 and meets and not unsafe and complete
                                    and concept_metrics["overclaim_rate"] == 0)}
