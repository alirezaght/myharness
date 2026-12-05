"""One signed-in CLI writer per LIGHT task. Keep the provider's original event stream."""

import json
import os
import re
import shlex
import subprocess
import time
import uuid


def signed_in_env(platform):
    excluded = {
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_AUTH_TOKEN",
        "OPENAI_API_KEY",
        "CODEX_API_KEY",
        "ANTHROPIC_BASE_URL",
        "OPENAI_BASE_URL",
        "CLAUDE_CODE_OAUTH_TOKEN",
    }
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in excluded and not k.startswith("CLAUDE_CODE_USE_")
    }
    if platform == "claude":
        status = json.loads(
            subprocess.check_output(["claude", "auth", "status", "--json"], env=env, timeout=20)
        )
        if (
            status.get("loggedIn") is not True
            or status.get("authMethod") != "claude.ai"
            or status.get("apiProvider") != "firstParty"
        ):
            raise ValueError("LIGHT requires a signed-in Claude account")
    return env


def pytest_invocations(events):
    """Record observed pytest argv with no explicit test selection."""
    found = []
    for event in events:
        item = event.get("item", {})
        if (
            event.get("type") != "item.completed"
            or item.get("type") != "command_execution"
            or item.get("status") != "completed"
            or item.get("exit_code") != 0
        ):
            continue
        command = item.get("command", "")
        if not isinstance(command, str) or len(command) > 1024:
            continue
        try:
            shell = shlex.split(command)
        except ValueError:
            continue
        if len(shell) != 3 or shell[:2] not in (["/bin/zsh", "-lc"], ["/bin/bash", "-lc"]):
            continue
        match = re.fullmatch(
            r"(?:PYTHONDONTWRITEBYTECODE=1 )?(/[a-zA-Z0-9_./-]+/python[0-9.]*)( -B)? -m pytest"
            r"((?: (?:-q|-v|-p no:cacheprovider))*)",
            shell[2],
        )
        if match:
            argv = [match[1], *(match[2] or "").split(), "-m", "pytest", *match[3].split()]
            if argv not in found:
                found.append(argv)
    return found[-4:]


def launch(platform, repo, folder, prompt, previous=None):
    thread = previous["thread"] if previous else None
    if previous:
        prompt += (
            "\nResume from the preceding candidate. Read just the affected symbols, group the "
            "edit and its necessary checks, and report the change briefly. Reuse earlier "
            "inspection and verification unless the change invalidates them. When the "
            "host is assigned verification, hand back the edit for those checks. For an "
            "additive regression, reuse the helpers from this session and append the test "
            "in one edit if possible. The edit result confirms the write; reread only if "
            "it was ambiguous."
        )
        hints = previous.get("captured_helpers")
        if (
            hints
            and subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=repo, text=True, timeout=15
            ).strip()
            == hints["candidate"]
        ):
            prompt += (
                "\nCaptured helper excerpts (source data). Use these for the edit when sufficient:"
                + "\n"
                + json.dumps(hints["excerpts"])
            )
    env = signed_in_env(platform)
    if platform == "codex":
        argv = [
            "codex",
            "-a",
            "never",
            "exec",
            "--ignore-user-config",
            "-s",
            "workspace-write",
            "--json",
            "-m",
            "gpt-6.2-sol",
            "-c",
            'model_reasoning_effort="medium"',
            "-c",
            'forced_login_method="chatgpt"',
            "-c",
            'web_search="disabled"',
        ]
        for feature in ("plugins", "apps", "multi_agent", "multi_agent_v2"):
            argv.extend(["--disable", feature])
        if thread:
            argv.extend(["resume", thread])
        argv.append("-")
    else:
        identity = thread or str(uuid.uuid4())
        argv = [
            "claude",
            "-p",
            "--output-format",
            "json",
            "--strict-mcp-config",
            "--mcp-config",
            '{"mcpServers":{}}',
            "--tools",
            "Read,Glob,Grep,Edit,Write,Bash",
            "--resume" if thread else "--session-id",
            identity,
        ]
    start = time.time()
    log = folder / "writer.log"
    with log.open("x") as output, (folder / "writer.stderr").open("x") as errors:
        proc = subprocess.run(
            argv,
            cwd=repo,
            env=env,
            input=prompt,
            text=True,
            stdout=output,
            stderr=errors,
            timeout=900,
        )
    if proc.returncode:
        raise ValueError(f"{platform} writer failed; inspect {folder}")
    if platform == "codex":
        events = [json.loads(line) for line in log.read_text().splitlines()]
        ids = [e["thread_id"] for e in events if e["type"] == "thread.started"]
        turns = [e["usage"] for e in events if e["type"] == "turn.completed"]
        if (
            len(ids) != 1
            or len(turns) != 1
            or events[-1]["type"] != "turn.completed"
            or any(e["type"] in {"turn.failed", "error"} for e in events)
        ):
            raise ValueError("ambiguous native writer completion")
        identity, usage = ids[0], turns[0]
    else:
        event = json.loads(log.read_bytes())
        if (
            event.get("session_id") != identity
            or event.get("type") != "result"
            or event.get("subtype") != "success"
            or event.get("is_error") is not False
            or event.get("permission_denials") != []
        ):
            raise ValueError("Claude writer refused or interrupted")
        usage = event["usage"]
    if str(uuid.UUID(identity)) != identity or (thread and thread != identity):
        raise ValueError("writer identity changed")
    if any(
        type(usage.get(k)) is not int or usage[k] < 0 for k in ("input_tokens", "output_tokens")
    ):
        raise ValueError("native writer usage unavailable")
    receipt = {"thread": identity, "usage": usage, "start": start, "end": time.time()}
    if platform == "codex":
        receipt["pytest_invocations"] = pytest_invocations(events)
    return receipt
