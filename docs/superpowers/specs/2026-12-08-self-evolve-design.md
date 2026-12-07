# Self-evolving Harness: design (parked)

Date: 2026-12-08. Status: **designed, not scheduled.** Revisit after the cause-first, lean Harness plan
(`docs/superpowers/plans/2026-12-07-cause-first-lean-harness.md`) has landed and its benchmark has run.
Branch at writing: `claude/refactor-2x`.

## Intent

The owner wants Harness to get better from its own runs, not only by hand (2026-12-07). Today a person
notices a repeated failure and turns it into a rule. Harness can do that work: notice the repeat,
propose the rule, prove it, and ask the owner to accept it.

The reading behind this design:
- Self-Harness (arXiv 2606.09498): cluster failures, propose minimal edits, keep only edits that
  regress on neither split.
- "Beyond Prompts" (Airbnb, arXiv 2609.05736): fixes routed into deterministic middleware beat
  prompt-only edits by about 2×, and edits that were not constrained to a minimal form did worse than
  no change in the worst case.
- Böckeler, "Harness engineering" (martinfowler.com): the steering loop. When a failure repeats,
  improve a guide or a sensor, preferably a cheap computational one.
- IBM on recursive self-improvement: the main risk is reward hacking, where an agent that edits its
  own tools or environment amplifies a misspecified goal. Humans review each step in practice today.

## Goals

- Recurring reviewer findings that have an exact form become model-free checks. Each one lowers cost
  (one less thing the reviewer must catch) and is deterministic.
- Code checks whose alarms keep being dismissed move back to reviewer questions (demotion). This is
  what was done by hand on 2026-12-08 with the "None check no caller needs" rule.
- Every change is small, tested and reversible, and accepted by the owner.

## Non-goals

- Changing models, model weights, or which model plays which role (memory: role models are deliberate).
- Running inside a developer's `/harness` run. Evolving is offline and on demand.
- Autonomous promotion. Nothing goes live without the owner's approval.

## Anti-goals (failure even if it works)

- Edits that improve the benchmark by touching what measures it (graders, tasks, stops).
- Rules tuned to one repository or one task (memory: Harness must stay generic).
- A growing brief or checklist. Prompt text is the last resort, because each line is paid on every run.
- Breaking the 2× budget.

## Prerequisites (from the cause-first plan)

- Memory records every reviewer finding with its kind (`cause`, `remove`, `reuse`, `requirement`,
  `risk`), its status, and the code facts around it (Task 6).
- Code checks keep only exact patterns. Judgment calls are reviewer questions (spec §2, 2026-12-08).
- Benchmark tasks with hidden acceptance, cause and risk tests, and a slop score against a reference
  fix (Tasks 7–10). One run per arm (owner decision, 2026-12-07).
- Captured rounds under `refs/myharness/<task>/round-N`, so past diffs can be replayed.

## What may change, and what never does

| Editable surface | Examples |
|---|---|
| Exact-pattern rules in `harness/core/slop.py` and `harness/core/risk.py` (add, tighten, demote) | a new broad-catch form; a new injection sink |
| Reviewer checklist lines (`harness/core/review.py`) | a judgment question for a recurring pattern with no exact form |
| Writer brief lines (`harness/core/executor.py`) | last resort, only when neither of the above fits |

**Fixed:**
- graders, benchmark tasks and reference patches;
- the stops catalogue and safety stops;
- the agent environment and least-privilege posture;
- the coordination detector's ownership question (#257);
- model choices;
- the self-evolve code itself.

An edit to any fixed file is refused before validation.

## The loop (`harness evolve`, run on demand)

1. **Mine.**
   - Group memory findings across tasks into clusters by kind and a normalized signature: the code
     facts at the cited lines (call names, keys, constructs) plus the finding's words.
   - A cluster is a candidate when it recurs in at least N tasks across at least 2 repositories or
     benchmark tasks.
   - Also mine dismissals: code-check candidates the reviewer did not raise as findings.
2. **Propose.**
   - The writer model, under a proposal brief, writes one minimal edit per candidate cluster.
   - The edit targets the cheapest surface that can express it: an exact rule, else a checklist line,
     else a brief line.
   - Each proposal carries an audit record: the target cluster, the surface, the expected effect, the
     regression risk, and the examples it was drawn from.
3. **Validate**, cheapest first. A proposal stops at the first failure.
   1. **Unit:** the new rule has a positive and a near-miss test drawn from the cluster's real
      examples. The existing suite passes.
   2. **Replay:**
      - Run the new rule over stored captured diffs.
      - It must fire on the cluster's diffs.
      - It must stay under a false-alarm threshold X on diffs the reviewer approved clean.
      - This replay is a cheap held-out check that needs no model calls.
   3. **Benchmark:** one run per arm on every task. No task gets worse, and every run stays under 2×.
   4. **Demotion:** a proposal that removes a rule needs evidence that the reviewer dismissed at least
      Y% of its candidates over at least N runs. It must show no benchmark regression once the rule is
      gone and the question is in the checklist.
4. **Approve.**
   - Each surviving proposal becomes a branch and a pull request with its audit record and validation
     evidence.
   - The owner merges or closes it. Never auto-merge.
   - A merged edit can be reverted like any commit.
5. **Record.**
   - Every proposal is logged in the store, with its outcome: rejected and why, or merged.
   - Later mining sees past attempts, so it does not re-propose a rejected edit.

## Measuring it

- **Per check:** how often it fires, how often the reviewer agrees, its false-alarm rate on replay, and
  the reviewer tokens it saves.
- **Per evolve session:** proposals made, proposals surviving each validation stage, merged edits, and
  the session's own token and time cost.
- **Over time:** benchmark results before and after each merged edit.

Results are reported, never used to block: unverified checks never block (memory).

## Risks

- **Reward hacking:**
  - Fixed graders and tasks, refused edits to fixed files, and owner approval of every edit.
  - Mining prefers exact rules, which are inspectable.
- **Overfitting to the benchmark:**
  - The replay stage uses real captured diffs from real work.
  - Clusters must span at least 2 repositories or tasks.
  - Rules must be general (no repository-specific cases).
- **Noise from one run per arm:**
  - The benchmark stage can catch a clear regression but not a small gain.
  - Owner approval and replay evidence carry the weight.
- **Prompt growth:**
  - The cheapest surface is tried first.
  - Every checklist or brief line needs the owner's approval like any other edit.

## Open questions for when this is resumed

- The thresholds N, X and Y, set from the first real memory data.
- Capturing what the developer does with a result (keeps, edits or reverts it):
  - a `harness outcome` command, or a comparison on the next run;
  - this is the strongest real-world signal.
- Whether a larger task pool is needed for a held-out benchmark set, once real clusters exist.
- Whether the Codex host runs evolve too, or only Claude.
