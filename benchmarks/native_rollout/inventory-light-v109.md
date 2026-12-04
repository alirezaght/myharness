# Governed LIGHT inventory benchmark

Both stages used the v0.1.109 runtime pin. The direct control performed the same initial inventory API and maintenance transfer tasks. Counts sum provider input and output tokens including cached input. The LIGHT columns include the named role and its native launcher, excluding unmetered operator work. Wall time includes orchestration.

| Stage | Direct | LIGHT | Outcome |
|---|---:|---:|---|
| Initial build | 120.77 s, 409,921 tokens | 579.90 s, 2,717,158 tokens | Approved, 4.80× time and 6.63× tokens |
| Transfer maintenance | 123.27 s, 375,060 tokens | 2,053,994 tokens consumed through review | Pending writer correction, over 5× direct tokens before completion |

| Stage and dispatch | Role tokens | Launcher tokens |
|---|---:|---:|
| Initial D1 engineer | 675,888 | 241,427 |
| Initial D2 independent reviewer | 163,461 | 171,516 |
| Initial D3 engineer correction | 567,424 | 222,720 |
| Initial D4 independent reviewer | 162,479 | 170,055 |
| Initial D5 reviewer format retry | 112,030 | 230,158 |
| Maintenance D1 engineer | 1,040,429 | 312,865 |
| Maintenance D2 operational builder | 123,939 | 194,535 |
| Maintenance D3 independent reviewer | 211,801 | 170,425 |

Both initial products passed all 45 external checks. The independent reviewer found that successful update tests targeted only the first record. After correction the LIGHT tests caught all three seeded behavior changes (wrong target, collateral update and missing selected update). The direct tests caught zero. D4 also exposed a criterion-label formatting failure. v0.1.110 accepted the preserved report in replay. The measured run includes the original retry.

Both maintenance candidates passed 45 external checks and 30 transfer checks. The reviewer found that every successful transfer debited item 1, leaving a wrong-source debit undetected. The operator approved a correction requiring a transfer from item 2 to item 3 and readback of all three balances. After gate rediscovery and a separate builder handoff, the restarted benchmark driver lacked the original writer's authenticated launcher. The runtime stopped at D4. The candidate has no final approval or completed maintenance time. This run measures the cost of the interrupted path and demonstrates a gap in the benchmark driver's handling of operational handoffs.

These measurements cover one pair per stage. The separate active-writer benchmark in this directory measures a different workflow.

## Completed maintenance repeat on v0.1.110

The repeat started at the same approved initial commit with the frozen maintenance specification and plan. The protected host dispatched one engineer (175.74 s), ran verification, and dispatched one independent reviewer (83.37 s). Review approved the candidate on the first attempt. No operator handoff occurred in this sample, so the repeat did not exercise the modified driver's operational-handoff branch.

Total elapsed time was 282.16 s versus 123.27 s direct (2.29×). LIGHT used 1,555,739 raw tokens versus 375,060 direct (4.15×). The engineer and its launcher alone exceeded the entire 2× maintenance allowance. The recorded native usage includes cached reads. Sandbox approval-review usage is unavailable separately.

The approved LIGHT product passed 88 delivered tests and the direct product passed 98. Each passed all 45 external inventory checks and all 30 transfer checks. In an isolated copy of each commit, replacing the transfer debit storage key with the constant 1 left **both delivered suites green**. The first maintenance reviewer had identified this risk. The reviewer on the repeat approved a suite that missed it. The benchmark therefore shows inconsistent detection across runs.

[Initial and interrupted maintenance role measurements](inventory-light-v109-meter.json) · [Approved maintenance role measurements](inventory-light-v110-maintenance-meter.json)

## Multi-record maintenance repeat on v0.1.111

The same approved seed and frozen task were used. All 88 delivered tests and all 75 external checks passed. In separate copies of the approved products, we replaced the source write key with 1 or the destination write key with 2. v0.1.111's delivered suite caught both changes (2 and 3 failing tests respectively). v0.1.110 caught only the destination change. The direct suite missed both. The new tests exercised four successful source/destination pairings and checked persisted state.

LIGHT required 357.79 seconds and 2,127,513 raw tokens, versus 123.27 seconds and 375,060 tokens direct (2.90× time, 5.67× tokens). The first attempt's recorded check could not import Flask. The warm writer corrected the check environment before independent approval. Compared with v0.1.110, the suite gained wrong-source coverage and the run cost increased. [Role, launcher, retry and cache measurements](inventory-light-v111-maintenance-meter.json)

## Plugin-only maintenance on v0.1.113

The standalone AL and Harness installation was absent. The installed Codex plugin registered the named Engineer and independent Architect for their respective launcher processes. Both delivered authenticated child receipts. The protected runtime approved the maintenance product after two dispatches. The v0.1.112 attempt had stopped before creating its Engineer because the native host did not advertise a role selected by profile path alone.

The v0.1.113 product passed 82 delivered checks and all 75 external checks. In isolated copies of the approved commit its own tests caught both a fixed source ID and a fixed destination ID. The direct suite missed both changes. LIGHT consumed 1,299,767 raw tokens and 321.21 seconds versus 375,060 and 123.27 seconds for the frozen direct maintenance control (3.47× tokens and 2.61× elapsed time). This repeat used the same seed, specification and direct control as the preceding repeats. The active-writer benchmark ran concurrently, which can affect wall time. [Native per-role receipts](inventory-light-v113-maintenance-meter.json)

## Prepared-environment maintenance on v0.1.114

Both writers started at inventory commit `71dce4d6698f36f7326dc41dd942bd2e1d79697f` and received the path to the same installed Flask and pytest interpreter. The direct control was generated afresh. Each candidate passed its 88 delivered tests and all 75 external checks. Both delivered suites caught a transfer that always debited item 1 and a transfer that always credited item 2. The earlier direct sample missed both. These repetitions do not establish a consistent test-quality advantage for either route.

| Route | Elapsed seconds | Raw input + output tokens | Time / direct | Tokens / direct |
| --- | ---: | ---: | ---: | ---: |
| Direct | 91.96 | 206,329 | 1.00× | 1.00× |
| LIGHT v0.1.114 | 560.99 | 2,234,732 | 6.10× | 10.83× |

The first independent review requested a correction to positive-ID validation. The original Engineer corrected it and a fresh review approved the result. Updating the marketplace plugin while the correction was running evicted the old host wrapper. Wall time includes that interruption, the operator decision and recovery using the original version's private launcher. Counts include cached inputs, the correction and both native role launchers and children. Separate token receipts for operator judgment and sandbox approval review were unavailable, so the LIGHT figure is a lower bound. This fixture grades inventory behavior and test sensitivity. It supplies no 32-thread throughput or general maintainability score. [Dispatch, launcher, cache and mutation measurements](inventory-light-prepared-meter.json)

## Prepared-environment repeat on v0.1.115

The changed Engineer instructions clarify which checks the host runs at handback. On the same seed and interpreter, the initial Engineer and its launcher consumed 705,238 raw tokens, up from 646,923 in v0.1.114. The instructions did not lower measured writer cost in this sample.

A fresh reviewer found that a valid missing inventory ID could receive 400 instead of 404. The original Engineer corrected it and a second independent review approved the product. It passed 96 delivered tests, 45 external inventory checks and 30 external transfer checks. Its tests caught both incorrect write targets, as did the matched direct control. A larger delivered test count alone does not demonstrate improved maintainability.

The approved LIGHT run consumed **3,429,263 raw tokens in 981.68 seconds**. Relative to the same 206,329-token, 91.96-second direct control, that is **16.62× tokens and 10.68× elapsed time**. The wall time includes the operator handoff and a provider stream timeout during correction. No delay or retry was subtracted. One direct sample is shared between these two version comparisons. The separate active-writer benchmark uses another task and workflow. [Per-dispatch cache and usage totals for both releases](inventory-light-prepared-meter.json)

## Throughput of the matched maintenance products

Six rotating samples per product and thread count each ran 1,024 in-process transfers. Separate clients shared one Flask app. Every response identified the expected source and destination and preserved the combined balance, and the final balances matched the starting quantities.

| Threads | Direct transfers/s | v0.1.114 LIGHT | v0.1.115 LIGHT |
| ---: | ---: | ---: | ---: |
| 1 | 13,103 | 13,148 | 13,202 |
| 8 | 12,936 | 12,942 | 13,001 |
| 32 | 12,768 | 12,788 | 12,957 |

The v0.1.115 median at 32 threads was 1.5% above direct on this machine. All products also returned 404 for the reviewed large positive missing ID. The operator decision interval, already included in wall time, was 41.15 seconds for v0.1.114 and 44.36 seconds for v0.1.115. [Raw timing samples](inventory-light-prepared-scaling.json) · [Workload](inventory_transfer_scaling.py)

## Authenticated warm handoff on v0.1.117

The installed Codex plugin completed the frozen maintenance task in four authenticated dispatches. The reviewer found a valid large missing inventory ID received 400 instead of 404. The original writer corrected the behavior, and a fresh independent reviewer approved the product. It passed 94 delivered tests and all 75 external checks. Both the matched direct and plugin suites detected the two incorrect write targets.

| Dispatch | Role raw tokens | Launcher raw tokens | Role responses | Launcher responses |
| --- | ---: | ---: | ---: | ---: |
| Initial writer | 421,223 | 208,659 | 11 | 7 |
| Independent review | 218,802 | 117,684 | 5 | 4 |
| Resumed writer | 619,280 | 192,327 | 11 | 6 |
| Independent re-review | 984,910 | 299,309 | 19 | 10 |

The correction launcher reused its original verified policy, going directly to the authenticated follow-up. It used 192,327 tokens across six responses, versus 401,951 across eleven in v0.1.115. The entire v0.1.117 route used **3,062,194 raw tokens, 14.84×** the matched direct control. Its two writers and two reviewers alone consumed 2,244,215 tokens. The final reviewer alone used more than four times the entire direct control. A lighter launcher alone cannot achieve the 2× target on this workload.

Recorded wall time was 17,631.67 seconds. macOS power logs recorded repeated maintenance sleeps and provider streams disconnected. This run supports a usage comparison; its elapsed time cannot establish an execution-speed improvement. Separate operator and sandbox-approval token receipts remain unavailable. [Matched per-dispatch usage](inventory-light-prepared-meter.json) · [Native response and action trace for straight-through and correction runs](inventory-light-wake-trace.json)

## Authenticated writer and fresh review on v0.1.118

On the frozen inventory maintenance task, LIGHT used **375,273 raw tokens (1.82× direct)** and **143.07 seconds (1.56× direct)**. The direct baseline used 206,329 raw tokens and took 91.96 seconds. Both arms used the same starting commit and Codex model. Raw usage includes cached input and output and counts each provider response once, including responses on the resumed thread.

| Model invocation | Reason | Raw tokens | Cached input | Seconds |
| --- | --- | ---: | ---: | ---: |
| Writer | Implement the accepted transfer contract | 176,665 | 156,160 | 92.02 |
| Fresh reviewer | Block on missing peer-preservation assertions for conflicts | 65,418 | 42,112 | 15.95 |
| Original writer | Correct the tests on the same thread | 113,352 | 111,360 | 20.81 |
| Fresh reviewer | Approve the corrected candidate and its verification evidence | 19,838 | 10,368 | 7.67 |

The host dispatched each role and ran the pinned verifier. There was no supervisor invocation or interactive approval in this run. Separate infrastructure approval token telemetry is unavailable. Writer timings cover the CLI process. Reviewer timings cover its recorded model task. Wall time runs from creation of the task state directory to the approval output. An earlier setup trial stopped after a second review block because its verifier contract omitted the delivered test suite. Its costs are outside this paired measurement.

Both products passed all 45 original external checks and 30 transfer checks. LIGHT passed 89 delivered tests and direct passed 88. Direct's tests caught both incorrect fixed-key write mutations. LIGHT's tests missed both. At 32 threads, median checked transfers per second over six samples were 11,920 for LIGHT and 11,727 for direct. The samples overlap. This pair establishes the usage and time thresholds on this task, with mixed quality evidence and no broad scalability or security conclusion. [Per-role usage, correctness results and throughput samples](inventory-light-v118.json)

## LIGHT write-target review on v0.1.119

The v0.1.118 suite used the same two IDs for every successful transfer. A fixed source of 1 or destination of 2 was indistinguishable from the selected record. The reviewer now checks each persisted target against a distinguishing input, a readback and unaffected records. The verifier reports observed passing pytest node IDs, including whether the list fits the evidence budget.

All runs started from the same inventory commit and used the same frozen task, operator contract, Docker image and matched direct baseline (206,329 raw tokens, 91.96 seconds). Raw usage includes cached tokens. Repeated writer turns are measured from distinct native responses. Elapsed time spans creation of task state to driver output.

| Trial | Final state | Raw tokens | Direct ratio | Wall seconds | Direct ratio |
|---|---|---:|---:|---:|---:|
| Scenario evidence | BLOCKED | 342,289 | 1.66× | 150.85 | 1.64× |
| All-or-nothing test IDs | BLOCKED | 326,563 | 1.58× | 143.36 | 1.56× |
| Bounded test IDs | APPROVED | 374,771 | 1.82× | 206.35 | 2.24× |
| Writer preview, provider interruption | BLOCKED | 357,427 | 1.73× | 6104.76 | 66.39× |
| Final uninterrupted run | APPROVED | 355,703 | 1.72× | 148.39 | 1.61× |

The interrupted trial includes the interval after the provider reported exhausted workspace credits. Its resumed reviewer confirmed the wrong-write fixes but could not verify the specified host interpreter from the Docker evidence. The trial remains blocked.

| Final run | Raw tokens | Cached input | Seconds |
|---|---:|---:|---:|
| Original writer | 189,531 | 171,264 | 80.93 |
| Independent review | 24,298 | 10,368 | 13.44 |
| Writer correction | 118,753 | 113,920 | 34.87 |
| Fresh re-review | 23,121 | 10,368 | 11.57 |

The corrected LIGHT product had 88 passed delivered tests, direct had 88 passed. Both passed all 45 original external checks and 30 transfer checks. Each of the two wrong-key substitutions was applied independently to archived product code and graded with that product’s delivered suite.

| Mutation | Initial LIGHT suite | Corrected LIGHT suite | Direct suite |
|---|---|---|---|
| Force source write to record 1 | 87 passed | 1 failed, 87 passed | 1 failed, 87 passed |
| Force destination write to record 2 | 1 failed, 86 passed | 2 failed, 86 passed | 2 failed, 86 passed |

At 32 threads, six alternating samples gave medians of 11,201 checked transfers/s for LIGHT and 11,338 for direct. This single paired workload cannot establish a general throughput or security advantage. [Complete run evidence](inventory-light-v119.json)
