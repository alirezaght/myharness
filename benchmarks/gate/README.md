# Benchmark gate (#303)

The release gate for Harness. It compares plain direct use of the model with `/harness`, run through
the real entry point, on reference tasks with external graders.

```sh
python3 benchmarks/gate/gate.py run --task inventory --out /tmp/gate-run
python3 benchmarks/gate/gate.py report /tmp/gate-run
```

Add `--direct-from DIR` to rerun only the harness arm against an earlier direct arm.

## Measured

- **Direct:** one host session given the spec, and nothing else. This is the owner's denominator.
- **Harness:** `/myharness:harness <spec>`. It gets at most three fixed developer replies, sent only
  while no Harness result exists.
- **Environment:** both arms use the user's sign-in, model, effort and permission mode, and the
  plugin under test (`--plugin-dir`). Neither loads user instructions, user plugins or MCP servers.
- **Tokens:** every response of every session whose working directory is inside the arm. That
  includes subagents and the writer and reviewer processes Harness starts. Each response counts
  input, cache writes, cache reads and output, and is counted once by message id.
- **Time:** wall clock from the first prompt until the last turn ends.
- **Quality:** the task's external grader, run on the delivered commit inside a locked-down
  container. For `inventory`, three categories:
  - hidden acceptance tests;
  - eight wire probes past the decoder and conversion limits;
  - whether the delivered tests kill three lock-scope mutants (majority of three runs).

- **Slop:** for a task with a `reference` fix, `slop_score.py` counts on the delivered diff's
  non-test code, rename-aware: non-blank lines added, files touched, new files, new functions and
  classes, broad exception handlers, comment lines, and files touched outside the reference fix.
  Each is divided by the reference's own (at least 1) and the seven are averaged, so the reference
  fix scores 1.0 and lower is better. The grader counts with git and does not import Harness. If
  the reference no longer applies, the arm's `slop` is `None` and slop is not compared.

## Gate

Each task has a `role` in `task.json`:
- `compare` (the default): every grading category counts. `slop` is lower-is-better and decides
  only beyond 0.3, so one extra comment line never does. `cause` and `risk` are ordinary
  higher-is-better categories.
- `regression` (`inventory`): only `acceptance` counts. It must not get worse.

One run's verdict (`report`) is `better`, `equal` or `worse` (any compared category worse). Harness
passes the run when all of the following hold:
- it was not stopped;
- tokens are below 2× direct, and wall time is below 2× direct;
- for a `compare` task, it is clearly better: no category is worse and at least one is better. For
  a `regression` task, it is not worse.

The overall gate takes one run per task. Diagnostic runs are left out:

```sh
python3 benchmarks/gate/gate.py summary RUN_DIR...
```

It passes when Harness is clearly better on at least one task, worse on none, and within 2× on
every task.

## Early stop

The direct arm runs first. The harness arm is metered every 2 s and stopped as soon as it passes
2× direct tokens or 2× direct time. The arm still keeps its transcripts (`raw/`), the per-session
context growth (`contexts` in `arm.json`), the Harness result receipts and the grade of whatever it
delivered. From those you can see which stage spent the budget without running it again.
