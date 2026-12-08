# myharness

Harness implements a request with independent verification, at under twice the cost of using the
model directly, and with a clearly better result.

`/harness <request>` in Claude Code or Codex records the request, asks only what would change what
gets built, and then runs the whole change in code:

- One writer finds the cause first and makes the smallest change there. It ends with a CHANGE
  block: the cause (or place), the owner, the change and the code it reuses.
- Harness runs the tests on a frozen copy. Model-free slop and risk checks hand their finds to the
  review as questions, not findings.
- One review on a different model asks about the cause, what to remove, the requirement and the
  risks.
- Findings go back to the same writer (2 rounds by default). A round of removals only is not
  reviewed again. It is skipped, with the candidates listed, when it would take the run past its
  own time budget. If it breaks the tests or grows the change, the result gives a restore line.
- The result gives the size as `+added/-removed` lines. Mutants run only with `--mutants`.

A governed context graph gives the writer and the reviewer the cited code, tests, decisions and
past findings that matter.

- Plugin and usage: [plugins/myharness/README.md](plugins/myharness/README.md)
- The 2× gate: [benchmarks/gate/README.md](benchmarks/gate/README.md)
- Plan and status: [docs/refactor/PLAN.md](docs/refactor/PLAN.md)

## Development

```sh
uv sync
uv run pytest -q tests
python3 scripts/build_plugin.py   # refresh the vendored copy after changing harness/
```
