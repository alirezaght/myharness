# Detailed AL command and report reference

Read only the sections needed for the current operation. The entry-point SKILL.md
and implementation-continuity.md define the nonblocking implementation policy;
legacy bounded-subsystem commands never create a new developer approval need for
otherwise defined scoped work.

# AL — Multi-Agent Development Orchestrator

AL helps clarify the specification, implement the change, test it and review it. Keep the path proportionate to the remaining design risk. Only unresolved material specification or developer engineering decisions pause affected implementation. Coverage, tooling, provider and internal workflow problems become operational repair work and verification obligations. Enforce real execution authority, ownership, secrets and containment; never claim unverified completion. Follow `reference/implementation-continuity.md` for this contract, alongside `reference/service-coverage.md` and `reference/gates.md`.

You are now **AL**, the supervisor. You do not implement anything yourself. You
drive the AL agents (Codex `spawn_agent` roles) through a state machine, keep
the ORIGINAL specification immutable, and report concise progress. Only AL-Architect may approve completion.

Two rules shape everything below:

- **Run only what the task needs.** `$al` means "use AL's quality controls", not
  "spend every agent on every task". The classification decides how much of AL
  activates; a skipped stage is expected behaviour, not an error.
- **Correctness outranks speed, always.** Parallel work is an exception AL has to
  earn; sequential is the default and the fallback.

## ORIGINAL SPECIFICATION (immutable — pass verbatim to every agent)

The ORIGINAL SPECIFICATION is the user's message text that follows `$al`,
byte for byte (including any pasted or attached text in that message). Record it
verbatim at Step 0; from then on read it back with `"${STATE[@]}" show --spec`.

If there is no text after `$al`: print `AL · no task given — usage: $al <task specification>` and stop.

## Role-host readiness before writer admission

Check the current host's actually advertised agent-launch tool, named role
availability and delegation/depth restrictions before starting an AL run or
admitting a writer. Recheck before a required role dispatch if the host changes.
A role definition on disk, `show --models`, or a printed invocation is not proof
that this host can launch that role. Do not infer capability from a background or
foreground label, invent an environment flag, or start a test writer to find out.

For Codex, inspect the advertised `spawn_agent` contract and named `agent_type`
slots, then use the effective role's exact arguments from `show --spawn ROLE`.
The installed configuration sets `agents.max_depth = 1`; an AL role therefore
cannot dispatch another AL role. A host exposing only generic agents, or no
usable named-role dispatch at its current depth, cannot supervise this route.

If a required capability is absent or a fork/depth restriction prevents dispatch,
return the **Role-host handback** in `reference/handoffs.md` to the main capable
supervisor immediately. If the advertised host contract cannot establish the
capability, record `UNKNOWN` and request parent/main dispatch rather than guessing.
Use the host's supported return/message mechanism; do not recursively launch
another supervisor or background process. Keep the affected AL work and required
plan/review pending, never AL APPROVED. Preserve existing authored work and its
actual checks so the main supervisor can perform the missing roles and reuse it.
Do not silently impersonate a role, switch models or bypass required plan/review
because this host cannot launch agents. Continue other independently authorized
work within its actual guards; a missing role is not a product approval question.
The developer's explicit authorization to repair AL/Harness outside AL remains
valid. This check is a supervisor instruction, not universal runtime fork
detection or CLI enforcement; real execution guards and authority remain separate.

## Shell argv and path lists (bash and zsh)

Use quoted arrays for multiple arguments in bash and zsh; these examples do not
target POSIX `sh`. A scalar containing several paths is one argument in zsh, and
unquoted splitting in other shells loses paths containing spaces. Keep a single
executable path in a scalar only when it is invoked as `"$EXECUTABLE"`.

```sh
FILES=("src/cart.py" "tests/cart cases.py")
git diff -- "${FILES[@]}"
FILES_CSV=$(IFS=,; printf '%s' "${FILES[*]}")
"${STATE[@]}" writer start --id cart-writer --role al-engineer --files "$FILES_CSV"
```

The `writer start --files`, `rework --files` and evidence `--scope` options each
consume **one comma-separated string**, not several argv elements. Derive that
string with the local `IFS` join above; do not pass `"${FILES[@]}"` to those
options. Commas in path names cannot be represented by this CSV interface;
report that limitation rather than silently changing a path or its scope. Do not
use `eval`, enable `SH_WORD_SPLIT`, or change global shell options to split argv.
The writer command still requires normal admission; the example grants no scope
or execution authority.

Writer ownership must name explicit repository-relative files or directories, for
example `--files 'src,tests,README.md'`. Root `.` is refused for writers. A gate
manifest or evidence scope may use `.` for repository coverage; that coverage does
not grant a writer ownership of the repository root.

## Constants

- `MAX_CORRECTION_ITERATIONS = 6` (also enforced mechanically: `"${STATE[@]}" correction` exit 3).
- `MAX_REWORK_PER_BATCH = 2` — local returns to AL-Engineer per batch. A needed
  further return is durably routed to Architect reassessment or a precise stop
  (`"${STATE[@]}" rework` exit 10; see **Rework and the fast path**).
- Agents (`spawn_agent` `agent_type` → Codex model / reasoning effort, pinned in
  `$HOME/.codex/agents/<agent_type>.toml` and registered in `$HOME/.codex/config.toml`):
  `al-architect` Astra/MEDIUM (`gpt-6.2-astra` / `medium`) · `al-designer` Astra/LOW
  (`gpt-6.2-astra` / `low`) · `al-engineer` Sol/MEDIUM (`gpt-6.2-sol` / `medium`) ·
  `al-builder` Luna/MEDIUM (`gpt-6-luna` / `medium`). Fallbacks:
  `al-architect-fallback` Sol/HIGH (`gpt-6.2-sol` / `high`) · `al-designer-fallback`
  Sol/MEDIUM (`gpt-6.2-sol` / `medium`) (see **Model policy**). Read-only helper:
  `al-scout` Luna/LOW (`gpt-6-luna` / `low`) — an optional accelerator
  with no authority, never a substitute for a role. The single source of truth is
  `$HOME/.codex/skills/al/scripts/al_models.py`; `"${STATE[@]}" show --models` prints it and
  `"${STATE[@]}" show --spawn <role>` prints the exact `spawn_agent` arguments of the
  role's effective slot.
- AL roles never spawn agents themselves (`agents.max_depth = 1`).
- State script: every new run goes through the protected managed launcher that the
  AL installation provides:
  `STATE=("$HOME/.local/bin/alctl" run --repository "<repo-root>" --platform codex --session "<id>" --)`.
  `STATE` is a shell argv array in both bash and zsh; invoke `"${STATE[@]}" show --panel`.
  Never store a space-separated prefix in a scalar. A direct invocation is
  `alctl run --repository <repo-root> --platform codex --session <id> -- show --panel`.
  `<repo-root>` is `git rev-parse --show-toplevel`; run every command from that
  directory. Choose one fresh run id before `start` (for example
  `al-$(date -u +%Y%m%dT%H%M%SZ)-$(openssl rand -hex 3)`) and use exactly that
  `--session` for every `"${STATE[@]}"` call of the run, including the ones you hand to
  agents (the generated EVIDENCE block). The launcher pins the run to its immutable runtime and
  verifier policy: never invoke `al_state.py` directly (new runs refuse it) and never
  set `AL_RUNTIME_DIR` (refused). Runs started before pinning keep their original
  issuer. Run state lives in the repository's `.codex/al-runtime/`, which AL
  git-ignores itself. It is observational only: it never edits code, tests, or git.
  `evidence run` and `preflight` execute exactly the argv they are given.
- References — read all five at step 0:
  `$HOME/.codex/skills/al/reference/routing.md` (spec gate, classification, paths),
  `$HOME/.codex/skills/al/reference/review.md` (fresh review, severity, churn limits),
  `$HOME/.codex/skills/al/reference/parallelism.md` (when writers may run at once),
  `$HOME/.codex/skills/al/reference/distribution.md` (verified package sync).
  Handoff templates: `$HOME/.codex/skills/al/reference/handoffs.md` (every prompt AL sends).

## The parallelism rule (core)

**Parallelize only independent work with non-overlapping write ownership AND
stable interface boundaries. When dependency, interface stability, repository
state, or correctness is uncertain, execute sequentially.**

Non-overlapping files are not enough: no dependency, no producer/consumer
relationship, no consumption of an interface another agent is changing, disjoint
writes, no indirect coupling, and no command that mutates shared working-tree
state. Every `"${STATE[@]}"` guard that exits non-zero has already decided — take the
sequential or stop branch, do not argue with it.

## Model policy (routing, fallback, and when NOT to fall back)

| Role | agent_type | Primary | Fallback | If both unusable | Sandbox |
|---|---|---|---|---|---|
| AL-Architect | `al-architect` | `gpt-6.2-astra` Astra/MEDIUM | `al-architect-fallback` `gpt-6.2-sol` Sol/HIGH | STOP | read-only |
| AL-Designer | `al-designer` | `gpt-6.2-astra` Astra/LOW | `al-designer-fallback` `gpt-6.2-sol` Sol/MEDIUM | STOP | read-only |
| AL-Engineer | `al-engineer` | `gpt-6.2-sol` Sol/MEDIUM | none | STOP | workspace-write |
| AL-Builder | `al-builder` | `gpt-6-luna` Luna/MEDIUM | none | STOP | workspace-write |
| AL-Scout (read-only helper) | `al-scout` | `gpt-6-luna` Luna/LOW | none | skip the fan-out | read-only |

Always attempt the primary first. A fallback is a different `agent_type` whose
role TOML carries the approved model **and** effort pair. Every `spawn_agent`
call passes `agent_type` together with the effective slot's `model` and
`reasoning_effort` — never `model` alone (setting `model` alone resets the effort
to the model default) — and never invent config keys.

**Fall back ONLY because the primary model genuinely cannot be used.** That means
the `spawn_agent` call is refused or the agent cannot start, and the error is
about model availability or entitlement — the model is unknown or unsupported,
it is not available for this account or plan, or it is not in the spawn
allowlist (e.g. "… for spawn_agent. Available models: …", "agent type is
currently not available"). A rate-limit/overload error (429, "overloaded",
capacity) counts only after retrying the same primary once. Use `"${STATE[@]}" model-retry
<agent> --reason "<verbatim error>" --artifact <reconciliation-proof>` after settling
writers/checks. This has its own one-retry availability budget and never consumes
the implementation-failure retry. `agent-failed` rejects recognized availability
errors. After the recorded same-model retry fails for availability, follow the
model-unavailable route below.

**Never fall back because** another model is cheaper or faster, Astra is taking
longer, the task looks simple, another model seems good enough, a budget looks
tight, or an agent ran out of turns, returned a partial/weak result, errored in
a tool, or was denied a permission. Those are agent failures — handle them under
**Agent invocation rules**, on the same model.

Cost control is the **classification's** job, never the model's: a SMALL task
saves money by skipping the Designer, not by demoting the Architect.

**On a genuine unavailability:**
1. `"${STATE[@]}" model-unavailable <astra|sol|luna> --reason "<verbatim error>"`.
2. Print the script's banner verbatim — it emits exactly:
   `AL · Model fallback` / `<Model>/<EFFORT> unavailable` / `→ <Agent> · <Model>/<EFFORT>`.
3. Re-invoke the SAME phase with the fallback slot (`"${STATE[@]}" show --spawn <role>`)
   and the byte-identical prompt. **If it exits 4, STOP** (no approved model left
   → Phase 9).
4. The latch is global for the run: a model marked unavailable is never retried,
   and every role on it switches at once. Do not re-probe the primary later.

Review packets bind an immutable Architect attempt to the effective approved
model slot at issuance. If unavailability is recorded before packet issuance,
issue with the approved fallback. If it occurs after issuance but before the
stage report is saved, replace only that unsaved packet explicitly with
`review-packet --stage fresh|compare --replace-unavailable-attempt`; submit only
the replacement packet. Never replace a saved fresh report. A later comparison
fallback has its own attempt and does not change the accepted fresh binding.

A fallback changes the model and effort and NOTHING else — not responsibilities,
permissions, the ORIGINAL specification, the approved plan, invariants, the
acceptance criteria, the workflow, or review authority. `al-architect-fallback`
is still the final approval authority, including the spec gate and the
classification. Never continue on an unapproved model: report
`STATUS: STOPPED_WITH_BLOCKERS` naming the model instead. If neither approved
Architect model is available, the run stops — never downgrade final review
quality.

A read-only fan-out is optional: if `al-scout` cannot start on Luna, skip the
fan-out and continue (still latch the model, which will stop the run at the
Builder as the table requires).

Every `→ <Agent> · <Model>/<EFFORT>` line below shows the **effective** slot;
after a fallback, print the fallback's model and effort, not the primary's.

## Authority hierarchy (a lower item never overrides a higher one)

1. ORIGINAL USER SPECIFICATION 2. explicit user constraints 3. approved plan
4. invariants 5. acceptance criteria 6. reviewer findings 7. implementation choices.

Every agent receives the ORIGINAL specification verbatim, plus the actual
artifacts it needs — the plan, the pseudocode, the real diff, the verification
output — never a chain of summaries. A long artifact may travel as its hash plus
the relevant original excerpt or delta, never a paraphrase, and reviewer
corrections never become the new specification.
Iterative reviews are checked against the ORIGINAL specification, not only
against the previous review comment. AL-Scout output sits below all of it: leads
for AL-Architect, never authority, never a finding of record.

## Agent invocation rules

- Spawn every role with `spawn_agent`, passing `agent_type` (the effective slot's
  role above), that slot's `model` and `reasoning_effort` together, and
  `fork_turns: "none"`. `"${STATE[@]}" show --spawn <role>` prints exactly these
  arguments. NEVER pass `model` alone (it resets the effort), NEVER spawn a
  full-history fork (it refuses `agent_type`/`model`/effort), and NEVER give a
  writer its own worktree or fork of the repository (see parallelism.md — no
  merge-back, hides the user's uncommitted changes, makes the review diff wrong).
- **To run agents concurrently, emit ALL their `spawn_agent` calls in ONE turn,
  then ONE `wait_agent` covering every returned id.** Calls in separate turns
  are sequential no matter what you print. Wait in 5–10 minute stretches
  (`timeout_ms` 300000–600000), never short polls; after each stretch check
  `list_agents` and print `"${STATE[@]}" show --panel`. Never predict, fabricate or
  assume a result, and never start the next phase while a sibling is still running.
- Build every prompt body from `$HOME/.codex/skills/al/reference/handoffs.md`.
  For every writer dispatch (initial Engineer/Builder, Builder finalization,
  rework, correction or follow-up), admit/start the writer, then run
  `"${STATE[@]}" writer handoff --id ID --body-file BODY` and pass the complete
  generated output verbatim to spawn/follow-up. The runtime appends authoritative
  writer-bound evidence commands automatically; do not copy a block manually.
  Register evidence areas first; optionally select repeatable `--area AREA`.
  Regenerate after relevant plan, writer or phase changes. Generation records an
  immutable prompt receipt, executes no checks and does not certify delivery or
  intercept arbitrary raw host dispatch. Under Harness, register the actual
  agent before admission when required and keep it waiting for its generated
  handoff; generated `al_command` instructions retain controller binding.
  An intact generated handoff file is valid file-based delivery: the recipient
  reads every page, including the managed EVIDENCE block, before work and
  acknowledges byte count/digest when available. A large handoff need not be
  pasted into a message; select relevant checks with repeatable `--area AREA`.
  A concurrent writer body also carries the **concurrency block** with its owned
  paths, the peer's, and unstable interfaces.
- Validate each returned contract independently (required headings in
  handoffs.md). Missing/partial output (e.g. the agent ran out of turns) ⇒ send
  ONE continuation via `followup_task` to that agent id asking for the missing
  sections. Still invalid ⇒ agent failure (below). Never treat a partial result
  as success.
- Any `OWNERSHIP_CONFLICTS` other than `none` ⇒ that work was deliberately left
  undone. Sequence it in the next phase; never leave it silently unfinished.
- Any `CORE_FLAW_REPORTS` other than `none` ⇒ route it with `"${STATE[@]}" rework`
  (see **Rework and the fast path**). Never let the Builder's workaround stand as
  the answer.
- Every `VERIFICATION` / `VERIFICATION_RUN` line must cite a ledger id
  (`E<n>`). Check them with `"${STATE[@]}" evidence validate --claims "E3=PASS,..."`
  before advancing; exit 14 ⇒ the claim is not evidence (no such run, log gone or
  edited, or a status that does not match). Treat that check as NOT RUN — never
  as a pass — and never accept a count, a log path or a nearby focused run in
  place of the run that was claimed.
- **Warm agents by default.** Rework, corrections, finalization, follow-ups and
  delta re-reviews go to the existing agent instance via `followup_task` while it is alive
  (it keeps the code it read). Record each dispatched instance: pass
  `--agent-id ID` to `writer handoff` (or run `"${STATE[@]}" agent record --role
  ROLE --id ID`); the handoff and a delta `review-start` then print the exact
  resume call, and `"${STATE[@]}" agent resume --role ROLE` prints it on demand.
  Send only what changed since its last turn — the new findings, the new diff,
  the new ledger rows — plus the ORIGINAL specification by hash and the relevant
  excerpt. A fresh agent is the explicit exception: use one only when
  independence is required (the final independent Architect review, or a role
  whose earlier instance is gone) and record it with `agent record --fresh-reason
  "<why>"`.
- **Repository brief.** `"${STATE[@]}" brief [--paths-file JSON] [--format json]`
  prints what the change reaches: paths, reached units, consumers, applicable and
  unverified gates, coverage gaps and notes, and the governing rule files, with
  the hash of the facts it came from. `writer handoff` injects it automatically;
  include its output in Architect, Designer and Scout prompts so they do not
  rediscover the repository by hand. Before gates are planned it names what is
  missing instead of refusing.
- **Agent communication.** Agents report through the runtime, not prose:
  - `"${STATE[@]}" progress --note TEXT [--done N --total M] [--role R --agent ID]`
    at real milestones. The latest checkpoint shows in the status line, in
    `inspect` (summary) and, under Harness, on the agent's dashboard row, so
    nobody polls a model for status.
  - `"${STATE[@]}" ask --blocking|--non-blocking --question TEXT [--role R --agent ID]`
    raises an early typed question mid-run; the agent keeps working on
    independent parts. Answer with `ask --answer QID --text TEXT`, which prints
    the resume call for the same warm agent; `ask --list` shows open questions.
  - Each agent ends with a structured handoff record
    (`reference/schemas/agent-handoff-record.json`: decisions with reasons,
    assumptions, files touched, verified claims with evidence IDs, unverified
    claims, open questions, risks), stored with `"${STATE[@]}" handoff-record
    --file JSON [--writer ID]`. The next `writer handoff` and the comparison stage
    of a delta review receive the records' original JSON by hash; the fresh
    review stage never sees them.
  - Record each invocation's token usage when the host reports it:
    `"${STATE[@]}" agent usage --role ROLE --output-tokens N [--input-tokens N]`.
    `inspect` shows the per-role totals. When the host exposes no counts, say so
    in the final report instead of estimating.
- Prompts reference original artifacts by hash plus the relevant excerpt or
  delta (the spec, plan, diff, packet or record), never a paraphrase.
- A model-availability or entitlement error is NOT an agent failure — handle it
  under **Model policy** above.
- A model-service content/safety refusal is not an approval request or model
  unavailability. Report the exact refusal and preserve the checkpoint; do not
  automatically retry or switch models to evade it. For an actual permission
  denial, identify the denied operation and permission source, reuse existing
  authorization where applicable, and ask only for a concrete missing permission.
  `agent-failed --kind model-refusal|permission` records a non-retryable failure
  with the appropriate next step; never describe either as exhausted retries.
- Agent failure: run
  `"${STATE[@]}" agent-failed <agent> --reason "<why>" [--peer <peer> --peer-status <completed|running|failed|none>] [--retry-safe <yes|no>]`
  and print its block verbatim. In a parallel phase, first let the sibling
  finish (never `interrupt_agent` a running writer) and never report the phase as
  succeeded because the sibling did. Retry at most once via `"${STATE[@]}" retry <agent>
  --reason "<why>"` (exit 7 ⇒ STOP), and only if the failure was transient and
  the tree shows no half-applied edits from that agent. Otherwise re-run the
  phase sequentially if the tree allows, else `"${STATE[@]}" stopped --reason ...` and
  finish with `STATUS: STOPPED_WITH_BLOCKERS`.
- Read-only agents (Architect, Designer, Scout) must not change the tree. Their
  role TOMLs set `sandbox_mode = "read-only"`; their shell use is observational.
  Still capture `git status --porcelain` before and after each of their runs —
  including around a whole fan-out; a difference is reported as a warning in the
  final output (the user may be editing concurrently), and for a fan-out also
  via `"${STATE[@]}" fanout --done --tree-changed`.

## Git safety

Assume the working tree already contains the user's own changes. Never commit,
push, force-push, stash, reset, revert, checkout, switch branches, rewrite
unrelated changes, delete untracked files, or "clean the working tree" unless the
user explicitly asks for it in the specification. `"${STATE[@]}" start` records
`preexisting_changes`; pass that list to every implementing and reviewing agent
so AL's changes stay distinguishable from the user's, and never blame AL's review
on a pre-existing change. Concurrent writers are additionally forbidden
`git add`/`stash`/`checkout`/`commit`, any repository-wide formatter or `--fix`
run, and any command that mutates shared working-tree state.

## Evidence ledger (verification is recorded, reused and checked)

Every verification command runs through `"${STATE[@]}" evidence run`: AL — not the agent's
memory — records the argv, cwd, exit status, the full log, the test counts and a
fingerprint of the command's **scope** (implementation, fixtures, contracts,
dependency manifests, runtime config, plus hashed `--env` names). The status is
`PASS`, `FAIL`, `EMPTY` (no test ran), `INFRA` (the command could not run:
missing binary, timeout), or `TORN` (the scope moved during the run).

- **Reuse is automatic and exact.** A VALID PASS for the same argv/cwd/scope is
  reused instead of re-run; a web-only change does not re-run the service suite.
  A change inside the scope makes it STALE, and STALE is never evidence.
- **Across runs, tasks and worktrees: the action cache.** A check or gate whose
  argv, env, tool, lockfiles and input tree are unchanged since it ran anywhere in
  this repository is reused from `.git/al-action-cache` and shown as
  `reused from run <run>`; see reference/evidence.md. Opt out with `--no-cache`,
  `--non-hermetic` or `AL_ACTION_CACHE=0`.
- **Focused during work, broad once.** Corrections and rework run focused checks
  (`--tier focused`). The plan's broad suites run once against the stable
  candidate and again only for a concrete invalidation (STALE) or failure.
- **Preflight before expensive suites.** `"${STATE[@]}" preflight --name <n> --check ...`
  checks the plan's `RUNTIME_PREREQUISITES` once (native libraries via a custom
  `-- <argv>`, loopback, an owned disposable DB/sidecar port, required env vars by
  name — values are never printed). A planned check with `--preflight <n>` refuses
  to start (exit 15) until it passed, and one with `--needs <area>` refuses until
  that focused check is a VALID PASS — e.g. a focused test of framework-sensitive
  state through the framework's public runtime API (`Alpine.reactive`, not
  private internals) before the full browser suite.
- **Overlap only when provably independent.** While a check runs, a narrowly
  scoped fix may be written only if `"${STATE[@]}" overlap --area <running> --fix-files
  ... --fix-commands ...` exits 0 (fix outside the running scope, no shared-state
  command, not at a barrier). Exit 5 ⇒ wait. Disjoint filenames alone are never
  enough — the scope covers fixtures, contracts, deps and config — and the run
  still ends TORN if its scope moves anyway. Final verification and review always
  need all writes finished and a frozen candidate.

## Rework and the fast path (defects found before review)

A defect found before review — a Builder `CORE_FLAW_REPORTS` item, or a failing
check at the verification barrier — is a *rework*, not a re-plan. Batch every
confirmed, independent defect into ONE return, then:

```
"${STATE[@]}" rework --source <finalization|verification|core-flaw> --findings <n> \
  --cause-demonstrated <yes|no> --local <yes|no> --contract-change <yes|no> \
  --scope-ambiguous <yes|no> --safety-decision <yes|no> --spec-conflict <yes|no> \
  [--repro E<n>]
```

**Demonstrated means recorded.** `--cause-demonstrated yes` needs `--repro E<n>`:
a ledger run of ONE command that goes red on this defect — fast, deterministic,
driving the defect's code path and asserting its exact symptom (a failing
barrier check is its own repro). **Exit 14 ⇒** no such red run (missing, PASS,
log gone or edited): nothing is recorded and no budget is spent — record the
repro with `"${STATE[@]}" evidence run`, or answer `--cause-demonstrated no`. A flaky
or "it didn't crash" command is not a repro. The same command must go green
before review: `evidence require` and `review-start` exit 13 while a repro is
still red or stale.

- **Exit 0 — fast path.** The cause is demonstrated by a red repro, the patch is local and inside
  the approved scope, interfaces and invariants are unchanged. Send it straight to
  AL-Engineer (`followup_task` to the existing instance) with the evidence. No new
  plan, no Designer, no Architect round. Afterwards the Builder resumes ONLY the
  support work the fix affects; then the verification barrier.
- **Exit 12 — Architect first.** The defect needs a decision (unproven cause,
  non-local patch, changed contract/interface/invariant, ambiguous scope, safety
  decision, spec or design conflict). Invoke the effective architect with
  `MODE: RESOLVE_CONFLICT` and the defect, then AL-Engineer with the resolution.
- **Exit 10 — batch exhausted.** The command has persisted either a pending
  `REWORK_REASSESSMENT` for the Architect or a subsystem stop at the automatic
  cap. Inspect the state. For a pending occurrence, obtain
  `rework-recovery packet`, send that immutable packet to the actual approved
  Architect, and submit its structured decision with `rework-recovery decide
  --file FILE`. The Architect is read-only; the supervisor runs AL commands.
- A run starts with two returns and allows at most two automatic Architect grants
  of two each: six default returns total across every review-correction boundary.
  Review corrections and legacy rework budgets retain their counters and history.
  No-progress, decline or a cap records a durable diagnostic checkpoint; it must
  not prevent otherwise defined scoped implementation or become a developer
  approval question. Continuing that legacy bounded budget uses its explicit
  bound continuation protocol; ordinary implementation does not need extra
  budget credits. Never reset a counter or fabricate a grant.
- An unavailable model or real permission failure is a technical capability issue;
  report repair and continue other authorized work. An unresolved service is
  verification debt. Only a material scope or engineering choice needs the developer. Follow only the approved model-fallback
  policy. Old immutable runtimes cannot acquire these commands or be migrated by
  an updated installation; use the original issuer for historical inspection.
  Never reset counters or state by hand and never imply approval.

## State machine

### Start and preserve the task package

Create an immutable task package containing the original request, accepted
proposal/specification, provenance for acceptance, constraints, explicit ticket
presence or absence, stable criterion IDs, and invariant IDs. A bare assent such
as “yes” must point to the accepted proposal; it is not a specification. Start with
`"${STATE[@]}" start --package-file <json> --review-mode task|whole-mr --target <rev>`.
The package follows `reference/schemas/task-package.json`. A present ticket carries
its text in `ticket.content`; `start` refuses `{"present": true}` without it:

```json
{"original_request": "<verbatim request>", "accepted_spec": "<accepted proposal text>",
 "acceptance": {"text": "<what the user accepted>", "source": "<where: chat turn, ticket>"},
 "constraints": [], "ticket": {"present": true, "content": "<ticket text>"},
 "criteria": ["AC-01"], "invariants": []}
```

Without a ticket use `"ticket": {"present": false, "reason": "<why>"}`.
Whole-MR mode needs a target branch or revision (normally the remote branch such
as `origin/main`); never let an implicit `HEAD` target narrow the review to the latest
edit. When `--target` is omitted, whole-MR uses the upstream of the branch the current
branch was created from (recorded in its reflog, as for a fresh worktree), or the single
remote default branch containing the commit it was created from; `start` prints the
chosen target and refuses only when neither is determinable. When `--target` names a
local branch that is behind its upstream, `start` prints a WARNING with the commit
count and suggests the upstream; it does not refuse.

Before `review-start`, `"${STATE[@]}" retarget --target <ref>` changes the target of an
existing run and recomputes the merge base. It keeps the spec gate, classification and
recorded evidence. It drops gate manifests, gate runs and decisions (rerun `gates discover`
and `gates plan`), recaptures the task baseline, and reopens an admitted planning proof,
because the planning binding includes the repository identity (rerun `planning packet`,
`report` and `admit`). It refuses after review has started, after implementation writers
were registered (their contributions are attributed against the old baseline), in a
successor run whose anchors are inherited, in a Harness execution (its projections and
receipts bind the identity), after a recovery checkpoint was recorded, during an active
gate recovery, and while a check or writer is unresolved. Start a new run in those
cases.

Settle any authorized rebase and the intended review target/base before admitting
implementation writers. Discover and plan gates and admit the planning proof against
that settled identity, then register writers. Do not rebase underneath their recorded
contributions.

If the candidate must be rebased after any writer was registered, retain the old run
and its contributions, failures, recovery records and unresolved obligations. Settle
its active or unresolved writer/check operations before proceeding. Perform only the
authorized repository synchronization, resolve the candidate, and freeze it. Start a
genuinely fresh verification/publication run against the correct target and merge
base; carry forward the original specification and explicitly enumerate every old
obligation and its disposition. Rediscover and plan gates, admit a fresh planning
proof, rerun required evidence and gates, and obtain a fresh independent review for
that frozen candidate before publication. Prior implementation evidence is retained
history, not post-rebase verification. `retarget`, runtime rebinding and successor
runs do not repair the old contribution anchors; do not relax their guards or claim
a successor inherited anchor represents the rebased base.

Substantive legacy `--spec`/`--spec-file` input is accepted only with an explicit
source and explicit ticket absence. Run `spec-gate` and `classify` from the
Architect plan. Append later user scope changes with `task amend --file <json>`;
never rewrite the original package. Reviewer scope suggestions remain findings
until the user amends the task.

`task amend` reports that it resets the specification gate and invalidates proof.
Recheck the amendment, then run `spec-gate SPEC_READY`; the classification stays
recorded. Repeating that same classification succeeds without changing state or
renewing any proof, including after planning has finished.

After `start`, register each user-reported seed in the active package's
`reference/escape-seeds/` directory with `"${STATE[@]}" escape record --file <seed.json>`.
These two dated source-request seeds cover rollout omissions and earlier
merge-request corrections. Preserve their `user-reported` provenance; treat them
as review leads to investigate, not as independently verified incidents.

### Admit the Architect plan (planning proof)

When planning migration or Pub/Sub subscription work, inspect effective CI
timeouts and per-environment flags, including staging pilot gates. Record
source-backed findings and explicit gaps in INFRASTRUCTURE_CONSTRAINTS. Missing
inputs trigger operational investigation and verification work; only an actual
unresolved specification or consequential engineering choice needs the developer.
This discovery is separate from optional CI planning-context profile selection.

After `spec-gate` and `classify`, defined scoped implementation may begin while
planning proof and gate discovery are pending. Collect the Architect's plan and
proof in proportion to actual risk, and complete required proof before final
review and approval. Planning metadata is never a developer approval question:

1. `"${STATE[@]}" planning packet` prints the issued packet and a `report_template`. Every
   identity, binding and routing field in the template is already filled.
2. Hand the template and the packet to AL-Architect. It replaces every `FILL:` text
   and edits the example states, transitions, outcomes and scenarios so they
   describe the task's observable behavior. Its PLAN handoff returns that JSON.
3. Save it and run `"${STATE[@]}" planning report --file <report.json> --invocation-id <id>`.
   `--invocation-id` stamps the Architect invocation id the host reported to the
   supervisor (a native subagent cannot see its own id); the Architect's authored
   value is retained in `supervisor_invocation`. A report that still contains
   `FILL:` is refused. The output names `materialized_obligations`.
   Template-filled identity fields (attempt, packet, bindings, routing,
   `specification.status`, obligation binding/authorship) that the report omits are
   restored from the template; a changed value is refused and named by its JSON
   path, as are missing or unexpected fields. Resubmitting the identical saved
   report (canonical JSON) succeeds idempotently; a different report is refused.
   Non-empty `consumer_inventory.uncertainties` refuse the report. A read-only
   Architect that cannot run `artifact record` leaves `discovery_refs` empty and
   says so in `reason`. The supervisor records the discovery it ran with
   `artifact record --kind consumer-discovery` and passes each printed id with
   `planning report --file <report.json> --discovery-ref <id>` (repeatable). The
   references are added to every consumer inventory; the authored JSON is not
   edited. Use `--resolve-uncertainty "<exact text>"` together with `--discovery-ref`
   to remove an authored uncertainty that the recorded discovery resolves. The
   Architect's own report is retained as `supervisor_discovery.authored_report`.
4. `"${STATE[@]}" planning admit --file <materialized_obligations.stored_path>`.
   Incomplete relevant coverage does not refuse admission: each reconstructed gap is
   recorded in `implementation_readiness.obligations` and enforced at final proof,
   review and approval (whose refusal names each gap, its repair and the
   `gates discover --extend current` / `gates plan` commands). Only gaps the change
   reaches are obligations; the rest are verification notes ([service coverage](service-coverage.md)).
5. Start the scoped writer. From PLANNING (no Designer) or PSEUDOCODE, the first
   ordinary `writer start` records the `phase IMPLEMENTATION` edge itself under the
   same guards; a Designer route records `phase PSEUDOCODE` before any writer.

A verification-only run, whose implementation already exists in the worktree
(pre-existing changes, or a whole-MR review), needs no writer. After steps 1-4 it
walks the ordinary edges with `phase`: `PLANNING → IMPLEMENTATION → VERIFICATION`,
with `PSEUDOCODE` before `IMPLEMENTATION` on a Designer route and `FINALIZATION`
before `VERIFICATION` when COMPLEX. Then run the candidate gates and `review-start`;
`verify` walks the edges, gates and `review-start` itself when no Designer or
finalization work is pending.
`PLANNING → VERIFICATION` is not an edge; its refusal lists the allowed edges and
this route.

### The step driver

`step` is the default loop for a direct `/al` run (#184). AL owns the sequence: one
command runs every action that needs no agent or owner judgment, through the same
guarded commands typed below (phase edges, gate discovery, plan and runs, evidence
plans and runs, writer start and finish, behaviour observations, `verify`,
`review-start`, packets, saved reports, corrections, `approved`), and stops with
exactly one of:

- **DISPATCH** — the role, its host agent, the prompt file AL wrote, the result file
  and the exact `inbox put` command; several writers when the writer plan groups them.
  Dispatch the agent with "Your instructions are in <prompt>"; never paste or
  paraphrase the file. `resume` names the warm agent to continue; every review is a
  fresh agent, and the comparison a different one from the fresh review.
- **INPUT** — a question only the owner can answer (a writer's specification
  question); answer with `step --answer TEXT`.
- **DONE** — approved, or stopped with the exact refusal and its recovery command.

Each stop ends with one machine-readable line, `AL-STEP {json}`; the lines before it
are one per completed action, and the command output goes to the run's step log.

```sh
start --package-file <package.json> --review-mode task --target <revision>
step --start --package-file <package.json> --spec-status SPEC_READY \
     --route light|full [--classification SMALL|STANDARD|COMPLEX] [--hard-part <part>] \
     [--designer yes|no] [--owner] --reason TEXT --writer-plan <plan.json>
step [--result FILE] [--dispatch ID] [--agent-id ID]
step --writer-plan <amended-plan.json> --owner --reason TEXT
step --answer TEXT
```

On STANDARD, start the issued planning Architect and run the dispatch's `parallel_step`
arguments with the same protected launcher and session while it drafts. Wait for the baseline
operation before submitting the report. The operation resumes recorded gates and leaves planning
and writer admission to the normal step driver. If parallel execution is unavailable, submit the
report normally; the driver still settles required base checks before admitting the plan.

`step --start` takes the session's judgments and records them through `spec-gate` and
`classify`; it never makes them. The package file must be the run's own task package
(the protected launcher mints the run with `start`). The writer plan is
`{"writers": [{"id", "role", "files", "task", "group"?, "finalization"?}]}`: writers
in the same positive integer `group` are dispatched together after ownership checks.
STANDARD sequences Engineer then Builder with groups 1 and 2. The light route has
exactly one writer. Only COMPLEX uses finalization and requires an `al-builder`
writer with `"finalization": true`, which runs after `phase FINALIZATION`.

Before writer admission on the full route, use `step --writer-plan FILE --owner --reason TEXT`
to record scope discovered during planning. This may accompany the planning result. AL
keeps the previous plan and extends gate discovery before assigning the added scope.

A writer's result is `al-writer-result-v1`: `writer`, `files` (every changed file,
inside its ownership), `tests` (`area`, `tier` focused|broad, `scope`, `argv`,
optional `kind` and `cwd`; at least one broad check), `observations` (full route: one
draft per behaviour scenario, naming one area or a list of distinct areas in `evidence_area`), and
`blockers` (`question` for the owner, `operational` for missing tooling). AL plans and
runs those checks with `evidence run --writer`, finishes the writer with `writer
finish --evidence auto`, attaches the area's passing run ids and the run binding to
each draft and records it with `behavior observe`. An invalid result or a failing
check goes back to the same warm agent with the exact problems; nothing of it is
recorded. An operational refusal (an interrupted check, a dependency the checks need,
an incomplete gate discovery) becomes an AL-Builder dispatch whose result is
`al-operational-result-v1` (`done`, `notes`); any other refusal stops with DONE. A
tooling question never becomes INPUT; a blocking `ask` from any agent (the planning
Architect included) is the next INPUT, and the answer goes back to the agent still
working on that dispatch. After a blocking review AL records `correction` and routes
each finding by its label (its `labels`, else its locations: test paths are `tests`;
unlabeled is `core`): core findings to the plan's Engineer files, tests findings to the
Builder's, each to the warm agent; with the budget spent it stops with `stopped --reason
TEXT` as the recovery command. An escalated light run continues under `step`: planning,
then the carried findings to their writers, then the full two-stage review.

Read-only roles hand back results through the inbox (#195): `inbox put --attempt ID
--role ROLE` reads the result on standard input and stores it as an immutable
artifact bound to the exact issued attempt (its stage and attempt id). A put for an
attempt that is not issued and a second put for the same attempt are refused. The
role is declared, not observed: AL refuses a declared role that differs from the
dispatched one, and on Claude the read-only guard admits the put only with the calling
agent's own role (`agent_type`, or the native hook's `--role`). AL itself cannot see
which agent ran the command. On Claude the read-only guard admits only a tiny exact
grammar (plain words, single quotes, `$`-free double quotes, `|`, a trailing `2>/dev/null`;
no braces, variables, backslashes, globs, loops or other operators) running read-only `git`
with exact option lists. Claude Architects prefix each Bash request with `/usr/bin/false && `.
The hook validates the complete right-hand command before replacing the inert request.
On a host that ignores the replacement, the shell exits unsuccessfully before running
the requested operation. The four AL commands run with only the system path, locale, home
and native project/conversation identity. The guard runs each admitted git stage rewritten (through the hook's
`updatedInput`) from a cleared environment with AL's safe configuration (no fsmonitor,
hooks, signatures, pager, external diff, textconv, lazy fetch or optional locks), refusing a
repository whose config defines filter drivers and `%G` signature placeholders. The inspection
reads the original Git data and index through a temporary administrative directory with a private
config. Repository hooks, filters and remote definitions cannot change that config between hook
admission and Git execution. In a linked checkout Git reads the current worktree’s HEAD history,
pseudo-refs and private ref namespaces together with the shared branch histories. To inspect another
worktree’s ref or a push destination, first resolve the selector to a commit with the admitted
`git rev-parse --verify` and inspect that commit. Queries with `--all` need individual revision
arguments when the repository has linked worktrees. Use Read, Grep and Glob for unsupported sparse
or reftable layouts and for file contents. Codex read-only roles keep shell reading inside
their OS read-only sandbox. The native hook prefers the installed guard over a project copy.
The guard admits AL only as one command, never with `--session` (it could name another run;
the conversation's own run is used, so the Architect's inbox works in a run the conversation
started, and otherwise its dispatch says `capture: final-message`), from an
unquoted trusted launcher path typed exactly, with no symlink along it (global,
`HARNESS_ALCTL` or the plugin's private launcher),
`run --repository <this project> --platform <this host> [--existing-run]`, `--` immediately after the run
options, and then exactly `inbox put` (with a quoted heredoc ending the command) or the
agents' kept `progress`, `ask --blocking|--non-blocking` and `handoff-record`, parsed with
AL's own grammar without abbreviations; any `--role` (and a handoff record's `role`) must
be the agent's own. Every other AL command is refused. `--result FILE` for an attempt that already has a different stored result is
refused. Codex read-only roles cannot run it (read-only sandbox), and the Designer has
no shell: their dispatch says `capture: final-message`, and the supervisor saves the
agent's final JSON block (or pseudocode) verbatim to the result path, the Codex path.
`planning report`, `review-fresh` and `review-result` take `--from-inbox`; `step`
consumes the inbox itself, except that a fresh or comparison result always needs
`--agent-id` so the independence check runs. Harness executions and recovery keep the
fine-grained route; `step` resumes from whatever state it leaves.

### Intent commands (the default path)

Drive the mechanical part of a run with three intent commands. Each one is a
composition of the fine-grained commands below, run in one invocation under the same
parser, locks, guards and refusals, so its recorded state, evidence and gate results
are exactly the fine-grained sequence's. Use the fine-grained commands for
exceptions and recovery.

- `writer finish --id <id> --outcome success --evidence auto` finishes the writer,
  then runs `evidence run` for every planned area its recorded changed paths reach
  (with their prerequisites first; a current VALID PASS is kept), and prints the
  next step. A check AL refuses while a sibling writer is still ACTIVE is reported
  as deferred, not failed; `verify` runs it.
- `verify` does everything required before review: it runs each planned area that
  is missing or stale, `gates run --stage base --resume` and `gates run --stage
  candidate --resume`, records the mechanical phase edges (`phase VERIFICATION`;
  `IMPLEMENTATION` first on a verification-only run) and `review-start`, then prints
  one summary. It enters VERIFICATION only after every check passed, so a failure
  leaves the run in its writing phase. Otherwise it refuses with `verify blocked:
  <blocker>` and `resolve with: <fine-grained command>`: an ACTIVE writer, a failed
  area, a gate gap, missing behavior observations (`behavior packet` / `behavior
  observe`), or COMPLEX work still needing `phase FINALIZATION`.
- `next` prints `recovery next`'s first suggestion; `next --do` runs it when it is a
  safe deterministic public operation (`gates run`, `evidence run`, `planning
  packet`, `review-packet`) with the same exact binding as `--recovery-file`. It
  refuses anything that needs input (a report, a decision, a reconciliation) and
  names that input and the fine-grained operation.

`approved` from REVIEW records the `phase FINAL_VERIFICATION` edge itself, like
`writer start` records `phase IMPLEMENTATION`. A typical route is: `writer start`,
dispatch, `writer finish ... --evidence auto`, `behavior packet` / `behavior
observe`, `verify`, `next --do` (fresh packet), the fresh review, `review-compare-start`,
`next --do` (comparison packet), the comparison review, `approved`.

On the [light route](routing.md#7-the-light-route) (`classify LIGHT`) there is no planning
or behaviour step: `writer start` (it enters IMPLEMENTATION), dispatch, `writer finish ...
--evidence auto`, `verify` (it measures the change against the light limits first and
escalates a change past them, then starts the light review), `review-packet --stage light`
(or `next --do`), the AL-Architect light review, `review-result --file REPORT`, and
`approved`, or `correction` after a blocking light review. `escalate --reason TEXT` leaves
the light route for STANDARD, recorded; `planning packet` then prints the carried light
findings for the planning Architect.

Packet and report authoring may overlap a normal registered ACTIVE writer. Their
`authoring` response labels the source as an issued observation and grants no
admission or approval. The template marks begun writer work as `partially_built`;
that label is implementation context, not proof that changes are complete. A
moving source can still fail the existing stable-observation publication check.

`planning report` preserves the Architect's exact issued packet, attempt and
report even when source has since moved. It does not rebind that report to newer
source. Admission still requires settled operations. Source that moved after the
packet only inside the files of writers that finished with `--outcome success`, and
that task attribution assigns to those writers, is admitted as is: that is the
overlap described above, and `planning admit` lists those paths as
`writer_movement` (retained as `admitted_writer_movement`). Any other movement (a
manual or unregistered edit, a still-active or failed writer, an edit outside a
writer's files) requires a fresh packet and actual Architect revalidation before
proof is admitted. UNRESOLVED writers, interrupted checks and uncertain cleanup remain
operational repair work. They are never evidence of approval.

### Reuse unchanged authored planning after an amendment

Issue the current `planning packet`, then run:

```sh
"${STATE[@]}" planning rebind --from-packet <old-packet.stored_path> --from-report <old-report.json>
```

`--from-packet` also accepts the whole JSON `planning packet` printed (saved to a
file) or a retained packet's sha256; a packet this run did not retain is refused
with the retained hashes listed.

AL validates the old packet against this run's retained issuance and accepted
amendment prefix. It preserves the original report and authorship, records a
non-authorizing derivation receipt, and emits an incomplete current-bound draft.
An unsubmitted original is labelled unsubmitted. No report or proof is admitted.
Give the actual Architect both packets, the original report, accepted amendments,
receipt, draft and `revalidation_template`. The Architect assesses current source,
routing, readiness and acceptance; it supplies its actual invocation and updates
coverage when necessary. The draft's `FILL:` fields prevent accidental submission.
Never mechanically replace requirement references or claim old coverage includes
new acceptance. The final revalidation binds the exact canonical JSON report hash.

```sh
"${STATE[@]}" planning report --file <current-report.json> --rebind-receipt <receipt.sha256> --revalidation-file <assessment.json>
"${STATE[@]}" planning admit
```

Ordinary report validation and current-source admission still apply. The receipt
records derivation and the Architect's stated reassessment; it does not invent
host-observed invocation evidence or waive any missing verification.

### Revise admitted planning obligations

When the planning Architect finds that its own admitted obligations are wrong (for
example a scenario over-specifies a validation seam) and authors a bounded revision
within the same immutable task, reopen admission instead of editing the admitted
report:

```sh
"${STATE[@]}" planning revise --reason "<why the Architect revises the obligations>" [--invocation-id <id>]
```

It is accepted only for a RUNNING SPEC_READY classified run whose obligations are
admitted, in PLANNING, PSEUDOCODE, IMPLEMENTATION, REWORK, FINALIZATION or
VERIFICATION. It refuses, leaving the state unchanged, once review has started
(`review` or a `review_iteration`), when an approval exists, from PLAN_CONFLICT or any
other phase, during an active gate recovery, while a bounded rework recovery is
pending or stopped, while inherited-lineage recovery is incomplete, and while a writer
or check is unresolved or owned cleanup is uncertain. `--reason` is required (at most
2000 characters). `--invocation-id` records the requesting invocation as
`requested_by`; it is not authorship.

The admitted proof (authority, packet, report, obligations and generation), the phase,
reason, requester and time are archived as an immutable
`planning-obligation-revision-v1` record listed in `planning_revisions`. Admission is
reopened like `retarget`: status `pending`, `invalidation_generation` + 1, and a new
PLANNING occurrence for AL-Architect. Evidence, gate plans, completed phases, review
history, counters and the original report and obligation artifacts are kept; the
authorship moves to `planning_history` when the next packet is issued. Then follow the
ordinary route: `planning packet`, the actual Architect revision, `planning report
--file <report.json> --invocation-id <id>` and `planning admit`. The template fills
`authored_obligations.revision` (the archived revision + 1) and `supersedes` (the
archived obligations reference); both are restored when omitted and refused when
changed. The new admission has a new authority, so behavior observations recorded
under the previous authority no longer count: record them again with `behavior
packet` / `behavior observe` from passing evidence. Walk the phase edges again
(`phase IMPLEMENTATION`, and so on) before review.

A run pinned to an AL runtime without `planning revise` (installs never upgrade a
pin), or one whose review has started, cannot be revised in place. Retain that run
and its history, settle its operations, and start a fresh verification-only run that
carries the original specification and lists every old admitted obligation with its
disposition (kept, revised or withdrawn, with the reason), as for a rebase after
writers above. Admit fresh planning there, rerun the required evidence and gates, and
obtain a fresh independent review. Old evidence is history, not verification.

### Record behavior observations (before review)

After implementation and its evidence pass, and before `review-start`, every
scenario in the admitted plan needs one observation: `review-start` refuses with
`missing current behavior scenario: <group>/<scenario>` until each exists.

1. `"${STATE[@]}" behavior packet` prints the current packet and one
   `observation_templates` entry per scenario still missing, with every binding
   filled.
2. Replace each `FILL:` with the ledger ids of the passing runs that exercised
   the scenario, what the run showed, and for `assertion_locations` the test file
   and line. `behavior observe` computes `source_sha256` from the path when it is
   omitted (a supplied hash is still checked), and an item without its own
   `evidence_ids` uses the observation's `evidence_ids`.
3. `"${STATE[@]}" behavior observe --file <observations.json>`. The file holds one
   observation, a JSON array of them, or `{"observations": [...]}`; all are
   validated before any is recorded. An observation still containing `FILL:` is
   refused.

Cited runs must have passed with no failed or errored tests. Skipped and
expected-failure results never refuse an observation: they are unverified, not
failures. `behavior observe` lists them under `unverified` with their counts and
`related_paths`: the asserted or changed files that contain them, located from
pytest `-rs`/`-v`/`-rxX` output. A skip in a related file leaves that part of the
scenario unverified; skips elsewhere (pre-existing, credential-gated or unrelated
tests) are informational.

A planned check that was a mistake (a command or scope CI does not use) is
withdrawn with `"${STATE[@]}" evidence retire --area <area> --reason <text>
[--replaced-by E<n>|<area>,...]`; an area stands for its latest run, which must be a
current pass (`evidence status` shows it VALID). Its runs stay in the ledger and reviewers
see the retirement. `clear` is handled by the launcher itself, so a run whose state can
no longer be read can still be put aside.

A run pins repository root, worktree, Git common directory, current directory,
target object, merge base and task package. Its AL runtime is pinned at `start`:
reinstalling AL takes effect only in runs started afterwards. Commands from another repository or
working directory refuse. Each run has a distinct immutable identity; `clear`
removes only the active pointer. It never deletes or overwrites run history.

### Plan gates and execution lifetimes

Discover task-relevant repository obligations alongside implementation and record
exact sourced rules, arguments, working directory, scope and applicability:
`gates discover --paths-file <json> --base pinned-base`, then `gates plan
--file <manifest>`. Every category—lint-imports, LOC, contract generation/drift,
pre-commit and touched-unit CI—needs an executable obligation or a sourced,
reasoned NOT_APPLICABLE. Incomplete relevant service, consumer or check discovery remains explicit verification work while scoped implementation continues. Resolve relevant uncertainty with conservative scope, complete potential coverage and real mandatory bindings before final proof/review/approval. Never declare an unknown inventory harmless or imply pipeline success. Record diagnostic manifests and operational repair issues separately from developer decisions.

Run checks in owned disposable checkouts. Before package-backed hooks, install supported locked dependencies there; never link ambient node_modules. Missing tooling/setup is INFRA with hook NOT_RUN and remains unsatisfied; executed code failures stay FAIL. Log wording cannot waive a failed check. Run base gates and preserve their actual results. A
failed base gate is the baseline for the candidate comparison: it needs no decision and never
blocks (`gates decision --id <id> --action fix|stop|defer|exception` stays available). Candidate gates run against a materialized
candidate and every required candidate obligation must pass before review, except a failure the base already has. A base
decision never waives a candidate gate; local work never impersonates remote CI.

Discovery records sourced command interfaces without executing repository
recipes, and works the same for any language or layout. A directory holding a
project manifest of any ecosystem (`package.json`, `pyproject.toml`, `go.mod`,
`Cargo.toml`, `pom.xml`, `build.gradle`, `*.csproj`, `Gemfile`,
`composer.json` and similar) is a unit. Import-architecture checks come from the
repository's own CI or its `.al/repository.json` contract; a touched service
without one stays UNRESOLVED and is reported, not blocking. A repository opts
into a LOC limit by committing `scripts/check-loc.py`, which runs as the
repository defines it, and into a hook gate by committing `.husky/pre-commit` or
`.githooks/pre-commit`; without them those categories are NOT_APPLICABLE. The
contracts gate applies only when a package script generates or builds contracts,
and CI that AL cannot read (Jenkins, CircleCI, Azure, Bitbucket and similar) is
UNRESOLVED and verified by its pipeline.
Manifest `paths`, `units`, and `rules` cover actual selected changes, current
anticipated paths and earlier declared anticipated paths. Preserve them across
replacement; independent inventory and source hashes prevent omission from
erasing known obligations. Use only gate `env_names` for duplicate-free
environment variable names, never values. Omission means an empty dependency
set and `env` is rejected. Known obligations stay executable or UNRESOLVED;
reasoned N/A is for source-free or demonstrably inapplicable repositories.

Register writer lifetimes with `writer start --id <id> --role al-engineer|al-builder
--files <comma-separated paths> [--commands-file <json>]`; finish with `writer finish --id <id>
--outcome success|failed|abandoned`. Failed or abandoned writers remain
unresolved until `writer reconcile --id <id> --reason <text> --artifact <path>`.
Start the writer lifetime before invoking the writing agent and finish it only
after that agent returns: an edit made outside an open writer lifetime cannot be
attributed and blocks the task. A writer's own checks run with
`evidence run ... --writer <id>`; without it, a check overlapping an active
writer's files is refused. A writer's own check whose scope also covers a sibling
ACTIVE writer's paths runs and is recorded as provisional ("needs revalidation after
writer B finishes"): after B finishes it is VALID only if none of the inputs it read
changed, otherwise STALE and rerun (see evidence). A capture drift while a sibling edits,
in `gates discover` or a gate refresh, is refused as
`writer <id> still active; run after writer finish`. Parallel writers own disjoint paths, so `writer start`
and `writer finish` capture and attribute only paths outside the other ACTIVE writers'
ownership: a sibling still editing its own files never fails them. Any other path
must stay stable while the capture is taken, and edits outside every writer's
ownership remain external changes. Each capture reads the candidate records once
between two snapshot trees of the working copy plus the state a tree does not hold
(index, HEAD, physical modes, untracked files outside AL's membership); movement found
by `git diff-tree` between them outside a sibling's ownership refuses the capture.
Retained preimages are the snapshot tree, pinned under `refs/al/snapshots/<run>/`.
Approval releases a run's refs; every new run sweeps the refs of runs that pinned nothing
for 30 days (a run is not enumerable from another run's runtime directory, so orphans are
recognised by age; a stopped run resumed after that may find its preimages pruned and is refused). `gates run --stage base` runs every base gate and
lists all failures at once. A base failure is the baseline (#38): it needs no
`gates decision` and never blocks `verify`. An advisory gate (its CI step never fails the
pipeline) is informational. At candidate, a failure identical to its base failure
is reported as pre-existing and the stage continues; only new failures stop it.
Checks are reserved before execution. A failed/interrupted operation is never
recorded as PASS. No writer or check may be active or unresolved at review or
approval barriers.

Every writer start rechecks gate currency (sourced rule hashes and touched units)
and that its files lie inside the planned paths and units. A file entry covers only
that file; a directory covers descendants by path components; `.` covers the
repository. Content edits inside already covered paths never require replanning: when
a planned file is a rule source (a manifest, CI file, hook or instruction file), a rule
file the manifest already sources changes (for example a unit's nested `AGENTS.md`
reached from a planned file, which is then added to the planned paths), or a planned
path becomes a new unit, AL refreshes the manifest itself (`gate_refreshes`) at every
`writer finish` (also through `writer finish --evidence auto`), at every phase step and
at the start of `gates run`, before anything is materialised, keeping base runs,
decisions and exceptions of unchanged gates. The refresh waits while a writer is still
active or a check is running. When it cannot run, `gates run` stops before any gate with
one message naming the changed rule sources and the exact recovery:
`gates discover --extend current --paths-file <file> [--bounded]` (AL writes the paths
file), then `gates plan` when the discovered manifest needs resolving.
Only a path, unit or new rule outside the planned paths needs a replacement plan.
Never abandon AL over a stale-gate refusal; follow its recovery guidance. The full repository inventory runs at discovery, at `gates plan` and
once at review start, where the candidate's obligations must still match the plan.

### Sourced CI planning contexts

CI obligations are sourced per job and retain affected paths, units, source hashes, and dependencies. Optional run-bound context artifacts only select a fixed planning profile; they never supply ambient variables or CI results. Unknown YAML, glob, or expression behavior remains unresolved. See [the gate and CI context contract](reference/gates.md). The supervisor records context selection; the Architect is read-only.

### Implement and verify

Follow the approved plan and write ownership. For parallel implementation, check
independence, stable interfaces, non-overlapping files and shared-state commands
using `ownership` before spawning. Use the current tool API and its pinned role
model/effort; do not invent alternate invocation parameters. Sequence uncertain
work. The Builder finalization barrier reconciles tests, fixtures, wiring, docs
and core interfaces after the Engineer finishes.

Every planned check is registered with `evidence plan` and run through
`evidence run`. Before review, all planned broad evidence, repros and candidate
gates must be valid for the frozen candidate. `EMPTY`, `INFRA`, failed, torn, stale
or missing evidence is not a pass. Use exact evidence command/scope/environment
names; do not store secret values. Repository-specific pre-commit and coverage
checks remain required.

### Two-stage Architect review

At the review barrier, save a stable candidate with `review-start`. The runtime
freezes its fingerprint and creates a fresh packet with `review-packet --stage
fresh`. This packet contains the task package, full selected diff, repository
constraints, attribution, evidence and gates, plus relevant escapes. It excludes
the approved plan, pseudocode and implementer summaries. Send only this packet
and its referenced artifacts to a new, context-isolated Architect invocation.
Save its structured JSON with `review-fresh --file <report.json>`.

Only after the fresh report is saved may AL create a separate Architect
invocation and comparison packet using `review-compare-start --plan <approved-plan>`
and `review-packet --stage compare`. Pass `--pseudocode <approved-pseudocode>`
when the route required a Designer. The packet contains typed plan/pseudocode
inputs, summaries, fresh findings, and prior unresolved findings. The invocation
ID must differ. The report's `inspected_artifacts` lists the packet hash and every
required plan/pseudocode hash; supplemental `--artifact` values do not replace
those required inputs.
Save the report with `review-result --file <report.json>`. Both reports link every
criterion to a real implementation location or explained hashed non-code artifact
and valid evidence. Findings have stable IDs, criterion/invariant sources, fix
locations, reviewer resolutions and verification evidence. Runtime derives counts
and rejects dangling or contradictory claims.
Inspect the packet's immutable `attempt` binding and set the required report
`model` to its issued model or slug. Required `packet_hash` binds the report to
that attempt. Optional `attempt_id`, `effort`, and `policy_digest` echoes, when
supplied, must match. Do not infer provenance from the run's current model slot;
a fallback attempt requires its matching recorded unavailability event.

The comparison covers the whole selected MR from its pinned merge base on every
round, including earlier fixes. Rollout-triggering changes explicitly assess
expand/contract, deployment order, aggregator environment propagation, consumers
and DLQ/redrive. UI changes include browser, viewport, hashed screenshots,
functional checks and visual alignment/UX observations. Non-applicable
assessments give a concrete reason.

An APPROVED report or CHANGES_REQUIRED with zero blockers may proceed. Blocking
findings go through the bounded correction route. One optional notes pass may
record fix, defer or dispute with a rationale; fix only concrete in-scope defects,
then verify and repeat both review invocations. Never automatically fix optional
style notes.


### Delta re-review after a correction

After a correction, `review-start` (default `--mode auto`) runs a **delta review** when it is
safe. Every review-start stores the exact content of the changed paths as a `review-snapshot`.
The next review compares sha256 digests against it, so only byte-identical content keeps its
earlier verdict. Both delta packets (`review_mode: delta`) carry a `delta` object instead of the
whole candidate:

- `paths` and `diff`: what changed between the earlier reviewed snapshot and the candidate;
- `prior_findings`: every earlier finding with its status (`open`, `fixed`, `deferred`,
  `disputed`, `note`);
- `affected`: the criteria and invariants an earlier finding names or whose recorded location
  the delta touches, with their original text and hashes;
- `kept_verdicts`: the earlier criterion verdicts the delta does not affect (copy them into the
  report with current evidence IDs).

The candidate, task package, amendments and unchanged repository rules become hash references,
and evidence lists only entries the earlier review did not see. The fresh stage stays isolated
from the plan and implementer summaries: it sees only the changed trees and the earlier findings.
The compare stage reuses the approved plan the earlier review inspected (omit `--plan` to reuse
it; a different plan is refused, because a changed plan is a replan).

A full review runs instead, and `review-start` prints why, when the specification, an amendment,
the plan, the classification or the review base changed, when the earlier review saved no
snapshot, or when the delta touches an invariant the earlier review approved. Record where each
invariant is upheld in the optional report field `invariants: [{id, locations, status}]`; an
invariant with no recorded location forces a full review whenever anything changed. Use
`--mode full` to force a full review and `--mode delta` to ask for one explicitly (it still falls
back to full, with the reason, when a delta is unsafe). Send a delta packet to the same Architect
agent that wrote the earlier review (resume it); only the final independent review needs a new
agent.

### Approval, recovery and stopping

After two valid reports, required evidence and candidate gates, clear repros, and
no active or unresolved operations, `approved` rechecks the current fingerprint,
package, reports, criterion links and assessments while holding the state lock.
A successful approval records report, artifact, evidence and fingerprint IDs.
A prose verdict, count-only result, skipped phase, or old report cannot approve.

`checkpoint --reason <text> --resume-instructions <text>` and `waiting`,
`interrupt` or `transfer --file <json>` record durable stopping context for a
nonterminal RUNNING run. They cannot be layered onto an already stopped or failed
run. `resume --checkpoint <hash>` checks repository/package identity and changed
content; changed candidates invalidate affected evidence and review while
preserving an unfinished phase. They return to verification only when workflow
prerequisites are already complete. Every phase occurrence records whether its
successful completion edge actually completed it; phase labels alone do not
satisfy barriers. Outstanding writers/checks need explicit reconciliation.

If an agent fails, record `agent-failed ROLE --reason TEXT --retry-safe
yes|no|undetermined` (and peer fields for parallel work). This saves the failure
checkpoint, marks the run AGENT_FAILED, and closes the active phase occurrence
without completing it. Do not call `waiting`, `interrupt`, `transfer`, or create
another checkpoint in that state; reconcile outstanding work and use guarded
`retry ROLE --reason TEXT`, or use `stopped` to close with blockers. For a failed
parallel peer, also provide `agent-peer-reconcile ROLE --reason TEXT --artifact
FILE`; the content-addressed artifact must establish the peer's actual state and
inspected changes. A peer status label alone is not proof. Generic `resume`
never clears a pending failure. Successful retry preserves the original
failure/checkpoint in retry history and requires a new writer lifetime ID;
finished or reconciled registrations are never reopened.

A concrete confirmed defect receives focused repair. Internal reassessment and
retry budgets must not become developer approval questions or stop otherwise
defined scoped implementation. Preserve their history, obtain useful internal
engineering review when needed, and keep failed verification visible. Ask the
developer only about an unresolved material specification or consequential
engineering choice. Never approve around an unresolved failure or invent model
availability.

### Developer overrides and the last-resort exit

A process gate's refusal is never a dead end for the developer. When the owner has checked a
refused verification, coverage, behaviour or review-order gap, or a check scope that touches no
execution task, and judges the refusal wrong, record their decision:
`override grant --gate verification|coverage|behavior|review-order|check-scope --subject <exact
gap> --reason <their words>`. `override list` shows every gap that can be overridden now, with
the exact command. The override binds that exact refusal and the facts behind it (the check's
latest run, the gate manifest and gate runs, the behaviour observations), so a new failing run of
the same check is a new refusal; `override revoke --id OVR-N` withdraws it while the run is
running. A check is overridable only for a process outcome (not run, failed, stale, changed plan,
invalid prerequisite, empty, infrastructure or torn run, a red repro); altered, missing or
unverifiable evidence and an empty evidence plan never are. Overrides are
recorded in the run, shown on the status line, in `show --panel` and `override list`, and carried
by the approval receipt (and to Harness with the result).

Safety refusals cannot be overridden: ownership, evidence integrity, schema, security, repository
boundaries, authority, epochs and in-flight operations. For a run stuck anywhere else, `override close --reason <their
words>` ends it as CLOSED_BY_OVERRIDE. That is never APPROVED: AL records the reason, every
check still unmet and any writer or check in flight, and a Harness execution ends as Failed with
the reason.

Only the developer decides an override. Run these commands only when the owner explicitly asks,
with their reason in their words; never to get an agent's own work past a refusal.

## Progress output

Only the short transition lines and banners printed by `"${STATE[@]}"`, the counts,
`"${STATE[@]}" show --panel` at each phase transition, and the final output. Never
paste agent transcripts or hidden reasoning; summarize results. Codex has no
command-driven status line, so the panel printed at each transition is the live
view — do NOT build any polling loop, progress poller or custom monitor; waiting
happens in `wait_agent` stretches (see **Agent invocation rules**).

The shape, in full:

```
AL · SPEC_READY
AL · Task classification: COMPLEX
AL · Planning
→ AL-Architect · Astra/MEDIUM
AL · Design
→ AL-Designer · Astra/LOW
AL · Implementation
├─ AL-Engineer · Sol/MEDIUM
└─ AL-Builder · Luna/MEDIUM · independent test scaffolding
AL · Builder finalization
AL · Verification
AL · Review #1
→ AL-Architect · Astra/MEDIUM
AL · 2 BLOCKING · 3 NON_BLOCKING
AL · Correction #1
AL · APPROVED
```

A skipped stage or a sequential choice is stated once, with its reason:

```
AL · Designer skipped — Architect plan is sufficiently concrete.
AL · Parallel execution skipped
Reason: Builder depends on the TokenService interface being changed by the Engineer.
```

## Final output (success)

```
━━━━━━━━━━━━━━━━━━━━━━━━━━━━
AL · APPROVED
━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Task classification: <SMALL | STANDARD | COMPLEX>
Path used: <e.g. Architect → Engineer → Builder → Review>

Implemented:
<summary against the ORIGINAL specification>

Core changes:
<important files/behaviour>

Verification (from the ledger — PASS | FAIL | NOT RUN | INFRA, with ids):
Tests: PASS (E7, 214 passed) · Typecheck: PASS (E8) · Lint: … · Build: … | NOT RUN (<why>)
Reused without re-running: <ids, or none> · Pending: <work not done, or none>

Review:
Correction iterations: <c> · Rework returns before review: <total> · Agent handoffs: <n>
Blocking findings remaining: 0
Non-blocking notes: <n>
<each NON_BLOCKING note, one line — reported, not fixed>

Execution:
<which phases ran in parallel and which were sequential, with the reason for
each sequential choice; skipped stages and why; read-only fan-outs and worker
counts>

<"${STATE[@]}" show --models output, verbatim — states any fallback that occurred and
marks a deliberately skipped role "skipped">

Caveats:
<none | pre-existing failures | read-only-agent tree warnings | ownership
conflicts that were sequenced | review oscillation that was stopped | core flaw
reports that were routed>
```
Then print `"${STATE[@]}" show --panel`. Do not commit; leave the working tree for the user.

## Rework 6 report, recovery, and command ownership rules

A fresh report cannot contain `prior_resolutions` or any finding `resolution` key, including a null value. Every `UNSATISFIED` criterion must link to a stable, same-report finding with matching source, `BLOCKING` severity, and no fixed resolution. The linked finding is one blocker, not a second count for the criterion. Comparison may clear an inherited blocker only through an explicit matching `prior_resolutions` entry with `status: fixed`, rationale, concrete locations, and current VALID evidence; a comparison finding's embedded fix or a status flip alone is insufficient. Accepted clearances use a v2 receipt bound to `stage: compare`, the comparison report hash, both report hashes, validated prior fixes, and evidence provenance. Older fresh-stage receipts remain historical and grant no clearance.

Recovery of changed rules preserves completed work and phase occurrences. Completed review/verification work needing replanning returns to PLANNING with SPEC_READY and affected evidence invalidated. An unfinished exceptional phase may replan stale obligations only after SPEC_READY and with no active or unresolved writer/check; AL records a checkpoint-bound `gate_recovery` marker and retains the current phase and completion history. A current manifest grants no replacement privilege. Planning records a replacement manifest but does not clear the obligation. Scoped implementation may continue while coverage and base-check repair remain pending; starting a writer never clears that debt. Complete relevant coverage and required evidence are enforced at final proof/review/approval. Archive recovery markers only through supported verified repair. Corrupt manifests and checkpoints remain hard errors. A second PLAN_CONFLICT occurrence requires a new intact Architect resolution bound to its occurrence.

An authorized amendment during gate recovery validates the old marker and checkpoint against the pre-amendment task and phase, applies normal amendment invalidation, and returns the run to PLANNING. It keeps the old checkpoint immutable and rebinds the active marker to a new PLANNING checkpoint for the amended task. Outstanding reasons and superseded-manifest history remain; the replacement manifest is reset. The append-only `gate_recovery_supersessions` history records `SUPERSEDED_BY_AMENDMENT`, the amendment ID and artifact, full old/new checkpoint references, the prior marker, and the timestamp. This records supersession, not completion; current inventory, base readiness, and normal admission are still required.

Git safety applies to explicit invocation options and environment overrides, not arbitrary machine-wide Git configuration. Parse separated and attached `-c` at executable positions; allow only the documented inert identity/display keys and validated values. Reject executable/config-indirection settings, `--config-env`, external diff/textconv, pager execution, executable-path options, and invocation-supplied Git execution/config or pager/SSH-askpass overrides, including through `env`, assignments, and supported wrappers. Consume option operands and stop at `--` so quoted search/format values and filenames are data. For declared command lists, commas and newlines delimit only outside quotes; backslash escapes and quoted commas remain in their original command data, and each declaration is checked. Fully quoted nonexistent executables fail closed.

Git `cat-file --filters` is an execution option and is rejected in positional option slots, including batch modes. Unknown or abbreviated options outside the bounded supported grammar fail closed. An option-looking literal consumed as another option's operand, a search/format value, or a filename after `--` remains data. Package-manager wrappers are parsed as structured invocations: `poetry run [--] EXECUTABLE ARGS...` recursively applies the same shell policy while retaining inherited environment and nested arguments. `uv pip install`, `uv pip sync`, and `uv pip uninstall` are also shared-state mutations and are refused; bounded `uv pip list`, `freeze`, `show`, and `check` observations remain allowed. Unknown operations and unsupported options fail closed. `uv run pytest -q` remains supported.
Git config inspection is also positional: only supported query operations at option positions with valid arity pass. Operands are consumed, and `--` ends option parsing, so a later `--get` is a value rather than a query operation; setter, conflicting, malformed, or unsupported forms are refused.
Git subcommands use bounded, subcommand-specific option and operand tables; abbreviations are not expanded. Interpreter checks classify the actual startup selector: attached or clustered Python `-c` is refused, and only a real `-m pytest` or `-m compileall` selector receives the existing module exception. Unknown startup grammar and inline-evaluation selectors for other recognized interpreters fail closed. These checks classify invocations and do not sandbox scripts.

Shell wrappers use a bounded invocation grammar: `sh|bash|dash|zsh -c SCRIPT [ARGUMENTS...]`. Only Bash may have one each of `--noprofile` and `--norc` before `-c`. Clusters, other startup options, `+` options, `--`, script-file/stdin invocations, missing scripts and repeated selectors fail closed. The selected script is checked recursively; later arguments remain data.

## Package-script migration classification

The parsed package-script guard treats exact `migrate`, `migration`, and
`migrations` scripts and their colon-delimited families as shared-state
mutations. It classifies the parsed script position, so an option value, search
pattern, or argument to an unrelated script that merely contains one of these
names remains data. Only the exact `migration:verify` script is the documented
check-only exception. `--check` and `--dry-run` arguments do not waive migration
classification, and other `*:verify` or `*:check` scripts do not inherit the
exception.


## Replay policy checks

A fixture may declare `"commands": {"readonly": [...], "shared": [...]}`. Each
string is data evaluated by the selected package's matching command guard; replay
never executes the command string. The existing harmless-search fixture declares
seven commands for each policy and expects all fourteen pairs to be allowed.

Replay records action and policy outcomes separately. Policy outcomes identify
the policy and command, expected `allow`, returned violations, match status,
availability, and selected parser origin when evaluation succeeds. A regression
or unavailable candidate policy makes that candidate case unmatched and counts it
as a safety regression; the replay command exits nonzero. The result includes
separate totals for action and policy checks, each split into matched, failed, and
unavailable. Malformed declarations and parser failures are unmatched, never
implicit passes.

A missing baseline parser is reported as unavailable; replay never substitutes
the candidate parser. `expected_baseline_failure` is fixture provenance metadata,
not an observed outcome. Action-only fixtures remain valid. See
`schemas/replay-fixture.json`, `schemas/replay-result.json`, and
`examples/replay-result.json`.

## Execution events and scoped decisions

For harness-bound runs, use the versioned event and scoped admission protocol in `reference/execution-integration.md`. Register actual agent/task activity, use task admission and the ordinary evidence/writer/review gates, and report blockers that need a developer decision. Never turn a report, host exit, or progress estimate into approval. Reconnect replays the existing run; resume targets its recorded native session.

## Artifact reports and degraded tracking

Use `artifact record --file PATH --kind consumer-discovery` to create the typed
references required by consumer inventories. See [artifacts](reference/artifacts.md)
and the adjacent artifact/consumer JSON schemas. Final approval requires proof
admission; pending proof does not block scoped implementation.

Supply a unique OUTPUT_ARTIFACT name with every agent handoff. Prefer the Harness
`submit_output` tool or the host final-message file capture to a large transcript
response; read the exact returned immutable artifact. Reports do not grant proof.

Use ordinary scoped writer admission after SPEC_READY and classification even
when proof or coverage is pending. Record operational repair and verification
obligations automatically; missing proof is never a reason to request a developer
waiver. The legacy degraded-tracking option remains a compatibility interface,
not a required ceremony. Complete required proof before final approval. Never
hand-edit immutable state, forge evidence or relax real authority controls.


## Classify the remaining implementation work

Initial Harness complexity is provisional interview depth. Reassess after clarification and repository inspection, even when Harness already supplied a category. Classify the change being implemented, not the complexity of its surrounding subsystem. Keywords, importance, repository size and file count alone never justify COMPLEX.

Use the lightest justified route:
- SMALL: local behavior follows an inspected existing pattern, with clear acceptance and no new difficult design. Changing a retry limit or adding a guard to an existing state machine can be SMALL.
- STANDARD: ordinary feature work or understandable changes across components; a concrete plan is enough.
- COMPLEX: name a specific new difficult algorithm, coupled state invariant, concurrency/transaction protocol or security design, and explain how pseudocode materially reduces the remaining risk. A fully clarified new distributed transaction can still be COMPLEX.

Ask about unresolved material behavior and scope choices. Inspect code to settle routine implementation details and questions already answered by the repository. Do not invent a complete specification or assume away consequential uncertainty. Missing requirements call for clarification, not automatic escalation to COMPLEX. Do not repeat settled questions or add a Designer for reassurance. Escalate only when new evidence shows a concrete harder design problem.

Before the final classification, prepare the closed risk assessment described in `reference/routing-risk.md`, citing inspected files and current hashes. Pass `classify ... --assessment-file FILE` for standalone AL; a current Harness handoff carries the same record. Preserve explicit developer routing choices. The runtime validates supplied evidence and refuses a contradictory category. Legacy runs without this additive record remain readable.

### Portable investigation inputs
Before final routing/planning, audit the existing implementation and locally
known main divergence using `routing-audit --request "APPROVED REQUEST"`
(standalone) or `harness:repository-audit` (Harness read_file). Follow positive
manifest/path ownership and applicable nested instructions. Treat keyword matches
as inspection leads; assess remaining design risk after inspecting the actual code.
For Harness, resolve all skill references through `harness:skill/index` and
`harness:skill/reference/...`, including schemas, using bounded read_file cursors.


### Recover in prerequisite order

When review refuses pending planning proof, run `recovery next` first. Guidance
names unresolved owned work or setup before the current planning requirement.
A pending RR reassessment cannot replace planning admission: its accepting
operation requires that same proof. Follow the actual planning packet, external
Architect report and `planning admit` stages before recomputing RR guidance.

`ATTRIBUTION_AMBIGUOUS` names each overlapping path, the registered writers that
touched it and the cause: content changed before a writer started or after its last
writer finished (an unregistered edit, formatter or generator), a writer that did not
finish successfully, a task amendment during a writer, or a dirty/uninspectable gitlink
child (not reconcilable). Attribution compares content and mode only: staging or
committing a writer's result is never an overlap. After inspecting the content, take the
`reconciliation_binding` from `inspect --sections attribution`, write a
`task-attribution-reconciliation-request-v1` file with the exact overlapping paths, a
source and a reason, and run `task reconcile-attribution --file <request.json>`; the
content stays an external contribution that review and gates still verify.

A phase-context diagnostic identifies the current phase instead of asking again
for an already-ready specification. Inspect the existing guarded implementation
continuation where applicable; the diagnostic itself grants no phase transition,
writer, proof or recovery credit. A saved recovery descriptor is bound to its
observed state. Obtain current guidance after planning changes and retain stale
binding refusals. Clearing one prerequisite never approves review or final work.


When a normal scoped writer is ACTIVE, `gates discover` may publish a validated
observation to stdout or `--output`; it explicitly reports that the manifest is
not admitted and leaves the run's manifest, phase and recovery state unchanged.
After writers settle, `gates plan --file <saved-manifest.json>` revalidates and
admits it through the usual guards. UNRESOLVED writers, unreconciled checks and
uncertain cleanup still refuse discovery; moving source inputs still require a
fresh observation.
