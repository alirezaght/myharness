"""The plugin is the request path and nothing else: one skill per host, one prompt hook, the
launcher, and the vendored Harness package, all current with the source tree."""

import json
import os
import re
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/myharness"


def test_plugin_carries_only_the_request_path():
    files = sorted(
        p.relative_to(PLUGIN).as_posix()
        for p in PLUGIN.rglob("*")
        if p.is_file()
        and "vendor" not in p.parts
        and "__pycache__" not in p.parts
        # the types Claude Code lays beside a loaded mod for the editor
        and not p.relative_to(PLUGIN).as_posix().startswith(".claude-plugin/types/")
    )
    assert files == [
        ".claude-plugin/plugin.json",
        ".codex-plugin/plugin.json",
        "README.md",
        "claude-mcp.json",  # the Claude Code progress widget's server
        "codex-mcp.json",  # the Codex progress widget's server (#318)
        "codex-skills/harness/SKILL.md",
        "commands/harness.toml",  # Gemini CLI native /harness slash command (#330)
        "gemini-extension.json",  # Gemini CLI extension manifest (#320)
        "hooks.json",  # Antigravity native PreInvocation intake hook (#320)
        "hooks/codex-hooks.json",
        "hooks/hooks.json",
        "hooks/progress.tsx",  # the live progress card (#318)
        "plugin.json",  # Antigravity native plugin manifest (#320)
        "scripts/harness",
        "scripts/intake.py",
        "sidecars/harness_progress/app.js",  # Antigravity native sidecar_sdk UI (#330)
        "sidecars/harness_progress/index.html",
        "sidecars/harness_progress/main.mjs",
        "sidecars/harness_progress/package.json",
        "sidecars/harness_progress/sidecar.json",
        "sidecars/harness_progress/styles.css",
        "skills/harness/SKILL.md",
        "tests/progress.test.tsx",
        "types/index.d.ts",
    ]
    assert "mcpServers" not in json.loads((PLUGIN / "gemini-extension.json").read_text())
    assert not (PLUGIN / "mcp_config.json").exists()


def test_antigravity_sidecar_and_gemini_command_manifests():
    import tomllib

    sidecar = json.loads((PLUGIN / "sidecars/harness_progress/sidecar.json").read_text())
    assert sidecar["command"] == "node"
    assert sidecar["args"] == ["main.mjs"]
    assert sidecar["has_web_ui"] is True
    assert sidecar["ui_config"]["views"][0]["entrypoint"] == "SIDECAR_UI_ENTRYPOINT_AUX_PANE"
    main_js = (PLUGIN / "sidecars/harness_progress/main.mjs").read_text()
    assert "from 'sidecar_sdk'" in main_js and "isSymbolicLink" in main_js
    assert "spec.md" in main_js and "open_findings" in main_js

    cmd = tomllib.loads((PLUGIN / "commands/harness.toml").read_text())
    assert "--host gemini" in cmd["prompt"] and "harness watch" in cmd["prompt"]


def test_codex_starts_the_progress_widget_server_through_the_plugin_launcher():
    # The server runs the vendored package, as `harness` does.
    manifest = json.loads((PLUGIN / ".codex-plugin/plugin.json").read_text())
    assert manifest["mcpServers"] == "./codex-mcp.json"
    assert not (PLUGIN / ".mcp.json").exists()
    (server,) = json.loads((PLUGIN / "codex-mcp.json").read_text())["mcpServers"].values()
    assert server["cwd"] == "."
    assert server["args"] == ["./scripts/harness", "-m", "harness.core.widget"]
    assert "XDG_STATE_HOME" in server["env_vars"]  # where `harness run` leaves its notes
    assert (PLUGIN / "vendor/harness/harness/core/widget.html").is_file()


def test_claude_code_bundles_the_widget_server_and_its_skill_opens_the_live_page():
    # The same server Codex starts, from the plugin's own folder whatever the session's working
    # directory is, for a Claude host that renders MCP Apps.
    manifest = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text())
    assert manifest["mcpServers"] == "./claude-mcp.json"
    assert not (PLUGIN / ".mcp.json").exists()  # one declaration, not two
    servers = json.loads((PLUGIN / "claude-mcp.json").read_text())["mcpServers"]
    assert servers["myharness"]["command"] == "python3"
    assert servers["myharness"]["args"] == [
        "${CLAUDE_PLUGIN_ROOT}/scripts/harness",
        "-m",
        "harness.core.widget",
    ]
    assert "cwd" not in servers["myharness"]  # Claude Code documents no `cwd` for plugin servers
    # The desktop app draws the card under the command's row once, not live, so there the skill
    # opens the run's live page in the browser pane, before the run starts.
    text = (PLUGIN / "skills/harness/SKILL.md").read_text()
    run = text[text.index("2. **Run.**") : text.index("3. **Report.**")]
    assert "`<harness> view <task>`" in run and "`Live view of this run:`" in run
    assert "before the run" in run and "browser pane" in run
    assert "skip it without such a pane" in run
    assert (PLUGIN / "vendor/harness/harness/core/viewer.py").is_file()
    # #335: invoked by the model, the skill has no task id from the prompt hook; it records the
    # request first, so the page and the run are for a known task
    assert "`<harness> record`" in text[text.index("3. **Report.**") :]
    assert "--spec-file" not in text


def test_skills_stay_small():
    for skill in ("skills/harness/SKILL.md", "codex-skills/harness/SKILL.md"):
        assert len((PLUGIN / skill).read_text()) < 3000, skill


def test_skills_describe_the_smallest_change_and_ask_about_scale_trust_and_cost():
    for skill in ("skills/harness/SKILL.md", "codex-skills/harness/SKILL.md"):
        text = (PLUGIN / skill).read_text()
        description = next(row for row in text.splitlines() if row.startswith("description:"))
        assert "mutants" not in description, skill
        assert "smallest change" in description, skill
        run = text[text.index("2. **Run.**") : text.index("3. **Report.**")]
        assert "smallest change that fixes the cause" in run, skill
        assert "mutants" not in run, skill
        gap = text[text.index("1. **Gap check.**") : text.index("2. **Run.**")]
        for point in ("scale", "trust", "cost"):
            assert point in gap, (skill, point)
        assert "only when" in gap, skill  # still asked only when unknown


def test_skills_relay_the_result_without_investigating():
    # The printed result is complete: the outer session reads no files or diffs and runs no
    # commands, whatever the status.
    for skill in ("skills/harness/SKILL.md", "codex-skills/harness/SKILL.md"):
        text = (PLUGIN / skill).read_text()
        report = " ".join(text[text.index("3. **Report.**") :].split())
        assert "The printed result is complete" in report, skill
        assert "read no files or diffs and run no commands." in report, skill


def test_vendored_package_is_current():
    check = subprocess.run(
        [sys.executable, str(ROOT / "scripts/build_plugin.py"), "--check"],
        capture_output=True,
        text=True,
    )
    assert check.returncode == 0, check.stdout + check.stderr


def test_prompt_hook_records_a_harness_request_through_the_installed_launcher(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    event = json.dumps(
        {
            "prompt": "/myharness:harness Add a health endpoint",
            "cwd": str(repo),
            "session_id": "s1",
            "hook_event_name": "UserPromptSubmit",
        }
    )
    hook = json.loads((PLUGIN / "hooks/hooks.json").read_text())["hooks"]["UserPromptSubmit"][0][
        "hooks"
    ][0]
    command = hook["command"].replace("${CLAUDE_PLUGIN_ROOT}", str(PLUGIN))
    env = {**os.environ, "XDG_STATE_HOME": str(tmp_path / "state")}
    done = subprocess.run(
        command, shell=True, input=event, capture_output=True, text=True, cwd=repo, env=env
    )
    assert done.returncode == 0
    note = json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"]
    try:
        task = re.match(r"Harness recorded this request as task (t[\w-]+)\.", note)[1]
        assert (
            "Live view of this run: http://127.0.0.1:" in note
        )  # the pane's address (Claude Code)
        status = subprocess.run(
            [sys.executable, str(PLUGIN / "scripts/harness"), "status", task],
            cwd=repo,
            capture_output=True,
            text=True,
            env=env,
        )
        assert json.loads(status.stdout) == {"task": task, "status": "new"}
    finally:  # the hook leaves the live page's server running for the developer
        viewer = tmp_path / "state/myharness/live/viewer.json"
        if viewer.exists():
            os.kill(json.loads(viewer.read_text())["pid"], signal.SIGTERM)
    other = subprocess.run(
        command,
        shell=True,
        input=json.dumps({"prompt": "hi", "cwd": str(repo)}),
        capture_output=True,
        text=True,
        cwd=repo,
    )
    assert other.returncode == 0 and other.stdout == ""
