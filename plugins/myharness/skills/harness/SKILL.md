---
name: harness
description: Implement a request as the smallest change that fixes the cause (a cause-first writer, slop and risk checks, one review that cuts) at near-direct cost. Use when the developer runs /harness <request>.
argument-hint: <request>
---

Harness recorded the request below as a task; the task id is in your context ("Harness recorded this request as task …").

Request: $ARGUMENTS

1. **Gap check.** Decide whether anything would change *what gets built* if answered differently: behavior, scope, data, compatibility, scale, trust, cost. Ask about a point only when unknown and the answer would change the outcome. Inspect code only to settle such a point; leave engineering details to the writer.
   - Content the writer's sandbox cannot reach (`gh`, URLs): read it and `amend` it in.
   - Nothing open: go to step 2 now without asking for approval.
   - Open points: ask them together using your host's native question tool (`AskUserQuestion` in Claude Code, `ask_question` in Antigravity with `(Recommended)` first), recommendation first. Record answers verbatim:
     `<harness> amend <task> <<'HARNESS_EOF'` … `HARNESS_EOF`
   - If the request is too vague or the developer asks for a full interview, clarify behavior, confirm a 3–5 line plan, and record it the same way.
2. **Run.** Use `"${CLAUDE_PLUGIN_ROOT}/scripts/harness"` in Claude Code, or `harness` (else `<plugin>/scripts/harness`) in Antigravity/Gemini. Run `<harness> run <task>` without `cd` (600000 ms timeout); pass `--host agy` in Antigravity or `--host gemini` in Gemini CLI, and append `--reviewer-host`, `--writer-model`, `--writer-effort`, `--reviewer-model`, or `--reviewer-effort` only if asked in chat for this run. In Antigravity, also emit the side pane pill `[Harness](sidecar://myharness/harness_progress/)` once. In Claude Code the plugin opens the Harness progress pane beside the chat by itself when `/harness` is sent, and keeps it live until the result: do not open a browser page. If the developer asks to see the progress and no pane is showing, call the `harness_progress` tool (`mcp__myharness__harness_progress`); never read the progress files or poll for it. Do not write the code yourself: Harness builds the smallest change that fixes the cause, prints progress lines, and updates the live card and logical diagram (`harness watch` / `harness diagram`). If it prints `still running`, run `<harness> wait <task>` until it prints the result.
3. **Report.** The printed result is complete; it starts at `task <task>:`. Relay it verbatim, with at most two sentences of summary; read no files or diffs and run no commands. The change is left uncommitted.
   - On NEEDS_ATTENTION or open findings, ask whether to accept or clarify (`amend`) and rerun.
   - On a stop, relay its remedy.

Without a task id in your context, record one first: run `<harness> record` from the repository root with the request on stdin in a quoted heredoc; it prints the task id.
