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

To be filled with the S10 gate result: direct and /harness tokens, seconds and graded outcome from
`benchmarks/gate`, with the stage breakdown.
