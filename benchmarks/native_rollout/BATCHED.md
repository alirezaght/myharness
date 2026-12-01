# Batching edits with their tests

## Calls, acceptance time and tokens

Each repetition covers the frozen build and a fresh maintenance session on its own build commit. Total tokens count input and output once, including cached input.

| Measurement | Repetition | Model requests | Acceptance seconds | Total tokens |
|---|---:|---:|---:|---:|
| Previous direct-off | 1 | 10 | 100.56 | 270,426 |
| Previous direct-off | 2 | 10 | 91.74 | 271,047 |
| Previous native-off | 1 | 12 | 96.88 | 325,231 |
| Previous native-off | 2 | 11 | 96.37 | 298,795 |
| Current direct-off | 1 | 12 | 84.04 | 325,623 |
| Current direct-off | 2 | 11 | 93.72 | 295,993 |
| Current native-off | 1 | 11 | 106.95 | 299,928 |
| Current native-off | 2 | 10 | 91.72 | 271,193 |

Paired median change versus previous native: requests -8.7%, acceptance time +2.8%, total tokens -8.5%.

Paired median change versus current direct: requests -8.7%, acceptance time +12.6%, total tokens -8.1%.

## What the comparison measures

Two Codex repetitions used gpt-6.2-sol at medium effort, the same pinned image, and the original inventory fixture tree `e03890ff7e68cf91f0f650ef6638a8521fb407fc`. Build order was reversed in the second repetition. All four builds froze before opening the same unseen maintenance change in fresh sessions. Direct kept the prior prompt. Native received the packaged edit/test instructions, including observing the failing regression before applying the fix. There was no Knowledge lookup or specialist. The measured intervention combines batching with the explicit test-first instruction. Two repetitions on one machine cannot isolate the effect of batching alone. The comparison to the previous native run is historical.

An exploratory run exposed an incompatible patch-status assumption. Its first native writer applied a test file but skipped the intended test because the patch tool returned a different result format from a shell command. That run was stopped and its evidence retained separately. The published run used a shell command with explicit exit status. Only the corrected, fixed-protocol comparison contributes to the table.

The benchmark verified the [recorded protocol](batched-protocol.json), prompt digests, frozen commits, model and effort, and per-request token meters. The [edit/test traces](batched-trace.jsonl) distinguish a model tool call containing a successful edit followed by a test from edits and tests performed in separate calls. The native shell commands were also inspected in the original ledgers to check their order and the actual failure or success output. The [per-phase audit](batched-results.jsonl) includes fresh isolated HTTP and mutation scoring.

Claude's packaged Bash instructions use an authorized shell edit followed by its test, with ordinary command permissions and bound checkpoint invalidation. Local execution covered a failing regression, a passing fix, a rejected patch that skipped the test, and a failed checkpoint notification that preserved the applied edit, ran the suite and returned a failure. The paid comparison ran on Codex.

## Interpretation

Native ran a test after every one of its eight observed logical edits inside the same tool call. All four native phases observed the regression fail before the fix and pass afterward. Direct batched two of seven observed edit groups. It remained free to make the implementation and test change together. Independent external grading passed all eight deliveries, including the wrong-record mutation and maintenance regression. All four native checkpoints passed.

Across the four phases per arm, native used 21 requests and 571,121 total tokens versus direct's 23 and 621,616. Cache behavior differed substantially. Native used 445,056 cached input, 121,273 uncached input and 4,792 output tokens. Direct used 541,568 cached input, 75,452 uncached input and 4,596 output tokens. Lower total usage did not translate into lower uncached usage. No billing comparison was measured.

Native took 198.67 seconds in aggregate versus 177.77 for direct. Of the 20.90-second difference, 14.85 seconds were in writer execution and 6.21 seconds were native setup and checkpoint work. Freezing and common grading account for the remainder after rounding. Trial 1 accounts for the slowdown; native completed trial 2 about two seconds sooner. The fixture met the token target. It missed the within-5% elapsed-time target and the 2× speed goal. Keep rollout on hold. The [subsequent multi-component STANDARD comparison](STANDARD.md) covers the original frozen build and its held-out maintenance change. [Remaining redesign work](../../docs/standard-redesign.md#what-remains-before-release)

## Blinded quality review

The four builds produced byte-identical application code. Maintenance implementations differed only in underflow error wording. The reviewer found equivalent selected-record isolation, check-before-write behavior and production maintainability. Native delivered 6 and 5 build tests and 9 and 7 maintenance tests, respectively. Both native suites directly exercised PATCH handlers. One direct suite additionally exercised in-memory HTTP wire parsing, content type and malformed JSON, giving it the strongest delivered HTTP coverage. The independent wire checks passed for all arms. The fixture establishes behavioral and mutation parity; it does not establish parity across all test-quality dimensions, production authorization or concurrent load.
