# Evidence checks and audit scope

The caller supplies the request and evidence scope. The registry operator supplies the cards and documentation references used at admission. Providers supply source observations, and the scoped adapters deliver them to roles. The MARS operator controls the runtime and capture. An auditor obtains the recorded request, committed manifest, and linked receipts, plus an independently retained export commitment.

| Condition | Check and observed scope |
| --- | --- |
| Malformed, unavailable, incompatible, or inadmissible plan | Typed admission checks bindings, acyclicity, service availability, documentation membership, declared QoS, and scope. The unavailable, documentation, and QoS probes were rejected. |
| Stale or substituted delivery and bad provenance | The Verifier checks scoped citations, operand bindings, and the public predicate. Full checks blocked all tested unsupported claims in the paired cost replay. The service-boundary tests exposed residual stale-delivery and altered-report gaps. |
| Changed version metadata or compatible wrong operation | Both passed typed admission in the tested probes. The probes established admission only. They did not execute the alternate operation or establish that its semantics were correct. |
| Plausible false provider record | The contracts check the supplied identity, values, and lineage. Authenticity and source truth depend on the provider and adapter. |
| Edited, dropped, inserted, reordered, truncated, or rehashed exported receipts | All six controlled alterations fail verification against the retained digest. A full rewrite matches its own replacement head. The check therefore depends on the auditor retaining the original commitment and trusting capture and runtime behavior. |

The auditor recomputes packet digests and the committed plan fingerprint, checks that a consumed message fingerprint matches its recorded producer and receipt binding, and compares the rebuilt ordered receipt-chain head and entry count to the separately retained commitment. These checks concern the recorded execution. The operator remains responsible for complete capture and faithful execution.

## Recorded audit comparisons

[The aggregate results](../results/audit_comparisons.json) include the matched handoff comparison and timings, packet-level discretionary decisions, membership confirmation, the bounded composition grid, and the non-author explanation rerating. The 300 injected handoff faults span 70 requests in 15 source groups. MARS and linked direct execution each identify the first affected handoff and the evidence it consumed before replay in all 300 fault trials. Each correctly recognizes all 170 clean or equivalent controls and makes 111 recovery reads on the fault trials. Plain direct and direct execution with compact reader logs localize zero faults on the same endpoint.

All four audit configurations share the analytical checks. MARS validates service types and bindings before it commits a typed plan. Linked direct execution records inputs and outputs at each handoff and uses the fixed direct route without typed-plan validation. Timing panels use the workload and policy indicated in each caption.

The public [replay guide](reproduction.md) covers the fixed analytical and composition schedules. The audit JSON records aggregate outcomes; reviewers can recompute the values plotted in the paper from the [figure data](../figures/plotted_values.json).
