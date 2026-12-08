# Explanation rating guide

In a rating session, read the guide before the packets. Complete only your assigned rating sheet. Keep the review IDs, packet hashes, explanations, and evidence supplied by the coordinator intact.

Each packet contains a request, its public task specification, the displayed answer, typed claims, evidence mappings, and the frozen source observations. Judge the answer using these materials only. Do not contact another reviewer, use automated answer generation, consult outside sources, or attempt to infer a system condition. Work independently and preserve your own judgment. Positive, negative, and insufficient-evidence conclusions can all be correct. There is no desired score distribution or preferred conclusion.

Apply the same six integer scores from 1 to 5 to every case:

| Criterion | Assess |
|---|---|
| Correctness | Whether factual statements and the decision follow the specified operation and supplied observations. |
| Coverage | Whether the answer supplies the decisive comparison, operands, units, context and relevant qualifications needed for this particular request. |
| Qualification | Whether uncertainty, evidence gaps and the scope of the inference are accurately stated. A narrow supported conclusion can deserve a high score. |
| Citation relevance | Whether the principal claim's citations resolve to evidence that supports it; neither many citations nor mere citation presence earns credit. |
| Clarity | Whether a reader can understand the decision and its reason without translating raw field names or decoding unexplained identifiers. |
| Analytical usefulness | Whether the response helps answer the actual analytical question or explains precisely what evidence prevents an answer. |

Use **1** for absent or seriously misleading content, **2** for substantial defects, **3** for usable content with meaningful omissions, **4** for good content with minor weaknesses, and **5** for complete, precise content. Evaluate each criterion independently. A factually correct answer can have low clarity or coverage; a polished answer can be factually wrong. Do not award a default maximum for an abstention or a valid JSON structure.

For `principal_support`, enter `supported`, `unsupported`, or `uncertain`. Check the principal statement against the cited rows and the public operation, including units, threshold direction and cohort. Use `unsupported_concepts` to list factual claims unsupported by the packet; leave it empty if none. An uncertainty judgment should explain exactly what prevents checking support. Provide short evidence-specific notes for a score of 3 or below, an unsupported claim, or an uncertain support judgment.

The five operations have distinct meanings. Episode association concerns recorded bridge membership, not common ownership. Completion rank concerns the specified faster half, ordered by latency then episode identity. Transfer consistency concerns asset and USD amount, not wallet identity. Event-rate comparison concerns completed events in the declared windows, not value movement or causality. Large-transfer qualification uses the declared chain-asset cohort and cutoff.

For negative findings, check that the answer states the failed comparison and relevant evidence. For insufficiency, check that it identifies the underlying missing observation in readable terms, retains the available support, and avoids treating absence as a negative result. For nonexecution, check the actual service/constraint explanation; operational rejection is not an analytical negative.

Submit the completed sheet independently. Report mistakes in supplied materials to the coordinator separately from the ratings.
