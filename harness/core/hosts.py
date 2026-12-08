"""Least-privilege host sessions for the writer and the reviewer (#310).

Every agent Harness starts gets only what its role needs:
- the task and the repository's own instructions (its CLAUDE.md, AGENTS.md and .claude/rules,
  which Claude loads from the project); never the user's global instructions, user plugins, user
  hooks or MCP servers. `--setting-sources project,local` keeps user settings out, but the user's
  own ~/.claude/CLAUDE.md and ~/.claude/rules still load unless excluded (`claudeMdExcludes`);
- the user's sign-in, model, effort and permission mode, so it behaves like the user's session;
- a role tool allowlist: the writer edits, runs commands and uses the repository's own skills and
  agents, like the developer's session there; the reviewer has no tools at all (everything it
  needs is in its packet, and the repository's instructions are in its context);
- an environment without API keys, GitHub or cloud tokens; stored logins (gh, cloud CLIs, Docker,
  npm, kube) are redirected away, and Git has no credential helper, no SSH keys and cannot push;
- for a Claude writer, deny rules on the user's key and login files and on push-like commands.

Known gaps: Codex has no tool-less mode (its reviewer runs read-only, with a shell), and Codex
still loads the user's ~/.codex/AGENTS.md; files the shell can read are not sandboxed.

Outward actions (issues, pushes, releases) are left to the developer's own session.
"""

import functools
import json
import os
import subprocess
import threading
import time
import uuid
from pathlib import Path

from .stops import Stop

# Credentials no spawned agent needs: model API keys (the CLI uses the signed-in account) and
# tokens that would let it act outward as the user.
_DROP_EXACT = {
    "ANTHROPIC_API_KEY",
    "ANTHROPIC_AUTH_TOKEN",
    "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_OAUTH_TOKEN",
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "CODEX_API_KEY",
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "GH_ENTERPRISE_TOKEN",
    "GITHUB_ENTERPRISE_TOKEN",
    "GITLAB_TOKEN",
    "GLAB_TOKEN",
    "NPM_TOKEN",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "AZURE_CLIENT_SECRET",
    "SSH_AUTH_SOCK",
}
_DROP_PREFIX = ("CLAUDE_CODE_USE_", "MYHARNESS_", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")
# The writer works like the developer's own session in this repository: its skills and agents
# included. The reviewer stays tool-less (everything it judges is in its packet).
_MISSING = "/nonexistent/myharness-no-credentials"
_CONFIG_REDIRECTS = {
    "GH_CONFIG_DIR": os.devnull,
    "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
    "AWS_CONFIG_FILE": os.devnull,
    "CLOUDSDK_CONFIG": _MISSING,
    "AZURE_CONFIG_DIR": _MISSING,
    "DOCKER_CONFIG": _MISSING,
    "KUBECONFIG": os.devnull,
    "NPM_CONFIG_USERCONFIG": os.devnull,
    "GIT_SSH_COMMAND": "ssh -F /dev/null -o IdentitiesOnly=yes -o IdentityFile=/dev/null "
    "-o BatchMode=yes",
}
# What a Claude writer must not open even with its file tools: the user's keys and logins.
WRITER_DENY = [
    "Read(~/.ssh/**)",
    "Read(~/.aws/**)",
    "Read(~/.config/gh/**)",
    "Read(~/.codex/**)",
    "Read(~/.claude/**)",
    "Read(~/.netrc)",
    "Read(~/.docker/**)",
    "Read(~/.kube/**)",
    "Bash(git push:*)",
    "Bash(gh:*)",
    "Bash(ssh:*)",
    "Bash(scp:*)",
]
WRITER_TOOLS = "Read,Glob,Grep,Edit,Write,Bash,Skill,Agent"
# Push URL rewrites, longest prefix wins: every remote is sent to an address that cannot be
# reached, except local paths and file:// URLs, which map to themselves (tests of git tooling
# push to local bare repositories). An explicit `pushurl` is not rewritten by git; the writer's
# deny rules and the missing credentials cover it.
_PUSH_REWRITES = (
    ("url.harness-push-blocked:/.pushInsteadOf", ""),
    ("url./.pushInsteadOf", "/"),
    ("url../.pushInsteadOf", "./"),
    ("url.../.pushInsteadOf", "../"),
    ("url.file://.pushInsteadOf", "file://"),
)
DOCKER_OPT_IN = "MYHARNESS_AGENT_DOCKER"


@functools.cache
def _docker_endpoint():
    """The active Docker context's local socket (colima, Docker Desktop), or None. Never a remote
    endpoint: an ssh:// context would use the user's own SSH keys."""
    try:
        out = subprocess.run(
            ["docker", "context", "inspect", "--format", "{{.Endpoints.docker.Host}}"],
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    host = out.stdout.strip()
    return host if out.returncode == 0 and host.startswith("unix://") else None


def agent_env(base=None):
    env = dict(os.environ if base is None else base)
    docker = env.get(DOCKER_OPT_IN) == "1"  # read before the MYHARNESS_ keys are dropped
    for key in list(env):
        if key in _DROP_EXACT or key.startswith(_DROP_PREFIX):
            del env[key]
    # Stored logins stay out of reach of the agent's shell: GitHub CLI, cloud CLIs, registries.
    for key, value in _CONFIG_REDIRECTS.items():
        env[key] = value
    # Docker access lets an agent mount any of the user's files, so the agents get the active
    # context's socket only when the developer opts in (tests that need containers).
    # Without the opt-in, no daemon either: Docker Desktop's default socket would otherwise answer.
    if not docker:
        env["DOCKER_HOST"] = "unix://" + _MISSING
    elif "DOCKER_HOST" not in env and (endpoint := _docker_endpoint()):
        env["DOCKER_HOST"] = endpoint
    # Git: no prompts, no stored credentials (an empty helper resets the list), no SSH keys, and
    # every push sent nowhere except to a local repository.
    extra = [("credential.helper", "")]
    extra += list(_PUSH_REWRITES)
    extra += [
        (
            "core.sshCommand",
            "ssh -F /dev/null -o IdentitiesOnly=yes -o IdentityFile=/dev/null -o BatchMode=yes",
        ),
    ]
    start = int(env.get("GIT_CONFIG_COUNT") or 0)
    for i, (k, v) in enumerate(extra, start):
        env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"] = k, v
    env["GIT_CONFIG_COUNT"] = str(start + len(extra))
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def claude_posture(home=None):
    """The user's model, effort and permission mode, and nothing else from their settings; their
    global instruction files are excluded (they address the user's own session, not an agent)."""
    home = Path(home or Path.home())
    try:
        settings = json.loads((home / ".claude/settings.json").read_bytes())
    except (OSError, ValueError):
        settings = {}
    posture = {
        k: settings[k]
        for k in ("model", "effortLevel", "skipAutoPermissionPrompt")
        if k in settings
    }
    mode = (settings.get("permissions") or {}).get("defaultMode")
    posture["permissions"] = {"defaultMode": mode or "acceptEdits"}
    posture["claudeMdExcludes"] = [
        str(home / ".claude/CLAUDE.md"),
        str(home / ".claude/rules/**"),
    ]
    return posture


class Session:
    """One agent conversation. `send` runs one turn and returns its reply; usage accumulates."""

    def __init__(
        self, host, role, repo, folder, executable=None, model=None, effort=None, home=None
    ):
        self.host, self.role, self.repo, self.folder = host, role, Path(repo), Path(folder)
        self.executable = executable or host
        self.model, self.effort, self.home = model, effort, home
        self.thread = None
        self.turns = []

    # -- argv -----------------------------------------------------------------------------
    def _claude(self):
        posture = claude_posture(self.home)
        if self.model:
            posture["model"] = self.model
        if self.effort:
            posture["effortLevel"] = self.effort
        if self.role == "writer":
            posture["permissions"] = {**posture["permissions"], "deny": WRITER_DENY}
        argv = [
            self.executable,
            "-p",
            "--output-format",
            "stream-json",
            "--verbose",
            "--setting-sources",
            "project,local",
            "--strict-mcp-config",
            "--mcp-config",
            '{"mcpServers":{}}',
            "--settings",
            json.dumps(posture),
            "--tools",
            WRITER_TOOLS if self.role == "writer" else "",
        ]
        if self.thread:
            argv += ["--resume", self.thread]
        else:
            self.thread = str(uuid.uuid4())
            argv += ["--session-id", self.thread]
        return argv

    def _codex(self):
        argv = [
            self.executable,
            "-a",
            "never",
            "exec",
            "--ignore-user-config",
            "--json",
            "-s",
            "workspace-write" if self.role == "writer" else "read-only",
            "-c",
            'web_search="disabled"',
            "-c",
            'forced_login_method="chatgpt"',
        ]
        if self.model:
            argv += ["-m", self.model]
        if self.effort:
            argv += ["-c", f'model_reasoning_effort="{self.effort}"']
        for feature in ("plugins", "apps", "multi_agent", "multi_agent_v2"):
            argv += ["--disable", feature]
        if self.thread:
            argv += ["resume", self.thread]
        argv.append("-")
        return argv

    # -- one turn ---------------------------------------------------------------------------
    def send(self, prompt, timeout=1800, listener=None):
        """Run one turn. The host streams its events into the turn's log as they arrive, and each
        one is passed, parsed, to `listener` (live progress); the reply is read from the log."""
        n = len(self.turns) + 1
        log = self.folder / f"{self.role}-{n}.log"
        argv = self._claude() if self.host == "claude" else self._codex()
        start = time.time()
        with log.open("w") as out, (self.folder / f"{self.role}-{n}.err").open("w") as err:
            try:
                proc = subprocess.Popen(
                    argv,
                    cwd=self.repo,
                    env=agent_env(),
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=err,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                )
            except FileNotFoundError:
                raise Stop("host_signed_out", f"{self.executable} is not installed") from None
            pump = threading.Thread(target=_pump, args=(proc.stdout, out, listener), daemon=True)
            pump.start()
            threading.Thread(target=_feed, args=(proc.stdin, prompt), daemon=True).start()
            try:
                code = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                pump.join(5)
                raise Stop("writer_failed", f"{self.role} timed out; see {log}") from None
            # The host's own output is read by now; a process the agent left running may still
            # hold the pipe open, and is not waited for.
            pump.join(5)
        reply, usage = self._parse(log, code)
        self.turns.append(
            dict(n=n, seconds=round(time.time() - start, 1), tokens=usage, log=str(log))
        )
        return reply

    def _parse(self, log, code):
        text = log.read_text()
        if self.host == "claude":
            # stream-json: the turn's last `result` event carries the reply, usage and session.
            event = next(
                (e for e in reversed(_events(text)) if e.get("type") == "result"),
                {},
            )
            if code or event.get("is_error") or event.get("subtype") != "success":
                # Without a result event, the host's own error output says why, never the
                # streamed events (tool output may mention a login).
                detail = (event.get("result") or _tail(log.with_suffix(".err"), code)).strip()
                kind = (
                    "host_signed_out"
                    if "login" in detail.lower() or "auth" in detail.lower()
                    else "writer_failed"
                )
                raise Stop(kind, f"{self.role}: {detail[:300]} (log {log})")
            if event.get("session_id"):
                self.thread = event["session_id"]
            u = event.get("usage") or {}
            tokens = sum(
                int(u.get(k) or 0)
                for k in (
                    "input_tokens",
                    "cache_creation_input_tokens",
                    "cache_read_input_tokens",
                    "output_tokens",
                )
            )
            return event.get("result") or "", tokens
        events = _events(text)
        if code or any(e.get("type") in ("turn.failed", "error") for e in events):
            raise Stop("writer_failed", f"{self.role}: codex exited {code} (log {log})")
        for e in events:
            if e.get("type") == "thread.started":
                self.thread = e.get("thread_id") or self.thread
        reply = ""
        tokens = 0
        for e in events:
            item = e.get("item") or {}
            if e.get("type") == "item.completed" and item.get("type") == "agent_message":
                reply = item.get("text") or reply
            if e.get("type") == "turn.completed":
                u = e.get("usage") or {}
                tokens += int(u.get("input_tokens") or 0) + int(u.get("output_tokens") or 0)
        return reply, tokens

    @property
    def tokens(self):
        return sum(t["tokens"] for t in self.turns)

    @property
    def seconds(self):
        return round(sum(t["seconds"] for t in self.turns), 1)


def _events(text):
    events = []
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events


def _tail(path, code):
    try:
        text = path.read_text(errors="replace").strip()
    except OSError:
        text = ""
    return text[-500:] or f"exited {code} with no result"


def _feed(stdin, prompt):
    try:
        stdin.write(prompt)
        stdin.close()
    except (BrokenPipeError, OSError, ValueError):
        pass  # the host exited before reading it all; its exit status says why


def _pump(stream, out, listener):
    """Copy the host's output into the turn's log line by line, passing each event on."""
    for line in stream:  # drained to the end, so the host never blocks on a full pipe
        if out:
            try:
                out.write(line)
                out.flush()
            except (ValueError, OSError):
                out = None  # the turn closed its log (a leftover process still writes), or no space
        if listener:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                try:
                    listener(event)
                except Exception:  # noqa: BLE001, S110 - progress never affects the turn
                    pass
