"""Authenticated Claude writer reports use the issued STANDARD result path."""

import json
import runpy
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "plugins/myharness/scripts/light.py"
REPORT = (
    '{ "kind": "al-writer-result-v1", "schema_version": 1,'
    ' "writer": "engineer", "files": [], "tests": [],'
    ' "observations": [], "blockers": [], "summary": "Finished." }'
)


def dispatch(root, number, stage="writer", **fields):
    return {
        "id": f"D{number}",
        "role": "al-engineer",
        "agent": "al-engineer",
        "route": "full",
        "classification": "STANDARD",
        "stage": stage,
        "writer": "engineer",
        "prompt": str(root / f"D{number}-prompt.md"),
        "result": str(root / f"D{number}-result.json"),
        **fields,
    }


@pytest.fixture
def native(tmp_path, monkeypatch):
    module = runpy.run_path(str(SCRIPT))
    host = module["ClaudeHost"]("claude", tmp_path)

    def respond(message, *, effect=None, status=0, **changes):
        def launch(argv, **kwargs):
            option = "--resume" if "--resume" in argv else "--session-id"
            identity = argv[argv.index(option) + 1]
            assert argv[argv.index("--agent") + 1] == "myharness:al-engineer"
            assert "return the complete al-writer-result-v1" in argv[-1]
            if effect:
                effect()
            return subprocess.CompletedProcess(
                argv,
                status,
                json.dumps(
                    {
                        "type": "result",
                        "subtype": "success",
                        "session_id": identity,
                        "result": message,
                        "is_error": False,
                        "permission_denials": [],
                        **changes,
                    }
                ),
                "",
            )

        monkeypatch.setattr(subprocess, "run", launch)

    return host, respond, module["HostStop"]


def test_native_writer_and_warm_observation_return_exact_final_blocks(native, tmp_path):
    host, respond, _ = native
    respond("```json\n" + REPORT + "\n```")
    identity, result = host.complete(dispatch(tmp_path, 1))
    assert Path(result).read_bytes() == REPORT.encode()
    respond(REPORT)
    resumed, corrected = host.complete(dispatch(tmp_path, 2, "observations", resume=identity))
    assert resumed == identity and Path(corrected).read_bytes() == REPORT.encode()
    assert json.loads((tmp_path / "D2-claude-launch.json").read_text())["session_id"] == identity


@pytest.mark.parametrize(
    "changes",
    [
        {"permission_denials": [{"tool_name": "Write"}]},
        {"session_id": "foreign"},
        {"is_error": True},
        {"status": 1},
    ],
)
def test_native_refusal_precedes_valid_final_capture(native, tmp_path, changes):
    host, respond, stop = native
    issued = dispatch(tmp_path, 1)
    respond(REPORT, **changes)
    with pytest.raises(stop, match="Claude did not complete D1"):
        host.complete(issued)
    assert not Path(issued["result"]).exists() and not host.completed
    assert json.loads((tmp_path / "D1-claude-result.json").read_text())["result"] == REPORT


@pytest.mark.parametrize(
    "changes",
    [
        {"type": None},
        {"subtype": "error_during_execution"},
        {"is_error": None},
        {"permission_denials": None},
    ],
)
def test_incomplete_native_completion_keeps_final_report_in_receipt(native, tmp_path, changes):
    host, respond, stop = native
    issued = dispatch(tmp_path, 1)
    respond(REPORT, **changes)
    with pytest.raises(stop, match="did not confirm completion"):
        host.complete(issued)
    assert not Path(issued["result"]).exists() and not host.completed
    assert json.loads((tmp_path / "D1-claude-result.json").read_text())["result"] == REPORT


def test_native_error_subtype_also_rejects_file_delivered_with_prose(native, tmp_path):
    host, respond, stop = native
    issued = dispatch(tmp_path, 1)
    respond(
        "Stored.",
        subtype="error_during_execution",
        effect=lambda: Path(issued["result"]).write_text(REPORT),
    )
    with pytest.raises(stop, match="did not confirm completion"):
        host.complete(issued)
    assert Path(issued["result"]).read_text() == REPORT and not host.completed


def test_writer_preserves_stored_delivery_and_refuses_conflicting_bytes(native, tmp_path):
    host, respond, stop = native
    respond("Stored the issued inbox result.")
    assert host.complete(dispatch(tmp_path, 1))[1] is None
    same = dispatch(tmp_path, 2)
    respond(
        "```json\n  " + REPORT + "\n```",
        effect=lambda: Path(same["result"]).write_text(REPORT + "\n"),
    )
    assert host.complete(same)[1] == same["result"]
    conflict = dispatch(tmp_path, 3)
    respond(REPORT, effect=lambda: Path(conflict["result"]).write_text("different"))
    with pytest.raises(stop, match="conflicts"):
        host.complete(conflict)
    assert Path(conflict["result"]).read_text() == "different"
