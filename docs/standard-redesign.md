# myharness execution redesign

**Decision proposal, 1 December 2026.** Make the current Codex or Claude Code conversation the implementation session. Move myharness into a separate verification process that observes changes and gives that session evidence. Retire the compulsory role pipeline from the default execution path. Preserve the existing governed route for runs that explicitly require it.

The first STANDARD candidate spent 22m 20s and 12.44M tokens before returning an empty patch. Its planning Architect timed out. Its baseline also attempted 54 gates before the first edit. The direct and maintenance arms of that experiment are still being measured. The candidate is a historical control. [Frozen candidate](https://github.com/alirezaght/myharness/commit/cd57eb86f992a1447211e2411e62c10264e7c4bc) · [Trial evidence](https://github.com/alirezaght/myharness/issues/228#issuecomment-7309338804)

## Replacement architecture

```mermaid
flowchart LR
    O["Owner request and existing decisions"] --> W["Current Codex or Claude session edits"]
    W --> D["Actual diff or component checkpoint"]
    D --> V["Independent verifier runs affected checks on a snapshot"]
    V -->|Actionable failure with reproducer| W
    W -->|Unresolved product choice| O
    W --> F["Freeze candidate"]
    F --> E["Verify required outcomes and outstanding risks"]
    E -->|Material defect| W
    E -->|Evidence and required sign-offs complete| A["Accept candidate"]
```

**What leaves the default path.** No model calls for task classification or supervisor polling. No compulsory plan-writing agent, pseudocode handoff, second writer, or pair of Architect reviews. No repository-wide baseline for a list of directories the writer might touch. LIGHT, STANDARD and COMPLEX can remain compatibility settings during migration. The same execution engine can handle all three. Existing explicit owner or repository approval requirements still apply to the actions they protect.

**What runs before the first edit.** Resolve the authorized workspace, accepted request, immutable base revision and explicit approval boundaries. The native session can inspect and edit within those boundaries immediately. A material product ambiguity produces one owner question; any independent authorized work continues. On the frozen fixture, the writer could exercise the guest listing behavior while the verifier prepares its environment.

**What runs alongside edits.** A change to a public response field selects the producer, consuming interfaces, and an executable example of the expected result. The verifier runs these on a snapshot in a prepared environment. Compare a failing check with the base when attribution is needed. Cache valid outcomes against their declared inputs, tools, policy and environment. Coalesce identical setup failures, preserve every affected obligation and invalidate evidence when its inputs change. Send the writer one actionable result with expected behavior, observed behavior, revision and reproduction command.

**What blocks acceptance.** Required behavior, authorization boundaries and repository-mandated checks must be proven on the frozen candidate. An uncertain dependency reach expands verification. Missing required evidence remains visible and blocks approval. Model review has a defined question and a fresh context when the change involves subjective design, an untested invariant, or a material security or architecture risk. A reviewer timeout is an outstanding obligation wherever review is required. Specialists can work on a named uncertainty or an independently verifiable component. The human retains decisions about product intent, permissions and release.

**What persists.** Store the accepted decisions, base and candidate references, last verified behavior, first failing observation and next action. Resume from that bounded checkpoint. Preserve raw evidence outside the model conversation. Future Knowledge can suggest relevant files and previous decisions with source and revision. Stale retrieval carries no authority. Hooks can wake the verifier or surface one pending action on resume. Ordinary edits do not require a hook-triggered model turn.

## Migration and falsification

1. Build the first vertical slice on both hosts: the native writer makes a real edit before any optional model dispatch; an external verifier catches one wrong-item or disclosure regression and returns it to that same session. Use the existing protected evidence mechanisms where they fit.
2. Run the verifier in observation mode beside the existing final suite. Record which checks it selects, misses, or repeats. Exercise shared contracts, unknown dependencies, dirty worktrees, stale results and failed setup before relying on selection for admission.
3. Compare direct alone, direct plus the verifier, and the same setup with conditional independent review. Hold the model, task, starting revision and unseen maintenance change fixed. Measure first edit, first useful failure, time to accepted outcome, all-role tokens and escaped defects. Record warm and cold environment costs. Failed builds count as failures.
4. Enable the new default only after functional parity. Track the 2× stretch target separately from the direct-speed promotion rule below. If the writer already spends most of its time producing correct code, a verifier alone cannot halve that time. Identify the avoided rework or actual overlap that pays for it.

**Why these choices.** Böckeler distinguishes computational feedback from judgments that need a model or human. Anthropic’s long-running-agent work shows how executable behaviors and handoff artifacts bridge sessions. Its application-building experiment demonstrates the value of independent evaluation when the criteria are concrete. Its later guidance asks which scaffolding can be removed as models improve. The native-writer architecture is our inference for myharness; none of these articles establishes a speedup for this repository. [Böckeler](https://martinfowler.com/articles/harness-engineering.html) · [Long-running agents](https://www.anthropic.com/research/effective-harnesses-for-long-running-agents) · [Long-running applications](https://www.anthropic.com/research/harness-design-long-running-apps) · [Harnessing Claude’s intelligence](https://claude.com/resources/articles/harnessing-claudes-intelligence)

## Red-team findings and release decision

The primary objective is direct-like time to an accepted change, fewer tokens, and equal or better engineering outcomes. Treat twice the speed as a stretch target. A fast refusal and an empty patch never qualify as a speed win.

| Failure to design against | Required response and how to falsify it |
| --- | --- |
| The writer and its tests share the same misunderstanding. | Preserve acceptance examples independently of the patch. Challenge the delivered tests with a wrong-record update and a visibility regression. Score whether the tests and verifier detect each defect. |
| A small diff changes a widely used interface. | Compute impact from both base and candidate, including removed edges, schema/configuration changes and consumers. Unmodeled dynamic dependencies or missing reach widen the required checks. Compare selections with the full suite in shadow mode. |
| A PR edits a test, checker, or policy to make itself pass. | Keep enforcement and mandatory acceptance policy outside writer control. Treat edits to the policy, security boundary or grading tests as risk triggers. Verify snapshots and evidence provenance before acceptance. |
| Faster checks produce stale or misleading green results. | Bind results to command, source closure, fixtures, environment and toolchain. Discard mismatched results. Preserve infrastructure failures separately. Test a mid-check edit and a changed lockfile. |
| Background verification competes with the editor or fans out in a monorepo. | Budget CPU and I/O, coalesce work by identical input digest, cancel superseded jobs safely, and prioritize the checks that can change the next decision. Measure foreground build slowdown and queue time. |
| Generated code is correct today but painful to extend. | Give a fresh session a sealed maintenance change. Measure time, tokens, unrelated files touched and defects. Have a blinded reviewer inspect ownership, naming, design consistency and test clarity using the same rubric for both arms. |
| The harness becomes another duplicated product to maintain. | Put selection, policy and evidence logic in one shared implementation. Keep Codex and Claude adapters small. Retire duplicated orchestration after parity, with a reversible migration for pinned runs. |
| Hidden model calls make cheap-looking runs expensive. | Attribute native, delegated, evaluator and supervisory use separately. Report end-to-end raw tokens, uncached input plus output, and offline indexing/setup cost. Benchmark-only judges are common evaluation overhead for both arms. |

**First increment.** Pick the previously missed wrong-item update. Start from the accepted behavior, run the ordinary provider writer, let the independent verifier exercise two distinct records, and deliver a failing assertion to that same writer. Acceptance requires that only the requested record changes and that removing the identifying predicate makes the delivered tests fail. Repeat with a guest reading a restricted record to check the security boundary. This increment needs no planner, role dispatch, Knowledge index or model-generated report.

**Promotion rule.** Compare direct and candidate across repeated paired changes in each supported workload class. Publish results per class and distinguish cold and warm runs. Predeclare a small timing tolerance before collecting data, and show uncertainty. Require lower token use, no escaped critical authorization or data-integrity regression, and engineering-quality outcomes at least as good as direct. Leave a class on direct execution if the harness adds cost without measurable benefit.

## Historical candidate and benchmark protocol

The following sections document the frozen 0.1.91 experiment.

## What success means

For the same multi-component build **and** the same unseen maintenance change, finish in at most half the elapsed time of direct usage, consume fewer tokens including all subagents, and deliver equal or better quality. Count both cached input and uncached input plus output. Report failures, retries, incomplete approvals and unmet prerequisites alongside timings. Keep performance issues open while measured targets remain unmet. [Benchmark #223](https://github.com/alirezaght/myharness/issues/223)

## How the frozen STANDARD candidate works

```mermaid
flowchart TD
    I["Interview and accepted specification"] --> P["Architect drafts plan"]
    I --> B["Runner checks the pinned base"]
    P --> J["Confirm plan and required base evidence"]
    B --> J
    J --> W["Engineer implements and owns repairs"]
    W --> C["Runner checks eligible components"]
    C -->|Actionable failure| W
    W -->|New product decision| O["Owner answers once"]
    O --> W
    W --> V["Verify the settled candidate"]
    V --> R["Fresh Architect review"]
    R --> X["Separate comparison review"]
    X -->|Bounded correction| W
    X -->|Requirements and evidence satisfied| A["Protected approval"]
```

| Decision | Behavior |
| --- | --- |
| Interview and authority | Carry forward the accepted specification, scope and recorded answers. Return unresolved product decisions to the owner. Required confirmation remains ahead of edits. |
| Planning | Run the read-only Architect while baseline verification proceeds. Join both results at plan confirmation. |
| Implementation | Default to one Engineer across code, tests and bounded corrections. Engage a Builder when its work and verification can proceed independently. Invoke a Designer for a named hard design problem under the applicable route. |
| Component feedback | Run eligible preplanned, focused checks whose inputs are disjoint from the current writer’s scope. The ledger checks scope, prerequisites and input freshness. Return failures to the owning Engineer with evidence ID, command and fingerprint. An unchanged repeated failure goes to supervision. |
| Resume | Reuse the issued writer identity where authenticated. A fresh host can refresh the writer checkpoint and rerun a previously verified base smoke. Recheck ownership after the smoke. Missing prerequisites and ambiguous native receipts remain visible. |
| Review | Give the fresh reviewer the specification and candidate evidence. Keep implementation reasoning out of its context. A separate comparison reviewer checks against the admitted plan. The protected runtime records approval. |

## Delivery and rollout

| Work | Status |
| --- | --- |
| Native Claude delivery and STANDARD planning overlap | Merged in [#211](https://github.com/alirezaght/myharness/pull/211) and [#231](https://github.com/alirezaght/myharness/pull/231). |
| Component verification, restart checkpoints and persistent writer | Implemented on the frozen candidate for both hosts. The final affected suite had 929 passes, zero failures and two Linux-only skips on macOS. Both skipped cases passed on Linux. Plugin adapter tests had 41 passes. [#228](https://github.com/alirezaght/myharness/issues/228) · [#229](https://github.com/alirezaght/myharness/issues/229) · [#230](https://github.com/alirezaght/myharness/issues/230) |
| End-to-end comparison | Codex benchmark in progress. Both builds freeze before either maintenance prompt is issued. Independent evaluation covers delivered tests, hidden behavior and access-control checks, maintenance regression detection, and a local concurrent-read probe. Report code and test quality, security coverage, scalability limits and maintenance effort separately. [#223](https://github.com/alirezaght/myharness/issues/223) |
| Release and other routes | Review the comparative result and outstanding functional failures before release. LIGHT retains its dedicated native driver. COMPLEX retains specialist design, independent work where feasible and finalization. Each route needs its own comparison before making a performance claim. |

## Hooks and Knowledge

Both hosts already have session-start hooks. Claude Code also has a Bash guard for read-only Architect roles. A proposed follow-up would surface the next pending action on resume, then measure hook latency and model turns saved. The verification runner is the natural source for a single actionable check-completion notification. These experiments are outside the frozen comparison.

Knowledge remains optional and deferred. Future retrieval should supply cited, revision-bound context to the writer while preserving interview authority and fresh-review independence. Measure its cold and warm cost for both direct and harness-assisted work. [Knowledge comparison #222](https://github.com/alirezaght/myharness/issues/222)
