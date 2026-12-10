# Data and provenance

The public benchmark contains the frozen request, task specification, evidence delivered to the computation, and adjudicated scoring reference for each case. The analytical set contains 100 development, 50 validation, and 150 test cases. The composition set contains 60 development, 30 validation, and 90 test cases. The 160 degradation packets are stored separately from the primary sets.

Each row stores the `packet` sent to the runtime and a separate `expected` scoring reference. Its remaining fields identify its suite, family, split, and grouping. Runtime packet identifiers and evidence references stay intact for plan and citation verification. Leakage keys retain their equality relationships through hashing. Publication metrics use study-local case and group identifiers.

The Ethereum and Solana observations were collected through Alchemy. Bridge observations draw on Allbridge and Wormhole records. The packet release supplies the observations used by the operators and the reference labels used for scoring. It excludes the original provider exports, full canonical corpus, individual annotator and rater records, and private acquisition settings. The rights notice distinguishes the original MARS material from third-party content. See the [Alchemy Legal Center](https://legal.alchemy.com/).

[`benchmarks/manifest.json`](../benchmarks/manifest.json) binds the four replay files, their case counts, and the source SHA-256 digests from the frozen benchmark. The runtime packet hashes bind the evidence maps inside each archive. The replay files support reexecution and scoring of the fixed cases. Reconstructing the upstream acquisition or rerunning individual human review requires access to those source materials.

## Recorded results

- `study_metrics.csv.gz` contains the 2,870 scored observations. `study.json` contains summaries, paired effects, and role effects. `sensitivity.csv` covers the 54 fixed utility and support settings.
- `verifier_cost.json` and `verifier_measurements.json` record paired verification costs and dispositions. The timing rows contain method order, request times, and verifier times.
- `reader_audit.json` and `reader_audit_measurements.json` cover reader-level localization, delivered-row inventory, replay counts, and timing.
- `runtime_measurements.csv.gz` and `runtime_batches.csv` provide 2,700 shared-process and 4,050 fresh-process request timings, with 45 batch summaries for throughput, CPU, and memory. Timing rows use a common pseudonym for each request across methods and repetitions.
- `service_boundaries.json`, `recovery.json`, and `citation_audit.json` record the service, recovery, and citation checks.
- `explanation_review.json` provides aggregate scores, agreement, sample composition, and the source-group interval for the fixed 60-case review.

## Exact replay and upstream lookup

Use [the offline replay guide](reproduction.md) for the fixed evaluation. The packet archive preserves the delivered inputs and reference outcomes byte for byte. To locate available upstream observations separately, export the already-public transaction selectors:

    python scripts/export_selectors.py --output transaction_selectors.csv

The command uses the public primary packets and performs no network requests. It exports Ethereum transaction hashes and case-sensitive Solana signatures, with the protocol and provider record key where available. The key names a row in the source snapshot. It is not an authenticated bridge message identifier. An empty protocol means the public record does not establish the protocol for that selector.

Ethereum hashes can be queried with the transaction and receipt RPC methods. Solana signatures can be queried with the transaction RPC method. For bridge inspection, search by source transaction in [Wormholescan](https://wormholescan.io/) or use the transaction and transfer lookup links in [Allbridge](https://allbridge.io/ai/index.html). These are current lookup hints. The exact historical query code, bridge snapshot download URLs, and provider enrichment settings are unavailable, so newly retrieved observations do not reproduce the upstream corpus or replace the frozen inputs.
