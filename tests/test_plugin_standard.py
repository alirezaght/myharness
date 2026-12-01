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
