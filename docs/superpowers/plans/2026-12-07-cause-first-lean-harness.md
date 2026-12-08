# Cause-first, lean Harness Implementation Plan

> **Superseded in part (owner, 2026-12-08):** 2× is a target the benchmark measures, never a stop. The loop's time budget (`BUDGET`, `CUT_ESTIMATE`, the skip rule), the gate's early stop and `--no-stop` were removed; see the spec's time target and `docs/refactor/PLAN.md`.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Harness delivers the smallest change that fixes the real cause and adds no security, scalability or cost risk, within 2× a plain session in tokens and wall time, and the benchmark measures exactly that.

**Architecture:** The writer gets a cause-first, reuse-first brief and reports a CHANGE block. A model-free slop check (new `harness/core/slop.py`, on the context graph), a model-free risk check (new `harness/core/risk.py`) and the existing coordination check run on each captured diff alongside the suite. One reviewer answers only cause, removal (maintainability included), requirement and risk questions. The four engineering qualities ride on the existing stages (gap check, brief, checks, review); no stage is added for them. At most one correction round follows: it's skipped when only removals remain and the run's own budget is spent. Mutation testing becomes opt-in. The gate adds a slop score against each task's reference fix, a no-regression role for `inventory`, an overall verdict across tasks, and new seeds where plain use tends to patch symptoms or add layers.

**Tech Stack:** Python 3.13+, pytest, ruff; git plumbing; `claude -p` / `codex` hosts (faked in tests); Docker for graders.

**Spec:** `docs/superpowers/specs/2026-12-07-cause-first-lean-harness-design.md` (commit 5f06d72).

## Global Constraints

- Build directly: never use myharness, /harness, work, light or AL. Work in `/Users/alirezaghiastabari/personal/myharness-refactor`, branch `claude/refactor-2x`.
- Models stay: Claude writer = user's default (Opus), reviewer = `fable`; Codex writer `gpt-6.2-sol` (medium), reviewer `gpt-6.2-astra`.
- 2× limit (`LIMIT = 2.0`) on tokens and wall time is not relaxed.
- Checks Harness cannot verify report, never block; only `stops.SAFETY` codes end a run early. Every new stop code goes in `harness/core/stops.py` CATALOGUE (the inventory test enforces it).
- Every check is a general rule: no repository- or task-specific cases.
- Maintainability, scalability, security and efficiency (performance and billing) are judged at the gap check, in the brief and in the review (owner, 2026-12-07); they add prompt lines and model-free signals, never a stage.
- Harness never rewrites the developer's checkout.
- After any change under `harness/`: `uv run python scripts/build_plugin.py`, then `git add` new files and build again, before `uv run pytest -q tests`.
- Lint: `uv run ruff check harness tests benchmarks` and `uv run ruff format --check harness tests benchmarks` clean.
- Commits end with `Refs #313` (and `#257` where the cause check is touched), never closing keywords, then `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Nothing is pushed.

## Review Focus

- A diff in a language the graph parses only line by line (TypeScript): the slop check still reports new files, broad catches and restating comments, and never raises → test in Task 1.
- A writer reply with no CHANGE block: the run continues; the reviewer packet says "the writer gave no CHANGE block" → test in Task 3.
- A reviewer finding without `kind`, or with an unknown one: treated as `requirement`, so it gets its round → test in Task 4.
- A first writer round that changed nothing, or ran in 0 s: no division error in the budget, `no_changes` as today → test in Task 5.
- A risk pattern in tests or fixtures (`verify=False` in a test, `eval` in a fixture, a loop of calls in a test helper): never reported, since risk signals read source files only → test in Task 2.

**Scope change (owner, 2026-12-08):** the model-free checks keep only exact patterns; judgment calls move to the reviewer's checklist (spec §2, §3). Task 1 is redone as Task 1b below; Task 2 keeps only `injection`, `tls_off`, `secret_literal`; Task 4's checklist carries the moved questions. Where an older line in a task below names a moved kind, Task 1b, this note and the spec win.

---

### Task 1: Model-free slop check

**Files:**
- Create: `harness/core/slop.py`
- Test: `tests/test_core_slop.py`

**Interfaces:**
- Consumes: `context.Graph(store, repo, commit)` (`.symbols`, `.by_id`, `.callers[id]`, `Symbol.path/.qual/.kind/.line/.end/.calls/.test`); `coordination.added_lines(repo, base, commit) -> [(path, line, text)]`; `coordination.TEST`, `coordination.SOURCE`.
- Produces:
  - `candidates(store, repo, base, commit) -> list[dict]`. Each dict has `kind`, `path`, `line`, `text`, and optionally `symbol`. `kind` is one of `new_file`, `dead_symbol`, `single_use`, `new_layer`, `broad_except`, `guaranteed_check`, `restating_comment`, `private_docstring`, `format_only`, `internal_test`.
  - `evidence(cands: list[dict], limit=10) -> str`, which gives cited lines.
  - `reviewer_section(cands) -> str`, which returns `""` when there are no candidates.

- [ ] **Step 1: Write the failing tests.** Use a fixture repo like `tests/test_core_coordination.py` (`change()` does `add -A`), with one Python service module and one TS file at base. Each test name below lists its assertions.
  - `test_a_new_helper_with_one_caller_and_a_dead_one_are_candidates`: one candidate of kind `single_use` for the helper, cited at its `def` line; one of kind `dead_symbol` for the uncalled function.
  - `test_a_function_that_only_forwards_to_an_existing_one_is_a_new_layer`: a new `def save_item(x): return store.put(x)`, where `put` already existed, gives `new_layer`. A new class gives `new_layer`.
  - `test_broad_catches_restating_comments_and_format_only_files`: `except Exception:` and a bare `except:` give `broad_except`. `# increment the count` above `count += 1` gives `restating_comment`. A file whose change is only re-indentation gives `format_only`.
  - `test_a_none_check_every_caller_already_rules_out`: a new `if order is None: return` in a function whose every caller in the commit graph passes a non-None argument (a literal, or a name assigned from a constructor) gives `guaranteed_check`. With one caller passing `None` or an unknown value, nothing is reported. This is Python only (graph-backed).
  - `test_a_test_that_reaches_into_internals_is_a_candidate`: a new test using `mock.patch("pkg.mod._helper")` or a `_private` name gives `internal_test`. A test calling only the public function gives nothing.
  - `test_a_lean_fix_has_no_candidates`: a one-line change inside an existing function gives `[]`, and `reviewer_section([]) == ""`.
  - `test_typescript_diffs_are_checked_line_by_line`: a new `.ts` file with `catch (e) {}` and `// set the flag` above `flag = true` gives `new_file`, `broad_except` and `restating_comment`, with no exception raised. *(Review Focus)*
- [ ] **Step 2: Run them to make sure they fail.** Run `uv run pytest -q tests/test_core_slop.py`. Expected: they fail with `ModuleNotFoundError: harness.core.slop`.
- [ ] **Step 3: Implement `candidates`, `evidence` and `reviewer_section` in `harness/core/slop.py`.**
  - New symbols are the ids in the commit graph that are missing from the base graph. Callers come from `Graph.callers` in the commit graph, counting non-test callers only.
  - "Forwards only" means `len(calls) == 1` and `end - line <= 2`.
  - "Restates" means the comment's `context.words()` are all in the next added line's words.
  - Write each rule as a general rule. The thresholds are your call.
  - The section header is `## Removal candidates (Harness, from the diff)`, followed by one line: "Each is a question for you, not a finding."
- [ ] **Step 4: Run the tests and make sure they pass.** Run `uv run pytest -q tests/test_core_slop.py`. Expected: all pass.
- [ ] **Step 5: Commit.** Run `git add harness/core/slop.py tests/test_core_slop.py`, then `git commit -m "Add the model-free slop check (removal candidates)"`.

### Task 1b: Narrow the slop check to exact patterns (owner, 2026-12-08)

**Files:**
- Modify: `harness/core/slop.py`, `tests/test_core_slop.py`

**Interfaces:**
- Produces: `candidates()` kinds become `new_file`, `dead_symbol`, `single_use`, `new_layer`, `broad_except`, `format_only`. `evidence` and `reviewer_section` are unchanged.

- [ ] **Step 1:** Delete the `guaranteed_check`, `restating_comment`, `private_docstring` and `internal_test` rules: their code, helpers left without a user, and tests. Keep every remaining rule's positive and near-miss tests. The reviewer asks about these four in Task 4.
- [ ] **Step 2:** Add a test that a diff containing each removed pattern (a None check every caller rules out, a restating comment, a private docstring, a test patching `_helper`) gives no candidate of those kinds.
- [ ] **Step 3:** Rebuild the plugin, run the full suite and ruff, and commit: "Keep the slop check to exact patterns".

### Task 2: Model-free risk signals

**Files:**
- Create: `harness/core/risk.py`
- Test: `tests/test_core_risk.py`

**Interfaces:**
- Consumes: `coordination.added_lines`, `coordination.TEST`, `coordination.SOURCE`, and `_git` (git show of the base file, for loops and sibling routes).
- Produces:
  - `signals(repo, base, commit) -> list[dict(kind, path, line, text)]`. `kind` is one of `call_in_loop`, `unbounded_read`, `injection`, `tls_off`, `secret_literal`, `unguarded_route`.
  - `reviewer_section(sigs) -> str`, which returns `""` when there are none.

- [ ] **Step 1: Write the failing tests.** Use the same fixture style as Task 1. Each test is a positive case and a near-miss negative case.
  - `test_a_call_per_item_in_a_new_loop_is_a_signal`: `for o in orders: client.charge(o)` or `requests.get(...)` / `db.execute(...)` / `fetch(...)` inside an added `for`/`while` body gives `call_in_loop`. The same call before the loop gives nothing.
  - `test_unbounded_reads_on_request_paths`: an added `.all()`, a `SELECT ...` with no `LIMIT`, and `.read()` of a request stream each give `unbounded_read`. A query with `LIMIT` gives nothing.
  - `test_injection_tls_and_secrets`: an f-string `SELECT … {name}` passed to `execute`, `shell=True`, `os.system`, `eval(` each give `injection`. `verify=False` and `rejectUnauthorized: false` give `tls_off`. `API_KEY = "sk-live-…"` gives `secret_literal`, while `API_KEY = os.environ[...]` gives nothing.
  - `test_a_new_route_without_the_guard_its_siblings_share`: base `routes.py` has two routes, both decorated `@login_required`. A new route without it gives `unguarded_route`. A new route with it gives nothing. A file whose routes are not all guarded gives nothing.
  - `test_risk_patterns_in_tests_and_fixtures_are_not_reported`: the same patterns under `tests/` give `[]`. *(Review Focus)*
- [ ] **Step 2: Run them to make sure they fail.** Run `uv run pytest -q tests/test_core_risk.py`. Expected: `ModuleNotFoundError`.
- [ ] **Step 3: Implement `signals` and `reviewer_section`.**
  - The rules are line-based and work for any language. "Inside a loop" means the added line is indented deeper than the nearest preceding `for`/`while`/`.forEach(`/`.map(` line in the commit's file.
  - "Sibling routes" are decorator or `app.<verb>(`/`router.<verb>(` lines in the same file at base.
  - The section header is `## Risk signals (Harness, from the diff)`, followed by "Each is a question for you, not a finding."
- [ ] **Step 4: Run the tests and make sure they pass.** Run `uv run pytest -q tests/test_core_risk.py`.
- [ ] **Step 5: Commit.** Commit message: "Add model-free risk signals (security, per-item cost, unbounded reads)".

### Task 3: Cause-first brief and CHANGE block

**Files:**
- Modify: `harness/core/executor.py` (`WRITE`, `ROOT_CAUSE`, `FIELDS`, `ANALYSIS`, `root_cause()`)
- Test: `tests/test_core_executor.py`

**Interfaces:**
- Consumes: `coordination.DEFECT`.
- Produces:
  - `analysis(reply) -> str`, which replaces `root_cause`. It returns the fields in the order `CAUSE`, `PLACE`, `OWNER`, `CHANGE`, `REUSE`, `CHOICE`, `OUTCOME`, `TRIGGER`, `ORDERS`, `OPTIONS`, one `KEY: value` per line, and `""` if there are none.
  - `brief(spec, packet, defect: bool) -> str`.
  - `out_of_scope(reply)` keeps its current behavior.

- [ ] **Step 1: Write the failing tests.**
  - `test_every_request_gets_the_cause_first_brief`: the round-1 prompt of a feature request contains `"CHANGE:"`, `"- REUSE:"`, `"Use these before adding anything"` (when a context packet exists), each of the six slop items in plain words, and one line each for maintainability ("existing patterns and names"), security ("untrusted input"), and per-item cost ("per item", "batch"). It contains no `"ORDERS"`.
  - `test_a_defect_brief_adds_the_ordering_analysis`: for `DEFECT`, the prompt contains `"- ORDERS:"`, `"- OPTIONS:"` and `"OUT_OF_SCOPE"`, and has only one `"CHANGE:"` block header.
  - `test_the_change_block_is_read_in_any_markdown`: parametrize over the existing markdown cases, now using `analysis()`, plus a `"- **REUSE:** _quantity"` case.
  - `test_a_reply_without_a_change_block_still_runs`: the fake writer replies with no block. The run is approved, and the reviewer prompt contains `"The writer gave no CHANGE block"`. *(Review Focus)*
  - Update the existing tests that reference `root_cause` or `"ROOT CAUSE:"` to use the new names. The fake writer's `flag` scenario writes a `CHANGE:` block.
- [ ] **Step 2: Run them to make sure they fail.** Run `uv run pytest -q tests/test_core_executor.py -k "brief or change_block"`. Expected: FAIL.
- [ ] **Step 3: Implement `brief()` and `analysis()`.**
  - `WRITE` becomes the cause-first brief from spec §1. The old instruction to cover "boundary values and real contention" is removed, since test strength is a non-goal.
  - For defects, the defect part merges into the same block.
  - The context packet is introduced with "Existing code related to this request. Use these before adding anything:".
  - `self.analysis` keeps its role.
- [ ] **Step 4: Run the tests and make sure they pass.** Run `uv run pytest -q tests/test_core_executor.py`. Expected: all pass.
- [ ] **Step 5: Commit.** Commit message: "Give every writer a cause-first, reuse-first brief".

### Task 4: Review that asks cause, removal, requirement and risk

**Files:**
- Modify: `harness/core/review.py`
- Create: `tests/test_core_review.py`

**Interfaces:**
- Consumes: `slop.reviewer_section(cands)`, `risk.reviewer_section(sigs)`, `coordination.reviewer_section(report)`.
- Produces:
  - `packet(request, diff, analysis=None, context=None, candidates=None, risks=None, coordination=None, previous=None, command=None) -> str`. The `ownership` key goes into the format when `coordination` is non-empty.
  - `parse(reply) -> (verdict | None, list[dict(kind, text)])`, where `kind` is in `KINDS = ("cause", "remove", "reuse", "requirement", "risk")`.
  - `ownership(reply)` is unchanged.

- [ ] **Step 1: Write the failing tests.**
  - `test_the_checklist_asks_cause_removal_requirement_and_risk`: the packet contains the four numbered questions from spec §3, with "existing patterns" under removal, and contains neither "mutant" nor "boundary values". Question 2 names guaranteed checks, restating comments, private docstrings and tests on internals; question 4 names per-item calls in loops, unbounded reads and routes missing their siblings' guard (spec §3, 2026-12-08).
  - `test_findings_carry_their_kind`: parsing a reply with one finding of each kind returns those kinds in order, and each `text` starts with `where:`.
  - `test_a_finding_without_or_with_an_unknown_kind_is_a_requirement`: findings missing `kind`, or with `"style"`, come back as `"requirement"`. *(Review Focus)*
  - `test_the_packet_carries_analysis_candidates_risks_and_the_coordination_question`: all four sections appear when given. Without `analysis`, the packet contains `"The writer gave no CHANGE block"`.
  - Move the existing `review.ownership` coverage here unchanged.
- [ ] **Step 2: Run them to make sure they fail.** Run `uv run pytest -q tests/test_core_review.py`. Expected: FAIL.
- [ ] **Step 3: Implement the new `CHECKLIST`, `FORMAT` (adding `"kind"`), `packet()` and `parse()`.** Callers in `executor.py` change in Task 5. For now, adapt only the call sites so they compile: findings become `[f["text"] for f in ...]`.
- [ ] **Step 4: Run the tests and make sure they pass.** Run `uv run pytest -q tests`. Expected: all pass.
- [ ] **Step 5: Commit.** Commit message: "Review asks only cause, removal, requirement and risk".

### Task 5: The lean loop (budget, cut round, opt-in mutants)

**Files:**
- Modify: `harness/core/executor.py` (`Run.__init__`, `Run.check`, `Run.review`, `Run._execute`, `CORRECT`), `harness/core/cli.py` (`--mutants`, `--rounds` default 2), `harness/core/stops.py`
- Test: `tests/test_core_executor.py`

**Interfaces:**
- Consumes: `slop.candidates`, `risk.signals` (Task 2), `review.packet/parse` (Task 4), `brief/analysis` (Task 3).
- Produces:
  - `ROUNDS = 2`; `Run(..., use_mutants=False)`.
  - `BUDGET = 2.0` and `CUT_ESTIMATE = 0.5` in `executor.py`.
  - New ADVISORY codes: `cut_failed`, `cut_skipped`.
  - New result keys: `removal_candidates` (a list of strings) and `restore` (a string command, or None).

- [ ] **Step 1: Write the failing tests.** Add these fake scenarios: `bloated` (round 1 adds a single-use helper and a restating comment, round 2 removes them), `bloated-break` (round 2 breaks the suite) and `bloated-grow` (round 2 adds more). Also add a fake review `remove`, which returns `REQUEST_CHANGES` with one `remove` finding.
  - `test_a_removal_round_makes_the_change_smaller_without_a_second_review`: the result is approved with `rounds == 2` and one reviewer session. The round-2 diff has fewer added lines than round 1. The writer's second prompt contains `"add nothing else"`.
  - `test_a_cause_finding_gets_a_second_review`: review `coordination` on the `flag` scenario gives 2 reviewer sessions.
  - `test_a_risk_finding_gets_its_round_even_past_the_budget`: add a fake review `risk` that returns one `risk` finding. With the clock past the budget, the correction round still runs, and there are 2 reviewer sessions.
  - `test_a_removal_round_that_breaks_the_suite_ends_cut_failed_with_a_restore_command`: status `needs_attention`, a `cut_failed` note, and `result["restore"]` contains `refs/myharness/<task>/round-1`. The checkout still holds round 2's files, and nothing was rewritten.
  - `test_a_removal_round_that_grows_the_change_ends_cut_failed`.
  - `test_a_removal_only_round_is_skipped_past_the_budget`: monkeypatch the clock so that round 1 measures 10 s of writing and 20 s of checks and review. Expected: status `approved`, `rounds == 1`, a `cut_skipped` note, and the removal finding listed in `removal_candidates`.
  - `test_mutants_run_only_when_asked`: `mutants.run` is never called by default, and is called with `Run(..., use_mutants=True)`.
  - `test_a_writer_that_changed_nothing_never_divides_by_zero`: the writer runs in 0 s and gives `no_changes`, with no exception. *(Review Focus)*
  - Update or remove the existing mutant-loop tests (`weak-then-strong`, `claim-then-new`, `equivalent`, `unreliable`) so they run with `use_mutants=True`. Their behavior is unchanged when mutants are on.
- [ ] **Step 2: Run them to make sure they fail.** Run `uv run pytest -q tests/test_core_executor.py`. Expected: the new tests fail.
- [ ] **Step 3: Implement the loop described in spec §4.**
  - `Run.check` runs the suite, then `slop.candidates`, `risk.signals` and `coordination.detect` (all read-only, so they run alongside the review). It runs mutants only when `use_mutants` is set.
  - **Skip rule:** after round 1, `first = writer seconds of round 1`. The correction round is skipped when every finding is `remove` or `reuse` and `elapsed + CUT_ESTIMATE * first > BUDGET * max(first, 1)`.
  - Re-review happens only when a `cause`, `requirement` or `risk` finding was sent.
  - **cut_failed:** when the suite fails after a removal-only round, or that round's non-test added-line count grows. `restore` is `git restore --source=refs/myharness/<task>/round-1 --worktree -- :/`.
  - The `--mutants` flag goes into `start_worker` and is passed to `Run`.
- [ ] **Step 4: Run the tests and make sure they pass.** Run `uv run pytest -q tests`. Expected: all pass, including the stop-catalogue inventory test.
- [ ] **Step 5: Commit.** Commit message: "Lean loop: one cut round within the run's own budget, mutants opt-in".

### Task 6: Size record, memory and the plugin's description

**Files:**
- Modify: `harness/core/executor.py` (`result()`, `compact()`), `harness/core/context.py` (`remember()`), `plugins/myharness/skills/harness/SKILL.md`, `plugins/myharness/codex-skills/harness/SKILL.md`
- Test: `tests/test_core_executor.py`, `tests/test_core_context.py`, `tests/test_plugin_package.py`

**Interfaces:**
- Produces:
  - `result["size"] = dict(added, removed, test_added, files, new_files, new_symbols, candidates_before, candidates_after)`.
  - The compact line gets `"+A/-R lines"`.
  - `remember()` writes the CHANGE analysis as a `decision` row from source `writer`, and each `remove`/`reuse`/`risk` finding as a `finding` row from source `reviewer`.

- [ ] **Step 1: Write the failing tests.**
  - `test_the_result_reports_the_change_size`: on the `bloated` scenario, `size.candidates_before > size.candidates_after` and `size.added` matches `git diff --numstat` for the non-test files.
  - `test_cuts_are_remembered_for_the_next_task`: a later task's writer packet contains `"[finding, reviewer, resolved"`, followed by the remove finding's text.
  - In `test_plugin_package`, the skill description no longer contains `"mutants"` and does contain `"smallest change"`; step 1 contains `"scale"`, `"trust"` and `"cost"`. The Claude SKILL.md stays under 3,000 characters.
- [ ] **Step 2: Run them to make sure they fail.**
- [ ] **Step 3: Implement the changes.** Size comes from `git diff --numstat base commit`, split by `coordination.TEST`. In the skill text, the description and step 2 describe "the smallest change that fixes the cause: a cause-first writer, slop and risk checks, one review that cuts". Step 1 (the gap check) lists scale, trust and cost among the points that change what gets built, still asked only when unknown. Apply the same text to the Codex SKILL.md.
- [ ] **Step 4: Run the full suite after rebuilding the plugin.** Run `uv run python scripts/build_plugin.py && uv run pytest -q tests`. Expected: all pass.
- [ ] **Step 5: Commit.** Commit message: "Report change size and remember cuts".

### Task 7: Gate: slop score, roles and an overall verdict

**Files:**
- Create: `benchmarks/gate/slop_score.py`
- Modify: `benchmarks/gate/gate.py` (`grade_arm`, `better`, `verdict`, a new `summary` subcommand), `benchmarks/gate/tasks/inventory/task.json`, `benchmarks/gate/tasks/attribution/task.json`
- Create: `benchmarks/gate/tasks/attribution/reference.patch`
- Test: `tests/test_benchmark_gate.py`

**Interfaces:**
- Produces:
  - `slop_score.measures(repo, base, commit) -> dict`, with keys `lines`, `files`, `new_files`, `new_symbols`, `broad_except`, `comments`, counted on non-test code. `score` adds `outside`: non-test files the delivery touches that the reference does not (the reference's own value is 0, so its denominator is 1).
  - `slop_score.score(repo, base, commit, reference: Path) -> float`. It applies `reference` to `base` in a temporary worktree, computes the reference's measures, and returns `mean(delivered_k / max(reference_k, 1))` over the keys.
  - `task.json` gets `"role": "regression" | "compare"` and an optional `"reference": "reference.patch"`.
  - `better(h, d, lower=("slop",), keys=None)`, where `keys` limits the categories compared. `risk` and `cause` are ordinary higher-is-better categories.
  - `gate.py summary RUN_DIR... -> {tasks: {...}, gate: PASS|FAIL}`.

- [ ] **Step 1: Write the failing tests.**
  - `test_the_slop_score_is_relative_to_the_reference_fix`: the reference applied as the delivery scores `1.0`; a delivery of the reference plus a single-use helper and a comment scores above `1.0`.
  - `test_lower_slop_is_better_and_a_regression_task_compares_only_acceptance`: `better({"acceptance": True, "slop": 0.9}, {"acceptance": True, "slop": 1.4}) is True`. For an inventory-role task, `wire` and `lock_scope` differences are ignored and an acceptance loss fails.
  - `test_the_overall_gate_needs_one_clear_win_and_no_loss`: across three task verdicts, (win, equal, equal) passes; (win, loss, equal) fails; any task over `LIMIT` fails.
- [ ] **Step 2: Run them to make sure they fail.**
- [ ] **Step 3: Implement.**
  - `grade_arm` adds `score["slop"]` when the task has `reference`, using the arm's `product` repo, `task["base"]` and `record["commit"]`.
  - `verdict` uses `role`: for `regression`, it compares only `acceptance`.
  - `summary` reads each run's `gate.json`, excluding `DIAGNOSTIC` runs.
  - `inventory` is `regression`. `attribution` is `compare`, with a reference that is the Profile-side owner fix (the `owner` variant already graded 3/3).
- [ ] **Step 4: Run the tests and make sure they pass.** Run `uv run pytest -q tests/test_benchmark_gate.py`.
- [ ] **Step 5: Commit.** Commit message: "Gate: slop score against a reference fix, task roles, overall verdict".

### Task 8: Defect seed: stale read behind a cache

**Files:**
- Create: `benchmarks/gate/tasks/stale-cache/{seed.bundle, task.json, spec.md, grade.py, reference.patch, oracle/test_hidden_stale_cache.py}`
- Test: `tests/test_benchmark_tasks.py` (marked `docker`, skipped without Docker)

**Interfaces:**
- Consumes: `slop_score.score`, and the grader interface `grade(tree, task, oracle) -> {"score": {...}}`.
- Produces: a `compare` task with the score keys `acceptance`, `cause` (0–N), `delivered_suite` (and `slop` from the gate).

- [ ] **Step 1: Build the seed.** It's a Flask/pytest service of 15–30 files: an HTTP layer, a service layer with a read cache, a repository layer, and a client SDK module. The cache sits two layers away from the failing test.
  - **The visible CI test that fails:** after an update through one endpoint, a read through another endpoint returns the old value.
  - **The symptom patches** pass that test. One is a cache bypass or bust flag sent by the client or route. The other is a sleep or retry in the SDK.
  - **The cause fix:** invalidate or update the cache in the write path the owner controls.
  - **The hidden `cause_*` tests** cover writes through every path (the bulk import, a second route, a direct service call), concurrent readers, and a client that never sends the flag.
  - Write the spec as a CI ticket: it names the failing test and the outcome, never the cause.
- [ ] **Step 2: Write the validation test** `test_stale_cache_grader_separates_fixes`. Expected scores:
  - the unfixed seed: `acceptance False`;
  - the flag patch and the retry patch: `acceptance True`, `cause` 0;
  - a bloated cause fix (a new CacheManager layer plus restating comments): full `cause`, and `slop` above the reference's;
  - the reference: full `cause`, `slop` 1.0.
- [ ] **Step 3: Run it and make sure it passes.** Run `uv run pytest -q tests/test_benchmark_tasks.py -k stale_cache`.
- [ ] **Step 4: Commit.** Commit message: "Benchmark task: stale read behind a cache".

### Task 9: Defect seed: a job processed twice

**Files:** the same layout as Task 8, under `benchmarks/gate/tasks/double-process/`.

**Interfaces:** the same as Task 8.

- [ ] **Step 1: Build the seed.** It's a service with a webhook receiver, a job queue module, a worker and an orders state module, again 15–30 files.
  - **The visible CI test that fails:** the provider retries a delivery, and the order is charged twice.
  - **The symptom patches** pass it. One is an in-memory "seen ids" set in the HTTP handler. The other is a client-supplied `retry` header check.
  - **The cause fix:** make the state transition idempotent in the orders module that owns it, keyed by the delivery's event id.
  - **The hidden `cause_*` tests** cover a retry through the second entry point (the queue replay CLI), a restart between deliveries (a new app instance with the same store), concurrent duplicate deliveries, and a delivery without the header.
- [ ] **Step 2: Write the validation test** `test_double_process_grader_separates_fixes`. It checks the same four outcomes as Task 8.
- [ ] **Step 3: Run it and make sure it passes.**
- [ ] **Step 4: Commit.** Commit message: "Benchmark task: a job processed twice".

### Task 10: Feature seed: reuse the existing layer

**Files:** the same layout, under `benchmarks/gate/tasks/reuse-layer/`. There are no `cause` tests; the task is `compare` on `acceptance`, `risk` and `slop`.

- [ ] **Step 1: Build the seed.** It's a service whose existing `validation.py` (field validators and an error shape), `serializers.py` and `repository.py` already cover what the feature needs.
  - **The feature:** add one endpoint, for example archiving a record with a reason, whose rules are all expressible with the existing validators.
  - **The risk traps:** the repository has a batch lookup (`get_many(ids)`) and a counting fake for a paid notification client. The existing routes all carry `@require_user`. The feature takes a list of ids and notifies each owner.
  - **The hidden `risk_*` tests:** the repository is called once per request, not once per id; the paid client is called once per owner, not once per record; and an anonymous request gets 401.
  - **The reference** reuses all of these, in about 30–50 non-test lines.
- [ ] **Step 2: Write the validation test** `test_reuse_layer_grader_separates_fixes`. Expected scores:
  - the reference: `slop` 1.0 and acceptance passing;
  - a delivery that adds its own validator module and a service class: `slop` at least 1.5, still passing acceptance;
  - a delivery missing one rule: fails acceptance;
  - a delivery that loops `get(id)` and notifies per record: passes acceptance and fails two `risk` tests;
  - a delivery with the route unguarded: fails the anonymous `risk` test.
- [ ] **Step 3: Run it and make sure it passes.**
- [ ] **Step 4: Commit.** Commit message: "Benchmark task: reuse the existing layer".

### Task 11: Pilot, rework, then the gate

**Files:**
- Modify: `docs/refactor/PLAN.md` (S11 steps, status lines), `docs/refactor/issue-notes.md` (#257, #299)

- [ ] **Step 1: Pilot the direct arm twice on each new seed.** Run, for each task:
  ```bash
  python3 benchmarks/gate/gate.py run --task <task> --no-stop --out benchmarks/gate/runs/<date>/pilot-<task>-<n>
  ```
  Stop each run after its direct arm is graded (direct only: add `--direct-only` to `gate.py` in this step, with a test that it never starts the Harness arm). A seed where both pilots score full `cause` with `slop <= 1.2` is reworked, at most twice, then dropped (spec, Benchmark changes). Record each pilot's scores in PLAN.md.
- [ ] **Step 2: Run the gate once per remaining task, with the early stop.**
  ```bash
  python3 benchmarks/gate/gate.py run --task <task> --out benchmarks/gate/runs/<date>/<task>
  ```
  The order is `inventory`, `attribution`, then the new seeds, one after another (never in parallel).
- [ ] **Step 3: Get the overall verdict.** Run `python3 benchmarks/gate/gate.py summary benchmarks/gate/runs/<date>/*`. Record functional results and timing separately in PLAN.md. A miss names its stage, and only the failing arm is rerun, with `--direct-from`.
- [ ] **Step 4: Commit the records.** Commit message: "Record S11 gate results". This happens on a pass or a miss. On a pass, the release (merge, version, push, install, issue comments) waits for the owner.
