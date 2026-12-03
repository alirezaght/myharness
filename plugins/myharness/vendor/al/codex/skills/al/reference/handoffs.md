# AL handoff templates

Every prompt starts with the block below, then the mode-specific section.
Replace `<...>` with the verbatim artifact. Required-output headings are the
contract AL validates on return.

**Direct source artifacts, never a summary chain.** No agent may receive only
the previous agent's summary. Every prompt carries the ORIGINAL specification
verbatim, and every stage that needs the plan, the pseudocode, the real diff or
the verification output gets the artifact itself. A long artifact may be
referenced **by hash plus the relevant excerpt or delta** — original text cut
from the artifact, never a paraphrase — and the agent reads the rest by hash when
it needs it. Plans do not restate the specification; they cite criterion IDs.
Reviewer findings never become the specification either: they sit below it in
the authority order and are quoted as findings, not requirements. Each agent ends
with a structured handoff record (`reference/schemas/agent-handoff-record.json`)
that the next agent receives by hash instead of a prose summary.

```
AL WORKFLOW HANDOFF — you are <agent display name>. Read your agent instructions first.
Repository root: <path>. Follow root and nested AGENTS.md.

ORIGINAL USER SPECIFICATION (immutable, highest authority):
<<<SPEC
<verbatim task text after $al>
SPEC>>>

TASK CLASSIFICATION: <SMALL | STANDARD | COMPLEX> · PATH: <the route AL is running>
(omit this line in MODE: PLAN — the Architect decides it there)

PRE-EXISTING WORKING-TREE CHANGES (user's, not AL's — do not touch or revert):
<preexisting_changes list, or "none">

```

## Role-host handback

Return this through the host's supported message/return channel when the current
host cannot establish required AL role dispatch. This is an operational handoff,
not a product decision request, new approval, or runtime authority token. Include
source artifacts themselves or their existing immutable references; do not create
a new AL run, reset a pin, or claim a role invocation that did not happen.

```text
AL ROLE-HOST HANDBACK
Status: PENDING_HOST_DISPATCH (not AL APPROVED)
Repository / checkout: <exact existing repository and checkout>
Original task: <verbatim original request or immutable task-package reference>
Accepted specification: <exact version/hash/reference and accepted amendments>
Existing run: <AL session ID and Harness execution/task IDs, or not started>
Current artifacts: <plans, authored changes, reports and actual check references>
Required roles pending: <role + purpose, e.g. Architect plan or fresh review>
Host readiness: <UNAVAILABLE | UNKNOWN>
Observed capability / restriction: <advertised tool/role contract or exact refusal;
  say unknown when no supported evidence exists>
Existing writers/checks: <actual IDs/states and reconciliation needs, or none>
Requested main-supervisor action: <dispatch missing roles under existing guards,
  reuse current authored work, then continue the same accepted task>
```

The main supervisor verifies its own role-host readiness and current run state,
then completes the required planning/review with actual role invocations. Keep
implementation, verification and AL approval statuses separate. Preserve original
specification authority, model policy, writer ownership and unresolved evidence;
this handback does not waive any of them.

## Knowledge bundle references

When a Harness handoff contains a knowledge bundle reference, preserve its exact
bundle hash, task, snapshot and purpose in the handoff. Treat retrieved claims as
sourced context with their verification and freshness labels; they do not approve
decisions, change execution authority, or replace the immutable specification,
plan, pseudocode or required direct artifacts. Use authenticated Harness read
tools only when the current host exposes them; otherwise continue from the complete
standalone handoff and mark unavailable knowledge context plainly. Native profiles
first await assignment, then read every authenticated handoff page before work.
Normal packet-local AL review remains supported. Clean-review knowledge remains
unavailable because native metadata cannot establish absence of inherited context.
An older bridge that loses compatible knowledge access retains its existing
execution authority; do not silently upgrade its pin.

Use the exact AL session identifier supplied by the generated launcher handoff
for every `--session` command. It may differ from the short AL ledger run ID
shown in the EVIDENCE block; that ledger ID is for evidence attribution, not a
replacement session value. Native harness or conversation IDs are attribution
only and must never be passed as `--session`.

Claude's native `start` inspects an existing run only to validate its pointer,
schema, attribution and repository identity; it never resumes that run. A new
implicit start may use a different working directory in the same repository and
publishes a distinct AL ID after saving the new state. Failed publication
restores the previous pointer and preserves the previous run. Explicit commands
against each run remain bound to that run's own working directory.

## Concurrency block (add to EVERY agent that may write while a sibling runs)

Add verbatim to `al-engineer` and `al-builder` whenever the phase was launched
in parallel. Omit it entirely for sequential phases — a lone writer must not be
told a peer exists.

```
PARALLEL EXECUTION — a sibling agent is writing to this SAME working tree right now.
YOU OWN (write only these paths):
- <path>
FORBIDDEN THIS PHASE (owned by <peer display name>; read them if you need to, never write them):
- <path>
UNSTABLE INTERFACES (being changed by <peer display name> right now — do not code against them):
- <interface/signature/schema/event, or "none">
Rules:
- Do not create, edit, move or delete anything outside YOU OWN. New files must sit
  inside a path you own; if you need one elsewhere, report it, do not create it.
- No repository-wide or directory-wide formatter, linter --fix, codemod, or
  `pnpm -w` write command: it would rewrite your peer's files mid-edit.
- Run NO command that mutates shared working-tree state: package install,
  lockfile change, code generation, migration, snapshot update, shared build, or
  any git operation. Report the need instead.
- Re-read a file immediately before editing it. Never `git add`, `git stash`,
  `git checkout`, `git commit`, or revert anything.
- Run only verification scoped to what YOU touched. Do not judge a failure that
  points at your peer's files — report it.
- If the work genuinely requires a FORBIDDEN path, STOP that part of the work and
  report it as `OWNERSHIP_CONFLICT: <path> — <why it is unavoidable>`. AL will
  sequence it. Never edit it "just this once".
```

## al-architect · MODE: PLAN
Add: `MODE: PLAN`, and — when AL ran a read-only investigation fan-out —
`INVESTIGATION_REPORTS (AL-Scout, read-only leads — verify before you rely on
them; they carry no authority): <verbatim reports>` (else the line
`INVESTIGATION_REPORTS: none — AL ran no scouts`).
State: `Answer the specification validity gate FIRST. Then classify the task and
decide whether pseudocode is genuinely needed (COMPLEX always uses the Designer). If you answer DESIGNER_REQUIRED:
NO, your IMPLEMENTATION_PLAN is the implementation guidance and must be concrete
enough to build from. Before finalizing a SPEC_READY plan, determine from intended
behavior and affected components whether migrations or Pub/Sub subscriptions are
in scope, regardless of filenames or eventual diff. For either trigger, inspect
actual target-repository CI/deployment/infrastructure/environment sources,
including unchanged files: trace relevant effective CI job timeouts through
includes, shared templates, defaults, job overrides, and applicable project or
runner limits; inspect per-environment feature/pilot/rollout flags, including
staging pilot gates and overrides. Record source paths and keys/locations,
effective values or explicit gaps, design/verification consequences, migration
duration/batching and subscription activation/deployment sequencing, and required
resolution for missing or inaccessible sources. Do not guess values or request
unauthorized changes. Only unresolved material specification or developer engineering choices use
SPEC_BLOCKED. Missing infrastructure inputs remain explicit operational repair
and verification obligations; continue defined scoped implementation.`
Required output: `SPEC_STATUS: SPEC_READY|SPEC_BLOCKED`.
- On `SPEC_BLOCKED`: `BLOCKING_QUESTIONS` (each with `WHY_MATERIAL` and `RECOMMENDED`),
  `WHAT_IS_CLEAR` — and nothing else.
- On `SPEC_READY`: `TASK_CLASSIFICATION`, `CLASSIFICATION_REASON`, `IMPLEMENTER`,
  `IMPLEMENTER_REASON`, `DESIGNER_REQUIRED`, `DESIGNER_REASON`,
  `ASSUMPTIONS`, `INVARIANTS`, `IMPLEMENTATION_PLAN` (with
  `INFRASTRUCTURE_CONSTRAINTS`—trigger/applicability, inspected source-backed
  timeout and per-environment flag findings, consequences, unresolved gaps or a
  brief not-applicable rationale—plus `CORE_SCOPE`, `SUPPORT_SCOPE`,
  `INTEGRATION_POINTS`, `EDGE_CASES`, `RISKS`),
  `WRITE_OWNERSHIP` (with `CORE_FILES`, `SUPPORT_FILES`, `SHARED_FILES`),
  `PARALLEL_ASSESSMENT` (with `BUILDER_EARLY_WORK`, `BUILDER_DEFERRED_WORK`,
  `INTERFACE_STABILITY`, `SHARED_STATE_COMMANDS`, `PARALLEL_SAFE`, `REASON`),
  `TEST_PLAN` (with `VERIFICATION_COMMANDS`), `EVIDENCE_PLAN`,
  `RUNTIME_PREREQUISITES`, `ACCEPTANCE_CRITERIA`.
Delivery: return the complete plan verbatim through authenticated `submit_output`
when available, otherwise in the final response, following **Named report output**.
The supervisor or host captures the complete content verbatim and records the
artifact; the read-only Architect does not create a plan file.

Use exact measurements during discovery; do not estimate a file's line count
because inline Python is unavailable. `wc -l -- FILE...` is supported for newline
counts. For counts that include a final unterminated line, use the packaged
standard-library helper from the actual supplied package path:

```sh
python3 -I -S -B "<AL_PACKAGE>/scripts/al_readonly_lines.py" -- FILE...
git --no-pager --no-optional-locks branch --show-current
```

The helper reports measured counts or a bounded error; it never invents a count
for missing, aliased, oversized or changing input. Literal `sh -c` wrappers use
the same recursive command validation. Arbitrary inline Python and heredocs
remain unsupported; isolation flags alone do not make evaluated code read-only.
These invocation checks do not replace the host's filesystem permissions.

## al-architect · PLANNING REPORT
After `classify` and `gates plan`, continue the same Architect agent with the
output of `"${STATE[@]}" planning packet`: the packet and its `report_template`.
State: `Return the report_template as JSON with every FILL: text replaced and the
full ordered IMPLEMENTATION_PLAN in implementation_plan, including concrete writer steps,
file contracts, test commands and evidence areas. Rewrite the example states, transitions, outcomes, failures and scenarios to describe
this task's observable behavior. Keep every identity, binding and routing field
exactly as given. Set invocation_id to your invocation id if you can see it;
otherwise leave it, the supervisor stamps it.`
Required output: the completed `architect-planning-report-v1` JSON and nothing else.
Deliver it through authenticated `submit_output` when available, otherwise as the
final response. The supervisor captures the exact JSON using its own Write or host
final-message capture and records the artifact. The Architect returns content; it
does not write the report file or run a generator. The supervisor runs `planning
report --file <report.json> --invocation-id <id>` (the id the host reported when it
dispatched or answered the Architect) and `planning admit --file`; a report still
containing `FILL:` is refused.
For a `planning rebind` draft, also deliver both issued packets, the preserved
original report, amendments, derivation receipt and `revalidation_template`.
Require a current assessment of source, specification, routing and amendment
impact, and the actual invocation ID. Reuse valid authored content; add or change
obligations when acceptance changed. Return the final report and revalidation
JSON separately for supervisor capture. The derivation receipt grants no proof.

## al-architect · MODE: RESOLVE_CONFLICT
Add: `MODE: RESOLVE_CONFLICT`, `APPROVED PLAN: <plan>`, `INVARIANTS`,
`ACCEPTANCE_CRITERIA`, and either `PLAN_CONFLICT REPORTED BY AL-DESIGNER:
<verbatim>` or — for a pre-review defect `"${STATE[@]}" rework` sent here (exit 12) —
`DEFECT NEEDING A DECISION: <verbatim CORE_FLAW_REPORTS item or failing check,
with its ledger id and log path>` plus `WHY NOT FAST PATH: <rework's reasons>`.
State: `The conflict may mean your plan was wrong. Say so if it does.`
Required: `PLAN_STATUS: REVISED|UNCHANGED`, `RESOLUTION`.

## al-designer (only when DESIGNER_REQUIRED: YES)
Add: `APPROVED PLAN: <plan>`, `INVARIANTS`, `ACCEPTANCE_CRITERIA`,
`WRITE_OWNERSHIP + PARALLEL_ASSESSMENT (from the plan): <verbatim>`,
`WHY YOU WERE INVOKED: <the Architect's DESIGNER_REASON, verbatim>`,
and for a rerun after a conflict: `CONFLICT RESOLUTION: <architect output>`.
State: `Inspect the real code before writing pseudocode. Cover the parts that
genuinely need it — do not restate the plan. If the plan is incompatible with the
repository, return a single PLAN_CONFLICT line and nothing else.`
Required: `PSEUDOCODE` (+ `TESTS_NEEDED`, `EARLY_SUPPORT_SAFE`,
`DEFERRED_SUPPORT`, `OPEN_QUESTIONS`) **or** a single `PLAN_CONFLICT: <reason>` line.

## al-engineer (implementation)
Add: `APPROVED PLAN`, `INVARIANTS`, `ACCEPTANCE_CRITERIA`, and either
`PSEUDOCODE: <verbatim>` or
`PSEUDOCODE: none — no Designer ran for a <SMALL|STANDARD> task; the APPROVED
PLAN is your implementation guidance`, plus
`YOUR SCOPE: CORE blocks + anything the core needs to function`, and the
**concurrency block** when the phase runs in parallel.
State: `Write the focused tests you need to develop or validate difficult logic;
leave broad coverage, fixtures and wiring to AL-Builder and list them. Never
weaken an existing test.`
Required: `IMPLEMENTATION_SUMMARY`, `CHANGED_FILES`, `DEVIATIONS_FROM_PSEUDOCODE`
(or from the plan when no pseudocode existed), `VERIFICATION_RUN`,
`LEFT_FOR_BUILDER`, `OWNERSHIP_CONFLICTS` (parallel phases only; `none` if
clean), `CONCERNS`.

## al-engineer · REWORK (pre-review defect — fast path or after the Architect)
A rework batch remains two local returns. Exit 10 after a needed further return records a pending Architect reassessment or a precise cap stop; it is not an instruction to end the task or reset a counter. Prefer `followup_task` to the Engineer instance that wrote the core. Add:
`REWORK <n> of 2 (this batch)`, `DEFECTS (confirmed; fix all of them in this one
pass): <verbatim CORE_FLAW_REPORTS items / failing checks, each with ledger id and
the failing lines of its log>`, `ARCHITECT RESOLUTION: <verbatim, or "none — fast
path: cause demonstrated, local, interfaces and invariants unchanged">`, and the
current `git diff` of the affected files.
State: `Fix exactly these defects. No redesign, no interface change — if the fix
turns out to need one, stop and say so under CONCERNS. If no repro is recorded
yet (Architect route, unproven cause), record the one the resolution names
before touching code and see it go red. Prove each fix by re-running that repro
command unchanged — it must PASS — plus any focused ledger check it needs.`
Required: the implementation contract.

## al-architect · REWORK_REASSESSMENT
The supervisor supplies the current immutable `rework-recovery packet` and the exact evidence references. Inspect that packet, its bound source/evidence, failure history, remaining criteria and blockers. Return the decision JSON described by `reference/schemas/rework-recovery-decision.json`: allow only for verified progress, a newly exposed independent defect, or a revised source-backed diagnosis; decline when no useful next step exists. Name a concrete bounded next action, include all remaining criteria and inspected packet/attempt hashes, and provide supporting evidence for an allow. Do not launch checks, change state, or treat a decision as permission, specification approval, or final review. The supervisor submits the report through the locked `rework-recovery decide` command.

## al-builder · RESUME (after rework)
Continue the Builder instance. Add: the Engineer's rework summary and diff, and
`AFFECTED SUPPORT WORK: <only the tests/wiring/fixtures the fix touches>`.
State: `Resume only the affected work. Everything else you finished stands.`
Required: the FINALIZATION contract.

## al-builder · MODE: SOLO (SMALL path, Builder is the only implementer)
Add: `MODE: SOLO`, `APPROVED PLAN`, `INVARIANTS`, `ACCEPTANCE_CRITERIA`,
`VERIFICATION_COMMANDS: <from plan>`.
State: `No Engineer ran and there is no core diff: the whole task is yours. The
approved plan is your implementation guidance. Cleanup stays inside this task.
If the work turns out to be correctness-sensitive beyond routine implementation,
report it under CONCERNS instead of pushing through.`
Required: the `MODE: FINALIZATION` contract, with
`EARLY_WORK_RECONCILED: none — no early phase`.

## al-builder · MODE: EARLY (only when running parallel to the Engineer)
Add: `MODE: EARLY`, `APPROVED PLAN`, `INVARIANTS`, `ACCEPTANCE_CRITERIA`,
`PSEUDOCODE`, `EARLY_SUPPORT_SAFE (your whole scope this phase): <verbatim
designer list>`, `DEFERRED_SUPPORT (NOT yours yet — the Engineer's core is still
being written): <verbatim>`, and the **concurrency block**.
Also state: `The core does NOT exist yet. Do not import, call, assert against or
type against symbols the Engineer has not written. Do not run the plan's
VERIFICATION_COMMANDS and do not report a PASS/FAIL verdict for the change —
failures now are expected and meaningless. Build only what stands on its own.`
Required: `EARLY_BUILD_SUMMARY`, `CHANGED_FILES`, `NOT_YET_POSSIBLE`,
`OWNERSHIP_CONFLICTS`, `CONCERNS`.

## al-builder · MODE: FINALIZATION (the barrier)
Runs after any early phase, and on any path where support work is left over.
Add: `MODE: FINALIZATION`, `APPROVED PLAN`, `INVARIANTS`, `ACCEPTANCE_CRITERIA`,
`PSEUDOCODE` (verbatim, or `none — no Designer ran`),
`AL-ENGINEER SUMMARY: <verbatim>`,
`FINAL CORE DIFF: <git diff of the Engineer-owned paths>`,
`CURRENT DIFF STAT: <git diff --stat>`,
`YOUR EARLY WORK (already on disk, from MODE: EARLY): <verbatim EARLY_BUILD_SUMMARY,
or "none — you did not run early">`,
`STILL OWED: <DEFERRED_SUPPORT + NOT_YET_POSSIBLE + LEFT_FOR_BUILDER items>`,
`VERIFICATION_COMMANDS: <from plan>`.
State: `The Engineer is finished and every other agent has stopped. The whole tree
is yours now — no ownership restrictions apply. Reconcile your early work against
the real core, then finish the remaining work and run verification. Cleanup stays
inside this task; report anything you suspect in the core instead of redesigning it.`
Required: `BUILD_SUMMARY`, `CHANGED_FILES`, `VERIFICATION` (ledger ids), `PENDING`, `PRE_EXISTING_FAILURES`,
`CORE_FLAW_REPORTS`, `EARLY_WORK_RECONCILED`, `CONCERNS`.

## al-scout · MODE: INVESTIGATE (Phase 1, read-only fan-out)
Add: `MODE: INVESTIGATE`, `BRIEF: <one narrow question>`.
State: `Read-only. Siblings are running concurrently in this tree; you must not
write anything. Answer only this brief.`
Required: `SCOUT_BRIEF`, `FINDINGS`, `RELEVANT_FILES`, `PATTERNS_AND_CONVENTIONS`,
`GAPS`, `CONFIDENCE`.

## al-scout · MODE: ANALYZE (large-diff review fan-out)
Add: `MODE: ANALYZE`, `ANGLE: <one review angle>`, `ACCEPTANCE_CRITERIA`,
`APPROVED PLAN`, `GIT DIFF: <full diff>`, `VERIFICATION RESULTS`.
State: `Read-only. The tree is frozen — do not write. You may NOT approve or
reject: AL-Architect alone issues STATUS. Report only your angle.`
Required: `SCOUT_ANGLE`, `OBSERVATIONS`, `NOTHING_FOUND`, `COVERAGE`.

## al-architect · MODE: REVIEW (two context-isolated invocations)

The runtime owns stage separation. For fresh review, pass only the frozen fresh
packet from `"${STATE[@]}" review-packet --stage fresh`; it excludes plan, pseudocode,
and implementer summaries. Save a structured report with `"${STATE[@]}" review-fresh
--file <report.json>` before creating the comparison invocation. Start comparison
with `review-compare-start --plan <approved-plan-file>` and add
`--pseudocode <approved-pseudocode-file>` when the route required a Designer.
The compare packet contains typed input references and content. Its report lists
the packet hash and every required plan/pseudocode hash in `inspected_artifacts`;
supplemental artifacts do not substitute for required inputs. The packet is
available only afterward and must be reviewed in a separate invocation with a
distinct ID. Never reuse a conversation or prompt history that exposed the plan
during fresh review.

Both reports include review/stage IDs, unique invocation ID, role/model, task,
candidate and packet hashes, inspected artifact hashes, every criterion with
status/rationale/location/evidence, findings with stable IDs and sources, prior
resolutions with explicit status, and a derived status. Fresh reports carry no
historical findings or resolutions; comparison alone resolves prior blockers,
and only an evidenced `fixed` resolution clears one. Comparison additionally supplies plan defects
and rollout/UI assessments. Link only real artifact locations and valid evidence.
The report is a JSON file passed to the corresponding runtime command; prose
counts and summary-only verdicts are rejected. See `review.md` for the schema and
assessment requirements.

Every packet carries an immutable stage attempt with the approved Architect
model slot and policy digest. The report's required `packet_hash` and `model`
must bind to that attempt; optional echoed `attempt_id`, `effort`, and
`policy_digest` must also match. If the issued model becomes unavailable before
its report is accepted, record unavailability and explicitly replace only that
unsaved packet with `review-packet --stage <fresh|compare>
--replace-unavailable-attempt`. The prior packet is archived and abandoned. Do
not replace a saved report or change a report's model to the run's latest slot.
An accepted fresh attempt remains fixed if the comparison stage later uses a
recorded approved fallback.

Gate manifests declare environment dependencies only through duplicate-free
`env_names` (names only; omitted means empty, and `env` is rejected). Include
selected/anticipated paths, units, and current source hashes. Independent gate
inventory retains earlier paths and discovers applicable repository inputs, so
a replacement manifest cannot erase a known obligation. N/A is appropriate
only when the repository is source-free for that category; unresolved semantics
remain blocking.

The comparison checks the full selected MR from its pinned merge base, all
corrections, earlier unresolved findings, and explicit fix/dispute/defer
rationales. `APPROVED` or `CHANGES_REQUIRED` with zero blockers may advance to
the bounded notes pass or final verification. Any blocker requires correction.

**Delta re-review (after a correction).** When `review-start` reports a delta
review, resume the Architect agent that wrote the earlier review (the printed
resume call) with the delta packet instead of a full packet. Both stages still use
separate invocations; the fresh stage sees only the changed trees, the earlier
findings and the affected criteria and invariants, and the comparison stage also
sees the implementer handoff records. Omit `--plan` at `review-compare-start` to
reuse the reviewed plan. The final independent review of an approval-bound
candidate may use a fresh agent; record it with `agent record --fresh-reason`.
Reports stay compact: findings as one-sentence records with source, severity and
locations, no restated spec or packet, kept verdicts copied for unaffected
criteria, and invariant locations in the optional `invariants` field.

## al-engineer / al-builder (correction)
Add: `CORRECTION ITERATION: <c> of 6`, `REVIEWER FINDINGS FOR YOU (exact, all
SEVERITY: BLOCKING, TYPE <CORE|BOTH> or <TESTS_BOILERPLATE|BOTH>): <verbatim
findings>`, `APPROVED PLAN`, `INVARIANTS`, `ACCEPTANCE_CRITERIA`, `PSEUDOCODE`
(or `none`), the **concurrency block** when the corrections run in parallel, and
for a sequential Builder the Engineer's handoff record (by hash) plus its diff.
Send the correction to the warm writer instance that did the work (`agent resume
--role <role>` prints the call); only the findings, the new diff and new ledger
rows are new.
Instruct: fix exactly these findings, nothing else; the ORIGINAL specification
still outranks any finding; dispute a wrong finding under CONCERNS with evidence
instead of applying it. NON_BLOCKING findings are NOT routed and must not be
worked on.
Required: same headings as the agent's implementation/finalization contract (the
Builder answers on the FINALIZATION contract; parallel runs add
`OWNERSHIP_CONFLICTS`). A Builder correcting in parallel with the Engineer runs
only verification scoped to its own findings — AL re-runs the full
VERIFICATION_COMMANDS at the barrier.

## Named report output

OUTPUT_ARTIFACT: <unique JSON/Markdown filename for this invocation>
Return the complete plan or report verbatim through authenticated `submit_output`
when available, with this name and the current graph revision; after success,
return only its immutable artifact reference. Otherwise return the complete raw
content in the final response. The supervisor or host captures that exact content
using its own Write or final-message capture (for Codex CLI,
`--output-last-message FILE`) and records the artifact. A read-only Architect never
needs filesystem Write, scratch files, heredocs, inline Python or a generator;
this report outbox grants no filesystem write authority. Writing agents may use an
explicitly authorized report file outside the repository.

Under `step` (and wherever a prompt names it), the Architect instead stores the complete
report with the exact `inbox put --attempt ID --role al-architect` command its prompt gives,
the report in a quoted heredoc. The entry binds the issued attempt; the role is declared and,
on Claude, enforced by the read-only guard, which admits that put besides the agent's
`progress`, `ask` and `handoff-record`, each only from the trusted launcher, for this
project and with the agent's own role. A Codex read-only role returns the report as one
JSON block in its final message and the supervisor saves it verbatim to the result path.
`step`, `planning report --from-inbox`, `review-fresh --from-inbox` and `review-result
--from-inbox` consume it. `step` writes every dispatch prompt to a file and the supervisor
passes its path ("Your instructions are in FILE"), never its contents; a fresh review's
prompt is its packet alone.

Missing content or a failed submission/capture is an `OUTPUT_BLOCKED` operational
issue, not approval or a specification decision. Retain any complete content and
report the capture failure separately; missing filesystem Write alone is not
`OUTPUT_BLOCKED`. Never claim a file exists without successful capture or scrape
a matching prompt from transcript text. The supervisor records the captured file
with `artifact output --name NAME --file FILE` and retrieves it with `artifact show
--name NAME`.

## Carry source-bound CI recipes into plans and handoffs

The plan and direct writer body must carry the inspected CI source paths/hashes,
exact target argv and config, check cwd, required locked setup, non-secret
environment provisioning, required/advisory status, and the complete dependency
scope. Keep the tool target separate from that scope. Consult
`evidence.md` for the source-backed example and the limits of ordinary evidence
execution; do not imply that registering or running evidence performs package
setup.

Register the exact command and cwd before generating the writer handoff, with
all CI scripts, configs, manifests, locks and imported sources in scope. The
generated evidence block routes the writer to a registered area; it does not
carry or reconstruct the source recipe, so keep the recipe and prerequisites in
the body. Writers run the generated area command rather than rebuilding a bare
Ruff/mypy invocation. Regenerate the handoff after a relevant plan change. If
the managed profile cannot represent the actual setup or environment, pass that
limitation as an unresolved verification obligation instead of bypassing it.

## Generate every writer handoff

For initial Engineer/Builder work, Builder finalization, rework, corrections and
follow-up dispatch, prepare a UTF-8 body file with the template above, original
specification, applicable artifacts, ownership and any concurrency instructions.
Admit/start the writer with the existing lifecycle, then generate its complete prompt:

```sh
"${STATE[@]}" writer handoff --id WRITER_ID --body-file /path/to/body.md
```

Pass the complete generated stdout verbatim to the supported spawn/follow-up
mechanism. Do not assemble or copy evidence blocks manually. The command appends
an authoritative EVIDENCE block bound to the active writer, immutable AL run,
repository, platform and concrete registered evidence areas. Optional repeatable
`--area AREA` selects areas; omission selects the whole plan. Register new checks
before regenerating. The body is preserved verbatim and the complete prompt is
snapshotted with a writer-bound receipt. Generation does not execute checks,
finish the writer, prove delivery, or intercept arbitrary host dispatch.
Regenerate after relevant plan, writer or phase changes.

When the writer returns, close it with `writer finish --id WRITER_ID --outcome
success --evidence auto`, which runs the registered areas its changed paths reach
and prints the next step; after the last writer, `verify` runs the remaining
evidence and the gates and starts review.

An intact generated handoff file is a valid delivery when the host supports
file-based input; the writer must read the complete file, including every page
and the managed EVIDENCE block, before work begins. Acknowledge its byte count
and digest when available. The file may be supplied as the handoff without
pasting a large prompt into a message; use `writer handoff --area AREA` to select
the relevant registered checks before generation. Preserve the original spec,
plan and referenced inputs in the handoff body.

Under Harness, register the actual agent before writer admission when required;
the agent waits for its generated work handoff. Workers use the generated
`al_command` evidence route; the controller binds their own writer. Native
launcher commands are a separately identified route. Read-only handoffs omit the
managed writer block.

## Explicit user continuation
An explicit user turn may authorize continuation of a historically declined or capped bounded subsystem. This is distinct from ordinary scoped implementation, which must not be blocked solely by that internal budget. Preserve the exact user message/provenance as an immutable artifact, then submit the closed continuation request described by `reference/schemas/rework-recovery-continuation.json`. It must bind the latest checkpoint and current candidate and grant exactly two returns. Do not manufacture user authorization or use generic resume.
