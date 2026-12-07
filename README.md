# myharness

Harness implements a request with independent verification, at under twice the cost of using the
model directly, and with a clearly better result.

`/harness <request>` in Claude Code or Codex records the request, asks only what would change what
gets built, and then runs the whole change in code: one writer implements it with tests; Harness
runs the tests on a frozen copy (diff-targeted mutants too, only with `harness run --mutants`) and
asks a fresh reviewer on a different model; findings go back to the same writer for one
correction (2 rounds by default). A governed context graph
gives the writer and the reviewer the cited code, tests, decisions and past findings that matter.

- Plugin and usage: [plugins/myharness/README.md](plugins/myharness/README.md)
- The 2× gate: [benchmarks/gate/README.md](benchmarks/gate/README.md)
- Plan and status: [docs/refactor/PLAN.md](docs/refactor/PLAN.md)

## Development

```sh
uv sync
uv run pytest -q tests
python3 scripts/build_plugin.py   # refresh the vendored copy after changing harness/
```
