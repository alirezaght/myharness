# Issue comments to post at release

Posted when the refactor branch is merged and released, so every commit below resolves on GitHub
and #299 can cite the measured benchmark. Wording uses "Refs", never a closing keyword.

## #300: LIGHT verifier needs an HTTP port and scenarios

The refactor removes LIGHT and its verifier contract. `harness run` checks a change with the
repository's own test command, reported by the writer (`TEST_COMMAND:`) or detected (pytest, npm,
go, cargo), on a frozen copy of the captured commit, plus diff-targeted mutants of the changed
code. No HTTP surface is assumed. Evidence: `tests/test_core_executor.py`, where every scenario
is a plain pytest change with no server
(`test_surviving_mutants_go_back_to_the_same_writer_until_tests_kill_them`,
`test_mutants_target_only_changed_non_test_code`). Commits b951bd8, f969b9a.

## #301: in-session correction cannot reopen a finished execution task

There is no execution-task state any more. A correction is the same writer session resumed
(`claude -p --resume <session>`) with the findings, inside the same `harness run`, at most twice;
a correction after the run ends is a new `harness run <task>` after `harness amend`. Evidence:
`test_surviving_mutants_go_back_to_the_same_writer_until_tests_kill_them` asserts the second
writer call resumes the first session and names the surviving mutants. Commits b951bd8, e516dce.

## #302: Architect-routed rework needs a fabricated red repro; kind=test wrapper parsing

Both mechanisms are gone with AL. A test-strength gap is a surviving mutant, which is itself
the demonstration: the tests pass on a behavior change. The writer strengthens the tests, or
answers `UNOBSERVABLE: path:line why`, which the next fresh reviewer checks. No red run is
required or fabricated. Test output is never parsed for a verdict: only the test command's exit
code counts. Evidence: `test_unobservable_mutant_claim_is_accepted_and_sent_to_the_reviewer`.
Commits b951bd8, 1af539c.

## #286 and #297: fast-tier budgets and the owned-cancellation runner test

The AL fast tier, its verification runner and these tests are deleted (e516dce). The suite is now
`uv run pytest -q tests` (32 tests, about 23 s locally), run on Linux and macOS in CI. Nothing
remains to measure against these budgets.

## #299: Claude host exceeds 2× direct on the inventory benchmark

Gate run 1 of the cause-first, lean Harness (2026-12-08, one run per arm). Harness/direct:
inventory 1.10× wall time, 0.95× tokens, quality equal (no regression); attribution 1.83×, 1.25×;
stale-cache 1.96×, 1.16×; double-process stopped at 2.04×, 1.03×; reuse-layer 1.27×, 0.80× and
better on slop. Stage breakdown: writer 1.0–1.3× of the direct run, review 8–16 s, the outer
/harness session 11–24 s. (Updated with the final run at release.)

## #257: defect fixes that coordinate around the owner

The lead's case: a CI fix added a browser-sent `account_update` flag, so only that request settled
the server's marker. The owner-side fix (the server attributes when the subject is bound to the
account) needs no follow-up request. What Harness now does on a defect request:

1. The writer writes a ROOT CAUSE block before the first edit: outcome, owner, trigger, both
   arrival orders plus duplicate and lost, owner-side vs local options, and the choice. It is told
   to prefer the owner-side fix and to add a test where the follow-up never arrives.
2. `harness/core/coordination.py` checks the captured diff without a model. Evidence of a
   coordination patch: a name new to the repository (string, object key, property, header, route
   or query parameter, matched across spellings such as `X-Account-Update` / `accountUpdate` /
   `account_update`) used in two source files and tested by a new condition or sent by changed
   existing tests; a new endpoint the change both calls and serves; or a new cookie, browser
   storage, header, retry or timer in a defect fix.
3. The reviewer gets that evidence and the writer's analysis, and answers `ownership`. The
   detector only asks: when the reviewer answers `coordination`, a finding naming the owner-side
   fix goes back to the same writer, which restates its analysis for the change it now delivers.
   Every reviewer also has a checklist item for coordination the detector cannot see.
4. An owner-side fix outside the request's scope ends NEEDS_ATTENTION with the writer's proposal
   (`owner_fix_outside_scope`), for the developer to decide.
5. The root-cause analysis is written to the context graph for later tasks.

Benchmark: `benchmarks/gate/tasks/attribution` reproduces the incident shape. Measured numbers are
added at release (S10).
