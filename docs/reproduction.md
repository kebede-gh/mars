# Setup and execution

Run the commands from the repository root. The measured study used Python 3.10.20 on Linux. The package pins the research dependencies in `requirements-linux-py310.lock`; install them in a virtual environment as shown in the [README](../README.md).

## Verify the environment and files

```bash
python scripts/verify_environment.py --strict --lock requirements-linux-py310.lock
python -m pip check
python -m pytest -q
python scripts/reproduce_results.py --verify-only
```

## Reproduce the quality evaluation

```bash
python scripts/replay_benchmark.py --plan-only
python scripts/replay_benchmark.py --compare-recorded --output outputs/replay.csv
python scripts/reproduce_results.py
```

The plan contains 2,870 observations over a fixed schedule. Select one suite with `--suite analytical` or `--suite composition`, or use `--split test` for the test partition. The full command writes fresh per-observation metrics to a new CSV and checks 15 non-timing metric distributions against the recorded results. Output timing measures the local rerun. The recorded timing and statistical results are under `results/`.

The replay runner sends the public request and evidence packet to MARS. The scoring reference remains outside the request boundary. The explicitly labeled gold-plan control reads the frozen service choices to select its upper-bound plan. The public API has no oracle endpoint.

## Try an API request

In one terminal:

```bash
python -m uvicorn mars.app.api:app --host 127.0.0.1 --port 8000
```

In a second terminal:

```bash
curl --fail http://127.0.0.1:8000/health
curl --fail -H 'Content-Type: application/json' --data-binary @examples/analytical_request.json http://127.0.0.1:8000/query
```

The example is a synthetic event-rate comparison. It exercises the same packet-scoped route as the analytical benchmark. Interactive RPC settings are optional and blank by default.

## Inspect the recorded measurements

The results script calculates strict-success counts, citation F1, required support, role executions avoided, clean verification overhead, and delivery-fault audit counts. It also reports the recorded localization counts and recovery reads for the separate 300-fault handoff audit. The companion JSON summaries include source-group intervals, verification variants, recovery comparisons, and human-review ratings aggregated over the sample.

The repository includes the research execution, profiling, and diagnostic implementations. Archive-bound coordinator commands use source and artifact checksums from the controlled collection. The public commands above replay the scored benchmark and recalculate recorded outcomes using the packaged inputs.
