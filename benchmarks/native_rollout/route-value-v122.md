# Native route benchmark on v0.1.122

Each route finished below twice its fresh matched direct token usage. The following measurements include the entire writer session and, for LIGHT, the correction and both independent reviews. SMALL and STANDARD share the daily-totals control. COMPLEX uses a replicated-map convergence task. Claude ran the three native routes, and Codex ran LIGHT and its control.

| Route | Direct raw tokens | Plugin raw tokens | Usage ratio | Direct → plugin seconds | Outcome |
|---|---:|---:|---:|---:|---|
| SMALL | 99,832 | 156,469 | 1.57× | 36.2 → 42.5 | Both passed four external groups. Only SMALL accepted and summed a valid 5,000-digit delta. |
| STANDARD | 99,832 | 157,636 | 1.58× | 36.2 → 37.9 | Both passed four external groups and both rejected the long valid delta. Host preparation supplied a traceable starting revision and accepted spec. No measured product-quality advantage. |
| COMPLEX | 137,879 | 267,316 | 1.94× | 64.1 → 95.8 | Both passed six external groups. The plugin writer also exercised a separate model over shuffled operations and demonstrated that its tests caught two tie-breaking errors. |
| LIGHT | 289,526 | 289,924 | 1.001× | 118.3 → 157.5 | The corrected tests caught all four wrong-record writes. Direct caught two. Both passed 75 external checks. |

## Inventory evidence and limitations

LIGHT ran the selected pytest suite on each captured candidate. Both host receipts recorded exit zero with the prepared interpreter. The initial reviewer identified a hard-coded source write that the writer's tests would miss. The returning writer varied the selected records and checked untouched peers. The fresh reviewer approved the second candidate. Independent substitutions of keys 1 and 2 for each of the two write targets confirmed detection improved from three of four to four of four. Direct missed the fixed source key 1 and destination key 2.

The approved LIGHT candidate returned HTTP 400 for a valid 5,000-digit positive missing ID. The expected status was 404 and direct returned 404. The preceding development trial blocked on this boundary after its correction. The rerun therefore exposes a real limit of independent model review on requirements outside the pinned checks. Both runs and their review findings are retained. The corrected LIGHT product also duplicated the resulting-stock policy across PATCH and transfer. These observations prevent a general claim of better maintainability or correctness.

At 32 threads, six alternating samples gave medians of 11,244 checked transfers/s for LIGHT and 11,049 for direct, a 1.8% difference on this machine. COMPLEX merged 5,000-key states in 4.36 ms versus 4.09 ms direct in a separate nine-sample probe. Neither comparison establishes a general scalability advantage. No comparative security score was measured.

## Routing and interpretation

The SMALL trace used the current writer. STANDARD and COMPLEX invoked host preparation before their first product edit. Both packets matched the accepted spec digest, Git revision and tracked files. COMPLEX recorded the convergence invariant. No protected orchestrator was used. The result measures native delivery, including the cost of invoking the plugin. Each workload has one fresh matched control, so the ratios describe these runs only. Against the older 206,329-token inventory control used in the previous report, the final LIGHT run was 1.41×.

[Per-round usage, verdicts, substitutions, throughput samples and route checks](route-value-v122.json) · [Earlier benchmark and stopping conditions](route-value-v120-v121.md)
