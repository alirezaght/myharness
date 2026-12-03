# v0.1.108 paired benchmark

## Usage and functional results

Each row compares the direct and active-writer routes on the same task and public checks. Totals include measured correction and review turns. The build and maintenance stages share writer history within each route.

| Task | Direct seconds | Plugin seconds | Direct tokens | Plugin tokens | Time ratio | Token ratio |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Initial build | 114.96 | 172.07 | 215,723 | 378,643 | 1.50 | 1.76 |
| Maintenance | 128.54 | 175.57 | 291,980 | 421,521 | 1.37 | 1.44 |
| Listing repair | 80.26 | 97.96 | 213,520 | 170,108 | 1.22 | 0.80 |
| Total | 323.77 | 445.59 | 721,223 | 970,272 | 1.38 | 1.35 |

All six products passed their public oracle and the 32-client mixed lifecycle check. The plugin build's delivered tests detected both session-isolation mutations, including sibling-session revocation. The direct build missed both. Both maintenance suites detected the favorites mutation. Both listing repairs detected the listing mutation. Both builds missed the listing mutation before that repair. These cases measure specific behavioral coverage. They provide no independent score for maintainability or general security.

## Throughput

Median verified session lifecycles per second, eight samples per cell, rotating the order of the four frozen maintenance products in each round.

| Threads | v106 direct | v106 plugin | v108 direct | v108 plugin |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 2,788 | 2,729 | 2,824 | 2,807 |
| 8 | 2,841 | 2,881 | 2,919 | 2,891 |
| 32 | 2,769 | 2,826 | 2,726 | 2,904 |

The current plugin product was 6.5% faster than the current direct product at 32 threads, and about 1% slower at eight. These are same-host measurements on one generated product per arm. The active-writer results do not establish costs for AL LIGHT.

The archive contains the six frozen products, per-attempt measurements, token meter summaries, raw throughput samples and load runners. [Replay evidence](active-writer-v108-replay.tar.gz)
