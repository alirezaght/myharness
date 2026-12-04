"""LIGHT hosts only submit results from native named invocations."""

import json
import runpy
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("plugin_host_home")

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


@pytest.mark.parametrize(
    ("budget_key", "budget"),
    [
        ('"max_output_tokens"', 6500),
        ("max_output_tokens", 6500),
        ('"max_output_tokens"', 10000),
        (None, None),
    ],
)
def test_packaged_skill_read_accepts_safe_wrapper_variants(tmp_path, budget_key, budget):
    import json

    sys_path = str(SCRIPT.parent)
    import sys

    sys.path.insert(0, sys_path)
    try:
        from codex_light_host import is_packaged_al_skill_read
    finally:
        sys.path.remove(sys_path)
    skill = tmp_path / "plugin with space/vendor/al/codex/skills/al/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: al\n")
    command = "cat " + __import__("shlex").quote(str(skill.resolve()))
    args = f"cmd:{json.dumps(command)}"
    if budget_key is not None:
        args += f",{budget_key}:{budget}"
    input_text = f"text(await tools.exec_command({{{args}}}))\n"
    assert is_packaged_al_skill_read(input_text, skill)
    assert not is_packaged_al_skill_read(
        input_text.replace(str(skill.resolve()), "/tmp/unrelated.md"), skill
    )
    assert not is_packaged_al_skill_read(
        input_text.replace("cat ", "cat " + str(skill.resolve()) + "; rm "), skill
    )


def test_native_codex_host_is_bound_to_the_active_protected_session(tmp_path, monkeypatch):
    module = runpy.run_path(str(SCRIPT))
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    monkeypatch.setattr(module["shutil"], "which", lambda platform: platform)
    host = module["native_host"]("codex", tmp_path, "petshop-240-build")
    assert host.session_id == "petshop-240-build"


def test_codex_host_refuses_dispatch_without_existing_session(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    from codex_light_host import CodexDeliveryError, CodexHost

    issued = dispatch(tmp_path, 1, "writer", "al-engineer")["dispatches"][0]
    Path(issued["prompt"]).write_text("# AL dispatch D1")
    host = CodexHost("codex", tmp_path, SCRIPT.parents[1], lambda text: text)
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *_args, **_kwargs: pytest.fail("must not launch without a session"),
    )
    with pytest.raises(CodexDeliveryError, match="existing AL session ID"):
        host.complete(issued)


def test_codex_native_receipt_checks_parent_role_sandbox_and_prompt(tmp_path, monkeypatch):
    from uuid import uuid4

    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    from codex_light_host import (
        CodexDeliveryError,
        expected_al_skill_read,
        native_receipt,
        verify_launcher,
    )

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
                "task_name": "planned-task",
                "agent_type": "al-architect",
                "fork_turns": "none",
            }
        ),
    }
    skill_path = SCRIPT.parents[1] / "vendor/al/codex/skills/al/SKILL.md"
    skill_read = {
        "type": "custom_tool_call",
        "name": "exec",
        "input": expected_al_skill_read(skill_path),
        "call_id": "skill-read",
    }
    skill_read_output = {
        "type": "custom_tool_call_output",
        "call_id": "skill-read",
        "output": [
            {
                "type": "input_text",
                "text": json.dumps(
                    {
                        "exit_code": 0,
                        "output": "---\nname: al\ndescription: Use AL with `$al <task>`.\n",
                    }
                ),
            }
        ],
    }
    list_agents = {
        "type": "function_call",
        "namespace": "collaboration",
        "name": "list_agents",
        "arguments": "{}",
        "call_id": "list-agents",
    }
    list_agents_output = {
        "type": "function_call_output",
        "call_id": "list-agents",
        "output": '{"agents":[{"agent_name":"/root/planned-task","agent_status":"running"}]}',
    }
    wait = {
        "type": "function_call",
        "namespace": "collaboration",
        "name": "wait_agent",
        "arguments": '{"timeout_ms":60000}',
    }
    header = (
        "session_meta",
        {"id": parent, "session_id": parent, "source": "exec", "cwd": str(root)},
    )
    write(
        parent,
        [
            header,
            ("response_item", skill_read),
            ("response_item", skill_read_output),
            ("response_item", spawn),
            ("response_item", list_agents),
            ("response_item", list_agents_output),
            ("response_item", wait),
        ],
    )
    verify_launcher(
        tmp_path / "sessions",
        parent,
        "al-architect",
        root,
        profile,
        skill_path=skill_path,
        role_profile_path=SCRIPT.parents[1] / "vendor/al/codex/agents/al-architect.toml",
    )
    write(
        parent,
        [
            header,
            ("response_item", skill_read),
            ("response_item", skill_read_output),
            ("response_item", spawn),
            ("response_item", list_agents),
            ("response_item", list_agents_output),
            ("response_item", spawn),
        ],
    )
    with pytest.raises(CodexDeliveryError, match="exactly one"):
        verify_launcher(
            tmp_path / "sessions",
            parent,
            "al-architect",
            root,
            profile,
            skill_path=skill_path,
            role_profile_path=SCRIPT.parents[1] / "vendor/al/codex/agents/al-architect.toml",
        )

    wrong_skill_read = dict(
        skill_read,
        input=skill_read["input"].replace(str(skill_path), "/tmp/other.md"),
    )
    write(
        parent,
        [
            header,
            ("response_item", wrong_skill_read),
            ("response_item", skill_read_output),
            ("response_item", spawn),
        ],
    )
    with pytest.raises(CodexDeliveryError, match="read outside the packaged AL skill"):
        verify_launcher(
            tmp_path / "sessions",
            parent,
            "al-architect",
            root,
            profile,
            skill_path=skill_path,
            role_profile_path=SCRIPT.parents[1] / "vendor/al/codex/agents/al-architect.toml",
        )

    wrong_profile_spawn = dict(spawn)
    wrong_arguments = json.loads(spawn["arguments"])
    wrong_arguments["model"] = "gpt-6.2-luna"
    wrong_profile_spawn["arguments"] = json.dumps(wrong_arguments)
    write(
        parent,
        [
            header,
            ("response_item", skill_read),
            ("response_item", skill_read_output),
            ("response_item", wrong_profile_spawn),
        ],
    )
    with pytest.raises(CodexDeliveryError, match="model or effort"):
        verify_launcher(
            tmp_path / "sessions",
            parent,
            "al-architect",
            root,
            profile,
            skill_path=skill_path,
            role_profile_path=SCRIPT.parents[1] / "vendor/al/codex/agents/al-architect.toml",
        )

    expanded_inventory = dict(list_agents, arguments='{"include_completed":true}')
    write(
        parent,
        [
            header,
            ("response_item", skill_read),
            ("response_item", skill_read_output),
            ("response_item", spawn),
            ("response_item", expanded_inventory),
            ("response_item", list_agents_output),
        ],
    )
    with pytest.raises(CodexDeliveryError, match="unsupported agent inventory query"):
        verify_launcher(
            tmp_path / "sessions",
            parent,
            "al-architect",
            root,
            profile,
            skill_path=skill_path,
            role_profile_path=SCRIPT.parents[1] / "vendor/al/codex/agents/al-architect.toml",
        )

    legacy_spawn = dict(spawn)
    legacy_arguments = json.loads(spawn["arguments"])
    legacy_arguments.update(model="gpt-6.2-astra", reasoning_effort="medium")
    legacy_spawn["arguments"] = json.dumps(legacy_arguments)
    write(parent, [header, ("response_item", legacy_spawn)])
    verify_launcher(
        tmp_path / "sessions",
        parent,
        "al-architect",
        root,
        profile,
        skill_path=skill_path,
        role_profile_path=SCRIPT.parents[1] / "vendor/al/codex/agents/al-architect.toml",
        allow_legacy=True,
    )
    legacy_spawn["arguments"] = spawn["arguments"]
    write(parent, [header, ("response_item", legacy_spawn)])
    with pytest.raises(CodexDeliveryError, match="explicit or packaged"):
        verify_launcher(
            tmp_path / "sessions",
            parent,
            "al-architect",
            root,
            profile,
            skill_path=skill_path,
            role_profile_path=SCRIPT.parents[1] / "vendor/al/codex/agents/al-architect.toml",
            allow_legacy=True,
        )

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
    turn = {
        "turn_id": "turn-1",
        "model": "gpt-6.2-astra",
        "effort": "medium",
        "sandbox_policy": {"type": "read-only"},
    }

    def native_exec(path_value, content, item_id, turn_id="turn-1", command_text=None):
        command_text = command_text or "cat " + shlex.quote(str(path_value))
        return (
            "event_msg",
            {
                "type": "item_completed",
                "thread_id": child,
                "turn_id": turn_id,
                "item": {
                    "type": "CommandExecution",
                    "id": item_id,
                    "command": ["/bin/zsh", "-lc", command_text],
                    "cwd": root.as_uri(),
                    "parsed_cmd": [
                        {
                            "type": "read",
                            "cmd": command_text,
                            "name": Path(str(path_value)).name,
                            "path": str(path_value),
                        }
                    ],
                    "source": "unified_exec_startup",
                    "status": "completed",
                    "exit_code": 0,
                    "aggregated_output": content,
                },
            },
        )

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
    done = (
        "event_msg",
        {
            "type": "task_complete",
            "turn_id": "turn-1",
            "last_agent_message": '{"status":"APPROVED"}',
        },
    )
    write(child, [child_header, ("turn_context", turn), read, output, done])
    assert native_receipt(
        tmp_path / "sessions", parent, child, "al-architect", root, profile, prompt
    )[0] == ('{"status":"APPROVED"}')

    import shlex

    exact_read = {
        "type": "custom_tool_call",
        "input": (
            "text((await tools.exec_command({cmd:"
            + json.dumps("cat " + shlex.quote(prompt.relative_to(root).as_posix()))
            + "})).output)\n"
        ),
        "name": "exec",
        "call_id": "exact-prompt-read",
    }
    exact_output = {
        "type": "custom_tool_call_output",
        "call_id": "exact-prompt-read",
        "output": [
            {
                "type": "input_text",
                "text": "Script completed\nWall time: 0.000002125 seconds\nOutput:\n",
            },
            {"type": "input_text", "text": prompt.read_text(encoding="utf-8")},
        ],
    }
    write(
        child,
        [
            child_header,
            ("turn_context", turn),
            ("response_item", exact_read),
            native_exec("D2-prompt.md", prompt.read_text(), "exec-prompt"),
            ("response_item", exact_output),
            done,
        ],
    )
    assert (
        native_receipt(tmp_path / "sessions", parent, child, "al-architect", root, profile, prompt)[
            0
        ]
        == '{"status":"APPROVED"}'
    )
    result_read = dict(
        exact_read,
        input=(
            "text(await tools.exec_command({cmd:"
            + json.dumps("cat " + shlex.quote(prompt.relative_to(root).as_posix()))
            + ",max_output_tokens:5000}))\n"
        ),
        call_id="nested-result-read",
    )
    result_output = {
        "type": "custom_tool_call_output",
        "call_id": "nested-result-read",
        "output": [
            exact_output["output"][0],
            {
                "type": "input_text",
                "text": json.dumps(
                    {
                        "chunk_id": "smoke",
                        "wall_time_seconds": 0.001,
                        "exit_code": 0,
                        "original_token_count": len(prompt.read_bytes()),
                        "output": prompt.read_text(encoding="utf-8"),
                    }
                ),
            },
        ],
    }
    write(
        child,
        [
            child_header,
            ("turn_context", turn),
            ("response_item", result_read),
            native_exec("D2-prompt.md", prompt.read_text(), "exec-result"),
            ("response_item", result_output),
            done,
        ],
    )
    assert (
        native_receipt(tmp_path / "sessions", parent, child, "al-architect", root, profile, prompt)[
            0
        ]
        == '{"status":"APPROVED"}'
    )
    exact_output["output"][0]["text"] = "Script completed\nWall time 0.0 seconds\nOutput:\n"
    write(
        child,
        [
            child_header,
            ("turn_context", turn),
            ("response_item", exact_read),
            native_exec("D2-prompt.md", prompt.read_text(), "exec-prompt-default"),
            ("response_item", exact_output),
            done,
        ],
    )
    assert (
        native_receipt(tmp_path / "sessions", parent, child, "al-architect", root, profile, prompt)[
            0
        ]
        == '{"status":"APPROVED"}'
    )
    batch_call = dict(
        exact_read,
        input=(
            "text(await Promise.allSettled([tools.exec_command({cmd:"
            + json.dumps("cat " + shlex.quote(prompt.relative_to(root).as_posix()))
            + "}),tools.exec_command({cmd:"
            + json.dumps("cat " + shlex.quote(other.relative_to(root).as_posix()))
            + ",max_output_tokens:5000})]))\n"
        ),
        call_id="batch-prompt-read",
    )
    batch_values = []
    for name, content in (("prompt", prompt.read_text()), ("other", other.read_text())):
        batch_values.append(
            {
                "status": "fulfilled",
                "value": {
                    "chunk_id": name,
                    "wall_time_seconds": 0.001,
                    "exit_code": 0,
                    "original_token_count": len(content),
                    "output": content,
                },
            }
        )
    batch_output = {
        "type": "custom_tool_call_output",
        "call_id": "batch-prompt-read",
        "output": [
            exact_output["output"][0],
            {"type": "input_text", "text": json.dumps(batch_values)},
        ],
    }
    write(
        child,
        [
            child_header,
            ("turn_context", turn),
            ("response_item", batch_call),
            native_exec("D2-prompt.md", prompt.read_text(), "exec-batch-prompt"),
            native_exec("other.md", other.read_text(), "exec-batch-other"),
            ("response_item", batch_output),
            done,
        ],
    )
    assert (
        native_receipt(tmp_path / "sessions", parent, child, "al-architect", root, profile, prompt)[
            0
        ]
        == '{"status":"APPROVED"}'
    )
    unsafe_batch = dict(
        batch_call,
        input=batch_call["input"].replace("cat D2-prompt.md", "cat D2-prompt.md; echo untrusted"),
    )
    write(
        child,
        [
            child_header,
            ("turn_context", turn),
            ("response_item", unsafe_batch),
            native_exec(
                "D2-prompt.md",
                prompt.read_text(),
                "exec-unsafe",
                command_text="cat D2-prompt.md; echo untrusted",
            ),
            ("response_item", batch_output),
            done,
        ],
    )
    with pytest.raises(CodexDeliveryError, match="successful read"):
        native_receipt(tmp_path / "sessions", parent, child, "al-architect", root, profile, prompt)

    repeated_prompt_call = dict(
        batch_call,
        input=(
            "text(await Promise.allSettled([tools.exec_command({cmd:"
            + json.dumps("cat " + shlex.quote(other.relative_to(root).as_posix()))
            + "}),tools.exec_command({cmd:"
            + json.dumps("cat " + shlex.quote(prompt.relative_to(root).as_posix()))
            + "}),tools.exec_command({cmd:"
            + json.dumps("cat " + shlex.quote(prompt.relative_to(root).as_posix()))
            + "})]))\n"
        ),
        call_id="repeated-prompt-read",
    )
    repeated_values = [
        {
            "status": "fulfilled",
            "value": {
                "chunk_id": f"item-{index}",
                "wall_time_seconds": 0.001,
                "exit_code": 0,
                "original_token_count": len(content),
                "output": content,
            },
        }
        for index, content in enumerate((other.read_text(), prompt.read_text(), prompt.read_text()))
    ]
    repeated_output = {
        "type": "custom_tool_call_output",
        "call_id": "repeated-prompt-read",
        "output": [
            exact_output["output"][0],
            {"type": "input_text", "text": json.dumps(repeated_values)},
        ],
    }
    write(
        child,
        [
            child_header,
            ("turn_context", turn),
            ("response_item", repeated_prompt_call),
            native_exec("other.md", other.read_text(), "exec-repeat-other"),
            native_exec("D2-prompt.md", prompt.read_text(), "exec-repeat-prompt-1"),
            native_exec("D2-prompt.md", prompt.read_text(), "exec-repeat-prompt-2"),
            ("response_item", repeated_output),
            done,
        ],
    )
    assert (
        native_receipt(tmp_path / "sessions", parent, child, "al-architect", root, profile, prompt)[
            0
        ]
        == '{"status":"APPROVED"}'
    )

    independent_prompt_call = dict(
        batch_call,
        input=(
            "text(await Promise.allSettled([tools.exec_command({cmd:"
            + json.dumps("cat " + shlex.quote(prompt.relative_to(root).as_posix()))
            + '}),tools.exec_command({cmd:"cat missing-related-file.md"})]))\n'
        ),
        call_id="prompt-with-unrelated-failure",
    )
    independent_output = {
        "type": "custom_tool_call_output",
        "call_id": "prompt-with-unrelated-failure",
        "output": [
            exact_output["output"][0],
            {
                "type": "input_text",
                "text": json.dumps(
                    [
                        {
                            "status": "fulfilled",
                            "value": {
                                "chunk_id": "prompt",
                                "wall_time_seconds": 0.001,
                                "exit_code": 0,
                                "original_token_count": len(prompt.read_bytes()),
                                "output": prompt.read_text(),
                            },
                        },
                        {"status": "rejected", "reason": {"message": "file not found"}},
                    ]
                ),
            },
        ],
    }
    write(
        child,
        [
            child_header,
            ("turn_context", turn),
            ("response_item", independent_prompt_call),
            native_exec("D2-prompt.md", prompt.read_text(), "exec-independent-prompt"),
            ("response_item", independent_output),
            done,
        ],
    )
    assert (
        native_receipt(tmp_path / "sessions", parent, child, "al-architect", root, profile, prompt)[
            0
        ]
        == '{"status":"APPROVED"}'
    )

    legacy_call = {
        "type": "function_call",
        "name": "exec_command",
        "arguments": json.dumps({"cmd": "cat " + shlex.quote(prompt.relative_to(root).as_posix())}),
        "call_id": "legacy-prompt-read",
    }
    legacy_output = {
        "type": "function_call_output",
        "call_id": "legacy-prompt-read",
        "output": "Process exited with code 0\nOutput:\n" + prompt.read_text(encoding="utf-8"),
    }
    write(
        child,
        [
            child_header,
            ("turn_context", turn),
            ("response_item", legacy_call),
            ("response_item", legacy_output),
            done,
        ],
    )
    assert (
        native_receipt(tmp_path / "sessions", parent, child, "al-architect", root, profile, prompt)[
            0
        ]
        == '{"status":"APPROVED"}'
    )

    for changed_call, changed_output in [
        (
            dict(exact_read, input=exact_read["input"].replace("cat ", "cat " + str(other) + "; ")),
            exact_output,
        ),
        (
            exact_read,
            dict(
                exact_output,
                output=[
                    exact_output["output"][0],
                    {"type": "input_text", "text": prompt.read_text()[:-1]},
                ],
            ),
        ),
        (
            exact_read,
            dict(
                exact_output,
                output=[
                    dict(exact_output["output"][0], text="Process exited with code 1"),
                    exact_output["output"][1],
                ],
            ),
        ),
        (
            exact_read,
            dict(
                exact_output,
                output=[
                    exact_output["output"][0],
                    {
                        "type": "input_text",
                        "text": prompt.read_text()
                        + '\n{"exit_code":0,"output":"# AL dispatch D2"}',
                    },
                ],
            ),
        ),
        (exact_read, dict(exact_output, call_id="unmatched-output")),
    ]:
        write(
            child,
            [
                child_header,
                ("turn_context", turn),
                ("response_item", changed_call),
                ("response_item", changed_output),
                done,
            ],
        )
        with pytest.raises(CodexDeliveryError, match="successful read"):
            native_receipt(
                tmp_path / "sessions", parent, child, "al-architect", root, profile, prompt
            )

    write(
        child,
        [
            child_header,
            ("turn_context", turn),
            ("response_item", exact_read),
            ("response_item", exact_output),
            ("response_item", exact_output),
            done,
        ],
    )
    with pytest.raises(CodexDeliveryError, match="successful read"):
        native_receipt(tmp_path / "sessions", parent, child, "al-architect", root, profile, prompt)

    write(
        child,
        [
            child_header,
            ("turn_context", turn),
            ("response_item", exact_read),
            ("response_item", exact_read),
            ("response_item", exact_output),
            done,
        ],
    )
    with pytest.raises(CodexDeliveryError, match="successful read"):
        native_receipt(tmp_path / "sessions", parent, child, "al-architect", root, profile, prompt)

    original_prompt = prompt.read_bytes()
    prompt.write_text("# Changed after the child read")
    write(
        child,
        [
            child_header,
            ("turn_context", turn),
            ("response_item", exact_read),
            ("response_item", exact_output),
            done,
        ],
    )
    with pytest.raises(CodexDeliveryError, match="successful read"):
        native_receipt(tmp_path / "sessions", parent, child, "al-architect", root, profile, prompt)
    prompt.write_bytes(original_prompt)

    linked_prompt = root / "D2-linked-prompt.md"
    linked_prompt.symlink_to(prompt)
    linked_read = dict(
        exact_read,
        input=(
            "text((await tools.exec_command({cmd:"
            + json.dumps("cat " + shlex.quote(linked_prompt.relative_to(root).as_posix()))
            + "})).output)\n"
        ),
    )
    linked_output = dict(
        exact_output,
        output=[
            exact_output["output"][0],
            {"type": "input_text", "text": prompt.read_text(encoding="utf-8")},
        ],
    )
    write(
        child,
        [
            child_header,
            ("turn_context", turn),
            ("response_item", linked_read),
            ("response_item", linked_output),
            done,
        ],
    )
    with pytest.raises(CodexDeliveryError, match="successful read"):
        native_receipt(
            tmp_path / "sessions", parent, child, "al-architect", root, profile, linked_prompt
        )

    with pytest.raises(CodexDeliveryError, match="issued dispatch path"):
        native_receipt(tmp_path / "sessions", parent, child, "al-architect", root, profile, other)
    write(child, [child_header, ("turn_context", turn), done, read, output])
    with pytest.raises(CodexDeliveryError, match="completion was not recorded after"):
        native_receipt(tmp_path / "sessions", parent, child, "al-architect", root, profile, prompt)
    import hashlib

    from codex_light_host import CodexHost

    issued = dispatch(root, 2, "review-light", "al-architect", fresh=True)["dispatches"][0]
    host = CodexHost("codex", root, SCRIPT.parents[1], lambda text: text, session_id="frozen")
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

    write(
        parent,
        [
            header,
            ("response_item", skill_read),
            ("response_item", skill_read_output),
            ("response_item", spawn),
            ("response_item", list_agents),
            ("response_item", list_agents_output),
        ],
    )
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
    host = CodexHost("codex", tmp_path, SCRIPT.parents[1], lambda text: text, session_id="frozen")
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


def test_light_codex_handback_suppresses_preceding_dispatch_stop(tmp_path, monkeypatch, capsys):
    import sys

    main = runpy.run_path(str(SCRIPT))["main"]
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "light.py",
            "--session",
            "petshop-240-build",
            "--platform",
            "codex",
            "--repository",
            str(tmp_path),
        ],
    )
    issued = dispatch(tmp_path, 1, "review-light", "al-architect")["dispatches"][0]
    issued["route"] = "light"
    handback = {
        "kind": "al-role-host-handback-v1",
        "status": "PENDING_HOST_DISPATCH",
        "dispatch": "D1",
        "role": "al-architect",
        "prompt": issued["prompt"],
        "child_spawned": False,
        "result_recorded": False,
        "refusal": (
            "Dispatch refused. The `al-architect` role is available only through the `$al` "
            "skill. No child was spawned."
        ),
    }

    class Refused:
        def complete(self, _dispatch):
            error = ValueError("native AL role dispatch requires supervisor handback")
            error.handback = handback
            raise error

    launch_calls = []

    def launch(argv, **kwargs):
        launch_calls.append(argv)
        stop = {"stop": "DISPATCH", "dispatches": [issued]}
        return subprocess.CompletedProcess(argv, 0, "AL-STEP " + json.dumps(stop), "")

    def create_refused_host(platform, repository, session):
        assert platform == "codex" and repository == tmp_path
        assert session == "petshop-240-build"
        return Refused()

    monkeypatch.setitem(main.__globals__, "native_host", create_refused_host)
    monkeypatch.setattr(subprocess, "run", launch)
    assert main() == 1
    output = capsys.readouterr()
    reported = json.loads(output.out)
    assert reported["status"] == "PENDING_HOST_DISPATCH"
    assert reported["session"] == "petshop-240-build"
    assert "AL-STEP" not in output.out
    assert output.err == ""
    assert len(launch_calls) == 1


@pytest.mark.parametrize(
    "scenario",
    [
        "clean",
        "child-architect",
        "child-engineer",
        "child-inconsistent",
        "child-source-only",
        "child-malformed-json",
        "child-malformed-object",
        "tool-call",
        "id-mismatch",
        "session-mismatch",
        "cwd-mismatch",
        "stale-transcript",
        "malformed-parent",
    ],
)
def test_codex_exact_role_access_refusal_is_retained_as_pending_handback(
    tmp_path, monkeypatch, scenario
):
    import os
    from datetime import datetime
    from uuid import uuid4

    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    from codex_light_host import CodexHost, PendingHostDispatch

    root = tmp_path / "repo"
    root.mkdir()
    issued = dispatch(root, 1, "planning", "al-architect")["dispatches"][0]
    Path(issued["prompt"]).write_text("# AL dispatch D1\n")
    native_home = tmp_path / ".codex"
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(native_home))
    parent = str(uuid4())
    host = CodexHost(
        "codex", root, SCRIPT.parents[1], lambda text: text, session_id="petshop-240-build"
    )
    denial = (
        "Dispatch refused. The `al-architect` role is available only through the `$al` "
        "skill. No child was spawned."
    )
    launches = []

    def launch(argv, **kwargs):
        launches.append(argv)
        assert kwargs["cwd"] == root
        from codex_light_host import tomllib

        plugin = SCRIPT.parents[1]
        with (plugin / "vendor/al/codex/agents/al-engineer.toml").open("rb") as stream:
            launcher_profile = tomllib.load(stream)
        with (plugin / "vendor/al/codex/agents/al-architect.toml").open("rb") as stream:
            role_profile = tomllib.load(stream)
        role_config = plugin / "vendor/al/codex/agents/al-architect.toml"
        assert argv[argv.index("-m") + 1] == launcher_profile["model"] == "gpt-6.2-sol"
        assert 'model_reasoning_effort="low"' in argv
        assert f"agents.al-architect.config_file={json.dumps(str(role_config))}" in argv
        assert (
            'agents.al-architect.description="Named al-architect for this protected AL dispatch."'
            in argv
        )
        request = kwargs["input"]
        assert request.startswith("$al\n")
        assert "existing protected run petshop-240-build" in request
        assert str(root) in request
        assert str(plugin / "vendor/al/codex/skills/al/SKILL.md") in request
        assert "Load it using this exact native tool input:" in request
        assert 'max_output_tokens":7500' in request
        assert role_profile["model"] == "gpt-6.2-astra"
        assert role_profile["model_reasoning_effort"] == "medium"
        assert f"agent_type=al-architect, model={role_profile['model']}" in request
        assert f"reasoning_effort={role_profile['model_reasoning_effort']}" in request
        assert "Do not query list_agents" in request
        assert "progress message or wait timeout is not completion" in request
        assert "collaboration.wait_agent with timeout_ms=300000" in request
        assert "clock.sleep with duration_ms=60000" in request
        assert "Keep this launcher alive until the actual role finishes" in request
        session = (
            native_home
            / "sessions"
            / datetime.now().strftime("%Y/%m/%d")
            / f"rollout-{parent}.jsonl"
        )
        session.parent.mkdir(parents=True)
        metadata = {
            "id": parent,
            "session_id": parent,
            "source": "exec",
            "cwd": str(root),
            "runtime_workspace_roots": [],
        }
        if scenario == "id-mismatch":
            metadata["id"] = str(uuid4())
        elif scenario == "session-mismatch":
            metadata["session_id"] = str(uuid4())
        elif scenario == "cwd-mismatch":
            metadata["cwd"] = str(root.parent)
        if scenario == "malformed-parent":
            header = {"type": "session_meta", "payload": []}
        else:
            header = {"type": "session_meta", "payload": metadata}
        rows = [
            header,
            {
                "type": "event_msg",
                "payload": {
                    "type": "item_completed",
                    "item": {
                        "type": "AgentMessage",
                        "content": [{"type": "Text", "text": denial}],
                    },
                },
            },
            {
                "type": "response_item",
                "payload": {
                    "type": "message",
                    "role": "assistant",
                    "phase": "final_answer",
                    "content": [{"type": "output_text", "text": denial}],
                },
            },
            {
                "type": "event_msg",
                "payload": {"type": "task_complete", "last_agent_message": denial},
            },
        ]
        if scenario == "tool-call":
            rows.insert(
                2,
                {
                    "type": "response_item",
                    "payload": {
                        "type": "function_call",
                        "namespace": "collaboration",
                        "name": "spawn_agent",
                        "arguments": json.dumps({"agent_type": "al-architect"}),
                    },
                },
            )
        session.write_text("".join(json.dumps(row) + "\n" for row in rows))
        if scenario == "stale-transcript":
            started_at = json.loads((root / "D1-codex-launch.json").read_text())["started_at"]
            os.utime(session, (started_at - 10, started_at - 10))
        if scenario.startswith("child-"):
            child_path = session.with_name("rollout-child.jsonl")
            if scenario == "child-malformed-json":
                child_path.write_text("not-json\n")
            elif scenario == "child-malformed-object":
                child_path.write_text(json.dumps({"type": "session_meta", "payload": []}) + "\n")
            else:
                role = "al-architect" if scenario == "child-architect" else "al-engineer"
                source_parent = str(uuid4()) if scenario == "child-inconsistent" else parent
                child_meta = {
                    "id": str(uuid4()),
                    "agent_role": role,
                    "source": {"subagent": {"thread_spawn": {"parent_thread_id": source_parent}}},
                }
                if scenario != "child-source-only":
                    child_meta["parent_thread_id"] = parent
                child_path.write_text(
                    json.dumps(
                        {
                            "type": "session_meta",
                            "payload": child_meta,
                        }
                    )
                    + "\n"
                )
        kwargs["stdout"].write(json.dumps({"type": "thread.started", "thread_id": parent}) + "\n")
        for _warning in range(2):
            kwargs["stdout"].write(
                json.dumps(
                    {
                        "type": "item.completed",
                        "item": {
                            "type": "error",
                            "message": "[features].multi_agent is deprecated",
                        },
                    }
                )
                + "\n"
            )
        kwargs["stdout"].write(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": denial},
                }
            )
            + "\n"
        )
        completed = {"type": "turn.completed", "usage": {"input_tokens": 9}}
        kwargs["stdout"].write(json.dumps(completed) + "\n")
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(subprocess, "run", launch)
    if scenario == "clean":
        with pytest.raises(PendingHostDispatch) as raised:
            host.complete(issued)
    else:
        with pytest.raises(ValueError) as rejected:
            host.complete(issued)
        assert not isinstance(rejected.value, PendingHostDispatch)
        raised = None
    assert not Path(issued["result"]).exists()
    assert not (root / "D1-codex-result.json").exists()
    assert (root / "D1-codex-launch.json").is_file()
    if raised is None:
        return
    handback = raised.value.handback
    assert handback["status"] == "PENDING_HOST_DISPATCH"
    assert handback["dispatch"] == "D1"
    assert handback["parent_session"] == parent
    assert handback["prompt"] == issued["prompt"]
    assert handback["repository"] == str(root)
    assert handback["launch_journal"] == str(root / "D1-codex-launch.json")
    assert "run_id" not in handback
    assert handback["refusal"] == denial
    assert handback["child_spawned"] is False
    assert handback["result_recorded"] is False
    journal = json.loads((root / "D1-codex-launch.json").read_text())
    assert journal["prompt_sha256"]
    with pytest.raises(ValueError) as recovered:
        host.complete(issued, recover=True)
    assert not isinstance(recovered.value, PendingHostDispatch)
    assert len(launches) == 1
    with pytest.raises(ValueError, match="prior launch"):
        host.complete(issued)


@pytest.mark.parametrize("policy_case", ["legacy", "original", "changed"])
def test_codex_warm_refusal_cannot_be_reclassified_as_fresh_pending_dispatch(
    tmp_path, monkeypatch, policy_case
):
    import hashlib
    from datetime import datetime
    from uuid import uuid4

    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    import codex_light_host
    from codex_light_host import CodexDeliveryError, CodexHost, PendingHostDispatch

    root = tmp_path / "repo"
    root.mkdir()
    issued = dispatch(root, 1, "review-light", "al-architect", resume="warm")
    issued = issued["dispatches"][0]
    Path(issued["prompt"]).write_text("# AL dispatch D1\n")
    native_home = tmp_path / ".codex"
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(native_home))
    parent, warm = str(uuid4()), str(uuid4())
    issued["resume"] = warm
    host = CodexHost(
        "codex", root, SCRIPT.parents[1], lambda text: text, session_id="petshop-240-build"
    )
    skill, profile = host._policy_paths(issued)
    policy = None
    if policy_case != "legacy":
        issued["delivery"] = {
            "skill_path": str(skill),
            "skill_sha256": hashlib.sha256(skill.read_bytes()).hexdigest(),
            "role_profile_path": str(profile),
            "role_profile_sha256": hashlib.sha256(profile.read_bytes()).hexdigest(),
        }
        policy = host._issued_policy(issued["delivery"])
        if policy_case == "changed":
            policy = (*policy[:-1], "0" * 64)
    host.continuations[warm] = (parent, "al-architect", "/root/architect", policy)
    host.sessions = native_home / "sessions"
    session = host.sessions / datetime.now().strftime("%Y/%m/%d") / f"rollout-{parent}.jsonl"
    session.parent.mkdir(parents=True)
    header = {
        "type": "session_meta",
        "payload": {
            "id": parent,
            "session_id": parent,
            "source": "exec",
            "cwd": str(root),
            "runtime_workspace_roots": [],
        },
    }
    session.write_text(json.dumps(header) + "\n")
    denial = (
        "Dispatch refused. The `al-architect` role is available only through the `$al` "
        "skill. No child was spawned."
    )

    def launch(argv, **kwargs):
        assert policy_case != "changed"
        exact_read = codex_light_host.expected_al_skill_read(skill)
        assert (exact_read in kwargs["input"]) == (policy_case == "legacy")
        call = {
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "namespace": "collaboration",
                "name": "followup_task",
                "arguments": json.dumps({"target": "/root/architect"}),
            },
        }
        with session.open("a", encoding="utf-8") as output:
            output.write(json.dumps(call) + "\n")
        kwargs["stdout"].write(json.dumps({"type": "thread.started", "thread_id": parent}) + "\n")
        kwargs["stdout"].write(
            json.dumps(
                {
                    "type": "item.completed",
                    "item": {"type": "agent_message", "text": denial},
                }
            )
            + "\n"
        )
        kwargs["stdout"].write(json.dumps({"type": "turn.completed", "usage": {}}) + "\n")
        return subprocess.CompletedProcess(argv, 0)

    def stop_after_launcher_validation(*_args, **_kwargs):
        raise CodexDeliveryError("warm receipt fixture intentionally unavailable")

    monkeypatch.setattr(subprocess, "run", launch)
    monkeypatch.setattr(codex_light_host, "native_receipt", stop_after_launcher_validation)
    if policy_case == "changed":
        with pytest.raises(CodexDeliveryError, match="issued policy changed"):
            host.complete(issued)
        assert not (root / "D1-codex-launch.json").exists()
        return
    with pytest.raises(CodexDeliveryError, match="warm receipt fixture") as raised:
        host.complete(issued)
    assert not isinstance(raised.value, PendingHostDispatch)
    assert not Path(issued["result"]).exists()
    assert not (root / "D1-codex-result.json").exists()


def test_codex_child_scan_fails_closed_when_native_directory_is_unreadable(tmp_path, monkeypatch):
    import codex_light_host
    from codex_light_host import CodexDeliveryError

    sessions = tmp_path / "sessions"
    sessions.mkdir()

    def unreadable(_path):
        raise PermissionError("fixture access denied")

    monkeypatch.setattr(codex_light_host.os, "scandir", unreadable)
    with pytest.raises(CodexDeliveryError, match="directory is unreadable"):
        codex_light_host.fresh_child_sessions(sessions, "parent", 0)


@pytest.mark.parametrize(
    "sequence,accepted",
    [
        (["sleep", "wait_agent", "sleep", "wait_agent"], True),
        (["wait_agent", "wait_agent"], True),
        (["short-sleep"], False),
        (["short-wait"], True),
        (["wrong-clock-tool"], False),
    ],
)
def test_codex_notification_wait_policy_preserves_native_tool_boundary(
    tmp_path, monkeypatch, sequence, accepted
):
    from uuid import uuid4

    monkeypatch.syspath_prepend(str(SCRIPT.parent))
    from codex_light_host import CodexDeliveryError, verify_launcher

    parent = str(uuid4())
    folder = tmp_path / "sessions/2026/12/02"
    folder.mkdir(parents=True)
    rows = [
        {
            "type": "session_meta",
            "payload": {
                "id": parent,
                "session_id": parent,
                "source": "exec",
                "cwd": str(tmp_path),
            },
        },
        {
            "type": "response_item",
            "payload": {
                "type": "function_call",
                "namespace": "collaboration",
                "name": "followup_task",
                "arguments": json.dumps({"target": "/root/writer"}),
            },
        },
    ]
    for name in sequence:
        clock = name in {"sleep", "short-sleep", "wrong-clock-tool"}
        arguments = (
            {"duration_ms": 60000 if name == "sleep" else 1}
            if clock
            else {"timeout_ms": 1000 if name == "short-wait" else 60000}
        )
        rows.append(
            {
                "type": "response_item",
                "payload": {
                    "type": "function_call",
                    "namespace": "clock" if clock else "collaboration",
                    "name": "sleep"
                    if name in {"sleep", "short-sleep"}
                    else ("wait_agent" if name == "short-wait" else name),
                    "arguments": json.dumps(arguments),
                },
            }
        )
    (folder / f"rollout-{parent}.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
    args = (tmp_path / "sessions", parent, "al-engineer", tmp_path, {})
    if accepted:
        verify_launcher(*args, followup_target="/root/writer")
    else:
        with pytest.raises(CodexDeliveryError):
            verify_launcher(*args, followup_target="/root/writer")
