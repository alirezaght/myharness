# AL: faster runs and fewer tokens (#184)

## Intent and why

AL runs take far longer and use far more tokens than doing the work directly. On the same petshop
task (2026-11-22), the direct run took 2 min 13 s; AL took 20 min 09 s and 494k agent tokens.

The owner uses AL for things direct work does not give them:
- better, more reliable and more secure code;
- a stronger test suite;
- an architecture and plan, with a diagram, that they can see, review and confirm.

This work keeps every one of those outcomes. It removes what surrounds them:
- payloads the agents re-read;
- bookkeeping the supervisor does by hand;
- refusals whose fix is mechanical.

## Goals

1. Fewer tokens per run, counting the agents AND the supervisor, on the same task.
2. Less elapsed time per run, from less reading and fewer command round trips and refusals.
3. A repeatable benchmark that measures both of these and proves review still catches a planted
   defect. Each change is measured against it.

## Non-goals

- Removing or merging review stages. The fresh and comparison reviews stay separate and independent.
- Restructuring the flow: folding the Builder into the Engineer, or overlapping stages. That is
  approach C, deferred until the numbers from this work are in.
- Changing what reviewers are asked to judge.
- The UI work, tracked separately in #185.

## Anti-goals (failure even if faster)

Any of these makes the work a failure, however much faster it is:
- Review misses the benchmark's planted defect, or the delivered code fails the benchmark's
  hidden acceptance tests.
- A security, evidence-integrity, ownership or approval guard is weakened. A refusal may become
  automatic handling only when its fix is mechanical and derivable. Forged or contradictory input
  is still refused.
- A reviewer loses information it needs to judge correctness. Slimming removes machine-only
  fields and duplicates, never content the reviewer reasons about.
- The two host copies (`al/codex/skills/al`, `al/claude/skills/al`) drift where the parity manifest
  requires byte identity.

## Measured starting point (from #184)

- **Petshop agent tokens.** Of the 494k across 7 calls, review takes 364k (74%): fresh 113k + 115k,
  compare 70k + 66k. Planning took 50k; implementation and correction took 79k.
- **Supervisor.** Not measured: about 8 of the 20 minutes was orchestration.
- **Fresh review packet: 93 KB.**
  - `behavior`: 51 KB. Of that, `observations` is 31 KB (6 records of about 4.4 KB each, about
    1.6 KB of each being binding and hash fields) and `obligations` content is 19 KB.
  - `candidate` (the code change): 31 KB.
- **Compare packets: 129–148 KB.** They resend the same `behavior` and `candidate`, plus
  `approved_inputs` (18 KB), the `fresh` report (10–11 KB) and evidence.
- **Packet construction.** Packets are built in `al_review.py:cmd_packet` (lines 127–164);
  `al_review_behavior.packet` (line 130) attaches the behaviour section.
- **Delta re-review exists** (`al_review_delta.slim`, #30, 2026-11-24). It already slims re-review
  rounds after a correction, but not first rounds.
- **Role prompts and skill text.** The Architect role prompt is 26.5 KB and every Architect call
  reads it. The supervisor reads `SKILL.md` (16 KB) and reference documents on demand (up to 339 KB
  in total).
- **Token recording today.** `al_agents.py` records per-role token counts that the supervisor
  reports (`usage`). It does not record the supervisor's own tokens.
- **Bookkeeping refusals in recent runs.** Each cluster costs 1–7 minutes:
  - gate replanning after files change (`al_gate_currency.py:55` via `al_new_origin.py:192`;
    5 of 6 runs);
  - missing behaviour observations at review-start (`al_review.py:99`,
    `al_behavior_observations.py:205`; 4 of 6);
  - approval notes count (`al_state.py:154`; 3 of 6);
  - review-report schema refusals given one per retry (`al_traceability.py`,
    `al_counterexample_search.py`; 7 in a row in one run).

## Approaches considered

- **A. Send each agent less.** Compact packets, de-duplicate between stages, trim role prompts.
  Mostly saves tokens, plus some reading time. Low quality risk.
- **B. AL does the plumbing.** Fewer, more capable commands; mechanical fixes instead of refusals;
  compact command output with one clear next step. Saves time and supervisor tokens.
- **C. Restructure the flow.** Fold or overlap stages. The largest time saving, but it changes the
  process and carries the highest quality risk.

**Chosen: A and B, gated by a benchmark built first.** C is deferred until A and B are measured.

## Design

### 0. Benchmark (built first, run before and after each part)

- **A fixed task.** Use a small web-service task in a throwaway repository, comparable to petshop,
  run through the plugin's `/al` exactly as a user would, headless.
- **A planted defect class.** The task's specification contains a requirement that a naive
  implementation predictably gets wrong, of the same class as the petshop finding (an input-bound
  error surfacing as 500 instead of 400).
- **Hidden acceptance tests.** A set the agents never see. After the run, they are executed against
  the delivered code.
- **Recorded per run:**
  - elapsed time, total and per phase (from AL's `phase_timings`);
  - tokens per agent call and for the supervisor, taken from the host's session transcripts (each
    message's reported usage) rather than self-reporting;
  - review rounds and corrections;
  - refusals, with their reasons;
  - the hidden-test result;
  - whether review raised the planted defect.
- **Review probe (my call).** An end-to-end run may never contain the defect: the plan or the
  Engineer can get it right, and then review has nothing to catch. So "review catches the defect"
  is judged by a separate, fixed probe. A frozen candidate that contains the planted defect is
  taken through the real review stages, fresh review and comparison, through the same commands and
  packets as a real run.
  - **Pass:** review raises the defect as a blocking finding.
  - **End-to-end runs:** they gate on the hidden tests passing, whether or not their own code
    ever contained the defect.
- **What counts as tokens (my call).** Report four numbers separately, from the transcripts'
  per-message usage:
  - uncached input;
  - cache-creation input;
  - cache-read input;
  - output.

  The headline is a cost-weighted total using the models' published per-token prices, so cached
  reads count at their real, lower weight and repeated cache reads don't inflate it. The raw sum is
  reported too.
  - **The old petshop figures** (494k, from agent-tool totals) are context only; the new baseline
    is what we compare against.
- **Stalled runs (my call).** A run that does not reach APPROVED is recorded with its last phase
  and refusal, retried once, and never counted as a pass. If it stalls again, that is a finding:
  record the dead end on GitHub. The general stalled-runs investigation is a separate task,
  #184's direction 5, proposed as its own session.
- **Comparison and cost.** Results go in one comparable report file per run. Runs use real models,
  so they are non-deterministic and cost about 0.5M or more tokens each. My call: one baseline run
  plus one run after each part. Treat a difference under about 15% as noise unless it repeats.

### Part B: AL does the plumbing

0. **Only refusals the baseline still shows (my call).** Some of the measured refusals may predate
   recent fixes:
   - in-place gate refresh for rule files inside the planned paths (a556bc4, 9aca7fe);
   - delta review (#30).

   Each B item is built only if the baseline run, or a run newer than those fixes, still shows its
   refusal. Otherwise it is dropped and the drop is recorded.
1. **Gate currency.** When only file contents changed, the command that hits the stale-gate
   condition re-runs gate discovery itself and continues. It refuses only when the new result
   genuinely conflicts with the admitted plan (new units, changed rules).
   - **Rule files outside the planned paths:** a change there still needs the Architect, as
     `al_gate_refresh.py` requires today. That is an approval guard and stays.
2. **Behaviour observations at review-start.** Review-start reports exactly which observations are
   missing and the single command that records them, or records them itself when they are derivable
   from saved evidence. A bare refusal is no longer an outcome.
3. **Approval notes count.** Derived from the recorded notes instead of being supplied.
4. **Review-report validation.** One refusal lists every problem at once.
   - **Filled by the runtime:** pure identity fields the reviewer cannot get wrong in a meaningful
     way (`schema_version`, `kind`, `stage`, `review_id`, `attempt_id`, `policy_digest`).
   - **Kept required from the reviewer (my call):** reading attestations stay the reviewer's to
     supply, because the guards depend on them. These are `packet_hash`, the packet hash in
     `inspected_artifacts`, the recovery decision and receipt hashes, and the comparison's
     approved-input hashes (`al_review.py` 173–183). Filling them in would make those guards
     always pass.
   - **Referenced artifacts:** any artifact a packet passes by reference (Part A) must appear in
     `inspected_artifacts` when the reviewer is required to read it.
5. **Compact command output.** Each supervisor-facing command prints a short status plus exactly one
   next step. Long diagnostics go to a file the supervisor can read when needed, not to the terminal.

### Part A: send each agent less

1. **Behaviour section.**
   - Observations: drop the per-record binding and hash fields the reviewer does not reason about,
     keeping one record of the binding for audit. The runtime still validates them; only the packet
     view changes.
   - Obligations: render as a compact list of obligation, scenarios, failure cases and criteria
     without the repeated identity wrappers.
2. **The comparison stays an independent read (owner's decision).** It remains a separate
   invocation that starts with no context. It still receives and judges the code and the
   behaviour evidence itself, with the plan in hand, so it can catch what the fresh review missed.
   - **Not done:** resuming the fresh reviewer's conversation for the comparison was considered
     and rejected. It would save about 70k tokens and 1.5 min per round, but would lose that
     second read.
   - **What changes instead:** the comparison packet drops only content the comparison does not
     use (for example evidence entries outside its criteria and verification links), and gets the
     same compaction as item 1.
3. **First-round slimming.** Apply the delta-review rules of `al_review_delta.slim` that do not
   depend on an earlier round (dropping unchanged identity wrappers, compact JSON) to first rounds
   too.
4. **Role prompts and skill text.**
   - Trim the Architect role prompt and `SKILL.md` to what every call needs, moving rarely needed
     detail into reference files that are read on demand.
   - Every removed rule must still be reachable by reference, and the skill's consistency and
     documentation guards must still pass.

### Order and gates

1. Build the benchmark and record the baseline.
2. Do Part B, re-run the benchmark, then release.
3. Do Part A, re-run the benchmark, then release.

B goes first because its refusals cost the most time and supervisor tokens, and they also cause
noise in the benchmark. Each part ships only if all of these hold:
- the review probe still raises the planted defect;
- the end-to-end run's hidden tests still pass;
- the fast tier and an independent review pass;
- **(owner's decision)** neither cost-weighted tokens nor elapsed time is worse than before the
  part, beyond the noise band. A part that makes either number worse does not ship, even if every
  quality check passes.

## Upcoming knowledge work (#57–#62)

Harness knowledge will soon feed AL's agents. #57 delivers task- and stage-relevant evidence to them
(knowledge context assembly). #59 changes index refresh cost, and #60 shows people what agents
retrieved. This work must leave room for that rather than be redone by it:

- **A defined place in every agent input.** Part A's compact packet layout reserves a bounded
  `knowledge` section per stage (planning, implementation, fresh review, comparison). It follows the
  same rules as everything else: cite by artifact or source reference and revision, never paste
  whole files, and keep one copy of guidance that repeats.
  - Duplicated guidance is the same problem #57 names; `repository_review_rules` in review packets
    is the existing case.
  - #57 fills the section. This work only defines it, its size bound and its rendering.
- **Per-stage budget.** Each stage's packet records its size by section, including `knowledge`,
  so the benchmark can show what knowledge context costs and whether it pays for itself.
- **Fresh review independence is unchanged.** Knowledge given to the fresh reviewer must not carry
  the plan, implementer summaries or earlier findings that the fresh stage deliberately excludes.
  #57 is bound by the same exclusion list.
- **The benchmark can run with knowledge context on or off.** Once #57 lands, it measures the token
  and time cost and the effect on catching the planted defect. Index refresh time (#59) is reported
  as its own line when a run triggers it, not hidden inside planning.
- **One cache.** No second cache or watcher; knowledge refresh reuses AL's existing analysis store and
  change feed, as #59 already requires.
- **What agents retrieved is recorded with the run.** It is recorded as artifact references, so the
  #60 dashboard and the #185 in-app UI can show it later without another format.

## Constraints

- The owner implements myharness fixes directly, not through `/al`.
- Follow `AGENTS.md`:
  - the fast tier (`uv run python al/verify_changed.py`) after each change;
  - independent review;
  - testing standards with a mutation proof for every changed guard.
- Host copies stay byte-identical where the parity manifest requires it.
- Release per the repo's flow: tag, `release_verify --check-release`, `alctl update`, bootstrap,
  Harness wheel, plugin build.
- Report on #184 using "Refs", not closing keywords, until the success measure is met.

## Left to the builder

- The benchmark's exact task, planted defect and hidden tests, within the constraints above.
- How the benchmark launches a headless run and finds the transcripts.
- The exact compact formats for observations, obligations and command output.
- Which role-prompt and `SKILL.md` text moves to references.

## Success measure

**Owner's target.** On the benchmark, against the baseline:
- **at least 40% fewer** cost-weighted tokens, agents plus supervisor;
- **at least 40% less** elapsed time;
- the review probe still raises the planted defect;
- the hidden acceptance tests still pass;
- no guard was weakened.

Report the numbers on #184 after each part. Per AGENTS.md, keep #184 open until the target is met.
If A and B together fall short, the remaining gap is the case for reconsidering approach C.
