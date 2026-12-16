# myharness

Harness implements a request with independent verification, at under twice the cost of using the
model directly, and with a clearly better result.

`/harness <request>` in **Claude Code**, **Codex**, **Antigravity (`agy`)**, or **Gemini CLI (`gemini`)**
records the request, asks only what would change what gets built, and then runs the whole change in code:

- **Cause-first writer:** One least-privilege writer finds the cause first and makes the smallest
  change there, reusing existing code and keeping responsibilities cohesive within existing module
  boundaries (pragmatic SOLID, no speculative abstractions; repo-specific methodologies stay in
  the repository's own `AGENTS.md` / `CLAUDE.md`). It ends with a `CHANGE` block: the cause (or
  place), the owner, the change and the code it reuses.
- **Scoped checks & model-free signals:** Harness captures the change on a private Git ref (never
  rewriting your checkout) and runs scoped tests on a frozen copy (linking top-level and nested
  `node_modules`/`.venv`, classifying missing test tooling or untouched pre-existing base failures
  as advisory). Model-free checks hand cited questions—not hard blocks—to the reviewer:
  - **Slop:** unused/single-use helpers, new layers, near-duplicate logic, speculative locks,
    broad catches, and format-only edits.
  - **Security & scalability:** injection, TLS off, secret literals, missing sibling auth guards,
    unsafe deserialization, path traversal, XSS, weak auth crypto, loop-nested I/O (N+1),
    unbounded reads, and I/O held inside locks or transactions.
  - **Module boundaries & coordination:** new import cycles, reversed package dependency
    directions, cross-module private imports, mixed I/O in pure modules, and coordination patches.
  - **Static test quality:** assertion-less, mock-only, or self-mocking tests, and untested
    concurrency primitives.
- **Review availability** depends on the [reviewer isolation matrix](docs/reviewers.md).
  Codex, Gemini CLI and Antigravity writers can use a Claude reviewer with
  `--reviewer-host claude`. Without a packet-only adapter the change is left for review.
- **Independent tool-less review:** One fresh reviewer on a different model asks about the cause,
  what to remove, requirements (including invented restrictions), and risks. Large diffs are
  prioritized production-first and split into parallel batches; round-2 re-reviews send only the
  correction delta and whole-change summary; broken Python syntax fast-fails before spending a
  review call.
- **Bounded corrections & cuts:** Findings return to the same writer (2 rounds by default; amended
  re-runs preserve the task's original base snapshot). A removal-only round is not reviewed again
  and must not grow the change or break tests (on `cut_failed`, the result gives a restore line).
- **Results & opt-in mutants:** The result reports `+added/-removed` lines, test status, review
  verdict, and per-category token usage (`input`, `cache_write`, `cache_read`, `output`). Fast
  worker-reused, test-targeted mutation testing runs when asked (`--mutants`).

A governed, import-aware **context graph** gives the writer and reviewer cited code, sibling
conventions, tests, decisions, and file/package-level memory from earlier tasks—all built in code
with zero model calls (with an optional `tree-sitter` AST backend for TypeScript/JavaScript/Go
when installed, cleanly falling back to stdlib Python `ast` + regexes). `harness evolve` mines
recurring findings, rule agreement rates, and developer keep/edit/revert outcomes offline, replays
candidate rules against captured diffs, and proposes repo-local (`.myharness/rules.json` /
`AGENTS.md`) or core rules for human approval.

## How Harness runs a task

```mermaid
flowchart TD
    plugin["Plugin hook or command"] -->|Records the request| intake["Harness task"]
    intake -->|Plugin clarifies if needed| run["harness run"]
    run --> writer["Cause-first writer"]
    context_graph["Context graph"] -.->|Starting snapshot packet| writer
    writer --> capture["Capture change on a private Git ref"]
    capture -->|If a test command is available| checks["Scoped checks on a frozen copy"]
    capture -->|Diff and static signals if review runs| reviewer["Independent tool-less review"]
    context_graph -.->|Captured revision packet| reviewer
    checks -->|Test results and optional mutants| results["Harness evaluates the round"]
    reviewer -->|Verdict and findings| results
    capture -.->|Skipped verification| results
    results -->|Actionable findings and a round remains| writer
    results -->|When the run ends| report["Final report with verification status and open findings"]
    capture -->|No change or blocked input| report
```

Context packets are optional. Scoped checks and review can run in parallel. Harness skips review
during removal-only rounds, when an isolated reviewer is unavailable, or when changed Python has
a syntax error and another round remains.

## Links

- Plugin install & usage: [plugins/myharness/README.md](plugins/myharness/README.md)
- The 2× benchmark gate: [benchmarks/gate/README.md](benchmarks/gate/README.md)
- Plan and status log: [docs/refactor/PLAN.md](docs/refactor/PLAN.md)

## Development

```sh
uv sync
uv run pytest -q tests
uv run ruff check harness tests scripts benchmarks/gate
python3 scripts/build_plugin.py            # refresh vendored plugin after changing harness/
python3 scripts/build_plugin.py --check    # verify vendored plugin & manifests match
python3 benchmarks/gate/eval_detectors.py  # fast offline check across benchmark variants
```
