"""LIGHT hosts only submit results from native named invocations."""

import json
import runpy
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "plugins/myharness/scripts/light.py"


@pytest.fixture
def host(tmp_path):
    module = runpy.run_path(str(SCRIPT))
    return module["ClaudeHost"]("claude", tmp_path), module["HostStop"]


def dispatch(root, number, stage, role, **fields):
    prefix = root / f"D{number}"
    return {
        "stop": "DISPATCH",
        "dispatches": [
            {
                "id": prefix.name,
                "stage": stage,
                "role": role,
                "agent": role,
                "prompt": str(prefix.with_name(prefix.name + "-prompt.md")),
                "result": str(prefix.with_name(prefix.name + "-result.json")),
                "route": "light",
                **fields,
            }
        ],
    }


def test_named_writer_and_fresh_readonly_reviewer(host, tmp_path, monkeypatch):
    from al_step_host import drive_light

    launcher, _ = host
    first = dispatch(tmp_path, 1, "writer", "al-engineer")
    second = dispatch(tmp_path, 2, "review-light", "al-architect", fresh=True)
    launched = []

    def complete(argv, **kwargs):
        agent = argv[argv.index("--agent") + 1]
        tools = argv[argv.index("--tools") + 1].split(",")
        sid = argv[argv.index("--session-id") + 1]
        launched.append((agent, sid))
        if agent.endswith("al-architect"):
            assert tools == ["Read", "Glob", "Grep"]
        return subprocess.CompletedProcess(
            argv,
            0,
            json.dumps(
                {
                    "session_id": sid,
                    "result": '{"status":"APPROVED"}',
                    "usage": {"input_tokens": 25},
                    "is_error": False,
                }
            ),
            "",
        )

    def step(argv):
        if argv[1] == "D1":
            assert argv == ["--dispatch", "D1", "--agent-id", launched[0][1]]
            return second
        assert argv[3] == launched[1][1] != launched[0][1]
        assert json.loads(Path(argv[-1]).read_text()) == {"status": "APPROVED"}
        return {"stop": "DONE", "outcome": "approved"}

    monkeypatch.setattr(subprocess, "run", complete)
    assert drive_light(step, launcher.complete, first)["outcome"] == "approved"
    assert [agent for agent, _ in launched] == ["myharness:al-engineer", "myharness:al-architect"]
    assert (
        json.loads((tmp_path / "D2-claude-result.json").read_text())["usage"]["input_tokens"] == 25
    )


@pytest.mark.parametrize("interrupt", [False, True])
def test_failure_never_submits_or_relaunches(host, tmp_path, monkeypatch, interrupt):
    launcher, stop = host
    issued = dispatch(tmp_path, 1, "review-light", "al-architect")["dispatches"][0]
    calls = []

    def complete(argv, **kwargs):
        calls.append(argv)
        if interrupt:
            raise OSError("interrupted")
        sid = argv[argv.index("--session-id") + 1]
        return subprocess.CompletedProcess(
            argv,
            0,
            json.dumps(
                {
                    "session_id": sid,
                    "permission_denials": ["Read"],
                }
            ),
            "",
        )

    monkeypatch.setattr(subprocess, "run", complete)
    with pytest.raises(OSError if interrupt else stop):
        launcher.complete(issued)
    assert not Path(issued["result"]).exists()
    with pytest.raises(stop, match="interrupted or is active"):
        launcher.complete(issued)
    assert len(calls) == 1


def test_host_refuses_a_preexisting_writer_result(host, tmp_path, monkeypatch):
    launcher, stop = host
    issued = dispatch(tmp_path, 1, "writer", "al-engineer")["dispatches"][0]
    Path(issued["result"]).write_text("{}")
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: pytest.fail("unexpected launch"))
    with pytest.raises(stop, match="already exists"):
        launcher.complete(issued)


def test_codex_worktree_can_read_sibling_native_sessions_but_cannot_overlap_them(
    tmp_path, monkeypatch
):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    from codex_light_host import CodexDeliveryError, CodexHost

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    native_home = tmp_path / ".codex"
    monkeypatch.setenv("CODEX_HOME", str(native_home))
    workspace = native_home / "worktrees" / "repo"
    assert (
        CodexHost("codex", workspace, SCRIPT.parents[1], str).sessions == native_home / "sessions"
    )
    for overlapping in (native_home, native_home / "sessions" / "repo"):
        with pytest.raises(CodexDeliveryError, match="independent native home"):
            CodexHost("codex", overlapping, SCRIPT.parents[1], str)


def test_codex_native_receipt_checks_parent_role_sandbox_and_prompt(tmp_path, monkeypatch):
    from uuid import uuid4

    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    from codex_light_host import CodexDeliveryError, native_receipt, verify_launcher

    parent, child = str(uuid4()), str(uuid4())
    native_dir = tmp_path / "sessions/2026/11/30"
    native_dir.mkdir(parents=True)
    root = tmp_path / "repo"
    prompt = root / "D2-prompt.md"
    root.mkdir()
    prompt.write_text("# AL dispatch D2")
    other = root / "other.md"
    other.write_text("# Wrong dispatch")
    profile = {
        "model": "gpt-6.2-astra",
        "model_reasoning_effort": "medium",
        "sandbox_mode": "read-only",
    }

    def write(identifier, rows):
        (native_dir / (identifier + ".jsonl")).with_name(
            "rollout-" + identifier + ".jsonl"
        ).write_text(
            "".join(json.dumps({"type": kind, "payload": value}) + "\n" for kind, value in rows)
        )

    spawn = {
        "type": "function_call",
        "namespace": "collaboration",
        "name": "spawn_agent",
        "arguments": json.dumps(
            {
                "agent_type": "al-architect",
                "fork_turns": "none",
                "model": "gpt-6.2-astra",
                "reasoning_effort": "medium",
            }
        ),
    }
    header = (
        "session_meta",
        {"id": parent, "session_id": parent, "source": "exec", "cwd": str(root)},
    )
    write(parent, [header, ("response_item", spawn)])
    verify_launcher(tmp_path / "sessions", parent, "al-architect", root, profile)
    write(parent, [header, ("response_item", spawn), ("response_item", spawn)])
    with pytest.raises(CodexDeliveryError, match="exactly one"):
        verify_launcher(tmp_path / "sessions", parent, "al-architect", root, profile)

    followup = {
        "type": "function_call",
        "namespace": "collaboration",
        "name": "followup_task",
        "arguments": json.dumps({"target": "/root/architect"}),
    }
    write(parent, [header, ("response_item", spawn), ("response_item", followup)])
    verify_launcher(
        tmp_path / "sessions",
        parent,
        "al-architect",
        root,
        profile,
        offset=2,
        followup_target="/root/architect",
    )
    with pytest.raises(CodexDeliveryError, match="authorized warm role"):
        verify_launcher(
            tmp_path / "sessions",
            parent,
            "al-architect",
            root,
            profile,
            offset=2,
            followup_target="/root/different",
        )

    child_header = (
        "session_meta",
        {
            "id": child,
            "session_id": parent,
            "cwd": str(root),
            "parent_thread_id": parent,
            "agent_role": "al-architect",
            "source": {
                "subagent": {
                    "thread_spawn": {
                        "parent_thread_id": parent,
                        "agent_role": "al-architect",
                        "depth": 1,
                    }
                }
            },
        },
    )
    turn = {"model": "gpt-6.2-astra", "effort": "medium", "sandbox_policy": {"type": "read-only"}}
    read = (
        "response_item",
        {
            "type": "custom_tool_call",
            "input": "read " + str(prompt),
            "name": "exec",
            "call_id": "read",
        },
    )
    output = (
        "response_item",
        {
            "type": "custom_tool_call_output",
            "call_id": "read",
            "output": '{"exit_code":0,"output":"# AL dispatch D2"}',
        },
    )
    done = ("event_msg", {"type": "task_complete", "last_agent_message": '{"status":"APPROVED"}'})
    write(child, [child_header, ("turn_context", turn), read, output, done])
    assert native_receipt(
        tmp_path / "sessions", parent, child, "al-architect", root, profile, prompt
    )[0] == ('{"status":"APPROVED"}')
    with pytest.raises(CodexDeliveryError, match="issued dispatch path"):
        native_receipt(tmp_path / "sessions", parent, child, "al-architect", root, profile, other)
    write(child, [child_header, ("turn_context", turn), done, read, output])
    with pytest.raises(CodexDeliveryError, match="completion was not recorded after"):
        native_receipt(tmp_path / "sessions", parent, child, "al-architect", root, profile, prompt)
    import hashlib

    from codex_light_host import CodexHost

    issued = dispatch(root, 2, "review-light", "al-architect", fresh=True)["dispatches"][0]
    host = CodexHost("codex", root, SCRIPT.parents[1], lambda text: text)
    host.sessions = tmp_path / "sessions"
    (root / "D2-codex-launch.json").write_text(
        json.dumps(
            {
                "dispatch": "D2",
                "agent_type": "al-architect",
                "started_at": 0.0,
                "prompt_sha256": hashlib.sha256(prompt.read_bytes()).hexdigest(),
            }
        )
    )
    stdout = root / "D2-codex-launch.jsonl"
    started = {"type": "thread.started", "thread_id": parent}
    completed = {"type": "turn.completed", "usage": {"input_tokens": 25}}

    def logs(*rows):
        stdout.write_text("".join(json.dumps(row) + "\n" for row in rows))

    def no_spawn(*args, **kwargs):
        pytest.fail("recovery must not start a provider process")

    write(parent, [header, ("response_item", spawn)])
    write(child, [child_header, ("turn_context", turn), read, output, done])
    monkeypatch.setattr(subprocess, "run", no_spawn)
    logs(started, {"type": "turn.failed"})
    with pytest.raises(CodexDeliveryError, match="successful native launcher completion"):
        host.complete(issued, recover=True)
    logs(started, completed)
    exit_file = root / "D2-codex-launch.exit"
    exit_file.write_text("1")
    with pytest.raises(CodexDeliveryError, match="exited unsuccessfully"):
        host.complete(issued, recover=True)
    exit_file.unlink()
    delivery = child, issued["result"]
    assert host.complete(issued, recover=True) == delivery
    assert host.complete(issued, recover=True) == delivery
    Path(issued["result"]).write_text('{"status":"UNAUTHENTICATED"}')
    with pytest.raises(CodexDeliveryError, match="conflicts with native completion"):
        host.complete(issued, recover=True)

    turn["sandbox_policy"] = {"type": "workspace-write"}
    write(child, [child_header, ("turn_context", turn), read, output, done])
    with pytest.raises(CodexDeliveryError, match="model, effort or sandbox"):
        native_receipt(tmp_path / "sessions", parent, child, "al-architect", root, profile, prompt)


def test_codex_timeout_keeps_launch_journal_and_refuses_duplicate(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    from codex_light_host import CodexDeliveryError, CodexHost

    issued = dispatch(tmp_path, 1, "writer", "al-engineer")["dispatches"][0]
    Path(issued["prompt"]).write_text("# AL dispatch D1")
    host = CodexHost("codex", tmp_path, SCRIPT.parents[1], lambda text: text)
    launches = []

    def interrupted(argv, **kwargs):
        launches.append(argv)
        assert kwargs["timeout"] == 900
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", interrupted)
    with pytest.raises(CodexDeliveryError, match="timed out"):
        host.complete(issued)
    with pytest.raises(CodexDeliveryError, match="prior launch"):
        host.complete(issued)
    assert len(launches) == 1
    assert (tmp_path / "D1-codex-launch.json").is_file()
    assert not Path(issued["result"]).exists()
