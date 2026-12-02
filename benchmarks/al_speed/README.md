# AL speed and token benchmark (#184)

Measures how long a real AL run takes and what it costs, and proves review still catches a known
defect. Every change made for #184 is measured against the baseline recorded here. The design is
in `docs/superpowers/specs/2026-11-28-al-speed-and-tokens-design.md`.

**Each run uses real models**, through the installed Claude Code and the globally installed AL, and
costs roughly $10–15 in cost-weighted tokens.

## The two runs

- **`e2e`**: builds the inventory service in `task/spec.md` from an empty repository through `/al`.
  Afterwards the hidden acceptance tests in `hidden/` run against the delivered code; the agents
  never see them. The spec is designed so that naive code gets booleans, huge numbers, non-JSON
  bodies and decimal places wrong.
- **`probe`**: a fixed branch adds `PATCH /items/<id>/quantity` with one planted defect: a JSON
  boolean is accepted as the delta, because `bool` is an `int` in Python. The branch's own tests
  pass; two hidden tests fail. `/al` reviews the branch as a whole-MR review. The probe passes when
  the first review round raises the defect as a blocking finding.

`reference/` is a correct solution. It proves the hidden tests can be satisfied, and the probe's
base and candidate are derived from it.

The inventory quality grade runs the delivered suite unchanged on the clean implementation and under three public-API mutations. Each mutation preserves the success response while omitting the selected update, changing another record, or doing both. A separate hidden case establishes that the mutation is observable. A passing grade requires a delivered assertion to fail under each activated mutation. This applies equally to direct, LIGHT and full runs. Historical reports predate this grade.

## Running

```sh
python benchmarks/al_speed/bench.py run e2e   --label baseline
python benchmarks/al_speed/bench.py run probe --label baseline
python benchmarks/al_speed/bench.py rescore benchmarks/al_speed/results/e2e-baseline.json   # re-measure a kept run
python benchmarks/al_speed/bench.py compare benchmarks/al_speed/results/e2e-baseline.json benchmarks/al_speed/results/e2e-part-b.json
```

`--keep` keeps the throwaway repository. Reports go to `results/` (git-ignored: they hold local
paths); post the numbers on #184.

## What a report holds

- **Wall time and AL phases:** total wall time, plus AL's own per-phase seconds (repeated phases are
  summed), review rounds and corrections.
- **Tokens:** for the supervisor (the session that drives AL) and for each subagent, read from the
  session transcripts and counted once per model call. They are split into uncached input, cache
  writes, cache reads and output, plus a cost-weighted USD total at published prices, with cache
  writes priced by lifetime. The CLI's own `total_cost_usd` is recorded alongside.
- **Refusals:** the AL refusals (`al_state: …`) the supervisor received.
- **Outcome:** the hidden-test result for `e2e`, or the probe verdict with the matching finding text.

## Tests

```sh
uv run --no-project --with pytest --with flask python -m pytest benchmarks/al_speed/tests -q -c /dev/null
PYTHONPATH=benchmarks/al_speed/reference uv run --no-project --with pytest --with flask \
  python -m pytest benchmarks/al_speed/hidden -q -c /dev/null
```

## Frozen build and unseen maintenance (#223)

Run the initial task in separate direct and AL sessions on the same empty seed. Freeze both
deliveries (retain a stopped or empty delivery with an explicit commit) before revealing the identical maintenance request in fresh sessions. Retain the
elapsed time, usage of the supervisor and descendants, retries and admission outcome for each
delivery, including stopped runs. Keep operator prompts and grading files outside the writer
checkouts. The checked-in transfer request is a replay fixture. Reserve fresh variants outside
writer access for future blind trials.

For the retained inventory layout, each repository has a single initial delivery commit tagged
`initial` and a subsequent `maintenance` revision. Use the same Python environment with Flask and
pytest installed. The command writes four independent reports to a new directory.

```sh
python benchmarks/al_speed/maintenance/replay.py --direct /path/to/direct \
  --al /path/to/al --out /path/to/new-results
```

The grader requires both selected revisions for each arm. Keep a phase that never ran in the operator records; it has no frozen revision to grade. The grader checks a common seed tree and each arm's ancestry. It reads committed blobs, including
files marked export-ignore, and creates a fresh copy for every check. Each fault has a healthy
control and an independent witness on the mutated service. A kill additionally requires a green
delivered suite with neutral instrumentation and a failing delivered assertion with the fault
active. The private rename is comparable only when the external contract stays green. The
records include list latency and eight-client write throughput. These measure the application.

On the November 30 frozen pair, both initial suites detected three of four mutations and missed
the wrong-item update. Both maintenance suites detected all seven. All 78 independent maintenance
cases passed after renaming a private lock import. Four of the AL-delivered tests failed after the
rename and the direct suite remained green. Both build and maintenance arms completed 320 writes
with the expected final stock. The initial LIGHT run stopped with blockers. Its implementation
still received the same external grading. [Recorded outcomes, costs and application samples](maintenance/measured.json)
