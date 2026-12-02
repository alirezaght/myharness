"""The plugin joins real baseline completion and native planning before result submission."""

import json
import runpy
import subprocess
import sys
import threading
from pathlib import Path

import pytest


@pytest.mark.parametrize("platform", ["claude", "codex"])
@pytest.mark.parametrize("ready", [True, False])
def test_planning_host_joins_verification_before_submission(
    tmp_path, monkeypatch, capsys, platform, ready
):
    directory = Path(__file__).resolve().parents[1] / "plugins/myharness/scripts"
    monkeypatch.syspath_prepend(str(directory))
    main = runpy.run_path(str(directory / "standard.py"))["main"]
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "standard.py",
            "--repository",
            str(tmp_path),
            "--platform",
            platform,
            "--session",
            "frozen",
        ],
    )
    started = threading.Event()
    drafted = threading.Event()
    dispatch = {
        "id": "D3",
        "role": "al-architect",
        "route": "full",
        "stage": "planning",
        "parallel_step": ["step", "--baseline-for", "D3"],
    }
    delivered = []
    result = tmp_path / "report.json"

    class Host:
        def complete(self, record):
            assert record == dispatch
            assert started.wait(timeout=5)
            result.write_text('{"authored":true}')
            drafted.set()
            return "native-plan", str(result)

    def launch(argv, **kwargs):
        assert argv[argv.index("--platform") + 1] == platform
        assert argv[argv.index("--session") + 1] == "frozen"
        assert "--existing-run" in argv and kwargs["cwd"] == tmp_path
        args = argv[argv.index("--host-dispatch") + 1 :]
        if not args:
            value = {"stop": "DISPATCH", "dispatches": [dispatch]}
        elif args == ["--baseline-for", "D3"]:
            started.set()
            assert drafted.wait(timeout=5)
            report = {"kind": "continuation-report-v1", "stage_ready": ready}
            return subprocess.CompletedProcess(argv, 0, json.dumps(report), "")
        else:
            assert drafted.is_set() and ready
            delivered.append(args)
            value = {"stop": "DISPATCH", "dispatches": [{"stage": "writer"}]}
        return subprocess.CompletedProcess(argv, 0, "AL-STEP " + json.dumps(value), "")

    def create_host(platform, root, session):
        assert platform in {"claude", "codex"} and root == tmp_path
        assert session == "frozen"
        return Host()

    monkeypatch.setitem(main.__globals__, "native_host", create_host)
    monkeypatch.setattr(subprocess, "run", launch)
    assert main() == (0 if ready else 1)
    if ready:
        assert delivered == [
            ["--dispatch", "D3", "--agent-id", "native-plan", "--result", str(result)]
        ]
        assert '"writer"' in capsys.readouterr().out
    else:
        assert not delivered and result.exists()
        message = capsys.readouterr().err
        assert "baseline is incomplete" in message
        assert "step --dispatch D3 --agent-id native-plan --result " + str(result) in message


@pytest.mark.parametrize("baseline_ready", [True, False])
def test_planning_role_host_refusal_returns_pending_handback_without_step_success(
    tmp_path, monkeypatch, capsys, baseline_ready
):
    directory = Path(__file__).resolve().parents[1] / "plugins/myharness/scripts"
    monkeypatch.syspath_prepend(str(directory))
    main = runpy.run_path(str(directory / "standard.py"))["main"]
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "standard.py", "--repository", str(tmp_path), "--platform", "codex",
            "--session", "petshop-240-build",
        ],
    )
    dispatch = {
        "id": "D1",
        "role": "al-architect",
        "route": "full",
        "stage": "planning",
        "parallel_step": ["step", "--baseline-for", "D1"],
    }
    handback = {
        "kind": "al-role-host-handback-v1",
        "status": "PENDING_HOST_DISPATCH",
        "dispatch": "D1",
        "role": "al-architect",
        "parent_session": "parent-session-id",
        "prompt": str(tmp_path / "D1-prompt.md"),
        "refusal": (
            "Dispatch refused. The `al-architect` role is available only through the `$al` "
            "skill. No child was spawned."
        ),
        "child_spawned": False,
        "result_recorded": False,
        "next_action": (
            "The active $al supervisor should verify role readiness and dispatch this retained "
            "prompt on the same run."
        ),
    }

    class Refused:
        def complete(self, _dispatch):
            error = ValueError("native AL role dispatch requires supervisor handback")
            error.handback = handback
            raise error

    def launch(argv, **kwargs):
        args = argv[argv.index("--host-dispatch") + 1 :]
        if not args:
            value = {"stop": "DISPATCH", "dispatches": [dispatch]}
        else:
            assert args == ["--baseline-for", "D1"]
            value = {"kind": "continuation-report-v1", "stage_ready": baseline_ready}
        stdout = json.dumps(value) if args else "AL-STEP " + json.dumps(value)
        return subprocess.CompletedProcess(argv, 0, stdout, "")

    def create_refused_host(platform, root, session):
        assert platform == "codex" and root == tmp_path
        assert session == "petshop-240-build"
        return Refused()

    monkeypatch.setitem(main.__globals__, "native_host", create_refused_host)
    monkeypatch.setattr(subprocess, "run", launch)
    assert main() == 1
    output = capsys.readouterr()
    reported = json.loads(output.out)
    assert reported["status"] == "PENDING_HOST_DISPATCH"
    assert reported["session"] == "petshop-240-build"
    assert "run_id" not in reported
    assert reported["baseline_status"] == ("READY" if baseline_ready else "INCOMPLETE")
    if not baseline_ready:
        assert "baseline check also needs repair" in reported["baseline_notice"]
    assert reported["prompt"] == handback["prompt"]
    assert "AL-STEP" not in output.out
    assert output.err == ""


def test_writer_component_feedback_and_independent_review(tmp_path):
    directory = Path(__file__).resolve().parents[1] / "plugins/myharness/scripts"
    sys.path.insert(0, str(directory))
    try:
        drive = runpy.run_path(str(directory / "standard.py"))["drive_work"]
    finally:
        sys.path.pop(0)
    active = threading.Event()
    edited = threading.Event()
    rows = [
        {"stage": "writer", "role": "al-engineer", "component_areas": ["api"]},
        {"stage": "writer", "role": "al-engineer", "resume": "writer"},
        {"stage": "review-fresh", "role": "al-architect", "fresh": True},
        {"stage": "review-fresh", "role": "al-architect", "fresh": True, "resume": "D3-reviewer"},
        {"stage": "review-compare", "role": "al-architect", "fresh": True},
    ]

    def stop(index):
        return {
            "stop": "DISPATCH",
            "dispatches": [
                dict(rows[index], route="full", classification="STANDARD", id=f"D{index + 1}")
            ],
        }

    submitted = []

    def step(argv):
        submitted.append(argv)
        return stop(len(submitted)) if len(submitted) < len(rows) else {"stop": "ASK"}

    def complete(record):
        if record["id"] == "D1":
            assert active.wait(5)
            edited.set()
        if record["role"] == "al-engineer":
            return "writer", None
        return record.get("resume") or record["id"] + "-reviewer", str(tmp_path / record["id"])

    def component(area):
        assert area == "api"
        active.set()
        assert edited.wait(5)

    assert drive(step, complete, stop(0), component) == {"stop": "ASK"}
    assert [argv[3] for argv in submitted] == [
        "writer",
        "writer",
        "D3-reviewer",
        "D3-reviewer",
        "D5-reviewer",
    ]
    for classification in ("SMALL", "COMPLEX", None):
        blocked = stop(0)
        blocked["dispatches"][0]["classification"] = classification
        assert drive(step, complete, blocked, component) is blocked
        assert len(submitted) == 5
    for field in ("requires_supervision", "resume_dispatch"):
        blocked = stop(0)
        blocked["dispatches"][0][field] = True
        assert drive(step, complete, blocked, component) is blocked
        assert len(submitted) == 5
