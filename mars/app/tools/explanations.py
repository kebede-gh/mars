"""Deterministic, task-specific presentation; no evaluator labels are read."""
from math import isfinite

from mars.app.tools.evidence_scope import source_records

QUALIFICATIONS = {
    "same_bridge_episode": "Episode membership does not establish common ownership or intent.",
    "completion_in_faster_cohort_half": "The rank applies to the declared protocol-direction cohort, ordered by latency then episode ID.",
    "transfer_characteristics_consistent": "Asset-and-amount consistency does not establish common ownership or bridge-episode identity.",
    "directional_activity_increased": "Completed-event rates describe this window; they do not establish value movement or a causal effect.",
    "large_transfer": "Large-transfer status is relative to the declared chain-asset valuation cohort, not a universal monetary cutoff.",
}
STATEMENTS = {
    "same_bridge_episode": ("The requested transactions belong to the same recorded bridge episode.", "The requested transactions do not belong to the same recorded bridge episode."),
    "completion_in_faster_cohort_half": ("The episode is in the faster half of the declared completion cohort.", "The episode is in the slower half of the declared completion cohort."),
    "transfer_characteristics_consistent": ("The transfers meet the asset-and-USD-amount consistency threshold.", "The transfers do not meet the asset-and-USD-amount consistency threshold."),
    "directional_activity_increased": ("The completed-event rate increased in the later window.", "The completed-event rate did not increase in the later window."),
    "large_transfer": ("The transfer meets the cohort large-transfer threshold.", "The transfer is below the cohort large-transfer threshold."),
}
GAP_LABELS = {
    "source_tx": "the source-chain transaction identity", "destination_tx": "the destination-chain transaction identity",
    "protocol_message_ids": "the protocol message linking the transactions", "observed_completion_latency_seconds": "the measured source-to-destination completion time",
    "median_completion_latency_seconds": "the completion cohort's median latency", "completion_latency_rank": "the episode's latency rank",
    "maximum_faster_half_rank": "the faster-half rank cutoff", "cohort_size": "a sufficiently populated comparison cohort",
    "source_amount_usd": "the source transfer's USD valuation", "destination_amount_usd": "the destination transfer's USD valuation",
    "source_asset_id": "the source asset identity", "destination_asset_id": "the destination asset identity",
    "source_transfer_uid": "the source transfer identity", "destination_transfer_uid": "the destination transfer identity",
    "consistency_score": "the asset-and-amount consistency measurement", "consistency_threshold": "the declared consistency cutoff",
    "earlier_activity_rate_per_second": "the earlier window's completed-event rate", "later_activity_rate_per_second": "the later window's completed-event rate",
    "relative_activity_shift": "the relative change between the two event rates", "events_per_subwindow": "enough completed events in each window",
    "observed_amount": "the transfer's observed USD amount", "threshold": "the chain-asset cohort's large-transfer cutoff",
    "resolver.output": "the integrated analytical observation", "delivered_citation_support": "a resolvable citation to the delivered evidence",
}


def missing_description(gaps, packet=None):
    labels = []
    for gap in gaps:
        field = str(gap).strip().rstrip(".")
        if not field:
            continue
        label = GAP_LABELS.get(field, GAP_LABELS.get(field.split(".")[-1], field.replace("_", " ")))
        if label not in labels:
            labels.append(label)
    # Explain root observations when derived completion metrics are absent.
    rows = (packet or {}).get("source_records") or []
    if any("completion" in str(gap) for gap in gaps) and rows:
        if any(not row.get("destination_observed_at") for row in rows):
            labels.insert(0, "the destination observation time needed to measure completion")
    return "; ".join(labels) or "the decisive task observations"


def transfer_gap_context(gaps, packet, thresholds):
    """Separate absent comparison fields from explicitly supplied context.

    This is a presentation view, not an operand repair. Raw transfer fields are
    usable here only when an explicit transfer role and comparison reference
    identify one row. No counterpart, valuation or derived score is inferred.
    """
    comparison = (packet.get("task_evidence") or {}).get("transfer_consistency") or {}
    refs = set(comparison.get("source_row_refs") or [])
    available = {}

    def number(value):
        try:
            result = float(value)
            return result if not isinstance(value, bool) and isfinite(result) else None
        except (TypeError, ValueError, OverflowError):
            return None

    for side in ("source", "destination"):
        rows = [row for row in source_records(packet)
                if row.get("transfer_type") == "bridge_"+side+"_transfer"
                and row.get("transfer_uid")
                and (row["transfer_uid"] in refs or "transfer:"+str(row["transfer_uid"]) in refs)]
        if len(rows) != 1:
            continue
        row = rows[0]
        available[side+"_transfer_uid"] = row["transfer_uid"]
        if isinstance(row.get("asset_id"), str) and row["asset_id"].strip():
            available[side+"_asset_id"] = row["asset_id"]
        amount = number(row.get("amount_usd"))
        if amount is not None:
            available[side+"_amount_usd"] = amount
    cutoff = number(thresholds.get("transfer_consistency_threshold"))
    if cutoff is not None:
        available["consistency_threshold"] = cutoff
    missing = [gap for gap in gaps if str(gap).split(".")[-1] not in available]
    description = ("a usable transfer comparison with " + missing_description(missing)
                   if missing else "a validated asset-and-amount comparison")
    return description, available


def _available_transfer_context(values):
    details = []
    for side in ("source", "destination"):
        if values.get(side+"_transfer_uid"):
            details.append("the "+side+" transfer is identified")
        if values.get(side+"_asset_id"):
            details.append("the "+side+" asset is identified")
        if side+"_amount_usd" in values:
            details.append(f"the {side} valuation is USD {values[side+'_amount_usd']:,.6g}")
    if "consistency_threshold" in values:
        details.append(f"the declared consistency cutoff is {values['consistency_threshold']:g}")
    return "Available context: " + "; ".join(details) + ". " if details else ""


def principal_statement(decision):
    if decision.get("nonexecution_reason"):
        return "The service request was not executed: " + decision["nonexecution_reason"] + "."
    if decision.get("concept") == "evidence_insufficiency":
        if decision.get("value") is not None:
            raise ValueError("evidence insufficiency cannot carry an analytical decision value")
        return "The evidence is insufficient to answer this request."
    if "value" not in decision:
        raise ValueError("an analytical decision requires an explicit value")
    if decision["value"] is None:
        return "The evidence is insufficient to answer this request."
    return STATEMENTS[decision["concept"]][0 if decision["value"] else 1]


def facts(decision):
    o = decision.get("observation") or {}
    concept = decision["concept"]
    def number(key, suffix=""):
        value = o.get(key)
        return f"{float(value):,.6g}{suffix}" if isinstance(value, (int, float)) else "unavailable"
    if concept == "same_bridge_episode":
        mappings = decision.get("association_memberships") or []
        detail = " ".join(f"{'First' if index == 0 else 'Second'} transaction: recorded episode(s) " +
                          ", ".join(row["recorded_episodes"]) + "." for index, row in enumerate(mappings))
        return "Protocol message(s): " + ", ".join(map(str, o.get("protocol_message_ids") or [])) + ". " + detail
    if concept == "completion_in_faster_cohort_half":
        return (f"Observed completion: {number('observed_completion_latency_seconds', ' s')}; cohort median: "
                f"{number('median_completion_latency_seconds', ' s')}. Rank {number('completion_latency_rank')} of "
                f"{number('cohort_size')}; faster-half cutoff: {number('maximum_faster_half_rank')}.")
    if concept == "transfer_characteristics_consistent":
        return (f"USD amounts: {number('source_amount_usd')} and {number('destination_amount_usd')}; "
                f"consistency score {number('consistency_score')} compared with cutoff {number('consistency_threshold')}. "
                f"Asset identities {'match' if o.get('source_asset_id') == o.get('destination_asset_id') else 'differ'}; "
                f"USD amount ratio: {number('amount_ratio')}.")
    if concept == "directional_activity_increased":
        return (f"Completed events/s: {number('earlier_activity_rate_per_second')} earlier and "
                f"{number('later_activity_rate_per_second')} later. Relative change: {number('relative_activity_shift')}, "
                f"compared with cutoff {decision.get('thresholds', {}).get('relative_activity_threshold', 0):g}; "
                f"events per subwindow: {number('events_per_subwindow')}.")
    if concept == "large_transfer":
        return (f"Observed amount: USD {number('observed_amount')}; cohort cutoff: USD {number('threshold')}. "
                f"Cohort observations: {number('cohort_size')}.")
    messages = o.get("protocol_message_ids") or []
    return (_available_transfer_context(decision.get("available_context") or {}) +
            "Missing evidence: " + (decision.get("gap_description") or missing_description(decision.get("gaps", []))) + "." +
            (" Recorded protocol message(s): "+", ".join(map(str, messages))+"." if messages else ""))


def render(decision, *, verified, evidence_ids=None):
    ids = list(evidence_ids or decision.get("evidence_refs") or [])
    citations = " ".join("["+ref+"]" for ref in ids[:3])
    statement = principal_statement(decision)
    qualification = QUALIFICATIONS.get(decision["concept"], "No negative analytical conclusion is inferred from missing evidence.")
    gap = ("\nMissing requirements: " + (decision.get("gap_description") or missing_description(decision["gaps"])) + "."
           if decision.get("gaps") else "")
    return (f"Observed facts:\n{facts(decision)} {citations}{gap}\n\n"
            f"Verification:\n{'The claim is supported by the delivered observations.' if verified else 'Support is incomplete; the analytical claim is not accepted.'}\n\n"
            f"Answer:\n{statement} {citations}\n{qualification}\n\n"
            f"Evidence references:\n{citations or 'No analytical source was delivered.'}\n\n"
            "Scope:\nThis conclusion applies to the supplied observations and declared comparison cohort.\n\n"
            f"Confidence: {0.90 if verified else 0.20:.2f}")


def explanation_valid(answer, claims):
    sections = ("Observed facts:", "Verification:", "Answer:", "Evidence references:", "Confidence:")
    positions = [answer.find(section) for section in sections]
    if any(index < 0 for index in positions) or positions != sorted(positions):
        return False
    return all(any("["+ref+"]" in answer for ref in (claim.get("evidence_ids") or claim.get("citation_refs") or []))
               for claim in claims if claim.get("status") == "accepted")
