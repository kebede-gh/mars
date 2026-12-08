"""Separate repeated offline timing; quality observations are never replicated."""
import json
import os
import resource
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from mars.app.schemas.service_composition import stable_hash
from mars.app.tools.integrity import atomic_json, sha256
from mars.app.tools.inputs import load_inputs
from mars.app.graph.builder import run_analytical


def measure(config):
    from mars.app.tools import study
    study.verify_freeze(config)
    study.require_check(config, "full")
    _, primary, _ = load_inputs(config)
    cases = [case for case in primary if case.suite == "analytical" and case.split == "test"]
    capacity = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    workers = [count for count in (1, 2, 4) if count <= capacity]
    directory = Path(config.output_root)/"performance"
    directory.mkdir(parents=True, exist_ok=True)
    batches = []
    for count in workers:
        for repetition in (1, 2, 3):
            methods = sorted(("mars", "direct"), key=lambda mode: stable_hash([config.random_seed, count, repetition, mode]))
            for mode in methods:
                target = directory/f"batch_{count}_{repetition}_{mode}.json"
                if target.exists():
                    record = json.loads(target.read_text(encoding="utf-8"))
                    digest = record.pop("batch_hash")
                    if stable_hash(record) != digest or any(record.get(key) != value for key, value in study._identity(config).items()):
                        raise RuntimeError("timing batch changed")
                    record["batch_hash"] = digest
                    batches.append(record)
                    continue
                ordered = sorted(cases, key=lambda case: stable_hash([config.random_seed, repetition, case.case_id]))
                def timed(case):
                    cpu, start = time.thread_time(), time.perf_counter()
                    result = run_analytical(case.packet, method=mode)
                    return {"case_id": case.case_id, "elapsed_ms": (time.perf_counter()-start)*1000,
                            "caller_thread_cpu_seconds": time.thread_time()-cpu,
                            "decision_hash": stable_hash([result["decision_label"], result["abstained"], result["claims"]])}
                process_start, start = time.process_time(), time.perf_counter()
                with ThreadPoolExecutor(max_workers=count, thread_name_prefix="mars-workload") as pool:
                    rows = list(pool.map(timed, ordered))
                elapsed = time.perf_counter()-start
                record = {**study._identity(config), "workers": count, "repetition": repetition, "mode": mode,
                    "observations": rows, "batch_seconds": elapsed, "throughput_cases_per_second": len(rows)/elapsed,
                    "process_cpu_seconds": time.process_time()-process_start,
                    "process_max_rss_kb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                    "memory_scope": "shared_process_lifetime_peak", "results_cached": False}
                record["batch_hash"] = stable_hash(record)
                atomic_json(target, record)
                batches.append(record)
    report = {"valid": True, **study._identity(config), "supported_cpu_capacity": capacity, "worker_counts": workers,
        "skipped_worker_counts": [count for count in (1, 2, 4) if count not in workers],
        "timing_observations": len(batches)*150, "quality_sample_size_unchanged": True,
        "scope": "offline analytical requests; no production ingestion or streaming claim",
        "batches": [{key: value for key, value in record.items() if key != "observations"} for record in batches],
        "files": {path.name: sha256(path) for path in sorted(directory.glob("batch_*.json"))}}
    atomic_json(directory/"manifest.json", report)
    return report


def verify_performance(config):
    from mars.app.tools import study
    root = Path(config.output_root)/"performance"
    report = json.loads((root/"manifest.json").read_text(encoding="utf-8"))
    if any(report.get(key) != value for key, value in study._identity(config).items()):
        raise RuntimeError("timing belongs to another execution")
    if any(sha256(root/name) != digest for name, digest in report["files"].items()):
        raise RuntimeError("timing records changed")
    if report["timing_observations"] != 900*len(report["worker_counts"]):
        raise RuntimeError("timing schedule incomplete")
    return report
