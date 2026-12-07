---
name: harness
description: Implement a request with independent verification (tests, mutants, a fresh review, corrections) at near-direct cost. Use when the developer asks for $harness <request>.
---

The developer's message after `$harness` is the request. The prompt hook may already have recorded it ("Harness recorded this request as task …").

1. **Gap check.** Decide whether anything would change *what gets built* if answered differently: behavior, scope, data, compatibility. Inspect code only to settle such a point.
   - Nothing open: go to step 2 now, without asking for approval.
   - Open points: ask them together, your recommendation first. Record the answers verbatim with `<plugin>/scripts/harness amend <task>`, passing them on stdin in a quoted heredoc.
2. **Run.** In the developer's repository (your working directory, never the plugin's folder), run `<plugin>/scripts/harness run <task> --host codex`, allowing up to 10 minutes. `<plugin>` is this skill's plugin root, two folders up from this file. If no task id was recorded, use `--spec-file -` and pass the request on stdin in a quoted heredoc. Do not write the code yourself. If it prints `still running`, run `<plugin>/scripts/harness wait <task>` the same way until it prints the result.
3. **Report.** Relay the result line verbatim, with at most two sentences of summary. The change is left uncommitted.
   - On NEEDS_ATTENTION or open findings, show them and ask how to proceed.
   - On a stop, relay its remedy.
