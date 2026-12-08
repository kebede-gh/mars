from __future__ import annotations
from datetime import datetime
from math import isfinite
from typing import Any
from mars.app.schemas.evaluation_models import TaskFamily, TaskSpec
MarsGraphState = dict[str, Any]


def invalid_numeric_fields(observation):
    measured = {"observed_amount", "threshold", "source_amount_usd", "destination_amount_usd", "amount_ratio",
        "consistency_score", "consistency_threshold", "earlier_activity_rate_per_second", "later_activity_rate_per_second",
        "relative_activity_shift", "events_per_subwindow", "observed_completion_latency_seconds", "median_completion_latency_seconds",
        "completion_latency_rank", "maximum_faster_half_rank", "cohort_size", "latency_percentile_rank"}
    invalid = []
    for key, value in observation.items():
        if value is None or (key not in measured and (isinstance(value, bool) or not isinstance(value, (int, float)))):
            continue
        try:
            valid = not isinstance(value, bool) and isfinite(float(value))
        except (TypeError, ValueError, OverflowError):
            valid = False
        if not valid:
            invalid.append(key)
    return invalid

def packet_source_records(state: MarsGraphState) -> list[dict[str, Any]]:
    packet = state.get("evidence_packet") or {}
    records = packet.get("source_records") or []
    if not records:
        records = [
            row.get("fields") or {}
            for row in packet.get("records") or []
            if isinstance(row, dict)
        ]
    return [row for row in records if isinstance(row, dict)]


def packet_task_evidence(state: MarsGraphState) -> dict[str, Any]:
    packet = state.get("evidence_packet") or {}
    evidence = packet.get("task_evidence") or {}
    return evidence if isinstance(evidence, dict) else {}


def packet_evidence_gaps(state: MarsGraphState) -> list[str]:
    """Return exact missing decisive packet fields, never inferred negatives."""

    spec = TaskSpec.model_validate(state.get("task_spec") or {})
    records = packet_source_records(state)
    task_evidence = packet_task_evidence(state)
    gaps: list[str] = []
    if spec.task_family == TaskFamily.BRIDGE_TRANSACTION_ASSOCIATION:
        candidate = task_evidence.get("candidate_observation") or {}
        message_ids = candidate.get("protocol_message_ids") or []
        if not records:
            gaps.append("source_records[0]")
        else:
            if not records[0].get("source_tx"):
                gaps.append("source_records[0].source_tx")
            if not records[0].get("destination_tx"):
                gaps.append("source_records[0].destination_tx")
        if not isinstance(task_evidence.get("candidate_observation"), dict):
            gaps.append("task_evidence.candidate_observation")
        elif not message_ids or any(
            not str(value or "").strip() for value in message_ids
        ):
            gaps.append(
                "task_evidence.candidate_observation.protocol_message_ids"
            )
        return gaps
    if spec.task_family == TaskFamily.BRIDGE_COMPLETION_VERIFICATION:
        completion = task_evidence.get("completion_latency") or {}
        if completion.get("observed_completion_latency_seconds") is None:
            gaps.append(
                "task_evidence.completion_latency."
                "observed_completion_latency_seconds"
            )
        if completion.get("median_completion_latency_seconds") is None:
            gaps.append(
                "task_evidence.completion_latency."
                "median_completion_latency_seconds"
            )
        if completion.get("completion_latency_rank") is None:
            gaps.append("task_evidence.completion_latency.completion_latency_rank")
        if completion.get("maximum_faster_half_rank") is None:
            gaps.append(
                "task_evidence.completion_latency.maximum_faster_half_rank"
            )
        minimum_size = int(
            spec.thresholds.get("minimum_completion_cohort_size", 12.0)
        )
        if int(completion.get("cohort_size") or 0) < minimum_size:
            gaps.append("task_evidence.completion_latency.cohort_size")
        return gaps
    if spec.task_family == TaskFamily.ACCOUNT_PROFILE_SIMILARITY:
        consistency = task_evidence.get("transfer_consistency") or {}
        required_fields = (
            "source_transfer_uid",
            "destination_transfer_uid",
            "source_asset_id",
            "destination_asset_id",
            "source_amount_usd",
            "destination_amount_usd",
            "consistency_score",
            "consistency_threshold",
        )
        for field in required_fields:
            if consistency.get(field) is None:
                gaps.append(f"task_evidence.transfer_consistency.{field}")
        return gaps
    if spec.task_family == TaskFamily.DIRECTIONAL_BRIDGE_FLOW_SHIFT:
        window = task_evidence.get("activity_shift") or {}
        for field in (
            "earlier_activity_rate_per_second",
            "later_activity_rate_per_second",
            "relative_activity_shift",
        ):
            if window.get(field) is None:
                gaps.append(f"task_evidence.activity_shift.{field}")
        minimum_events = int(
            spec.thresholds.get("minimum_events_per_subwindow", 4.0)
        )
        if int(window.get("events_per_subwindow") or 0) < minimum_events:
            gaps.append("task_evidence.activity_shift.events_per_subwindow")
        return gaps
    if spec.task_family == TaskFamily.LARGE_TRANSFER_QUALIFICATION:
        threshold = task_evidence.get("large_transfer_threshold")
        if not isinstance(threshold, dict):
            gaps.append("task_evidence.large_transfer_threshold")
        else:
            if threshold.get("threshold") is None:
                gaps.append("task_evidence.large_transfer_threshold.threshold")
            if threshold.get("observed_amount") is None:
                gaps.append("task_evidence.large_transfer_threshold.observed_amount")
        return gaps
    if spec.task_family in {
        TaskFamily.BRIDGE_ACTIVITY,
        TaskFamily.BRIDGE_ARBITRATION,
    }:
        if not records:
            gaps.append("source_records[0]")
        return gaps
    if spec.task_family in {
        TaskFamily.BEHAVIORAL_COUNTERPART,
        TaskFamily.WALLET_PROFILE_COMPARISON,
    }:
        profiles = task_evidence.get("address_profiles") or []
        if len(profiles) != 2 or not all(isinstance(row, dict) for row in profiles):
            gaps.append("task_evidence.address_profiles[2]")
        return gaps
    if spec.task_family == TaskFamily.LIQUIDITY_MIGRATION:
        if not isinstance(task_evidence.get("liquidity_window"), dict):
            gaps.append("task_evidence.liquidity_window")
        return gaps
    if spec.task_family == TaskFamily.WHALE_TRANSFER_QUALIFICATION:
        threshold = task_evidence.get("whale_threshold")
        if not isinstance(threshold, dict):
            gaps.append("task_evidence.whale_threshold")
        else:
            if threshold.get("threshold") is None:
                gaps.append("task_evidence.whale_threshold.threshold")
            if threshold.get("observed_amount") is None:
                gaps.append("task_evidence.whale_threshold.observed_amount")
        return gaps
    return [f"unsupported_packet_family:{spec.task_family.value}"]


def _packet_decoy_margin(
    source: dict[str, Any], destination: dict[str, Any]
) -> float:
    same_protocol = str(source.get("protocol") or "").lower() == str(
        destination.get("protocol") or ""
    ).lower()
    same_asset = str(source.get("asset_id") or "").lower() == str(
        destination.get("asset_id") or ""
    ).lower()
    try:
        source_time = datetime.fromisoformat(
            str(source.get("source_observed_at") or "").replace("Z", "+00:00")
        )
        destination_time = datetime.fromisoformat(
            str(destination.get("destination_observed_at") or "").replace(
                "Z", "+00:00"
            )
        )
        time_delta = abs((destination_time - source_time).total_seconds())
    except (TypeError, ValueError):
        time_delta = float("inf")
    try:
        source_amount = float(source.get("source_amount_usd"))
        destination_amount = float(destination.get("destination_amount_usd"))
        amount_delta = abs(source_amount - destination_amount) / max(
            source_amount, 1.0
        )
    except (TypeError, ValueError):
        amount_delta = float("inf")
    if same_protocol and same_asset and time_delta <= 86_400 and amount_delta <= 0.15:
        return 0.10
    if same_protocol and same_asset and time_delta <= 7 * 86_400:
        return 0.20
    return 0.80


def _packet_rule_observation(
    state: MarsGraphState,
    task_spec: TaskSpec,
) -> dict[str, Any] | None:
    """Resolve the five study families only from the distributed packet."""

    if not state.get("evidence_packet"):
        return None
    family = task_spec.task_family
    task_evidence = packet_task_evidence(state)
    records = packet_source_records(state)
    margin = 1.0
    accepted: bool
    if family == TaskFamily.BRIDGE_TRANSACTION_ASSOCIATION:
        if not task_spec.target_tx_pairs:
            return None
        pair = task_spec.target_tx_pairs[0]
        left, right = pair.left.lower(), pair.right.lower()
        accepted = any(
            str(row.get("source_tx_uid") or "").lower() == left
            and str(row.get("destination_tx_uid") or "").lower() == right
            for row in records
        )
        if accepted:
            confidence = max(
                (
                    float(row.get("linkage_confidence") or 0.0)
                    for row in records
                    if str(row.get("source_tx_uid") or "").lower() == left
                    and str(row.get("destination_tx_uid") or "").lower()
                    == right
                ),
                default=0.0,
            )
            margin = abs(
                confidence
                - float(
                    task_spec.thresholds.get(
                        "minimum_linkage_confidence", 0.70
                    )
                )
            )
        else:
            margin = (
                _packet_decoy_margin(records[0], records[-1])
                if len(records) >= 2
                else 0.80
            )
    elif family == TaskFamily.BRIDGE_COMPLETION_VERIFICATION:
        completion = task_evidence.get("completion_latency") or {}
        observed = completion.get("observed_completion_latency_seconds")
        threshold = completion.get("median_completion_latency_seconds")
        latency_rank = completion.get("completion_latency_rank")
        maximum_rank = completion.get("maximum_faster_half_rank")
        if (
            observed is None
            or threshold is None
            or latency_rank is None
            or maximum_rank is None
        ):
            return None
        observed_value = float(observed)
        threshold_value = float(threshold)
        accepted = int(latency_rank) <= int(maximum_rank)
        percentile_rank = completion.get("latency_percentile_rank")
        margin = (
            abs(float(percentile_rank) - 0.50)
            if percentile_rank is not None
            else abs(observed_value - threshold_value)
            / max(abs(threshold_value), 1.0)
        )
    elif family == TaskFamily.ACCOUNT_PROFILE_SIMILARITY:
        consistency = task_evidence.get("transfer_consistency") or {}
        score = consistency.get("consistency_score")
        if score is None:
            return None
        score_value = float(score)
        threshold = float(
            consistency.get("consistency_threshold")
            or task_spec.thresholds.get("transfer_consistency_threshold", 0.70)
        )
        accepted = score_value >= threshold
        margin = abs(score_value - threshold)
    elif family == TaskFamily.DIRECTIONAL_BRIDGE_FLOW_SHIFT:
        window = task_evidence.get("activity_shift") or {}
        relative_shift = window.get("relative_activity_shift")
        if relative_shift is None:
            return None
        shift = float(relative_shift)
        threshold = float(
            task_spec.thresholds.get("relative_activity_threshold", 0.0)
        )
        accepted = shift > threshold
        margin = float(
            window.get("ambiguity_distance")
            if window.get("ambiguity_distance") is not None
            else abs(shift - threshold)
        )
    elif family == TaskFamily.LARGE_TRANSFER_QUALIFICATION:
        threshold_record = task_evidence.get("large_transfer_threshold") or {}
        threshold_value = threshold_record.get("threshold")
        observed_amount = threshold_record.get("observed_amount")
        if threshold_value is None or observed_amount is None:
            return None
        try:
            threshold = float(threshold_value)
            amount = float(observed_amount)
        except (TypeError, ValueError):
            return None
        accepted = amount >= threshold
        margin = abs(amount - threshold) / max(abs(threshold), 1.0)
    else:
        return None
    return {
        "accepted": bool(accepted),
        "decision_margin": float(margin),
        "resolution_basis": "packet_rule",
    }


def _association_membership(state: MarsGraphState) -> dict[str, Any] | None:
    """Establish membership from delivered operands, never from missing peers.

    TaskSpec normalizes transaction strings. Resolve those aliases only when
    the delivered, case-preserving identities are unique (including Solana).
    """
    packet = state.get("evidence_packet") or {}
    execution = packet.get("composition_execution") or {}
    spec = TaskSpec.model_validate(state.get("task_spec") or {})
    if (spec.task_family != TaskFamily.BRIDGE_TRANSACTION_ASSOCIATION
            or execution.get("association_membership_contract") != "delivered_protocol_memberships"):
        return None
    candidate = (packet.get("task_evidence") or {}).get("candidate_observation")
    gaps = []
    if not isinstance(candidate, dict):
        candidate = {}
        gaps.append("task_evidence.candidate_observation")
    targets = ([spec.target_tx_pairs[0].left, spec.target_tx_pairs[0].right]
               if len(spec.target_tx_pairs) == 1 else list(spec.target_transactions))
    if len(targets) != 2 or len(set(targets)) != 2:
        gaps.append("association.two_distinct_queried_transactions")
    if [str(ref).lower() for ref in candidate.get("transaction_pair") or []] != [str(ref).lower() for ref in targets]:
        gaps.append("task_evidence.candidate_observation.transaction_pair")
    messages = candidate.get("protocol_message_ids") or []
    if not messages or any(not str(value or "").strip() for value in messages):
        gaps.append("task_evidence.candidate_observation.protocol_message_ids")
    memberships: dict[str, set[tuple[str, str, str]]] = {}
    exact_refs: dict[str, set[str]] = {}
    for row in packet_source_records(state):
        source_id = str(row.get("source_id") or "")
        row_id = str(row.get("source_row_id") or "")
        episode = str(row.get("episode_id") or row_id)
        message = str(row.get("protocol_message_id") or "")
        for prefix in ("source", "destination"):
            chain, tx = str(row.get(f"{prefix}_chain") or ""), str(row.get(f"{prefix}_tx") or "")
            if chain not in {"ethereum", "solana"} or not tx:
                continue
            ref = f"{chain}:{tx}"
            canonical = ref.lower() if chain == "ethereum" else ref
            exact_refs.setdefault(ref.lower(), set()).add(canonical)
            if source_id and row_id and episode and message and message in messages:
                memberships.setdefault(ref.lower(), set()).add((source_id, episode, message))
    selected = []
    for index, target in enumerate(targets):
        values = memberships.get(target.lower(), set())
        if len(exact_refs.get(target.lower(), set())) != 1 or len(values) != 1:
            gaps.append(f"association.queried_transactions[{index}].unique_episode_membership")
        else:
            selected.append(next(iter(values)))
    if len(selected) == 2:
        same_episode = selected[0][:2] == selected[1][:2]
        same_message = (selected[0][0], selected[0][2]) == (selected[1][0], selected[1][2])
        if same_episode != same_message:
            gaps.append("association.conflicting_episode_message_identity")
    return {"gaps": list(dict.fromkeys(gaps)),
            "accepted": not gaps and len(selected) == 2 and selected[0] == selected[1]}

