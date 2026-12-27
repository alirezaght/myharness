# myharness

Harness implements a request with independent verification, at under twice the cost of using the
model directly, and with a clearly better result.

`/harness <request>` in **Claude Code**, **Codex**, **Antigravity (`agy`)**, or **Gemini CLI (`gemini`)**
records the request as a task. The host uses the [interview before a run](#interview-before-a-run)
to clarify open choices before handing the task to `harness run`.

Harness also [learns from earlier tasks and proposes rule changes](#self-improvement).

## Interview before a run

Ask for an interview in your request.

> Interview me before you run Harness. Add a CSV export to the orders table that respects the current filters.

The host reads supplied context, investigates the relevant code and ownership so it never asks
facts the codebase already settles, and checks real scenarios from first principles. Harmless
naming and layout conventions are followed silently, while flawed existing patterns or workarounds
are questioned rather than copied. When a choice changes what users see or locks in a design,
ownership, or boundary trade-off, the host asks one trajectory-shaping question at a time—naming
the core principle at stake, the cost of the status quo, and a clear recommendation.

> Export all 230 matching orders (recommended) or only the 20 visible rows?

The host waits for your answers and appends each question, decision, and cut alternative to the
same task with `harness amend`. `harness run` passes the original request and any recorded answers
to the writer and to the reviewer when review is available.

When a run ends with findings still open, accept the change, clarify the request and rerun, or send
the findings to the same writer for one more round with `harness run <task> --continue`. You can ask again while findings are open.

## How Harness runs a task

```mermaid
---
config:
  flowchart:
    nodeSpacing: 14
    rankSpacing: 34
    padding: 8
---
flowchart TD
    request["Record request<br/>and check context"] --> gap{"Any open choices?"}
    gap -->|Yes| ask(["Host interview<br/>Ask one question"])
    ask -->|Your answer| amend["harness amend<br/>Save question and answer"]
    amend --> gap
    gap ---->|No| run["harness run<br/>Load the original request<br/>and any recorded answers"]
    run -.-> guide["Writer brief<br/>with graph context"]
    run -.-> packet
    guide --> writer(["Model · Writer"])
    writer --> capture["Capture changes in Git"]

    slop["Slop"]
    risk["Security and<br/>scalability"]
    boundaries["Module<br/>boundaries"]
    coordination["Coordination"]
    quality["Test<br/>quality"]
    capture --> slop & risk & boundaries & coordination & quality
    slop & risk & boundaries & coordination & quality --> packet["Review packet<br/>Diff, graph context<br/>and cited questions"]
    packet --> reviewer(["Model · Reviewer<br/>when available"])

    capture --> tests["Scoped tests<br/>on a frozen copy"]
    tests -->|Pass + opt-in| mutants["Mutation tests"]
    reviewer -->|Verdict and findings| decide{"Executor<br/>Another round?"}
    tests -->|Test results| decide
    mutants -->|Mutation results| decide
    decide -->|Revise| writer
    decide -->|Finish| report["Report and save findings"]
```

Rounded nodes mark model calls. The dotted arrows show how the original request and any
interview answers reach both the writer’s brief and the reviewer’s packet.
The five static checks look for signals in the captured change. Their cited questions join the
diff and graph context in the packet for the independent, tool-free reviewer. Scoped tests use a
frozen copy of the capture and run alongside review when both are available. With `--mutants`,
passing tests trigger mutation testing. The executor uses test and mutation results along with
any review verdict and findings. It sends actionable findings, and the concerns the reviewer
could not verify, to the same writer when a correction round remains, or reports the outcome and
saves findings, including any gaps in verification.

In Birgitta Böckeler's terms, the brief provides *feedforward* guidance and verification
provides *feedback* on the captured change. Harness code does the computational work of
gathering evidence and running checks. The models do inferential work such as choosing a fix
or judging its risks.
[Harness engineering for coding agent users](https://martinfowler.com/articles/harness-engineering.html)

## How the context graph feeds a run

```mermaid
flowchart TD
    snapshot["Code and tests<br/>at a Git revision"] --> contextGraph["Context graph<br/>Imports, calls, test links"]
    lessons["Prior decisions<br/>and findings"] --> memory["Task memory<br/>by file and package"]
    contextGraph --> selectContext["Select related evidence"]
    memory --> selectContext
    selectContext --> initial["Request at start<br/>plus Git co-changes"]
    selectContext --> captured["Diff at review<br/>plus callers and helpers"]
    initial -->|Cited packet| writer(["Model · Writer"])
    captured -->|Cited packet| reviewer(["Model · Reviewer"])
```

Harness builds the graph and ranks related evidence in code. For the writer, it matches the
request against the starting snapshot, follows calls in both directions, and adds Git co-change
history. For review, it starts from changed lines and uses the latest capture to find unchanged
helpers, callers, and shared state. Each role gets a separate, bounded text packet with source
citations, which can include sibling conventions, inferred test links, and relevant task memory.
Memory also keeps the test command that passed: until the package's manifest or lock files change,
later writers see it, and Harness runs it when a writer reports no usable command.
This repository-specific retrieval aligns with Joshua Noble's description at IBM of following
and ranking connections to turn related nodes into prompt context.
[What is a context graph?](https://www.ibm.com/think/topics/context-graph)

For example, a request to reject quantity adjustments above 10 leads the writer packet to
cite the `adjust` handler, its `_quantity` validator and two tests, `test_adjust_route` and
`test_quantity_bounds`. [Context tests](tests/test_core_context.py)

Static checks reuse the graph, and `--mutants` can use its test links to target mutation tests.
Harness parses Python with `ast` and uses tree-sitter for TypeScript, JavaScript, and Go when
installed, with a regex fallback.

## Self-improvement

Harness uses feedback within each run and learns across runs through task memory and on-demand
rule proposals. These features map to Nixon Kurian's levels.
[The Levels of Self-Improving Agent Harnesses](https://medium.com/@nixonkurian.nk/the-levels-of-self-improving-agent-harnesses-34dbac7ed10e)

| Level | What Harness does |
| --- | --- |
| 1 · Within a run | Sends actionable findings back to the same writer if a correction round remains. |
| 2 · Across tasks | Saves clarifications, decisions, and findings from captured changes for later tasks on the same file or package. Recalled entries indicate when the file has changed. Each write prunes the memory to a cap per file and per repository, resolved findings first; the developer's decisions are kept. |
| 3 · Harness changes (partial) | Runs `harness evolve` offline in code to mine recurring reviewer findings and static checks with low reviewer agreement. It replays candidate regex checks on captured diffs of tasks they were not mined from and records proposals. |

`harness evolve` reports whether changes were kept, edited, reverted, or left uncommitted.
It proposes changes to repository rules (`.myharness/rules.json` or `AGENTS.md`) or core checks.
A candidate check is mined from the older two thirds of its tasks and must hit at least half of the
newer third it has not seen. A candidate without enough evidence is reported as `needs_evidence`
and gets no branch, and a checklist line, which has no pattern to replay, is recorded as recurrence
only. Each proposal and learned rule carries the tasks it came from and a review date 90 days later;
the report lists learned rules that are past that date, undated, or rarely agreed with by the
reviewer. Kurian's full Level 3 also autonomously adopts successful rewrites. Harness runs its
benchmark separately, and a person reviews and decides which proposals to adopt. The self-evolve design credits Böckeler's steering loop, where recurring problems
guide improvements to a harness's guides and checks.
[Self-evolve design](docs/superpowers/specs/2026-12-08-self-evolve-design.md)

In the evolve test, repeated findings about `raw_sql` without a tenant filter lead to a
proposed repository check. Replay finds the pattern in the two flagged diffs it was mined from and
in the held-out third one, and finds no matches in the two clean diffs.
[Evolve test](tests/test_core_tier4.py)

```sh
harness evolve --report            # Show outcomes, candidates and rules to review
harness evolve --propose           # Evaluate candidates and record proposals
harness evolve --propose --branch  # Also create review branches for eligible repo proposals
```

`harness stats [--all] [--since DAYS] [--from-version X.Y.Z] [--before-version X.Y.Z] [--json]` reads the recorded runs back, read-only: runs by
status, note codes, review coverage, rounds, token and time use, signals, outcomes, memory rows by
kind, and runs by Harness version and host. It prints codes, counts and rates only, never request
or finding text. `--from-version X.Y.Z` keeps the runs of that Harness version and newer, and
`--before-version X.Y.Z` those older than it (with the runs that name no version), so what a
release changed can be read on each side of it; the memory rows are not runs and are not filtered.

## Run details

- **Cause-first writer:** One least-privilege writer finds the cause first and makes the smallest
  change there, reusing existing code and keeping responsibilities cohesive within existing module
  boundaries (pragmatic SOLID, no speculative abstractions; repo-specific methodologies stay in
  the repository's own `AGENTS.md` / `CLAUDE.md`). It ends with a `CHANGE` block: the cause (or
  place), the owner, the change and the code it reuses. When the request states a rule that must
  hold wherever something is kept, the smallest change is the one under which the rule holds at
  every such place: the writer lists those places before editing and reports them under
  `PLACES`, which the reviewer sees.
- **Scoped checks & model-free signals:** Harness captures the change on a private Git ref (never
  rewriting your checkout) and runs scoped tests on a frozen copy (linking top-level and nested
  `node_modules`/`.venv`, classifying missing test tooling as advisory). The copy is a throwaway
  Git repository at the captured commit, so checks that ask Git work and nothing they write
  reaches your repository. A failing check is run once on the base commit: a failure that occurs
  there the same way is a note, and only failing tests the base does not have go to the writer.
  Model-free checks hand cited questions—not hard blocks—to the reviewer:
  - **Slop:** unused/single-use helpers, new layers, near-duplicate logic, speculative locks,
    broad catches, and format-only edits.
  - **Security & scalability:** injection, TLS off, secret literals, missing sibling auth guards,
    unsafe deserialization, path traversal, XSS, weak auth crypto, loop-nested I/O (N+1),
    unbounded reads, and I/O held inside locks or transactions.
  - **Module boundaries & coordination:** new import cycles, reversed package dependency
    directions, cross-module private imports, mixed I/O in pure modules, and coordination patches.
  - **Static test quality:** assertion-less, mock-only, or self-mocking tests, and untested
    concurrency primitives.
- **Safety floor:** Where an OS sandbox can start, check commands cannot read credential folders
  such as `~/.ssh` and `~/.aws`. `MYHARNESS_TEST_SANDBOX=1` also denies non-loopback network, and
  `0` turns the sandbox off. The notes `checks_sandbox_unavailable` and `checks_sandbox_denied`
  report a sandbox that could not start and a check it refused; neither stops a run. Repository
  and tool text reaches the models in blocks marked as data, not instructions.
- **Reviewer selection** defaults to the writer’s host with a separate reviewer model.
  Use `--host codex --reviewer-host claude` for a Codex writer and a Claude reviewer.
  See [reviewer isolation](docs/reviewers.md) for each host’s controls and limits.
- **Independent tool-less review:** One fresh reviewer on a different model asks about the cause,
  what to remove, requirements (including invented restrictions), and risks. Large diffs are
  prioritized production-first and split into parallel batches; round-2 re-reviews send only the
  correction delta and whole-change summary; broken Python syntax fast-fails before spending a
  review call. When the reviewer lists code it could not see, Harness reads that code from the
  capture, shows it once, and takes the answer as the final verdict. A moved file costs only its
  edits. When a diff would otherwise be cut, the unchanged text of lines over 2,000 characters
  (minified bundles, inlined assets) is left out and the note `review_long_lines` says so;
  nothing that changed is left out. A diff that is still too large is cut, and the note
  `review_partial` keeps the run from ending approved.
- **Bounded corrections & cuts:** The default budget is two rounds total, including the initial
  write. A correction round carries the reviewer's findings and up to eight concerns it could not
  verify that name code the change touches; the writer checks each and fixes the ones that hold
  (`review_unverified_forwarded`). Amended re-runs preserve the task's original base snapshot.
  A removal-only round skips re-review and must not grow the change or break tests (on
  `cut_failed`, the result gives a restore line).
- **Results & opt-in mutants:** The result reports `+added/-removed` lines, test status, review
  verdict, and per-category token usage (`input`, `cache_write`, `cache_read`, `output`). Fast
  worker-reused, test-targeted mutation testing runs when asked (`--mutants`).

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
python3 benchmarks/gate/eval_detectors.py --check  # detectors against each task's expect.json
```
