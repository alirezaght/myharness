"""The documented direct-run start keeps the read-only Architect's AL commands working (#195, #202).

The read-only guard refuses `--session` (it could name another run), so the Architect's `inbox
put`, `progress` and `ask --blocking` must resolve the conversation's own run. That holds only when
the supervisor starts the run the documented way, without `--session`: the launcher mints the run
and binds it to the conversation. These commands go through the real launcher child with a native
conversation id and no session, exactly as the Architect's guarded commands do."""
import json
import os
import re
import subprocess
from pathlib import Path

import pytest

import al_native_sessions as N
import al_store

SKILL = Path(__file__).resolve().parents[1] / "SKILL.md"
GUARD = Path(__file__).resolve().parents[1] / "scripts/al_readonly_guard.py"
SPEC = "Verify the planning Architect hands its report back through the inbox without retyping."
LAUNCHER = []


@pytest.fixture(autouse=True)
def _launcher(launcher):
    LAUNCHER[:] = [launcher]
    yield
    LAUNCHER.clear()


def native(repo, *args, stdin=None, conversation="conversation"):
    """One command as the conversation runs it: no --session, the launcher resolves the run."""
    env = {**os.environ, "CLAUDE_SESSION_ID": conversation, "AL_RUNTIME_DIR": str(al_store.RUNTIME_DIR)}
    argv = LAUNCHER[0].child_argv(Path(repo), None, args[:1] == ("start",), args, implicit=True)
    return subprocess.run(argv, cwd=repo, env=env, capture_output=True, text=True, input=stdin)


def raw(sid):
    """The run state as stored (read without a launcher context)."""
    return json.loads(al_store.state_path(sid).read_bytes())


def ok(result):
    assert result.returncode == 0, result.stdout + result.stderr
    return result


def test_the_documented_start_names_no_session():
    text = SKILL.read_text()
    state = re.search(r'^STATE=\((.*)\)$', text, re.M).group(1)
    assert "--session" not in state and "--platform claude" in state


def test_the_documented_start_keeps_the_architects_inbox_progress_and_blocking_ask(repo, tmp_path, monkeypatch):
    from hook_regression_helpers import manifest_for
    ok(native(repo, "start", "--spec", SPEC))
    sid = N.active("conversation")
    state = raw(sid)
    # The run is bound to the conversation: the Architect's session-less commands reach it.
    assert state["native_conversation_id"] == "conversation"
    ok(native(repo, "spec-gate", "SPEC_READY"))
    ok(native(repo, "classify", "STANDARD", "--designer", "no", "--implementers", "al-engineer"))
    manifest = tmp_path / "gates.json"
    manifest.write_text(json.dumps(manifest_for(json.loads(ok(native(repo, "show")).stdout), repo, ("svc/app.py",))))
    ok(native(repo, "gates", "plan", "--file", str(manifest)))
    ok(native(repo, "gates", "run", "--stage", "base"))
    packet = json.loads(ok(native(repo, "planning", "packet")).stdout)
    attempt = packet["content"]["attempt"]["attempt_id"]
    from launcher_context import _reports
    report = json.dumps(_reports().report_for(packet))
    # The Architect's three commands, session-less as the guard requires.
    ok(native(repo, "inbox", "put", "--attempt", attempt, "--role", "al-architect", stdin=report))
    ok(native(repo, "progress", "--note", "read the packet", "--role", "al-architect"))
    ok(native(repo, "ask", "--blocking", "--question", "Is zero a valid quantity?", "--role", "al-architect"))
    st = raw(sid)
    assert st["inbox"][attempt]["role"] == "al-architect"
    assert [q["question"] for q in st["agent_questions"]] == ["Is zero a valid quantity?"]
    ok(native(repo, "planning", "report", "--from-inbox"))
    # The step driver gives this run's Architect the inbox (not capture), with no session.
    import al_step
    assert al_step._inbox_available(st)
    # The verifier's disposable HOME is under a temporary directory, where the guard
    # rightly rejects any launcher. Model the installed plugin layout for the command
    # rendering and hook decision only. The native run above used the real test pin.
    home = Path("/nonexistent-al-home")
    plugin = home / ".local/state/myharness-plugin/1.2.3"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("AL_DISTRIBUTION_STATE", str(plugin / "registry"))
    monkeypatch.delenv("HARNESS_ALCTL", raising=False)
    command = al_step.inbox_command(st, sid, attempt, "al-architect")
    assert "--session" not in command
    # And the guard admits exactly that command for the Architect.
    guarded = subprocess.run(["python3", str(GUARD)], text=True, capture_output=True, timeout=10,
                             input=json.dumps({"tool_name": "Bash", "agent_type": "al-architect", "cwd": str(repo),
                                               "tool_input": {"command": command + "\n{}\nAL_RESULT"}}),
                             env={**os.environ, "CLAUDE_PROJECT_DIR": str(repo)})
    assert guarded.returncode == 0, guarded.stdout
    output = json.loads(guarded.stdout)["hookSpecificOutput"]
    assert "permissionDecision" not in output
    assert str(plugin / "bin/alctl") + " run " in output["updatedInput"]["command"]
    assert output["updatedInput"]["command"].endswith(command.split(" run ", 1)[1] + "\n{}\nAL_RESULT")


def test_an_explicit_session_start_is_not_the_conversations_run(repo):
    # Why the documented start names no session: an explicit run is not bound to the conversation,
    # so the Architect's session-less commands could not reach it.
    argv = LAUNCHER[0].child_argv(Path(repo), "explicit-run", True, ("start", "--spec", SPEC))
    env = {**os.environ, "CLAUDE_SESSION_ID": "conversation", "AL_RUNTIME_DIR": str(al_store.RUNTIME_DIR)}
    ok(subprocess.run(argv, cwd=repo, env=env, capture_output=True, text=True))
    assert raw("explicit-run")["native_conversation_id"] is None and not N.active("conversation")
    import al_step
    assert not al_step._inbox_available(raw("explicit-run"))
    assert native(repo, "progress", "--note", "x", "--role", "al-architect").returncode != 0
