"""Package discovery and launch paths stay host-specific and project-scoped."""

import json
import subprocess
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1] / "plugins/myharness"


def _packaged_native_writes(plugin, cwd, env, task, args):
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {
                    "extensions": {
                        "io.modelcontextprotocol/ui": {"mimeTypes": ["text/html;profile=mcp-app"]}
                    }
                },
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "harness_open", "arguments": {"task": task}},
        },
    ]
    result = subprocess.run(
        [plugin / "scripts/harness-native-ui", *args],
        cwd=cwd,
        env=env,
        input="".join(json.dumps(request) + "\n" for request in requests),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    assert [row["id"] for row in rows] == [1, 2]
    return rows[1]["result"]["_meta"]["harness"]["snapshot"]["native"]["writes"]


def test_host_manifests_route_to_distinct_provider_configurations():
    codex = json.loads((PLUGIN / "codex-server.json").read_text())["mcpServers"]["harness-review"]
    claude = json.loads((PLUGIN / "claude-server.json").read_text())["mcpServers"]["harness-review"]
    codex_args = codex["args"]
    claude_args = claude["args"]
    assert "--provider" in codex_args and codex_args[codex_args.index("--provider") + 1] == "codex"
    assert "--app-authority" not in codex_args
    assert (
        "--provider" in claude_args and claude_args[claude_args.index("--provider") + 1] == "claude"
    )
    assert "--app-authority" not in claude_args
    assert (
        json.loads((PLUGIN / ".codex-plugin/plugin.json").read_text())["mcpServers"]
        == "./codex-server.json"
    )
    assert (
        json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text())["mcpServers"]
        == "./claude-server.json"
    )
    assert not (PLUGIN / ".mcp.json").exists()


def test_project_selector_requires_an_existing_absolute_path_and_scopes_owner_opt_in(tmp_path):
    import os
    import subprocess

    selector = PLUGIN / "scripts/harness-native-ui-project"
    project = tmp_path / "project"
    project.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    env = {**os.environ, "HOME": str(home), "XDG_CONFIG_HOME": str(home / "config")}
    relative = subprocess.run([selector, "relative"], env=env, capture_output=True, text=True)
    assert relative.returncode == 2 and "absolute" in relative.stderr
    selected = subprocess.run([selector, str(project)], env=env, capture_output=True, text=True)
    assert selected.returncode == 0
    config = home / "config/myharness"
    assert (config / "native-ui-project").read_text().strip() == str(project.resolve())
    assert not (config / "native-ui-owner-controls").exists()
    enabled = subprocess.run(
        [selector, "--enable-codex-owner-controls", str(project)],
        env=env,
        capture_output=True,
        text=True,
    )
    assert enabled.returncode == 0
    assert (config / "native-ui-owner-controls").read_text().strip() == f"codex:{project.resolve()}"
    other = tmp_path / "other"
    other.mkdir()
    subprocess.run([selector, str(other)], env=env, check=True, capture_output=True, text=True)
    assert not (config / "native-ui-owner-controls").exists()


def test_installed_copy_launches_from_unrelated_cwd_and_serves_its_packaged_resource(
    tmp_path, monkeypatch
):
    import os
    import shutil
    import subprocess

    from harness.controller import HarnessController
    from harness.db import connect, default_db_path

    plugin = tmp_path / "support/cache/myharness"
    shutil.copytree(PLUGIN, plugin)
    project = tmp_path / "work/project"
    project.mkdir(parents=True)
    outside = tmp_path / "unrelated-cwd"
    outside.mkdir()
    home = tmp_path / "desktop-home"
    home.mkdir()
    monkeypatch.setenv("HARNESS_HOME", str(home / "harness-data"))
    db_path = default_db_path(project)
    env = {
        **os.environ,
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / "config"),
        "HARNESS_HOME": str(home / "harness-data"),
    }
    db_path.parent.mkdir(parents=True)
    conn = connect(db_path)
    task = HarnessController(conn).create_task("Inspect native package startup", "trivial")
    conn.close()
    subprocess.run(
        [plugin / "scripts/harness-native-ui-project", str(project)],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {
                    "extensions": {
                        "io.modelcontextprotocol/ui": {"mimeTypes": ["text/html;profile=mcp-app"]}
                    }
                },
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "harness_open", "arguments": {"task": task.id}},
        },
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "resources/read",
            "params": {"uri": "ui://harness/review/v1.html"},
        },
    ]
    result = subprocess.run(
        [plugin / "scripts/harness-native-ui", "--provider", "codex", "--in-session"],
        cwd=outside,
        env=env,
        input="".join(json.dumps(request) + "\n" for request in requests),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    assert [row["id"] for row in rows] == [1, 2, 3]
    component = rows[1]["result"]["_meta"]["harness"]
    assert component["snapshot"]["native"]["writes"] is False
    assert component["snapshot"]["native"]["approval"] is False
    resource = rows[2]["result"]["contents"][0]
    packaged = (plugin / "vendor/harness/harness/native_ui/static/review.html").read_text()
    notices = (
        plugin / "vendor/harness/harness/native_ui/static/THIRD-PARTY-NOTICES.md"
    ).read_text()
    assert all(
        package in notices
        for package in (
            "@modelcontextprotocol/ext-apps",
            "@modelcontextprotocol/sdk",
            "zod",
            "zod-to-json-schema",
        )
    )
    assert resource["mimeType"] == "text/html;profile=mcp-app"
    assert resource["text"] == packaged
    assert "ui/initialize" in resource["text"] and "callServerTool" in resource["text"]

    selector = plugin / "scripts/harness-native-ui-project"
    subprocess.run(
        [selector, "--enable-codex-owner-controls", str(project)],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    env.pop("HARNESS_PROJECT", None)
    for args, expected in (
        (["--provider=codex", "--in-session"], True),
        (["--provider", "claude", "--in-session"], False),
        (["--provider", "claude", "--provider=codex", "--in-session"], True),
        (["--provider=codex", "--provider", "claude", "--in-session"], False),
        (["--provi=codex", "--in-session"], True),
    ):
        assert _packaged_native_writes(plugin, outside, env, task.id, args) is expected, args

    other_project = tmp_path / "work/other-project"
    other_project.mkdir(parents=True)
    other_db = default_db_path(other_project)
    other_db.parent.mkdir(parents=True, exist_ok=True)
    with connect(other_db) as conn:
        other_task = HarnessController(conn).create_task(
            "Verify project-bound owner scope", "trivial"
        )
    assert (
        _packaged_native_writes(
            plugin,
            outside,
            env,
            other_task.id,
            ["--provider=codex", "--in-session", f"--project={other_project}"],
        )
        is False
    )


def test_launcher_preserves_arguments_and_scopes_the_trusted_codex_project(tmp_path):
    import os
    import shutil
    import subprocess

    source_scripts = PLUGIN / "scripts"
    scripts = tmp_path / "plugin/scripts"
    scripts.mkdir(parents=True)
    shutil.copy2(source_scripts / "harness-native-ui", scripts / "harness-native-ui")
    shutil.copy2(
        source_scripts / "harness-native-ui-project", scripts / "harness-native-ui-project"
    )
    fake = scripts / "harness"
    fake.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$@" > "$HARNESS_CAPTURE_FILE"\n'
        'printf "%s" "${HARNESS_NATIVE_UI_CODEX_OWNER_PROJECT:-}" > "$HARNESS_CAPTURE_PROJECT"\n'
    )
    fake.chmod(0o755)
    project = tmp_path / "source-project"
    project.mkdir()
    home = tmp_path / "home"
    home.mkdir()
    config_home = home / "config"
    capture = tmp_path / "args"
    capture_project = tmp_path / "trusted-project"
    env = {
        **os.environ,
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(config_home),
        "HARNESS_CAPTURE_FILE": str(capture),
        "HARNESS_CAPTURE_PROJECT": str(capture_project),
        "HARNESS_NATIVE_UI_CODEX_OWNER_PROJECT": "/untrusted/inherited/value",
    }
    selector = scripts / "harness-native-ui-project"
    launcher = scripts / "harness-native-ui"
    subprocess.run([selector, "--enable-codex-owner-controls", str(project)], env=env, check=True)
    original = ["--db", str(tmp_path / "owner.sqlite"), "--in-session"]
    subprocess.run([launcher, *original, "--provider", "codex"], env=env, check=True)
    forwarded = capture.read_text().splitlines()
    assert forwarded[:3] == ["-m", "harness.native_ui", "--project"]
    assert forwarded[3] == str(project.resolve())
    assert forwarded[4:] == [*original, "--provider", "codex"]
    assert capture_project.read_text() == str(project.resolve())

    subprocess.run(
        [launcher, "--provider", "claude", *original, "--provider", "codex"],
        env=env,
        check=True,
    )
    assert capture.read_text().splitlines()[4:] == [
        "--provider",
        "claude",
        *original,
        "--provider",
        "codex",
    ]
    assert capture_project.read_text() == str(project.resolve())
    subprocess.run(
        [launcher, "--provider=codex", *original, "--provi=claude"],
        env=env,
        check=True,
    )
    assert capture.read_text().splitlines()[4:] == [
        "--provider=codex",
        *original,
        "--provi=claude",
    ]

    subprocess.run([selector, str(project)], env=env, check=True)
    subprocess.run([launcher, "--provider", "codex"], env=env, check=True)
    assert capture_project.read_text() == ""


def test_shipped_component_includes_runtime_dependency_license_text():
    notices = (
        PLUGIN / "vendor/harness/harness/native_ui/static/THIRD-PARTY-NOTICES.md"
    ).read_text()
    for package, version in (
        ("@modelcontextprotocol/ext-apps", "1.4.0"),
        ("@modelcontextprotocol/sdk", "1.32.2"),
        ("zod", "4.6.7"),
        ("zod-to-json-schema", "3.25.2"),
    ):
        assert f"`{package}` {version}" in notices
    assert "Apache License" in notices and "MIT License" in notices
    assert "ISC License" in notices


def test_generated_distribution_has_canonical_widget_and_notice_byte_parity():
    source = Path(__file__).resolve().parents[1] / "harness/native_ui/static"
    packaged = PLUGIN / "vendor/harness/harness/native_ui/static"
    for name in ("review.html", "SDK-LICENSE", "THIRD-PARTY-NOTICES.md"):
        assert (packaged / name).read_bytes() == (source / name).read_bytes()


def test_packaged_storage_bridge_uses_exact_paired_canonical_modules():
    from harness.storage import CANONICAL_MODULES

    source = Path(__file__).resolve().parents[1] / "al/installer"
    packaged = PLUGIN / "vendor/harness/al/installer"
    expected = (*CANONICAL_MODULES, "__init__.py")
    assert sorted(path.name for path in packaged.glob("*.py")) == sorted(expected)
    for name in expected:
        assert (packaged / name).read_bytes() == (source / name).read_bytes()


def test_text_only_installed_client_gets_actionable_continuation_without_component_metadata(
    tmp_path, monkeypatch
):
    import os
    import shutil
    import subprocess

    from harness.controller import HarnessController
    from harness.db import connect, default_db_path

    plugin = tmp_path / "support/cache/myharness"
    shutil.copytree(PLUGIN, plugin)
    project = tmp_path / "work/project"
    project.mkdir(parents=True)
    outside = tmp_path / "unrelated-cwd"
    outside.mkdir()
    home = tmp_path / "desktop-home"
    home.mkdir()
    monkeypatch.setenv("HARNESS_HOME", str(home / "harness-data"))
    db_path = default_db_path(project)
    db_path.parent.mkdir(parents=True)
    conn = connect(db_path)
    task = HarnessController(conn).create_task("Text-only review continuation", "trivial")
    conn.close()
    env = {
        **os.environ,
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / "config"),
        "HARNESS_HOME": str(home / "harness-data"),
    }
    subprocess.run(
        [plugin / "scripts/harness-native-ui-project", str(project)],
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    requests = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18"},
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "harness_open", "arguments": {"task": task.id}},
        },
    ]
    result = subprocess.run(
        [plugin / "scripts/harness-native-ui", "--provider", "codex"],
        cwd=outside,
        env=env,
        input="".join(json.dumps(request) + "\n" for request in requests),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    response = rows[-1]["result"]
    assert "_meta" not in response or "harness" not in response["_meta"]
    text = " ".join(block.get("text", "") for block in response.get("content", []))
    assert task.id in text
    assert "dashboard" in text.lower() or "cli" in text.lower()
    assert "harness dashboard" in text.lower() or "harness" in text.lower()
