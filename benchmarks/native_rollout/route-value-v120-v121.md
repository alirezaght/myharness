# Route cost and delivered value on v0.1.120 and v0.1.121

One Codex inventory pair and two Claude standard-library fixtures assess different uses of the plugin. Each comparison uses its own matched direct control. Small and standard share the same one-pass aggregate task and direct baseline. Complex has a separate replicated-state convergence task. The source fixtures and independent checks were held outside the writer prompts except for the stated requirements. Claude received the requested route through the installed plugin command. These are route requests at the user entry point; a stopped run before classification never exercised the downstream implementer or reviewer.

| Route | Product / platform | Direct raw | Plugin raw | Usage ratio | Delivered result |
|---|---|---:|---:|---:|---|
| LIGHT v0.1.120 | Inventory / Codex | 206,329 | 347,424 | 1.68× | BLOCKED |
| LIGHT v0.1.121 | Inventory / Codex | 206,329 | 429,366 | 2.08× | BLOCKED |
| SMALL v0.1.120 | Daily totals / Claude | 52,327 | 184,870 | 3.53× | Stopped at observed budget, no product changes |
| STANDARD v0.1.120 | Daily totals / Claude | 52,327 | 129,345 | 2.47× | Stopped at observed budget, no product changes |
| COMPLEX v0.1.120 | Replicated state / Claude | 93,545 | 243,146 | 2.60× | Stopped at observed budget, no product changes |

## Inventory

The known direct baseline used 206,329 raw tokens and 91.96 seconds. The v0.1.120 candidate passed 92 delivered tests and all 75 external checks. Its tests caught both incorrect write targets, but the workflow ended blocked. The writer used an unrecognized Python command form. The v0.1.121 patch recognizes Python’s bytecode suppression flag on direct pytest invocations. It leaves arbitrary inline programs unclassified.

The v0.1.121 run took 200.12 seconds (2.18× direct). The final delivered suite reported 87 passed in 0.16s. Independent inventory and transfer checks reported 45 passed in 0.09s and 30 passed in 0.12s. Under a fixed source write its suite reported 1 failed, 86 passed in 0.17s; under a fixed destination write it reported 2 failed, 85 passed in 0.17s. Both mutations were graded independently on direct as well.

The v0.1.121 correction also consolidated the stock-limit predicate and conflict message shared by PATCH and transfer. The corrected writer command exited successfully with the reporting option `-ra`. The plugin failed to recognize that form and supplied no writer receipt for the round, so fresh review remained blocked. The candidate passed the external checks, while direct also caught both mutations. The run did not establish sufficient incremental value for its cost. A durable improvement would have the host run an agreed test invocation and directly record its interpreter, working directory, selection, exit and candidate identity.

## Claude route entry points

Direct completed daily totals in 32.07 seconds, passing all four external groups and 16 delivered tests. Direct completed the replica in 64.77 seconds, passing all six external groups and 22 delivered tests. The plugin tasks stopped after crossing twice the matched direct token usage. Provider responses are indivisible and logged after execution, so the observed totals exceed the ceiling. Time to a stop is not delivery time. Each plugin checkout produced zero delivered tests and failed independent grading.

All Claude arms used claude-opus-5-5. The plugin supervisors spent their early turns reading routing instructions, workflow instructions and task-package schemas. A proposed improvement is to have the plugin prepare the package mechanically and send a bounded task and scope directly to the writer on eligible work. Retain the protected planning path for design questions that require it. Measure the next revision from user invocation to first product edit and to independently verified delivery. Also compare defect detection, operation throughput and the tests’ dependence on implementation details when both arms actually deliver.

The larger historical native STANDARD multi-service benchmark had different startup and verification paths. It provides useful context for workload size, but does not estimate current protected-route performance. One trial per workload cannot support a cross-host speed or quality guarantee. [Historical multi-service STANDARD comparison](STANDARD.md) · [Raw usage, timings, workload specifications and grading](route-value-v120-v121.json)

## 32-thread inventory throughput

Six alternating samples on v0.1.121 gave medians of 11,934 checked transfers/s for LIGHT and 11,885 for direct. These are service throughput measurements. The confidence in a general scalability claim is limited by the single machine and workload.
