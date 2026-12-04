# v0.1.116 active-writer benchmark

These three pairs use the same public task, fixed verifier image and model per arm. The times include correction and review. Writer and verifier token totals are reconciled to native usage receipts.

| Task | Direct seconds | Plugin seconds | Direct tokens | Plugin tokens | Time ratio | Token ratio |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| build | 95.83 | 131.11 | 241,987 | 286,476 | 1.37 | 1.18 |
| maintenance | 80.82 | 167.52 | 210,637 | 307,620 | 2.07 | 1.46 |
| listing-repair | 614.06 | 616.16 | 152,425 | 157,330 | 1.00 | 1.03 |
| Total | 790.71 | 914.79 | 605,049 | 751,426 | 1.16 | 1.24 |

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

| Threads | v113 direct | v113 plugin | v116 direct | v116 plugin |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 3,259 | 3,257 | 3,092 | 3,148 |
| 8 | 3,231 | 3,241 | 3,252 | 3,272 |
| 32 | 3,254 | 3,224 | 3,272 | 3,275 |

The complete pair used 1.24× direct raw tokens and 1.16× elapsed time. Each task stayed below 2× direct tokens. Maintenance took 167.52 seconds versus 80.82 seconds direct (2.07×). Its plugin writer accounted for 156.68 seconds before verification. Both listing writers experienced a provider stream disconnect; their elapsed times include the delay. Build and maintenance alone used 1.31× direct tokens and 1.69× time.

At 32 threads the medians were 3,275 and 3,272 verified session lifecycles per second for plugin and direct respectively. The 0.1% difference does not establish a scalability advantage. Both current builds passed 22 external checks, both maintenance products passed 39, and both listing repairs passed 24. All six products passed the 32-client mixed check.

The direct control and plugin used fresh writer sessions, the same model, interpreter, fixtures and verifier image. The benchmark loaded its workflow instructions and native events module from the installed Codex v0.1.116 plugin. This was one paired model run per task. The measured security benefit is coverage of session isolation and sibling revocation in the delivered build tests.

[Replay archive with frozen products, measurements and runners](active-writer-v116-replay.tar.gz)
