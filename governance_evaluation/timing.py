"""Fresh-process timing, separate profiling, and declared workload reweighting."""
import cProfile
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import nullcontext
import json
import os
from pathlib import Path
import pstats
import resource
import statistics
import subprocess
import sys
import time
import tracemalloc
from unittest.mock import patch

from mars.app.graph import builder
from mars.app.schemas.service_composition import stable_hash
from mars.app.tools.inputs import load_inputs
from mars.app.tools.integrity import atomic_json, sha256
from mars.app.tools.study import load_config as load_study
from governance_evaluation.study import root, verify, verify_release


def decision_hash(result):
    return stable_hash([result["decision_label"], result["abstained"], result["claims"], result["answer"]])


def timing_batch(config, method, workers, repetition):
    protocol = verify(config)
    _, primary, _ = load_inputs(load_study(config["study_config"]))
    cases = [case for case in primary if case.suite == "analytical" and case.split == "test"]
    cases.sort(key=lambda case: stable_hash([config["random_seed"], repetition, case.case_id]))
    if set(case.case_id for case in cases) != set(protocol["timing_cases"]):
        raise RuntimeError("timing cohort changed")
    rss_loaded = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    def timed(case):
        start = time.perf_counter()
        result = builder.run_analytical(case.packet, method=method)
        elapsed = (time.perf_counter()-start)*1000
        return {"case_id": case.case_id, "group_id": protocol["timing_groups"][case.case_id], "family": case.family,
                "elapsed_ms": elapsed, "decision_hash": decision_hash(result), "roles": result["executed_roles"],
                "gaps": bool(result["route_plan"]["gaps"]),
                "single_chain": len(result["route_plan"]["chains"]) == 1}
    cpu, started = time.process_time(), time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="governance-workload") as pool:
        rows = list(pool.map(timed, cases))
    elapsed, process_cpu = time.perf_counter()-started, time.process_time()-cpu
    result = {"protocol_hash": protocol["protocol_hash"], "method": method, "workers": workers,
              "repetition": repetition, "observations": rows, "batch_seconds": elapsed,
              "throughput_requests_per_second": len(rows)/elapsed, "process_cpu_seconds": process_cpu,
              "fresh_process_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
              "loaded_process_peak_rss_kib": rss_loaded,
              "memory_scope": "fresh method/repetition/worker process lifetime peak, including the common input loader; not incremental per-request RAM",
              "pid": os.getpid(), "results_cached": False, "first_executions_retained": True}
    result["batch_hash"] = stable_hash(result)
    target = root(config)/"timing"/f"{method}_{workers}_{repetition}.json"
    if target.exists():
        raise RuntimeError("timing worker refuses overwrite")
    atomic_json(target, result)
    return {"valid": True, "batch": str(target), "observations": len(rows)}


def validate_batch(path, protocol):
    value = json.loads(path.read_text())
    digest = value.pop("batch_hash")
    if stable_hash(value) != digest or value["protocol_hash"] != protocol["protocol_hash"]:
        raise RuntimeError("timing identity or content changed")
    if len(value["observations"]) != 150 or {row["case_id"] for row in value["observations"]} != set(protocol["timing_cases"]):
        raise RuntimeError("timing schedule incomplete")
    return {**value, "batch_hash": digest}


def measure(config, config_path):
    protocol = verify(config)
    capacity = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    workers = [count for count in config["workers"] if count <= capacity]
    target = root(config)/"timing"
    target.mkdir(parents=True, exist_ok=True)
    batches = []
    for count in workers:
        for repetition in range(1, config["repetitions"]+1):
            order = sorted(config["timing_methods"], key=lambda mode: stable_hash([config["random_seed"], count, repetition, mode]))
            for method in order:
                path = target/f"{method}_{count}_{repetition}.json"
                if not path.exists():
                    process = subprocess.run([sys.executable, "-m", "governance_evaluation", "--config", config_path,
                        "--phase", "_timing-batch", "--method", method, "--workers", str(count),
                        "--repetition", str(repetition)], capture_output=True, text=True, timeout=900)
                    (target/f"{method}_{count}_{repetition}.log").write_text(process.stdout+process.stderr)
                    if process.returncode:
                        raise RuntimeError("timing worker failed; inspect "+str(path.with_suffix(".log")))
                batches.append(validate_batch(path, protocol))
    # Decisions must match across methods/repetitions/workers; timing cannot
    # silently become a different computation or a result-cache lookup.
    seen = {}
    for batch in batches:
        for row in batch["observations"]:
            previous = seen.setdefault(row["case_id"], row["decision_hash"])
            if previous != row["decision_hash"]:
                raise RuntimeError("timing computation changed analytical output")
    summaries = []
    for count in workers:
        for method in config["timing_methods"]:
            subset = [batch for batch in batches if batch["workers"] == count and batch["method"] == method]
            values = sorted(row["elapsed_ms"] for batch in subset for row in batch["observations"])
            summaries.append({"method": method, "workers": count, "measurements": len(values),
                "median_ms": statistics.median(values), "p95_ms": values[int(.95*(len(values)-1))],
                "mean_throughput": statistics.mean(batch["throughput_requests_per_second"] for batch in subset),
                "mean_process_cpu_seconds": statistics.mean(batch["process_cpu_seconds"] for batch in subset),
                "mean_fresh_process_peak_rss_kib": statistics.mean(batch["fresh_process_peak_rss_kib"] for batch in subset)})
    report = {"valid": True, "protocol_hash": protocol["protocol_hash"], "worker_counts": workers,
        "supported_cpu_capacity": capacity, "timing_observations": 150*3*3*len(workers),
        "independent_quality_sample_size_unchanged": True, "summaries": summaries,
        "files": {path.name: sha256(path) for path in target.glob("*.json") if path.name != "manifest.json"},
        "scope": "offline requests, fresh process per batch; no production-ingestion or streaming claim",
        "completed_release": verify_release(config)}
    atomic_json(target/"manifest.json", report)
    return report


class SerialExecutor:
    def __init__(self, **kwargs):
        pass
    def __enter__(self):
        return self
    def __exit__(self, *args):
        return False
    def submit(self, function, *args):
        future = Future()
        try:
            future.set_result(function(*args))
        except Exception as exc:
            future.set_exception(exc)
        return future


def profile(config):
    protocol = verify(config)
    _, primary, _ = load_inputs(load_study(config["study_config"]))
    lookup = {case.case_id: case for case in primary if case.suite == "analytical"}
    cases = [lookup[row["case_id"]] for row in protocol["parents"]["dev"]]
    reports = []
    for method in config["timing_methods"]:
        hashes = {}
        for chain_mode in ("threaded", "serial"):
            with patch.object(builder, "ThreadPoolExecutor", SerialExecutor) if chain_mode == "serial" else nullcontext():
                profiler = cProfile.Profile()
                started, cpu = time.perf_counter(), time.process_time()
                profiler.enable()
                results = [builder.run_analytical(case.packet, method=method) for case in cases]
                profiler.disable()
                elapsed, process_cpu = time.perf_counter()-started, time.process_time()-cpu
                for case, result in zip(cases, results):
                    digest = decision_hash(result)
                    if hashes.setdefault(case.case_id, digest) != digest:
                        raise RuntimeError("serial chain sensitivity changed outputs")
                stats = pstats.Stats(profiler)
                top = [{"function": f"{Path(file).name}:{line}:{name}", "calls": nc,
                        "self_seconds": tt, "cumulative_seconds": ct}
                       for (file, line, name), (cc, nc, tt, ct, callers) in stats.stats.items()]
                top.sort(key=lambda row: row["cumulative_seconds"], reverse=True)
                # Allocations are measured in a separate untimed pass.
                tracemalloc.start()
                for case in cases:
                    builder.run_analytical(case.packet, method=method)
                _, peak = tracemalloc.get_traced_memory()
                tracemalloc.stop()
                reports.append({"method": method, "analyst_execution": chain_mode, "cases": len(cases),
                    "profiled_wall_seconds": elapsed, "profiled_process_cpu_seconds": process_cpu,
                    "separate_python_allocation_peak_bytes": peak, "top_caller_thread_functions": top[:30],
                    "scope": "development sensitivity, not a primary speed comparison; threaded cProfile does not attribute worker-thread internals"})
    report = {"valid": True, "protocol_hash": protocol["protocol_hash"], "reports": reports,
              "interpretation": "Removing inner threads changes scheduling and overhead jointly; these profiles do not identify a GIL mechanism."}
    atomic_json(root(config)/"profile.json", report)
    return report


def workload_mix(config):
    protocol = verify(config)
    directory = root(config)/"timing"
    # Reuse the measured route metadata; no new quality execution or synthetic
    # independent observations. Single-chain share is conditional on no gap.
    mars = [validate_batch(directory/f"mars_1_{rep}.json", protocol) for rep in (1, 2, 3)]
    rows = mars[0]["observations"]
    strata = {name: [row for row in rows if ("gap" if row["gaps"] else "single" if row["single_chain"] else "dual") == name]
              for name in ("gap", "single", "dual")}
    means = {name: statistics.mean(row["roles"] for row in items) for name, items in strata.items()}
    scenarios = []
    for gap_rate in config["gap_rate_grid"]:
        for single_share in config["single_chain_share_grid"]:
            roles = gap_rate*means["gap"]+(1-gap_rate)*(single_share*means["single"]+(1-single_share)*means["dual"])
            scenarios.append({"request_gap_rate": gap_rate, "single_chain_share_given_no_gap": single_share,
                              "expected_roles": roles, "roles_avoided_fraction_vs_eager": (6-roles)/6})
    observed = {name: len(items) for name, items in strata.items()}
    avoided_by_gap = sum(6-row["roles"] for row in strata["gap"])
    avoided_by_single = sum(6-row["roles"] for row in strata["single"])
    report = {"valid": True, "protocol_hash": protocol["protocol_hash"], "observed_cases": observed,
              "mean_roles_by_stratum": means, "executions_avoided_gap": avoided_by_gap,
              "executions_avoided_single": avoided_by_single,
              "gap_share_of_avoided_executions": avoided_by_gap/(avoided_by_gap+avoided_by_single),
              "scenarios": scenarios, "scope": "reweighting observed request strata; neither measured deployment prevalence nor a new timing experiment"}
    atomic_json(root(config)/"workload_mix.json", report)
    return report
