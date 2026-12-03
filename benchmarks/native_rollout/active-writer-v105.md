# v0.1.105 active-writer benchmark

The released plugin stayed below the owner's 2× ceiling for both elapsed time and total model tokens on all three paired tasks. The three stage times sum to 264.0 seconds for Harness and 255.4 seconds direct (1.03×). Harness used 684,781 tokens against 575,522 direct (1.19×). The two routes tied on the measured regression-detection outcomes.

| Task | Direct seconds | Harness seconds | Time ratio | Direct tokens | Harness tokens | Token ratio |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Public-access build | 108.9 | 120.4 | 1.11× | 240,224 | 320,244 | 1.33× |
| Favorites maintenance | 93.7 | 89.2 | 0.95× | 212,893 | 198,860 | 0.93× |
| Listing repair | 52.9 | 54.4 | 1.03× | 122,405 | 165,677 | 1.35× |

## Quality and maintainability

All six products passed the public oracle, their ordinary test suites, and the 32-client session lifecycle. Both build suites missed all three seeded regressions covering listings, concurrent sessions for the same account, and revocation. Both maintenance suites detected the favorites regression and missed the listing regression. Both listing-repair suites detected the listing regression. Harness independently reviewed token generation on build and maintenance. Both implementations used 32 bytes of cryptographic randomness.

Both maintenance implementations passed on the first attempt and changed the same two files. The Harness maintenance patch added 157 lines and removed five across service and tests. The direct patch added 217 and removed one. This single maintenance task gives a measured change size and an equal correctness outcome. It provides insufficient evidence for a general maintainability or security advantage.

## Concurrency

For each frozen maintenance product, 1, 8 and 32 threads each completed eight login, identity check, logout and anonymous identity check cycles per sample. All operations returned the expected results across six samples per setting. The table gives median completed cycles per second from Flask test clients in one process. It includes thread startup and excludes network and database I/O.

| Threads | Direct | Harness |
| ---: | ---: | ---: |
| 1 | 2,507 | 2,406 |
| 8 | 2,621 | 2,536 |
| 32 | 2,699 | 2,449 |

At 32 threads Harness throughput was about 9% lower. This sample gives no evidence of improved scalability.

## Measurement and replay

One new paired run per task used the previous release's public fixtures, signed-in Codex model `gpt-6.2-sol` at medium effort, and the direct and active-writer routes. Each maintenance writer resumed its own build session. The arms ran side by side. Measurements include initialization, required checks and any independent review. Token totals include cached input and output and were reconciled to the provider's recorded usage. The verifier image was rebuilt locally with the fixture's Flask 3.1.3 and pytest 9.1.1 pins. Host load, image differences and model sampling limit comparisons between releases.

The archive contains each frozen product, reconciled measurements, raw throughput samples and the concurrency runner. The repository's quality grader replays the seeded defects and lifecycle probes on the extracted products. [Frozen products and measurements](active-writer-v105-replay.tar.gz) · [Grader](public-access-2026-12-02/quality_access.py) · [Paired benchmark](public-access-2026-12-02/compare_reviews.py)
