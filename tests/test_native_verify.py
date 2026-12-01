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
