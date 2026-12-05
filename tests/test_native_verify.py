import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "plugins/myharness/scripts/native_verify.py"
spec = importlib.util.spec_from_file_location("native_verify", SCRIPT)
verifier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verifier)


@pytest.mark.parametrize(
    ("assertion", "body"),
    [
        ({"json": "<invalid JSON>"}, "garbage"),
        ({"fields": {}}, "[]"),
        ({"fields": {"id": 1}}, '{"id":true}'),
    ],
)
def test_response_type_mismatches_fail(assertion, body):
    assert verifier.failures([{"path": "/", "status": 200, **assertion}], [[200, body]])


def test_snapshot_refuses_external_symlink(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "alias").symlink_to(tmp_path, target_is_directory=True)
    (tmp_path / "private").write_text("outside")
    with pytest.raises(OSError):
        verifier.snapshot(source, ["alias/private"])


def test_updated_source_invalidates_passing_observation(tmp_path, monkeypatch):
    root = tmp_path / "candidate"
    root.mkdir()
    source = root / "service.py"
    source.write_text("first")
    contract = tmp_path / "contract.json"
    contract.write_text(
        '{"sources":["service.py"],"command":["python","service.py"],"port":8080,'
        '"scenarios":{"health":[{"path":"/","status":200}]}}'
    )

    def edit_after_snapshot(snapshot, *_):
        assert (snapshot / source.name).read_text() == "first"
        source.write_text("second")
        return [[200, "ok"]]

    monkeypatch.setattr(verifier, "observe", edit_after_snapshot)
    result = verifier.verify(root, contract, "sha256:" + "0" * 64)
    assert result["verdict"] == "STALE"


def test_scenario_deadline_produces_failure_observations():
    import json
    import socket
    import subprocess
    import sys

    # An open listener that never replies stalls both HTTP requests.
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        run = subprocess.run(
            [
                sys.executable,
                "-I",
                "-S",
                "-c",
                verifier.PROBE,
                str(listener.getsockname()[1]),
                "0.15",
            ],
            input=json.dumps([{"path": "/"}] * 2),
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
    assert json.loads(run.stdout) == [{"error": "scenario deadline exceeded"}] * 2


def test_cleanup_failure_preserves_docker_start_error(monkeypatch, tmp_path):
    import subprocess

    def fake_docker(command, *_args, **_kwargs):
        if command in {"start", "rm"}:
            raise subprocess.CalledProcessError(1, ["docker", command], stderr=command)
        return "created"

    monkeypatch.setattr(verifier, "docker", fake_docker)
    with pytest.raises(subprocess.CalledProcessError) as raised:
        verifier.observe(tmp_path, "image", {"command": ["server"]}, [])
    assert raised.value.stderr == "start"
    assert "cleanup" in raised.value.__notes__[0]


def test_named_clients_and_literal_json_are_validated(tmp_path):
    spec = {
        "sources": ["service.py"],
        "port": 8080,
        "command": ["python", "service.py"],
        "scenarios": {
            "boundary": [
                {"client": "guest", "raw_json": '{"id":999}', "path": "/favorite", "status": 401}
            ]
        },
    }
    verifier.validate(spec)
    step = spec["scenarios"]["boundary"][0]
    for patch in (
        {"body": {}},
        {"raw_json": 42},
        {"raw_json": "x" * 65537},
        {"client": "bad\nname"},
    ):
        with pytest.raises(ValueError):
            verifier.validate(dict(spec, scenarios={"boundary": [dict(step, **patch)]}))


def test_standalone_verifier_refuses_git_pinned_gate(tmp_path):
    import json

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    contract = tmp_path / "contract.json"
    contract.write_text(
        json.dumps(
            {
                "sources": ["service.py"],
                "command": ["python", "service.py"],
                "port": 8080,
                "scenarios": {"health": [{"path": "/", "status": 200}]},
                "pytest_gate": {},
            }
        )
    )
    with pytest.raises(ValueError, match="pinned pytest gate requires a Git base"):
        verifier.verify(workspace, contract, "sha256:" + "0" * 64)


def test_json_error_requires_only_the_declared_nonempty_message():
    step = {"path": "/transfer", "status": 400, "json_error_field": "error"}
    assert verifier.failures([step], [[400, '{"error":"quantity outside range"}']]) == []
    for body in ('{"message":"bad"}', '{"error":"  "}', '{"error":7}',
                 '{"error":"bad","debug":1}', '[]', '<html>bad</html>'):
        assert verifier.failures([step], [[400, body]])
    assert verifier.failures([step], [[200, '{"error":"bad"}']])
    spec = dict(sources=["app.py"], command=["python", "app.py"], port=80)
    for invalid in ("", None, True, {}):
        with pytest.raises(ValueError, match="JSON error field"):
            case = dict(step, json_error_field=invalid)
            verifier.validate(dict(spec, scenarios={"case": [case]}))
