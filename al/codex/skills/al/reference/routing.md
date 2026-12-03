# AL routing — the spec gate, the classification, the three paths and the light route

Routing reflects the remaining design risk after specification clarification and
code inspection. Preserve explicit developer routing choices. Reassess only when
new material design evidence warrants it; tooling trouble and repository size
never justify extra stages. Keep local established-pattern work on the lightest
supported path and reuse agent context.

## 1. The specification validity gate

AL-Architect's first output line is `SPEC_STATUS: SPEC_READY` or
`SPEC_STATUS: SPEC_BLOCKED`.

`SPEC_BLOCKED` is for MATERIAL ambiguity only — contradiction, missing required
behaviour, unspecified security behaviour, several fundamentally different
implementations that all satisfy the wording, or a conflict with another
explicit requirement. It is **not** for detail a competent engineer settles from
the codebase.

- `SPEC_READY` ⇒ `"${STATE[@]}" spec-gate SPEC_READY`, print `AL · SPEC_READY`, continue.
- `SPEC_BLOCKED` ⇒ `"${STATE[@]}" spec-gate SPEC_BLOCKED --reason "<short>"` (exit 8).
  Print the Architect's `BLOCKING_QUESTIONS` (each with its `RECOMMENDED` answer)
  and `WHAT_IS_CLEAR` verbatim, finish
  with `STATUS: SPEC_BLOCKED` for the affected scope; continue independently
  defined authorized work. Never convert a
  blocking question into an assumption, and never invent a major requirement to
  keep the run moving.

For a standalone run, continue from the checkpoint recorded by `spec-gate`:
resume with its `stopping_checkpoint`, record the user's answer with
`task amend --file <answer.json>`, then rerun `spec-gate SPEC_READY`. The answer
does not itself clear the specification block; rerun the gate before advancing
the workflow.

For a Harness-bound run, use the scoped developer decision and acknowledgement
workflow in [execution integration](execution-integration.md#reporting-and-admission).
Do not use `task amend` for that run; continue the affected scope only through
the Harness decision and any required Architect revalidation.

## 2. Task classification

AL-Architect returns `TASK_CLASSIFICATION`, `IMPLEMENTER` and
`DESIGNER_REQUIRED`. AL records them with:

```
"${STATE[@]}" classify <SMALL|STANDARD|COMPLEX> --designer <yes|no> \
       --implementers <al-engineer[,al-builder]> \
       --reason "<classification reason>" --designer-reason "<why / why not>" \
       [--hard-part "algorithm|invariant|protocol:<name>"]   # required for COMPLEX
```

COMPLEX needs a **named hard part**: the algorithm, the invariant or the protocol
that is hard to get right (for example `invariant: balance never goes negative
under concurrent withdrawals`). Give it with `--hard-part`, as a reason that starts
with `algorithm:`, `invariant:` or `protocol:`, or through an assessment's new-design
hard part. Breadth (many files, several services or modules) and defect or finding
counts are **not** reasons: a hard part that argues only from them is refused. Without
a named hard part, classify STANDARD.

The command prints the classification, the path, and — when the Designer is
skipped — the reason. A skipped Designer is **expected behaviour, not an error**.

`$al` means "use AL's quality controls". It does not mean "spend every agent on
every task".

## 3. The three paths

### SMALL
`Inspect/clarify → (Engineer OR Builder) → focused tests → independent Architect review`

For small bug fixes, localised behaviour changes, straightforward refactors,
small API changes, one/few-file changes, well-understood existing patterns,
little algorithmic uncertainty.

- Designer is skipped. No pseudocode is produced. For a clear local pattern, the
  supervisor records the ready specification, source-backed risk assessment and
  brief implementation guidance; a separate pre-write planning agent/report is
  unnecessary. Keep required final runtime proof and independent review honest.
- ONE implementer, chosen from the work itself: `al-engineer` for a
  reasoning-heavy bug or correctness-sensitive change, `al-builder` for routine
  implementation. `both` only when both are genuinely needed — and then
  sequentially, Engineer first.
- No early parallel Builder work, no finalization barrier unless the implementer
  reports work left over (then FINALIZATION runs, and `"${STATE[@]}" phase` records the
  escalation).
- No read-only fan-outs.

### STANDARD
`Architect → Engineer → Builder if needed → Verify → Architect review`

Normal feature work where planning matters but pseudocode would not materially
improve the implementation.

- Designer is skipped; the Architect's plan is the implementation guidance, and
  it must be concrete enough for that.
- AL-Engineer implements. AL-Builder runs in a later integer group (for example 2 after Engineer group 1) only when
  there is real support work (`LEFT_FOR_BUILDER` non-empty, or the plan's
  `SUPPORT_SCOPE` is not trivial). No Builder round for its own sake.
- Parallel writers only in the unusual case where the six conditions in
  `parallelism.md` all hold with no Designer second opinion — normally
  sequential.

### COMPLEX
`Architect → Designer → Engineer + safe independent Builder work → Builder
finalization → Verify → Architect review`

For a named hard part that remains after clarification and inspection: a
specific new algorithm, a coupled invariant, or a concurrency, transaction or
security protocol. Name it (`--hard-part`) and why pseudocode helps. The number
of files, services or earlier defects never makes a task COMPLEX. A localized change to
an existing state machine or retry implementation may still be SMALL; inherited
subsystem complexity and keywords are insufficient.

- Designer runs (see below), read-only, on the real code.
- Early parallel Builder work is allowed when — and only when — `parallelism.md`
  §B clears it. The finalization barrier always runs.

## 4. When AL-Designer runs

Designer is invoked when `DESIGNER_REQUIRED: YES`, which AL-Architect answers
YES only when pseudocode **materially reduces implementation risk**. A COMPLEX
classification always uses the Designer (`classify COMPLEX --designer no` is
refused); the choice applies to SMALL and STANDARD. In practice:

- **Skipped** for SMALL and most STANDARD tasks; skipped whenever the plan is
  already concrete enough to implement from. Record it in the output:
  `AL · Designer skipped — Architect plan is sufficiently concrete.`
- **Used** for COMPLEX logic where writing the flow out first prevents a wrong
  implementation.
- The Architect may also request it for a STANDARD task with one genuinely hard
  sub-problem; that is a `DESIGNER_REQUIRED: YES` answer, and `"${STATE[@]}" classify
  --designer yes` records it.

Designer never runs merely because the agent exists, and never to spend a
stronger model on an easy task.

`PLAN_CONFLICT` from the Designer goes back to AL-Architect
(`MODE: RESOLVE_CONFLICT`) before any implementation starts, and implementation
never continues with an unresolved conflict.

## 5. Rework exhaustion routes to a bounded Architect reassessment

A small confirmed defect found during finalization or verification does not
re-run planning, add a Designer, or re-classify the task. `"${STATE[@]}" rework`
sends a confirmed local defect to AL-Engineer, or routes an unresolved decision
to AL-Architect. A successful second return proceeds normally. A needed return
after the batch is exhausted persists `REWORK_REASSESSMENT`; exit 10 now means
inspect the saved state, not end the task. The supervisor obtains
`rework-recovery packet`, dispatches the actual approved Architect reassessment,
and submits the bound decision with `rework-recovery decide --file FILE`.

The run allows an initial two returns plus at most two automatic grants of two
returns each: six default returns total across review-correction boundaries.
A genuine review correction retains its separate six-correction cap and creates
no rework credit. A declined/no-path decision or the automatic cap creates a
precise stopped checkpoint. A later explicit user continuation may grant exactly
two credits for its bound latest checkpoint and current candidate; identical
replay does not grant again. Permission, scope, service, or model blockers remain
independent. Old pinned issuers and their stopped runs are never migrated by an
updated installation; they keep their original command surface.

## 6. Escalating a skipped stage

If the work turns out to need a stage this path skipped, run it — but say so.
`"${STATE[@]}" phase <PHASE> --reason "<why>"` on a skipped phase prints
`AL · <Phase> escalated — this path had skipped it (<reason>)` and records it. An
escalation needs a concrete new reason, not second thoughts about thoroughness.

## 7. The light route

For a task that is **small and fully specified**, new code included, on a direct AL run.
It is not today's SMALL, which needs an established local pattern. A Harness-driven run
(a Harness package, risk assessment, routing override or execution integration) keeps the
full route.

```
"${STATE[@]}" classify LIGHT --designer no --implementers al-engineer \
       --reason "<why it is small and fully specified>" [--owner]
```

`--owner` records that the owner explicitly asked for the light route; it wins over the
classification, and the size limits and escalation still apply. An explicit owner "full"
keeps full AL. `classify LIGHT` needs `spec-gate SPEC_READY` and is recorded during
planning, before any writer. Only `--owner` moves a run already classified STANDARD or
COMPLEX to the light route; the earlier classification and its reason are recorded
(`light.reclassified_from`). The run is recorded as SMALL with a `light` route record and
a light authority: the task package hash and its criteria.

`Spec gate → gates → one writer → Verify → one Architect light review → approved`

| Stage | Full SMALL | Light |
|---|---|---|
| Spec gate, classification, task package | yes | yes; the criteria are the authority |
| Planning packet → Architect → report → admission | yes | skipped (`planning` is refused) |
| Behaviour obligations and observations | yes | skipped |
| Gates discover/plan/base and candidate runs | yes | yes |
| Writer start/handoff/finish | yes | yes, one writer |
| Evidence: at least one broad check | yes | yes |
| Review | fresh + comparison | one AL-Architect light review |

A light run needs about eight commands: `start`, `spec-gate`, `classify LIGHT`,
`gates discover`/`plan`, `evidence plan`, `writer start`/`handoff`/`finish`, `verify` (it
runs the evidence and gates and starts the light review), `review-packet --stage light`,
`review-result --file REPORT` and `approved`. Each prints its next step.

**Limits.** At most one writer, no Designer, and a change measured at verification of at
most 8 changed files and 400 changed lines outside test files (diff hunks plus untracked
files; an unstaged move of a file with identical bytes counts as one file and no lines). Test
files (`tests/`, `test/`, `__tests__/`, `testdata/`, a top-level `spec/`, `specs/` or
`fixtures/`, `test_*`, `conftest.py`, `*_test.*`, `*.test.*`, `*.spec.*`) count toward the file
limit and a separate limit of 1200 test lines, not the 400-line limit, so a thorough test suite
does not push a small change off the route, with no new unit beyond
those the base tree has. A gitlink (submodule) change exceeds the limits: its line count
hides its size. The first package created in a repository with no
units yet is not new.

**Approval** needs a saved light review with no blocking findings and every itemised
requirement SATISFIED, a current light authority, a VALID passing broad check, current
gates with candidate runs, no active writer, and the change within the limits. Every
shared guard (ownership, evidence integrity, candidate stability) applies unchanged.

**Escalation.** The run reroutes to STANDARD, recorded with its trigger and reason, when:
- the light review blocks a second time (`review-result`);
- the change exceeds a size limit, or creates a new unit (`verify` or `review-start`);
- the owner asks: `"${STATE[@]}" escalate --reason TEXT`.

The run keeps its task package, writers, evidence and gate runs. It gains planning
admission (a planning Architect packet built from the current candidate; `planning packet`
prints the carried findings under `authoring.light_escalation`) and the full two-stage
review. The light review's open blocking findings become the full review's prior findings,
which the comparison must resolve. A second block lands in CORRECTION; other escalations
keep the phase, except that an escalation from REVIEW or FINAL_VERIFICATION without open blockers lands in VERIFICATION. An escalated run never
returns to the light route. The light review report and its validation are in
[review](review.md#light-review-light-route).

## Bounded recovery commands

Use `rework-recovery packet [--output FILE]` only for a persisted pending Architect reassessment. The packet contains the immutable request, candidate and history binding, current evidence, criteria, gates, readiness, and approved Architect attempt. The supervisor sends that packet to the actual approved Architect. Submit its closed decision JSON through `rework-recovery decide --file FILE`; only a valid allow consumes the pending return and adds an automatic two-credit grant. A decline records its reason and stopping checkpoint.

For a subsystem stop caused by decline or the automatic cap, the only budget continuation is `rework-recovery continue --file FILE`. The report must bind the latest checkpoint, current candidate and task/history identity, a concrete next action, and an intact `explicit-user-continuation-v1` artifact recorded through the public artifact command. Each distinct accepted request grants two once; exact replay returns the retained receipt. Generic resume cannot clear these stops. Pre-capability issuers refuse the new commands and remain immutable.


## Classify the remaining implementation work

Initial Harness complexity is provisional interview depth. Reassess after clarification and repository inspection, even when Harness already supplied a category. Classify the change being implemented, not the complexity of its surrounding subsystem. Keywords, importance, repository size and file count alone never justify COMPLEX.

Use the lightest justified route:
- SMALL: local behavior follows an inspected existing pattern, with clear acceptance and no new difficult design. Changing a retry limit or adding a guard to an existing state machine can be SMALL.
- STANDARD: ordinary feature work or understandable changes across components; a concrete plan is enough.
- COMPLEX: name a specific new difficult algorithm, coupled state invariant, concurrency/transaction protocol or security design, and explain how pseudocode materially reduces the remaining risk. A fully clarified new distributed transaction can still be COMPLEX.

Ask about unresolved material behavior and scope choices. Inspect code to settle routine implementation details and questions already answered by the repository. Do not invent a complete specification or assume away consequential uncertainty. Missing requirements call for clarification, not automatic escalation to COMPLEX. Do not repeat settled questions or add a Designer for reassurance. Escalate only when new evidence shows a concrete harder design problem.

Before the final classification, prepare the closed risk assessment described in `reference/routing-risk.md`, citing inspected files and current hashes. Pass `classify ... --assessment-file FILE` for standalone AL; a current Harness handoff carries the same record. Preserve explicit developer routing choices. The runtime validates supplied evidence and refuses a contradictory category. Legacy runs without this additive record remain readable.
