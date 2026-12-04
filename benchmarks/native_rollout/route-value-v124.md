# Native delivery time and quality on v0.1.124

| Route | Direct raw tokens | Plugin raw tokens | Usage ratio | Delivery seconds, direct → plugin |
|---|---:|---:|---:|---:|
| SMALL | 153,592 | 129,497 | 0.84× | 40.3 → 42.3 |
| STANDARD | 153,592 | 104,717 | 0.68× | 40.3 → 39.7 |
| COMPLEX | 257,524 | 207,687 | 0.81× | 76.3 → 98.0 |
| LIGHT | 232,007 | 306,784 | 1.32× | 96.7 → 182.4 |

## Where the time went

On v0.1.123, the two totals plugin sessions both used seven provider calls. Direct used four. Both writers did separate discovery and cleanup work. STANDARD's first edit actually preceded SMALL's (18.7 versus 19.8 seconds). STANDARD consumed 3,655 more tokens and 1.4 more seconds overall, with 2,400 of those extra tokens from cached context. The traces show the extra packet and boundary-check work; they cannot attribute the full difference to packet preparation. The two routes produced equivalent results on the tested boundary.

Host preparation now returns short specs, the revision, a tracked-file sample and worktree status together. Large specs remain available in the complete packet. The work skill groups related reads and verification, avoids disposable bytecode cleanup, and recommends SMALL for a known local change. In this repeat STANDARD used four provider calls; SMALL used five and direct used six. STANDARD was 0.6 seconds faster than direct, effectively tied on this sample. Its lower token count than SMALL shows that a more expensive STANDARD outcome is not inherent to this fixture.

LIGHT includes independent work on the critical path. Its writer took 91.2 seconds initially and 43.5 seconds on correction. Capture through review took 23.3 and 24.2 seconds respectively, including 4.5 and 1.9 seconds of host verification. Fresh review found that a destination fixed to key 2 could pass the first tests. After correction all four wrong-record substitutions failed the delivered suite versus two for direct. Both products passed 75 external checks, returned 404 for a 5,000-digit missing ID in either role, and retained the full inventory. At 32 threads medians were 10,521 and 10,311 checked transfers/s for LIGHT and direct.

The COMPLEX writer compared candidate designs. The external grader checked convergence for both products. On v0.1.123 its writer used ten provider calls versus six for direct, including separate mutation and throughput experiments. In the first v0.1.124 trial it finished in 67.7 seconds but skipped the timing comparison. We retained that trial and clarified that an operation traversing growing inputs warrants the comparison even if both designs are linear. The table above measures the final trial. Both products passed all six external groups, including merge laws, deletion and result isolation. The following independent medians use twelve alternating samples per arm; input construction is outside the timed interval.

| 5,000-key merge | Direct ms | COMPLEX ms | Time difference |
|---|---:|---:|---:|
| Equal | 5.030 | 2.625 | -47.8% |
| Half overlapping | 5.180 | 2.585 | -50.1% |
| Disjoint | 5.114 | 2.434 | -52.4% |

## What SMALL and STANDARD bought

Both plugin products computed the exact value of a valid 5,000-digit delta. Direct rejected it. All three passed the four original external groups. Each plugin test suite caught three seeded regressions: loss of zero balances, accepting Unicode digits, and rejecting long valid decimals. Direct caught the first two. The workload demonstrates no further product-quality advantage for STANDARD over SMALL. Its distinct deliverable is the host packet tying the accepted task to the starting checkout.

One paired delivery per route cannot establish a typical latency or quality guarantee. Some benchmark jobs overlapped on the host. The token comparison counts cached inputs once and includes all correction and review rounds. These trials measured no general security advantage. [Stage timings, usage and quality checks](route-value-v124.json) · [Previous results](route-value-v123.md)
