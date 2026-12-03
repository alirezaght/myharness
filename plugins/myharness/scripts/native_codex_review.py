"""One fresh signed-in Codex CLI review of the supplied packet, from an empty directory."""

import json
import os
import subprocess
import uuid


def packet(prompt, timeout, directory):
    argv = [
        "codex",
        "-a",
        "never",
        "exec",
        "--ignore-user-config",
        "--skip-git-repo-check",
        "--json",
        "-s",
        "read-only",
        "-m",
        "gpt-6.2-sol",
        "-c",
        'model_reasoning_effort="medium"',
        "-c",
        'forced_login_method="chatgpt"',
        "-c",
        'web_search="disabled"',
    ]
    for feature in ("shell_tool", "plugins", "apps", "multi_agent", "multi_agent_v2"):
        argv.extend(("--disable", feature))
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"OPENAI_API_KEY", "CODEX_API_KEY", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"}
    }
    try:
        run = subprocess.run(
            [*argv, "-"],
            input=prompt,
            cwd=directory,
            env=env,
            text=True,
            capture_output=True,
            timeout=timeout,
        )
        stdout, code = run.stdout, run.returncode
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout or b""
        if isinstance(stdout, bytes):
            stdout = stdout.decode(errors="replace")
        stdout = stdout[: stdout.rfind("\n") + 1]
        code = None
    events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
    ids = [e["thread_id"] for e in events if e.get("type") == "thread.started"]
    usage = [e["usage"] for e in events if e.get("type") == "turn.completed"]
    items = [e["item"] for e in events if e.get("type") in {"item.started", "item.completed"}]
    messages = [
        e["item"]["text"]
        for e in events
        if e.get("type") == "item.completed" and e["item"]["type"] == "agent_message"
    ]
    if len(ids) != 1 or str(uuid.UUID(ids[0])) != ids[0]:
        raise ValueError("review requires a fresh native session")
    receipt = {"thread_id": ids[0], "turns": usage, "exit": code}

    # These CLI startup diagnostics are independent of the model turn and do not execute a tool.
    def permitted(item):
        return item["type"] in {"agent_message", "reasoning"} or (
            item["type"] == "error"
            and item.get("message", "").startswith("Ignoring malformed agent role definition: ")
        )

    metered = (
        len(usage) == 1
        and isinstance(usage[0], dict)
        and all(
            type(usage[0].get(key)) is int and usage[0][key] >= 0
            for key in ("input_tokens", "cached_input_tokens", "output_tokens")
        )
        and 0 <= usage[0]["cached_input_tokens"] <= usage[0]["input_tokens"]
        and usage[0]["output_tokens"] > 0
    )
    if (
        code != 0
        or not metered
        or not messages
        or not all(permitted(i) for i in items)
        or any(e.get("type") in {"error", "turn.failed"} for e in events)
    ):
        return "", receipt
    return messages[-1], receipt
