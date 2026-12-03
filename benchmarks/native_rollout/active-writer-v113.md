# v0.1.113 active-writer benchmark

These three pairs use the same public task, fixed verifier image and model per arm. The times include correction and review. Writer and verifier token totals are reconciled to native usage receipts.

| Task | Direct seconds | Plugin seconds | Direct tokens | Plugin tokens | Time ratio | Token ratio |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| build | 115.57 | 128.72 | 266,386 | 352,372 | 1.11 | 1.32 |
| maintenance | 88.25 | 125.01 | 214,999 | 332,807 | 1.42 | 1.55 |
| listing-repair | 59.03 | 48.38 | 160,183 | 148,030 | 0.82 | 0.92 |
| Total | 262.84 | 302.11 | 641,568 | 833,209 | 1.15 | 1.30 |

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

| Threads | v110 direct | v110 plugin | v113 direct | v113 plugin |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 2,771 | 3,100 | 2,992 | 2,955 |
| 8 | 3,101 | 3,126 | 3,105 | 3,032 |
| 32 | 3,069 | 3,026 | 3,054 | 3,084 |

Pooled ratios were 1.30× raw tokens and 1.15× elapsed time. Each task is shown above so the aggregate cannot hide a per-task miss. The source and destination transfer regressions use the separate LIGHT inventory fixture.

The standalone global installation was absent. The native writer subprocess was given the released workflow instructions by the benchmark driver. A first v0.1.112 attempt started with a Python interpreter missing Flask and failed during collection in both arms. Those infrastructure failures were retained separately and are excluded from this fresh pair. The v0.1.113 pair used the frozen Flask environment. These are single paired model samples. The throughput comparison rotates eight samples per cell.

[Replay archive with frozen products, measurements and runners](active-writer-v113-replay.tar.gz)
