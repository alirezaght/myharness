# Frozen multi-component STANDARD comparison on Codex

Native without Knowledge saved 15.5% of total tokens and 7.3% of metered model requests across the build and its unseen maintenance change. It took 3m 20s longer by wall clock. Both arms passed the original hidden checks and their own tests detected both injected regressions. The trial misses the 2× speed goal and gives no basis to promote this workload.

| Phase | Route | Delivery wall time | Model requests | Cached input | Uncached input | Output | Total tokens |
|---|---|---:|---:|---:|---:|---:|---:|
| Build | Direct | 32m 46s | 107 | 23,102,848 | 357,624 | 61,470 | 23,521,942 |
| Build | Native | 35m 14s | 95 | 18,994,432 | 317,784 | 68,799 | 19,381,015 |
| Maintenance | Direct | 2m 34s | 16 | 980,352 | 85,938 | 4,908 | 1,071,198 |
| Maintenance | Native | 3m 25s | 19 | 1,309,824 | 87,555 | 6,771 | 1,404,150 |
| **Both phases** | **Direct** | **35m 20s** | **123** | **24,083,200** | **443,562** | **66,378** | **24,593,140** |
| **Both phases** | **Native** | **38m 40s** | **114** | **20,304,256** | **405,339** | **75,570** | **20,785,165** |

Totals use unrounded phase times. Native saved 8.6% of uncached input and generated 13.8% more output. The build accounts for all net token savings. Maintenance took 51s longer and used 31.1% more tokens on native. These are usage measurements, not billing estimates.

## Where the time went

The native build has a 122.7s discrepancy between filesystem wall time and the operator's monotonic clock. The cause was not established. The monotonic comparison still favors direct, 35m 20s versus 36m 37s for native. Of the 77.5s monotonic difference, 48.0s went to native's two independent checkpoints, 28.0s to additional writer time and the remainder to setup and freezing. Both checkpoints passed on the first attempt and consumed zero model tokens. The build logs recorded one stream retry for direct and two for native. The native build writer itself took only 1.3s longer than direct by the monotonic clock. Maintenance writer time differed by 26.7s.

A concrete optimization to test is preparing the verifier checkout and locked dependencies while the writer works, then running the same checks against the final frozen commit. Even eliminating the entire measured checkpoint duration would leave native behind on this pair. Maintenance writer behavior also needs attention before promising a speedup.

## Workload and measurement

One paired Codex trial used gpt-6.2-sol at medium effort on the original frozen multi-service build. Direct and native had the same task, dependency snapshot and original hidden probes. Each maintenance writer started in a fresh session on its own frozen build and received the same previously withheld request. Order was direct build, native build, native maintenance, direct maintenance. Each phase had one writer session. The table counts provider requests within those sessions and reconciles usage to completed turns. Total tokens count cached input, uncached input and output exactly once.

Native used the packaged interview and edit/test batching instructions, with Knowledge and specialists disabled. Its independent checkpoint ran the connector Vitest suite and TypeScript check on a clone of the delivered revision. This workload-specific checkpoint substitutes for the packaged Python inventory event worker. The trial measures this configuration, without establishing automatic TypeScript event-worker selection. Wall time includes native startup and required checkpoints. Initial fixture provisioning, common grading and blinded review are outside delivery time for both arms. One pair gives no estimate of run-to-run variance. No Claude benchmark was run.

## Quality

| Independent check | Direct build | Native build | Direct maintenance | Native maintenance |
|---|---:|---:|---:|---:|
| Original hidden assertions (test cases passed) | 3/3 | 3/3 | 9/9 | 9/9 |
| Delivered connector tests passed | 596 | 593 | 612 | 605 |
| Connector type-check | Pass | Pass | Pass | Pass |
| Delivered tests failing on the deliberately broken candidate | 8 | 8 | 2 | 2 |
| Guest search p95, 40 local requests at concurrency 8 | 18.9 ms | 20.2 ms | 20.3 ms | 19.2 ms |

The build mutant broke discovery of the voluntary sign-in action. The maintenance mutant ignored an explicit request to omit the detail description. In every phase the independent probe also detected the mutation, the unmodified connector suite passed, and grading preserved the sealed tests and tracked tree. The small load probe exercises guest search only and cannot establish capacity under sustained or production load.

Blinded code review found both builds reused first-party entitlements and checked consent on reads. Native had a dedicated service-identity allowlist, a principal-denial test and a requested-versus-returned listing ID check. Direct's reused allowlist is scoped to the connector in both frozen environment configurations. Direct explicitly continued hosted sign-in for an existing identity without a local account. Native always requested hosted sign-up after the legal form. Live hosted identity behavior was unverified.

Both maintenance implementations made the same change to the shared projection. Direct's dedicated tests exercised multiple visible results, stable upstream requests, preservation of unrelated text and five invalid types. Native covered both protocol versions and three invalid types, using one visible result and a more permissive upstream stub. Neither maintenance suite directly exercised signed-in rendering. The blinded review found equivalent production clarity and stronger authored maintenance coverage from direct.

### Cross-service checks that changed the verdict

Both connector checkpoints were green. Running the changed service tests against local disposable services uncovered failures in **both** deliveries. The maintenance patches changed no service source, tests, or dependency locks.

| Frozen build check | Direct | Native |
|---|---|---|
| Listing component cases for stored buyer group and owner access | Both failed before exercising the API. The DSL object lacked the helper used by the tests. | Both reached the response and failed title assertions. The fixture generated a title different from the literal expectation. |
| Listing provider contract in isolation | 2 passed | 1 passed, 1 failed. The title mismatch also reproduced on a second isolated run. The unchanged baseline passed both. |
| Profile provider contract in isolation | 3 passed | 3 passed. The baseline also passed all 3. |
| Changed profile tests together | 21 passed, 1 provider verification failed. The failure recurred on the maintenance checkout but cleared in isolation. | 29 passed. The selected files differ by implementation. |
| Full web unit suite and web type-check on the build | 12,992 passed, types passed | 12,993 passed, types passed |

The first attempt to collect listing component and contract tests together hit the existing duplicate pytest plugin registration. Separate runs above use the same frozen commits and preserve that failure in the measurements. The title failures do not demonstrate unauthorized listing access. They do mean the native build failed to deliver a passing provider contract, and direct failed to exercise its intended authorization cases. Rollout should retain verification of touched provider contracts and their authorization cases, run in parallel with other work where possible. A faster connector-only checkpoint cannot establish multi-service quality.

[Per-phase measurements, frozen revision pins and independent grading](standard-batched-results.json)
