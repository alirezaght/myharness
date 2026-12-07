# Agent instructions

## Layout

- `harness/core/`: the code-driven Harness (intake, store, executor, checks, mutants, review,
  hosts, stops, context graph). `harness run` is the whole change in code.
- `plugins/myharness/`: the Claude Code and Codex plugin. `vendor/` is generated from `harness/`
  by `python3 scripts/build_plugin.py`; never edit it by hand.
- `benchmarks/gate/`: the 2× gate (Harness against one plain direct session on the same task).
- `docs/refactor/PLAN.md`: the refactoring plan and its status log.

## Verifying a change

```sh
uv run pytest -q tests
uv run ruff check harness tests scripts benchmarks/gate
python3 scripts/build_plugin.py --check
```

After changing anything under `harness/`, run `python3 scripts/build_plugin.py` so the vendored
copy matches, then the tests.

Report functional results separately from timing. Keep raw benchmark results.

## Testing standards

Prove observable behavior and meaningful outcomes, including failure and regression risks.
Understand production behavior first; avoid hollow existence or implementation-detail checks.
Tests that need a host use the fake `claude` executable in `tests/test_core_executor.py`; never
call a real model from a test.

## Rules for the product

- Stay generic: fix the general class of a reported bug, never special-case one repository's
  tools, layout or wording.
- Refuse only for real safety (stops.SAFETY). Everything else is reported, not blocked.
- Spawned agents get least privilege (`harness/core/hosts.py`): no user instructions, plugins,
  MCP servers or credentials; the reviewer gets no tools.
