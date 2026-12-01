import importlib
import json
import subprocess
from pathlib import Path


def test_removed_contract_and_unregistered_provider_remain_visible(tmp_path, monkeypatch):
    scripts = Path(__file__).resolve().parents[1] / "plugins/myharness/scripts"
    monkeypatch.syspath_prepend(str(scripts))
    planner = importlib.import_module("native_provider_plan")

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=fixture", "-c", "user.email=fixture@localhost", *args],
            cwd=tmp_path,
            text=True,
        ).strip()

    git("init", "-q")
    pacts = tmp_path / "pacts"
    pacts.mkdir()
    client = tmp_path / "client"
    client.mkdir()
    (client / "source").write_text("one")
    for name in ("billing", "records"):
        (pacts / name).with_suffix(".json").write_text(
            json.dumps({"consumer": {"name": "client"}, "provider": {"name": name}})
        )
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    (client / "source").write_text("two")
    git("commit", "-qam", "source")
    cfg = dict(
        directory="pacts",
        roots={"client": ["client/"]},
        providers=["billing", "records", "idle"],
        required_edges={"client": ["billing", "records"]},
    )

    def plan():
        return planner.plan(tmp_path, base, git("rev-parse", "HEAD"), **cfg)

    assert plan()["providers"] == ["billing", "records"]
    base = git("rev-parse", "HEAD")  # The only change in this pair is the deleted Pact.
    (pacts / "billing.json").unlink()
    git("commit", "-qam", "remove contract")
    assert plan()["mode"] == "full_fallback" and plan()["coverage"] == "unverified"
    cfg["providers"].remove("records")
    assert "no provider check registered: records" in plan()["reasons"]
    assert "missing declared Pact: client -> billing" in plan()["reasons"]
