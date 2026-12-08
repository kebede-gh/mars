from __future__ import annotations
import math
import random
from collections import defaultdict
from typing import Any
import pandas as pd

def _aggregate_case_level(frame: pd.DataFrame) -> pd.DataFrame:
    identifiers = [
        "case_id",
        "base_case_id",
        "group_id",
        "split",
        "composition_family",
        "analytical_task_family",
        "novelty_stratum",
        "mode",
        "diagnostic_robustness",
    ]
    metrics = [
        column
        for column in frame.columns
        if column not in {*identifiers, "repetition"}
    ]
    aggregated = frame.groupby(identifiers, dropna=False)[metrics].mean().reset_index()
    for column in ("strict_success", "plan_valid"):
        aggregated[f"{column}_majority"] = (
            (aggregated[column] >= 0.5).astype(float).where(aggregated[column].notna())
        )
    return aggregated

def _exact_mcnemar_p(wins: int, losses: int) -> float:
    discordant = wins + losses
    if discordant == 0:
        return 1.0
    tail = sum(math.comb(discordant, k) for k in range(min(wins, losses) + 1))
    return min(1.0, 2.0 * tail / (2**discordant))

def _paired_rows(
    frame: pd.DataFrame,
    treatment: str,
    control: str,
    metric: str,
) -> pd.DataFrame:
    subset = frame[frame["mode"].isin([treatment, control])]
    membership = {mode: set(subset.loc[subset["mode"] == mode, "case_id"]) for mode in (treatment, control)}
    if membership[treatment] != membership[control]:
        raise RuntimeError("incomplete paired comparison; cases cannot be silently intersected")
    if subset.duplicated(["case_id", "mode"]).any():
        raise RuntimeError("aggregate repetitions at case level before paired inference")
    if not subset.empty and (subset.groupby("case_id")[["group_id", "composition_family"]].nunique() > 1).any().any():
        raise RuntimeError("paired source-group or family metadata changed")
    pivot = subset.pivot_table(
        index=["case_id", "group_id", "composition_family"],
        columns="mode",
        values=metric,
        aggfunc="first",
    ).dropna()
    if treatment not in pivot or control not in pivot:
        return pd.DataFrame()
    return pivot.reset_index()

def _holm(rows: list[dict[str, Any]], *, p_field: str = "mcnemar_p") -> list[dict[str, Any]]:
    indexed = sorted(
        enumerate(rows), key=lambda item: float(item[1][p_field]) if item[1].get(p_field) is not None else 1.0
    )
    corrected = [1.0] * len(rows)
    running = 0.0
    count = len(rows)
    for rank, (index, row) in enumerate(indexed):
        probability = float(row[p_field]) if row.get(p_field) is not None else 1.0
        adjusted = min(1.0, (count - rank) * probability)
        running = max(running, adjusted)
        corrected[index] = running
    return [{**row, "holm_adjusted_p": corrected[index]} for index, row in enumerate(rows)]

def joint_source_group_effect(frame: pd.DataFrame, *, treatment: str, control: str,
                               metric: str, seed: int, samples: int = 10_000) -> dict[str, Any]:
    """Keep a source group together even when it spans composition families.

    Stratify by the group's family-membership signature, not by individual
    family rows. The paired sign test swaps the complete source-group outcome;
    repetitions have already been aggregated to one value per case.
    """
    from itertools import product
    pairs = _paired_rows(frame, treatment, control, metric)
    if pairs.empty:
        raise RuntimeError("joint source-group comparison has no complete pairs")
    differences = (pairs[treatment] - pairs[control]).to_dict()
    groups = {str(group_id): group.index.tolist() for group_id, group in pairs.groupby("group_id")}
    strata: dict[tuple[str, ...], list[str]] = defaultdict(list)
    for group_id, indices in groups.items():
        signature = tuple(sorted(set(pairs.loc[indices, "composition_family"].astype(str))))
        strata[signature].append(group_id)
    rng = random.Random(seed)
    estimates = []
    for _ in range(samples):
        indices = [index for signature in sorted(strata) for _ in strata[signature]
                   for index in groups[rng.choice(sorted(strata[signature]))]]
        estimates.append(sum(differences[index] for index in indices) / len(indices))
    estimates.sort()
    totals = [sum(differences[index] for index in indices) for indices in groups.values()]
    nonzero = [value for value in totals if abs(value) > 1e-12]
    observed = abs(sum(totals))
    if len(nonzero) <= 16:
        swaps = [abs(sum(sign * value for sign, value in zip(signs, nonzero)))
                 for signs in product((-1, 1), repeat=len(nonzero))]
        p_value = sum(value >= observed - 1e-12 for value in swaps) / len(swaps)
        method = "exact_source_group_sign_flip"
    else:
        extreme = sum(abs(sum(rng.choice((-1, 1)) * value for value in nonzero)) >= observed - 1e-12
                      for _ in range(samples))
        p_value = (1 + extreme) / (1 + samples)
        method = "monte_carlo_source_group_sign_flip_plus_one"
    return {"treatment": treatment, "control": control, "metric": metric, "n": len(pairs),
            "source_groups": len(groups), "effect": sum(totals) / len(pairs),
            "ci_low": estimates[int(0.025 * (samples - 1))],
            "ci_high": estimates[int(0.975 * (samples - 1))],
            "p_value": p_value, "p_value_method": method,
            "bootstrap_unit": "whole_source_group_stratified_by_family_membership_signature"}

