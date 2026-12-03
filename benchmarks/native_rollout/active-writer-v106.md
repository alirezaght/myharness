# v0.1.106 active-writer benchmark

The plugin build's delivered tests detected both seeded session-isolation regressions, including unintended revocation of a sibling session for the same account. The v0.1.105 build and the new direct build missed both. At 32 threads, the new plugin product completed more session lifecycles per second than the new direct product in both load comparisons. All three paired tasks stayed below 2× direct elapsed time and total model tokens.

## Why the earlier build missed the defect

The previous checkpoint mapped session isolation to passing operator-owned tests. Its independent review examined token unpredictability. Neither check established what would happen if someone ran only the product's delivered tests against a regression. The earlier product itself passed the clean behavioral contract.

The packaged shared-state handoff now asks the writer to create two independent resources for the same owner, exercise the change on one and observe both afterward. Operators can use the existing coverage-based review mechanism to require evidence from delivered tests separately from functional coverage. This benchmark uses that mechanism for session isolation and critical-section scope. The reviewer receives the actual delivered tests from the frozen candidate. The grader and its seeded mutations are unchanged.

The independent reviewer named the login-replacement and logout tests and the specific sibling assertions. The subsequent mutation run confirmed that both tests failed on inappropriate sibling revocation. Both new build suites still missed the listing-response mutation. Both maintenance suites detected the favorites regression; both listing-repair suites detected the listing regression.

## Why the earlier build lost throughput

The v0.1.105 plugin product held a process-wide session lock during random token generation and cookie parsing. In a copy of that frozen product, moving just the token generation outside the lock raised 32-thread median throughput by 2.7% relative to the unchanged copy. Moving cookie parsing out as well improved throughput by 1.7% in a separate paired run. In a diagnostic run, moving both reduced mean lock hold time from 7.2 to 0.4 microseconds and mean acquisition wait from 1,369 to 0.1 microseconds. Lock instrumentation adds overhead. These experiments identify avoidable contention but do not account for the entire 9% gap in the previous release report.

The writer guidance now moves request-local preparation outside shared locks while keeping shared read/check/update operations atomic. The new session implementation prepares tokens and reads cookies outside the lock; collision checks and updates to shared session state stay synchronized.

## Fresh paired usage

The direct and active-writer routes used the same fixture, public oracle, pinned verifier image, signed-in Codex model and medium reasoning effort as the v0.1.105 confirmation. The direct prompt and the post-approval quality grader were unchanged. Each maintenance writer resumed its build session. The standalone listing repair used a fresh session. Times include mandatory checks and reviews. Reconciled provider tokens include cached inputs and outputs.

| Workload | Direct seconds | Plugin seconds | Time ratio | Direct tokens | Plugin tokens | Token ratio |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Public-access build | 115.8 | 127.1 | 1.10× | 218,306 | 283,875 | 1.30× |
| Favorites maintenance | 114.6 | 145.8 | 1.27× | 289,418 | 325,033 | 1.12× |
| Listing repair | 49.9 | 49.1 | 0.98× | 137,071 | 144,824 | 1.06× |
| Total | 280.2 | 322.0 | 1.15× | 644,795 | 753,732 | 1.17× |

## Same-host load comparison

All six frozen products passed the public oracle, ordinary tests, and 32-client lifecycle checks. In the previous release's six-sample load protocol, the current maintenance products completed 3,011 cycles/s for the plugin and 2,907 direct at 32 threads, a 3.6% advantage.

A separate run interleaved all four maintenance products on the same host. Each worker completed eight verified login, identity, logout and anonymous identity cycles. Each product occupied each timing position equally over eight samples per thread count. Values are median completed lifecycles per second.

| Threads | Previous direct | Previous plugin | Current direct | Current plugin |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 2,897 | 2,871 | 2,907 | 2,789 |
| 8 | 2,983 | 2,999 | 3,018 | 2,966 |
| 32 | 3,035 | 2,889 | 2,827 | 3,036 |

At 32 threads the current plugin product was 5.1% faster than the previous plugin product and 7.4% faster than the current direct product. At 1 and 8 threads this interleaved run favored direct. These are single-process Flask test-client measurements on one machine and one fresh model sample per task. They support a specific high-contention improvement; production throughput and general security quality require other workloads.

The archive contains the six new frozen products, per-attempt usage and quality results, raw throughput samples, ablation patch and timings, and load runners. Use the previous archive's maintenance products for the four-product comparison. [Current evidence](active-writer-v106-replay.tar.gz) · [Previous evidence](active-writer-v105-replay.tar.gz)
