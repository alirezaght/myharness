"""The self-contained myharness plugin is generated, runs AL from its own copy, keeps guards (#177).

The generated parts are compared with the source tree they come from; the `alctl` wrapper is run
from a copy of the plugin outside any Git repository (as Claude Code installs it) in a throwaway
HOME; the Architect role guard is run as Claude Code runs a PreToolUse hook.
"""

import difflib
import hashlib
import importlib.util
import json
import os
import runpy
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/myharness"
BUILD = ROOT / "scripts/build_plugin.py"
AL = ROOT / "al"
GUARD = PLUGIN / "scripts/role_guard.py"
SOURCE_GUARD = AL / "claude/skills/al/scripts/al_readonly_guard.py"


def load_build():
    spec = importlib.util.spec_from_file_location("build_plugin_under_test", BUILD)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def closure():
    sys.path.insert(0, str(AL))
    try:
        from installer.validator_origin import closure_paths
    finally:
        sys.path.remove(str(AL))
    return closure_paths(AL)


def plugin_version():
    return json.loads((PLUGIN / ".claude-plugin/plugin.json").read_text())["version"]


@pytest.fixture
def plugin_copy(tmp_path):
    """The plugin as Claude Code installs it: only the plugin directory, outside any repository."""
    target = tmp_path / "cache/myharness"
    shutil.copytree(PLUGIN, target, symlinks=True)
    return target


# --- build reproducibility -------------------------------------------------------------------


def test_committed_plugin_is_what_the_build_generates():
    result = subprocess.run(
        [sys.executable, str(BUILD), "--check"], capture_output=True, text=True, timeout=300
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "plugin up to date (version " + plugin_version() + ")" in result.stdout


def test_hand_edits_to_generated_files_are_detected_and_rebuilt(plugin_copy, monkeypatch):
    build = load_build()
    monkeypatch.setattr(build, "PLUGIN", plugin_copy)
    version = plugin_version()
    assert build.differences(version) == []
    skill = plugin_copy / "skills/al/SKILL.md"
    skill.write_text(skill.read_text().replace("${CLAUDE_PLUGIN_ROOT}/scripts/alctl", "alctl"))
    (plugin_copy / "agents/al-scout.md").unlink()
    (plugin_copy / "vendor/al/installer/extra.py").write_text("print('not generated')\n")
    (plugin_copy / "vendor/al/alctl.py").chmod(0o755)
    problems = build.differences(version)
    assert problems == [
        "missing agents/al-scout.md",
        "differs skills/al/SKILL.md",
        "mode differs vendor/al/alctl.py",
        "unexpected vendor/al/installer/extra.py",
    ]
    assert build.differences("9.9.9") == problems + [
        "version differs .claude-plugin/plugin.json",
        "version differs .codex-plugin/plugin.json",
    ]
    build.write(version)
    assert build.differences(version) == []
    assert not (plugin_copy / "vendor/al/installer/extra.py").exists()
    assert "${CLAUDE_PLUGIN_ROOT}/scripts/alctl" in skill.read_text()


def test_only_tracked_harness_files_are_vendored(tmp_path, monkeypatch):
    repo = tmp_path / "source"
    (repo / "harness/sub").mkdir(parents=True)
    (repo / "harness/__init__.py").write_text("")
    (repo / "harness/sub/tracked.py").write_text("tracked = 1\n")
    git = ["git", "-C", str(repo)]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "harness"], check=True)
    # Untracked files, ignored or not, never reach the plugin.
    (repo / "harness/local_scratch.py").write_text("secret = 'local only'\n")
    (repo / ".gitignore").write_text("*.log\n")
    (repo / "harness/debug.log").write_text("ignored\n")
    build = load_build()
    monkeypatch.setattr(build, "ROOT", repo)
    assert [p.relative_to(repo).as_posix() for p in build.harness_files()] == [
        "harness/__init__.py",
        "harness/sub/tracked.py",
    ]
    # Without a usable Git listing the build refuses instead of vendoring the whole directory.
    monkeypatch.setattr(build, "ROOT", tmp_path / "not-a-repo")
    (tmp_path / "not-a-repo/harness").mkdir(parents=True)
    with pytest.raises(SystemExit, match="tracked harness files"):
        build.harness_files()


# --- generated content -----------------------------------------------------------------------


def test_al_skill_uses_the_plugin_launcher_and_scoped_skill_name():
    source = AL / "claude/skills/al"
    generated = PLUGIN / "skills/al"
    expected = sorted(p.relative_to(source).as_posix() for p in closure() if source in p.parents)
    assert sorted(
        p.relative_to(generated).as_posix() for p in generated.rglob("*") if p.is_file()
    ) == (expected)
    rewritten = 0
    for name in expected:
        text = (generated / name).read_text()
        assert ".local/bin/alctl" not in text and "$HOME/.claude/skills/al" not in text, name
        original = (source / name).read_text()
        if text != original:
            rewritten += 1
            assert name.endswith(".md"), name  # runtime scripts are copied byte for byte
    assert rewritten >= 4
    skill = (generated / "SKILL.md").read_text()
    assert 'STATE=("${CLAUDE_PLUGIN_ROOT}/scripts/alctl" run --repository' in skill
    assert "invoke with /myharness:al <task>" in skill
    workflow = (generated / "reference/workflow.md").read_text()
    assert "usage: /myharness:al <task specification>" in workflow
    assert "${CLAUDE_PLUGIN_ROOT}/skills/al/reference/handoffs.md" in workflow
    assert (generated / "scripts/al_readonly_guard.py").read_bytes() == (SOURCE_GUARD.read_bytes())


def test_harness_skill_runs_the_plugin_wrapper():
    text = (PLUGIN / "skills/harness/SKILL.md").read_text()
    assert text.startswith("---\nname: harness\n")
    assert "uv run" not in text and "python -m harness" not in text
    assert '`${CLAUDE_PLUGIN_ROOT}/scripts/harness start "$ARGUMENTS"`' in text
    assert "`${CLAUDE_PLUGIN_ROOT}/scripts/harness dashboard <task id>`" in text
    assert "`${CLAUDE_PLUGIN_ROOT}/scripts/harness diagram comments <id>`" in text
    assert "`${CLAUDE_PLUGIN_ROOT}/scripts/harness diagram show <id>`" in text
    assert "`${CLAUDE_PLUGIN_ROOT}/scripts/harness execution status`" in text


def test_agents_lose_only_their_hooks_block():
    sources = sorted((AL / "claude/agents").glob("al-*.md"))
    assert sorted(p.name for p in (PLUGIN / "agents").iterdir()) == [p.name for p in sources]
    stripped = 0
    for source in sources:
        before = source.read_text().splitlines(keepends=True)
        after = (PLUGIN / "agents" / source.name).read_text().splitlines(keepends=True)
        end = before.index("---\n", 1)
        removed = []
        matcher = difflib.SequenceMatcher(a=before, b=after, autojunk=False)
        for tag, i1, i2, _, _ in matcher.get_opcodes():
            assert tag in ("equal", "delete"), source.name
            if tag == "delete":
                assert 0 < i1 and i2 <= end, source.name  # only inside the frontmatter
                removed.extend(before[i1:i2])
        assert not any(line.startswith("hooks:") for line in after[: after.index("---\n", 1)])
        if removed:
            stripped += 1
            assert removed[0] == "hooks:\n"
            assert all(line.startswith(" ") for line in removed[1:]), source.name
            assert any("al_readonly_guard.py" in line for line in removed)
    assert stripped == 2  # the Architect and its fallback


def test_vendored_al_is_exactly_the_bootstrap_closure():
    vendor = PLUGIN / "vendor/al"
    expected = {p.relative_to(AL).as_posix(): p.read_bytes() for p in closure()}
    present = {
        p.relative_to(vendor).as_posix(): p.read_bytes() for p in vendor.rglob("*") if p.is_file()
    }
    assert set(present) == set(expected)
    assert present == expected


def test_vendored_harness_is_the_package():
    vendor = PLUGIN / "vendor/harness/harness"
    for name in ("cli.py", "execution.py", "dashboard/launch.py", "migrations/0001_tasks.sql"):
        assert (vendor / name).read_bytes() == (ROOT / "harness" / name).read_bytes()
    assert not list(vendor.rglob("__pycache__"))


def test_repository_hook_can_load_review_handoff_from_installed_plugin(plugin_copy, tmp_path):
    adapter = plugin_copy / "vendor/review/verification_review_handoff.py"
    assert adapter.read_bytes() == (AL / "verification_review_handoff.py").read_bytes()
    review = runpy.run_path(str(adapter))["review"]
    snapshot = tmp_path / "candidate"
    snapshot.mkdir()
    prompt = "Review both sides of the interface.\n" * 140
    fragments = []

    def inspect(request, cwd):
        assert len(request) <= 1500
        assert cwd == snapshot.parent
        if "starting at character " in request:
            fragments.append(request.split(":\n", 1)[1])
            return {"status": "complete", "artifact_receipt": None, "findings": []}
        assert "".join(fragments) == prompt
        assert len(fragments) > 1 and "cross-part" in request
        nonce = request.split("ASCII nonce ", 1)[1].split(",", 1)[0].encode("ascii")
        artifact = next(cwd.glob("review-input-*/full-input.txt"))
        digest = hashlib.sha256(
            nonce + artifact.read_bytes() + artifact.with_name("findings.json").read_bytes()
        )
        return {
            "status": "complete",
            "artifact_receipt": digest.hexdigest(),
            "findings": [{"finding": "cross-file contract mismatch"}],
        }

    with pytest.raises(ValueError, match="completion-aware"):
        review(prompt, snapshot, 1500, lambda *_: [])
    assert review(prompt, snapshot, 1500, pytest.fail, inspect=inspect) == [
        {"finding": "cross-file contract mismatch"}
    ]


def test_plugin_ships_no_bin_directory_or_symlinks():
    assert not (PLUGIN / "bin").exists()
    assert not [p for p in PLUGIN.rglob("*") if p.is_symlink()]
    for wrapper in ("alctl", "harness", "role_guard.py"):
        assert os.access(PLUGIN / "scripts" / wrapper, os.X_OK), wrapper


# --- the alctl and harness wrappers ----------------------------------------------------------


def run_wrapper(path, *args, home, extra=None, timeout=180):
    # As a user's session runs it: no test-suite registry override, so the launcher's default
    # state root would be the global registry under HOME unless the wrapper redirects it.
    inherited = {k: v for k, v in os.environ.items() if k != "AL_DISTRIBUTION_STATE"}
    return subprocess.run(
        [str(path), *args],
        env=dict(inherited, HOME=str(home), **(extra or {})),
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def test_alctl_wrapper_bootstraps_a_private_launcher_once(plugin_copy, tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    wrapper = plugin_copy / "scripts/alctl"
    version = plugin_version()
    state = home / ".local/state/myharness-plugin" / version
    launcher = state / "bin/alctl"
    # A user's global registry (the launcher's default state root) holding one installation.
    registry = home / ".local/state/al-distribution/registry"
    registry.mkdir(parents=True)
    seeded = {
        "schema_version": 1,
        "target": str(home / "global-project/.claude/skills/al"),
        "platform": "claude",
    }
    (registry / "global.json").write_text(json.dumps(seeded))
    global_before = sorted(p.relative_to(home) for p in registry.parent.rglob("*"))

    first = run_wrapper(wrapper, "--version", home=home)
    assert first.returncode == 0, first.stderr
    assert first.stdout.strip() == (
        "alctl (myharness plugin) " + version + "; launcher " + str(launcher)
    )
    record = json.loads((state / "bootstrap.json").read_text())
    stamp = launcher.stat().st_mtime_ns

    again = run_wrapper(wrapper, "--help", home=home)
    assert again.returncode == 0 and again.stdout.startswith("usage: alctl"), again.stderr
    assert launcher.stat().st_mtime_ns == stamp  # reused, not bootstrapped again
    assert json.loads((state / "bootstrap.json").read_text()) == record
    listed = run_wrapper(wrapper, "list", "--json", home=home)
    # Plugin commands use the private registry: the global one is never seen or listed.
    assert json.loads(listed.stdout) == {"installations": [], "legacy": []}, listed.stderr
    # The global launcher is never created and the global registry is never touched.
    assert not (home / ".local/bin").exists()
    assert sorted(p.relative_to(home) for p in registry.parent.rglob("*")) == global_before
    assert json.loads((registry / "global.json").read_text()) == seeded

    # Other vendored content (a different plugin build) bootstraps again.
    reference = plugin_copy / "vendor/al/claude/skills/al/reference/routing.md"
    def rotate_then_launch(path, argv, environment):
        reference.write_text(reference.read_text() + "\n")
        ensured = run_wrapper(wrapper, home=home, extra={"MYHARNESS_ALCTL_ENSURE_ONLY": "1"})
        assert ensured.returncode == 0 and ensured.stdout.strip() == str(launcher), ensured.stderr
        # The second host has published its launcher between selection and exec.
        assert hashlib.sha256(launcher.read_bytes()).hexdigest() != record["launcher_sha256"]
        assert hashlib.sha256(Path(path).read_bytes()).hexdigest() == record["launcher_sha256"]
        result = subprocess.run(argv, env=environment, capture_output=True, text=True, timeout=180)
        assert result.returncode == 0 and result.stdout.startswith("usage: alctl"), result.stderr
        raise SystemExit(0)

    with monkeypatch.context() as selecting:
        selecting.setenv("HOME", str(home))
        selecting.setattr(os, "execve", rotate_then_launch)
        with pytest.raises(SystemExit) as launched:
            runpy.run_path(str(wrapper))["main"](["--help"])
        assert launched.value.code == 0
    changed = json.loads((state / "bootstrap.json").read_text())
    assert changed["vendored_digest"] != record["vendored_digest"]

    # Two host builds of one version alternate. Returning to the original build must
    # use its own verified snapshot even after the public launcher pointed elsewhere.
    reference.write_text(reference.read_text().removesuffix("\n"))
    restored = run_wrapper(wrapper, "--help", home=home)
    assert restored.returncode == 0 and restored.stdout.startswith("usage: alctl"), restored.stderr
    assert json.loads((state / "bootstrap.json").read_text())["vendored_digest"] == record["vendored_digest"]


def test_alctl_wrapper_refuses_a_modified_launcher(plugin_copy, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    wrapper = plugin_copy / "scripts/alctl"
    assert run_wrapper(wrapper, "--version", home=home).returncode == 0
    launcher = home / ".local/state/myharness-plugin" / plugin_version() / "bin/alctl"
    check = {"MYHARNESS_ALCTL_CHECK_ONLY": "1"}
    intact = run_wrapper(wrapper, home=home, extra=check)
    assert (intact.returncode, intact.stdout.strip()) == (0, str(launcher)), intact.stderr
    launcher.write_text(launcher.read_text() + "# edited\n")
    edited = launcher.read_bytes()
    # #296: the status check reports the broken anchor and bootstraps nothing.
    broken = run_wrapper(wrapper, home=home, extra=check)
    assert broken.returncode == 1 and "anchor is not intact" in broken.stdout
    assert launcher.read_bytes() == edited
    result = run_wrapper(wrapper, "--version", home=home)
    assert result.returncode != 0
    assert "bootstrap of the plugin's AL failed" in result.stderr
    assert "modified CLI launcher" in result.stderr


def test_harness_wrapper_runs_the_vendored_package(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    result = run_wrapper(PLUGIN / "scripts/harness", "--help", home=home)
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("usage: harness")
    refused = run_wrapper(PLUGIN / "scripts/harness", "-m", "os", home=home)
    assert refused.returncode == 2


@pytest.mark.skipif(
    not Path("/usr/bin/python3").is_file()
    or subprocess.run(
        ["/usr/bin/python3", "-c", "import sys;sys.exit(sys.version_info[:2] >= (3, 13))"]
    ).returncode,
    reason="needs a stock Python older than 3.13",
)
def test_harness_wrapper_names_the_remedy_without_python_313(tmp_path):
    result = subprocess.run(
        ["/usr/bin/python3", str(PLUGIN / "scripts/harness"), "--help"],
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 3
    assert "Harness needs Python 3.13" in result.stderr and "AL still works" in result.stderr


# --- the Architect role guard ----------------------------------------------------------------


def guard(payload, script=GUARD):
    raw = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run(
        [sys.executable, str(script)], input=raw, capture_output=True, text=True, timeout=60
    )


def bash(command, agent=None, **extra):
    value = {"hook_event_name": "PreToolUse", "tool_name": "Bash"}
    if isinstance(agent, str) and agent.rsplit(":", 1)[-1] in {
        "al-architect",
        "al-architect-fallback",
    }:
        command = "/usr/bin/false && " + command
    value["tool_input"] = {"command": command}
    if agent is not None:
        value["agent_type"] = agent
    value.update(extra)
    return value


ARCHITECTS = (
    "myharness:al-architect",
    "al-architect",
    "myharness:al-architect-fallback",
    "al-architect-fallback",
    # Any scope: the role is the agent name's final `:` component.
    "other-plugin:al-architect",
    "org:myharness:al-architect-fallback",
)


@pytest.mark.parametrize("agent", ARCHITECTS)
def test_architect_mutations_are_denied_as_the_readonly_guard_denies(agent):
    for command in ("rm -rf build", "echo x > notes.txt", "python3 -c 'print(1)'"):
        result = guard(bash(command, agent))
        assert result.returncode == 2, (agent, command)
        decision = json.loads(result.stdout)["hookSpecificOutput"]
        assert decision["permissionDecision"] == "deny"
        direct = guard(bash(command, agent), SOURCE_GUARD)
        assert direct.returncode == 2
        assert decision == json.loads(direct.stdout)["hookSpecificOutput"]
        assert result.stderr.strip() == decision["permissionDecisionReason"]
    for command in ("git status", "git grep -n alctl -- al", "git log --oneline -3"):
        result = guard(bash(command, agent, cwd=str(ROOT)))
        # Admitted git is rewritten (updatedInput) to run without planted programs (#202).
        output = json.loads(result.stdout)["hookSpecificOutput"]
        assert result.returncode == 0 and "permissionDecision" not in output, (agent, command)
        assert "core.fsmonitor=false" in output["updatedInput"]["command"], (agent, command)
    # Reading files is the Read, Grep and Glob tools' job: shell readers are refused (#202).
    for command in ("rg -n alctl al", "wc -l README.md"):
        assert guard(bash(command, agent)).returncode == 2, (agent, command)


def test_other_roles_and_the_main_session_are_not_restricted():
    for agent in (
        None,
        "myharness:al-engineer",
        "al-builder",
        "general-purpose",
        "myharness:al-architect-helper",
        "al-architect:reviewer",
    ):
        result = guard(bash("rm -rf build && echo done > log", agent))
        assert (result.returncode, result.stdout) == (0, ""), agent


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        "",
        json.dumps(["a list"]),
        bash("rm -rf build", 7),
        {"tool_name": "Bash", "tool_input": {"cmd": "rm -rf x"}, "agent_type": "al-architect"},
        bash("ls", "myharness:al-architect", tool_input="ls"),
        bash("ls", "al-architect", tool_input={"command": "ls", "run_in_background": True}),
    ],
)
def test_unreadable_or_garbled_architect_input_is_denied(payload):
    result = guard(payload)
    assert result.returncode == 2
    assert json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_guard_fails_closed_without_the_readonly_guard(plugin_copy):
    (plugin_copy / "skills/al/scripts/al_readonly_guard.py").unlink()
    result = guard(
        bash("git status", "myharness:al-architect"), plugin_copy / GUARD.relative_to(PLUGIN)
    )
    assert result.returncode == 2 and "guard unavailable" in result.stderr


def test_a_crash_while_checking_an_architect_call_denies():
    # Exit 1 is non-blocking for Claude Code: a crash must deny, never let the command run.
    deep = "echo " + "$(" * 500 + "touch pwned" + ")" * 500
    result = guard(bash(deep, "myharness:al-architect"))
    assert result.returncode == 2
    assert json.loads(result.stdout)["hookSpecificOutput"]["permissionDecision"] == "deny"


def test_an_injected_readonly_guard_exception_denies_architect_calls(plugin_copy):
    script = plugin_copy / "skills/al/scripts/al_readonly_guard.py"
    script.write_text("def main():\n    raise RuntimeError('injected guard failure')\n")
    copied = plugin_copy / GUARD.relative_to(PLUGIN)
    result = guard(bash("git status", "myharness:al-architect"), copied)
    assert result.returncode == 2
    decision = json.loads(result.stdout)["hookSpecificOutput"]
    assert decision["permissionDecision"] == "deny"
    assert "could not check" in decision["permissionDecisionReason"]
    assert "RuntimeError" in result.stderr
    # Other agents never reach the read-only guard.
    assert guard(bash("git status", "al-builder"), copied).returncode == 0


def test_the_plugin_guard_admits_only_exact_al_commands_from_the_private_launcher(tmp_path):
    # The plugin's Architect guard carries AL's allowlist and its exact AL grammar (#195).
    import os

    home, repo = "/nonexistent-plugin-home", str(tmp_path)
    launcher = home + "/.local/state/myharness-plugin/0.1.87/bin/alctl"
    run = launcher + " run --repository " + repo + " --platform claude --existing-run -- "
    put = (
        run
        + "inbox put --attempt "
        + "ab" * 12
        + " --role al-architect <<'AL_RESULT'\n{}\nAL_RESULT"
    )
    env = dict(os.environ, HOME=home, CLAUDE_PROJECT_DIR=repo)

    def decide(command):
        return subprocess.run(
            [sys.executable, str(GUARD)],
            input=json.dumps(bash(command, "myharness:al-architect")),
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
        ).returncode

    assert decide(put) == 0 and decide(run + "progress --note done --role al-architect") == 0
    for command in (
        put.replace("--existing-run -- inbox", "--existing-run approved -- inbox"),
        put.replace("--existing-run", "--session other --existing-run"),
        run.replace(" -- ", " approved -- ") + "progress --note x",
        run + "ask --blocking --ans Q1 --te y",
        put.replace(launcher, "'" + launcher + "'"),
        "ksh -c 'touch x'",
        "make",
    ):
        assert decide(command) == 2, command


def test_native_review_registration_guide_is_in_the_distributed_skill():
    source_desktop = ROOT / "harness/skills/harness/desktop.md"
    source_guide = ROOT / "docs/native-ui.md"
    desktop = (PLUGIN / "skills/harness/desktop.md").read_text()
    native = PLUGIN / "skills/harness/native-ui.md"
    source_link = "[native-ui.md](../../../docs/native-ui.md)"
    assert "[native-ui.md](native-ui.md)" in desktop
    assert source_link in source_desktop.read_text()
    assert (
        source_desktop.parent / "../../../docs/native-ui.md"
    ).resolve() == source_guide.resolve()
    assert native.is_file()
    assert "scripts/harness-native-ui-project" in native.read_text()
