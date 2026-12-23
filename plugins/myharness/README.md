# myharness plugin (Claude Code, Codex, Antigravity and Gemini CLI)

`/harness <request>` implements a request with independent verification at near-direct cost.

## Reviewer availability

Each host uses its own writer and reviewer models by default. To mix hosts, pass
`--host codex --reviewer-host claude`, for example. Use `--writer-model` and
`--reviewer-model` to override either model independently. If the reviewer CLI is missing,
Harness warns before writing and continues with checks. An unreviewed change is reported
as `NEEDS_ATTENTION`.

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
For a marketplace install the skill lives at
`$CODEX_HOME/plugins/cache/myharness/myharness/<version>/codex-skills/harness/SKILL.md`
(`CODEX_HOME` defaults to `~/.codex`). If Desktop's skill catalog omits the second
`myharness` and reports a missing file, use the absolute skill and launcher paths
printed by the hook on a `$harness` request. Both come from the running plugin.
The launcher is `scripts/harness` under that same version directory.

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
   - In parallel, Harness runs the scoped delivered tests on a frozen copy (a throwaway Git
     repository at the captured commit, linking top-level and nested `node_modules`/`.venv`,
     classifying missing test tooling as advisory) and asks one fresh, tool-less reviewer on a
     different model. A failing check is run once on the base commit: a failure that occurs there
     the same way is a note, and only failing tests the base does not have go to the writer. Large
     diffs are prioritized production-first and split into parallel review batches; round-2
     re-reviews send only the correction diff plus a whole-change summary. Mutants run too, only
     with `harness run --mutants` (reusing one frozen copy per worker and targeting covering tests).
   - When a review lists code it could not see, Harness finds that code in the capture and shows it
     to the same reviewer once (about 3k tokens at most; tracked files only, never secret-like or
     vendored paths). That answer is the review's final verdict. The result notes how many items
     were served and what was not; the follow-up uses no correction round.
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

## Questions before a run

The host asks about decisions that change what a user sees or what data is affected. It
keeps one task ID when recording the request, appending decisions and launching the writer.
A host can report its intake outcome with --intake clear, --intake answered or --intake assumed.
The receipt stores this outcome and the request revision. Direct runs default to unreported.
The CLI does not start a conversation. An amendment can also contain issue context or a later
correction, so amendment counts alone cannot measure interview quality.

For scripts, `run` and `wait` return 0 for approved, 2 for needs attention, 3 for
a stop, missing worker or setup failure, and 4 for a worker still running at the deadline.
Plugin launchers pass `--plugin-wait` to both commands. A pending text poll then returns 0
with “still running”, the active stage and the next wait command. Only the final receipt
can confirm approval. Continue waiting on the same task. JSON keeps exit 4.

Waiting reads the shared store and worker lock without writing to either. If a sandbox
prevents a status check, retry the same wait with the permissions used to launch the worker.
Recording a request requires write access to the task database and its directory under
the shared Git directory. Once access is available, retry the original record command.

File and line totals cover the complete checkout diff since the task started. When the
writer reports file edits, Summary lists other captured paths as possible concurrent edits
(`possible_concurrent_files` in the receipt). Shell commands and generators can also produce
these paths. A second edit to the same file cannot be distinguished. The warning leaves the
checkout, checks and review unchanged.

## How it works

While the writer works, **Writer’s draft** shows up to three recent public messages or plan
updates, newest last. **Step** marks the active checklist item from Antigravity, Gemini CLI
or Claude Code. Claude writers use a session-local checklist. **Plan** marks the first
unchecked Codex item, which may still be pending. If the writer sends neither messages nor
a plan, the file graph can still appear before the text. The draft starts fresh each round.
Once Harness captures the change, the writer’s account of that change replaces the draft.

The writer can include a compact example in its existing reply. How it works shows the question,
the decision and a concrete input when supplied. Select a case to see its outcome. The explanation
can call out changed values, preserved behavior and trade-offs. Ordered interactions can include
**Before** and **After** steps with actor columns where space permits. State changes appear as
labelled rows. Simple edits and older runs can use the writer's change sentence.

The versioned snapshot identifies the task, attempt, request revision, round and captured commit.
A provisional explanation appears before checks finish. Checks report the scoped command and
reviewer verdict as they become available. Source locations are checked against the capture for
existence and line range. Execution evidence comes from checks. A correction supplies a fresh
explanation for its capture, and a pending amendment labels the earlier request. The optional
example adds prompt and response text to the existing writer turn.

- Claude Code draws a connected flow on desktop and shows text rows in the terminal.
  Select a branch to highlight it. Show details expands commands, sources and the static file graph.
  A new run opens the pane even when Claude stores the launcher in a shell variable first.
  Waiting for the same run leaves a manually closed pane closed.
- Codex uses the MCP Apps widget. Antigravity uses the harness_progress sidecar.
  Both support keyboard selection and expandable citations. **How it works** draws the file
  graph as soon as file data arrives. Hover over a file to highlight its connections, or
  expand **View source** below the diagram to copy the Mermaid code.
- Gemini CLI uses harness watch or harness diagram with a task ID. The wrapped text lists all cases.
  Use --flow for file relationships, --mermaid for their export and --json for the snapshot.
- The local harness view page uses the Codex renderer. Progress and Summary remain separate.

For native smoke checks, open the Claude Code pane on desktop and in the terminal, the Codex
MCP Apps widget, and the Antigravity sidecar. While checks are still running, switch cases and
expand details. Verify the controls stay selected as evidence updates. Check that the recently
viewed run stays selected in the sidecar while a different task starts. In Gemini CLI, check
`harness diagram <task>` and the live view in a narrow terminal with color disabled.

In result.json, seconds counts monotonic time from acquiring the worker lock through
preparing the receipt, before publishing it. The final progress clock uses the same
value, including on stops. The benchmark separately measures the whole session,
including the interview and startup. Each stage has start and end offsets
in seconds relative to the run. Context can contain graph construction and review can overlap
checks. Adding durations overstates elapsed time. Cache statistics describe the current graph.

Token totals measure volume. Prices depend on the provider and cache rates. Codex input
includes cache reads, so Harness splits off those reads before adding the output. Claude
reports fresh input, cache reads and cache writes separately. For Gemini CLI and agy, when
the event total equals input plus output, cache tokens are already part of input. Legacy
events without a total retain their separate counters. On Codex and agy a resumed turn
reports the usage of the whole thread, so a later round is recorded as what the thread grew
since the turn before. `usage.sessions.<role>.thread_usage` in result.json holds the
thread's last figure, and is empty once the host is seen to report each turn alone. The
original host events remain in the task logs.

## Run history

Codex requests a side panel. If the host keeps the card inline and supports expanding
it, choose **Open side panel**. Reopening Harness from the thread uses its latest run
when the host supplies a thread ID.

Open **History** on the inline Claude Code card to reopen the pane directly at the
run list. You can also use **History** in the Claude pane or compact widget,
Codex widget, Antigravity sidecar or a local
`harness view <task>` page to revisit a run. Progress, How it works and Summary follow
your selection. **Back to live** returns to the current run. A retry gets a separate entry.
Waiting on the same attempt updates a single entry.

On a first run, Codex and Antigravity show **No earlier runs in this session**.
Claude counts the current run in **History**. Claude keeps the
named run cards in this chat and loads saved attempts when a named run starts.
Claude, Codex and Antigravity use snapshots saved
when each attempt finishes, including stopped attempts. History spans linked Git worktrees
in the same repository and conversation. The first run after upgrading imports saved
attempts from that conversation's older worktree indexes. Task lookup for commands stays
local to the current worktree. If the host supplies no conversation ID, only attempts of
the named task are available. Earlier tasks recorded without a session ID stay separate. Opening
an entry reads the saved result and never runs the writer or changes the working tree.

Codex checks for a retry of the displayed task every ten seconds after completion.
Codex and Antigravity show file relationships as edits arrive, before the writer finishes
the explanation. After two minutes without a worker event, the panel shows a notice and
keeps checking. A failed refresh shows a separate connection warning until it recovers.

### Checking a native installation

Use two attempts in the same conversation, including one in a linked worktree. Record the
host and plugin versions. Check a second conversation separately for isolation.

| Host | What to check in the app |
|---|---|
| Codex Desktop | Check the panel on launch, or **Open side panel** on hosts that offer expansion. Reopen Harness from the thread and select the older run. |
| Claude Code | Check **History** on the inline card and compact pane. Close the pane, wait on the current task, then start a new task. Only the new task should reopen it. |
| Antigravity | Pin an earlier run in the sidecar. A new task should leave the selected run in place until **Back to live**. |
| Gemini CLI | Compare `harness watch <task>` and `harness diagram <task>` at a narrow terminal width. Check every outcome and the command in Checks. |

Switch tabs after selecting a saved run and verify the request, example and result agree.
The offline fixtures exercise the adapters and views. Native pane placement also depends
on the installed app.

## Context graph

Harness builds a graph of the repository in code, with no model calls: files, functions and
classes, tests, calls, imports, which tests exercise what (by call or by requested route), files
changed together, and memory of earlier tasks (the developer's clarifications, findings raised by
tests, mutants and reviewers, and the changes made). Facts are cached by blob hash in the task
store, so only changed files are read again. A test command that passed in the check copy is
remembered for its package: until the package's manifest or lock files change, later writers see it,
and Harness runs it when the writer reports no usable command or the chosen one cannot start.

- Before the first edit the writer gets the code, tests, decisions and findings most related to
  the request (about 1.5k tokens at most).
- With each review the reviewer gets what the diff relies on but does not show: shared state and
  the other code using it, the definitions it calls, callers outside the diff, the tests that
  exercise it, and what earlier tasks recorded about those files (about 3k tokens at most).
- Every line is cited (path:line at a commit, or task and source). Memory about a file that has
  changed since is labelled. Secret-like files and vendored folders are never read. Each packet is
  saved in the task folder.
- Memory is pruned each time it is written: at most 40 rows per file and 2,000 per repository,
  resolved findings first (and any older than 90 days), then changes and the writer's accounts,
  then open findings. The developer's decisions are never removed.

## What spawned agents see

The writer works in the repository using the selected host's project instructions.
Harness filters credentials from the child environment, including values matching
`*_API_KEY`, `*_SECRET`, `*_TOKEN`, `*_PASSWORD` and `DATABASE_URL`. Host sign-in is separate.

The commands Harness runs as checks (tests, verification, mutants) run under macOS `sandbox-exec`
or Linux `bwrap` where one can start. `MYHARNESS_TEST_SANDBOX` sets the level, and the result's
`tests` and `verification` records name the one that ran (`sandbox`):

| Setting | Level | What a check cannot do |
|---|---|---|
| unset | `floor` | read the credential folders and files (`~/.ssh`, `~/.aws`, `~/.config/gh`, `~/.claude`, `~/.codex`, `~/.kube`, `~/.docker`, `~/.gnupg`, `~/.netrc`) |
| `1` | `full` | the same, and reach any network but loopback |
| `0` | `none` | nothing is denied |

With `--docker` the floor leaves `~/.docker` readable, and a checkout that itself lies inside one of
these folders stays readable. Two notes report the sandbox; neither stops a run:

- `checks_sandbox_unavailable`: no sandbox could start (no `bwrap`, a container, or already inside
  another sandbox), so the checks ran without one. The detail gives the reason.
- `checks_sandbox_denied`: a failing check was refused a protected path, which the note names, or a
  tool could not start its own sandbox inside this one. `MYHARNESS_TEST_SANDBOX=0` turns the floor
  off.

The sandbox covers the checks only, not the writer's own shell.

Text from the repository and from tools (the context packet with recalled memory, failing check
output, the diff, and the writer's account in the reviewer's packet) is placed in `harness-data`
blocks, and the prompt says not to follow instructions found in them. Text inside a block cannot
close it. The request and your clarifications are not marked.

Reviewers receive the change packet on stdin. Harness applies the selected review host’s
restrictions on each attempt and discards verdicts with reported tool activity.

| Host | Default writer | Default reviewer |
|---|---|---|
| Claude Code | `opus` (high) | `fable` (medium) |
| Codex | `gpt-6.2-sol` (high) | `gpt-6.3-astra` (medium) |
| Gemini CLI | `gemini-4-neon-medium` | `gemini-4-neon-xhigh` |
| Antigravity | `gemini-4-neon-medium` | `gemini-4-neon-xhigh` |

Choose a host or model via `--host`, `--reviewer-host`, `--writer-model`, `--writer-effort`,
`--reviewer-model` and `--reviewer-effort`. A reviewer model fallback retains every
restriction. An unavailable review leaves the edits and test results available.

## Commands

`${CLAUDE_PLUGIN_ROOT}/scripts/harness` (Claude), `./scripts/harness` (Antigravity / Gemini), or
the Codex skill's launcher:

| Command | What it does |
|---|---|
| `harness run [task] [--host claude\|codex\|gemini\|agy] [--reviewer-host ...] [--spec-file F\|-] [--docker]` | implement and verify a task (`--docker`: let the agents and the test command reach the local Docker daemon, for tests that start containers; off by default) |
| `harness run <task> --continue` | one more round, only when you ask for it, on a finished task with open findings or a failed check: the same writer session gets them (and any pending `amend`; a Codex writer's session ends with its run, so a fresh writer takes over with the request and the earlier account), then the whole change is checked and re-reviewed. Ask again for another round while something is still open |
| `harness amend <task>` | append clarifications (stdin) to a task's request |
| `harness wait [task]` / `harness watch [task]` | wait for or watch a running task's live card & diagram |
| `harness record` | record the request on stdin as a task and print its id (what the prompt hook does) |
| `harness view [task]` | print the address of the live page (Progress, How it works, Summary) |
| `harness diagram [task]` | explain behavior and verification. Use `--flow` for file relationships, `--mermaid` for the graph export or `--json` for the snapshot |
| `harness evolve [--report\|--propose [--branch]\|--reject ID]` | mine recurring findings & noisy checks; propose repo-local or core rules replayed on tasks they were not mined from (`needs_evidence` when there are too few), each with its source tasks and a 90-day review date; the report lists learned rules past their date, undated or with low reviewer agreement |
| `harness status [task]` | the stored result of a task |
| `harness stats [--all] [--since DAYS] [--from-version X.Y.Z] [--before-version X.Y.Z] [--json]` | read-only roll-up of recorded runs: status, note codes, review coverage, rounds, usage, signals, outcomes, memory rows by kind, by version and host |
| `harness context [task]` | the context packet a writer would get (request on stdin without a task) |
| `harness run --mutants` | also run fast worker-reused, test-targeted diff mutants |
| `harness run --no-context` | run without the context graph (for comparison) |

Exit codes: 0 approved, 2 needs attention, 3 stop (safety or setup; the message names the remedy).
