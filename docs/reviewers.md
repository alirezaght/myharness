# Reviewer isolation

Harness selects the reviewer model for the writer’s host by default. For example,
`harness run <task> --host codex` uses Sol and Astra. Adding `--reviewer-host claude`
selects Claude’s reviewer instead. The model and effort flags for each role still take
precedence. Antigravity already encodes effort in the default model ID, so Harness passes
a separate effort flag only when requested.

| Host | Review controls |
| --- | --- |
| Claude Code | Empty tool list and settings sources, safe mode, disabled slash commands, strict empty MCP configuration and excluded user instruction paths. Managed policies may still apply. |
| Codex | Ephemeral read-only session outside the checkout, with a temporary `CODEX_HOME` that holds only a link to the CLI’s sign-in. Gets no user instructions or skills, ignores user configuration and rules, disables shell and code execution, web search, integrations, hooks, browser, image and agent features. |
| Gemini CLI | Temporary workspace and profile with an empty core tool list, disabled hooks, MCP, extensions and skills. The profile links the CLI’s existing OAuth login when available. |
| Antigravity | Temporary workspace with a dedicated agent that excludes default components and inherited customizations and MCP. Strict permissions, no interactive approvals, and explicit deny rules for files, commands, URLs and MCP. |

Antigravity can list built-in tools in its startup event even with an empty agent tool list.
Harness requires the selected agent and strict permission mode in the startup event before
accepting a verdict. Codex may also expose tool descriptions. Harness rejects reported
tool activity on all hosts. Transcript checks detect violations after the fact. They cannot
undo a tool action or prove a host enforced every setting.

On Codex CLI 0.172.0, `codex features list` can still show `unified_exec` as enabled.
Check `shell_tool` separately. The [shell registration code](https://github.com/openai/codex/blob/rust-v0.172.0/codex-rs/core/src/tools/spec_plan.rs#L1222-L1249)
returns before selecting the execution backend when `shell_tool` is disabled.

`--reviewer-executable` takes precedence over `--executable`, which applies to the reviewer
only when both roles use the same host. Harness checks executable availability before
writing. Startup, authentication or isolation failures leave the changes and test results
available for human review. Model retries on the same host retain the same restrictions.

For a compatibility check, use a temporary project and dummy integrations. Inspect startup
metadata, the selected model, tool activity and the final receipt. The repository tests
use stand-in CLIs. See the [Antigravity agent configuration](https://antigravity.google/docs/subagents/),
[permission settings](https://antigravity.google/docs/settings/) and
[Gemini CLI configuration](https://geminicli.com/docs/get-started/configuration/).
