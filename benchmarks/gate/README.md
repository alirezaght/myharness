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

## Gate

Harness passes when all of the following hold:
- it was not stopped;
- tokens are below 2× direct, and wall time is below 2× direct;
- its graded result is clearly better: no category is worse and at least one is better.

## Early stop

The direct arm runs first. The harness arm is metered every 2 s and stopped as soon as it passes
2× direct tokens or 2× direct time. The arm still keeps its transcripts (`raw/`), the per-session
context growth (`contexts` in `arm.json`), the Harness result receipts and the grade of whatever it
delivered. From those you can see which stage spent the budget without running it again.
