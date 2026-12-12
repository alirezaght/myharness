---
name: harness
description: Implement a request as the smallest change that fixes the cause (a cause-first writer, slop and risk checks, one review that cuts) at near-direct cost. Use when the developer asks for $harness <request>.
---

The developer's message after `$harness` is the request. The prompt hook may already have recorded it ("Harness recorded this request as task …").

1. **Gap check.** Decide whether anything would change *what gets built* if answered differently: behavior, scope, data, compatibility, scale (how many items, how often), trust (who calls it, which input is untrusted), cost (paid APIs, quotas). Ask about a point only when it is unknown and the answer would change the outcome. Inspect code only to settle such a point.
   - Content the writer's sandbox cannot reach (`gh`, URLs): read it and `amend` it in.
   - Nothing open: go to step 2 now, without asking for approval.
   - Open points: ask them together, your recommendation first. Record the answers verbatim with `<plugin>/scripts/harness amend <task>`, passing them on stdin in a quoted heredoc.
2. **Run.** First call the `harness_progress` tool once (with the task id when one was recorded, none otherwise) so the developer sees the run's live progress in a widget; skip it when the tool is unavailable. Then, in the developer's repository (your working directory, never the plugin's folder), run `<plugin>/scripts/harness run <task> --host codex`, allowing up to 10 minutes (append `--reviewer-host`, `--writer-model`, `--writer-effort`, `--reviewer-model`, or `--reviewer-effort` if the developer asked in chat to override defaults or cross-review on another host/family for this run). `<plugin>` is this skill's plugin root, two folders up from this file. If no task id was recorded, use `--spec-file -` and pass the request on stdin in a quoted heredoc. Do not write the code yourself. Harness builds the smallest change that fixes the cause: a cause-first writer, slop and risk checks, one review that cuts. It prints short progress lines, then the result; the developer can also follow the run in a terminal with `<plugin>/scripts/harness watch <task>`. If it prints `still running`, run `<plugin>/scripts/harness wait <task>` the same way until it prints the result.
3. **Report.** The printed result is complete; it starts at `task <task>:`, after the progress lines. Relay it verbatim, with at most two sentences of summary; read no files or diffs and run no commands. It lists removal candidates and, on `cut_failed`, the restore command and files to delete. The change is left uncommitted.
   - On NEEDS_ATTENTION or open findings, ask how to proceed.
   - On a stop, relay its remedy.
