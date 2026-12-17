"""The plugin is the request path and nothing else: one skill per host, one prompt hook, the
launcher, and the vendored Harness package, all current with the source tree."""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/myharness"


def test_codex_intake_reports_readable_paths_from_the_actual_marketplace_install(tmp_path):
    repo = tmp_path / "work"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    plugin = tmp_path / "Codex Home/plugins/cache/myharness/myharness/1.2.3"
    shutil.copytree(PLUGIN, plugin)

    def intake(prompt):
        return subprocess.run(
            [sys.executable, str(plugin / "scripts/intake.py"), "--plain"],
            cwd=repo,
            env=dict(os.environ, XDG_STATE_HOME=str(tmp_path / "state")),
            input=json.dumps(dict(prompt=prompt, session_id="codex-test", cwd=str(repo))),
            capture_output=True,
            text=True,
            check=True,
        ).stdout

    assert not intake("hello")
    note = intake("$harness Show invoices")
    skill = plugin.resolve() / "codex-skills/harness/SKILL.md"
    launcher = plugin.resolve() / "scripts/harness"
    assert f"Harness skill: {skill}" in note and skill.is_file()
    assert f"Harness launcher: {launcher}" in note and os.access(launcher, os.X_OK)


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
        "codex-mcp.json",  # the Codex progress widget's server (#318)
        "codex-skills/harness/SKILL.md",
        "commands/harness.toml",  # Gemini CLI native /harness slash command (#330)
        "gemini-extension.json",  # Gemini CLI extension manifest (#320)
        "hooks.json",  # Antigravity native PreInvocation intake hook (#320)
        "hooks/codex-hooks.json",
        "hooks/hooks.json",
        "hooks/progress.tsx",  # the live progress pane, card and status line (#318)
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
        "solution.mjs",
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


def test_claude_code_shows_progress_in_a_pane_the_hooks_module_opens_by_itself():
    # No MCP server for Claude Code: the model was calling the widget's app-only refresh tool and
    # showing raw JSON inline. The hooks module opens a pane and registers the one tool the model
    # may call to show it again.
    manifest = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text())
    assert "mcpServers" not in manifest
    assert not (PLUGIN / "claude-mcp.json").exists() and not (PLUGIN / ".mcp.json").exists()
    module = (PLUGIN / "hooks/progress.tsx").read_text()
    assert "$.ui.open" in module and "component: 'Pane'" in module and "'prompt.submit'" in module
    assert "mcp__myharness__harness_progress" in module
    text = (PLUGIN / "skills/harness/SKILL.md").read_text()
    run = text[text.index("2. **Run.**") : text.index("3. **Report.**")]
    assert "progress pane" in run and "`harness_progress`" in run
    assert "preview_start" not in run and "Live view of this run" not in run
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
        for concept in (
            "first principles",
            "never ask facts the repo settles",
            "design, ownership or boundary trade-off",
            "cost of the status quo",
            "cut alternatives",
        ):
            assert concept in gap, (skill, concept)


def test_skills_relay_the_result_without_investigating():
    # The printed result is complete: the outer session reads no files or diffs and runs no
    # commands, whatever the status.
    for skill in ("skills/harness/SKILL.md", "codex-skills/harness/SKILL.md"):
        text = (PLUGIN / skill).read_text()
        report = " ".join(text[text.index("3. **Report.**") :].split())
        assert "The printed result is complete" in report, skill
        assert "read no files or diffs and run no commands." in report, skill


def test_vendored_package_is_current(tmp_path):
    root = ROOT
    if not (ROOT / ".git").exists():
        # A frozen capture contains the tracked files but has no Git index for the builder.
        root = tmp_path / "checkout"
        shutil.copytree(ROOT / "harness", root / "harness", symlinks=True)
        shutil.copytree(PLUGIN, root / PLUGIN.relative_to(ROOT), symlinks=True)
        (root / "scripts").mkdir()
        shutil.copy2(ROOT / "scripts/build_plugin.py", root / "scripts/build_plugin.py")
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
        subprocess.run(["git", "add", "--force", "--", "harness"], cwd=root, check=True)

    check = subprocess.run(
        [sys.executable, str(root / "scripts/build_plugin.py"), "--check"],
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
        assert "Live view" not in note  # the pane comes from the plugin's hooks module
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


def test_all_host_launchers_reuse_the_interview_task_and_preserve_pending_polls():
    for path in (
        "skills/harness/SKILL.md",
        "codex-skills/harness/SKILL.md",
        "commands/harness.toml",
    ):
        text = (PLUGIN / path).read_text()
        assert "record" in text and "amend <task>" in text
        assert "run <task>" in text and "--spec-file" not in text
        assert "--intake <outcome>" in text and text.count("--plugin-wait") == 2
        assert "wait <task> --plugin-wait" in text
