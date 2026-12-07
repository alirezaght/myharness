---
name: native-work
description: Use the active writer and an independent local HTTP verifier with adaptive clarification and resumable checkpoints. Verify service changes with an operator-provided contract and pinned Docker image.
---

Work directly in this conversation once the scope and edit permissions are clear. Keep the selected model. Inspect a defect and present any required design comparison before the first authorized edit. Follow any mandatory repository workflow. If the task lacks an acceptance contract, clarify the intended behavior with the owner.

For a defect, including a failed CI follow-up, trace the user-visible outcome before
editing production code or tests. Before proposing a patch, trace which component records each prerequisite,
when the last fact becomes durable, and what actually triggers the outcome. If the owner
already has enough information but waits for a client or another component to remind it,
compare acting on the owner's existing state transition with the smallest local mitigation.
For that dependency, evaluate both arrival orders, duplicate delivery, and loss of
the client before another request. If eligibility can be revoked or expire, verify it
when the owner acts. Separate the smallest durable repair from any broader
change to who records or orders decisions. Before editing, show
the owner-side design first, its trigger and tradeoff, the patch and its remaining
failure, and a test that distinguishes them. Recommend the option the evidence supports.
Surface the comparison to the supervisor before choosing a repair.
Obtain a scope decision only if the recommended change exceeds authorization.
A demonstrated single-owner local bug follows the normal fast path.

## Shared state

When callers can independently create, replace, or remove resources under one owner, use the packaged `scripts/native_shared_state_handoff.md` in the initial writer instructions. The same guidance applies when this conversation is the writer. Include any affected test files in the authorized review sources. If delivered regression coverage or contention is an acceptance requirement, map it separately from the functional checks. Leave its mapping empty for independent review when the operator's tests establish only functional behavior.

## Operator-verified regressions

When the operator already runs the writer's delivered regression against the original and fixed revisions as a mandatory condition of approval, give the writer the packaged `scripts/native_regression_handoff.md` with the task, focused test command, exact edit boundary and any already observed baseline failure. Include the failing check and a brief observation from its receipt. Put these details in the initial handoff so the writer can go straight to the relevant code. Keep the same writer. Use this handoff only after the owner has selected the single-writer route and the two-version check applies to this repair. It assigns the proof to the operator and the local feedback check to the writer. A routing or permission conflict in the actual project still goes to its owner.

## Edit and test together

The STANDARD writer owns the requested production changes and their regression tests within the authorized checkout and paths. A disposable checkout is the work location. Implement the feature there, including source, tests and required documentation. An explicitly test-only assignment still limits edits to tests. For a shell-authorized edit, submit the edit and test as one shell command with `set -e`. Use a literal unified patch with `git apply --recount -` (or a scoped replacement that asserts its preimage), followed by the actual test command. On Codex, send this whole command to one exec_command call. The shell's exit status gates the test. The apply_patch tool has a different result format. First add the regression test and run it against the original code in that same call. Read its failing assertion before the next change. Then make the fix and run the test in one call. Repeat for subsequent edits and run the required suite. Keep the edit and test visible to host permissions. If a dedicated Edit tool is required, apply the edit with that tool and verify the intended change and run the test in the same model request when supported. A required approval takes precedence over batching.

On Claude, use one Bash call for a shell-authorized change. Run the literal patch, checkpoint invalidation for a bound task, and authorized test command in order. Keep the edit and test visible to host permission checks. If host policy requires a dedicated Edit tool or a separate approval, take that path and run the test immediately afterward. Preserve stdout, stderr and the exit status.

For example, from the Git root in Claude's Bash tool, substitute the actual unified patch and the project's test command:

```sh
set -e
git apply --recount - <<'PATCH'
<unified patch>
PATCH
checkpoint_status=0
if [ -n "${MYHARNESS_NATIVE_TASK:-}" ]; then
  python3 "$CLAUDE_PLUGIN_ROOT/scripts/native_events.py" edit-hook || checkpoint_status=$?
  if [ "$checkpoint_status" -ne 0 ]; then
    echo "Edit applied. Checkpoint notification failed. Check native status before acceptance." >&2
  fi
fi
python3 -B -m unittest discover
exit "$checkpoint_status"
```


An existing failing regression test can supply the initial observation. For a documentation or formatting edit, pair it with the relevant repository check.

At the checkpoint, have the operator or external runner execute the packaged verifier against the candidate. Resolve the plugin root two directories above this skill directory. The operator owns the contract, image, installed verifier and evidence directory outside the writer's checkout.

```sh
python3 "$PLUGIN_ROOT/scripts/native_verify.py" --workspace "$CANDIDATE" --contract "$CONTRACT" --image "$IMAGE_ID"
```

Return the JSON receipt to this same conversation. On FAIL, use the expected and observed behavior to repair the candidate and repeat. On ERROR, resolve the infrastructure problem. On STALE, take a fresh snapshot. PASS covers only the declared service sources and contract. Keep the receipts and delivered tests with the handoff. Release and governed acceptance use their existing approval procedures.

## Adaptive interview and resume

Use the packaged `$PLUGIN_ROOT/scripts/harness` from the task repository. Reuse its Harness task ID or create one with `harness start "<owner request>"`. Inspect the relevant code and compare the requested outcome with the owner's current scope and permission. For a discovery-heavy request, use the Harness interview in this conversation (questions only for what is unclear; `harness interview walk` only when the owner asks for a full interview; the dashboard only on the owner's request). Attached planning sessions retain their owner-only workflow.

Use `harness native open TASK --scope S --authorization A --example E --next-action N`. Supply the owner's actual scope and authorization, an observable example, and the next action. Cite relevant dirty inputs with repeatable `--input FILE`. For a fully specified request, start work on READY. Treat a reversible implementation choice as an assumption and label it in `--progress`.

If different answers would change behavior or acceptance, add one `--question Q`. Use the original question text for accepted interview answers and repeat `--decision DEC-ID` for applicable task-bound decisions. Check their scope. Import reviewed material through the existing context import and review-package approval path. An unresolved conflict produces ASK. For permission, or a required sign-off, always use `--kind authority --question Q` and wait for an explicit owner response. An ASK names the single pending_question. Ask it once in the current conversation. Record the actual reply with `native answer TASK --scope S --authorization A --expect ID --answer TEXT --source OWNER_MESSAGE`. Authority answers additionally require `--permission allow|deny`. HOLD stops dependent work.

On resume use `native resume TASK --scope S --authorization A` with the current owner instructions. On STALE, inspect the changes and open a replacement with `--expect ID`, restating applicable material questions and inputs. Use the same version check for progress updates. Record last verified behavior, receipt reference, outstanding failures and next action at handoff. A checkpoint helps the writer recover context. Existing access controls, protected acceptance, and mandatory approvals still apply.

## Shadow check selection

For a frozen Git candidate, an operator can compare predicted gates with the complete HTTP contract on both hosts. Run from a trusted plugin installation.

```sh
python3 "$PLUGIN_ROOT/scripts/native_shadow.py" --repo "$CANDIDATE" --base "$BASE_COMMIT" \
  --candidate "$CANDIDATE_COMMIT" --contract "$CONTRACT" --image "$IMAGE_ID"
```

Use full commit IDs. The runner reads committed blobs, so uncommitted edits require the ordinary working-copy verifier. The external contract may include a `shadow` object with `roots` mapping every scenario to its component source files, `always` listing mandatory scenarios, and `external` listing Python module roots supplied by the pinned image. Map shared startup behavior to every dependent scenario. Unsupported or unmapped changes select the full contract. The runner executes all scenarios once. A full-reference failure fails the audit. If a changed input was absent from the staged service, a passing reference yields INCOMPLETE (exit 4). Include the input in the contract before interpreting coverage. Inspect `missed_failing_gates` before using any estimate of work that could be omitted. Repository CI and approval requirements still apply.

## Events and independent review

For a coverage-triggered assignment, keep the active conversation as the writer. Once its changes are frozen, the operator runs the mandatory checks on that commit with the following command. Supply the preselected review provider to allow a single independent assessment of uncovered requirements. Omitting the provider leaves any review obligation open.

```sh
python3 "$PLUGIN_ROOT/scripts/native_events.py" finish --repo "$REPO" --task "$TASK" \
  --base "$BASE_COMMIT" --candidate "$CANDIDATE_COMMIT" --contract "$CONTRACT" \
  --image "$IMAGE_ID" --provider codex-cli
```

Exit zero carries the approval receipt. On a check failure or blocking review, give the failure to the active writer, freeze the corrected output and repeat. Keep operator-owned repository checks in force.

The external runner can schedule a frozen checkpoint on either host. For a terminal-only operator, run

```sh
python3 "$PLUGIN_ROOT/scripts/native_events.py" enqueue --repo "$REPO" --task "$TASK" \
  --base "$BASE_COMMIT" --candidate "$CANDIDATE_COMMIT" --contract "$CONTRACT" --image "$IMAGE_ID"
```

The operator owns the state directory outside the writer checkout and the trusted contract. Its optional `review_paths` array contains repository-relative glob patterns that require independent review. An operator can add patterns with repeatable `--review-path`. Set `MYHARNESS_NATIVE_TASK` for the relevant conversation if session notices are wanted. Each host's SessionStart hook announces a new receipt once. Claude's edit hook invalidates the old generation. With no hook, use `status --repo "$REPO" --task "$TASK"` to check the actual HEAD and working tree. A dirty checkout or a different commit makes a successful result stale. For Python verification in the writer checkout, use `python3 -B -m unittest discover` or set `PYTHONDONTWRITEBYTECODE=1` in the test process so imports do not create untracked bytecode during a checkpoint. Notifications contain no approval or source content.

One worker per task executes at most 32 scenarios per checkpoint. A replacement cancels remaining scenarios at the next scenario boundary. An in-flight scenario can finish within its verifier timeout. `cancel --expect GENERATION` stops a generation; `work` recovers the latest queued or interrupted verification. Superseded receipts cannot replace newer work.

For coverage-triggered review, set `pytest_gate.important_requirements` to an operator-owned object mapping each important requirement to the exact pytest node IDs that exercise it (relative to the pinned suite directory). Include parameter IDs when applicable. An empty list declares a known test gap. Keep this policy separate from fixed review counts and path-based obligations.

A failed mandatory check sends the candidate back to the same writer. After all checks pass, the checkpoint compares the mapping with the tests that actually passed. Complete coverage permits immediate workload approval. One independent review covers all remaining requirements together. Supply the complete important requirement list, including any untested requirements, before the writer starts. The mapping is a semantic judgment by the operator. Test names alone cannot determine what a test proves.

For a fixed review policy, the external contract can set `required_reviews` to 0, 1 or 2 and supply `review_requirements` for the specialist. Existing path-based review obligations also apply. When status reports REVIEW_REQUIRED, run `review --repo "$REPO" --task "$TASK" --expect GENERATION --provider PROVIDER`. Each specialist receives the external expectations and bounded source from the two commits. Choose `codex-cli` for a fresh read-only, tool-free review using signed-in Codex, `codex` for the tool-free OpenAI Responses API, or `claude` for the minimal Claude CLI. A block requires a repair. An unavailable reviewer leaves the obligation open. Two Codex CLI passes require distinct sessions.

For a service with an operator-owned pytest suite, the contract can also declare `pytest_gate.files`, a mapping of repository paths in one test directory to their SHA-256 digests, and `pytest_gate.expected_passes`, the exact positive pass count. Include fixture data alongside the test files and supply an image with pytest and the service dependencies. The checkpoint checks the pinned files at both commits, then runs the suite against the frozen candidate. A failure, skip or count mismatch blocks acceptance. Use the Git checkpoint for these contracts.

For an asynchronously enqueued checkpoint, after the worker completes and all required reviews pass, run `accept --repo "$REPO" --task "$TASK" --expect GENERATION`. This returns an approval receipt for the native workload against the exact operator contract, image and clean commit. Deployment and governed acceptance still use their existing sign-off procedures.

## Optional Knowledge pilot

For either direct or native work, use the same authorized repository and task. Knowledge is off unless the operator has explicitly indexed it. `harness knowledge refresh TASK --commit HEAD` opts into cold indexing. `harness knowledge native-packet TASK "specific question"` returns bounded, directly cited assertions. The packet rechecks the commit and cited working files and reports conflicts or missing evidence. Read the indicated source before acting. Existing `knowledge consumers` can trace module or endpoint consumers when authorized code facts are available. Keep Knowledge off for a fresh independent reviewer unless a governed review packet explicitly grants access. Never put hidden tests or the unseen maintenance request into a writer's index.

## Rollout

An explicit native pilot can run on a supported fixture. For default selection use `native_events.py route --provider codex|claude --workload local|multi-component|security-sensitive|long-running`. Follow the existing workflow for every unqualified combination. The rollout record and the external verifier cannot grant deployment permission or waive required CI.
