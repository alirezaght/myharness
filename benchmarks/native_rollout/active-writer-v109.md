# v0.1.109 paired benchmark

All three active-writer tasks finished under twice direct elapsed time and total model tokens. Counts include writer turns, corrections and verifier model calls, reconciled against native response-level receipts. Each arm ran the same public and ordinary checks.

| Task | Direct seconds | Plugin seconds | Direct tokens | Plugin tokens | Time ratio | Token ratio |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| build | 97.44 | 119.05 | 137,500 | 262,598 | 1.22 | 1.91 |
| maintenance | 98.74 | 127.17 | 230,752 | 248,038 | 1.29 | 1.07 |
| listing-repair | 56.01 | 56.57 | 168,275 | 159,257 | 1.01 | 0.95 |
| Total | 252.19 | 302.79 | 536,527 | 669,893 | 1.20 | 1.25 |

## Regression coverage

The plugin build’s delivered tests caught both session-isolation regressions, including logging out one session and inadvertently revoking its sibling. The direct build missed both. Direct caught the listing-scope mutation in the initial build and maintenance. The plugin suite first caught it on the explicit listing repair. Both maintenance suites caught the favorites mutation. All six products passed the public oracle, their ordinary tests and the 32-client mixed lifecycle check.

## Throughput

Median verified login, identity, logout and anonymous identity cycles per second from eight rotated samples per cell. The same run interleaved the four frozen maintenance products.

| Threads | v108 direct | v108 plugin | v109 direct | v109 plugin |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 2,689 | 2,732 | 2,458 | 2,706 |
| 8 | 2,771 | 2,778 | 2,714 | 2,791 |
| 32 | 2,500 | 2,735 | 2,623 | 2,789 |

The v109 plugin product was 6.3% faster than the v109 direct product at 32 threads. These measurements cover a single generated product per arm. The session and listing checks measure specific aspects of security and correctness. General maintainability and security were not scored. AL LIGHT uses its own role-dispatch workflow and requires separate cost measurements.

[Replay archive with six products, usage totals, quality outcomes, throughput samples and runners](active-writer-v109-replay.tar.gz)
