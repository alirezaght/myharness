"""The only reasons Harness stops a run, classified once (#306).

SAFETY stops end the run: continuing could lose the developer's work, act outside the repository,
expose credentials, or report a result nobody verified. Everything else is ADVISORY: recorded in
the result and the run continues. A new stop must name its kind; there is no third kind.
"""

SAFETY = "safety"
ADVISORY = "advisory"

# Every stop the core can raise, with its kind and the remedy printed to the developer.
CATALOGUE = {
    "not_a_repository": (SAFETY, "Run harness from inside a Git repository."),
    "checkout_moved": (
        SAFETY,
        "The branch or HEAD changed while Harness ran; inspect the checkout "
        "and run `harness run <task>` again.",
    ),
    "writer_failed": (
        SAFETY,
        "The writer session did not finish; read its log under the task folder and rerun.",
    ),
    "host_signed_out": (
        SAFETY,
        "Sign in to the host CLI (claude, codex, gemini or agy) and rerun.",
    ),
    "unknown_task": (SAFETY, "Start the task with /harness <request>, or pass --spec-file."),
    "no_commits": (SAFETY, "Commit at least once, so the change has a base, and rerun."),
    "git_failed": (
        SAFETY,
        "A Git command failed while capturing or diffing the change; the detail names it. "
        "Fix the repository state and rerun.",
    ),
    "internal_error": (
        SAFETY,
        "Harness hit an unexpected error; the traceback is in the task folder (error.txt). "
        "Please report it.",
    ),
    "writer_committed": (
        ADVISORY,
        "The writer committed its work; the review covers it and the commits stay in your history.",
    ),
    "no_changes": (ADVISORY, "The writer changed nothing; the result reports it."),
    "no_test_command": (ADVISORY, "No behavioral test command was found; tests did not run."),
    "check_command_ambiguous": (
        ADVISORY,
        "The reported shell command can hide a check failure. Harness skipped it and looked "
        "for a test command it could verify independently.",
    ),
    "tests_failed": (ADVISORY, "Delivered tests fail; findings go back to the writer."),
    "verification_failed": (ADVISORY, "The verification command fails on the captured change."),
    "verification_environment_failed": (
        ADVISORY,
        "The verification command could not run in the frozen check copy, or it fails the same "
        "way on the base commit without running a test. Run it locally.",
    ),
    "preexisting_verification_failure": (
        ADVISORY,
        "The verification command fails the same way on the base commit, so the change did not "
        "cause it. The writer is told once when the output names a file it changed.",
    ),
    "reviewer_unparsed": (
        ADVISORY,
        "The reviewer reply had no verdict; a run cannot end approved on a review without one.",
    ),
    "reviewer_retried": (
        ADVISORY,
        "A reviewer reply had no verdict; the batch was reviewed again by a fresh reviewer.",
    ),
    "review_unverified": (
        ADVISORY,
        "The reviewer could not check these from its packet (code it was not shown); they are "
        "listed, not counted against the change.",
    ),
    "review_evidence_served": (
        ADVISORY,
        "The reviewer was shown the code it had listed as unverified; its answer to that is the "
        "review's verdict and findings.",
    ),
    "review_unverified_forwarded": (
        ADVISORY,
        "Concerns the reviewer could not confirm, and that name code or quote something the change "
        "touches, were given to the writer's correction round to check: the first of every review "
        "batch, then the ones about the changed lines and then the others, each batch in turn. "
        "The note counts the ones sent, the ones that qualified and every unverified item; the "
        "verdict does not depend on them.",
    ),
    "review_evidence_failed": (
        ADVISORY,
        "The reviewer's follow-up on the code it had listed as unverified failed or gave no "
        "verdict; its first verdict and findings stand.",
    ),
    "reviewer_failed": (
        ADVISORY,
        "The reviewer did not finish; a run cannot end approved on a review that did not finish.",
    ),
    "reviewer_isolation_failed": (
        ADVISORY,
        "Check the reviewer's effective tool and MCP configuration before using it again.",
    ),
    "mutants_failed": (
        ADVISORY,
        "The mutant run failed; the result reports the tests without mutation evidence.",
    ),
    "mutants_unsupported": (ADVISORY, "No mutable changed code was found; mutation was skipped."),
    "reviewer_fallback": (
        ADVISORY,
        "The reviewer model was unavailable; the user's model reviewed.",
    ),
    "writer_fallback": (
        ADVISORY,
        "The default writer model was unavailable; the user's model wrote.",
    ),
    "context_unavailable": (
        ADVISORY,
        "The context graph could not be built; the run went on without it.",
    ),
    "mutants_unreliable": (
        ADVISORY,
        "The tests fail on a reformatted but unmutated copy of these files (a formatter or type "
        "check in the test command); their mutants were left out.",
    ),
    "review_partial": (
        ADVISORY,
        "The diff was too large to review in full; a run cannot end approved on a review that "
        "was cut.",
    ),
    "review_long_lines": (
        ADVISORY,
        "Lines too long to read (minified or generated output on one line) were shown to the "
        "reviewer without unchanged text of theirs. Nothing that changed was left out for that, "
        "and the review is not partial for it.",
    ),
    "correction_failed": (
        ADVISORY,
        "A correction round did not finish; the last checked change and its findings are reported.",
    ),
    "continue_thread_unavailable": (
        ADVISORY,
        "The earlier writer's thread was not resumed; a fresh writer got the request, the earlier "
        "account of the change and the open findings instead.",
    ),
    "rounds_exhausted": (ADVISORY, "Findings remain after the last correction; they are reported."),
    "findings_repeated": (
        ADVISORY,
        "The last correction left the same finding the writer was sent, so more rounds will not "
        "help: the writer lacks something. Answer it with `harness amend <task>` (paste the "
        "missing content or decision) and rerun.",
    ),
    "blocked_input": (
        ADVISORY,
        "The writer stopped because input it needs is missing and it would not guess. Answer the "
        "question with `harness amend <task>` (paste the content inline) and rerun; no review "
        "or correction round was spent on it.",
    ),
    "request_needs_inline_content": (
        ADVISORY,
        "The request points at a command or URL (`gh`, `curl`, a link) the writer's sandbox "
        "cannot run or fetch, so it may never see that content. Paste the content into the task "
        "with `harness amend <task>` before running.",
    ),
    "check_command_replaced": (
        ADVISORY,
        "The selected test command could not run in the frozen check copy; the checks ran a "
        "different test command.",
    ),
    "verification_command_replaced": (
        ADVISORY,
        "The verification command failed and the writer then reported a different one; the "
        "checks took the new one in place of the old.",
    ),
    "verification_replacement_ignored": (
        ADVISORY,
        "The verification command failed and the writer then reported one that builds or checks "
        "nothing; the checks ran the failed one again.",
    ),
    "check_command_remembered": (
        ADVISORY,
        "The writer reported no usable test command; the checks ran one that passed before in "
        "this repository for the same package, whose manifest and lock files are unchanged since.",
    ),
    "coordination_patch": (
        ADVISORY,
        "The fix adds coordination between components; the reviewer was asked who owns the facts.",
    ),
    "hidden_edit_withheld": (
        ADVISORY,
        "The writer changed a file you hid from Git (skip-worktree or assume-unchanged) after "
        "editing it yourself; that change was not checked or reviewed.",
    ),
    "owner_fix_outside_scope": (
        ADVISORY,
        "The right fix belongs to a component outside the request; decide and amend the task.",
    ),
    "check_unavailable": (
        ADVISORY,
        "A model-free check (slop, risk, coordination, growth, size or restore) failed; the run "
        "went on without it.",
    ),
    "cut_failed": (
        ADVISORY,
        "The removal round failed the suite or grew the change. Your checkout keeps it; the "
        "result's restore command brings back the files the round changed from the capture before "
        "it, and lists the files the round added for you to delete.",
    ),
    "cut_skipped": (
        ADVISORY,
        "No correction round was left for the removal findings; the change is approved and the "
        "removal candidates are listed for you.",
    ),
    "checks_environment_failed": (
        ADVISORY,
        "The test command could not run (a missing command, tooling or dependencies in the "
        "frozen check copy), or it fails the same way on the base commit without running a "
        "test. That is not a defect of the change, and the tests did not run; run the suite "
        "locally to verify.",
    ),
    "checks_container_unreachable": (
        ADVISORY,
        "The tests need a container runtime (Docker) this run cannot reach, so they errored at "
        "setup; that says nothing about the change. Agents get no Docker unless the run is "
        "started with `--docker` (and the daemon is running): rerun with it, or run the suite "
        "locally to verify.",
    ),
    "checks_sandbox_unavailable": (
        ADVISORY,
        "The OS sandbox for check commands could not start here, so they ran without it and could "
        "read your credential folders. `MYHARNESS_TEST_SANDBOX=0` turns the sandbox (and this "
        "note) off.",
    ),
    "checks_sandbox_denied": (
        ADVISORY,
        "A failing check was refused something by the sandbox checks run in, which may be why it "
        "failed. `MYHARNESS_TEST_SANDBOX=0` turns the floor off.",
    ),
    "preexisting_test_failure": (
        ADVISORY,
        "The same tests fail on the base commit, so the change did not cause the failure. The "
        "writer is told once when the output names a file it changed.",
    ),
    "test_command_placeholder": (
        ADVISORY,
        "The reported TEST_COMMAND still holds a placeholder such as <url>, so it cannot run as "
        "written; the detected test command ran instead. Report a command with the real value, or "
        "run that step yourself.",
    ),
    "unsafe_test_command": (
        ADVISORY,
        "The reported TEST_COMMAND looked unsafe and was skipped; run tests manually or pass a "
        "plain test command.",
    ),
    "heavy_build_not_rerun": (
        ADVISORY,
        "The reported TEST_COMMAND is a long-running build command already verified by the writer "
        "in this round; checks did not re-run it.",
    ),
}


class Stop(Exception):
    def __init__(self, code, detail=""):
        if code not in CATALOGUE:
            raise ValueError(f"unclassified stop {code!r}")
        self.code = code
        self.kind, self.remedy = CATALOGUE[code]
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)

    def record(self):
        return dict(code=self.code, kind=self.kind, detail=self.detail, remedy=self.remedy)
