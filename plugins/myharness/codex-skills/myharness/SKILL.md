---
name: myharness
description: Check which Harness and AL a session uses (the plugin's own copy or a global install) and whether a newer release is available; use when the user asks whether Harness or AL is installed, up to date, or why an update did not apply.
---

# myharness status and updates

In Claude Code the myharness plugin is self-contained: it ships the AL skill (`/myharness:al`), the
AL role agents (`myharness:al-architect`, …), the Harness skill (`/myharness:harness`) and the AL and
Harness source. Plugin sessions run `alctl` through `${CLAUDE_PLUGIN_ROOT}/scripts/alctl` (a private
launcher under `~/.local/state/myharness-plugin/<version>/`, never the global `~/.local/bin/alctl`)
and `harness` through `${CLAUDE_PLUGIN_ROOT}/scripts/harness` (needs Python 3.13). A bare `/al` still
runs the user's own global AL skill when one is installed.

Existing global installs (the `harness` uv tool, `alctl`, AL installed with `alctl install --global`)
are kept at the newest release tag of https://github.com/alirezaght/myharness by a background check
at most once an hour. On a clean machine the plugin installs nothing globally in Claude; in Codex,
whose plugins cannot ship agents, it still installs Harness and AL globally.

## Find the bridge script

Use `${CLAUDE_PLUGIN_ROOT}/scripts/bridge.py` when that path exists. Otherwise (for example in Codex), read the
`script` field of `~/.local/state/myharness-bridge/status.json`. When the recorded bridge has been
evicted, use `scripts/bridge.py` from the active installed plugin version under
`~/.codex/plugins/cache/myharness/myharness/`. Confirm its version from that copy's plugin manifest.
A new session can refresh the status record.

## Status

```sh
python3 <bridge.py> status
```

Report the versions, which AL plugin sessions use (`AL (plugin)`), what a bare `/al` runs, whether Harness is
available, and every `ACTION:` line to the user verbatim. Action lines name the exact command the user can
run; do not run commands that change the global installation unless the user asks.

## Updates

- The plugin itself: when a newer release exists, the status notes it. Update with
  `claude plugin update myharness@myharness` (or turn on auto-update in `/plugin` → Marketplaces), then run
  `/reload-plugins` or start a new session.
- Existing global installs: when the user asks to update immediately, run `python3 <bridge.py> apply` and
  then `status`. `apply --take-over` additionally manages a Harness or `alctl` that was installed outside the
  plugin (for example from a development checkout); `apply --install-missing` installs Harness and AL globally
  where none is installed. Run either only when the user asks for exactly that.

## Guards stay in charge

The bridge never forces an update. A pinned AL target, active AL runs, required instruction reviews and drift are
reported, not overridden: runs already in progress stay on their pinned runtime, and the operator decides when to
run the reported `alctl` command (see `al/INSTALL.md`). Logs: `~/.local/state/myharness-bridge/bridge.log`.
