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
