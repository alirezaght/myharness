# myharness plugin (Claude and Codex)

Use the plugin’s **work** skill for native implementation. SMALL goes directly to the active writer. The host prepares STANDARD and COMPLEX tasks from the accepted specification and current repository. Select LIGHT for host-run pytest and fresh independent review. Explicit protected workflows remain available through AL.


In Claude Code the plugin is self-contained. It carries the AL skill, the AL role agents, the Harness skill
and the AL and Harness source, so a plugin session can go from an approved Harness spec to an AL
implementation in the same session, with no global install and no second login. In Codex, whose plugins
cannot ship agents, it keeps installing Harness and AL globally as before.

## Install

Claude Code (CLI, IDE extensions, desktop app Code tab):

```sh
claude plugin marketplace add alirezaght/myharness
claude plugin install myharness@myharness
```

Cloud sessions (Claude Code on the web) load plugins from your claude.ai account, not from a plugin installed
locally at user scope: add the `alirezaght/myharness` marketplace and the `myharness` plugin through the
claude.ai account. The plugin has no `bin/` directory (claude.ai refuses plugins that ship one); its commands
are reached through `${CLAUDE_PLUGIN_ROOT}/scripts/`.

Codex (desktop app and CLI):

```sh
codex plugin marketplace add alirezaght/myharness
codex plugin add myharness@myharness
```

In Codex, review and trust the plugin's SessionStart hook once (`/hooks` in the CLI, or Settings → Hooks in the
app). Codex binds that trust to the hook's content, and the hook file changes only when the plugin itself changes.

Prerequisites (Claude): `git` and Python 3.11 or later for AL; Python 3.13 or later for Harness. If no
Python 3.13 is found, the session says so with the remedy, and AL keeps working. Codex additionally needs
[`uv`](https://docs.astral.sh/uv/) for the global installs.

## What a Claude session gets

| Part | Name in the session | Comes from |
|---|---|---|
| AL skill | `/myharness:al` | `skills/al` |
| AL role agents | `myharness:al-architect`, `myharness:al-engineer`, … | `agents/` |
| Harness skill | `/myharness:harness` | `skills/harness` |
| `alctl` | `${CLAUDE_PLUGIN_ROOT}/scripts/alctl` | private launcher bootstrapped from `vendor/al` |
| `harness` | `${CLAUDE_PLUGIN_ROOT}/scripts/harness` | `vendor/harness` on Python 3.13 |

When a session starts, resumes or is cleared, the SessionStart hook makes sure the private `alctl` launcher
exists. The first session of a plugin version bootstraps it offline from the plugin's own AL source (about ten
seconds) into `~/.local/state/myharness-plugin/<version>/` with its own registry; later sessions reuse it. The
hook also tells the session whether `harness` can run. The global `~/.local/bin/alctl`, its registry and any
global AL install are never touched.

Plugin agents ignore an agent's own `hooks:` frontmatter, so the plugin applies AL's read-only Bash guard for
the Architect roles from `hooks/hooks.json` (`scripts/role_guard.py`): an Architect Bash call is checked by the
same `al_readonly_guard.py` and denied exactly as it would be; input that cannot be read is denied.

### In-session flow

1. `/myharness:harness <request>` runs Harness planning (interview, design, test plan, review, spec).
2. Approve & Implement (CLI `harness approve`, or the dashboard) seals the spec. `harness execution start <id>`
   reserves the execution in the current session and prints the AL session and run to continue.
3. The same conversation continues that run with `/myharness:al`, using the plugin's role agents and launcher.
   The native-child mode (a separate `claude` process) runs only when asked for explicitly (`--native`).

## Updates

Claude Code delivers a plugin update only when the plugin's `version` changes; each plugin version is one AL
release. Auto-update is off by default for marketplaces added from the CLI (on for marketplaces added through
claude.ai). Turn it on in `/plugin` → Marketplaces → `myharness` → enable auto-update, or update by hand with
`claude plugin update myharness@myharness`. Updates apply on the next launch or after `/reload-plugins`.

At most once an hour the hook starts a detached worker that reads the newest stable `vMAJOR.MINOR.PATCH` tag
(`git ls-remote`). In Claude it notes once per release when a newer plugin version exists, and installs
nothing for that. For existing global installs it then:

1. clones exactly that tag when something has to be installed;
2. updates Harness with `uv tool install --force <checkout>` when the bridge installed it;
3. runs `alctl update --global` for a global AL target that follows releases;
4. bootstraps the global `alctl` from the same checkout once AL reached that release, so the CLI never moves
   under a pinned or deferred target;
5. refreshes `~/.claude/skills/harness/SKILL.md` and `~/.codex/skills/harness/SKILL.md` from `harness skill show`
   where they are absent, unedited, or were written by the bridge.

On a machine without them, Claude sessions install no global Harness or AL. Codex sessions (and an explicit
`apply --install-missing`) still install them: Harness with `uv tool install`, `alctl` bootstrapped from the tag,
and AL with `alctl install --global --source …` (follow policy). Harness and the global `alctl` are managed only
when absent and installed this way, or provably installed by the bridge (the uv receipt names a bridge
checkout; the `alctl` launcher still has the digest the bridge recorded). Reinstalling either yourself ends
that management.

The release source is recorded in `~/.local/state/myharness-bridge/status.json` (default
`https://github.com/alirezaght/myharness`); only `apply --source <url-or-path>` changes it, never the environment.
The bridge executes the newest stable tag's `al/alctl.py bootstrap` and installs its Harness package without an
operator review, so install the plugin only from a source whose tag publishing you control.

To keep this machine plugin-only, create the file `~/.local/state/myharness-bridge/plugin-only`. While it exists, the bridge skips global installation, updates and skill synchronization on both hosts. Marketplace plugin updates remain available.

### Continue a run created before removing a global installation

A run belongs to the launcher registry that issued its pin. Before removing a standalone launcher, keep its executable, its registry at the original location, and the snapshots, run pins and artifacts referenced there. Verify each ongoing session with the original launcher from its Git working directory. Defer retirement if this check fails.

If the standalone executable was moved into a private backup, use its archived absolute path for the existing run. For example, from the original repository:

```sh
archived_alctl="$HOME/.local/state/myharness-retired/global-before-plugin-only/.local/bin/alctl"
"$archived_alctl" run --repository "$PWD" --platform claude --session "$AL_SESSION" --existing-run -- show
```

Set `AL_SESSION` to the original session ID. Check the phase and last issued dispatch. For supervisor operations on that session, keep the same launcher, working directory, platform, session ID and original result arguments. Keep new sessions on the plugin launcher. The archived command still validates the original binding and immutable runtime. An issued handoff remains the responsibility of the original session. Installing another release does not transfer it.

## Coexistence with a global install

- Plugin sessions use the plugin's AL: `/myharness:al`, the scoped `myharness:al-*` roles and the private
  launcher. A bare `/al` keeps running your own global AL skill (`~/.claude/skills/al`), with its roles and
  `~/.local/bin/alctl`. A user-level agent named `al-architect` keeps its bare name; the plugin's is scoped.
- Runs keep the runtime they were pinned with. A plugin update never rewrites a run's pin or forces a global
  update.
- `myharness` status (below) says which AL and roles a plugin session uses and what a bare `/al` runs.

## Guards stay in charge

The bridge never forces an update, writes reviews or edits approvals. It reports the following with the exact
command for the operator, and leaves the installation as it is:

- AL target pinned to a version: `alctl update --global --policy follow` opts in to releases.
- An update deferred by active or resumable runs, required instruction reviews, or drift: `alctl update --global`
  when ready, as described in `al/INSTALL.md`. Runs in progress always stay on their pinned runtime.
- Harness or `alctl` installed outside the plugin (for example from a development checkout):
  `python3 <bridge.py> apply --take-over` lets the plugin manage them from then on.
- A global Harness skill file that differs from the installed package and was not written by the bridge is left
  unchanged (noted once per release).

## Status and manual update

Use the `myharness` skill, or run the bridge directly. Its path is the `script` field of
`~/.local/state/myharness-bridge/status.json`.

```sh
python3 <bridge.py> status
python3 <bridge.py> apply
```

The log is `~/.local/state/myharness-bridge/bridge.log`.

## Building the plugin

Everything AL and Harness in the plugin is generated from this repository, never edited by hand:

```sh
python3 scripts/build_plugin.py --version X.Y.Z   # before tagging vX.Y.Z
python3 scripts/build_plugin.py --check           # exit 1 when the committed plugin is stale
```

`scripts/build_plugin.py` documents what it copies and the few path rewrites it makes (the global
`$HOME/.local/bin/alctl` becomes `${CLAUDE_PLUGIN_ROOT}/scripts/alctl`, `uv run harness` becomes
`${CLAUDE_PLUGIN_ROOT}/scripts/harness`, `/al` becomes `/myharness:al`, and the agents lose only their
`hooks:` block). Codex reads its skills from `codex-skills/`, a copy of the `myharness` skill, so it never
loads the Claude-only AL and Harness skills.

### Repository review hooks with a per-request limit

The plugin includes a standalone Python adapter for hooks that review a frozen change across
multiple provider requests. Copy it into the repository that owns the hook and call
`review(full_input, snapshot_dir, limit, submit, inspect=inspect)`. Keep the original callback
for ordinary inputs. For oversized inputs, the read-only inspection callback must return the
provider’s explicit completion status, artifact receipt and validated findings. The provider
uses the two handoff files and a fresh challenge to confirm access during the cross-part review.
Qualify its review judgment with an oversized defect and a matched clean control before approval.
[Adapter](vendor/review/verification_review_handoff.py) · [Gate contract](skills/al/reference/gates.md)

## Host coverage

| Surface | Plugin | AL and Harness |
|---|---|---|
| Claude Code CLI, IDE extensions, desktop Code tab | yes | from the plugin |
| Claude Code on the web (cloud sessions) | yes, when added through the claude.ai account | from the plugin |
| Codex CLI and desktop app | yes | global install, after trusting the hook once |
| claude.ai / desktop Chat tab | ignores hooks | no; Harness and AL are Code tools |
| Codex IDE extension | no plugins | no; install with `alctl` directly |

## Uninstall

`claude plugin uninstall myharness@myharness` and `codex plugin remove myharness@myharness` remove the plugin.
Global Harness and AL installs stay. Remove them with `uv tool uninstall harness` and the `alctl` commands in
`al/INSTALL.md`. The plugin's private launchers live in `~/.local/state/myharness-plugin/` and can be deleted.

### LIGHT for new service tasks

The plugin's `light` skill and `scripts/light.py work` command use one signed-in writer and a fresh independent reviewer per candidate. The host runs the pinned checks, stores native receipts and captures only authorized changes. One correction goes to the original writer. [Command and contract](skills/light/SKILL.md)

### Existing protected LIGHT sessions on Claude

After starting a protected Claude LIGHT run, the plugin can drive routine
Engineer and independent Architect handoffs through Claude Code's named-agent
CLI. From the repository, run
`python3 "${CLAUDE_PLUGIN_ROOT}/scripts/light.py" --session <protected-session>`.
The AL step driver still owns evidence, validation and approval. The command
returns at owner input, product corrections or operational refusals. Use the
normal handoff for a role or permission the CLI cannot provide.

Each native launch records its intended session ID and provider result next to
the dispatch, including reported token usage. A repeated or interrupted launch
requires inspection before it is resumed. Saved result files alone do not
authenticate an independent review. This command supports the Claude host.

### Existing protected LIGHT sessions on Codex

Start a Codex LIGHT run with `step --start --host-dispatch` to bind the Engineer’s
final JSON to its native completion. The host can then deliver the result even
when the Engineer cannot write to the protected run directory. To drive the run, use
`python3 "${PLUGIN_ROOT}/scripts/light.py" --platform codex --session <protected-session>`.
Codex exposes named native roles through its collaboration tool. A small isolated
launcher session calls that tool and waits. The driver validates the single
spawn, native parent and child identities, role model, effort, sandbox, and
completion record before returning the result to protected AL. Count launcher
model usage alongside the roles. This uses a launcher model call for native
dispatch and waiting because the app-server does not expose a named-role launch
request.

The Architect runs from a read-only launcher with no escalations. Routine
report-format retries reuse the same authenticated Architect through its existing
launcher. After a fresh launch completes, an interrupted delivery can be retried
with `--recover-dispatch D<n>`. Recovery checks the original launch journal and
the provider transcripts, and uses the protected inbox for a writer. Incomplete
or warm launches and product decisions require native supervision. Keep the
original launch and completion records for recovery.

### Overlapping STANDARD planning on Codex and Claude

Start the protected STANDARD run with `step --start --host-dispatch` so the Architect
can deliver its final report through the native host. With the planning dispatch outstanding, run
`python3 <plugin-root>/scripts/standard.py --platform codex --session <protected-session>`
or use `--platform claude`. The plugin runs the issued Architect and baseline concurrently,
joins the checks, and submits the native identity and authored report through the protected
step driver. By default it returns the next protected stop after the planning join. An explicit `--drive-work` opts into the persistent Engineer, focused component checks and fresh review. For a conversation-bound inbox, a warm correction,
or an interrupted launch, continue through the issued native handoff and retained receipts.

Before launching a retained Codex STANDARD writer, the driver exercises the same protected
base smoke required to collect it after an interruption. Plan a local check for the assigned
paths and verify it on the pinned base. If the check is missing, stale or failing, the driver
returns the reason before launching the writer or starting its component checks. The issued
dispatch remains available for supervision. Recovery rechecks the smoke before collecting
the original authenticated completion.

For a service, add `--startup-contract <absolute-contract-path> --startup-image sha256:<image-id>` to `--drive-work`. Keep the contract outside the writer checkout. Use the existing HTTP verifier contract format with one bodyless GET or HEAD and an expected 2xx status. The driver snapshots the listed source files and runs that probe in disposable Docker after the Engineer returns, before review. Each attempt writes a separate `D*-startup-*.json` receipt beside the dispatch prompt. A failed delivery retains its original error and gets a diagnostic probe when the listed sources exist.

After a startup failure, the handback includes `recheck_argv` to repeat the HTTP probe without a model call. Before submitting a recovered writer result, the supervisor must reconcile the full candidate (including tests and unlisted files) and authenticate the original completion.

### Host handoffs during a marketplace update

LIGHT and STANDARD retain the running plugin under the plugin's private version directory. A driver prints `AL retained plugin host VERSION DIGEST` at startup. An update can replace the marketplace copy while that process continues to use its original launcher, skill and role profiles.

After a host process exits, use the currently installed plugin to verify the **version and digest printed by the original host** before loading its driver. From the original repository, with the original session ID and driver arguments, run:

```sh
python3 -I -B "$PLUGIN/scripts/host_payload.py" "$VERSION" "$DIGEST" light --platform codex --repository "$PWD" --session "$AL_SESSION"
```

Set `PLUGIN` to the current marketplace plugin directory. Use `standard` for the STANDARD driver. Recovery preserves the protected runtime's existing requirements for original writer identity, authenticated warm handoffs and recorded results.
