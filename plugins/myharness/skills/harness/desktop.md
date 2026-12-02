# Open task review in the available desktop host

For an existing task, first check whether this conversation exposes the
`harness_open` MCP Apps tool. If it does, call it with the task ID from the
Harness receipt. The desktop host should render the task review component. Use
its interview, specification, plan, diagram, comment and approval controls in
the component. The component uses the project and database selected when the
trusted server started. Never pass a project path, database path or component
capability through model-facing tool arguments.

If `harness_open` is unavailable or the component cannot connect, continue with
the dashboard procedure below. Follow [native-ui.md](native-ui.md)
for the host-specific server registration and qualification requirements. A
sidebar browser or preview remains the dashboard fallback and does not count as
native component rendering.

# Open the task dashboard in the available host

The dashboard is the existing guarded web app. Opening it does not answer an
interview, accept a spec, approve a plan, attach a new owner or authorize execution.
Interview answers, spec, architecture and change diagrams, comments, plan review
and owner approval continue through its existing controls and guarded routes.

1. Discover the tools actually available in this conversation and read their
   documented browser/preview API. Host names and environment variables alone do
   not prove embedded support. Do not write configuration to probe capability.
   If there is no supported embedded tool, use the normal dashboard launch command
   with its automatic external browser opening, including in CLI sessions.
2. If a local supported embedded tool is available, append `--no-browser` to the
   exact dashboard command from the session receipt (or the task launcher in the
   legacy workflow). Start/reuse it once, in the background. Retain its printed
   origin and the receipt's task path. In the legacy task-specific launcher use
   the printed root URL. Never guess a port or start a second server for fallback.
   An explicit user request for `--no-browser` suppresses every opening path.
3. For Codex's in-app browser, use the available inventory/readiness call before
   creating a tab. When the provided CUA API supports it, use
   `cua.createBrowserTab("iab", DASHBOARD_URL, {visible: true})` and follow that
   tool's documentation and completion rules. Other available APIs must use their
   actual documented equivalent. Confirm the correct task loaded before claiming
   success. Do not use a hidden tab or an external browser as embedded proof.
4. For Claude Desktop, only when its configured-server preview tools are actually
   available, run the installed Harness command:

   ```sh
   ${CLAUDE_PLUGIN_ROOT}/scripts/harness dashboard-desktop prepare-claude --project PROJECT --task TASK_ID --origin DASHBOARD_ORIGIN
   ```

   Save its successful JSON stdout as a temporary receipt outside the repository.
   It adds a uniquely task-named URL-only entry in `PROJECT/.claude/launch.json` for
   the already running server. Use the actual preview tool's documented interface
   to attach that returned `entry.name`. Then navigate to the complete task URL
   from the session receipt: Claude's localhost preview configuration accepts an
   origin alone. Confirm the displayed task. Preserve the first receipt when
   reusing an existing entry; a later preparation does not acquire its ownership.
   JSONC, malformed files, lossy numeric conversions and symlinks return an
   explicit failure without transforming user configuration. Publication never
   replaces a competing file. When an existing configuration must change, the
   actual displaced inode is retained in a private `0700` recovery directory
   outside the repository. Its path is returned as `preserved_config` (or in the
   error). Retain that path: an editor holding the old file open can still write
   there. Delayed edits exist only in recovery; they are not merged into the
   active config. Recovery may contain secret environment settings. Never commit
   or automatically delete it. OS temporary storage may be cleaned or lost on
   reboot: promptly reconcile, or move necessary originals to private owner-only
   durable storage. If private storage is on another filesystem, use local fallback
   without changing the existing configuration. Reusing an exactly matching
   registered preview makes no filesystem writes. New active files deliberately
   use mode 0600 after inherited ACLs are removed; authorized group readers lose
   access. Other-owned files or unsupported access metadata use external fallback.
   The retained original keeps its ownership, mode and ACL unchanged.
5. If embedded opening/configuration fails or the displayed task cannot be
   confirmed, report the exact failure and automatically open the same full URL:

   ```sh
   ${CLAUDE_PLUGIN_ROOT}/scripts/harness dashboard-desktop external DASHBOARD_URL
   ```

   This uses the installed standard browser opener without launching another
   dashboard. If it also fails, give the exact URL and its error. Preserve the
   user's no-browser choice (`external ... --no-browser`). For a remote/cloud
   server whose loopback cannot be reached by the user's host, report that
   limitation (`external ... --remote`) and keep using the CLI. Do not expose a
   tunnel, change server binding, weaken Host/Origin checks or claim rendering.
6. On task completion or switch, detach only the preview/tab this task created,
   then clean up its owned Claude entry with the saved receipt:

   ```sh
   ${CLAUDE_PLUGIN_ROOT}/scripts/harness dashboard-desktop cleanup-claude --receipt RECEIPT.json
   ```

   Cleanup removes only an exactly matching entry and keeps subsequent unrelated
   settings. Cleanup also reports its privately retained displaced inode. Keep
   that recovery path for competing or delayed editor writes. If the owner
   changed the entry, leave it intact and report that.
   Stop the owned dashboard server as usual. Preserve other tabs and processes.

The Claude configuration interface is documented in
[Configure preview servers](https://code.claude.com/docs/en/desktop#configure-preview-servers).
The [Codex preview example](https://developers.openai.com/blog/build-a-game-with-modretro-chromatic)
confirms a built-in browser surface; the runtime tool documentation supplies its
actual API. Simulated opener/configuration tests establish fallback and settings
safety only. Record actual desktop rendering separately for each host, including
screenshots, correct task, alignment, focus, scrolling and owner-action persistence.
