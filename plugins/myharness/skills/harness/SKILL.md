---
name: harness
description: Implement a request as the smallest change that fixes the cause (a cause-first writer, slop and risk checks, one review that cuts) at near-direct cost. Use when the developer runs /harness <request>.
argument-hint: <request>
---

Harness recorded the request below as a task; the task id is in your context ("Harness recorded this request as task …").

Request: $ARGUMENTS

1. **Gap check.** Decide whether anything would change *what gets built* if answered differently: behavior, scope, data, compatibility, scale (how many items, how often), trust (who calls it, which input is untrusted), cost (paid APIs, quotas). Ask about a point only when it is unknown and the answer would change the outcome. Inspect code only to settle such a point. Leave engineering details (names, file placement, test layout) to the writer.
   - Nothing open: go to step 2 now. Do not ask for approval; the request is the approval.
   - Open points: ask them together with AskUserQuestion, your recommendation first. Record the answers verbatim before running:
     `"${CLAUDE_PLUGIN_ROOT}/scripts/harness" amend <task> <<'HARNESS_EOF'` … `HARNESS_EOF`
   - If the developer asks for a full interview, or the request is too vague to build, interview until the behavior is clear. Confirm a 3–5 line plan and record it the same way.
2. **Run.** Run `"${CLAUDE_PLUGIN_ROOT}/scripts/harness" run <task>` exactly as written, without `cd`, with a 600000 ms timeout (append `--host`, `--reviewer-host`, `--writer-model`, `--writer-effort`, `--reviewer-model`, or `--reviewer-effort` only if the developer asked in chat to override defaults or cross-review on another host/family for this run). The task already knows its repository. Do not write the code yourself. Harness builds the smallest change that fixes the cause: a cause-first writer, slop and risk checks, one review that cuts. While it runs it prints short progress lines (stage, the writer's current step, test results), then the result; the developer can follow the run in a terminal with `harness watch <task>`. If it prints `still running`, run `"${CLAUDE_PLUGIN_ROOT}/scripts/harness" wait <task>` the same way until it prints the result.
3. **Report.** The printed result is complete; it starts at `task <task>:`, after the progress lines. Relay it verbatim, with at most two sentences of summary; read no files or diffs and run no commands. It lists removal candidates and, on `cut_failed`, the restore command and files to delete. The change is left uncommitted in the checkout.
   - On NEEDS_ATTENTION or open findings, ask whether to accept, or to clarify (`amend`) and run again.
   - On a stop, relay its remedy.

If no task id is in your context, run `harness run --spec-file -` from the developer's repository (your working directory, never the plugin's folder), passing the request on stdin in a quoted heredoc.
