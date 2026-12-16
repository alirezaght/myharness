# Reviewer isolation

| Adapter | Supported controls and limits | Review |
| --- | --- | --- |
| Claude Code | Empty tools and setting sources, safe mode, disabled slash commands, strict empty MCP configuration and excluded user instruction paths. Managed settings and managed plugin hooks may still load in safe mode. | Enabled with the listed controls. Confirm managed policy before relying on packet-only review in a managed installation. |
| Codex | Read-only workspace, ignored user config and disabled integrations. Built-in tool exposure remains unverified. | Unavailable |
| Gemini CLI | The approval allowlist controls auto-approval. Tool removal and inherited integration isolation remain unverified. | Unavailable |
| Antigravity (agy) | Deny rules cover commands, reads, writes and MCP. A switch disabling every integration remains unverified. | Unavailable |

`harness run` checks the effective reviewer adapter and executable before starting the writer.
The reviewer uses the writer host by default. `--reviewer-executable` takes precedence over
`--executable`, which applies to the reviewer only when both roles use the same host. If the
check fails, Harness prints a notice to stderr, continues writing and checking, and reports
the preserved change as `NEEDS_ATTENTION` with unavailable review. Select
`--reviewer-host claude` with a usable executable to request cross-host review.

Each review invocation reapplies the isolation controls and credential filtering, including
on model fallback and retry. The CLI preflight checks executable availability. Sign-in,
flag support and managed policy are outside that check. Claude transcripts that report
available tools, MCP servers or tool activity invalidate the review. Harness discards the
verdict and keeps the change and test results.

Fake CLI fixtures check arguments, filtered dummy credentials, captured diff and request
delivery on stdin, transcript rejection, and absence of a reviewer process for denied paths.
Local help checks confirmed the Claude Code 2.1.332 flags. Codex 0.172.0 and agy 1.5.31 help provided no
verified disable-all switch. The Gemini CLI check used its reference because the CLI was
unavailable locally. Managed policy was outside the local capability check.
[Claude Code reference](https://code.claude.com/docs/en/debug-your-config) · [Gemini CLI reference](https://geminicli.com/docs/cli/cli-reference/)

To check effective capabilities, use a disposable profile with dummy instructions, settings,
hooks, plugins and an MCP fixture. Verify that initialization exposes zero tools and that
the dummy integrations never load on first invocation, fallback and retry. Record the host
version and the active policy. An older Claude CLI that rejects a required flag fails its
review with the original flags intact.
