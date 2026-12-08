"""The plugin is the request path and nothing else: one skill per host, one prompt hook, the
launcher, and the vendored Harness package, all current with the source tree."""

import json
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
        "codex-skills/harness/SKILL.md",
        "hooks/codex-hooks.json",
        "hooks/hooks.json",
        "hooks/progress.tsx",  # the live progress card (#318)
        "scripts/harness",
        "scripts/intake.py",
        "skills/harness/SKILL.md",
        "tests/progress.test.tsx",
        "types/index.d.ts",
    ]
    for manifest in (".claude-plugin/plugin.json", ".codex-plugin/plugin.json"):
        assert "mcpServers" not in json.loads((PLUGIN / manifest).read_text())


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
    done = subprocess.run(
        command, shell=True, input=event, capture_output=True, text=True, cwd=repo
    )
    assert done.returncode == 0
    note = json.loads(done.stdout)["hookSpecificOutput"]["additionalContext"]
    task = note.rsplit(" ", 1)[1].rstrip(".")
    status = subprocess.run(
        [sys.executable, str(PLUGIN / "scripts/harness"), "status", task],
        cwd=repo,
        capture_output=True,
        text=True,
    )
    assert json.loads(status.stdout) == {"task": task, "status": "new"}
    other = subprocess.run(
        command,
        shell=True,
        input=json.dumps({"prompt": "hi", "cwd": str(repo)}),
        capture_output=True,
        text=True,
        cwd=repo,
    )
    assert other.returncode == 0 and other.stdout == ""
