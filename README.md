# MARS

**Auditable service orchestration for verified cross-chain analytics.**

MARS uses six deterministic roles to analyze frozen Ethereum and Solana evidence. The Supervisor admits a typed service plan, the chain analysts validate the delivered observations, the Resolver applies the public task predicate, the Verifier checks the candidate and its citations, and the Composer renders the verified outcome. Structured receipts record what each role received and produced.

The benchmarks cover bridge episode association, completion rank, transfer consistency, directional event-rate comparison, and large-transfer qualification. A separate composition suite tests service discovery and admission under typed contracts.

## Quick start

From the repository root, using Python 3.10 and a Linux shell:

```bash
python3.10 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements-linux-py310.lock
python -m pip install --no-deps -e .
python -m pytest -q
python scripts/reproduce_results.py
python scripts/replay_benchmark.py --plan-only
```

The last two commands verify the release, recalculate headline statistics from the recorded results, and check the 2,870-observation replay schedule. Execute that schedule offline with `python scripts/replay_benchmark.py`. No blockchain node, credentials, model, or external evidence service is needed for replay.

## Evaluation materials

| Directory | Contents |
| --- | --- |
| `mars/` | Query API, six-role execution graph, contracts, evidence adapters, and scoring |
| `benchmarks/` | Frozen execution packets and scoring references for the 300 analytical and 180 composition cases, plus 160 degradation cases |
| `results/` | Observation metrics, paired comparisons, diagnostic measurements, and aggregate explanation ratings |
| `figures/` | Publication figures and architecture diagram |
| `docs/` | Setup, replay, evaluation protocols, and evidence provenance |

On the 150 analytical test cases, MARS and verified direct execution each achieve **130/150 strict successes**. MARS avoids **205 of 900 role executions** relative to the eager workflow. The paired verification diagnostic measures a **0.29 ms median clean-request overhead** and finds **zero unsupported claim releases with full verification versus 40 with schema-only checking**.

MARS and linked direct execution each localize all 300 injected handoff faults before replay. Plain verified direct execution and direct execution with compact reader logs each localize zero on the same endpoint. MARS also validates service types and bindings before execution. See the [audit and trust scope](docs/audit.md).

See the [execution guide](docs/reproduction.md), [evaluation protocols](docs/evaluation.md), and [data and provenance notes](docs/data.md). Cite the project using [CITATION.cff](CITATION.cff).

## License

The MARS code is available under the [MIT License](LICENSE). The [release notice](NOTICE.md) covers the original documentation, benchmark material, and figures, as well as third-party data and software.
