# Native routes on v0.1.123

Fresh direct controls and native writers used the same accepted tasks and seed trees. Usage includes provider cache and output, plus each LIGHT review. Seconds measure end-to-end delivery. SMALL and STANDARD share the same control.

| Route | Direct tokens | Plugin tokens | Ratio | Seconds, direct → plugin |
|---|---:|---:|---:|---:|
| SMALL | 98,667 | 182,985 | 1.85× | 35.7 → 43.2 |
| STANDARD | 98,667 | 186,640 | 1.89× | 35.7 → 44.6 |
| COMPLEX | 169,820 | 324,950 | 1.91× | 79.9 → 126.0 |
| LIGHT | 195,843 | 190,138 | 0.97× | 86.3 → 135.2 |

## What changed in the products

* **LIGHT.** The earlier host scenario exercised only ordinary IDs. The runtime decoder rejected long valid IDs before lookup and the fresh reviewer accepted the result. The host now tells the writer and reviewer to trace unbounded inputs across the real decoder. The frozen inventory contract submits a 5,000-digit JSON number in either role with a real counterparty. Replaying the old approved commit produced 400 twice. The new approved product returned 404 twice, with a nonempty JSON error and the full inventory unchanged. Direct also returned both correct errors. Each passed all 75 external checks. LIGHT caught all four wrong-record substitutions, direct three. Six alternating 32-thread samples yielded 11,459 versus 11,520 transfers/s, effectively flat on this machine. The final candidate passed on its first review. The earlier, single-role trial required correction and a fresh review, consuming 271,240 tokens (1.38× the same direct control).
* **STANDARD.** The specification admitted arbitrary ASCII decimal lengths. The previous product relied on Python's bounded decimal conversion. The revised writer added independent expected-value assertions past the default limit. SMALL and STANDARD both summed the 5,000-digit value correctly; fresh direct rejected it. All three passed the four original external groups.
* **COMPLEX.** A repeat of the old equal-state comparison gave 4.277 ms for the plugin versus 4.278 ms direct. The earlier 6.5% disadvantage was sensitive to the timing method. Profiling showed record validation dominated both products. Asking the writer only to measure growth still produced a 4.341 ms equal-state merge versus 4.000 ms fresh direct. The revised instructions require comparing two designs under the same workload. The final writer used compact ordered records and validated each input during traversal. All six external groups passed for both arms, including isolation and convergence.

| 5,000-key input | Direct median ms | Final COMPLEX median ms | Time difference |
|---|---:|---:|---:|
| Equal | 3.763 | 2.434 | -35.3% |
| Half overlapping | 3.696 | 2.421 | -34.5% |
| Disjoint | 3.630 | 2.755 | -24.1% |

The merge timings use twelve interleaved samples per arm and exclude fixture construction. Timings and usage describe these implementations and this machine. No cross-project maintainability or security advantage was measured. The first COMPLEX run and both LIGHT trials remain in the evidence. The engineering cost of developing the plugin is separate from the per-delivery ratios.

[Raw measurements and review findings](route-value-v123.json) · [Frozen wire contract](inventory-light-wire-contract.json) · [Previous release](route-value-v122.md)
