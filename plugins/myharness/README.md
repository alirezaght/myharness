# myharness plugin (Claude Code, Codex, Antigravity and Gemini CLI)

`/harness <request>` implements a request with independent verification at near-direct cost.

## Reviewer availability

Claude Code can run the packet-only reviewer. Codex, Gemini CLI and Antigravity writers
remain available. Select `--reviewer-host claude` on those hosts if a signed-in Claude CLI
is available. Otherwise Harness preserves edits, reports unavailable review and returns
NEEDS_ATTENTION. There is no automatic switch to a different provider.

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

Antigravity (`agy`):

```sh
# Copy or link plugins/myharness into ~/.gemini/config/plugins/myharness
# (uses plugin.json, hooks.json PreInvocation intake, and --host agy)
```

Gemini CLI (`gemini`):

```sh
# Install plugins/myharness as a Gemini CLI extension (gemini-extension.json)
# and run with --host gemini
```

Prerequisites: `git` and Python 3.13 or later.

## What happens on `/harness <request>`

1. The prompt intake hook (`scripts/intake.py`, via `hooks/hooks.json` in Claude Code,
   `hooks/codex-hooks.json` in Codex, or `hooks.json` `PreInvocation` in Antigravity) records the
   request verbatim as a task in `<git dir>/myharness/state.db` and tells the session the task id.
   It never blocks a prompt.
2. The `harness` skill asks only the open questions that would change what gets built, records
   the answers with `harness amend`, and runs `harness run <task>`.
3. `harness run` does the rest in code:
   - One writer session (restricted tools, least privilege) gets a cause-first brief. It finds the
     cause and makes the smallest change there, reusing existing code, with tests. It ends with a
     CHANGE block: the cause or place, the owner, the change and what it reuses.
   - Harness captures the change on a private ref (amended re-runs preserve the task's original
     start snapshot on the same `HEAD`). Model-free checks—slop (including near-duplicate logic
     and speculative locks), security & scalability risks (including missing sibling auth guards,
     N+1 loop I/O, unbounded reads, and I/O in locks/transactions), repo-agnostic module boundary
     checks (cycles, reversed dependencies, cross-module private access, mixed I/O in pure
     modules), coordination checks, and static test-quality checks—hand their finds to the review
     as cited questions.
   - In parallel, Harness runs the scoped delivered tests on a frozen copy (linking top-level and
     nested `node_modules`/`.venv`, classifying missing test tooling or untouched pre-existing
     base failures as advisory) and asks one fresh, tool-less reviewer on a different model. Large
     diffs are prioritized production-first and split into parallel review batches; round-2
     re-reviews send only the correction diff plus a whole-change summary. Mutants run too, only
     with `harness run --mutants` (reusing one frozen copy per worker and targeting covering tests).
   - Findings go back to the same writer session (2 rounds by default). A round that only removes
     code is not reviewed again. It must add nothing. With no round left, Harness lists the removal
     candidates and approves the change.
   - The import-aware context graph gives the writer and the reviewer cited code, sibling
     conventions, tests, decisions and file/package-level findings from earlier tasks.
4. The session gets one result line and a few lines below it:
   - APPROVED or NEEDS_ATTENTION;
   - the size (`+added/-removed` lines), the tests, the review, the tokens and seconds;
   - the open findings and the removal candidates not made;
   - on `cut_failed` (the removal round broke the tests or grew the change), a restore line. It
     names the `git restore` command for the files that round changed, and the files it added for
     you to delete.

   The change is left uncommitted in your checkout; Harness never rewrites it.

## Watching a run & live logical diagram (0 model tokens)

While `harness run` or `harness wait` works it prints short progress lines: Harness's stages,
the writer's current action, each edit and command, test results with the first failing test, the
review's verdict and the elapsed time. Harness also builds a zero-token **logical architecture
diagram** (`progress.diagram.json`) from the context graph, diff stats, `CHANGE` block, and test
results (`Callers → Changed / Owner → Reused / Dependencies ← Tests`)—live during the run and
verified after each round.

- **Claude Code (terminal and desktop app):** a native pane beside the chat (`hooks/progress.tsx`)
  that opens by itself when `/harness` is sent (or a `harness run` starts), fills with the run's
  steps and logical flow, and follows the run to its result even when the command runs in the
  background. A card under the command's row and the status line carry the same steps. All 0
  tokens. If the pane was closed, the model's `harness_progress` tool opens it again. `harness
  view` still serves the Progress / Diagram / Summary page on 127.0.0.1 for a browser.
- **Antigravity (`agy`):** native `sidecar_sdk` Auxiliary Side Pane (`sidecars/harness_progress/`,
  themed via host `preload.js` tokens) with Progress, interactive Diagram (clickable node inspector
  and Copy Mermaid), Summary, and recent-runs switcher, toggled via `[Harness](sidecar://myharness/harness_progress/)`
  (0 tokens, no MCP server added).
- **Codex:** native MCP Apps widget (`codex-mcp.json`, `harness.core.widget`) with the same
  Progress / interactive Diagram / Summary views and 1 s local clock (0 tokens per refresh).
- **Gemini CLI / any terminal:** native `/harness` slash command (`commands/harness.toml`), styled
  ANSI rounded-box card in `harness watch [task]`, and `harness diagram [task] [--mermaid]`
  (0 tokens, no MCP server added).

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

The writer and the reviewer run in your repository with its own instructions: `CLAUDE.md`,
`AGENTS.md`, `GEMINI.md` and `.claude/rules`. The writer can also use the repository's skills and
agents. Your global user instructions, user plugins, hooks, MCP servers and credentials (including
pattern-matched `*_API_KEY`, `*_SECRET`, `*_TOKEN`, `*_PASSWORD`, `DATABASE_URL`) are left out:
they belong to your own session. Set `MYHARNESS_TEST_SANDBOX=1` to additionally run `run_tests`
under macOS `sandbox-exec` or Linux `bwrap` (denying credential directories and non-loopback
network).

Models (explicit defaults—not inherited from user settings):
- **Claude (`--host claude`)**: `opus` (`high`) writes, `fable` (`medium`) reviews.
- **Codex (`--host codex`)**: `gpt-6.2-sol` (`high`) writes, `gpt-6.3-astra` (`medium`) reviews.
- **Antigravity (`--host agy`) & Gemini CLI (`--host gemini`)**: `gemini-4-neon-medium` writes, `gemini-4-neon-xhigh` reviews.

Override for any session via CLI flags or chat (`--host`, `--reviewer-host`, `--writer-model`, `--writer-effort`, `--reviewer-model`, `--reviewer-effort`). Any unavailable default falls back cleanly to the host CLI's default model.

## Commands

`${CLAUDE_PLUGIN_ROOT}/scripts/harness` (Claude), `./scripts/harness` (Antigravity / Gemini), or
the Codex skill's launcher:

| Command | What it does |
|---|---|
| `harness run [task] [--host claude\|codex\|gemini\|agy] [--reviewer-host ...] [--spec-file F\|-] [--docker]` | implement and verify a task (`--docker`: let the agents and the test command reach the local Docker daemon, for tests that start containers; off by default) |
| `harness amend <task>` | append clarifications (stdin) to a task's request |
| `harness wait [task]` / `harness watch [task]` | wait for or watch a running task's live card & diagram |
| `harness record` | record the request on stdin as a task and print its id (what the prompt hook does) |
| `harness view [task]` | print the address of the run's live page (Progress, Diagram, Summary) for a browser pane |
| `harness diagram [task] [--mermaid]` | print a task's zero-token logical architecture diagram |
| `harness evolve [--report\|--propose [--branch]\|--reject ID]` | mine recurring findings & noisy checks; propose verified repo-local or core rules |
| `harness status [task]` | the stored result of a task |
| `harness context [task]` | the context packet a writer would get (request on stdin without a task) |
| `harness run --mutants` | also run fast worker-reused, test-targeted diff mutants |
| `harness run --no-context` | run without the context graph (for comparison) |

Exit codes: 0 approved, 2 needs attention, 3 stop (safety or setup; the message names the remedy).
