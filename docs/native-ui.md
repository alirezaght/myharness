# Native Harness review

## Default: the conversation itself

`/harness` runs the whole front half in the conversation, with no dashboard server or browser (#294). Questions, `(decision)` recommendations, design entries, test scenarios and the review package are asked through the host's native question UI (Claude Code: AskUserQuestion; Codex: request_user_input), recommendation first. The interview asks only what is unclear; `harness interview walk <task>` opens the full catalogue only on the developer's request. Diagrams come from `harness diagram show <task>` as Mermaid, comments are recorded with `harness diagram comment`, and `harness approve` runs only on the developer's explicit choice, with the same diagram-version and comment guards the dashboard applies. Agents' questions during implementation are answered with `harness execution answer`.

The review component and the dashboard below are opt-in, for a developer who asks for them.

The plugin packages the official MCP Apps SDK component for reviewing an existing Harness task in a desktop host that supports the MCP Apps UI extension. It displays the interview, specification, design plan, diagrams, scoped comments and (when explicitly enabled) approval controls. The component talks to existing Harness services. The task is selected through the review tool; project and database selection come from trusted local startup configuration.

## Codex Desktop

The Codex plugin declares `codex-server.json` in `.codex-plugin/plugin.json`. On a new machine or after changing projects, set the trusted project before opening Codex Desktop:

```sh
/path/to/myharness/scripts/harness-native-ui-project /absolute/path/to/project
```

This writes a user-local selection under `${XDG_CONFIG_HOME:-~/.config}/myharness`. The desktop app can then start the server without inheriting `HARNESS_PROJECT`; its working directory and the model's tool arguments do not select a project. Restart the MCP server or open a new Codex session after changing the selection. The server uses the selected project's default Harness database.

Owner controls are disabled by default. To explicitly enable them for the selected project after confirming that the Codex surface enforces app-only tool visibility and private result metadata, run:

```sh
/path/to/myharness/scripts/harness-native-ui-project --enable-codex-owner-controls /absolute/path/to/project
```

Selecting another project without that option clears the opt-in. The launcher binds the opt-in to both the canonical project path and the Codex provider; Claude startup remains read-only even when this option is set. A model-facing tool cannot supply a project directory, database path, provider, or authority setting. If the component does not render in the installed desktop build, use the existing dashboard or CLI workflow.

## Claude Code

The Claude Code plugin points to its separate `claude-server.json`. It sets the Claude provider and does not enable owner controls. This server can expose the review component on a compatible MCP Apps surface, but stays read-only. Choose the project with the same trusted local selector above. Claude Code plugin discovery does not imply support for app-only owner controls.

## Claude Desktop Chat

Claude Desktop Chat uses a separate local MCP configuration; it is not configured by installing the Claude Code plugin. Add a server entry to `claude_desktop_config.json`, preserving existing entries and replacing paths with the installed plugin and project. This standalone configuration is read-only by default:

```json
{
  "mcpServers": {
    "harness-review": {
      "command": "/absolute/path/to/myharness/scripts/harness-native-ui",
      "args": ["--provider", "claude", "--in-session"],
      "env": {
        "HARNESS_PROJECT": "/absolute/path/to/project"
      }
    }
  }
}
```

The `HARNESS_PROJECT` value is trusted local server configuration, not a tool argument. Restart the desktop MCP server after editing. Do not add `--app-authority` unless that exact host surface has been qualified to enforce app-only tool visibility and private result metadata.

## CLI and dashboard

On a host without MCP Apps rendering, continue in the conversation with the Harness CLI; the dashboard in `harness/skills/harness/desktop.md` is for a developer who asks for it. The local server can also be started explicitly for protocol or development checks:

```sh
/path/to/myharness/scripts/harness-native-ui --provider codex --in-session
```

This command requires either `HARNESS_PROJECT` or a project selected with `harness-native-ui-project`. Do not copy component capability values into shell commands, task files or logs.
