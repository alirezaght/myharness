"""Marketplace updates must preserve in-flight host commands and review policies."""

import json
import runpy
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "plugins/myharness/scripts/light.py"


@pytest.fixture
def installed(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    source = home / "marketplace/0.1.1"
    files = {
        ".claude-plugin/plugin.json": json.dumps({"version": "0.1.1"}),
        "scripts/alctl": "import sys; print('original', *sys.argv[1:])",
        "vendor/al/codex/skills/al/SKILL.md": "original skill",
        "vendor/al/codex/agents/al-architect.toml": "original architect",
        "agents/al-engineer.md": "original Claude Engineer",
    }
    for name, body in files.items():
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
    api = runpy.run_path(str(SCRIPT))
    monkeypatch.setitem(api["host_plugin"].__globals__, "PLUGIN", source)
    return api, source


def test_handoff_after_marketplace_eviction(installed, tmp_path, monkeypatch):
    api, source = installed
    monkeypatch.setattr("shutil.which", lambda name: name)
    root = tmp_path / "project"
    root.mkdir()
    launcher = api["step_launcher"]("codex", root, "original-session")
    claude = api["native_host"]("claude", root)
    codex = api["native_host"]("codex", root, "original-session")
    source.rename(source.with_name("evicted"))
    assert api["step_launcher"]("codex", root, "original-session") == launcher
    outcome = subprocess.check_output(launcher, text=True)
    assert "--session original-session --existing-run" in outcome
    assert outcome.startswith("original run")
    assert (claude.plugin / "agents/al-engineer.md").read_text() == "original Claude Engineer"
    skill, role = codex._policy_paths({"agent": "al-architect"})
    assert [skill.read_text(), role.read_text()] == ["original skill", "original architect"]


def test_fresh_process_rejects_changed_retained_host(installed):
    api, source = installed
    retain = api["retained_plugin"]
    target = retain(source)
    (target / "scripts/alctl").write_text("wrong issuer")
    retain.cache_clear()
    for entry in (target, source):
        with pytest.raises(ValueError, match="payload changed"):
            retain(entry)


def test_refuse_linked_policy(installed, tmp_path):
    api, source = installed
    (source / "agents/foreign").symlink_to(tmp_path / "outside")
    with pytest.raises(ValueError, match="nonregular"):
        api["retained_plugin"](source)


def test_recovery_verifies_tree_before_loading_driver(installed):
    api, source = installed
    driver = source / "scripts/light.py"
    driver.write_text("print('original protected host')\n")
    target = api["retained_plugin"](source)
    source.rename(source.with_name("evicted"))
    command = [
        sys.executable,
        "-I",
        "-B",
        str(SCRIPT.with_name("host_payload.py")),
        "0.1.1",
        target.name,
        "light",
    ]
    assert subprocess.check_output(command, text=True).strip() == "original protected host"
    cache = target / "scripts/__pycache__"
    cache.mkdir()
    (cache / "light.pyc").write_bytes(b"unexpected")
    refused = subprocess.run(command, capture_output=True, text=True)
    assert refused.returncode and not refused.stdout and "cached bytecode" in refused.stderr
    (cache / "light.pyc").unlink()
    cache.rmdir()
    (target / ".claude-plugin/plugin.json").write_text('{"version":"9.9.9"}')
    api["retained_plugin"].cache_clear()
    with pytest.raises(ValueError, match="payload changed"):
        api["retained_plugin"](target)


def test_native_session_hook_preserves_recoverable_payload(installed, monkeypatch, tmp_path):
    api, source = installed
    (source / "scripts/bridge.py").write_bytes(SCRIPT.with_name("bridge.py").read_bytes())
    (source / "scripts/native_events.py").write_text(
        "def notice(repo, host): return 'confirmed native checkpoint'\n"
    )
    marker = Path.home() / ".local/state/myharness-bridge/plugin-only"
    marker.parent.mkdir(parents=True)
    marker.touch()
    monkeypatch.setenv("MYHARNESS_NATIVE_TASK", "inventory")
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    target = api["retained_plugin"](source)
    reply = subprocess.check_output(
        [sys.executable, str(target / "scripts/bridge.py"), "hook", "--host", "codex"],
        cwd=tmp_path,
        text=True,
    )
    assert "confirmed native checkpoint" in reply
    api["retained_plugin"].cache_clear()
    assert api["retained_plugin"](target) == target
