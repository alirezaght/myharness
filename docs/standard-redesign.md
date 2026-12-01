# myharness execution redesign

**Status, 1 December 2026.** The first rollout targets STANDARD on Codex and Claude Code. The planning overlap and native inbox repairs have merged. The remaining STANDARD implementation is frozen on a candidate branch for comparison with direct Codex usage. The 2× speed target is still unproven. [Candidate cd57eb8](https://github.com/alirezaght/myharness/commit/cd57eb86f992a1447211e2411e62c10264e7c4bc) · [Performance objective #184](https://github.com/alirezaght/myharness/issues/184)

## What success means

For the same multi-component build **and** the same unseen maintenance change, finish in at most half the elapsed time of direct usage, consume fewer tokens including all subagents, and deliver equal or better quality. Count both cached input and uncached input plus output. Report failures, retries, incomplete approvals and unmet prerequisites alongside timings. Keep performance issues open while measured targets remain unmet. [Benchmark #223](https://github.com/alirezaght/myharness/issues/223)

## How STANDARD works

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
