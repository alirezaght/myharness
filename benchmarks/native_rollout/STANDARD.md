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

## Overlapping verifier setup with the writer

For this trusted STANDARD fixture, launch the writer through the [checkpoint runner](standard_checkpoint.py). The writer command must start from a clean fixture checkout and commit its delivery before exiting. Give each phase a new evidence directory outside that checkout. The operator needs the fixture's dependencies in the local pnpm and uv caches and access to disposable local test containers.

```sh
python3 benchmarks/native_rollout/standard_checkpoint.py \
  --repo "$fixture_checkout" --output "$phase_evidence" -- "$writer_command"
```

The runner prepares a separate checkout and locked JavaScript and Python dependencies while the writer works. Once the writer exits, it pins the delivered revision, verifies its ancestry, validates the installation on that revision, and runs the connector suite and type-check. Both registered providers run their contract and authorization component tests in separate pytest processes. The shadow planner predicts affected providers from both frozen Pact trees and the operator catalogue. Its predictions and any omitted failures are recorded alongside the full registered reference. A failed gate returns a failing checkpoint while allowing the other gates to finish. The receipt records the commit, actual overlap, post-writer time, and individual gate results.

We replayed the two original frozen build commits using Git checkout as the writer command. Both previously passed the connector checkpoint. The expanded checkpoint rejected both. On native, the listing provider contract and two listing authorization cases failed on title expectations. On direct, two listing authorization cases failed because the test helper was missing. The profile contract and component gates passed for both builds in these isolated runs. The separate aggregate profile-suite failure reported above remains part of the original evidence.

The replay measures verification on delivered code. Its very short Git writer cannot measure how much setup overlaps actual model work or establish a new end-to-end speed or token result. This runner covers the original fixture's two provider edges. [Replay timings and gate receipts](standard-checkpoint-replay.json)

## Later frozen writer comparison

A later Codex run used both provider suites in the reference checks, prepared the native verifier
while the writer worked, and charged a failed first native delivery and its repair to the native
arm. Both final build and maintenance deliveries passed all six registered checks. Both arms
passed three sealed build cases and nine maintenance cases and caught both independently
activated regressions.

| Build and maintenance combined | Operator clock | Provider requests | Cached input | Uncached input | Output |
| --- | ---: | ---: | ---: | ---: | ---: |
| Direct | 36m 53s | 117 | 21,600,256 | 639,409 | 67,063 |
| Native | 20m 52s | 96 | 13,666,048 | 334,920 | 39,158 |

The first rejected native delivery failed the connector check in 5.58 seconds of gate execution.
The original laptop slept during the direct build. Direct's raw wall time across phases was
1h 52m 17s. This single trial supports a workload-specific hold and cannot establish sustained
speed parity on both hosts. [Retained measurement and trial limitations](https://github.com/alirezaght/myharness/issues/240)
