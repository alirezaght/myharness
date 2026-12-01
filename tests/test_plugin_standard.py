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

    monkeypatch.setitem(main.__globals__, "native_host", lambda platform, root: Host())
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
