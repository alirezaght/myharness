# Codex inventory pilot, December 1, 2026

## Frozen build plus unseen maintenance

Each cell covers a build and its own maintenance change. Times are seconds. Delivery includes the writer and its native checkpoint. Acceptance includes the independent common HTTP and mutation scoring. Times for unsuccessful deliveries describe the attempt. A dash indicates missing usage or an unavailable time to acceptance. Both repetitions used gpt-6.2-sol at medium effort.

| Arm | Trial | Delivery | Accepted | Total tokens | Cached input | Passed phases |
|---|---:|---:|---:|---:|---:|---:|
| direct-off | 1 | 104.5 | 106.9 | 468,628 | 415,232 | 2/2 |
| direct-off | 2 | 76.2 | 78.2 | 320,506 | 232,704 | 2/2 |
| native-off | 1 | 411.8 | — | — | — | 0/2 |
| native-off | 2 | 85.7 | — | 324,675 | 256,768 | 1/2 |
| direct-on | 1 | 90.4 | 92.7 | 335,280 | 289,792 | 2/2 |
| direct-on | 2 | 98.2 | 100.5 | 390,296 | 340,992 | 2/2 |
| native-on | 1 | 112.1 | 114.4 | 395,596 | 355,584 | 2/2 |
| native-on | 2 | 100.8 | 103.3 | 419,280 | 377,728 | 2/2 |
| native-review | 1 | 89.6 | — | — | — | 1/2 |
| native-review | 2 | 92.3 | — | 327,632 | 253,056 | 1/2 |

## Paired decisions

Ratios use the median of the two within-trial ratios. A value of 1.00 means parity. The 2× speed target corresponds to a wall ratio of 0.50. Failed acceptance, missing usage, and an unqualified quality or workload comparison block release.

| Comparison | Acceptance ratio | Token ratio | Screen |
|---|---:|---:|---|
| native-off / direct-off | — | — | HOLD |
| native-on / direct-off | 1.195 | 1.076 | HOLD |
| direct-on / direct-off | 1.076 | 0.967 | HOLD |
| native-on / native-off | — | — | HOLD |
| native-on / direct-on | 1.131 | 1.127 | HOLD |
| native-review / direct-off | — | — | HOLD |

## Observations

Independent Docker HTTP checks, extra invalid-input and unknown-ID checks, passing authored suites and regression mutation kills were observed on 20/20 frozen trees. Operational acceptance succeeded in 15/20 phases.

- Trial 1, native-off build: provider stream disconnected; 360s writer deadline; usage unavailable.
- Trial 1, native-off maintenance: STALE.
- Trial 1, native-review maintenance: REVIEW_REQUIRED.
- Trial 2, native-review maintenance: STALE.
- Trial 2, native-off maintenance: STALE.

The first confirmed file change occurred a median 26.3 seconds after writer-session start (20/20 sessions, observed range 17.7–36.8 seconds). The fixture's external HTTP verifier observed no first behavioral failure to time.

A submitted writer timed out at the six-minute deadline after a provider stream disconnect. Its partial Git tree was frozen and scored. The missing provider token total is unknown. Untracked Python bytecode caused stale live checkpoints on otherwise passing frozen trees. The benchmark launcher now requests bytecode-free Python execution across all arms for future comparisons. One specialist obligation remained open without an API credential. These failures are retained in the results.

The first exploratory run was excluded after independent review found a mutable test-scoring boundary. The published run used isolated read-only candidate mounts and was independently regraded from Git objects. Separate offline scoring and local host activity overlapped some timed writers. Two repetitions on one machine provide exploratory comparisons. Neither the original Amber STANDARD workload nor a live Claude writer was measured here.

## Rollout decision

Keep the native route opt-in on both hosts. With Knowledge on for both approaches, native took 13.1% longer to acceptance and used 12.7% more tokens than direct on the paired median. Against plain direct, native with Knowledge took 19.5% longer and used 7.6% more tokens. Plain native produced no accepted build-plus-maintenance pair. All ten builds produced identical application code, and all ten maintenance changes again produced identical application code. The differences were in test breadth and operational acceptance. [Blinded quality review](QUALITY.md)

Knowledge added 593 ms for a cold commit index, 479 ms for a warm CLI query and 569 ms for an incremental index in the separate pilot. The 3,190-byte packet cited the decision, the domain definition and the actual HTTP consumer. The stale lookup withheld material until refresh. The complete isolated Harness state occupied 1,642,496 bytes, including task state. Direct plus Knowledge used 3.3% fewer tokens and took 7.6% longer than plain direct. This inventory pilot supports optional retrieval on a specific question. It provides insufficient evidence for default prompt injection. [Pilot measurements](pilot.json)

Claude's inactive edit-hook command took 3.562 ms versus 3.403 ms for the shell baseline (30 invocations each). This measures the no-task shell path. The shared policy keeps local, multi-component, security-sensitive and long-running defaults on the existing workflow for both hosts. The prior [multi-component shadow](../native_shadow/README.md) and [guest-access verifier](../native_verifier/README.md) provide functional evidence. Long-running recovery, simultaneous task contention and a representative authorization workload require separate end-to-end comparisons before a rollout decision for those classes.
