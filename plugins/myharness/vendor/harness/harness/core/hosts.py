"""Least-privilege host sessions and pluggable HostAdapter registry (#310, #320, #325, #329).

Every agent Harness starts gets only what its role needs:
- the task and the repository's own instructions (its CLAUDE.md, AGENTS.md, GEMINI.md and
  .claude/rules); never the user's global instructions, user plugins, user hooks or MCP servers;
- the user's sign-in and permission mode, while model and effort come from Harness's host defaults
  or explicit session flags (never inherited from user settings);
- a role tool allowlist: the writer edits, runs commands and uses the repository's own skills and
  agents; the reviewer has no tools at all (everything it needs is in its packet);
- an environment without API keys, GitHub or cloud tokens (exact list plus generic secret-name
  patterns, #325); stored logins (gh, cloud CLIs, Docker, npm, kube) are redirected away, and Git
  has no credential helper, no SSH keys and cannot push;
- for a Claude writer, deny rules on the user's key and login files and on push-like commands;
- for Codex, a private CODEX_HOME that holds only a link to the user's sign-in, and none of the
  user's skills (#396).

Only adapters with an enforceable packet-only mode can run reviewers. See docs/reviewers.md.
Check commands run in an OS sandbox that hides the credential folders (checks.resolve_sandbox);
the writer's own shell does not.

Outward actions (issues, pushes, releases) are left to the developer's own session.
"""

import functools
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import uuid
import weakref
from contextlib import nullcontext
from dataclasses import dataclass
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
    "OPENAI_ADMIN_KEY",
    "CODEX_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GH_TOKEN",
    "GITHUB_TOKEN",
    "GH_ENTERPRISE_TOKEN",
    "GITHUB_ENTERPRISE_TOKEN",
    "GITLAB_TOKEN",
    "GLAB_TOKEN",
    "NPM_TOKEN",
    "PYPI_TOKEN",
    "HF_TOKEN",
    "SLACK_TOKEN",
    "STRIPE_API_KEY",
    "DATABASE_URL",
    "AWS_ACCESS_KEY_ID",
    "AWS_SECRET_ACCESS_KEY",
    "AWS_SESSION_TOKEN",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "AZURE_CLIENT_SECRET",
    "SSH_AUTH_SOCK",
}
_DROP_PREFIX = ("CLAUDE_CODE_USE_", "MYHARNESS_", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT")
_DROP_SECRET_NAME = re.compile(
    r"(?i)(?:^|_)(?:API_?KEY|SECRET(?:_KEY)?|ACCESS_?TOKEN|AUTH_?TOKEN|PRIVATE_?KEY|"
    r"PASSWORD|PASSWD|CREDENTIALS?)$|_TOKEN$"
)
_SAFE_ENV = {"XDG_SESSION_TOKEN", "SSH_ASKPASS"}
_REVIEW_DROP_EXACT = {
    "ANTHROPIC_CUSTOM_HEADERS",
    "DOCKER_AUTH_CONFIG",
    "GIT_CONFIG_COUNT",
    "GIT_CONFIG_PARAMETERS",
    "NPM_CONFIG__AUTH",
}
_REVIEW_DROP_PREFIX = ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")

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
WRITER_TOOLS = "Read,Glob,Grep,Edit,Write,Bash,Skill,Agent,TodoWrite"
# Push URL rewrites, longest prefix wins: every remote is sent to an address that cannot be
# reached, except local paths and file:// URLs, which map to themselves (tests of git tooling
# push to local bare repositories).
_PUSH_REWRITES = (
    ("url.harness-push-blocked:/.pushInsteadOf", ""),
    ("url./.pushInsteadOf", "/"),
    ("url../.pushInsteadOf", "./"),
    ("url.../.pushInsteadOf", "../"),
    ("url.file://.pushInsteadOf", "file://"),
)
DOCKER_OPT_IN = "MYHARNESS_AGENT_DOCKER"


def _empty_breakdown():
    return dict(input=0, cache_write=0, cache_read=0, output=0)


def _count(usage, *names):
    """Keep unknown, negative and malformed counters out of the measured volume."""
    for key in names:
        value = usage.get(key) if isinstance(usage, dict) else None
        if type(value) is int:
            return max(0, value)
        if isinstance(value, str) and value.isdecimal() and len(value) <= 20:
            return int(value)
    return 0


def _reported_usage(usage, fresh, cached, written, output):
    # Older events report separate categories with no total. Only subtract
    # cache hits when the event itself establishes that input includes them.
    total = _count(usage, "total_tokens", "total")
    if total and total == fresh + output:
        cached = min(cached, fresh)
        written = min(written, fresh - cached)
        fresh -= cached + written
    return dict(input=fresh, cache_read=cached, cache_write=written, output=output)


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


def agent_env(base=None, *, reviewer=False):
    env = dict(os.environ if base is None else base)
    docker = env.get(DOCKER_OPT_IN) == "1"  # read before the MYHARNESS_ keys are dropped
    for key in list(env):
        if key in _SAFE_ENV:
            continue
        if key in _DROP_EXACT or key.startswith(_DROP_PREFIX) or _DROP_SECRET_NAME.search(key):
            del env[key]
        elif reviewer and (
            key.upper() in _REVIEW_DROP_EXACT or key.startswith(_REVIEW_DROP_PREFIX)
        ):
            del env[key]
    # Stored logins stay out of reach of the agent's shell: GitHub CLI, cloud CLIs, registries.
    for key, value in _CONFIG_REDIRECTS.items():
        env[key] = value
    # Docker access lets an agent mount any of the user's files, so the agents get the active
    # context's socket only when the developer opts in (tests that need containers).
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
    """The user's permission mode, and nothing else from their settings; their global instruction
    files are excluded (they address the user's own session, not an agent). Model and effort come
    from Harness's host defaults or explicit CLI flags, never inherited from user settings."""
    home = Path(home or Path.home())
    try:
        settings = json.loads((home / ".claude/settings.json").read_bytes())
    except (OSError, ValueError):
        settings = {}
    posture = {k: settings[k] for k in ("skipAutoPermissionPrompt",) if k in settings}
    mode = (settings.get("permissions") or {}).get("defaultMode")
    posture["permissions"] = {"defaultMode": mode or "acceptEdits"}
    posture["claudeMdExcludes"] = [
        str(home / ".claude/CLAUDE.md"),
        str(home / ".claude/rules/**"),
    ]
    return posture


# -- HostAdapter registry (#329, #320) -----------------------------------------------------------
@dataclass(frozen=True)
class HostAdapter:
    name: str
    writer_model: tuple[str | None, str | None]
    reviewer_model: str | None
    build_argv: object  # callable(session) -> list[str]
    parse_log: object  # callable(session, text, log, code) -> (reply, tokens, breakdown)
    # Whether a reviewer's session outlives its turn. The others review in an ephemeral session or
    # a temporary workspace and profile, so a second turn must carry the first.
    reviewer_resumes: bool = False
    # Whether the usage a resumed turn reports covers the whole thread, not that turn alone (#420).
    # Codex and Antigravity do that and Claude Code does not; the Gemini CLI was not measured.
    thread_totals: bool = False

    def review_executable(self, repo, executable):
        # Resolve overrides and relative PATH entries before leaving the checkout.
        repo = Path(repo)
        target = str(repo / executable) if os.path.dirname(executable) else executable
        search_path = os.pathsep.join(str(repo / directory) for directory in os.get_exec_path())
        return shutil.which(target, path=search_path)

    def review_limitation(self, repo, executable):
        if not self.review_executable(repo, executable):
            return f"{self.name} reviewer executable {executable!r} is missing or not executable."
        return None


def _claude_argv(session):
    posture = claude_posture(session.home)
    if session.model:
        posture["model"] = session.model
    if session.effort:
        posture["effortLevel"] = session.effort
    if session.role == "writer":
        posture["permissions"] = {**posture["permissions"], "deny": WRITER_DENY}
    argv = [
        session.executable,
        "-p",
        "--output-format",
        "stream-json",
        "--verbose",
        "--setting-sources",
        "project,local" if session.role == "writer" else "",
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
        "--settings",
        json.dumps(posture),
        "--tools",
        WRITER_TOOLS if session.role == "writer" else "",
    ]
    if session.role != "writer":
        argv += ["--safe-mode", "--disable-slash-commands"]
    if session.thread:
        argv += ["--resume", session.thread]
    else:
        session.thread = str(uuid.uuid4())
        argv += ["--session-id", session.thread]
    return argv


def _claude_parse(session, text, log, code):
    events = _events(text)
    if session.role != "writer":
        for item in events:
            kind = item.get("type")
            if (
                kind == "system"
                and item.get("subtype") == "init"
                and (item.get("tools") or item.get("mcp_servers"))
            ):
                raise Stop(
                    "reviewer_isolation_failed", f"Claude exposed tools or MCP servers (log {log})"
                )
            if kind in ("assistant", "user") and isinstance(message := item.get("message"), dict):
                content = message.get("content")
                if isinstance(content, list) and any(
                    isinstance(block, dict)
                    and block.get("type")
                    in (
                        "tool_use",
                        "tool_result",
                        "server_tool_use",
                        "mcp_tool_use",
                        "mcp_tool_result",
                    )
                    for block in content
                ):
                    raise Stop(
                        "reviewer_isolation_failed", f"Claude reported tool activity (log {log})"
                    )
    # stream-json: the turn's last `result` event carries the reply, usage and session.
    event = next(
        (e for e in reversed(events) if e.get("type") == "result"),
        {},
    )
    if code or event.get("is_error") or event.get("subtype") != "success":
        detail = (event.get("result") or _tail(log.with_suffix(".err"), code)).strip()
        kind = (
            "host_signed_out"
            if "login" in detail.lower() or "auth" in detail.lower()
            else "writer_failed"
        )
        raise Stop(kind, f"{session.role}: {detail[:300]} (log {log})")
    if event.get("session_id"):
        session.thread = event["session_id"]
    u = event.get("usage") or {}
    bd = dict(
        input=_count(u, "input_tokens"),
        cache_write=_count(u, "cache_creation_input_tokens"),
        cache_read=_count(u, "cache_read_input_tokens"),
        output=_count(u, "output_tokens"),
    )
    return event.get("result") or "", sum(bd.values()), bd


def _user_skills(home):
    """The SKILL.md files Codex finds in the user's home. It has no switch for that folder alone and
    a private CODEX_HOME does not hide it. The walk is Codex's own: links are followed, hidden
    folders are not, six levels deep."""
    found, seen = [], set()
    level = [Path(home or Path.home()) / ".agents/skills"]
    for _ in range(7):
        below = []
        for folder in level:
            real = os.path.realpath(folder)
            if real in seen:
                continue
            seen.add(real)
            try:
                entries = sorted(os.scandir(real), key=lambda entry: entry.name)
            except OSError:
                continue
            for entry in entries:
                if entry.name == "SKILL.md":
                    found.append(os.path.realpath(entry.path))
                elif entry.is_dir() and not entry.name.startswith("."):
                    below.append(entry.path)
        level = below
    return found


def _codex_argv(session):
    argv = [
        session.executable,
        "-a",
        "never",
        "exec",
        "--ignore-user-config",
        "--json",
        "-s",
        "workspace-write" if session.role == "writer" else "read-only",
        "-c",
        'web_search="disabled"',
        "-c",
        'forced_login_method="chatgpt"',
        "-c",
        "skills.bundled.enabled=false",
    ]
    if session.role != "writer":
        argv += ["-c", "skills.include_instructions=false"]
    elif skills := _user_skills(session.home):
        # One by one, so the repository's own skills stay available to the writer.
        rules = (
            f"{{path={json.dumps(path, ensure_ascii=False)},enabled=false}}" for path in skills
        )
        argv += ["-c", f"skills.config=[{','.join(rules)}]"]
    if session.model:
        argv += ["-m", session.model]
    if session.effort:
        argv += ["-c", f'model_reasoning_effort="{session.effort}"']
    for feature in ("plugins", "apps", "multi_agent", "multi_agent_v2"):
        argv += ["--disable", feature]
    if session.role != "writer":
        argv += ["--ephemeral", "--skip-git-repo-check", "--ignore-rules"]
        for feature in (
            "shell_tool",
            "unified_exec",
            "code_mode_host",
            "hooks",
            "browser_use",
            "computer_use",
            "view_image",
            "image_generation",
            "sleep_tool",
            "memories",
        ):
            argv += ["--disable", feature]
    if session.thread:
        argv += ["resume", session.thread]
    argv.append("-")
    return argv


def _codex_parse(session, text, log, code):
    events = _events(text)
    if session is not None and session.role != "writer":
        for event in events:
            item = event.get("item") or {}
            if (
                event.get("tools")
                or event.get("mcp_servers")
                or (
                    str(event.get("type")).startswith("item.")
                    and item.get("type") not in ("agent_message", "reasoning")
                    # Codex reports disabled capabilities as completed error items
                    # even on successful turns. Turn and process failures are checked below.
                    and not (event["type"] == "item.completed" and item.get("type") == "error")
                )
            ):
                raise Stop("reviewer_isolation_failed", f"Codex reported tool activity (log {log})")
    if code or any(e.get("type") in ("turn.failed", "error") for e in events):
        detail = _tail(log.with_suffix(".err"), code)
        kind = (
            "host_signed_out"
            if "login" in detail.lower() or "auth" in detail.lower()
            else "writer_failed"
        )
        raise Stop(kind, f"{session.role}: codex exited {code} (log {log})")
    for e in events:
        if e.get("type") == "thread.started" and session is not None:
            session.thread = e.get("thread_id") or session.thread
    reply = ""
    bd = _empty_breakdown()
    for e in events:
        item = e.get("item") or {}
        if e.get("type") == "item.completed" and item.get("type") == "agent_message":
            reply = item.get("text") or reply
        if e.get("type") == "turn.completed":
            u = e.get("usage") or {}

            # Codex includes cached input in input_tokens and reasoning in output_tokens.
            total = _count(u, "input_tokens")
            cached = min(total, _count(u, "cached_input_tokens"))
            bd["input"] += total - cached
            bd["cache_read"] += cached
            bd["output"] += _count(u, "output_tokens")
    return reply, sum(bd.values()), bd


def _gemini_argv(session):
    """Gemini CLI (`gemini`) headless stream-json invocation with least privilege (#320)."""
    argv = [
        session.executable,
        "-p",
        "",
        "--output-format",
        "stream-json",
        "--extensions",
        "",
    ]
    if session.role == "writer":
        argv += ["--approval-mode", "auto_edit"]
    else:
        argv += ["--approval-mode", "default", "--allowed-tools", ""]
    if session.model:
        argv += ["--model", session.model]
    if session.thread:
        argv += ["--resume", session.thread]
    return argv


def _gemini_parse(session, text, log, code):
    events = _events(text)
    if session.role != "writer" and any(
        e.get("type") in ("tool_use", "tool_result", "tool_call")
        or e.get("tools")
        or e.get("mcp_servers")
        for e in events
    ):
        raise Stop("reviewer_isolation_failed", f"Gemini reported tools (log {log})")
    result_event = next((e for e in reversed(events) if e.get("type") == "result"), {})
    failed = (
        code
        or result_event.get("status") == "error"
        or result_event.get("is_error")
        or any(e.get("type") == "error" for e in events)
    )
    if failed:
        err_event = next((e for e in reversed(events) if e.get("type") == "error"), {})
        detail = str(
            result_event.get("error")
            or err_event.get("message")
            or err_event.get("error")
            or _tail(log.with_suffix(".err"), code)
        ).strip()
        kind = (
            "host_signed_out"
            if any(w in detail.lower() for w in ("login", "auth", "sign in", "credential"))
            else "writer_failed"
        )
        raise Stop(kind, f"{session.role}: {detail[:300]} (log {log})")
    for e in events:
        if e.get("session_id"):
            session.thread = e["session_id"]
    chunks = []
    for e in events:
        if e.get("type") == "message" and e.get("role") == "assistant" and e.get("content"):
            chunks.append(str(e["content"]))
    reply = result_event.get("response") or result_event.get("result") or "".join(chunks)
    stats = result_event.get("stats") or result_event.get("usage") or {}
    toks = stats.get("tokens", stats) if isinstance(stats, dict) else {}
    bd = _reported_usage(
        toks,
        _count(toks, "input", "input_tokens"),
        _count(toks, "cached", "cache_read_input_tokens"),
        _count(toks, "cache_write", "cache_creation_input_tokens"),
        _count(toks, "output", "output_tokens"),
    )
    return reply, sum(bd.values()), bd


# Antigravity CLI (`agy`) session-only permission rules (--settings); deny overrides allow.
AGY_WRITER_ALLOW = [
    "read_file(*)",
    "write_file(*)",
    "command(*)",
]
AGY_WRITER_DENY = [
    "read_file(~/.ssh/**)",
    "read_file(~/.aws/**)",
    "read_file(~/.config/gh/**)",
    "read_file(~/.codex/**)",
    "read_file(~/.claude/**)",
    "read_file(~/.netrc)",
    "read_file(~/.docker/**)",
    "read_file(~/.kube/**)",
    "command(git push*)",
    "command(gh *)",
    "command(ssh *)",
    "command(scp *)",
    "mcp(*)",
]
AGY_REVIEWER_DENY = [
    "command(*)",
    "write_file(*)",
    "read_file(*)",
    "mcp(*)",
    "read_url(*)",
    "execute_url(*)",
    "download_url(*)",
]


def _agy_argv(session):
    """Antigravity CLI (`agy`) headless stream-json invocation with least privilege (#320).

    Uses `--input-format text` so the prompt is read from stdin (avoiding `-p` taking a subsequent
    flag as the prompt and avoiding argv length limits on large review packets), disables slash
    command/skill expansion, and applies session-only `--settings` permission rules.
    """
    if session.role == "writer":
        settings = {"permissions": {"allow": AGY_WRITER_ALLOW, "deny": AGY_WRITER_DENY}}
    else:
        settings = {"permissions": {"deny": AGY_REVIEWER_DENY}, "toolPermission": "strict"}
    argv = [
        session.executable,
        "--input-format",
        "text",
        "--output-format",
        "stream-json",
        "--disable-slash-commands",
        "--settings",
        json.dumps(settings),
    ]
    if session.role != "writer":
        argv += ["--agent", "myharness-review"]
    if session.model:
        argv += ["--model", session.model]
    if session.effort:
        argv += ["--effort", session.effort]
    if session.thread:
        argv += ["--resume", session.thread]
    return argv


def _agy_parse(session, text, log, code):
    events = _events(text)
    result_event = next(
        (e for e in reversed(events) if e.get("event") == "result" or e.get("type") == "result"),
        {},
    )
    # Real `agy` nests fields under `{"event": "result", "result": {...}}`; also accept flat form.
    payload = (
        result_event["result"] if isinstance(result_event.get("result"), dict) else result_event
    )
    status = str(payload.get("status") or "").lower()
    denied = payload.get("denied_actions") or []
    if session.role != "writer" and (
        denied
        or any(
            e.get("type") in ("tool_use", "tool_result", "tool_call")
            or (e.get("step_update") or {}).get("step_type") == "tool"
            or (e.get("step_update") or {}).get("tool_name")
            for e in events
        )
    ):
        raise Stop("reviewer_isolation_failed", f"Agy reported tool activity (log {log})")
    reply_text = (
        payload.get("response")
        or (payload.get("result") if isinstance(payload.get("result"), str) else "")
        or ""
    )
    failed = (
        code
        or payload.get("is_error")
        or status == "error"
        or bool(payload.get("error"))
        or (bool(denied) and not reply_text.strip())
        or any(e.get("type") == "error" or e.get("event") == "error" for e in events)
    )
    if failed:
        err_event = next(
            (e for e in reversed(events) if e.get("type") == "error" or e.get("event") == "error"),
            {},
        )
        denied_msg = (
            "denied actions: "
            + ", ".join(str(a.get("action") if isinstance(a, dict) else a) for a in denied)
            if denied
            else ""
        )
        detail = str(
            payload.get("error")
            or (payload.get("result") if isinstance(payload.get("result"), str) else "")
            or err_event.get("message")
            or err_event.get("error")
            or denied_msg
            or _tail(log.with_suffix(".err"), code)
        ).strip()
        kind = (
            "host_signed_out"
            if any(w in detail.lower() for w in ("login", "auth", "sign in", "credential"))
            else "writer_failed"
        )
        raise Stop(kind, f"{session.role}: {detail[:300]} (log {log})")
    if session.role != "writer":
        # Agy announces its CLI catalog even when the selected agent has no tools.
        starts = [e.get("init") or {} for e in events if e.get("event") == "init"]
        if not starts or any(
            start.get("agent") != "myharness-review" or start.get("permission_mode") != "strict"
            for start in starts
        ):
            raise Stop(
                "reviewer_isolation_failed", f"Agy did not confirm strict review (log {log})"
            )
    for e in events:
        sub = e.get("result") if isinstance(e.get("result"), dict) else {}
        upd = e.get("step_update") if isinstance(e.get("step_update"), dict) else {}
        cid = (
            e.get("conversation_id")
            or e.get("session_id")
            or sub.get("conversation_id")
            or upd.get("conversation_id")
        )
        if cid:
            session.thread = cid
    chunks = []
    for e in events:
        if e.get("event") == "step_update":
            upd = e.get("step_update") or {}
            if upd.get("step_type") == "agent_response" and upd.get("text_delta"):
                chunks.append(str(upd["text_delta"]))
        elif e.get("type") in ("message", "assistant") and e.get("role") in (None, "assistant"):
            chunks.append(str(e.get("content") or e.get("text") or ""))
    reply = reply_text or "".join(chunks)
    u = payload.get("usage") or {}
    bd = _reported_usage(
        u,
        _count(u, "input_tokens", "input"),
        _count(u, "cache_read_tokens", "cache_read_input_tokens", "cached"),
        _count(u, "cache_creation_input_tokens", "cache_write"),
        _count(u, "output_tokens", "output"),
    )
    return reply, sum(bd.values()), bd


ADAPTERS = {
    "claude": HostAdapter(
        "claude",
        ("opus", "high"),
        "fable",
        _claude_argv,
        _claude_parse,
        reviewer_resumes=True,
    ),
    "codex": HostAdapter(
        "codex",
        ("gpt-6.2-sol", "high"),
        "gpt-6.3-astra",
        _codex_argv,
        _codex_parse,
        thread_totals=True,
    ),
    "gemini": HostAdapter(
        "gemini", ("gemini-4-neon-medium", None), "gemini-4-neon-xhigh", _gemini_argv, _gemini_parse
    ),
    "agy": HostAdapter(
        "agy",
        ("gemini-4-neon-medium", None),
        "gemini-4-neon-xhigh",
        _agy_argv,
        _agy_parse,
        thread_totals=True,
    ),
}
SUPPORTED_HOSTS = tuple(ADAPTERS)
WRITER_MODEL = {name: a.writer_model for name, a in ADAPTERS.items()}
REVIEWER_MODEL = {name: a.reviewer_model for name, a in ADAPTERS.items()}


def get_adapter(host):
    if host not in ADAPTERS:
        raise ValueError(f"unsupported host {host!r}; expected one of {SUPPORTED_HOSTS}")
    return ADAPTERS[host]


def reviewer_target(host, executable, reviewer_host, reviewer_executable):
    adapter = get_adapter(reviewer_host or host)
    shared_executable = executable if adapter.name == host else None
    return adapter, reviewer_executable or shared_executable or adapter.name


def _review_workspace(host, root, env):
    """Keep host discovery out of the checkout. The review packet arrives on stdin."""
    env.pop("PWD", None)
    if host == "agy":
        agents = root / ".agents/agents"
        agents.mkdir(parents=True)
        (agents / "myharness-review.md").write_text(
            """---
name: myharness-review
description: Review only the supplied change packet
mainAgent: true
subagent: false
excludeDefaultComponents: true
inheritCustomizations: false
inheritMcp: false
commandExecutionPolicy: "off"
tools: []
---
Review only the supplied packet. Return the requested JSON without calling tools.
"""
        )
    elif host == "gemini":
        # Isolate instructions, integrations and hooks. Only reuse the CLI's own login.
        original = Path(env.get("GEMINI_CLI_HOME") or Path.home()) / ".gemini"
        env["GEMINI_CLI_HOME"] = str(root.parent / "profile")
        env.pop("GEMINI_SYSTEM_MD", None)
        profile = Path(env["GEMINI_CLI_HOME"]) / ".gemini"
        profile.mkdir(parents=True)
        settings = {
            "tools": {"core": []},
            "hooksConfig": {"enabled": False},
            "admin": {key: {"enabled": False} for key in ("mcp", "extensions", "skills")},
        }
        login = original / "oauth_creds.json"
        if login.is_file():
            (profile / login.name).symlink_to(login)
            settings["security"] = {"auth": {"selectedType": "oauth-personal"}}
        (profile / "settings.json").write_text(json.dumps(settings))


class Session:
    """One agent conversation. `send` runs one turn and returns its reply; usage accumulates."""

    def __init__(
        self, host, role, repo, folder, executable=None, model=None, effort=None, home=None
    ):
        self.adapter = get_adapter(host)
        self.host, self.role, self.repo, self.folder = host, role, Path(repo), Path(folder)
        self.executable = executable or host
        self.model, self.effort, self.home = model, effort, home
        self.thread = None
        # What the host last reported for the whole of `thread`; {} once the host is seen to
        # report each turn of it alone (#420).
        self.thread_usage = None
        self.turns = []
        self._private = None

    def close(self):
        """Remove the private host home. A session that is never closed removes it when it is
        collected or the process exits."""
        if self._private:
            self._private[1]()
            self._private = None

    def _isolate_codex(self, env):
        """Point Codex at a private home instead of the user's CODEX_HOME, whose instructions,
        skills, rules, plugins and history address the user's own session (#396). Only the sign-in
        is linked in: Codex writes a renewed sign-in through the link, where a copy would leave the
        user's own one expired. Without a sign-in file nothing is linked, and Codex says so itself.
        All turns share the home: a resumed turn finds its thread there."""
        if not self._private:
            root = tempfile.mkdtemp(prefix="harness-codex-")
            self._private = root, weakref.finalize(self, shutil.rmtree, root, ignore_errors=True)
            user = env.get("CODEX_HOME") or Path.home() / ".codex"
            login = self.repo.absolute() / user / "auth.json"
            if login.is_file():
                Path(root, login.name).symlink_to(login)
        env["CODEX_HOME"] = self._private[0]
        env.pop("CODEX_SQLITE_HOME", None)

    def _claude(self):
        return _claude_argv(self)

    def _codex(self):
        return _codex_argv(self)

    # -- one turn ---------------------------------------------------------------------------
    def send(self, prompt, timeout=1800, listener=None):
        """Run one turn. The host streams its events into the turn's log as they arrive, and each
        one is passed, parsed, to `listener` (live progress); the reply is read from the log."""
        reviewer = self.role != "writer"
        n = len(self.turns) + 1
        log = self.folder / f"{self.role}-{n}.log"
        resumed = self.thread
        argv = self.adapter.build_argv(self)
        if reviewer:
            resolved = self.adapter.review_executable(self.repo, argv[0])
            if not resolved:
                raise Stop("reviewer_failed", f"Missing reviewer executable {argv[0]}")
            argv[0] = os.path.abspath(resolved)
        env = agent_env(reviewer=reviewer)
        if self.host == "claude" and not reviewer:
            # Keep the writer's checklist session-local via TodoWrite.
            env["CLAUDE_CODE_ENABLE_TASKS"] = "0"
        if self.host == "codex":
            self._isolate_codex(env)
        start = time.monotonic()
        isolated = reviewer and self.host != "claude"
        workspace = (
            tempfile.TemporaryDirectory(prefix="harness-review-") if isolated else nullcontext()
        )
        with workspace as root, log.open("w") as out, log.with_suffix(".err").open("w") as err:
            try:
                cwd = self.repo
                if root:
                    cwd = Path(root) / "workspace"
                    cwd.mkdir()
                    _review_workspace(self.host, cwd, env)
                proc = subprocess.Popen(
                    argv,
                    cwd=cwd,
                    env=env,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=err,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    start_new_session=True,
                )
            except OSError as error:
                if reviewer:
                    raise Stop(
                        "reviewer_failed", f"Could not launch {self.executable}: {error.strerror}"
                    ) from None
                if isinstance(error, FileNotFoundError):
                    raise Stop("host_signed_out", f"{self.executable} is not installed") from None
                raise
            pump = threading.Thread(target=_pump, args=(proc.stdout, out, listener), daemon=True)
            pump.start()
            threading.Thread(target=_feed, args=(proc.stdin, prompt), daemon=True).start()
            try:
                code = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    proc.kill()
                proc.wait()
                pump.join(5)
                raise Stop("writer_failed", f"{self.role} timed out; see {log}") from None
            pump.join(5)
        reply, usage, breakdown = self._parse(log, code)
        if self.adapter.thread_totals:
            usage, breakdown = self._turn_usage(resumed, breakdown)
        self.turns.append(
            dict(
                n=n,
                seconds=round(time.monotonic() - start, 1),
                tokens=usage,
                breakdown=breakdown,
                log=str(log),
            )
        )
        return reply

    def _parse(self, log, code):
        text = log.read_text()
        return self.adapter.parse_log(self, text, log, code)

    def _turn_usage(self, resumed, reported):
        """This turn's own usage on a host that reports the usage of the whole thread: what the
        thread had used before the turn is taken off. A thread this turn started, or one the host
        answered on instead of the one it was asked to resume, had used nothing."""
        before = self.thread_usage if resumed and self.thread == resumed else None
        grew = {k: v - _count(before, k) for k, v in reported.items()}
        # A thread only adds to what it has used. A figure with less output, or less in all, than
        # the thread had reported is not its total and is counted as reported. Either the turn
        # reported nothing, and the thread keeps its figure, or this CLI reports each turn alone,
        # and no later turn on the thread is a total either. Before that shows, a turn that is
        # reported alone and is larger than the thread was cannot be told from a total.
        if before == {} or grew["output"] < 0 or sum(grew.values()) < 0:
            if any(reported.values()):
                self.thread_usage = {}
            return sum(reported.values()), reported
        self.thread_usage = reported
        # What the host moved from one part to another (input it now reports as cache reads) is
        # not new: it comes off the parts that grew, so the turn adds what the thread did.
        moved = -sum(min(0, v) for v in grew.values())
        turn = dict.fromkeys(reported, 0)
        for k in sorted(grew, key=grew.get, reverse=True):
            turn[k] = max(0, grew[k] - moved)
            moved -= max(0, grew[k]) - turn[k]
        return sum(turn.values()), turn

    @property
    def tokens(self):
        return sum(t["tokens"] for t in self.turns)

    @property
    def breakdown(self):
        total = _empty_breakdown()
        for t in self.turns:
            for k, v in (t.get("breakdown") or {}).items():
                if k in total:
                    total[k] += int(v or 0)
        return total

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
