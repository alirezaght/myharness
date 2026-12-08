---
name: harness
description: Implement a request as the smallest change that fixes the cause (a cause-first writer, slop and risk checks, one review that cuts) at near-direct cost. Use when the developer asks for $harness <request>.
---

The developer's message after `$harness` is the request. The prompt hook may already have recorded it ("Harness recorded this request as task …").

1. **Gap check.** Decide whether anything would change *what gets built* if answered differently: behavior, scope, data, compatibility, scale (how many items, how often), trust (who calls it, which input is untrusted), cost (paid APIs, quotas). Ask about a point only when it is unknown and the answer would change the outcome. Inspect code only to settle such a point.
   - Nothing open: go to step 2 now, without asking for approval.
   - Open points: ask them together, your recommendation first. Record the answers verbatim with `<plugin>/scripts/harness amend <task>`, passing them on stdin in a quoted heredoc.
2. **Run.** In the developer's repository (your working directory, never the plugin's folder), run `<plugin>/scripts/harness run <task> --host codex --wait 150`, allowing up to 10 minutes. `<plugin>` is this skill's plugin root, two folders up from this file. If no task id was recorded, use `--spec-file -` and pass the request on stdin in a quoted heredoc. Do not write the code yourself. Harness builds the smallest change that fixes the cause: a cause-first writer, slop and risk checks, one review that cuts. It returns about every 150 s with the progress lines new since the last check; the developer can also follow the run in a terminal with `<plugin>/scripts/harness watch <task>`. While it prints `still running`, relay those new lines in one short message with no commentary, then run `<plugin>/scripts/harness wait <task> --wait 150` the same way. Output without `still running` is the end, result or stop: go to step 3.
3. **Report.** The printed result is complete; it starts at `task <task>:`, after the progress lines. Relay it verbatim, with at most two sentences of summary; read no files or diffs and run no commands. It lists removal candidates and, on `cut_failed`, the restore command and files to delete. The change is left uncommitted.
   - On NEEDS_ATTENTION or open findings, ask how to proceed.
   - On a stop, relay its remedy.
