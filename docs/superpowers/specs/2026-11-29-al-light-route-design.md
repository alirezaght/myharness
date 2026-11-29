# AL light route for small tasks (#184)

## Intent and why

On a small, fully specified task, full AL costs about 14× what direct work costs, for the same
measured quality. The #184 benchmark on the inventory service task, all three runs passing 44/44
hidden tests:

| Mode | Time | Cost |
|---|---|---|
| Direct | 101 s | $0.63 |
| AL v0.1.84 | 1,104 s | $8.88 |

Most of AL's cost on such tasks is machinery that exists for larger, riskier work:
- a separate planning Architect;
- behaviour obligations and observations;
- two review stages;
- about 21 supervisor commands.

The owner still wants the guarantees AL is used for: tested code, gates run, and an independent
review that can block, recorded in AL's state.

The light route gives small tasks those guarantees at a fraction of the cost. It sits between
direct work and full AL. The target is about $2–3 and 5–7 minutes on the benchmark task, with
about 8 AL commands instead of 21.

## Goals

1. A light route for small tasks, enforced by AL's runtime, not advisory. It has:
   - an Engineer that implements with tests;
   - AL-run tests and repository gates;
   - one independent Architect review against the task's criteria that can block;
   - an approval recorded in the run state.
2. Automatic escalation to full AL when the task turns out not to be small.
3. Measured on the #184 benchmark against direct work and full AL. The review probe must still
   raise the planted defect.

## Non-goals

- Changing full AL (STANDARD and COMPLEX routes are untouched).
- Changing any role's model. Each role's model is deliberate.
- A plan the owner confirms before work on small tasks. The owner agreed small tasks skip it.

## Anti-goals (failure even if cheaper)

- The single review stops catching what full AL's review catches on small tasks. The probe must
  still raise the planted defect.
- A light run approves without passing evidence, without its gates, or without the review.
- Large or risky work quietly takes the light route and never escalates.
- Light runs weaken any guard shared with full AL: ownership, evidence integrity or approval.

## Approaches considered

- **A. Light route inside AL's runtime** (chosen). It has its own runtime-enforced route with the
  review and approval rules below.
- **B. Light skill outside the runtime.** The main agent implements directly and dispatches one
  Architect review. It is the cheapest to build, but the review is advisory and there is no run
  state or approval record. Rejected: it gives up the guarantees AL is used for.
- **C. Trim the existing SMALL route.** Let the supervisor author the planning report and keep
  both review stages. It is the smallest change, but saves only about 20–30%.

## Design

### Who takes the light route (owner's decision)

- **Its own eligibility rule.** Light eligibility is not today's SMALL. Today's SMALL requires an
  established local pattern, which rules out small new code such as the benchmark task. A task
  takes the light route when it is **small and fully specified**, new code included.
- **Surface.** `classify` gains a `LIGHT` route (or a light flag; the builder picks the surface).
- **The owner's word wins.** An explicit "light" overrides the classification, and an explicit
  "full" keeps full AL.
- **Limits still apply.** Forced light runs remain subject to the size limits and escalation below.
- **Harness runs stay on full AL for now (my call).** The light route is for direct `/al` runs.
  Harness's mapping of trivial/simple to SMALL keeps the full route. That leaves Harness's package
  builder, execution projection and dashboard unchanged in this project.
- **Size limits.** Light admits at most:
  - one writer;
  - no Designer;
  - a bounded change, measured at verification: at most 8 changed files and at most 400 changed
    lines outside test files (my call, tuned on the benchmark). Test files count toward the file
    limit but not the line limit (owner's decision, 2026-11-29): on the #184 benchmark, a 164-line
    service with a 372-line test suite escalated to full AL. Test lines have their own backstop of
    1,200 lines, and nested `spec/`/`fixtures/` directories count as code (review finding);
  - no new service or unit beyond those the start-time inventory reports. The first package created
    in a repository with no units yet does not count as new.

### What the light route keeps and skips

| Stage | Full SMALL today | Light |
|---|---|---|
| Spec gate, classification | yes | yes |
| Task package with acceptance criteria | yes (from `start`) | yes; the criteria are the authority |
| Planning packet → Architect → report → admission | yes | **skipped** |
| Behaviour obligations / observations | yes | **skipped** |
| Gates discover / plan / base and candidate runs | yes | **yes** (deterministic, no tokens) |
| Writer start / handoff / finish | yes | yes (one writer) |
| Evidence: at least one broad check | yes | yes |
| Review | fresh + comparison (two Architect calls) | **one Architect review** |
| Approval | yes | yes, on light rules |

### Verification authority without a planning Architect (owner's decision)

The task package's criteria are often only IDs: a spec without `AC-nn` markers collapses into a
single `AC-01`. So the light review **itemises the specification's requirements itself**:

- **The report lists each requirement** with its exact spec text, status, location and evidence.
- **AL validates the list.** It must be non-empty, every item must have a status and evidence, the
  quoted text must appear in the task package, and an empty or single catch-all list is refused.
  Every item must be SATISFIED, or linked to a blocking finding, before approval.
- **Itemised package criteria take precedence.** When the task package carries itemised criteria
  with text, the review must cover those instead (or as well).
- **No change elsewhere.** This keeps `start`, the package schema and Harness unchanged.

The light authority record binds the task package hash and, once the review is saved, the
itemised requirement list. It is what review validation and approval check:

- Light runs carry a light authority record: the criteria and the task package hash.
- They do not carry a behaviour-obligations authority. Every place that reads the verification
  authority (review initialisation, packets, report validation, acceptance criteria, approval)
  gets a light branch keyed on the run's route.
- Full-route code paths are unchanged.

### The single light review

- **Who:** one Architect invocation (`al-architect`, its usual model and fallback).
- **The packet:**
  - the task package and criteria;
  - the full selected diff;
  - repository constraints and review rules;
  - the evidence and gate results;
  - the knowledge slot (below).
- **The report** (a light report kind) gives:
  - each criterion's status, with location and evidence;
  - findings with severity;
  - a counterexample search over the criteria;
  - a derived status.
- **Validation:** the same strictness as today's fresh report, against the light authority.
- **Blocking findings** lead to one `correction`: a writer fixes, then `verify`, then a new light
  review. That later review may use the existing delta review.

### Approval on the light route

`approved` requires all of the following:
- a saved light review with no blocking findings;
- a VALID passing broad check;
- current gates with candidate runs;
- no active writer;
- the change within the size limits.

All other shared guards (ownership, evidence integrity, candidate stability) apply unchanged.

### Escalation to full AL (my calls: target route, forced runs, open findings)

The light run reroutes to the full SMALL/STANDARD route when any of these happens:
- the light review blocks a second time;
- the change exceeds the size limits;
- a new unit or service appears;
- the owner asks.

How escalation works:
- **The full route it takes is STANDARD.** Escalation means the task was not small.
- **Forced light runs escalate too.**
- **Open findings carry over.** The light review's open blocking findings become the full review's
  prior findings, which the full comparison must resolve. They are also given to the planning
  Architect as input.
- **What carries over:** the run keeps its task package, writers, evidence and gate runs.
- **What it gains:** planning admission (a planning Architect packet built from the current
  candidate) and the full two-stage review.
- **Reroute support:** classification changes after PLANNING are refused today, so escalation
  needs a supported reroute edge that reopens admission. The existing reroute behaviour reopens
  admission (`al_new_origin.py:218-231`).
- **Recording:** escalation is recorded with its reason and is never silent.

### Supervisor experience

- **Bundled steps.** `verify` and `next` cover the light route end to end.
- **Command count.** A light run needs about 8 commands: `start`, `spec-gate`, `classify`,
  `gates discover`/`plan`, `evidence plan`, `writer start`/`handoff`/`finish`, `verify` (which
  runs gates and evidence and starts the light review), `review-packet`, `review-result`, and
  `approved`. The builder bundles where safe.
- **Confirmations.** Every command confirms with the next step (as #188 did for review).

### Knowledge context (#57)

- **The slot.** The light packet reserves the same bounded, cite-by-reference `knowledge` slot as
  the #184 design. The Engineer handoff and the light review are where task-relevant knowledge
  context pays off most: one implementer and one reviewer, given the relevant code and rules up
  front instead of exploring.
- **Ownership.** #57 fills the slot; this work only defines it and its size bound.

## Constraints

- Implement directly in myharness (not via `/al`).
- Follow `AGENTS.md`:
  - fast tier after each change;
  - independent review;
  - testing standards with a mutation proof for every changed guard.
- Host copies stay byte-identical where the parity manifest requires.
- Release via the usual flow:
  - tag, `release_verify --check-release`, `alctl update`;
  - bootstrap, Harness wheel;
  - plugin build and update.
- Refresh the isolation closure and reseal control sources on every change.

## Left to the builder

- The exact CLI surface (`LIGHT` vs `SMALL --light`, flag names).
- The light report schema.
- Where the light authority record lives.
- How the escalation edge is implemented.
- How much `verify` and `next` bundle.

## Success measure (on the #184 benchmark)

| Benchmark | Requirement |
|---|---|
| e2e | Light route takes ≥60% less time and cost than full AL v0.1.85 on median of 3 runs. Hidden tests 44/44. |
| Probe | The light review raises the planted defect as blocking (whole-MR review of a small change on the light route). |
| Escalation | A task forced past the size limits escalates to full AL and completes. |
