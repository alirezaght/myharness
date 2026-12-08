# Refactoring plan: a lean Harness under 2× direct

Tracking issue: #313. Branch: `claude/refactor-2x` (worktree `~/personal/myharness-refactor`).
This file is the loop's memory. Each iteration reads it, does the next unchecked step, commits, and
updates the status lines. myharness and AL are not used to build this (owner's instruction).

## Goal and gate

- **Denominator (owner, 2026-12-07):** plain direct LLM use. One `claude -p` session in the same
  environment and with the same default tools, given the spec, with nothing extra: no review and no
  correction.
- **Gate:** `/harness` end to end uses less than 2× that on total tokens (input + cache writes +
  cache reads + output, across every process) and less than 2× on wall time. It must also deliver a
  clearly better outcome on external grading: lock-scope and wire probes, plus the delivered tests'
  mutation kill rate.
- **Benchmarks are expensive.** Run them once, at the end. The driver stops an arm as soon as it
  passes 2× the finished direct arm, and keeps the breakdown so the cause can be fixed without
  re-running.

## Architecture: one code-driven path

```
/harness <request>                      (main session: skill < 3k chars)
  ├─ gap check in the same model turn: ask only outcome-changing questions; none → proceed
  └─ harness run --spec-file F         (code; one Bash call; prints one compact JSON line)
       1 writer        one signed-in CLI session (claude -p / codex exec), least privilege
       2 capture       commit the candidate on a private ref; the checkout is never rewritten
       3 checks        delivered tests + diff-targeted mutants, in a container when available
       4 review        one tool-less reviewer call over spec + diff + check receipt
       5 correct       findings → the same writer session (bounded rounds)
       6 final         independent re-run of the frozen commit; the receipt is the result
```

The new code lives in `harness/core/`. Modules:
- `spec.py`: the task file.
- `hosts.py`: Claude and Codex writer and reviewer adapters, isolated environment.
- `capture.py`: snapshot the candidate.
- `checks.py`: test command detection and the sandbox.
- `mutants.py`: generic diff mutation.
- `review.py`: the reviewer packet and verdict parsing.
- `executor.py`: the loop.
- `store.py`: one SQLite store.
- `stops.py`: the classified refusals.
- `receipt.py`: tokens, time and the result.

## Steps (issue → status)

- [x] S1 #303 Benchmark gate in `benchmarks/gate/`.
  - Arms: direct (plain session) and harness (`/myharness:harness`), each in an isolated config dir.
  - A live meter over every transcript under that config dir, with an early stop past 2× direct.
  - The breakdown, the generic grader hook, and an inventory reference task with its oracle.
  - Dry-run tests with a fake CLI.
- [x] S2 #304 `harness/core` executor plus the `harness run` CLI. Fake-CLI tests for every stage.
- [x] S3 #305 `mutants.py`: diff-targeted mutants (Python AST, plus line-level for other languages). Survivors become writer findings.
- [x] S4 #310 Least privilege: an isolated config and home for spawned agents, a tool allowlist, no `gh` or credentials, no network for the writer where the host supports it. Tests.
- [x] S5 #307 and #309 New `/harness` skill (under 3k characters): the gap check and a direct proceed. Remove the old planning ceremony from the plugin surface, and remove the AL skills, agents and hooks from the plugin.
- [x] S6 #306 and #311 `stops.py`: an inventory of the remaining refusal sites, each classified as safety or advisory. Integrity is the final re-execution; the provenance guards leave with the AL runtime.
- [x] S7 #308 and #312 Delete the AL runtime copies, the vendored payloads, parity manifests, alctl, the installer, and the `execution_*` seam. Merge state into `store.py`. The plugin payload is built at release.
- [x] S8 Open bugs (comments drafted in docs/refactor/issue-notes.md, posted at release):
  - #300: no HTTP surface is needed (the new checks are generic).
  - #301: a correction after completion reopens the same task.
  - #302: no fabricated red repro is required.
  - #286 and #297: obsolete with the fast tier deleted, or fixed.
- [x] S7b Governed context graph (owner priority, 2026-12-07): `harness/core/context.py`, fed to the writer before its first edit and to every reviewer, with write-back of decisions and findings; on in the final benchmark.
- [x] S9 Independent code review of the branch (a plain subagent, not myharness or AL).
- [x] S9b Coordination-patch detection (owner, 2026-12-07, #257): a diff-only detector, a root-cause
  step for defect requests, the reviewer ownership question, write-back, and the `attribution`
  benchmark task (a CI defect whose flag patch passes CI but loses the registration without a
  follow-up request).
- [ ] S10 Run the benchmark once per task (inventory, attribution) and compare. On a miss, the breakdown names the stage → fix → re-run only the failing arm.
- [ ] S11 Cause-first, lean Harness (docs/superpowers/plans/2026-12-07-cause-first-lean-harness.md): pilot the new seeds direct-only twice, rework seeds the direct arm already solves cleanly (at most twice, then drop), then run the gate once per task with the early stop.

Owner decision 2026-12-07: delete all old features (AL, knowledge, decisions, dashboard, diagrams,
browser, planning) and build a governed context graph instead.

## Status log
(newest last; one line per iteration)
- 2026-12-07 S1 done: benchmarks/gate (meter, oracle, inventory task + grader, driver with live 2× stop), fake-CLI tests. Baseline from the old run: direct writer's own delivery scores acceptance ✓, wire 5/8, lock 0/3. Isolation: `--setting-sources project,local --strict-mcp-config --plugin-dir` (a separate CLAUDE_CONFIG_DIR or HOME loses the OAuth sign-in); base context ≈34k tokens/call with default tools.
- 2026-12-07 S2–S4 done: `harness/core` (store, stops, hosts, capture, checks, mutants, review, executor, cli: intake hook / run / amend / status), 8 fake-CLI tests on a real repo. Equivalent mutants: the writer may answer `UNOBSERVABLE: path:line why`; the claim leaves the blocking set and goes to the next fresh reviewer. Least privilege: `--setting-sources project,local`, strict MCP, posture-only settings, reviewer `--tools ""`, credential env stripped, `GH_CONFIG_DIR=/dev/null`. Gap: no network denial for the writer yet (Claude sandbox settings are a candidate; tests may need localhost).
- Interview (owner asked): kept, proportional — the main session asks only outcome-changing questions before `harness run` and records answers with `harness amend`; a full walk only on request or a vague spec.
- 2026-12-07 S5 done: plugin surface is the UserPromptSubmit intake hook, the `/harness` skill (1.8k chars: gap check, amend, run, report) and the launcher; smoke run on a toy repo approved in 49 s.
- 2026-12-07 S7 done (e516dce): every old feature deleted (3,107 files); the inventory oracle moved under benchmarks/gate/tasks/inventory; CI is ruff + vendor check + tests on Linux and macOS.
- 2026-12-07 Isolation fixed after a live probe (f5b01c8, 9d2bf5a): `--setting-sources` did not keep ~/.claude/CLAUDE.md out, `claudeMdExcludes` now does (agents and both gate arms). The repository's own CLAUDE.md, AGENTS.md and .claude/rules load, and the writer can use the repository's skills and agents (owner: that is intended).
- 2026-12-07 S7b done: context graph. Writer packet on the inventory seed: 1.7k chars in 0.04 s cold (route handlers, validators, 9 tests); the reviewer packet for a transfer change shows the shared `lock`/`items` and every other handler using them, plus the validators' bodies. 26 tests.
- 2026-12-07 S6 done: stop inventory. Every Stop the core raises is catalogued and every entry is used (test). New: no_commits, git_failed, internal_error (safety; the run records a stopped result and error.txt) and reviewer_failed, mutants_failed (advisory). Fixed: a reviewer reply without a verdict counted as APPROVE; an unreviewed change is now needs_attention, never approved, and not sent back to the writer. 32 tests.
- 2026-12-07 S8 done: evidence for #300, #301, #302, #286 and #297 drafted in docs/refactor/issue-notes.md (each cites the test that shows the new behavior). Posting waits for release so the cited commits resolve and #299 can cite the measured gate.
- 2026-12-07 S9 review (independent subagent): 11 defects + 5 risks, all fixed in one commit with regression tests (45 tests). Mutants could write the checkout through links (export-ignore) → frozen copies use checkout-index and link only ignored dependency folders, never caches; mutants never write through a link. Subdirectory runs captured a subtree → runs use the top level. Mutant timeouts derive from the baseline; an unmutated control drops a file's mutants when the test command rejects reformatted code. Claims cover only the mutant they answered (path, line, description). Failed mutant runs and partial diffs (lockfiles now summarized) cannot approve; the reviewer sees the test command. Agents: no git credential helper, pushes rewritten away, SSH keys and cloud/registry logins redirected, writer deny rules on key files. Secret-named directories never indexed. Gate: direct arm without the plugin, same permission default, workers killed on budget, empty direct delivery handled. Runs detach into a worker with `harness wait`; failed corrections are advisory; worktrees keep their own latest task. Known gaps: Codex reviewer is read-only not tool-less; Codex loads ~/.codex/AGENTS.md; shell file reads are not sandboxed.
- 2026-12-07 Second review (6596471): 6 of 11 defects fixed, 5 partly; 7 new defects in the fixes, all fixed in 8993ee1 (dropped mutants no longer approve; only network pushes blocked, local remotes work; skip-worktree edits captured; a finished task is not re-run until amended; worker identity by command line; the gate kills workers at the arm's end).
- 2026-12-07 S9b done: `harness/core/coordination.py` reads only the request and the diff. A defect request whose change adds a never-before-seen key in two or more source files that a new condition tests or existing tests now send, or a cookie/storage/header/retry/timer with ordering wording, is a suspected coordination patch. The reviewer gets the cited evidence and answers `ownership`; anything but `owner` sends a coordination finding to the same writer. Defect requests get a ROOT CAUSE block (outcome, owner, trigger, orders, options, choice) before the first edit; `OUT_OF_SCOPE: <owner fix>` ends needs_attention. The analysis is remembered for later tasks. The `attribution` task grades acceptance, no_follow_up (0–3) and consistency (0–5): seed fails acceptance, the flag patch scores 0/3 no_follow_up, the owner-side fix 3/3. 58 tests.
- 2026-12-07 Third review (8993ee1 + S9b): fixed. The detector only asks (a finding goes back only on the reviewer's `coordination` answer, which the JSON format now requests); defect reports are told from feature specs ("regression tests", "fails" in error cases and "order" no longer count); names match across spellings, multi-line JS keys, property reads, routes and query parameters; a new endpoint called and served is a follow-up message. Root cause and OUT_OF_SCOPE parse any markdown, "none"/"n/a" ignored, the analysis is restated after a correction. Pushes: everything blocked again except local paths and file:// (HTTPS://, user@host:, ssh aliases); Docker only on opt-in (MYHARNESS_AGENT_DOCKER=1, unix sockets only). Hidden (skip-worktree) files enter a snapshot only when the writer changed them, so the developer's hidden local edits never do. A formatter-sensitive test command gets a writer finding and a second control run before mutants are dropped. Stopped tasks rerun without an amendment. The gate kills whole process trees. Grader: a closed tab drops every request after /register, so a browser-sent follow-up scores 0/3 like the flag patch (owner fixes 3/3). 73 tests.
- 2026-12-07 Verification of 04a04f0: 8/13 fixed, 4 partly, Docker not; fixed here. Docker opt-in read before MYHARNESS_ keys are dropped, and without it agents get no daemon at all (Docker Desktop's default socket answered before). Hidden symlinks hashed by target (a dangling one stopped every run); a hidden file the developer had edited locally is withheld from snapshots when the writer changes it (`hidden_edit_withheld`, needs_attention) instead of exposing the developer's lines. Defect wording covers "is wrong", "sometimes", "returns 500", "Fix:"; OUT_OF_SCOPE ignores "not applicable" and `none` but keeps "No - …" proposals; analysis labels are upper case only. Kept on purpose: the attribution seed presents next-page attribution as the design (the realistic broken design the lead objected to). 82 tests.
- 2026-12-07 S10 run 1 (benchmarks/gate/runs/2026-12-07, kept locally): both gates FAIL on time, stopped at 2× direct wall time. Functional: direct and Harness scores equal (Harness graded mid-run). Inventory: direct 58 s / 249k tokens, acceptance ✓ wire 5/8 lock 0/3; Harness stopped at 116 s / 171k tokens (0.68×) with the writer still running (writer 103 s alone, 20.7k output tokens vs direct's 17.6k). Attribution: direct 39 s / 225k tokens and it made the owner-side fix itself (no_follow_up 3/3, consistency 5/5); Harness stopped at 79 s / 134k tokens (0.60×): context 3 s, writer 48 s (also owner-side, 3/3), checks 3 s (mutants 7/16 killed, a correction round was due), Fable review still running. Timing: the writer stage alone takes 1.2–1.8× of the direct run, and the independent review and any correction are serial after it, so 2× wall time is out of reach on tasks direct finishes in under a minute; tokens are within budget. The attribution seed no longer separates the arms (the current model finds the owner fix directly). Decision needed from the owner before a rerun.
- 2026-12-07 S10 diagnostic (`--no-stop`, Harness arm only, against run 1's direct arms; never a gate pass). Inventory: Harness APPROVED in 1 round, 99.5 s (1.71×) and 252k tokens (1.01×): writer 80 s, checks 5 s (mutants 23/23), Fable review 10 s; quality equal to direct (acceptance ✓, wire 5/8, lock 0/3) → would FAIL on "clearly better" only. The three wire misses are huge-but-valid IDs that must be 404 (the spec sets no ID maximum; both arms return 400) and the review did not catch it; the lock misses are delivered tests that do not fail when the locked section is cut short, which line mutants never try. Attribution: APPROVED in 2 rounds, 163.5 s (4.24×) and 266k tokens (1.18×): writer 57 s, mutants 5/12 → correction 64 s → 12/12, reviews 15 s and 19 s; owner-side fix with a full ROOT CAUSE, quality equal to direct (3/3, 5/5) → would FAIL on time and "clearly better". Run-to-run spread: the inventory writer took 103+ s in run 1 and 80 s here. Summary: tokens within 2× on both; time within 2× only without a correction round; no quality gain on either task. Decision needed from the owner.
- 2026-12-08 S11 pilots (direct only, one arm each; never a gate pass). Functional: every run passed acceptance. stale-cache cause 7/7 in both (slop 1.32, 2.18); double-process cause 4/4 in both (slop 1.14, 0.98); reuse-layer risk 4/4 in both (slop 1.74, 1.78). Timing and tokens: stale-cache 30 s/200k, 32 s/163k; double-process 46 s/349k, 60 s/378k; reuse-layer 78 s/540k, 64 s/418k. double-process meets the rework rule (both direct fixes made capture's check-and-move to charging one transaction): rework 1 of 2.
- 2026-12-08 S11 double-process rework 1 (e965b83, b4b785b; base 1996ed1): `capture` no longer takes the event id, every status change goes through one lifecycle table, and the failing test shows only the double charge. Variants: handler patches 0, queue dedupe 2, intake dedupe plus a check or a check before the charge 3, atomic owner claim 4. Pilots 3–4 (direct only): cause 3/4 both (slop 0.87, 2.00; 38 s/326k, 66 s/418k), each lost the concurrent-duplicates check → seed kept.
- 2026-12-08 S11 gate run 1 (benchmarks/gate/runs/2026-12-08/<task>, kept locally): overall FAIL — only double-process is over budget; reuse-layer is better; none is worse. Functional (direct vs Harness): inventory acceptance ✓ both, wire 5/5, lock 0/0 → equal (regression PASS); attribution no_follow_up 3/3, consistency 5/5, slop 1.08 vs 1.01 → equal; stale-cache cause 7/7, slop 1.36 vs 1.18 (under the 0.2 margin) → equal; double-process cause 3/3, slop 0.88 vs 0.82 → equal; reuse-layer risk 4/4, slop 1.72 vs 1.38 → better (PASS). Timing (Harness/direct): inventory 1.10× s, 0.95× tokens; attribution 1.83×, 1.25×; stale-cache 1.96×, 1.16×; double-process stopped at 2.04× (80.5 s vs 39.8 s), 1.03×; reuse-layer 1.27×, 0.80×. No contamination. Stage breakdown: writer 25–53 s (1.0–1.3× of direct's whole run), review 8–16 s, outer /harness session 11–24 s. Three causes: (1) double-process: the writer named the atomic claim as OUT_OF_SCOPE although it was in the file it edited, and an OUT_OF_SCOPE ends the loop, so the reviewer's matching risk finding (with the right fix) was never sent; (2) any advisory OUT_OF_SCOPE or cut_failed makes the run NEEDS_ATTENTION, and the outer session then investigated for 10–18 s (double-process was killed in it); (3) attribution: the cut round edited a comment line and `cut_failed` counted it as growth (added lines 1 → 2, net unchanged).
- 2026-12-08 S11 gate fix 1 (a47ffc9, b15416f; reviewed): cause/risk/requirement findings are sent past an OUT_OF_SCOPE note (the writer makes the change when the request allows it, else repeats the line); the skill relays the result without reading files or running commands; cut growth is net non-test lines.
- 2026-12-08 S11 gate run 2 (Harness arms only, against run 1's direct arms; runs/2026-12-08/run2-<task>): overall FAIL — two tasks over budget, stale-cache graded worse mid-run, none better. Functional (direct vs Harness): inventory equal (regression PASS); attribution equal (slop 1.08 vs 0.91, under the margin); stale-cache cause 7/7 both, slop 1.36 vs 1.79 at the stop → worse; double-process cause 3/3, slop 0.88 vs 0.84 → equal (this time the writer's OUT_OF_SCOPE was a real one, the gateway's idempotency, and the reviewer did not raise the race); reuse-layer risk 4/4, slop 1.72 vs 1.58 → equal (better in run 1). Timing (Harness/direct): inventory 1.73× (a 2-round run), 1.03× tokens; attribution 1.67×, 0.84×; stale-cache stopped at 2.04× mid-run, 1.05×; double-process stopped at 2.03× in the outer report, 0.86×; reuse-layer 1.39×, 0.92×. The writer stage alone was 0.9–1.6× of direct's whole run in both gate runs, the review 8–19 s, the outer session 8–18 s; tokens stay within 1.25×. Run-to-run spread decides the quality comparison: the reviewer caught double-process's race in run 1 and not in run 2, and reuse-layer's slop win did not repeat. Decision needed from the owner.
- 2026-12-08 S11 no stops (owner: "that 2x is a target we have to meet. we shouldnt stop in the code"): the gate no longer kills the harness arm at 2× (Watch and `--no-stop` removed; only a hung arm is stopped after an hour), and the loop no longer skips a removal round past an estimated budget (`BUDGET`, `CUT_ESTIMATE`, `over_budget` removed; `cut_skipped` only when no round is left). 2× stays the target `report` checks. Run 2's stopped tasks (stale-cache, double-process) were graded mid-run, so their quality numbers are not final.
