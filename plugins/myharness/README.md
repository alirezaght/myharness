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
   - Harness captures the change, then in parallel runs the delivered tests on a frozen copy
     (diff-targeted mutants too, only with `harness run --mutants`) and asks a fresh, tool-less
     reviewer on a different model;
   - findings go back to the same writer session for one correction (2 rounds by default);
   - the context graph gives the writer and the reviewer the cited code, tests, decisions and past
     findings that matter for the request.
4. The session gets one result line: APPROVED or NEEDS_ATTENTION, the open findings, the tokens and
   seconds. The change is left uncommitted in your checkout.

## Context graph

Harness builds a graph of the repository in code, with no model calls: files, functions and
classes, tests, calls, imports, which tests exercise what (by call or by requested route), files
changed together, and memory of earlier tasks (the developer's clarifications, findings raised by
tests, mutants and reviewers, and the changes made). Facts are cached by blob hash in the task
store, so only changed files are read again.

- Before the first edit the writer gets the code, tests, decisions and findings most related to
  the request (about 1.5k tokens at most).
- With each review the reviewer gets what the diff relies on but does not show: shared state and
  the other code using it, the definitions it calls, callers outside the diff, the tests that
  exercise it, and what earlier tasks recorded about those files (about 3k tokens at most).
- Every line is cited (path:line at a commit, or task and source). Memory about a file that has
  changed since is labelled. Secret-like files and vendored folders are never read. Each packet is
  saved in the task folder.

## What spawned agents see

The writer and the reviewer run in your repository with its own instructions: CLAUDE.md,
AGENTS.md and .claude/rules. The writer can also use the repository's skills and agents. Your
global `~/.claude/CLAUDE.md` and `~/.claude/rules`, user plugins, hooks, MCP servers and
credentials are left out: they belong to your own session.

Models: in Claude your default model writes and Fable reviews; in Codex Sol writes and Astra
reviews. A reviewer model that is unavailable falls back to your own.

## Commands

`${CLAUDE_PLUGIN_ROOT}/scripts/harness` (Claude) or the Codex skill's launcher:

| Command | What it does |
|---|---|
| `harness run [task] [--spec-file F\|-]` | implement and verify a task |
| `harness amend <task>` | append clarifications (stdin) to a task's request |
| `harness status [task]` | the stored result of a task |
| `harness context [task]` | the context packet a writer would get (request on stdin without a task) |
| `harness run --no-context` | run without the context graph (for comparison) |

Exit codes: 0 approved, 2 needs attention, 3 stop (safety or setup; the message names the remedy).
