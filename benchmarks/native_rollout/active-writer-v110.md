# v0.1.110 active-writer benchmark

These three pairs use the same public task, fixed verifier image and model per arm. The times include correction and review. Writer and verifier token totals are reconciled to native usage receipts.

| Task | Direct seconds | Plugin seconds | Direct tokens | Plugin tokens | Time ratio | Token ratio |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| build | 80.28 | 144.19 | 135,942 | 364,596 | 1.80 | 2.68 |
| maintenance | 85.27 | 156.76 | 190,901 | 345,797 | 1.84 | 1.81 |
| listing-repair | 53.23 | 53.19 | 170,067 | 148,069 | 1.00 | 0.87 |
| Total | 218.78 | 354.13 | 496,910 | 858,462 | 1.62 | 1.73 |

The pooled comparison stayed under 2× on both measures. The initial build exceeded the per-task token budget at 2.68×. Its writer used 346,837 tokens and its single passing verifier used 17,759.

## Generated test coverage

Entries show which injected changes caused a delivered test to fail. The mixed check uses 32 clients.

| Task | Arm | Detected mutations | Mixed check |
| --- | --- | --- | --- |
| build | active | sessions, revoke | PASS |
| build | direct | None | PASS |
| maintenance | active | favorites | PASS |
| maintenance | direct | favorites | PASS |
| listing-repair | active | listing | PASS |
| listing-repair | direct | listing | PASS |

The sessions and revoke cases exercise session isolation, including the effect of logging out on a sibling session. The listing and favorites cases check observable item scope. No general maintainability score was assigned.

## Throughput

Median verified session lifecycles per second, eight samples per cell with four rotating product positions per round.

| Threads | v109 direct | v109 plugin | v110 direct | v110 plugin |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 2,828 | 2,822 | 2,867 | 2,806 |
| 8 | 3,010 | 3,048 | 3,070 | 3,028 |
| 32 | 2,982 | 3,062 | 3,040 | 3,071 |

At 32 threads the plugin product was about 1% faster in this run. At one and eight threads direct was faster. This single product pair cannot establish a general scalability advantage.

[Replay archive with frozen products, measurements and runners](active-writer-v110-replay.tar.gz)
