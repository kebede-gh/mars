"""Publication derivatives of verified observations; no execution or rescoring.

The aggregate audit is diagnostic. It never upgrades declared support, edits a
claim, or substitutes arithmetic consistency for independent chain evidence.
"""
from collections import Counter
from datetime import datetime
import json
import math
import os
from pathlib import Path
import tempfile
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib import patheffects
import numpy as np
import pandas as pd
from mars.app.schemas.service_composition import stable_hash, SIX_AGENT_ORDER
from mars.app.tools.integrity import sha256, atomic_json, read_jsonl
from mars.app.tools.plot_layout import fit_layout, layout_issues

INK, GRID = "#243746", "#D9E1E5"
PANEL = "#F3F7FA"
COLORS = ["#4F7FA3", "#2B7F79", "#C58B45", "#B8614F", "#7D7797", "#8F9E78"]
ROUTE_HATCHES = ("", "/", ".")
SCORE_COLORS = ("#B8614F", "#C58B45", "#D9DDE0", "#85A8BB", "#2B7F79")
SCORE_HATCHES = ("xx", "..", ".", "/", "")
NAMES = {"mars": "MARS", "direct": "Direct pipeline", "eager": "Eager workflow",
         "bm25": "BM25", "oracle": "Gold-plan replay"}
FAMILIES = {"bridge_transaction_association": "Episode\nassociation",
    "bridge_completion_verification": "Completion\nrank",
    "account_profile_similarity": "Transfer\nconsistency",
    "directional_bridge_flow_shift": "Event-rate\ncomparison",
    "large_transfer_qualification": "Large-transfer\nqualification"}
ROLE_NAMES = dict(zip(SIX_AGENT_ORDER, ("Supervisor", "ETH Analyst", "SOL Analyst", "Resolver", "Verifier", "Composer")))
CRITERIA = ("correctness", "citation_relevance", "coverage", "qualification", "clarity", "analytical_usefulness")
CRITERION_NAMES = ("Correctness", "Citation relevance", "Coverage", "Qualification", "Clarity", "Usefulness")
FONT_SIZE = 25.
ANNOTATION = 21.45
STYLE = {"font.family": "DejaVu Sans", "font.size": FONT_SIZE,
    "axes.titlesize": FONT_SIZE, "axes.titleweight": "bold", "axes.labelsize": FONT_SIZE,
    "xtick.labelsize": FONT_SIZE, "ytick.labelsize": FONT_SIZE, "legend.fontsize": FONT_SIZE,
    "axes.labelcolor": INK, "text.color": INK, "xtick.color": INK, "ytick.color": INK,
    "axes.edgecolor": "#BDCCD6", "axes.facecolor": PANEL, "figure.facecolor": "white",
    "axes.linewidth": .75, "hatch.linewidth": .45,
    "savefig.facecolor": "white", "grid.color": GRID, "grid.linewidth": .85,
    "grid.linestyle": ":", "grid.alpha": .9,
    "legend.frameon": False, "pdf.fonttype": 42, "ps.fonttype": 42,
    "axes.spines.top": True, "axes.spines.right": True}


def pair(left, right, *, width=22., left_margin=.15, bottom=.23, gap=.30):
    # Explicit geometry remains identical for the bounds audit, PDF and PNG.
    figure, axes = plt.subplots(1, 2, figsize=(width, 8.4))
    figure.subplots_adjust(left=left_margin, right=.975, top=.875, bottom=bottom, wspace=gap)
    for axis, title in zip(axes, (left, right)):
        axis.set_title(title, loc="left", pad=20)
        axis.grid(axis="x", color=GRID, linewidth=.65)
        axis.set_axisbelow(True)
    return figure, axes


def ecdf(axis, values, *, color, label, linestyle="-"):
    values = np.sort(np.asarray(values, dtype=float))
    if not len(values) or not np.isfinite(values).all() or (values < 0).any():
        raise RuntimeError("ECDF requires nonempty finite nonnegative observations")
    cumulative = np.arange(1, len(values)+1)/len(values)*100
    axis.fill_between(values, 0, cumulative, step="post", color=color, alpha=.11,
                      linewidth=0, zorder=1)
    axis.step(values, cumulative, where="post", lw=3.2, color=color,
              linestyle=linestyle, label=label, zorder=3)
    axis.set_ylim(0, 103)
    axis.set_yticks([0, 25, 50, 75, 100])
    axis.set_xscale("symlog", linthresh=1)
    axis.grid(axis="both", color=GRID, linewidth=.85, linestyle=":")


def _close(a, b):
    try:
        return math.isfinite(float(a)) and math.isfinite(float(b)) and math.isclose(float(a), float(b), rel_tol=1e-8, abs_tol=1e-12)
    except (ValueError, TypeError):
        return False


def audit_flow_observation(packet, result):
    """Inspect supplied aggregate support without changing registered metrics.

    Arithmetic uses the frozen inter-event-rate definition (n-1)/duration.
    Matching two delivered representations is a consistency check, not a new
    independent observation of the underlying bridge or chain events.
    """
    from mars.app.tools.evidence_scope import citation_witnesses, source_records, row_refs
    observation = (packet.evidence_packet.get("task_evidence") or {}).get("activity_shift") or {}
    candidate = result.get("decision") or {}
    claims = [row for row in result.get("claims", []) if row.get("status") == "accepted"]
    aggregate = str(observation.get("aggregate_ref") or "")
    if aggregate and not aggregate.startswith("aggregate_window:"):
        aggregate = "aggregate_window:"+aggregate
    rows = [row for row in source_records(packet.evidence_packet)
            if row.get("source_id") == "aggregate_window" and aggregate in row_refs(row)]
    fields = ("earlier_activity_rate_per_second", "later_activity_rate_per_second",
              "earlier_window_duration_seconds", "later_window_duration_seconds",
              "relative_activity_shift", "events_per_subwindow")
    checks = {}
    for side in ("earlier", "later"):
        duration, rate = observation.get(side+"_window_duration_seconds"), observation.get(side+"_activity_rate_per_second")
        try:
            count = float(observation["events_per_subwindow"])
            checks[side+"_rate"] = count.is_integer() and count >= 2 and float(duration) > 0 and _close(rate, (count-1)/float(duration))
            start = datetime.fromisoformat(observation[side+"_window_start"])
            end = datetime.fromisoformat(observation[side+"_window_end"])
            checks[side+"_duration"] = _close(duration, (end-start).total_seconds())
        except (KeyError, ValueError, TypeError, ZeroDivisionError):
            checks[side+"_rate"] = checks[side+"_duration"] = False
    try:
        early, later = float(observation[fields[0]]), float(observation[fields[1]])
        checks["relative_shift"] = early > 0 and _close(observation.get("relative_activity_shift"), (later-early)/early)
    except (KeyError, ValueError, TypeError, ZeroDivisionError):
        checks["relative_shift"] = False
    checks["unique_aggregate_record"] = len(rows) == 1
    checks["aggregate_fields_match"] = len(rows) == 1 and all(_close(rows[0].get(key), observation.get(key)) for key in fields)
    checks["candidate_observation_unchanged"] = candidate.get("observation") == observation
    checks["candidate_operands_hash"] = candidate.get("operands_hash") == stable_hash(observation)
    witnesses = citation_witnesses(packet.evidence_packet)
    checks["citations_in_scope"] = bool(claims) and all(claim.get("citation_refs") and
        all(ref in witnesses for ref in claim["citation_refs"]) for claim in claims)
    evidence = {row["evidence_id"]: row for row in result.get("evidence", [])}
    # Runtime uses evidence_records; review packets use evidence. Both are exact
    # typed outputs, and no source-store lookup is permitted here.
    evidence.update({row["evidence_id"]: row for row in result.get("evidence_records", [])})
    records = [evidence[key] for claim in claims for key in claim.get("evidence_ids", []) if key in evidence]
    payload_keys = ("evidence_id", "query_id", "claim_id", "dataset", "evidence_type", "raw_refs", "transaction_refs",
        "aggregate_refs", "lineage_refs", "source_row_ids", "provenance_bindings", "temporal_scope", "availability",
        "support_grade", "support_score", "explanation")
    checks["aggregate_provenance_bound"] = bool(aggregate and records) and all(
        aggregate in row.get("aggregate_refs", []) and
        (row.get("provenance_bindings") or {}).get(aggregate) == witnesses.get(aggregate) and
        all(key in row for key in payload_keys) and
        row.get("integrity_hash") == stable_hash({key: row[key] for key in payload_keys})
        for row in records)
    threshold = packet.task_spec.thresholds.get("relative_activity_threshold", 0.)
    try:
        checks["predicate_matches"] = bool(claims) and candidate.get("value") is not None and (
            candidate["value"] == (float(observation["relative_activity_shift"]) > threshold)) and all(
            claim.get("concept") == "directional_activity_increased" and claim.get("structured_value") == candidate["value"] for claim in claims)
    except (KeyError, ValueError, TypeError):
        checks["predicate_matches"] = False
    checks["enough_events"] = _close(observation.get("events_per_subwindow"), observation.get("events_per_subwindow")) and float(
        observation.get("events_per_subwindow", 0)) >= packet.task_spec.thresholds.get("minimum_events_per_subwindow", 0)
    chain = candidate.get("chain_validation") or {}
    from mars.app.graph.nodes_supervisor import required_chains
    required = {"eth_analyst" if name == "ethereum" else "sol_analyst" for name in required_chains(packet)}
    complete = bool(required) and required <= chain.keys() and all(chain[role].get("complete", False) for role in required)
    applicable = bool(claims and not result.get("abstained") and any(
        row.get("concept") == "directional_activity_increased" for row in claims))
    return {"applicable": applicable, "aggregate_ref": aggregate,
        "checks": checks, "aggregate_consistent": applicable and all(checks.values()),
        "endpoint_validation_complete": complete, "chain_validation": chain,
        "declared_support_grades": sorted({str(row.get("support_grade")) for row in claims}),
        "observation_sha256": stable_hash(observation), "claim_sha256": stable_hash(claims),
        "interpretation": "supplied aggregate consistency; independent endpoint support remains unchanged",
        "scores_modified": False}


def role_distributions(primary, frame, report, records):
    """Use actual stage receipts for selection; never select cases by effect."""
    full = {row["case_id"]: row for row in records if row["suite"] == "analytical" and row["mode"] == "mars"
            and row["split"] == "test" and not row["diagnostic_robustness"] and not row["diagnostic_fault"]}
    groups = []
    for role in SIX_AGENT_ORDER:
        summary = next(row for row in report["role_effects"] if row["role"] == role)
        metric = summary["endpoint"]
        if role == "verifier":
            diagnostic = frame[(frame.suite == "verification") & frame.fault.notna()]
            data = diagnostic.groupby(["parent_case_id", "mode"])[metric].mean().unstack()
            data = data[["mars", "unchecked"]].dropna()
            delta = data.mars-data.unchecked
        else:
            selected = {case_id for case_id, record in full.items() if any(
                trace["agent"] == role for trace in record["result"]["agent_contributions"])}
            control = "eager" if role == "supervisor" else "mars_no_"+role
            data = primary[primary.case_id.isin(selected) & primary["mode"].isin(["mars", control])]
            data = data.pivot(index="case_id", columns="mode", values=metric).dropna()
            delta = data.mars-data[control]
        if len(delta) != summary["n"] or not _close(float(delta.mean()), summary["effect"]):
            raise RuntimeError("role plot disagrees with registered matched endpoint: "+role)
        if int((delta > 1e-9).sum()) != summary["wins"]:
            raise RuntimeError("role prevalence disagrees with scored pairs: "+role)
        groups.append({**summary, "case_ids": delta.index.tolist(), "native_effects": delta.tolist(),
            "normalized_effects": (100*delta/(6 if role == "supervisor" else 1)).tolist()})
    return groups


def triptych(titles, ratios, *, left=.115, bottom=.25, gaps=(.045, .045), width=24.):
    """Allocate independent panel and gutter widths to the content, not thirds."""
    if len(titles) != 3 or len(ratios) != 3 or len(gaps) != 2 or min(ratios) <= 0:
        raise ValueError("a triptych requires three positive panel weights and two gutters")
    usable = .985-left-sum(gaps)
    if usable <= 0:
        raise ValueError("panel margins leave no drawing space")
    figure = plt.figure(figsize=(width, 8.4))
    axes, cursor = [], left
    for index, (title, ratio) in enumerate(zip(titles, ratios)):
        panel_width = usable*ratio/sum(ratios)
        axis = figure.add_axes([cursor, bottom, panel_width, .875-bottom])
        axis.set_title(title, loc="left", pad=20)
        axis.grid(axis="x", color=GRID, linewidth=.85, linestyle=":")
        axis.set_axisbelow(True)
        axes.append(axis)
        cursor += panel_width+(gaps[index] if index < 2 else 0)
    return figure, axes


def panel_legend(axis, handles=None, labels=None, *, columns=2):
    options = dict(loc="upper center", bbox_to_anchor=(.5, -.235), ncols=columns,
        columnspacing=.75, handlelength=1.1, handletextpad=.4, fontsize=ANNOTATION, frameon=False)
    return axis.legend(handles, labels, **options) if handles is not None else axis.legend(**options)


def inset_legend(axis, handles, labels, **placement):
    legend = axis.legend(handles, labels, ncols=1, fontsize=ANNOTATION,
        frameon=True, facecolor="#F5F5F5", edgecolor="#D3D7DA", framealpha=.95,
        borderpad=.5, labelspacing=.45, handlelength=1.2, handletextpad=.5, **placement)
    legend.get_frame().set_linewidth(.8)
    return legend


def row_guides(axis, positions, *, colors=None):
    """Constant-height category guides; their extent does not encode a value."""
    for index, position in enumerate(positions):
        color = colors[index % len(colors)] if colors is not None else COLORS[0]
        alpha = .055 if colors is not None else (.055 if index % 2 == 0 else .015)
        axis.axhspan(position-.46, position+.46, color=color, alpha=alpha,
                     linewidth=0, zorder=0)


def bar_label(axis, x, y, text, fill, *, light=True, weight="normal"):
    return axis.text(x, y, text, ha="center", va="center", fontsize=ANNOTATION,
        color="white" if light else INK, weight=weight,
        path_effects=[patheffects.withStroke(linewidth=2., foreground=fill)])


def draw_routed_work(axis, primary):
    selected = primary[primary["mode"].isin(["mars", "eager"])]
    work = pd.crosstab(selected["mode"], selected.executed_roles).reindex(["mars", "eager"], fill_value=0)
    counts = work.sum(axis=1)
    if not counts.eq(counts.iloc[0]).all() or not counts.iloc[0]:
        raise RuntimeError("routed-work comparison requires equal nonempty case assignments")
    row_guides(axis, range(2))
    start = np.zeros(2)
    for index, stage_count in enumerate(work.columns):
        shares = work[stage_count].to_numpy()/counts.to_numpy()*100
        axis.barh([0, 1], shares, left=start, color=COLORS[index], height=.50,
            edgecolor=INK, lw=.5, hatch=ROUTE_HATCHES[index], label=f"{int(stage_count)} roles")
        for row, (offset, share, count) in enumerate(zip(start, shares, work[stage_count])):
            if share >= 12:
                bar_label(axis, offset+share/2, row, f"{count}\n{share:.0f}%", COLORS[index],
                          light=True, weight="bold")
        start += shares
    avoided = float(primary[primary["mode"] == "mars"].work_avoided.sum())
    eager = float((work.loc["eager"]*work.columns).sum())
    axis.set(yticks=[0, 1], yticklabels=["MARS", "Eager workflow"], xlim=(0, 100),
        ylim=(1.7, -.7), xlabel="Analytical requests (%)")
    axis.text(.03, .025, f"{avoided:.0f} executions avoided\n{100*avoided/eager:.1f}% reduction",
        transform=axis.transAxes, fontsize=ANNOTATION, va="bottom",
        bbox={"boxstyle": "round,pad=.35", "facecolor": "#E4EFED", "edgecolor": "#C4D9D5", "linewidth": .7})
    panel_legend(axis, columns=len(work.columns))
    return {"stage_counts": work.reset_index().to_dict("records"), "avoided_roles": avoided,
            "eager_roles": eager, "cases_per_condition": int(counts.iloc[0])}


def timing_note(axis, heading, lines):
    axis.text(.045, .94, "\n".join([heading, *lines]), transform=axis.transAxes,
        ha="left", va="top", fontsize=ANNOTATION, linespacing=1.25, zorder=6,
        bbox={"boxstyle": "round,pad=.45", "facecolor": "#F5F5F5",
              "edgecolor": "#D3D7DA", "alpha": .95, "linewidth": .8})


def draw_analytic_times(axis, timing):
    selected = timing[timing.workers == 1]
    values = {}
    for mode, color, line in (("mars", COLORS[1], "-"), ("direct", COLORS[3], "--")):
        samples = selected[selected["mode"] == mode].elapsed_ms
        values[mode] = samples.tolist()
        label = "MARS" if mode == "mars" else "Direct"
        ecdf(axis, samples, color=color, label=f"{label} ({samples.median():.2f} ms)", linestyle=line)
    timing_note(axis, "95th percentile:", [
        f"MARS {np.quantile(values['mars'], .95):.2f} ms",
        f"Direct {np.quantile(values['direct'], .95):.2f} ms"])
    axis.set(xlabel="Service time (ms)", ylabel="Completed timings (%)")
    panel_legend(axis, columns=2)
    return {"times_ms": values, "worker_count": 1, "repetitions": 3}


def draw_composition_times(axis, frame):
    selected = frame[(frame.suite == "composition") & (frame.split == "test") & ~frame.diagnostic_robustness]
    values = {}
    for mode, color, line in (("mars", COLORS[1], "-"), ("bm25", COLORS[2], "--")):
        samples = selected[selected["mode"] == mode].elapsed_ms
        values[mode] = samples.tolist()
        ecdf(axis, samples, color=color, label=NAMES[mode], linestyle=line)
    timing_note(axis, "Median:", [
        f"MARS {np.median(values['mars']):.2f} ms",
        f"BM25 {np.median(values['bm25']):.2f} ms"])
    axis.set(xlabel="Replay time (ms)", ylabel="Completed cases (%)")
    panel_legend(axis, columns=2)
    return {"times_ms": values, "measurement": "single_execution_replay", "quality_cases_per_condition": 90}


def figure_efficiency(data):
    fig, axes = triptych(("(a) Routed work", "(b) Analytical service time", "(c) Composition replay"),
                         (.90, 1.12, 1.0), left=.145, gaps=(.060, .065))
    work = draw_routed_work(axes[0], data["primary"])
    analytical = draw_analytic_times(axes[1], data["timing"])
    composition = draw_composition_times(axes[2], data["frame"])
    # Notes summarize the recorded curves without covering their trajectories.
    return fig, {"routing": work, "analytical_service_time": analytical,
        "composition_replay": composition, "quality_all_conditions": data["primary"][
            data["primary"]["mode"].isin(["mars", "direct", "eager"])].groupby("mode")[[
            "decision_correct", "required_claim_support", "strict_success"]].mean().reset_index().to_dict("records")}


def sensitivity_losses(table):
    """Pair every ablation with full MARS at the identical registered setting.

    The interval is the observed range over 54 settings, not a confidence
    interval. Neither the utility definition nor the case outputs are changed.
    """
    keys = ["profile", "lineage", "contextual"]
    modes = {"supervisor": "eager", **{role: "mars_no_"+role for role in SIX_AGENT_ORDER[1:]}}
    required = {"mode", "utility", *keys}
    if not required <= set(table):
        raise RuntimeError("sensitivity table lacks registered configuration keys")
    selected = table[table["mode"].isin(["mars", *modes.values()])]
    if selected.duplicated(["mode", *keys]).any():
        raise RuntimeError("duplicate sensitivity configuration")
    full = selected[selected["mode"] == "mars"].set_index(keys).utility.sort_index()
    if len(full) != 54 or not np.isfinite(full.to_numpy()).all():
        raise RuntimeError("full MARS must retain all 54 finite sensitivity settings")
    result = []
    for role, mode in modes.items():
        control = selected[selected["mode"] == mode].set_index(keys).utility.sort_index()
        if not full.index.equals(control.index) or not np.isfinite(control.to_numpy()).all():
            raise RuntimeError("sensitivity conditions have unmatched settings: "+mode)
        delta = 100*(full-control)
        original_key = ("original", .75, .50)
        if original_key not in delta.index:
            raise RuntimeError("registered original sensitivity setting is missing")
        result.append({"role": role, "control": mode, "setting_count": len(delta),
            "original_loss_pp": float(delta.loc[original_key]), "minimum_loss_pp": float(delta.min()),
            "maximum_loss_pp": float(delta.max()), "median_loss_pp": float(delta.median()),
            "settings": [{**dict(zip(keys, index)), "full_utility": float(full.loc[index]),
                "control_utility": float(control.loc[index]), "loss_pp": float(value)} for index, value in delta.items()]})
    return result


def draw_role_effects(axis, roles):
    row_guides(axis, range(1, 7), colors=COLORS)
    boxes = axis.boxplot([row["normalized_effects"] for row in roles], orientation="horizontal",
        patch_artist=True, widths=.44, showfliers=False, medianprops={"color": INK, "linewidth": 1.4})
    for box in boxes["boxes"]:
        box.set(facecolor="#DCEBE7", edgecolor=COLORS[1], linewidth=1.1, hatch="/")
    for i, row in enumerate(roles, start=1):
        values = np.asarray(row["normalized_effects"])
        axis.scatter(values, i+np.linspace(-.15, .15, len(values)), color=COLORS[0], alpha=.45, s=28, linewidths=0, zorder=3)
        scale = 100/(6 if row["role"] == "supervisor" else 1)
        axis.plot([row["ci_low"]*scale, row["ci_high"]*scale], [i, i], color=INK, lw=2.2, zorder=4)
        axis.scatter([row["effect"]*scale], [i], marker="D", color=COLORS[1], edgecolor=INK, s=105, zorder=5)
        native = f"{row['effect']:+.2f} roles" if row["role"] == "supervisor" else f"{100*row['effect']:+.1f} pp"
        axis.text(107, i, native, ha="left", va="center", fontsize=ANNOTATION)
    axis.set(yticks=range(1, 7), yticklabels=[ROLE_NAMES[row["role"]] for row in roles],
        xlabel="Matched effect (% of scale)", xlim=(-4, 150), ylim=(6.65, .35), xticks=[0, 25, 50, 75, 100])
    axis.axvline(0, color="#8B979F", lw=1.)
    inset_legend(axis, [Line2D([], [], marker="o", linestyle="none", color=COLORS[0]),
        Line2D([], [], marker="D", color=COLORS[1])], ["Case", "Mean / 95% CI"],
        loc="center", bbox_to_anchor=(.43, .30))


def draw_prevalence(axis, roles):
    row_guides(axis, range(1, 7), colors=COLORS)
    for i, row in enumerate(roles, start=1):
        value = 100*row["wins"]/row["n"] if row["n"] else 0
        axis.barh(i, value, color=COLORS[i-1], height=.52, edgecolor=INK, lw=.5, hatch="/")
        if value >= 20:
            bar_label(axis, value/2, i, f"{value:.0f}%", COLORS[i-1], light=True)
        else:
            axis.text(value+2, i, f"{value:.0f}%", va="center", ha="left", color=INK, fontsize=ANNOTATION)
        axis.text(104, i, f"n={row['n']}", va="center", fontsize=ANNOTATION)
    axis.set(yticks=range(1, 7), yticklabels=[], xlabel="Beneficial cases (%)", xlim=(0, 132),
        ylim=(6.65, .35), xticks=[0, 25, 50, 75, 100])
    axis.tick_params(axis="y", left=False)


def draw_sensitivity(axis, losses):
    row_guides(axis, range(1, 7), colors=COLORS)
    all_values = np.array([point["loss_pp"] for row in losses for point in row["settings"]])
    for i, row in enumerate(losses, start=1):
        low, high = row["minimum_loss_pp"], row["maximum_loss_pp"]
        axis.barh(i, high-low, left=low, height=.38, color=COLORS[i-1], alpha=.17,
                  linewidth=0, zorder=1)
        axis.plot([low, high], [i, i], lw=1.5, color=COLORS[1], zorder=3)
        axis.plot([low, high], [i, i], linestyle="none", marker="|", color=COLORS[1], ms=13, zorder=3)
        points = [point["loss_pp"] for point in row["settings"]]
        axis.scatter(points, i+np.linspace(-.10, .10, len(points)), color=COLORS[0], alpha=.35, s=17, zorder=4)
        axis.scatter([row["original_loss_pp"]], [i], color=COLORS[2], marker="D", edgecolor=INK, s=95, zorder=5)
    axis.axvline(0, color=INK, linestyle=":", lw=1.2)
    axis.set(yticks=range(1, 7), yticklabels=[], ylim=(6.65, .35),
        xlim=(min(-2., float(all_values.min())-2), max(20., float(all_values.max())+4)), xlabel="Utility loss (pp)")
    axis.tick_params(axis="y", left=False)
    inset_legend(axis, [Line2D([], [], color=COLORS[2], marker="D", linestyle="none"),
        Line2D([], [], color=COLORS[1], marker="|", lw=2)], ["Original", "54-setting range"],
        loc="upper right", bbox_to_anchor=(.985, .995))


def figure_roles(data):
    roles = data["roles"]
    losses = sensitivity_losses(data["sensitivity"])
    if [row["role"] for row in roles] != [row["role"] for row in losses]:
        raise RuntimeError("role and sensitivity panels have different row orders")
    fig, axes = triptych(("(a) Matched role effects", "(b) Beneficial cases", "(c) Utility sensitivity"),
        (1.30, .95, 1.10), left=.115, bottom=.17)
    fig.set_size_inches(fig.get_figwidth(), 7.4)
    draw_role_effects(axes[0], roles)
    draw_prevalence(axes[1], roles)
    draw_sensitivity(axes[2], losses)
    return fig, {"matched_roles": roles, "sensitivity_losses": losses,
        "sensitivity_interval": "minimum_to_maximum_across_54_fixed_settings",
        "supervisor_sensitivity_counterpart": "eager"}


def draw_landscape(axis, episodes):
    row_guides(axis, range(3))
    axis.axvspan(101, 145, color="white", alpha=.55, linewidth=0, zorder=.1)
    required = {"source_chain", "source_amount_usd", "destination_tx_uid", "destination_observed_at"}
    if not required <= set(episodes):
        raise RuntimeError("frozen bridge episodes lack landscape fields")
    bridge = episodes.copy()
    bridge["direction"] = bridge.source_chain.map({"ethereum": "ETH to SOL", "solana": "SOL to ETH"})
    if bridge.direction.isna().any():
        raise RuntimeError("unexpected bridge direction")
    bridge["observed"] = bridge.destination_tx_uid.fillna("").astype(str).str.len().gt(0) & bridge.destination_observed_at.notna()
    summary = []
    for i, label in enumerate(("ETH to SOL", "SOL to ETH", "All episodes")):
        subset = bridge if label == "All episodes" else bridge[bridge.direction == label]
        amounts = pd.to_numeric(subset.source_amount_usd, errors="coerce")
        median = amounts[amounts > 0].median()
        if not len(subset) or not np.isfinite(median):
            raise RuntimeError("landscape requires populated groups and positive valuations")
        count, total = int(subset.observed.sum()), len(subset)
        summary.append({"direction": label, "observed": count, "total": total, "median_usd": float(median)})
        share = 100*count/total
        axis.barh(i, share, color=COLORS[1], height=.44, edgecolor=INK, lw=.5)
        axis.barh(i, 100-share, left=share, color=COLORS[2], height=.44, hatch="//", edgecolor=INK, lw=.5)
        for start, fraction, n, fill in ((0, share, count, COLORS[1]),
                                         (share, 100-share, total-count, COLORS[2])):
            if fraction >= 14:
                bar_label(axis, start+fraction/2, i, f"{n:,}\n{fraction:.0f}%",
                          fill, light=True, weight="bold")
        axis.text(103, i, "$"+format(median, ",.0f"), va="center", fontsize=ANNOTATION)
    axis.set(yticks=range(3), yticklabels=[row["direction"] for row in summary], xlim=(0, 145),
        ylim=(2.6, -.7), xticks=[0, 50, 100], xlabel="Supplied episodes (%)")
    axis.text(103, -.52, "Median USD", fontsize=ANNOTATION)
    panel_legend(axis, [Patch(facecolor=COLORS[1]), Patch(facecolor=COLORS[2], hatch="//")], ["Observed", "Destination gap"])
    return summary


def draw_human_distribution(axis, ratings):
    row_guides(axis, range(6))
    start = np.zeros(6)
    colors = SCORE_COLORS
    distribution = []
    for score, color in enumerate(colors, start=1):
        shares = np.array([100*sum(row[key] == score for row in ratings)/len(ratings) for key in CRITERIA])
        distribution.append({"score": score, "shares": shares.tolist()})
        axis.barh(range(6), shares, left=start, height=.54, color=color, edgecolor=INK,
                  lw=.4, hatch=SCORE_HATCHES[score-1])
        for i, value in enumerate(shares):
            if value >= 13:
                bar_label(axis, start[i]+value/2, i, f"{value:.0f}%", color, light=score == 5)
        start += shares
    axis.set(yticks=range(6), yticklabels=CRITERION_NAMES, ylim=(5.65, -.65), xlim=(0, 100), xlabel="Independent ratings (%)")
    panel_legend(axis, [Patch(facecolor="none", edgecolor="none")]+[Patch(facecolor=color, edgecolor=INK,
        linewidth=.4, hatch=hatch) for color, hatch in zip(colors, SCORE_HATCHES)],
        ["Score", "1", "2", "3", "4", "5"], columns=6)
    return distribution


def draw_human_profiles(axis, ratings):
    row_guides(axis, range(6))
    means = {}
    for name, color, marker, offset in (("rater_a", COLORS[0], "o", -.07), ("rater_b", COLORS[2], "s", .07)):
        rows = [row for row in ratings if row["rater_id"] == name]
        if not rows:
            raise RuntimeError("both independent rater returns are required")
        values = [float(np.mean([row[key] for row in rows])) for key in CRITERIA]
        means[name] = values
        axis.plot(values, np.arange(6)+offset, color=color, marker=marker, ms=10, lw=2.5, zorder=4,
            label=name.replace("_", " ").title())
    axis.hlines(np.arange(6), np.minimum(means["rater_a"], means["rater_b"]),
                np.maximum(means["rater_a"], means["rater_b"]), color="#A5B7C3", lw=3.5, zorder=2)
    axis.set(yticks=range(6), yticklabels=[], ylim=(5.65, -.65), xlim=(1, 5.18), xticks=[1, 2, 3, 4, 5], xlabel="Mean score (1–5)")
    axis.tick_params(axis="y", left=False)
    axis.legend(loc="center left", frameon=True, edgecolor=GRID, facecolor="white", fontsize=ANNOTATION)
    return means


def figure_humans(data):
    fig, axes = triptych(("(a) Evidence scope", "(b) Explanation ratings", "(c) Rater profiles"),
        (.98, 1.14, .84), left=.105, gaps=(.140, .055), bottom=.25)
    landscape = draw_landscape(axes[0], data["episodes"])
    distribution = draw_human_distribution(axes[1], data["ratings"])
    means = draw_human_profiles(axes[2], data["ratings"])
    return fig, {"landscape": landscape, "criteria": list(CRITERIA), "score_distribution": distribution,
        "rater_means": means, "ratings": data["ratings"], "review": data["review"]}


BUILDERS = {
    "quality_efficiency": (figure_efficiency, "(a) Executed roles on the same 150 analytical test cases under MARS and the eager workflow. (b) One-worker analytical service-time ECDFs over three repetitions, 450 timings per condition. Legend values are medians. (c) Offline composition-replay service-time ECDFs on 90 test cases per condition. Fills follow the empirical cumulative curves. Both time axes use symlog scaling. Analytical timing and composition replay use their separately labelled conditions and measurement protocols."),
    "agent_contributions": (figure_roles, "(a) Responsibility-specific matched role effects, case distributions, mean diamonds and connected-source-group 95% intervals, with native-unit annotations. Supervisor effects use a six-role display scale; other effects use a 0–1 scale. (b) Beneficial-pair prevalence and paired n. Verifier variants are averaged within ten parent cases. (c) Paired Analyst Utility loss relative to full MARS at the identical setting: diamond = original weights and support mapping; endpoints = minimum and maximum over all 54 fixed settings; faint points = individual settings. Supervisor uses the eager counterpart; other rows withhold the named role's output or check."),
    "evidence_explanations": (figure_humans, "(a) Directional destination coverage and positive-valuation medians in the frozen 1,200-episode source cohort. (b) All 120 independent 1–5 ratings per criterion on the fixed 60-case analytical review sample. (c) Separate rater means in the same criterion order, shared with panel (b). Review quality averages (score−1)/4 over both raters and all six criteria; source-group uncertainty is reported in review/validation.json."),
}


def load_plot_data(config):
    from mars.app.tools import study
    from mars.app.tools.analysis import verify_scores
    from mars.app.tools.performance import verify_performance
    from mars.app.tools.inputs import load_inputs, evidence_root
    study.verify_freeze(config)
    score_manifest = verify_scores(config)
    performance = verify_performance(config)
    input_hashes, cases, _ = load_inputs(config)
    root = Path(config.output_root)
    episode_name = "mars/data/canonical/canonical_bridge_episodes.parquet"
    episode = evidence_root(config)/episode_name
    if sha256(episode) != input_hashes.get(episode_name):
        raise RuntimeError("publication landscape is not the registered canonical episode input")
    frame = pd.read_parquet(root/"tables/case_metrics.parquet")
    report = json.loads((root/"tables/scoring.json").read_text(encoding="utf-8"))
    primary = frame[(frame.suite == "analytical") & (frame.split == "test") & ~frame.diagnostic_robustness & ~frame.diagnostic_fault]
    _, records = study._records(config, "full")
    timing = []
    for name in sorted(performance["files"]):
        batch = json.loads((root/"performance"/name).read_text(encoding="utf-8"))
        timing.extend({**row, "mode": batch["mode"], "workers": batch["workers"], "repetition": batch["repetition"]} for row in batch["observations"])
    inputs = {path.relative_to(root).as_posix(): sha256(path) for path in [
        root/"tables/manifest.json", root/"tables/case_metrics.parquet", root/"tables/scoring.json", root/"tables/sensitivity.parquet",
        root/"review/validation.json", root/"review/packets.jsonl", root/"review/rater_a.jsonl", root/"review/rater_b.jsonl", root/"performance/manifest.json"]}
    inputs.update({"canonical_episodes": input_hashes[episode_name],
        "observation_digest": score_manifest["observation_digest"], "timing_files": performance["files"]})
    return {"inputs": inputs, "cases": cases, "records": records, "episodes": pd.read_parquet(episode),
        "frame": frame, "primary": primary, "report": report, "roles": role_distributions(primary, frame, report, records),
        "sensitivity": pd.read_parquet(root/"tables/sensitivity.parquet"), "timing": pd.DataFrame(timing), "performance": performance,
        "ratings": [row for name in ("rater_a.jsonl", "rater_b.jsonl") for row in read_jsonl(root/"review"/name)],
        "review": json.loads((root/"review/validation.json").read_text(encoding="utf-8"))}


def flow_audit(data):
    cases = {(case.suite, case.case_id): case for case in data["cases"]}
    rows = []
    for record in data["records"]:
        if record["suite"] != "analytical" or record["diagnostic_fault"] or record["diagnostic_robustness"]:
            continue
        case = cases[("analytical", record["case_id"])]
        if case.family != "directional_bridge_flow_shift":
            continue
        rows.append({"case_id": case.case_id, "split": case.split, "mode": record["mode"],
            **audit_flow_observation(case.packet, record["result"])})
    return {"diagnostic_only": True, "scores_modified": False, "execution_modified": False,
        "scope": "all recorded non-degraded analytical flow observations, all conditions and splits",
        "interpretation": "Arithmetic consistency and a bound supplied aggregate do not prove independently observed chain endpoints. Registered lineage grades, strict success, exact-reference scores and review judgments remain unchanged.",
        "test_mars": dict(Counter("consistent_aggregate_incomplete_endpoints" if row["aggregate_consistent"] and not row["endpoint_validation_complete"] else
            "consistent_aggregate_complete_endpoints" if row["aggregate_consistent"] else "not_applicable" if not row["applicable"] else "audit_checks_failed"
            for row in rows if row["mode"] == "mars" and row["split"] == "test")), "observations": rows}


def generate(config, *, output_dir=None):
    from mars.app.tools import study
    data = load_plot_data(config)
    code = {name: sha256(Path(name)) for name in ("mars/app/tools/publication.py", "mars/app/tools/plot_layout.py")}
    identity = {"inputs": data["inputs"], "presentation_fingerprint": stable_hash(code), "style": STYLE}
    final = Path(output_dir) if output_dir is not None else Path(config.output_root)/"Figures"
    manifest_path = final/"manifest.json"
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        if any(manifest.get(key) != value for key, value in identity.items()):
            raise RuntimeError("publication inputs or presentation changed; preserve the derivative set before rendering")
        if {path.name for path in final.iterdir()} != {*manifest["files"], "manifest.json"} or any(
                sha256(final/name) != digest for name, digest in manifest["files"].items()):
            raise RuntimeError("publication contains changed or unmanaged files")
        return {"valid": True, "figures": len(manifest["captions"]), "directory": str(final), "visual_inspection_required": True}
    if final.exists() and any(final.iterdir()):
        raise RuntimeError("unmanaged publication output exists")
    final.parent.mkdir(parents=True, exist_ok=True)
    destination = Path(tempfile.mkdtemp(prefix=".plotting-", dir=final.parent))
    outputs, values, captions, audits = {}, {}, {}, {}
    with plt.rc_context(STYLE):
        for name, (builder, caption) in BUILDERS.items():
            figure, payload = builder(data)
            try:
                if name == "quality_efficiency":
                    quality = payload["quality_all_conditions"]
                    columns = ("decision_correct", "required_claim_support", "strict_success")
                    if all(all(_close(row[key], quality[0][key]) for key in columns) for row in quality):
                        caption += " MARS, direct and eager have identical component scores in this study."
                issues = fit_layout(figure)
                # A second audit after export catches backend-triggered layout changes.
                for suffix in ("pdf", "png"):
                    figure.savefig(destination/(name+"."+suffix), dpi=150, facecolor="white")
                    issues += layout_issues(figure)
                audits[name] = {"panels": len(figure.axes), "issues": sorted(set(issues)), "canvas_inches": figure.get_size_inches().tolist(),
                    "panel_widths_inches": [float(axis.get_position().width*figure.get_size_inches()[0]) for axis in figure.axes]}
                if issues:
                    raise RuntimeError("figure layout failed; inspect "+str(destination)+": "+"; ".join(sorted(set(issues))))
                for suffix in ("pdf", "png"):
                    outputs[name+"."+suffix] = sha256(destination/(name+"."+suffix))
                values[name], captions[name] = payload, caption
            finally:
                plt.close(figure)
    atomic_json(destination/"figure_data.json", study._clean(values))
    atomic_json(destination/"flow_support_audit.json", study._clean(flow_audit(data)))
    atomic_json(destination/"layout_audit.json", audits)
    (destination/"captions.md").write_text("\n\n".join(f"**{name}.** {caption}" for name, caption in captions.items())+"\n", encoding="utf-8")
    for name in ("figure_data.json", "flow_support_audit.json", "layout_audit.json", "captions.md"):
        outputs[name] = sha256(destination/name)
    atomic_json(destination/"manifest.json", {**identity, "files": outputs, "captions": captions,
        "main_figures": [name for name in BUILDERS if not name.endswith("_supplement")],
        "supplementary_figures": [name for name in BUILDERS if name.endswith("_supplement")],
        "registered_scores_unchanged": True})
    if final.exists():
        final.rmdir()  # Checked empty above; no result files are removed.
    os.replace(destination, final)
    return {"valid": True, "main_figures": sum(not name.endswith("_supplement") for name in BUILDERS),
            "supplementary_figures": sum(name.endswith("_supplement") for name in BUILDERS),
            "directory": str(final), "visual_inspection_required": True, "registered_scores_unchanged": True}
