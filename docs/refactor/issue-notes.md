# Issue comments posted at release (v0.2.0, 2026-12-08)

Posted when the refactor branch was merged and released as v0.2.0, so every commit below resolves
on GitHub and #299 cites the measured benchmark. Wording uses "Refs", never a closing keyword.

## #300: LIGHT verifier needs an HTTP port and scenarios

The refactor removes LIGHT and its verifier contract. `harness run` checks a change with the
repository's own test command, reported by the writer (`TEST_COMMAND:`) or detected (pytest, npm,
go, cargo), on a frozen copy of the captured commit; `--mutants` adds diff-targeted mutants of
the changed code. No HTTP surface is assumed. Evidence: `tests/test_core_executor.py`, where every scenario
is a plain pytest change with no server
(`test_surviving_mutants_go_back_to_the_same_writer_until_tests_kill_them`,
`test_mutants_target_only_changed_non_test_code`). Commits b951bd8, f969b9a.

## #301: in-session correction cannot reopen a finished execution task

There is no execution-task state any more. A correction is the same writer session resumed
(`claude -p --resume <session>`) with the findings, inside the same `harness run` (one correction
round by default, `--rounds` for more);
a correction after the run ends is a new `harness run <task>` after `harness amend`. Evidence:
`test_surviving_mutants_go_back_to_the_same_writer_until_tests_kill_them` asserts the second
writer call resumes the first session and names the surviving mutants. Commits b951bd8, e516dce.

## #302: Architect-routed rework needs a fabricated red repro; kind=test wrapper parsing

Both mechanisms are gone with AL. With `--mutants`, a test-strength gap is a surviving mutant, which is itself
the demonstration: the tests pass on a behavior change. The writer strengthens the tests, or
answers `UNOBSERVABLE: path:line why`, which the next fresh reviewer checks. No red run is
required or fabricated. Test output is never parsed for a verdict: only the test command's exit
code counts. Evidence: `test_unobservable_mutant_claim_is_accepted_and_sent_to_the_reviewer`.
Commits b951bd8, 1af539c.

## #286 and #297: fast-tier budgets and the owned-cancellation runner test

The AL fast tier, its verification runner and these tests are deleted (e516dce). The suite is now
`uv run pytest -q tests` (194 tests, about 2 minutes locally), run on Linux and macOS in CI. Nothing
remains to measure against these budgets.

## #299: Claude host exceeds 2× direct on the inventory benchmark

Released in v0.2.0, the cause-first, lean Harness. Benchmark: five tasks, one run per arm, with
Harness compared against plain direct use given the same spec. Since afbf45d5 the 2× is a measured
target, not a stop: the Harness arm always runs to its end.

Final run (gate run 4, 2026-12-08), Harness/direct:

| Task | Quality | Time | Tokens |
|---|---|---|---|
| inventory (no regression) | equal | 1.25× | 0.87× |
| attribution | equal | 1.90× | 1.16× |
| stale-cache | worse (slop 1.71 vs 1.36) | 3.77× | 1.55× |
| double-process | **better** (cause 4/4 vs 3/4) | 5.30× | 1.64× |
| reuse-layer | **better** (slop 1.39 vs 1.72) | 1.54× | 0.90× |

The overall gate still fails, so this issue stays open.

- **inventory:** within 2× in all four runs (1.10–1.73× time, 0.86–0.95× tokens), with no
  regression.
- **Tokens** stay at or below 1.64× on every task.
- **Time** is the open problem. When the reviewer's finding gets a correction round, and that is
  where the quality gain comes from (double-process), the run takes 3.8–5.3× on tasks direct
  finishes in 34–40 s. A writer round is 43–76 s and a review 11–36 s.
- **Across runs 1–4,** the quality outcome on a task varies with one run per arm.

## #257: defect fixes that coordinate around the owner

The lead's case: a CI fix added a browser-sent `account_update` flag, so only that request settled
the server's marker. The owner-side fix (the server attributes when the subject is bound to the
account) needs no follow-up request. What Harness now does on a defect request:

1. The writer ends with a CHANGE block: cause, owner, the messages' arrival in either order,
   twice or never, the owner-side fix and the local patch with what each leaves broken, and the
   choice, which must leave nothing of the defect broken in code it may change. It is told to
   prefer the owner-side fix and to test a follow-up that never arrives.
2. `harness/core/coordination.py` checks the captured diff without a model. Evidence of a
   coordination patch: a name new to the repository (string, object key, property, header, route
   or query parameter, matched across spellings such as `X-Account-Update` / `accountUpdate` /
   `account_update`) used in two source files and tested by a new condition or sent by changed
   existing tests; a new endpoint the change both calls and serves; or a new cookie, browser
   storage, header, retry or timer in a defect fix.
3. The reviewer gets that evidence and the writer's analysis, and answers `ownership`. The
   detector only asks: when the reviewer answers `coordination`, a finding naming the owner-side
   fix goes back to the same writer, which restates its analysis for the change it now delivers.
   Every reviewer also has a checklist item for coordination the detector cannot see. A gap the
   writer's own CHANGE block names for the change it delivers is a finding.
4. An owner-side fix the request rules out is reported as `OUT_OF_SCOPE` and the reviewer sees
   that line. The run ends NEEDS_ATTENTION with the writer's proposal (`owner_fix_outside_scope`)
   for the developer to decide. Cause, risk and requirement findings are still sent first.
5. The root-cause analysis is written to the context graph for later tasks.

Benchmark: `benchmarks/gate/tasks/attribution` reproduces the incident shape, and
`double-process` repeats it behind a job queue.

- **attribution, all four runs:** both plain direct use and Harness fixed it at the owner, with no
  follow-up request (3/3, 5/5).
- **double-process, final run:**
  - Plain use stopped at a status check that leaves the two-worker race (cause 3/4).
  - Harness's reviewer quoted the writer's own note that concurrent workers remain, and the
    correction made the claim atomic (4/4).
  - This took 5.3× direct time.
