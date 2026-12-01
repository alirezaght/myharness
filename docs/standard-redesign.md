# myharness redesign

**Proposed on 1 December 2026. Scope: the whole product, on Codex and Claude Code.** The owner approved the architecture and migration sequence. This document replaces the earlier STANDARD-only proposal. The frozen 0.1.91 experiment remains a control. Implementation of this replacement, rollout, and release are separate decisions.

**Recommendation.** Keep the developer in one native coding conversation. Make myharness responsible for three things the model benefits from receiving externally: a faithful record of decisions, reproducible feedback on the code it actually changed, and evidence for accepting or rejecting the result. Add a specialist only when someone can name the question or independently owned deliverable that justifies its cost.

**Success means** time to a *working, accepted change* comparable to direct usage, fewer total tokens, and equal or better code, tests, security, readability, maintainability and scalability. Measure the subsequent maintenance change too. Twice the speed remains a stretch goal. A fast refusal with an empty patch counts as a failed delivery.

## 1. Why replace the current architecture?

The frozen STANDARD build spent **22m 20s and 12,439,812 tokens** including cached input, or **388,740 uncached input plus output**, and produced an empty patch. The named planning Architect timed out after 15 minutes. Concurrently, a ten-directory writer plan expanded to 9,497 paths and 57 gates. Before the first edit, the runtime attempted 54 gates: 16 passed, 7 failed on unchanged code, and 31 reported setup-policy refusals. Parallelizing the two activities still made implementation depend on both. This observation establishes the cost on one fixture. It does not establish how many downstream checks were unnecessary or why the Architect failed to finish. [Frozen candidate](https://github.com/alirezaght/myharness/commit/cd57eb86f992a1447211e2411e62c10264e7c4bc) · [Gate evidence](https://github.com/alirezaght/myharness/issues/184#issuecomment-7309439056) · [Timeout evidence](https://github.com/alirezaght/myharness/issues/228#issuecomment-7309338804)

Remove compulsory model-based classification, pre-write Architect dispatch, pseudocode handoff, paired final reviews and repository-wide discovery from the **default** path. Preserve explicit approvals, mandatory repository checks, authenticated ownership, isolation, provenance and existing pinned runs. Where policy requires plan confirmation or pre-edit checks, enforce those at the protected action. During migration, existing route names select compatible behavior. New tasks use a shared engine with explicit policy and evidence requirements.

## 2. One native writer and an independent verifier

```mermaid
flowchart TD
    U["Developer request and existing decisions"] --> I["Resolve intent and authorization"]
    I -->|Consequential unknown| Q["Ask the owner with a concrete example"]
    Q --> I
    I -->|Authorized work| W["Current Codex or Claude session edits"]
    W --> D["Observe actual diff or explicit checkpoint"]
    D --> V["Independent verifier runs affected checks on a snapshot"]
    V -->|Actionable failure| W
    W -->|Named design or parallel task| S["Scoped specialist"]
    S --> W
    W --> F["Freeze candidate"]
    F --> E["Required evidence and risk-specific evaluation"]
    E -->|Defect| W
    E -->|Evidence and sign-offs complete| A["Accept candidate"]
```

The current session owns implementation, tests and repairs. It uses familiar editing and shell tools. The verifier derives scope, executes checks, stores results and delivers short failure messages. It can run as a local worker for active tasks and exit when idle. A lightweight coordinating process handles scheduling; no supervisor model turn is needed to poll for completion.

| Situation | Proposed behavior |
| --- | --- |
| Local, well-specified change | Start the native writer immediately within authorized scope. Run focused behavioral checks. |
| Multi-component change | Keep one writer by default. Verify stable components while work continues elsewhere. Use dependency impact to expand final checks. |
| Hard algorithm, protocol or product design | Consult a specialist on the named uncertainty. Give it a bounded brief and a concrete output. |
| Genuinely independent implementation | Add a second writer for disjoint ownership and independently verifiable outcomes. Account for coordination, merge cost and all its tokens. |
| Sensitive boundary or explicitly governed task | Enforce the applicable preconditions. Require an independent assessment or human sign-off when policy calls for it. A timeout leaves the obligation open. |
| Long-running or interrupted work | Resume from decisions, revision, last verified behavior, known failures and next action. Recheck prerequisites. Preserve prior attempts. |

The old LIGHT, STANDARD and COMPLEX paths remain controls until the replacement proves itself for each workload. The long-term design has one execution loop. Risk and evidence requirements explain why a particular task receives more scrutiny.

### Proposed role models

The main writer uses the developer’s selected session model. The following specialist defaults reflect the local Codex catalog on 1 December 2026. Preserve role permissions and explicit reasoning effort when upgrading.

| Optional role | Codex | Claude Code |
| --- | --- | --- |
| Architect / independent reviewer | `gpt-6.2-astra`, medium | `fable`, medium |
| Designer | `gpt-6.2-astra`, low | `fable`, low |
| Second Engineer | `gpt-6.2-sol`, medium | `opus`, medium |
| Builder | `gpt-6-luna`, medium | `sonnet`, medium |
| Scout | `gpt-6-luna`, low | `sonnet`, low |

For the existing Architect and Designer fallbacks use `gpt-6.2-sol` on Codex and `opus` on Claude, with high effort for Architect and medium for Designer. The local Codex catalog lists Luna at 6. The current native Codex launcher separately pins `gpt-6.1-sol`; source its model from the role policy in any retained launcher. Preserve historical evaluation pins. For each new paired benchmark, record requested and observed model IDs, provider, effort and fallback for every model call, and use the same main-writer model in both arms.

Claude aliases follow provider configuration. Anthropic currently documents Fable 5.2, Opus 5.5 and Sonnet 5.5 on its API. Gateway mappings and account overrides can differ. This is a proposed routing update; confirm actual model identity during host qualification. [Claude Code model configuration](https://code.claude.com/docs/en/model-config)

## 3. Keep the interview, challenge every question

The current interview already inspects the repository and can import answers from reviewed sources. Preserve that strength and the developer’s access to a full interview and dashboard. Replace a mandatory sequence of steps with a decision about whether another question would change the result. [Current interview entry point](../.claude/commands/harness.md)

```mermaid
flowchart LR
    R["Request"] --> C["Read relevant code and accepted decisions"]
    C --> T{"Would different answers change behavior, authority or acceptance?"}
    T -->|No| W["Proceed with reversible work"]
    T -->|Yes| K{"Is there a current authoritative answer?"}
    K -->|Yes| B["Bind the answer and source"]
    K -->|No or conflicting| H["Ask one discriminating question"]
    H --> B
    B --> W
    W -->|New material uncertainty| T
```

For a wrong-item update, “How should I structure the tests?” adds little. “When two items share a display name, should this action update the selected ID only?” changes observable behavior. If the specification already says selected ID, go straight to a two-record regression. For an authorization change, never infer permission from convenience or a stale note. Present the conflicting behavior to the owner.

Capture the answer, source, scope, revision and example once. Distinguish an owner decision from an implementation assumption. Reopen a decision when the request changes, sources conflict, or a proposed change crosses its scope. A full interview remains available for discovery-heavy product work. An explicitly requested approval still requires an affirmative decision. Measure interruption count, repeated questions, time to first useful work and rework caused by a missed question. Fewer questions alone is a poor success metric.

## 4. Verification and feedback that earn their cost

Build the initial test selection from the accepted behavior, actual diff, dependencies and applicable policy. Include both base and candidate graphs for deleted or moved interfaces. A change to a public response field reaches the producing code, client contract and actual consumers. A directory listed as possible work is weak evidence that all its services need a pre-edit baseline.

| When | Action |
| --- | --- |
| Before editing | Check workspace identity and authorization; load explicit preconditions. Run a baseline early only when policy requires it, the task needs a reproduction, or attribution will materially change the work. |
| During editing | Debounce edits into a stable snapshot. Prioritize a small check that distinguishes correct from incorrect behavior. Bound CPU and I/O; cancel superseded work safely. Send one useful result per distinct failure. |
| When a check fails | Report expected and observed behavior, affected revision, reproduction command and evidence location. Compare against the base on demand. Distinguish a product defect, an existing failure, stale evidence and unavailable infrastructure. |
| Before acceptance | Freeze the candidate. Verify required outcomes, changed contracts, authorization boundaries and outstanding risk. Expand coverage when impact cannot be established. Preserve repository-mandated CI. |
| After a miss | Record the escaped defect and the earliest check that could have caught it. Add a focused regression or improve selection. Retire checks only with evidence of equivalent coverage. |

Bind evidence to source closure, fixtures, test command, toolchain, policy and relevant environment. Deduplicate setup by these inputs and keep each gate’s obligation visible. Never convert an unavailable prerequisite into a pass. Raw logs remain available; the model receives the failing assertion and the minimum context needed to act. Existing ledger and gate-validation functions are candidates for reuse. [Evidence ledger](../al/codex/skills/al/scripts/al_ledger.py) · [Gate validation](../al/codex/skills/al/scripts/al_gates.py)

## 5. Knowledge is part of the design

Knowledge should help the interview avoid settled questions, help the writer find affected interfaces, and help maintainers discover why a constraint exists. Adopt the existing proposal’s local, per-repository SQLite projection with lexical and bounded relationship lookup first. Git-versioned decisions and protected approval or evidence receipts retain authority. Keep the projection rebuildable. [Knowledge proposal](knowledge-platform/architecture-proposal.md) · [Mission](knowledge-platform/mission.md)

```mermaid
flowchart LR
    G["Code, contracts and tests"] --> P["Incremental local projection"]
    H["Owner decisions and approved specs"] --> P
    E["Verified outcome references"] --> P
    P --> L["Bounded lookup by decision, symbol or changed interface"]
    L --> F{"Current source, access and revision?"}
    F -->|Yes| C["Return short excerpt, citation and reason for retrieval"]
    F -->|No| M["Report stale, conflicting or missing context"]
    C --> I["Interview or writer"]
    M --> I
```

- **Capture:** index reviewed source material, file/symbol identity, relationship, revision and source location. Explicitly exclude secrets, unapproved private transcripts and unrelated repositories. Deletion or access revocation must also invalidate derived content.
- **Retrieve:** cap returned context. Answer a narrow question such as which consumers read a changed field. Revalidate citations against the checkout. Surface conflicting decisions with their sources. An empty, stale or unavailable index leaves direct work usable.
- **Separate audiences:** the independent reviewer receives approved requirements, candidate evidence and authorized source material. Keep the writer’s rationale and previous verdict out of fresh evaluation.
- **Sequence:** ship the retrieval interface and index-off behavior first. Measure incremental indexing and lexical/graph retrieval before funding embeddings or generated summaries. Any later summary needs citations and invalidation. An explorer UI can follow demonstrated demand.
- **Evaluate:** give both direct and harness-assisted arms equal access in a separate Knowledge-on/off experiment. Count cold indexing cost, warm lookup latency, stored size, tokens injected and avoided, stale-answer rate, and time to a correct maintenance edit. [Knowledge comparison #222](https://github.com/alirezaght/myharness/issues/222)

Knowledge belongs in the architecture and roadmap. Its staged implementation has a separate go/no-go decision so the core execution path works with the index disabled.

## 6. Hooks and host integration

Today, both hosts have a session-start bridge. Claude Code also has a pre-tool Bash guard for Architect roles. Codex uses native role sandboxing. Keep platform differences behind small adapters and test the actual supported surfaces. [Codex hooks](../plugins/myharness/hooks/codex-hooks.json) · [Claude Code hooks](../plugins/myharness/hooks/hooks.json)

| Event | Proposed behavior | Failure behavior |
| --- | --- | --- |
| Start or resume | Check for an active task. Offer one compact, revision-bound checkpoint. Time the no-task path separately. | Defer optional update discovery or index refresh. Allow explicit status retrieval. |
| Change or checkpoint | Use a supported host event, filesystem observation or explicit CLI call to enqueue verification. Coalesce events by snapshot. | Recover missed events by scanning the actual diff at acceptance. Duplicate events are idempotent. |
| Check completion | Notify the active writer once of an actionable result. Attach the command and evidence reference. | Persist the result for resume if the host cannot deliver it. |
| Sensitive tool action | Enforce real permissions at the execution boundary. Keep applicable host guards. | Refuse an unauthorized protected action. Optional observer failure cannot grant authority. |
| Finish | Check the frozen candidate and required obligations via the protected acceptance operation. | An absent completion hook cannot create approval. |

Keep model calls, dependency installation, whole-repository scans and synchronous test execution off the per-edit hook. Measure hook-on versus hook-off latency and foreground resource contention. Prefer explicit commands when a provider lacks a reliable event.

## 7. Red-team the quality claims

| Claim | How it could fail | Required evidence |
| --- | --- | --- |
| Correct behavior and useful tests | The writer and its tests share the same misunderstanding. | Independent two-record wrong-item check, negative cases and a seeded mutation that the delivered tests must catch. |
| Security | A small change exposes another user’s record; a patch weakens its own checker. | Cross-user and guest behavior at real boundaries. Keep acceptance policy outside writer control. Treat edits to policy and security-critical tests as review triggers. |
| Sound selection and caching | Deleted dependencies, dynamic configuration or stale environment produce a green result. | Compare selected checks with the full suite in shadow mode. Exercise removed edges, mid-check edits, changed locks and corrupted receipts. |
| Readability and maintainability | The patch passes but duplicates logic or makes the next change harder. | Fresh-session maintenance task plus blinded review of naming, ownership, change locality and test clarity. Record unrelated churn and review disagreements. |
| Scalability | Background checks starve editing or miss end-user latency regressions. | Measure verifier queue time and foreground slowdown separately from product throughput and tail latency. Use representative concurrency and disclose sample size. |
| Efficient coordination | Hooks, indexing and delegated agents hide their cost. | Attribute elapsed time and cached/uncached tokens to every role. Account separately for setup, indexing and independent benchmark evaluation. |
| Safe recovery | A stale resume uses the wrong owner, revision or decision. | Interrupt during a check and after a question. Resume against changed and unchanged inputs. Verify ownership and evidence again. |

## 8. Implementation and migration after approval

Follow the [GitHub redesign tracker](https://github.com/alirezaght/myharness/issues/184) for progress. Implementation and evidence are linked from [milestone 1](https://github.com/alirezaght/myharness/issues/233), [milestone 2](https://github.com/alirezaght/myharness/issues/235), [milestone 3](https://github.com/alirezaght/myharness/issues/237), [milestone 4 — host events and review](https://github.com/alirezaght/myharness/issues/239), [milestone 5 — Knowledge pilot](https://github.com/alirezaght/myharness/issues/222), and [milestone 6 — rollout qualification](https://github.com/alirezaght/myharness/issues/240).

1. **Prove the smallest useful loop on both hosts.** Run the ordinary native writer against the wrong-item fixture. Permit the first authorized edit with zero optional model dispatches. Have the external verifier test two distinct IDs, deliver a failed assertion to the same writer, and verify the repair. Repeat for guest access to a restricted record.
2. **Add the adaptive interview and checkpoint.** Reuse current decisions and interview import. Test a fully specified request, a genuinely ambiguous request, changed authorization, and resume after an answer.
3. **Run change-based selection in shadow mode.** Keep the existing final suite as a reference. Measure missed defects, redundant gates, repeated setup work and latency. Exercise a multi-component contract and an unknown dependency before promoting selection.
4. **Wire host events and risk-specific review.** Add idempotent notifications, cancellation, bounded work and explicit CLI recovery. Test a specialist timeout and a missing hook. Keep evidence independent of the writer.
5. **Pilot Knowledge separately.** Start with cited decisions and symbol-to-consumer navigation. Run cold/warm, index-on/off comparisons. Promote only capabilities that improve outcomes after accounting for their cost.
6. **Roll out per workload and host.** One shared policy/verifier implementation, thin host adapters, and an explicit fallback to the current governed route. Preserve existing pins and histories. Remove obsolete prompts, duplicated orchestration and role stages after parity. Make release contingent on verified results and disclose outstanding limitations.

### What remains before release

The native writer, adaptive interview, shadow verifier, event worker, risk-review adapter, opt-in Knowledge packet and fallback controls are implemented on the [stacked review branches](https://github.com/alirezaght/myharness/pull/241). The remaining decisions depend on evidence.

| Area | Remaining work |
|---|---|
| Host parity | Complete the live Claude wrong-item and guest-access proof. Local Claude command and adapter tests cover their execution contracts. [#233](https://github.com/alirezaght/myharness/issues/233) |
| Check selection | Keep running the full reference. Resolve missed checks from incomplete dependency mappings and demonstrate coverage before allowing selected checks to replace it. [#237](https://github.com/alirezaght/myharness/issues/237) |
| Hooks and specialist review | Qualify a live specialist on a risk class and measure foreground contention with multiple active tasks. Timeout or missing credentials must keep the obligation open. [#239](https://github.com/alirezaght/myharness/issues/239) |
| Knowledge | Complete the original empty-start LIGHT/direct ablation. Keep retrieval opt-in until it improves outcomes including indexing and retrieval cost. [#222](https://github.com/alirezaght/myharness/issues/222) |
| Rollout | The [original multi-component STANDARD comparison](../benchmarks/native_rollout/STANDARD.md) saved tokens but missed the speed goal. Qualify representative authorization changes and long-running maintenance/recovery. Review elapsed time, all-role usage and quality per host and workload. [#223](https://github.com/alirezaght/myharness/issues/223) · [#240](https://github.com/alirezaght/myharness/issues/240) |
| Delivery | Integrate the reviewed stack into main, retain the governed fallback for unqualified routes, and run release verification. Retire duplicated stages only for routes with demonstrated parity. |

## 9. Benchmark and release decision

Compare **direct**, **direct plus the verifier**, and **the same system with conditional independent review**. Use identical frozen repository states, accepted behavior, permissions, model and effort, and dependency-cache conditions. Alternate arm order across repeated trials. Freeze both build outputs before disclosing the same unseen maintenance change. Keep hidden probes outside the writer’s checkout. Record incomplete runs as failures.

Publish per-workload results for a small correction, a cross-component change, a security-sensitive change and a long-running maintenance task. Show first edit, first useful failure, total time to accepted outcome, all-role tokens with cache breakdown, quality rubric results, escaped defects and maintenance effort. Include dispersion and failed runs. Suggested initial performance criterion for approval: paired median time within 5% of direct, lower median total tokens, and no deterioration in critical correctness or security. Publish tail latency and uncached usage separately. The threshold is a proposal; a single fixture cannot establish it.

If only the verifier improves results, ship that configuration. If specialist review improves a risk class, enable it for that class. If the harness adds cost without measurable benefit for a workload, use direct execution for that workload. The release outcome may legitimately differ between Codex and Claude.

## 10. Research behind the choices

Böckeler distinguishes guidance given before work from feedback on an actual result, and computational checks from judgments that need a model or human. This supports placing each check at the earliest point where its result can change a decision. [Harness engineering for coding agent users](https://martinfowler.com/articles/harness-engineering.html)

Anthropic’s long-running-agent work uses executable behaviors and handoff artifacts to bridge session boundaries. Its application-building experiment demonstrates independent evaluation against explicit criteria on demanding, long-running work. Those results motivate checkpoints and conditional evaluation here; their timing does not transfer to myharness. [Effective harnesses for long-running agents](https://www.anthropic.com/research/effective-harnesses-for-long-running-agents) · [Harness design for long-running applications](https://www.anthropic.com/research/harness-design-long-running-apps)

Anthropic also recommends familiar tools, deliberate boundaries and removing scaffolding as model capabilities improve. The proposed native-writer default and measured ablations are our application of those principles. [Three patterns for harnessing Claude’s intelligence](https://claude.com/resources/articles/harnessing-claudes-intelligence)

The owner approved implementation starting with milestone 1. Production default changes and release follow the promotion criteria.
