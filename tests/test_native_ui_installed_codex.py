"""Exercise native plugin discovery through the desktop's real app-server, without inference."""

import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/myharness"
DESKTOP_CODEX = Path("/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex")


@pytest.mark.native
def test_installed_codex_discovers_and_opens_packaged_review(tmp_path, monkeypatch):
    executable = os.environ.get("HARNESS_TEST_DESKTOP_CODEX", str(DESKTOP_CODEX))
    if not Path(executable).is_file():
        pytest.skip("Codex desktop app-server is unavailable")

    from harness.controller import HarnessController
    from harness.db import connect, default_db_path

    marketplace = tmp_path / "marketplace with spaces"
    (marketplace / ".claude-plugin").mkdir(parents=True)
    shutil.copytree(PLUGIN, marketplace / "plugins/myharness")
    (marketplace / ".claude-plugin/marketplace.json").write_bytes(
        (ROOT / ".claude-plugin/marketplace.json").read_bytes()
    )
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "unrelated working directory"
    outside.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    env = {
        **os.environ,
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "HARNESS_HOME": str(home / ".local/share/harness"),
        "RUST_LOG": "warn,codex_rmcp_client=info",
    }
    env.pop("CODEX_HOME", None)
    env.pop("HARNESS_PROJECT", None)
    env.pop("HARNESS_NATIVE_UI_CODEX_OWNER_PROJECT", None)
    monkeypatch.setenv("HARNESS_HOME", env["HARNESS_HOME"])
    db = default_db_path(project)
    db.parent.mkdir(parents=True)
    with connect(db) as conn:
        task = HarnessController(conn).create_task("Inspect the installed native component").id
    for args in (
        ["plugin", "marketplace", "add", str(marketplace), "--json"],
        ["plugin", "add", "myharness@myharness", "--json"],
    ):
        installed = subprocess.run(
            [executable, *args], env=env, cwd=outside, capture_output=True, text=True, timeout=60
        )
        assert installed.returncode == 0, installed.stdout + installed.stderr
    install = json.loads(installed.stdout)
    packaged = Path(install["installedPath"])
    assert packaged != PLUGIN and packaged != marketplace / "plugins/myharness"
    selected = subprocess.run(
        [packaged / "scripts/harness-native-ui-project", str(project)],
        env=env,
        cwd=outside,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert selected.returncode == 0, selected.stderr
    resource = packaged / "vendor/harness/harness/native_ui/static/review.html"
    asyncio.run(_inspect(executable, env, outside, project, task, resource.read_text()))


async def _inspect(executable, env, outside, project, task, expected_html):
    diagnostics = outside / "desktop-startup.log"
    log = diagnostics.open("wb")
    process = await asyncio.create_subprocess_exec(
        executable,
        "app-server",
        env=env,
        cwd=outside,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=log,
        limit=16 * 1024 * 1024,
    )
    serial = 0

    async def request(method, params, *, notification=False):
        nonlocal serial
        serial += 1
        message = {"method": method, "params": params}
        if not notification:
            message["id"] = serial
        process.stdin.write(json.dumps(message).encode() + b"\n")
        await process.stdin.drain()
        if notification:
            return None
        while raw := await process.stdout.readline():
            reply = json.loads(raw)
            if reply.get("id") == serial:
                assert "error" not in reply, reply.get("error")
                return reply["result"]
        raise AssertionError(f"desktop app-server closed during {method}")

    async def inspect():
        await request(
            "initialize",
            {
                "clientInfo": {"name": "harness_installed_test", "version": "1"},
                "capabilities": {
                    "experimentalApi": True,
                    "extensions": {
                        "io.modelcontextprotocol/ui": {"mimeTypes": ["text/html;profile=mcp-app"]}
                    },
                },
            },
        )
        await request("initialized", {}, notification=True)
        thread = await request(
            "thread/start", {"ephemeral": True, "cwd": str(project), "sandbox": "read-only"}
        )
        thread_id = thread["thread"]["id"]
        inventory = await request("mcpServerStatus/list", {"threadId": thread_id})
        servers = [item for item in inventory["data"] if item["name"] == "harness-review"]
        assert len(servers) == 1, inventory
        tools = servers[0]["tools"]
        names = set(tools) if isinstance(tools, dict) else {tool["name"] for tool in tools}
        assert {"harness_open", "harness_ui"} <= names, json.dumps(servers[0], indent=2)
        resource = await request(
            "mcpServer/resource/read",
            {
                "threadId": thread_id,
                "server": "harness-review",
                "uri": "ui://harness/review/v1.html",
            },
        )
        item = resource["contents"][0]
        assert item["mimeType"] == "text/html;profile=mcp-app"
        assert item["text"] == expected_html
        opened = await request(
            "mcpServer/tool/call",
            {
                "threadId": thread_id,
                "server": "harness-review",
                "tool": "harness_open",
                "arguments": {"task": task},
            },
        )
        assert not opened.get("isError"), opened
        assert opened["structuredContent"]["task"] == task
        private = opened["_meta"]["harness"]
        assert private["snapshot"]["native"]["writes"] is False
        assert private["capability"] not in json.dumps(
            [opened.get("content"), opened.get("structuredContent")]
        )
        await request("thread/unsubscribe", {"threadId": thread_id})

    try:
        await asyncio.wait_for(inspect(), timeout=60)
    except AssertionError as error:
        raise AssertionError(str(error) + "\n" + diagnostics.read_text()[-5000:]) from error
    finally:
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=5)
            except TimeoutError:
                process.kill()
                await process.wait()
        log.close()
