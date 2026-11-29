# AL step driver: AL drives its own stages (#184)

## Intent and why

About a third of every AL run's cost is the supervisor, the session that drives AL one command
at a time. In the #184 benchmark, a build run takes 40–60 supervisor turns. Each turn re-reads
about 100k tokens of fixed context: Claude Code's system prompt, the owner's plugins and skills,
and the AL skill. The supervisor also decides each next command itself, and every
misunderstanding costs a refused round trip. #186 and #188 were exactly that.

With the step driver, AL owns the sequence. A single command runs all deterministic work up to
the next moment an agent or the owner is genuinely needed. It hands the session exactly one thing
to do, then continues when given the result. The session becomes a thin relay: about one turn per
agent, instead of one turn per AL command.

## Goals

1. **`al step`.** It advances a run through every step that needs no agent or owner judgment,
   then stops with exactly one of:
   - a **dispatch**: which role, the prompt file, and where the result goes;
   - an **input request** for the owner, with the question;
   - **done**: approved, stopped or escalated, with the summary.
2. **`al step --result FILE`.** It records the dispatched agent's result, validates it, and
   continues.
3. **Both routes.** The light route and the full route run under the step driver.
4. **Fewer turns.** Supervisor model calls per run ≤ 2 × agent dispatches + 4. On the #184
   benchmark, supervisor cost falls ≥50% against v0.1.85 with no quality loss: hidden tests 44/44,
   and the probe still raises the planted defect.

## Non-goals

- AL launching agents as separate processes (approach A). The session keeps dispatching agents
  in-session, which works in cloud workspaces, on both hosts and with the plugin.
- Changing what any agent is asked to judge, any role's model, or any guard.
- Removing the fine-grained commands. They stay for recovery, unusual cases and tests.

## Anti-goals

- **No bypassed guards.** The step driver must call the same guarded operations the fine-grained
  commands call, and must never skip a check to keep going.
- **No hidden decisions.** A judgment that belongs to the owner or an agent must not be made by
  the step driver. That includes spec readiness, classification, test commands, behaviour
  observations and review verdicts.
- **No misreporting.** A refused or failed step must never be reported as progress.

## Approaches considered

- **A. AL launches agents as separate processes.** The deepest cut, but cloud authentication for
  child processes is unverified (#177), it needs a Codex path, and it loses in-session visibility.
  Rejected for now. Most of this design (AL owning the sequence, result contracts, prompt files)
  would carry over if A is revisited.
- **B. Step driver with the session relaying agents** (chosen, owner's decision).
- **C. Larger bundling commands** (`verify`, `next --do`). Only trims turns.

## Design

### The loop the session runs

```
al step --start --spec SPEC [--route light|full]   # once
loop:
  al step [--result FILE]
    DISPATCH role=<role> agent=<host agent name> prompt=<file> result=<file> -> run that agent
                                                    in-session with the prompt file's contents,
                                                    then `al step --result <file>`
    INPUT    <question> [options] -> ask the owner, then `al step --answer TEXT`
    DONE     approved | stopped | escalated: <summary>
```

The skill's instructions for the session reduce to this loop, plus how to dispatch an agent on its
host. The plugin's in-session agent dispatch (`myharness:al-*` on Claude, the Codex equivalent)
is unchanged.

### What `al step` does itself

`al step` repeatedly computes the run's next required action from its state, using AL's existing
phase rules, recovery descriptors and route. It performs every action that needs no judgment,
through the same guarded functions the fine-grained commands use:
- phase edges;
- gate discovery, plan and runs;
- evidence runs for registered checks;
- writer start, finish and evidence attachment;
- the verify sequence;
- review-start;
- packet issue;
- saving validated reports;
- correction transitions;
- `approved` when every approval gap is closed.

Two rules are strict:
- **On a refusal it stops.** It stops with an INPUT or DISPATCH that resolves the refusal (for
  example, a dispatch to the Engineer naming the failing check), or with DONE stopped. It never
  retries blindly.
- **It prints compactly.** One line per completed action, plus the stop block. Progress detail
  goes to the run log.

### What still needs an agent or the owner

| Need | Who | How the step driver asks |
|---|---|---|
| Spec readiness and route, at start | supervisor (owner's word wins) | `--start` takes the spec and route; INPUT only for a genuine ambiguity |
| Planning (full route) | AL-Architect | DISPATCH with the planning packet as the prompt file |
| Implementation, tests, test command, behaviour observations | AL-Engineer / AL-Builder | DISPATCH with the writer handoff; the result contract carries the test command and observations |
| Review | AL-Architect (light: one review; full: fresh, then comparison as separate invocations) | DISPATCH per stage, each a fresh invocation where independence requires it |
| Corrections | writer | DISPATCH with the findings |
| Owner decisions (spec ambiguity, scope, a stop) | owner | INPUT |

### Agent result contracts

- **Who writes results:** every dispatch names a result file the agent writes.
- **The planning report and review reports** are today's report schemas, and the light review
  report from the light-route design.
- **A writer result** (new, small) lists:
  - the files changed;
  - the broad and focused test commands with scope;
  - the behaviour observations for the scenarios it was given (full route; the templates are in
    its prompt file);
  - any blocker or question.
- **Validation:** `al step --result` validates the result with the existing validators before
  recording. An invalid result yields a DISPATCH back to the same warm agent with the exact
  problems listed, not a bare refusal.

### Prompt files

- **The dispatch prompt** is a file AL writes:
  - the role's packet or handoff;
  - the result-file path and its contract;
  - the bounded `knowledge` slot (#57).
- **The session passes it verbatim.** It does not paraphrase.
- **Independence holds:** the fresh review's prompt never contains the plan or earlier findings.
  It is the same packet the fresh stage receives today.

### Light route under the step driver

A light run is about 3 dispatches: Engineer, light review, and a correction plus re-review only
if blocked. With about 3 INPUT or DONE stops, the target is about 10 supervisor calls, against 40–60 today.

### Recovery and escape hatches

- **Fine-grained commands and `next` stay.** A session can drop to them at any time, and
  `al step` resumes from whatever state they leave.
- **Escalation.** An escalated light run continues under `al step` on the full route.

## Decisions from the builder check (my calls, owner to review)

1. **A turn is a supervisor model call, and prompts pass by path.**
   - A dispatch costs two calls: running the agent, then `al step --result`. The turn target is
     therefore **supervisor calls ≤ 2 × dispatches + 4**.
   - The session tells the agent to read its prompt file ("Your instructions are in FILE"); it
     does not paste the contents. The packet, diff and evidence never enter the supervisor's
     context, which is the point of the cost goal.
2. **The writer plan comes from the session, as today.**
   - The session supplies the writer plan (roles, the files each owns, and which writers may run
     in parallel) with `--start` on the light route. On the full route it supplies it through an
     INPUT stop after planning admission, where it may adopt the planning report's suggestion.
   - Ownership checks are unchanged.
   - One stop may name several dispatches when the writer plan marks them parallel-safe.
   - Builder finalization and the Designer (COMPLEX) follow today's phase order.
3. **`--start` takes today's inputs and records the session's judgments.** It takes the same
   package file as `start`, plus:
   - the spec status;
   - the classification (SMALL / STANDARD / COMPLEX, with the hard part for COMPLEX);
   - the route.

   The driver records these judgments through the same guarded commands. It never makes them.
4. **Operational refusals go to the Builder or stop the run.**
   - Non-code refusals map to a Builder dispatch with the operational task: install locked
     dependencies, extend gate discovery, reconcile an interrupted check.
   - Real infrastructure failure gives DONE stopped, with the refusal and the fine-grained
     recovery command.
   - Tooling questions never become INPUT to the owner.
   - A refusal with no mapping stops with its exact text and recovery command, and the session
     may run that command.
5. **The writer drafts observations; AL attaches the evidence.**
   - The writer's result gives an observation draft per scenario: assertion locations and what
     each run shows. It names the evidence area that exercises them.
   - After AL runs that area's evidence, it attaches the passing run ids itself and records the
     observations with `behavior observe`.
   - This is mechanical binding to the named area's ledger runs, just as `behavior observe`
     already derives source hashes. It is not a hidden judgment.
6. **Agents keep their in-dispatch AL commands.**
   - `progress`, `ask --blocking` and `handoff-record` stay.
   - A blocking question becomes the next INPUT stop.
   - `al step --result` takes `--agent-id` (the id the host returned). AL records the invocation
     and checks the fresh/comparison separation as today.
7. **Harness-driven runs keep today's path.** SKILL.md documents the `al step` loop as the default
   for direct `/al` runs and keeps the fine-grained route for Harness executions.
8. **`approved` is automatic, as today.** The supervisor already records it without asking the
   owner. The step driver records it once every approval gap is closed. Owner INPUT is only for
   genuine spec ambiguity, scope or stop decisions.

## Read-only roles hand back results without retyping (#195, owner's decision to include)

The Architect (and every read-only role) cannot write files: its guard refuses every write, even
into the scratchpad. Today it returns its report inline, and the supervisor retypes it into a file
before `planning report` / `review-fresh --file`. The admitted report is then not byte-for-byte
what the Architect validated, and the text passes through the supervisor's context.

The fix:
- **A single AL command for results.** `inbox put --attempt ID` reads a result on stdin and
  stores it as an immutable artifact in AL's runtime directory, bound to the exact issued attempt
  (role, stage and attempt id).
- **The guard allows that command only.** The read-only guard permits `inbox put` for the
  dispatched read-only role, and nothing else. The role still cannot write to the repository or
  anywhere else.
- **Results are consumed, not retyped.** `al step --result` (and the fine-grained `planning
  report` / `review-fresh` / `review-result` with `--from-inbox`) consumes the stored result with
  the existing validators.
- **Every dispatch prompt names the command.** The prompt file names the exact `inbox put`
  invocation for its result. Writers (which can write) may use either their result file or the
  inbox.
- **The issued attempt binds the result.** A result put for an attempt that is not issued, or a
  second put for the same attempt, is refused.
- **The role is declared, not observed (as built).** `inbox put` takes `--role`; AL refuses a
  declared role other than the dispatched one, but AL itself cannot see which agent ran the
  command. On Claude the read-only guard binds the declared role to the calling agent
  (`agent_type`, or the native hook's `--role`) and admits the put only in its exact raw form from a
  real launcher. Codex read-only roles cannot run it (read-only sandbox): their dispatch says
  `capture: final-message`, and the supervisor saves the agent's final JSON block verbatim to the
  result path. A `--result` file that differs from a stored inbox result is refused.
- **Agents keep their communication commands.** The guard admits the read-only role's
  `progress`, `ask --blocking|--non-blocking` and `handoff-record` besides `inbox put`, each
  parsed with AL's own grammar (no abbreviations, no answering or forwarding), from a trusted
  launcher, for the project directory and with the agent's own role. On Claude the read-only
  role's Bash is a tiny exact grammar (plain words, quotes, pipes) running only read-only git
  with exact option lists and these AL commands; it reads files with Read, Grep and Glob. Codex
  read-only roles keep shell reading under the OS read-only sandbox.
- **No program a writer planted runs from the role's git.** Each admitted git stage is rewritten
  through the hook's `updatedInput` (normal permission flow kept) to run from a cleared
  environment with AL's safe configuration; filter drivers and `%G` placeholders are refused.
- **No other run.** `--session` is refused for read-only roles; the put resolves the
  conversation's own run, and the runtime only accepts an attempt that run issued. In a run not
  bound to the conversation the Architect's dispatch falls back to `capture: final-message`.

## Constraints

- Implement directly in myharness (not via `/al`).
- Follow `AGENTS.md`:
  - the fast tier;
  - independent review;
  - testing standards, with a mutation proof for every changed guard.
- Host copies stay byte-identical where required.
- Refresh the closure and reseal control sources on every change.
- Release via the usual flow, plus the plugin.
- **Build after the light route.** The light route lands first; the step driver then covers both
  routes.

## Left to the builder

- The exact output format of DISPATCH, INPUT and DONE (machine-parseable and human-readable).
- The writer result schema details.
- How `al step` maps state to the next action. Reuse the recovery descriptors and intent logic.
- How SKILL.md is restructured around the loop, keeping the fine-grained reference.

## Success measure (on the #184 benchmark)

- **Light route:**
  - e2e supervisor calls ≤ 2 × dispatches + 4;
  - total cost and time ≥60% below full AL v0.1.85 (median of 3);
  - hidden tests 44/44.
- **Full route:**
  - supervisor cost ≥50% below v0.1.85;
  - hidden tests 44/44;
  - the probe raises the planted defect.
