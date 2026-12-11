# Evaluation protocols

## Analytical and composition evaluation

The analytical comparison uses MARS, verified direct execution, and an eager six-role workflow. All three use the same scoped evidence, analytical predicates, and verification rules. The eager control executes the admissible roles before verification. Two time-and-amount methods serve as endpoint-only references on the association task.

The composition comparison runs MARS and BM25 discovery with the same typed compiler and validator. Gold-plan replay supplies an upper bound from the adjudicated service choices. The compiler's 200,000-node limit yields an unresolved result if search exhausts its budget.

| Workload | Observations |
| --- | ---: |
| Analytical primary, three main conditions | 900 |
| Association endpoint references | 120 |
| Matched analytical role ablations | 750 |
| Analytical degradation | 300 |
| Composition primary | 540 |
| Composition degradation | 120 |
| Verifier candidate-fault diagnostics | 140 |
| **Total** | **2,870** |

## Scoring and uncertainty

Strict success requires the correct analytical outcome, required evidence support, a valid nonempty explanation, and no prohibited accepted claim. Correct abstention must support the insufficiency finding. Composition additionally requires the reference-compatible plan or the correct operational abstention. Exact citation precision, recall, and F1 are reported separately from support over allowed evidence groups. Analyst Utility is a secondary composite, with six weight settings and nine graded-support mappings.

Quality is aggregated at the case level. Paired intervals use 10,000 bootstrap draws of connected source groups. Sign-flip tests also operate over source groups, with Holm correction within the declared comparison families. Degradation and injected faults remain diagnostic workloads. See [`configs/analysis.json`](../configs/analysis.json) for the fixed settings.

## Verification, recovery, and delivery audit

The conformance workload fixes one positive and one negative analytical case per family. Six candidate faults change a decision, a numeric operand, operand availability, citation scope, a provenance binding, or claim consistency. Full verification and read-only unchecked pass-through evaluate all faulted inputs and the ten clean controls. Unchecked pass-through is a diagnostic condition.

The separate cost trial compares full verification against schema-only checking on the same candidates. Both paths build the typed release records. Full verification also checks the candidate, support, and provenance. The paired clean-request overhead is calculated within paired repetitions. Clean requests, valid alternatives, structured rejections, and defensive exceptions retain separate categories.

Recovery compares whole-request retry against reuse of validated reader responses. The delivery audit compares native receipts, verified direct execution, and verified direct execution with compact reader logging. Its 40 targeted delivery-fault trials cover stale, extra-scope, partial, and report-binding faults. The joint endpoint requires identifying the affected reader and the records delivered to the Verifier. Replay counts are reported separately from initial audit success.

The separate handoff audit compares MARS with three direct configurations that retain the released answer, compact reader logs, or linked inputs and outputs. It tests 300 injected faults and 170 clean or equivalent controls across 70 requests in 15 source groups. A fault is localized only when the first affected handoff and its consumed evidence are identified before replay. The [audit results](audit.md) distinguish this endpoint from plan validation and recovery work.

## Human explanation ratings

Two coauthor raters independently scored each of 60 fixed, blinded explanations on six criteria. The case-level mean is normalized by `(score - 1) / 4`. The reported agreement metric is normalized mean absolute error. The interval resamples connected source groups conditional on these two raters. The [rating guide](explanation_review.md) specifies the judgments and rating scale. The release contains aggregate review results.

## Timing

Timing repeats the same 150 analytical test requests three times at each of one, two, and four workers. The shared-process run compares MARS and direct execution. The fresh-process run also includes the eager workflow. The timer starts after input loading for request latency and includes pool setup and scheduling for batch throughput. Both exclude scoring and export. CPU and peak process memory are recorded by batch. These measurements concern offline analytical requests.
