# Dashboard inside the desktop host

Harness opens its existing task dashboard in Codex's visible in-app browser or
Claude Desktop's configured-server preview when that conversation has the
supported tools. CLI sessions and hosts without those tools continue opening the
external browser automatically. Host identity alone does not establish support.

The agent discovers the available browser/preview API, starts the dashboard once
with `--no-browser`, and opens the observed task URL. Claude uses a task-named
URL-only entry in `.claude/launch.json` to attach to that running server; it does
not start a second server. The helper accepts ordinary JSON, preserves unrelated
settings, and refuses JSONC, symlinks, malformed files and numeric values it cannot
preserve. An update atomically captures the actual old inode in a private `0700`
recovery directory outside the repository, then publishes without replacing any
competing file. The receipt/error reports the retained path, including on cleanup.
Keep it for reconciliation: an editor holding the displaced file open can still
write there. Such delayed edits remain only in recovery, never merged into the
active configuration. Recovery may contain secret environment settings. Harness
never automatically deletes or commits it. OS temporary storage may be cleaned or
lost on reboot; reconcile promptly or move necessary originals to private owner-only
durable storage. New active files deliberately use mode 0600 with inherited ACLs
cleared, so authorized group readers lose access. Retained originals preserve
ownership/mode/ACL; other-owned files or unsupported metadata cause fallback.
If private recovery storage is on another filesystem, the helper falls back
without modifying the existing config. An already matching entry is reused
without filesystem writes. Cleanup removes only an unchanged entry owned by that preparation,
retaining subsequent user edits. Keep the preparation receipt until cleanup.

If embedded opening fails, Harness opens that same task URL externally. An
explicit no-browser request suppresses all opening. A remote/cloud loopback URL
may be unreachable from the desktop; Harness reports that limitation and retains
the CLI workflow. No public tunnel or relaxed server guards are added.

All interview answers, spec, architecture and change diagrams, comments, plan
review and owner approval use the same guarded dashboard routes. Displaying the
page grants no approval or ownership. The server stays bound to `127.0.0.1`.

See the [shared opening workflow](../harness/skills/harness/desktop.md) for the
helper commands and the upstream host documentation. Configuration and fallback
tests use disposable files, a real local dashboard and a recording external opener.
They do not prove native desktop rendering. Verify each actual desktop host
separately, recording the task, visible screens, viewport, screenshots, alignment,
focus, scrolling and owner-action persistence. Missing host tools remain an
explicit verification limit.
