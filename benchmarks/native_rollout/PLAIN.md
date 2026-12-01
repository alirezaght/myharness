# Plain native versus direct after repairing stale checkpoints

## Checkpoint repair and method

A fresh clone of the previously failed maintenance tree reproduced the issue. Running the authored tests with ordinary Python produced an untracked bytecode directory and the packaged checkpoint returned STALE. Running the same suite with `python3 -B` left the checkout clean and produced PASS. An untracked source file then produced STALE. The benchmark now gives both writers the same bytecode-free test command and passes that setting to their Codex tool shells. The native skill documents the command on both hosts.

Two Codex repetitions used the original fixture tree `e03890ff7e68cf91f0f650ef6638a8521fb407fc`, pinned verifier image, build and unseen maintenance requests, and gpt-6.2-sol at medium effort. Each arm ran a single writer. There was no Knowledge lookup or specialist. The second repetition reversed the arm order. All builds froze before any writer received maintenance, and each maintenance session started from its own build. Acceptance time includes common external grading and testing the delivered suite against the prior domain implementation. The offline audit reran those checks from immutable Git blobs and added invalid-input probes.

The live launcher initially wrote an incorrect usage-completeness flag. The published results retain that flag and reconcile individual provider request meters against the completed turn and recorded input, cached input and output totals. An observed original delivery failure cannot become a pass during this reconciliation. [Per-phase evidence](plain-results.jsonl)

## Measured results

| Arm and trial | Build seconds | Maintenance seconds | Total seconds | Input incl. cached | Cached input | Output | Total tokens | Writer requests |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| direct-off 1 | 59.62 | 40.94 | 100.56 | 267,552 | 225,920 | 2,874 | 270,426 | 10 |
| native-off 1 | 52.30 | 44.57 | 96.88 | 322,905 | 288,768 | 2,326 | 325,231 | 12 |
| direct-off 2 | 49.51 | 42.23 | 91.74 | 268,279 | 227,072 | 2,768 | 271,047 | 10 |
| native-off 2 | 52.51 | 43.86 | 96.37 | 296,017 | 225,920 | 2,778 | 298,795 | 11 |

Paired median native/direct acceptance-time ratio **1.007** and token ratio **1.153**. The qualification result was **HOLD**. Cached input is already counted in total input. Elapsed times include hosted writer latency.

### Where the time went

Totals across both repetitions and both phases, in seconds. The writer bucket includes its shell actions and provider wait. Setup includes task start and interview binding. Checkpoint includes queue, poll, and full native verifier. Common grading includes the independent HTTP and mutation controls for both arms.

| Stage | Direct | Native | Native minus direct |
|---|---:|---:|---:|
| setup | 0.00 | 2.86 | +2.86 |
| writer | 187.32 | 179.52 | -7.80 |
| freeze | 0.20 | 0.23 | +0.02 |
| checkpoint | 0.00 | 4.72 | +4.72 |
| common_grade | 4.77 | 5.93 | +1.16 |

### Where the tokens went

| Across all four phases per arm | Direct | Native | Native minus direct |
|---|---:|---:|---:|
| Model requests | 20 | 23 | +3 |
| First-request input | 101,515 | 101,515 | +0 |
| Later-request input | 434,316 | 517,407 | +83,091 |
| Output | 5,642 | 5,104 | -538 |
| Cached input, subset of input | 452,992 | 514,688 | +61,696 |
| Uncached input | 82,839 | 104,234 | +21,395 |

## Cuts supported by the traces

1. **Run an edit and its immediate verification in one writer request.** In the first build the direct writer added the regression test and ran it in one request. It then patched the domain and ran the green suite and Git checks in another. Native spent four separate requests on those same operations. Both suites passed on the fix, failed on the wrong-item mutation, and exercised HTTP. A tool call can perform the write first, then execute the checks, and return the actual outcome to the writer. Preserve the failing observation before implementing the fix. All three excess native requests occurred during the builds. Maintenance took five requests per arm per trial.
2. **Combine task creation and initial binding for clear, authorized work.** Both operations currently start the packaged Python CLI. Preserve the same scope, authority and acceptance checks in a single invocation. The measured upper bound for eliminating *all* setup was 2.86 seconds over four phases. A real consolidation saves a fraction of that. There is no model-token charge for this stage.
3. **Keep the full external checkpoint and optimize its wrapper second.** Of 4.72 seconds in native checkpoints, 3.62 seconds were inside the frozen full-reference audit. At most 1.10 seconds across four checkpoints remained for dispatch, polling, status and other wrapper work. The common external grading and mutation check ran for both arms. No Knowledge lookup, specialist dispatch or model call occurred inside either the checkpoint or common grading.

The two trials establish feasibility of batching the same quality checks. They do not establish that a new writer instruction will reproduce a particular saving. Repeated inputs include cached and uncached tokens. The provider does not attribute elapsed writer time separately to inference, queueing and transport.

## Quality evidence

All four native checkpoints passed. All eight submissions passed independent frozen HTTP checks, extra invalid-delta and unknown-ID probes, the delivered suite and its regression mutation. None required a repair dispatch. An independent blinded reviewer found byte-identical build application code across all arms. The maintenance variants differed only in input-error wording. One direct and one native writer retained “positive integer required” after introducing withdrawals. The other two used “nonzero integer required.” HTTP responses and inventory state matched. Each suite checked wrong-record isolation and valid and invalid withdrawals. Native maintenance suites contained 6 and 7 tests, direct suites 7 and 9. Their HTTP and domain coverage varied. This inventory task supplies no new guest-authorization, concurrency or load measurements.
