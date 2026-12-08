"""Fresh-process timing of scheduling changes to the exact archived driver."""
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
import os
import statistics
from time import perf_counter, process_time
from unittest.mock import patch

from mars.app.graph import builder
from mars.app.schemas.service_composition import stable_hash


POLICIES = ("original", "inline_single", "shared_pool")
TREATMENTS = tuple((method, policy) for method in ("mars", "direct") for policy in POLICIES)
REPETITIONS = 3


class ReaderScheduler:
    """Delay dispatch until the driver has submitted the request's last reader."""

    def __init__(self, pool):
        self.pool = pool
        self.owned_pool = None
        self.jobs = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self.owned_pool is not None:
            self.owned_pool.shutdown(wait=True)
        return False

    def submit(self, function, *args):
        handle = DeferredReader(self, function, args)
        self.jobs.append(handle)
        return handle

    def dispatch(self):
        if len(self.jobs) == 1:
            job = self.jobs[0]
            job.future = Future()
            try:
                job.future.set_result(job.function(*job.args))
            except BaseException as error:
                job.future.set_exception(error)
        else:
            # The standalone inline policy retains the original per-request
            # dual-reader pool. The shared variant uses one pool per batch.
            if self.pool is None:
                self.owned_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="mars-chain")
            pool = self.pool if self.pool is not None else self.owned_pool
            for job in self.jobs:
                job.future = pool.submit(job.function, *job.args)


class DeferredReader:
    def __init__(self, scheduler, function, args):
        self.scheduler, self.function, self.args = scheduler, function, args
        self.future = None

    def result(self):
        if self.future is None:
            self.scheduler.dispatch()
        return self.future.result()


@contextmanager
def scheduling(policy, workers):
    if policy == "original":
        yield
    elif policy == "inline_single":
        with patch.object(builder, "ThreadPoolExecutor", lambda **_: ReaderScheduler(None)):
            yield
    elif policy == "shared_pool":
        with ThreadPoolExecutor(max_workers=workers * 2, thread_name_prefix="followup-chain") as pool:
            with patch.object(builder, "ThreadPoolExecutor", lambda **_: ReaderScheduler(pool)):
                yield
    else:
        raise ValueError("unknown pilot scheduling policy")


def output_digest(result):
    return stable_hash({key: value for key, value in result.items() if key != "elapsed_ms"})


def measure_batch(cases, method, policy, workers):
    def timed(case):
        started = perf_counter()
        result = builder.run_analytical(case.packet, method=method)
        elapsed = (perf_counter() - started) * 1000
        route = result["route_plan"]
        stratum = "gap" if route["gaps"] else "single" if len(route["chains"]) == 1 else "dual"
        return case.case_id, elapsed, stratum, result

    wall, cpu = perf_counter(), process_time()
    with scheduling(policy, workers):
        if workers == 1:
            raw = [timed(case) for case in cases]
        else:
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="followup-requests") as pool:
                raw = list(pool.map(timed, cases))
    wall_seconds, cpu_seconds = perf_counter() - wall, process_time() - cpu
    # Full evidence/receipt parity hashing runs after timing and CPU accounting.
    rows = [{"case_id": key, "ms": ms, "stratum": stratum, "output_hash": output_digest(result)}
            for key, ms, stratum, result in raw]
    return {"rows": rows, "wall_seconds": wall_seconds, "cpu_seconds": cpu_seconds,
            "requests_per_second": len(rows) / wall_seconds}


def supported_workers():
    capacity = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else (os.cpu_count() or 1)
    return [count for count in (1, 4) if count <= capacity]


def summarize(batches):
    hashes = {}
    for batch in batches:
        for row in batch["rows"]:
            key = (batch["method"], row["case_id"])
            if hashes.setdefault(key, row["output_hash"]) != row["output_hash"]:
                raise RuntimeError(f"pilot changed analytical or audit fields for {key}")
    summaries = []
    for method, policy in TREATMENTS:
        for workers in sorted({batch["workers"] for batch in batches}):
            subset = [batch for batch in batches if (batch["method"], batch["policy"], batch["workers"]) == (method, policy, workers)]
            times = sorted(row["ms"] for batch in subset for row in batch["rows"])
            strata = {}
            for stratum in ("gap", "single", "dual"):
                values = [row["ms"] for batch in subset for row in batch["rows"] if row["stratum"] == stratum]
                if values:
                    strata[stratum] = {"measurements": len(values), "median_ms": statistics.median(values)}
            summaries.append({"method": method, "policy": policy, "workers": workers, "measurements": len(times),
                              "median_ms": statistics.median(times), "p95_ms": times[(95*len(times)-1)//100],
                              "mean_requests_per_second": statistics.mean(batch["requests_per_second"] for batch in subset),
                              "mean_batch_cpu_seconds": statistics.mean(batch["cpu_seconds"] for batch in subset),
                              "by_route": strata})
    baseline = {(item["method"], item["workers"]): item for item in summaries if item["policy"] == "original"}
    for row in summaries:
        original = baseline[row["method"], row["workers"]]
        row["median_delta_vs_original_ms"] = row["median_ms"]-original["median_ms"]
        row["p95_delta_vs_original_ms"] = row["p95_ms"]-original["p95_ms"]
    return summaries
