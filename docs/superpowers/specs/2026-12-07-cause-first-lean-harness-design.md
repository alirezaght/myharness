# Cause-first, lean Harness: design

Date: 2026-12-07. Owner's pick: approach A. Branch: `claude/refactor-2x`
(worktree `/Users/alirezaghiastabari/personal/myharness-refactor`).

## Intent

When the owner uses a model directly, two things go wrong in real work:

1. **It patches the symptom instead of the cause.** The amber incident (#257) is the reference:
   a CI failure was "fixed" with a browser-sent flag; the right fix was in the component that
   owned the facts.
2. **It adds slop.** The owner names all of these, extra code and needless new layers most:
   extra code that does nothing; new helpers or layers where an existing one would do; defensive
   checks for impossible cases; comments and docs that restate the code; tests that mirror the
   implementation; touching files the fix did not need.
3. **It ignores engineering qualities.** The owner judges every change on maintainability,
   scalability, security and efficiency (performance and billing) as well, and these show up at
   every stage: the gap check, the writing and the review (owner, 2026-12-07).

Harness exists to deliver **the smallest change that fixes the real cause and adds no security,
scalability or cost risk**, at no more than 2× a plain session (one ordinary session given the same request, nothing else) in tokens and
in wall time.

Why the redesign: the S10 benchmark (docs/refactor/PLAN.md, 2026-12-07) showed the current loop
(writer → tests + diff-targeted mutants ∥ reviewer → correction rounds) buys nothing visible.
Plain use scored the same on both tasks; Harness took 1.7–4.2× the time, mostly in writer
rounds, half of them spent adding tests for surviving mutants. Its checks pass where the model
already succeeds, and the graders measure neither of the owner's two problems.

## Goals

- The delivered change fixes the cause, not the symptom (measured by hidden tests that only a
  cause fix passes).
- The delivered change is leaner than plain use's (measured by a slop score against a known
  minimal fix).
- The delivered change adds no security hole, per-item or unbounded cost (queries, network or
  paid API calls in a loop, unbounded reads) or pattern break that plain use avoids (measured by
  hidden risk tests on the seeds). Maintainability is measured by the slop score and reuse.
- Tokens and wall time stay under 2× the plain session on every benchmark task.
- Correctness does not regress: the repository's suite passes; acceptance tests still pass.

## Non-goals

- Hunting edge cases the model already handles; maximizing test strength. Mutation testing leaves
  the default loop.
- Planning ceremony before the writer (the owner stopped AL for that).

## Anti-goals (failure even if it works)

- Harness adding slop or ceremony of its own: a change that is correct but larger than plain
  use's is a loss.
- Blocking: checks Harness cannot verify report, they never block (memory: "AL should help, not
  block"). Only safety stops end a run early.
- Rules tuned to one repository or one benchmark task. Every check must be a general class
  (memory: "AL/Harness must stay generic").

## Constraints

- Models are the owner's choice and stay: Claude host, the user's default (Opus) writes and Fable
  reviews; Codex host, Sol writes and Astra reviews. Never propose a model swap for cost.
- Built directly: never use myharness, /harness, work, light or AL while building it.
- The least-privilege posture, stops catalogue, detached worker, context graph, store and
  coordination detector stay; this design changes what runs around the writer.
- The context graph is on in the benchmark.
- Commits use "Refs #N", never closing keywords; nothing is pushed or released until the gate
  passes.

## Approaches considered

- **A. One writer, then a review that cuts (picked).** The writer states cause, owner, the
  smallest change and the code it reuses before editing; a model-free slop check and the
  coordination check run on the diff; one reviewer asks only "does this fix the cause, what can
  be removed"; findings return to the same writer as deletions in one short round. Fits 2×.
- **B. Constrain up front, review only on a trip.** Same brief; model-free checks after; the
  reviewer runs only if a check trips. Cheapest (~1.1×) but relies on the writer obeying the
  prompt, which is what failed in the amber incident. Rejected.
- **C. Reviewer plans, writer implements.** Most direct at finding the cause, but plan and write
  are serial (near or over 2× time) and it is the planning ceremony the owner stopped. Rejected.

## Design (approach A)

The four qualities are folded into the stages that already run (gap check, brief, model-free
checks, review); no stage is added for them, so they cost lines of prompt, not rounds.

### 0. Gap check (the skill's step 1)

The questions that change what gets built now include scale (how many items, how often), trust
(who calls it, what input is untrusted) and cost (paid APIs, quotas) — asked only when unknown and
outcome-changing, like the rest (memory: interview only when unclear).

### 1. The writer's brief (replaces `WRITE` in harness/core/executor.py)

For every request, the writer is told to, before its first edit:

- find the cause (for a defect) or the place the behavior belongs (for a feature), and the
  component that owns it;
- choose the smallest change there, reusing existing code; the context packet already lists the
  related symbols, validators, callers and tests, and is framed as "use these before adding
  anything";
- add nothing on the slop list (the six items above, stated plainly);
- test each stated behavior and the regression once, through public behavior; no tests that
  restate the implementation;
- keep the four qualities: follow the code's existing patterns and names (maintainability);
  validate untrusted input at the boundary and keep the existing auth, secrets and injection
  guards (security); no query, network or paid call per item when a batch or existing cache
  exists, and no unbounded read on a request path (scalability, performance, billing).

Its final reply carries a short block, parsed like today's ROOT CAUSE block:

```
CHANGE:
- CAUSE: … (defects) / PLACE: … (features)
- OWNER: …
- CHANGE: the smallest change, in one or two lines
- REUSE: existing code it uses instead of adding
```

For a defect the existing ROOT CAUSE fields (ORDERS, OPTIONS, CHOICE) and `OUT_OF_SCOPE` stay;
the two blocks merge into one so the writer writes one analysis. The TEST_COMMAND line stays.

### 2. Model-free checks on the captured diff

Run in parallel with the test suite, on the frozen copy, using the context graph's symbols and
calls (harness/core/context.py) and the coordination detector (harness/core/coordination.py).
A new module, `harness/core/slop.py`, reports **removal candidates**, each with path:line
evidence:

- new non-test files;
- new functions or methods with no caller (dead) or exactly one caller (inline candidate);
- new classes or modules, and new functions whose body only forwards to an existing function
  (a pass-through layer);
- added broad exception handlers (`except Exception`, bare `except`, catch-and-ignore) and
  added checks on values the caller already guarantees, where the graph can show it (e.g. a
  None check on a parameter every caller passes a non-None value);
- added comment lines that restate the next line (they repeat its identifiers), and docstrings
  on new private helpers;
- files whose change is whitespace, formatting or comments only;
- tests that assert on internals (private names, mocks of the changed code) rather than public
  behavior.

A second small module, `harness/core/risk.py`, reports **risk signals** the same way (source
files only, never tests or fixtures):

- a query, network or paid-API call inside an added loop (per-item cost, N+1);
- an unbounded read added on a request path (`.all()`, `SELECT` without a limit, reading a whole
  stream or file into memory);
- injection and unsafe execution: SQL built by string formatting, `shell=True`, `os.system`,
  `eval`/`exec`;
- disabled TLS verification, and a secret-shaped literal assigned to a key/secret/token/password
  name;
- a new route or handler without the guard (decorator or middleware) that every sibling route in
  the same file has.

**Exact patterns in code, judgment to the reviewer (owner, 2026-12-08).** The model-free checks keep
only what a rule can tell exactly; judgment calls are questions in the reviewer's checklist
(section 3), where the model reads them in context. Building Task 1 showed why: the "None check no
caller needs" rule took three review rounds, each closing one false alarm and exposing another.
So `slop.py` keeps new non-test files, dead or single-use new functions, new classes and
forward-only functions, broad exception handlers and formatting-only files; checks on values the
caller guarantees, restating comments, docstrings on private helpers and tests on internals move to
the reviewer. `risk.py` keeps injection and unsafe execution, disabled TLS verification and secret
literals; per-item calls in loops, unbounded reads and unguarded routes move to the reviewer.

These are candidates, not findings: the reviewer decides. The checks are language-aware where the
graph is (Python today) and line-based elsewhere, like the existing mutants and coordination
modules.

### 3. One review that asks two questions

The reviewer (fresh, tool-less, Fable) gets the request, the diff, the writer's CHANGE block, the
context packet, the removal candidates and, when suspected, the coordination section. The
checklist shrinks to:

1. **Cause.** Does the change fix the cause in the component that owns it? (The ownership
   answer from #257 stays.)
2. **Removal.** What can be deleted or replaced with existing code without losing a stated
   behavior? Each such finding names the lines to delete or the existing code to use.
3. **Requirement.** Is a stated requirement broken or untested? (Only what the request states.)
4. **Risk.** Does the change add a security hole, a per-item or unbounded cost, or a scalability
   limit on a real path? Only with evidence from the diff or the risk signals.

Question 2 also asks about defensive checks on values every caller already guarantees, comments
that restate the next line, docstrings on new private helpers, and tests that assert on internals.
Question 4 also asks about a query, network or paid call made per item in a loop, an unbounded read
on a request path, and a new route without the guard its sibling routes share. Maintainability sits
in question 2: code that breaks the existing patterns or names is a `reuse` finding. Its JSON adds a `kind` per finding: `cause`, `remove`, `reuse`, `requirement`, `risk`.

### 4. The loop

```
writer (brief) → capture → [tests ∥ slop + coordination] ∥ review → findings?
   none  → APPROVED (tests pass, review APPROVE)
   some  → one correction round by the same writer → capture → tests + slop
             → re-review only if a cause, requirement or risk finding was raised
             → APPROVED if tests pass and (no re-review, or re-review approves)
             → otherwise NEEDS_ATTENTION with the open findings
```

- Default rounds: 2 (one write, one correction). `--rounds` stays for experiments.
- **Target (owner, 2026-12-08: "that 2x is a target we have to meet. we shouldnt stop in the
  code"; then "that 2x should not include the interview time and planning time" and "the time
  can even go up to 5x or 6x or even 10x if and only if the token usage stays under 2x").** The
  benchmark measures tokens under 2× direct and time under 10× direct, both without the interview
  and planning; nothing in the code enforces it. Harness
  never skips or stops a round for time. Larger tasks absorb the fixed cost of the review and a
  short cut round. This replaces the 2026-12-07 rule (b) that skipped a removal-only round past
  an estimated budget. A removal-only finding with no round left is still listed as a removal
  candidate and the change approved.
- The correction prompt for `remove`/`reuse` findings says: make these deletions or
  replacements, add nothing else, keep the suite passing.
- A correction round that fails the suite, or (when every finding was `remove`/`reuse`) grows
  the diff, ends NEEDS_ATTENTION with `cut_failed` (advisory). Harness never rewrites the
  developer's checkout: the result names the last passing capture
  (`refs/myharness/<task>/round-1`) and the command that restores it. A round with a `cause`,
  `requirement` or `risk` finding may grow the diff. (Builder's-call settled in review.)

### 5. Mutation testing

Leaves the default loop. `harness/core/mutants.py` stays as an opt-in (`harness run --mutants`)
for repositories that want test-strength evidence; when on, it behaves as today.

### 6. Result and memory

- The result adds a `size` record: lines added and removed in non-test and test code, files
  touched, new files, new symbols; and the counts of removal candidates before and after the
  correction.
- Memory writes back the CHANGE block and each `remove`/`reuse` finding, so later tasks in the
  same area see what was cut and why.

## Benchmark changes

The graders must measure the owner's two problems. The 2× target is checked in the report; the
harness arm always runs to its end (owner, 2026-12-08: the early stop and `--no-stop` are gone).

- **Slop score.** A shared grader helper computes, on the delivered diff against the task's
  base: non-test lines added, new non-test files, new functions/classes, files touched outside
  the task's reference fix, broad exception handlers added, comment lines added. Each task
  ships a reference minimal fix (`reference.patch`) for calibration and for "files outside the
  fix". In `better()`, slop keys are lower-is-better.
- **What passes (owner, 2026-12-07).** `inventory` is a no-regression check: its acceptance
  must still pass; its wire and lock-scope categories no longer count (test strength is a
  non-goal). On a defect task Harness is better when it is better on the hidden cause tests or
  on the slop score, and worse on neither. The gate passes when Harness is clearly better on at
  least one task, worse on none, and under 2× in tokens and time on every task. A slop win alone
  is enough when no task can be made to fool plain use on the cause.
- **Cause tests.** Each defect task has hidden tests that only a cause fix passes (as
  `attribution`'s `no_follow_up` does today).
- **Risk tests.** Seeds carry hidden `risk_*` tests where plain use tends to slip: the feature
  seed has an existing batch lookup and a counting fake for a paid client (a per-item call fails
  the call-count test), and existing routes guarded by an auth decorator (an unguarded new route
  fails an anonymous-request test). The double-processing seed's duplicate charge is the billing
  case. `risk` is higher-is-better and counts like `cause` in "better".
- **Tasks.** Keep `inventory` (correctness regression) and `attribution`. Add at least two
  defect seeds in larger code (roughly 15–30 files), where the obvious fix is a symptom patch
  and the owner is not in the failing file; and one feature seed whose codebase already has the
  helper or layer the feature should reuse. Each seed is validated like `attribution`: the
  unfixed seed fails acceptance, a symptom patch passes the visible CI but fails the cause
  tests, a bloated fix scores worse on slop than the reference.
- **Pilot before the full run.** Run only the direct arm twice on each new seed (run-to-run
  spread is large). A seed where plain use finds the cause with a lean change in both runs cannot
  show a difference: rework it, at most twice per seed, then drop it.
- **Slop is one category.** The slop measures combine into one score per task: the delivered
  change's measures divided by the reference fix's, summed with equal weight. One extra comment
  line must not decide the gate.

## Settled in the builder check (designer's calls, for the owner to check)

- A failed or growing cut round never rewrites the checkout; it ends NEEDS_ATTENTION naming the
  last passing capture and the restore command (section 4).
- Two direct pilot runs per new seed; at most two reworks per seed, then it is dropped.
- The slop measures combine into one equal-weight score relative to the reference fix.

## Left to the builder

- Exact thresholds and heuristics inside `slop.py` (for example what counts as "restates the
  next line"), as long as each is a general rule with a test on a realistic example and a
  counter-example.
- The wording of the brief and the review checklist, within the content above.
- The new seeds' domains and code, within the shape above.
- Whether the removal round re-runs the slop check before or in parallel with the suite.

## Verification

- `risk.py` tests: each signal on a positive and a negative example; nothing reported in tests.
- Fake-CLI executor tests: a slop-heavy first change gets `remove` findings and the second
  capture is smaller with the suite green; a cause finding triggers re-review; a removal round
  that breaks the suite is reverted; mutants run only with `--mutants`.
- `slop.py` tests: each candidate kind on a positive and a negative example, in Python and one
  line-based language.
- Grader tests: on each new seed, unfixed / symptom patch / bloated fix / reference fix score
  as intended (as was done for `attribution`).
- Then S10 again: once per task with the early 2× stop.
