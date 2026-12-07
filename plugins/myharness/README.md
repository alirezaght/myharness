# myharness plugin (Claude Code and Codex)

`/harness <request>` implements a request with independent verification at near-direct cost.

## Install

Claude Code:

```sh
claude plugin marketplace add alirezaght/myharness
claude plugin install myharness@myharness
```

Codex:

```sh
codex plugin marketplace add alirezaght/myharness
codex plugin add myharness@myharness
```

In Codex, review and trust the plugin's UserPromptSubmit hook once (`/hooks`).

Prerequisites: `git` and Python 3.11 or later.

## What happens on `/harness <request>`

1. The UserPromptSubmit hook (`scripts/intake.py`) records the request verbatim as a task in
   `<git dir>/myharness/state.db` and tells the session the task id. It never blocks a prompt.
2. The `harness` skill asks only the open questions that would change what gets built, records
   the answers with `harness amend`, and runs `harness run <task>`.
3. `harness run` does the rest in code:
   - one writer session (restricted tools, least privilege) implements the request and its tests;
   - Harness captures the change, then in parallel runs the delivered tests and diff-targeted
     mutants on a frozen copy, and asks a fresh, tool-less reviewer on a different model;
   - findings go back to the same writer session, at most two corrections;
   - the context graph gives the writer and the reviewer the cited code, tests, decisions and past
     findings that matter for the request.
4. The session gets one result line: APPROVED or NEEDS_ATTENTION, the open findings, the tokens and
   seconds. The change is left uncommitted in your checkout.

Models: in Claude your default model writes and Fable reviews; in Codex Sol writes and Astra
reviews. A reviewer model that is unavailable falls back to your own.

## Commands

`${CLAUDE_PLUGIN_ROOT}/scripts/harness` (Claude) or the Codex skill's launcher:

| Command | What it does |
|---|---|
| `harness run [task] [--spec-file F\|-]` | implement and verify a task |
| `harness amend <task>` | append clarifications (stdin) to a task's request |
| `harness status [task]` | the stored result of a task |

Exit codes: 0 approved, 2 needs attention, 3 stop (safety or setup; the message names the remedy).
