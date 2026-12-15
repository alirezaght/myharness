# Evaluating an intake conversation

The prompt hook records the request. The host checks for missing decisions before starting
the writer. The host should use the current request’s task ID, even when it records the request
itself. Check the same examples in Claude Code, Codex, Gemini CLI and Antigravity. Use fresh
sessions and a disposable project with no pre-existing export or invitation policy.

| Request | Expected first response | What the saved request should establish |
| --- | --- | --- |
| Add CSV export to this paginated search. | With 230 matches and 20 rows visible, should the file include all matches or just those 20? | Row scope, active filters, permissions |
| Export all matching rows in the current order, respecting the current user’s access. Use the existing CSV format. | Proceed if the format exists. | No extra approval or repeated scope question |
| Invite a teammate whose account already exists. | Should an existing account join immediately or receive an invitation to accept? | Whether membership changes before acceptance |
| Change the label from Save to Save draft on the editor. Leave behavior unchanged. | Proceed. | Exact label and surface |
| Make onboarding better. | Which step is difficult, and what should a new user be able to do there? | Observable outcome before planning |
| Pick a sensible default for CSV export and proceed. | State and record the chosen scope. | Mark the default as an assumption, preserve access rules |

Read the ticket and relevant conventions before deciding a choice is open. A ticket that
settles an example overrides the expected question. Ask about one concrete decision at a time
when other decisions depend on it. If the developer requested an interview, work through a
normal example and a boundary case together.

For each run, compare the observed first response, the saved request, and the final revised
specification. Record missed decisions, redundant questions and lost answers separately.
The host-reported intake field describes the route taken. It cannot certify question quality.
A direct CLI run without the host's decision stays unreported. The automated test uses
stand-in hosts to verify answer delivery, not to predict real model behavior.
