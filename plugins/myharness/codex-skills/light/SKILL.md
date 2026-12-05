---
name: light
description: Implement a small, agreed service change with one signed-in writer, pinned host checks and a fresh independent reviewer. Reuse the same writer for a correction.
---

# LIGHT

Use LIGHT for a local service change with an accepted specification and a known implementation path. If state ownership, durability or timing matters, establish which component owns the operation and when it has enough information to act. Resolve material scope choices with the owner before launching a writer. Use STANDARD for work requiring a plan and COMPLEX for work requiring a new algorithm, invariant or protocol design.

Once the task qualifies for LIGHT, send the agreed change directly to the writer. For maintainability, identify the existing owner of the behavior and check whether the change duplicates a rule another caller must keep in sync. For test quality, name a plausible regression and the assertion that would catch it. When a change promises better scalability, compare it with the original implementation at the same concurrency and workload. Report the measured difference and any uncertainty. Choose the checks that apply to the change.

Use the installed plugin's `scripts/light.py work` entry point. The host launches the writer and reviewer. The task requires a clean branch, the full accepted base commit, an external specification, an operator-owned verifier contract and a pinned Docker image. Bind the actual mandatory checks to that contract. When the specified input domain exceeds a parser or conversion limit, include an HTTP case across that boundary with the expected status. Use `raw_json` when client-side serialization would reject or change the value. A step with `"json_error_field": "error"` requires a JSON object containing only that field with a nonblank string. Check persisted state after a rejected write. For Python services, `delivered_pytest` names a candidate test directory; declare all its tracked files in `sources`. Keep external acceptance checks separate from the writer's tests. The contract must specify `required_reviews: 1`. When the task specifies a local Python interpreter, pass `--pytest-python /absolute/venv/bin/python`. The host runs the declared suite on a frozen candidate snapshot and records the working directory, selected suite, interpreter argv and exit. It uses sandbox-exec on macOS or bubblewrap on Linux. Limit `--writer-path` to the files the owner has authorized.

```sh
python3 "$PLUGIN/scripts/light.py" work --session "$TASK_ID" --platform "$HOST" \
  --repository "$REPO" --base "$BASE" --spec "$SPEC" --contract "$CONTRACT" \
  --image "$IMAGE" --writer-path "$SOURCE_FILE" --writer-path "$TEST_FILE"
```

For each input-selected write role, identify two different keys exercised by deterministic successes. Read back the selected records and unchanged bystanders. For operations sharing an atomicity boundary, require a regression that forces contention and fails when the operation loses that guarantee. The review packet pairs the operator's HTTP scenarios with their results and lists the delivered pytest node IDs observed passing. Cite the applicable scenario or test ID for an execution claim. Codex writer receipts may identify the Python executable and pytest arguments observed before capture. The independent verifier records its own Python version and pinned image for the captured candidate. A false `delivered_checks_complete` means the receipt omitted some IDs to fit the packet budget.

For a Python POST handler updating a named mapping under a named lock, an operator can add `"lock_scope": {"source": "inventory/__init__.py", "post": "/transfers", "mapping": "items", "lock": "lock"}` to a contract with `delivered_pytest`. The host tests copies that release the lock after acquisition, before the mapping writes, and before the last write. Each variant needs a failing assertion from a test that passed on the normalized control. Unsupported code shapes leave the gate unsatisfied. For unbounded numeric lookup IDs, exercise the raw wire form and validate identity and all fields before bounded conversion or lookup.

The host commits only scoped changes to the task branch. It runs the contract on that candidate. A reviewer receives the accepted requirements, changed code and host evidence. A failed check or blocking finding goes to the original writer, followed by checks and a fresh independent review. A second block returns to the owner. For an interrupted run, repeat the same command with the original inputs. Inspect a pending native launch or interrupted Git publication if recovery cannot establish completion. Report the exact final status, candidate, measured usage and any unavailable evidence.
