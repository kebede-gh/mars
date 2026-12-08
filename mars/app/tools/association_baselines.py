"""Association-only time/amount controls with the registered parameters.

The source-field adapter accepts the frozen packet's endpoint schema. No
canonical fallback and no fitting on test labels are permitted.
"""
import math
from datetime import datetime, timezone
from time import perf_counter
from mars.app.tools.evidence_scope import source_records, row_refs, resolve_alias
from mars.app.tools.explanations import render, explanation_valid

PARAMETERS = dict(time_amount_threshold=.55, calibrated_threshold=.65, time_weight=.40,
                  amount_weight=.60, calibration_slope=8.)


def _target_pair(spec):
    if len(spec.target_tx_pairs) == 1:
        pair = spec.target_tx_pairs[0]
        return [pair.left, pair.right]
    if not spec.target_tx_pairs and len(spec.target_transactions) == 2:
        return list(spec.target_transactions)
    # An incomplete request cannot be completed from other packet rows.
    return []


def _operand(amount, observed_at):
    try:
        if isinstance(amount, bool) or amount is None:
            return None
        amount = abs(float(amount))
        when = datetime.fromisoformat(str(observed_at).replace("Z", "+00:00"))
        if not math.isfinite(amount) or when.utcoffset() is None:
            return None
        return amount, when.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


def run_association(packet, mode):
    if mode not in {"association_time_amount", "association_calibrated"}:
        raise ValueError("unknown association baseline")
    started = perf_counter()
    rows = source_records(packet.evidence_packet)
    targets = _target_pair(packet.task_spec)
    identities = {ref for row in rows for ref in row_refs(row)}
    resolved = [resolve_alias(target, identities) for target in targets]
    gaps = []
    if len(targets) != 2 or targets[0] == targets[1]:
        gaps.append("transaction_pair")
    elif None in resolved or resolved[0] == resolved[1]:
        gaps.append("target_transaction_identity")
    endpoints = []
    for index, exact in enumerate(resolved if not gaps else []):
        matches = []
        for row in rows:
            for prefix in ("source", "destination"):
                if exact and (row.get(prefix+"_tx_uid") == exact or
                    str(row.get(prefix+"_chain"))+":"+str(row.get(prefix+"_tx")) == exact):
                    matches.append(_operand(row.get(prefix+"_amount_usd"), row.get(prefix+"_observed_at")))
        endpoint = matches[0] if matches and None not in matches and len(set(matches)) == 1 else None
        endpoints.append(endpoint)
        if endpoint is None:
            gaps.append(("first" if index == 0 else "second")+"_transaction_time_and_usd_amount")
    complete = not gaps and len(endpoints) == 2
    score, amount_score, time_score = 0., 0., 0.
    if complete:
        left, right = [endpoint[0] for endpoint in endpoints]
        amount_score = min(left, right)/max(left, right, 1e-12)
        times = [endpoint[1] for endpoint in endpoints]
        time_score = math.exp(-abs((times[0]-times[1]).total_seconds())/86400.)
        score = PARAMETERS["time_weight"]*time_score + PARAMETERS["amount_weight"]*amount_score
    threshold = PARAMETERS["calibrated_threshold" if mode == "association_calibrated" else "time_amount_threshold"]
    value = score >= threshold if complete else None
    refs = sorted(identities)
    decision = {"concept": "same_bridge_episode" if complete else "evidence_insufficiency", "value": value,
        "gaps": gaps, "observation": {"time_score": time_score,
        "amount_score": amount_score, "matching_score": score, "matching_threshold": threshold}, "evidence_refs": refs}
    claim = {"claim_id": decision["concept"], "concept": decision["concept"], "structured_value": value if complete else True,
        "status": "accepted" if complete else "unresolved", "citation_refs": refs,
        "support_grade": "contextual" if complete else "unsupported", "support_score": .5 if complete else 0.}
    answer = render(decision, verified=False)
    return {"answer": answer, "decision": decision, "decision_label": value, "abstained": not complete,
        "claims": [claim], "evidence": [], "explanation_contract_valid": explanation_valid(answer, [claim]),
        "agent_contributions": [], "stage_receipts": [], "executed_roles": 0,
        "committed": False, "validation": {"accepted": False, "matching_only": True},
        "parameters": PARAMETERS, "elapsed_ms": (perf_counter()-started)*1000}
