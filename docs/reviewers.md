# Reviewer isolation

| Adapter | Supported controls and limits | Review |
| --- | --- | --- |
| Claude Code | Empty tools, empty setting sources, safe mode, disabled slash commands, strict empty MCP configuration | Enabled |
| Codex | Read-only workspace and feature switches still allow built-in actions | Unavailable |
| Gemini CLI | The approval allowlist does not remove tools or inherited integrations | Unavailable |
| Antigravity (agy) | Denies command, read, write and MCP actions but has no verified switch disabling every integration | Unavailable |

Every reviewer invocation checks the adapter before starting a process, including retries,
model fallback and cross-host review. Unsupported modes leave the writer's changes and test
results intact. Select --reviewer-host claude explicitly for a supported cross-host reviewer.
No task is sent to another provider automatically.

The fake hosts check arguments, packet delivery and the absence of a process on denied paths.
Before enabling an adapter, check the installed CLI help for its packet-only controls and
test in a disposable profile with dummy instructions, hooks, plugins and an MCP fixture.
Verify the initialization event exposes no tools and the dummy integrations never load.
Record the CLI version and results. A model's own description of its tools is insufficient.
An older Claude CLI rejecting a required flag must fail the review without removing that flag.
