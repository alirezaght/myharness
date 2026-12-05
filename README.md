# myharness

myharness helps you take a change from a request to a reviewed implementation in Codex or Claude Code. **Harness** works with you on what to build and how to tell whether it works. **AL** takes that specification, assigns implementation to scoped agents, runs checks, and obtains independent code review. Harness shows the run in the same task workspace and can follow an authorized candidate through delivery and staging.

Use the plugin’s **work** skill for native implementation. In Claude Code invoke `/myharness:work`; in Codex select the plugin’s work skill. Choose **SMALL** for a known local change, **STANDARD** when several components or consumers need a plan, and **COMPLEX** for an algorithm or protocol with an invariant to verify. Use **LIGHT** when a service change needs pinned host checks and fresh independent review.

## Native route benchmark

### Installed v0.1.129 repeat

All four installed Codex routes met the 2× cost target and detected all three early lock releases on their first candidate. The fresh direct writer used **267,643 raw tokens**, putting the threshold at **535,286**. Each route earned first-pass approval, resumed its original writer for the same retry regression, and passed a second independent review.

| Route | Total tokens including correction and reviews | Ratio to direct writer | First-pass lock releases detected |
|---|---:|---:|---:|
| SMALL | 264,181 | 0.99× | 3 of 3 |
| LIGHT | 267,628 | 1.00× | 3 of 3 |
| STANDARD | 234,439 | 0.88× | 3 of 3 |
| COMPLEX | 261,054 | 0.98× | 3 of 3 |

LIGHT finished 15 tokens below the direct writer. Direct caught none of the early releases initially and two after correction, missing release before the last write. All five first and final candidates passed the 75 external checks and eight wire probes. Both v0.1.129 runs met both targets. [Installed repeat evidence](benchmarks/native_rollout/inventory-v129-installed-all-routes.json)

### All routes on v0.1.129

The fresh direct writer used **196,837 raw tokens**, setting the 2× threshold at **393,674**. All four routes stayed below it with all writer rounds and independent reviews included. The common follow-up required the original writer to add the reject/replenish/retry regression and a fresh reviewer to inspect the corrected candidate.

| Route | Through initial approval | Follow-up and review | Total tokens | Ratio to direct writer | First-pass lock releases detected |
|---|---:|---:|---:|---:|---:|
| SMALL | 186,653 | 86,807 | 273,460 | 1.39× | 3 of 3 |
| LIGHT | 126,695 | 82,402 | 209,097 | 1.06× | 3 of 3 |
| STANDARD | 155,174 | 84,246 | 239,420 | 1.22× | 3 of 3 |
| COMPLEX | 128,054 | 83,892 | 211,946 | 1.08× | 3 of 3 |

Each plugin suite detected release immediately after acquiring the lock, before both writes, and before the last write, on both first and corrected candidates. The host requires a failing pytest assertion from a test that passes on the clean control. Writers now carry worker assertions back to pytest, preserve distinct lock allocations in test doubles, and leave the pinned mutation probes to the host. A bounded source preview lets the writer group related edits. Returning writers can reuse short helper excerpts from their captured commit; the excerpts can omit decorators or truncate function bodies.

Every plugin candidate passed 75 external checks and eight wire probes. All corrected plugin suites detected eight wrong-key writes, wrong metadata and a request-local lock. Direct detected 0 of the three early releases on its first pass. Across the four plugin products, median 32-thread throughput was 11,489–11,657 transfers/s, versus 11,588 for direct. [Release benchmark and stage receipts](benchmarks/native_rollout/inventory-v129-all-routes.json)

The development runs below used the same protocol and a new direct baseline each time. Earlier iterations tested different candidate code.

| Iteration | Direct writer | SMALL | LIGHT | STANDARD | COMPLEX |
|---|---:|---:|---:|---:|---:|
| 1 | 191,520 | 2.19× | 3.00× | 2.46× | 2.73× |
| 2 | 170,439 | 2.25× | 3.00× | 2.23× | 2.34× |
| 3 | 362,622 | 0.67× | 0.73× | 0.57× | 0.74× |
| 4 | 196,837 | 1.39× | 1.06× | 1.22× | 1.08× |

The first iteration triggered a reviewer correction on every route because a singleton test double hid a request-local lock. The second still spent writer turns rereading helpers, and LIGHT needed a legacy-decoder correction. These paired runs measure variability as well as implementation changes. [Earlier trial evidence](benchmarks/native_rollout/inventory-v129-development-trials.json)

### Installed v0.1.128 repeat

Only LIGHT and STANDARD stayed under 2× the direct writer in both v0.1.128 inventory runs. The installed repeat used the same seed, model, contract and correction. The fresh direct writer used **201,338 tokens**, giving a **402,676-token** threshold. Totals include every correction and independent review.

| Route | Previous ratio | Installed repeat tokens | Repeat ratio | Verified first-pass lock releases |
|---|---:|---:|---:|---:|
| SMALL | 1.22× | 583,054 | 2.90× | 1 of 3 |
| LIGHT | 0.96× | 348,191 | 1.73× | 3 of 3 |
| STANDARD | 0.95× | 320,720 | 1.59× | 3 of 3 |
| COMPLEX | 0.95× | 492,731 | 2.45× | 3 of 3 |

SMALL initially proved only the release before the last write. For the other two mutations, pytest exited unsuccessfully without a qualifying assertion from a test that passed on the control. The host rejected that evidence. The extra writer round cost 180,722 tokens and produced assertions for all three variants. COMPLEX earned first-pass approval but spent 340,130 tokens on the initial writer alone. Direct detected none of the three variants on its first candidate. Every plugin route finished with fresh approval and detected all three after correction. All five first and final candidates passed 75 external checks and eight wire probes. [Installed repeat evidence](benchmarks/native_rollout/inventory-v128-installed-all-routes.json)

### All routes on v0.1.128

All four routes stayed under twice the fresh direct writer’s **304,833 raw tokens** on the inventory transfer task. Each earned first-pass approval, then the original writer added the same reject/replenish/retry regression and a fresh reviewer approved the correction. The table counts every writer and reviewer response, including cached input once.

| Route | Initial writer + review | Correction + review | Total tokens | Ratio to direct writer |
|---|---:|---:|---:|---:|
| SMALL | 229,002 | 141,379 | 370,381 | 1.22× |
| LIGHT | 206,956 | 86,726 | 293,682 | 0.96× |
| STANDARD | 203,875 | 84,649 | 288,524 | 0.95× |
| COMPLEX | 204,609 | 85,155 | 289,764 | 0.95× |

On v0.1.127 an extra correction round drove up cost, and STANDARD’s last reviewer lacked execution evidence for oversized quantity. The host now supplies named HTTP results for a 6,000-digit quantity, deeply nested JSON and an extreme decimal exponent. Each case checks the error response and the entire inventory after rejection. Long repeated digits and brackets are represented exactly and compactly in review packets. Writers see the host scenarios and use short pytest case IDs so that large inputs fit the review receipt.

All five first and final candidates passed 75 external checks and eight wire probes. The first and corrected test suites from every plugin route detected all three early lock releases. Corrected direct missed all three and the request-local lock substitution. All corrected suites caught the eight fixed-key substitutions and wrong metadata. Direct used 945,292 tokens with its independent reviews and correction, ending with a request for changes. At 32 threads, plugin products sustained 11,051–11,194 transfers/s against direct’s 11,347. The measured gain was stronger concurrency regression coverage. This is one overlapping run per route. [Stage costs, review outcomes, quality checks and throughput samples](benchmarks/native_rollout/inventory-v128-all-routes.json)

### All routes on v0.1.127

On a fresh run of the same inventory transfer task, the direct writer used **257,935 raw tokens**. Each route went through a reviewer-requested correction and re-review, then the common retry-regression follow-up with the same writer and another fresh reviewer. Raw input includes cached tokens once.

| Route | Total tokens | Ratio to direct writer | Final review |
|---|---:|---:|---|
| SMALL | 593,021 | 2.30× | Approved |
| LIGHT | 410,697 | 1.59× | Approved |
| STANDARD | 647,193 | 2.51× | Blocked |
| COMPLEX | 1,015,623 | 3.94× | Approved |

On their **first commits**, all four plugin suites caught the three early lock releases: after acquisition, before both writes, and before the last write. The direct suite caught none. All five implementations returned the expected statuses on all five oversized-ID wire cases, preserved stock and passed the 75 external checks. STANDARD’s last reviewer requested execution evidence for an oversized **quantity**, a separate input from the two lookup IDs. These figures are one run per route. [Stage costs, first-candidate checks, review findings and throughput](benchmarks/native_rollout/inventory-v127-all-routes.json)

### LIGHT lock scope and oversized IDs on v0.1.127

LIGHT used **287,827 raw tokens (1.27× the direct writer’s 226,285)** on the same inventory transfer task. This includes the initial writer (146,525), fresh review (29,670), same-writer retry-regression correction (84,521) and second fresh review (27,111). Both reviews approved their candidates. This is one measured release run.

The first candidate correctly handled 5,000-digit missing IDs in either role (404), equal oversized IDs (400), distinct oversized IDs (404), and invalid quantity before lookup (400). The host challenged the delivered tests by releasing the shared lock after acquisition, before both writes, or before just the last write. LIGHT caught all three on the first candidate and again after correction. The historical weak suite caught none. Corrected direct caught the early release but missed both write-specific variants. The opt-in `lock_scope` contract currently supports Python POST handlers with a named lock and mapping. [Benchmark stages, control runs and quality evidence](benchmarks/native_rollout/inventory-v127-light.json)

### All routes on v0.1.126

On v0.1.126 all four native routes completed the same inventory transfer task under 2× writer-only direct usage, including a same-writer correction and two fresh reviews. The direct writer used 191,077 raw input and output tokens. Each plugin delivery earned first-pass approval. To measure a second round, the benchmark then requested the same extra regression for rejection, replenishment and retry on each route.

| Route | Through first approval | Including correction and second review | Ratio to direct writer |
|---|---:|---:|---:|
| SMALL | 169,810 | 305,698 | 1.60× |
| LIGHT | 216,676 | 351,617 | 1.84× |
| STANDARD | 172,219 | 280,654 | 1.47× |
| COMPLEX | 193,107 | 325,424 | 1.70× |

All products passed 75 external checks. Every plugin suite caught eight fixed-key substitutions, a request-local lock substituted for the shared lock, and copied metadata from the wrong item. Direct after correction caught the key and metadata substitutions, but its suite passed with the request-local lock. Median throughput at 32 threads ranged from 10,971 to 11,084 transfers/s across all five products. One run per route does not establish typical cost or throughput. [Stage usage, checks and throughput samples](benchmarks/native_rollout/inventory-v126-all-routes.json) · [Earlier mixed-workload comparison](benchmarks/native_rollout/route-value-v124.md)

### LIGHT token-cost recheck

In the v0.1.126 comparison above, LIGHT used 70,963 more tokens than STANDARD. Its initial writer used 44,874 more and its correction used 26,232 more. Its two reviews together used 143 fewer. The writer trace includes a full pytest invocation before the host reran pytest, and the correction reread a successful edit.

Two fresh runs of installed LIGHT used **284,107 and 276,147 tokens** (1.47× and 1.43× the fresh 193,428-token direct writer). The first ended with a review block because its test could still pass if the transfer acquired the shared lock and moved its writes outside the critical section. The second earned approval. A trial handoff asked the writer to group edits and leave the declared pytest run to the host. Both trials earned approval, at **285,791 and 430,991 tokens** (1.48× and 2.23×). The second needed an additional correction and review for oversized IDs before the common follow-up. Every total includes the same rejection/replenishment/retry follow-up and fresh review. Both released and trial products passed the 75 external checks and caught all ten seeded regressions. The released handoff was retained. [Stage counts, exploratory trials, quality checks and throughput samples](benchmarks/native_rollout/inventory-light-cost-v126.json)

## Start in your coding session

Install the plugin for the host you use.

| Host | Install | Plan with Harness | Run AL directly on a clear spec |
|---|---|---|---|
| Codex | `codex plugin marketplace add alirezaght/myharness` then `codex plugin add myharness@myharness` | `$harness <request>` | `$al <spec>` |
| Claude Code | `claude plugin marketplace add alirezaght/myharness` then `claude plugin install myharness@myharness` | `/myharness:harness <request>` | `/myharness:al <spec>` |

For example, start Harness with “Add a CSV export to the orders page.” It can inspect the existing page and export code, then ask whether the export should include every order matching the filter or just the current page. Your answer becomes a requirement that both the writer and reviewer can check.

Claude Code uses the plugin’s bundled skills, agents and launcher. On Codex, trust the plugin’s SessionStart hook once. Native routes run through the plugin; plugin-only mode disables global installation and updates. AL requires Git and Python 3.11 or later. Harness requires Python 3.13 or later with supported SQLite, and the Codex installation also uses `uv`. [Plugin setup and updates](plugins/myharness/README.md) · [SQLite prerequisites](docs/harness-cli-reference.md#command-reference)

## How Harness works

```mermaid
flowchart TD
    Inspect["Investigate the request and repository"] --> Draft["Draft requirements, design and test plan"]
    Draft --> Review["Developer reviews in chat or dashboard"]
    Review -->|Request changes| Draft
    Review -->|Approve test plan| Gate{"Final review clear?"}
    Gate -->|Open decision| Draft
    Gate -->|Yes| Approve["Developer chooses Approve & Implement"]
    Approve --> Run["Seal the spec and hand off to AL"]
```

The attached conversation and dashboard share one task. You can answer a question in either place, inspect a versioned design diagram, or request a correction. Harness records which requirements came from you, which recommendations you accepted, and what remains open. Approved decisions and versioned specifications live in the target repository under `docs/decisions/` and `docs/specs/<task-id>/`. Local SQLite state holds the interview, checkpoints, approval records and execution events. [Shared planning sessions](docs/harness-session-integration.md) · [Dashboard workspace](docs/dashboard-workspace.md)

### Approve & Implement

The final design review checks completeness. **Approve & Implement** records your authorization against a specific specification version, content hash, repository revision and review state. The dashboard also checks for unresolved diagram comments. After approval it requests execution and reports the launch outcome separately. From the CLI, the two steps are explicit.

```sh
harness approve TASK
harness execution start TASK --host codex
```

Use the task ID from Harness and select `--host claude` for Claude Code. The Claude plugin wrapper defaults to continuing AL in the current conversation. Outside the wrapper, the CLI defaults to a detached native host. The flags `--in-session` and `--native` select the mode explicitly. For an in-session handoff, continue the exact AL run printed by Harness. `harness execution status TASK EXECUTION` shows it again. [Execution and recovery](docs/harness-al-maintenance.md)

## How AL chooses its agents

AL inspects the code and classifies the remaining implementation risk. A change to one export can follow an established pattern even in a large system. A new ordering guarantee across services can warrant a Designer because the Engineer needs a precise protocol before editing. [Routing rules](al/codex/skills/al/reference/routing.md)

| Route | Who does the work |
|---|---|
| **SMALL** | An Engineer or Builder follows an established local pattern, runs focused tests and hands the candidate to independent Architect review. |
| **STANDARD** | An Architect supplies a brief plan. An Engineer owns the implementation, tests and repairs. A Builder follows the Engineer when there is distinct support work. |
| **COMPLEX** | An Architect plans around a named hard algorithm, invariant or protocol. A Designer turns that part into pseudocode. The Engineer implements it, and a Builder handles finalization before verification and review. |
| **LIGHT** (direct AL only) | One writer handles a small, fully specified change. AL runs gates and a broad check, then requests one Architect review. Work beyond the route’s limits moves to STANDARD with its findings retained. Harness handoffs use the full routes above. |

The AL supervisor in the host conversation dispatches roles and collects their outputs. Each writer gets the original requirements, relevant plan or pseudocode, prior handoffs and explicit file ownership. A read-only Scout can answer a focused repository question and return source locations. The supervisor passes those findings to the role that needs them. [Role handoffs](al/codex/skills/al/reference/handoffs.md)

```mermaid
flowchart LR
    S["AL supervisor"]
    S <-->|Question / findings| Scout["Scout · optional investigation"]
    S <-->|Spec / plan| Architect["Architect · planning"]
    S <-->|Plan / pseudocode| Designer["Designer · COMPLEX"]
    S <-->|Owned scope / patch and tests| Engineer["Engineer · implementation"]
    S <-->|Support scope / changes and checks| Builder["Builder · support and finalization"]
```

On COMPLEX work, the Engineer and Builder can work concurrently when their outputs are independent, their interfaces are stable, and neither their edits nor their commands can collide. If the Engineer changes the export format and the Builder writes its consumer, the Builder waits for the format handoff. During implementation, a writer can raise a question. Harness routes consequential product decisions to the developer and returns the answer to the asking agent. Independent work can continue. [Parallelism rules](al/codex/skills/al/reference/parallelism.md) · [Execution events](docs/al-event-contract-v1.md)

### Verification and independent review

```mermaid
sequenceDiagram
    participant W as Writer
    participant S as AL supervisor and runtime
    participant R as Architect reviewer
    W->>S: Submit changes and check recipes
    S->>S: Run required checks and freeze candidate
    S->>R: Fresh packet with spec, diff and evidence
    R-->>S: Findings against acceptance criteria
    S->>R: Separate comparison packet with plan and history
    R-->>S: Findings and status of prior blockers
    alt Changes required
        S->>W: Return findings for repair
        W->>S: Submit correction for verification and review
    else Required evidence and review pass
        S->>S: Record AL approval
    end
```

On a full route the fresh reviewer assesses the actual change before seeing the plan or the writer’s account. A separate comparison invocation then checks the approved design and prior findings. AL records which checks ran, which results it reused on matching inputs, and which checks remain unverified. The runtime records approval when its required evidence and review conditions are satisfied. [Review contract](al/codex/skills/al/reference/review.md) · [Check discovery and evidence](al/codex/skills/al/reference/gates.md)

### LIGHT

For a fully specified service change, use the plugin’s LIGHT skill. One signed-in writer implements the task. The host verifies the candidate and a fresh independent reviewer assesses it. [LIGHT guide](plugins/myharness/skills/light/SKILL.md)

### Optional native-work workflow

The plugin also ships an opt-in `native-work` workflow for an active writer and an independent local verifier. The shipped rollout policy keeps the existing workflow as the default. [Native-work guide](plugins/myharness/codex-skills/native-work/SKILL.md) · [Rollout policy](plugins/myharness/native-rollout.json)

## Delivery and staging

With publication authorized, Harness can publish the reviewed commit as a GitHub pull request or GitLab merge request and monitor its pipeline. A known technical failure can send the candidate back through AL for repair, checks and review. Once Harness observes the staging deployment, you can separately approve a browser plan bound to that candidate and deployment. `harness report TASK EXECUTION` shows the stored outcomes and remaining gaps. [Delivery configuration](docs/demo-phase-4.md) · [Browser validation](docs/browser-validation.md)

## Try it from a checkout

```sh
uv sync --locked
uv run pytest -q tests/test_sqlite_capabilities.py
uv run python scripts/demo.py
```

The demo uses a temporary Git repository and local state to walk from request to approved specification. For a dashboard example, the diagram-review demo follows a developer who spots a wrong connection, requests a fix, and verifies the corrected diagram before approval. [Planning demo](docs/demo.md) · [Diagram-review demo](docs/demo-phase-2.md) · [AL handoff demo](docs/demo-phase-3.md)

| For more detail | Read |
|---|---|
| CLI commands, local state, optional knowledge indexing and resume | [Harness command reference](docs/harness-cli-reference.md) · [Semantic retrieval](docs/knowledge/semantic-retrieval.md) |
| Agent dispatch, pinned runs and verification | [AL workflow](al/codex/skills/al/reference/workflow.md) · [AL installation](al/INSTALL.md) |
| Contributing and running the affected tests | [Repository instructions](AGENTS.md) · [AL verification](al/README.md#verifying-a-change) |
| Original design and decisions | [V1 specification](docs/SPEC.md) · [Decision records](docs/decisions/) · [Roadmap](docs/ROADMAP.md) |
