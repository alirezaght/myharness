# Native rollout qualification

The inventory fixture models two records with the same display name, independent stable IDs, and equal initial quantities. A writer repairs a wrong-item update, then a fresh session extends that exact committed build to support withdrawals without underflow. The fixture has a Python domain module and a local HTTP adapter. It supplies evidence for the small-correction workload.

Each repetition has five arms. Direct and native writers each run with and without cited Knowledge. The fifth arm adds an independent review obligation on the maintenance change. Every arm receives the same build and maintenance instructions and uses the same writer model, effort, local dependency state and external HTTP contract. The native arms run the packaged interview and checkpoint commands. The Knowledge arms index the starting commit and put the serialized packet into the writer prompt. All builds freeze before maintenance starts. The second repetition reverses arm order.

To reproduce with Codex logged in and Docker available, select a pinned local image built from the sibling native verifier Dockerfile. The paired run starts real, potentially billable sessions. A live Codex specialist also requires an operator OpenAI API credential.

```sh
python3 benchmarks/native_rollout/paired.py --image "$IMAGE_ID" --output "$NEW_OUTPUT" --trials 2
python3 benchmarks/native_rollout/audit.py "$NEW_OUTPUT" --image "$IMAGE_ID" \
  --sessions "$HOME/.codex/sessions" --output "$NEW_OUTPUT/audited.jsonl"
python3 benchmarks/native_rollout/qualify.py "$NEW_OUTPUT/audited.jsonl" --trials 2
python3 benchmarks/native_rollout/measure_pilot.py
```

The raw output contains per-turn logs, frozen Git objects, operator contracts and receipts. Keep it outside every writer checkout. The audit reruns HTTP checks from recorded Git blobs, runs the candidate's tests on the candidate and the previous domain implementation in read-only network-isolated containers, and checks session model and effort. The authored tests must pass on the delivered code and detect the regression through an assertion failure or the specific old-code rejection of a valid withdrawal. The external HTTP evaluator supplies separate evidence.

Delivery time ends after the writer and any required native checks or specialist attempt. Acceptance time includes common external grading and mutation testing. For the December 1 run the audit estimates that interval from phase directory creation through the saved grading artifact, including disposable checkout setup. Input tokens include cached input. Total tokens count input and output once. Missing provider usage and incomplete attempts prevent qualification. Raw failure rows are retained. The screen checks paired median acceptance time within 5% of direct, lower tokens, and successful behavior and mutation checks. A passing numerical screen still needs a quality review and representative workload evidence before release.

[Trial results](RESULTS.md) · [Blinded quality review](QUALITY.md) · [Audited per-phase measurements](results.jsonl) · [Knowledge and hook timings](pilot.json) · [Single-process scaling measurements](scale.json)

For the plain Codex comparison, add `--plain-pair` to the paired command. Run `plain_attribution.py` with the same arguments as `audit.py` to reconcile each provider request with its completed writer turn and capture the stage times. [Repaired checkpoint comparison](PLAIN.md)

Use `--plain-pair --batch-edits` for the native batching trial. The native writer receives the packaged Codex edit/test paragraph. Direct keeps its original prompt. Retain the output directory's protocol manifest. Run `plain_attribution.py` for frozen regrading and request-meter reconciliation, then `batch_trace.py OUTPUT --sessions "$HOME/.codex/sessions"` to inspect observed edit/test groups. Review the underlying commands for compound shell steps. [Batching comparison](BATCHED.md)

[Original multi-component STANDARD build and unseen maintenance comparison](STANDARD.md)

For the original November 22 petshop comparison, the retained build windows were 133 seconds
direct and 1,209 seconds governed. Summing message usage once per request inside those windows
gives 918,477 tokens direct and 16,628,409 governed, including cache reads, cache writes, input and
output. The governed count includes the supervisor and six descendant transcripts. The independent
review found the price-validation defect documented in the original metrics. These historical
figures describe the old implementation. Promotion on the new version still needs a comparable
live pair. [Historical per-role meter and window boundaries](petshop-historical.json)
