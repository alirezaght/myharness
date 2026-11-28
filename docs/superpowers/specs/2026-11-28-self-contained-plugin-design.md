# Self-contained myharness plugin: Harness → AL in the same session

Status: design, awaiting owner approval (2026-11-28). Owner decisions: approach 1 (plugin carries
everything); AL runs in the same session; in-session is the default everywhere.

## Intent and why

The myharness plugin is meant for other people, not only the owner's machine. A plugin user in a
cloud workspace finished Harness planning (approved spec on GitHub) and then could not implement it:

- `harness execution start` launches a **separate native `claude` CLI** to run AL. That child is not
  logged in inside a cloud workspace.
- AL's **role agents** (`al-architect`, `al-engineer`, …) are not available, because the plugin
  ships no part of AL. It is a thin bridge whose SessionStart worker installs Harness (`uv tool
  install`) and AL (`alctl install --global`) in the background; agents installed mid-session are
  not loaded until a later session, and a cloud workspace may not keep them.

Wherever the plugin is enabled, a user must be able to go from an approved Harness spec to an AL
implementation **in the same session**, with no second login and no manual install.

## Goals

1. Wherever the plugin is enabled in Claude Code (CLI, IDE, desktop Code tab, and cloud sessions
   where the plugin is added through the claude.ai account), the AL skill and every AL role agent
   are available in the **first** session, without any global install.
2. After Harness approval, implementation runs **in the current session**: Harness seals the spec
   and binds an AL run; the current agent runs AL itself. No second `claude` process.
3. `alctl` and `harness` work from the plugin's own copy: offline, without `uv`, without fetching
   GitHub at session start.
4. Existing global installs (`~/.claude/skills/al`, `~/.claude/agents/al-*`, `~/.local/bin/alctl`,
   the `harness` uv tool) keep working, with no duplicate or conflicting registrations.

## Non-goals

- Codex parity for role agents: documented Codex plugins cannot ship agents. Codex keeps the global
  `alctl` role install and the existing bridge behaviour.
- Removing the native-child execution mode. It stays available where it works (see decision D4).
- Any change to what AL requires before approval (planning proof, evidence, gates, review).

## Anti-goals (failure even if it "works")

- **Weakening an AL guard.** In particular the Architect's read-only Bash guard
  (`al_readonly_guard.py`, today a `PreToolUse` hook in the agent's frontmatter) must still apply.
- **Silently changing active runs.** Runs stay on their pinned runtime; a plugin update never
  rewrites a run's pin or forces a global update over a pinned target.
- **A second source of truth.** Plugin contents are generated from a release tag of this
  repository, never hand-edited copies that drift.
- **Shadowing a user's own install unpredictably.** Which AL a session uses must be deterministic
  and visible in `myharness` status.

## Constraints (verified facts)

From code.claude.com docs (plugins components, sub-agents, skills, loading, marketplace reference,
claude-code-on-the-web), checked 2026-11-28:

- Plugin agents are named `<plugin>:<name>`: `myharness:al-architect`. `model` and `effort`
  frontmatter are honoured. **`hooks`, `mcpServers` and `permissionMode` are ignored** for plugin
  agents. Plugin-level `hooks/hooks.json` still works.
- A user-level agent with the same bare name outranks a plugin agent; the scoped name avoids that.
- Plugin skills are namespaced (`/myharness:al`); a bare `/al` resolves to a user skill first.
- At install, Claude Code copies only the plugin directory into its cache; files above the plugin
  root and symlinks leaving it are unavailable. A marketplace plugin `source` may be the repo root
  (`"./"`).
- `${CLAUDE_PLUGIN_ROOT}` is substituted in skill, agent and hook content and exported to hook
  processes; it changes per plugin version. `${CLAUDE_PLUGIN_DATA}` is for durable state.
- Plugins installed locally at user scope are **not** available in cloud sessions; cloud sessions
  get plugins through the claude.ai account. Not documented: whether a cloud session loads a
  GitHub-hosted marketplace exactly like the CLI. Must be verified with a real cloud session.
- Codex plugins (OpenAI docs) ship skills, MCP, apps and hooks, not agents.

From this repository:

- Harness needs Python ≥ 3.13 and has **no third-party dependencies**; it can run as
  `python3 -m harness` with its source on `PYTHONPATH`.
- `alctl` needs Python ≥ 3.11 and Git ≥ 2.30; `al/alctl.py bootstrap --source-root <dir>` installs
  the launcher from a local source tree, offline.
- AL selects role agents by `subagent_type` from `al_models.POLICY` (bare names such as
  `al-architect`, `al-architect-fallback`).
- `harness.execution.start_execution(..., launch=False)` already seals and reserves an execution
  without spawning the native child.
- The native child today runs under Harness's contained tool policy (Harness MCP tools, network
  policy, registered child agents). **Running in the current session does not have that
  containment**: AL runs with the session's own tools and permissions, guarded by AL's launcher,
  run state and checks. This is the accepted trade-off of the owner's choice.

## Approaches considered

1. **The plugin carries everything (chosen).** Bundle AL's skill, role agents and the AL and
   Harness source. At session start, bootstrap `alctl` and expose `harness` from the plugin's own
   copy; role agents load with the plugin; add an in-session Harness handoff. Works anywhere the
   plugin is enabled, including the reported cloud case, and removes the second login. Costs: a
   larger plugin (≈ 18 MB of source today), and each plugin version must equal one AL release.
2. **Skill and agents only; runtime from GitHub at session start.** Smaller, but needs network and
   `uv` on every fresh machine; the cloud case can fail the same way.
3. **Keep the bridge; ask the user to restart after install.** Cheapest, but cloud workspaces often
   do not survive a restart with the install intact, so it does not fix the report.

The owner picked 1 (2026-11-28), and picked "same session" for where AL runs after approval.

## Design decisions

**D1. Plugin contents are built from a release tag.** The plugin directory contains, for one tag:
the Claude host AL skill (`skills/al/…`), the AL role agents (`agents/al-*.md`), the Harness skill
(`skills/harness/…`, the same instructions as `.claude/commands/harness.md`), the existing bridge
script, and the vendored AL payload and Harness package needed to bootstrap `alctl` and run
`harness`. The release step produces it from the tag; nothing in it is edited by hand. Plugin
`version` equals the AL release version.

**D2. Session start makes the runtime available from the plugin, offline.** The SessionStart hook
(today `bridge.py`) ensures, synchronously and within a few seconds:
- `alctl` at the plugin's release, bootstrapped from the vendored source when absent or older and
  not owned by another installer (the existing take-over rules apply unchanged);
- `harness` runnable (a small wrapper on the plugin's `bin/` path that runs `python3 -m harness`
  from the vendored package when no `harness` tool is installed).
No network and no `uv` on this path. The existing hourly background update of the *global* install
stays as it is for users who have one.

**D3. AL dispatches plugin-scoped role agents when it runs from the plugin.** When the AL skill in
use is the plugin's copy, AL's role mapping uses `myharness:al-architect` (and the other roles,
including fallbacks); otherwise the bare names as today. The choice is deterministic and shown in
AL's role readiness output and in `myharness` status.

**D4. Harness hands off in the current session.** After approval, Harness offers an in-session start
(`harness execution start <id> --in-session`): it seals and reserves the execution
(`launch=False`), initializes the AL run from the sealed task package through `alctl`, records the
execution as in-session, and prints the exact AL session/run to continue. The Harness skill then
tells the current agent to run `/myharness:al` on that exact run. The dashboard keeps reading the AL
run state from the repository.

**Default (owner's decision, 2026-11-28): in-session everywhere.** In a plugin session the
in-session handoff is the default on every host, including local machines where a native child
could start. The dashboard's Approve & Implement reserves the execution in-session and shows
"continue in your conversation"; the Harness skill makes the agent pick up the reserved run (for
example through `harness execution status`) and start `/myharness:al` on it. The native-child mode
remains available only by an explicit choice (`--native`).

**D5. The Architect's read-only guard survives.** Because plugin agents ignore frontmatter hooks,
the guard moves to the plugin's `hooks/hooks.json` as a `PreToolUse` Bash hook that applies the same
`al_readonly_guard.py` check **only to the Architect roles' tool calls**. If the hook input cannot
reliably identify the calling agent, the plugin must not ship the Architect roles as plugin agents
(fail closed) and must say so in status; it must never ship them without the guard.

**D6. Coexistence is explicit.** When both a global AL skill/agents and the plugin's exist, plugin
sessions use the plugin's (scoped) skill and roles; a bare `/al` keeps resolving to the user's own
skill. `myharness` status reports which AL and which roles a session will use.

**D7. Cloud is documented, then verified (release gate).** The owner did not run a cloud check
before the build, so the first real cloud-session check is the final gate before release. The README states that cloud sessions need the plugin
added through the claude.ai account, and the release check includes one real cloud-session smoke
test (plugin loads, roles listed, `alctl --version` and `harness --help` run).

## Builder-check resolutions (designer's calls, 2026-11-28)

- **C1 Private launcher.** Plugin sessions use a private `alctl` launcher bootstrapped from the
  plugin's vendored source under `${CLAUDE_PLUGIN_DATA}`, at the plugin's release. The plugin's AL
  skill calls that launcher, not `$HOME/.local/bin/alctl`. The user's global `alctl`, global `/al`
  and their runs are never touched. New runs from a plugin session are pinned from the plugin's
  runtime, so "plugin version = AL release" holds at runtime. (Replaces D2's shared-launcher
  wording.)
- **C2 Role names mapped at dispatch.** The AL supervisor maps each role's bare `subagent_type` from
  the pinned policy to the name the host actually advertises: `myharness:<role>` when present,
  otherwise the bare name; neither present → the existing Role-host handback. Runs pinned before
  this change keep working. (Refines D3.)
- **C3 In-session lifecycle.** An in-session execution's Harness status follows its AL run: Running
  while the AL run is active, terminal when AL approves or stops. Delivery (push/PR) uses the
  existing Harness delivery command, run by the agent. `harness resume` lists it and a later session
  in the same repository can continue the AL run. An in-session reservation cannot switch to the
  native-child mode (the existing host-binding rule stays). Heartbeat-based recovery of a native
  child does not apply.
- **C4 Python.** Python ≥ 3.13 found on the host → `harness` available. Otherwise `harness` is
  reported unavailable with the exact remedy and AL still works (it needs ≥ 3.11). If `uv` is
  present it may be used as a fallback to obtain 3.13; no other network on this path.
- **C5 No global install on a clean machine.** The plugin no longer installs Harness or AL globally
  where none exists. Existing global installs keep the hourly update and take-over behaviour.
- **C6 Codex unchanged** in this project (skills/hooks bridge and global role install as today).

## Left to the builder

- How the release step materializes the plugin from a tag (committed generated directory, a
  release branch, or a `"./"` source with a root-level plugin layout), within D1's "generated,
  never hand-edited" rule.
- The exact mechanism for D5 (which hook input fields identify the subagent) and its fail-closed
  path.
- How AL detects that it runs from the plugin copy (D3), e.g. its own path under
  `${CLAUDE_PLUGIN_ROOT}`.
- Wrapper and PATH details for `harness` and `alctl` (D2), and timing of the synchronous bootstrap.
- Tests: plugin build reproducibility from a tag, first-session availability of skill and roles,
  scoped role dispatch, guard enforcement for the Architect under the plugin, in-session handoff
  end to end on a fixture repository, and coexistence with a global install.
