import json
import subprocess
import sys
import threading
from argparse import Namespace

import pytest

from benchmarks.native_rollout import standard_checkpoint as checkpoint


@pytest.mark.parametrize("filename,fresh", [("value", False), ("config/.npmrc", True)])
def test_setup_overlaps_writer_but_gate_reads_only_final_commit(
    tmp_path, monkeypatch, filename, fresh
):
    repo = tmp_path / "writer"
    repo.mkdir()

    def git(*args):
        return checkpoint.git(repo, *args)

    git("init", "-q")
    git("config", "user.name", "Fixture")
    git("config", "user.email", "fixture@localhost")
    (repo / filename).parent.mkdir(exist_ok=True)
    (repo / filename).write_text("baseline")
    git("add", filename)
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    out = tmp_path / "evidence"
    signal = tmp_path / "setup-running"
    written = threading.Event()

    def install(frozen, _log):
        if _log.name == "candidate-install.log":
            assert (frozen / filename).read_text() == "candidate"
            return
        assert (frozen / filename).read_text() == "baseline"
        signal.touch()
        assert written.wait(10)

    def verify(frozen, changed):
        assert changed == [filename]
        assert (frozen.name == "candidate-repo") == fresh
        assert frozen != repo and (frozen / filename).read_text() == "candidate"
        yield "provider", frozen, [sys.executable, "-c", "raise SystemExit(1)"]
        yield "other-provider", frozen, [sys.executable, "-c", "pass"]

    real_run = subprocess.run

    def execute(command, *args, **kwargs):
        if command == ["fixture-writer"]:
            for _ in range(100):
                if signal.exists():
                    break
                written.wait(0.05)
            assert signal.exists(), "writer and setup did not overlap"
            (repo / filename).write_text("candidate")
            git("commit", "-qam", "candidate")
            written.set()
            return subprocess.CompletedProcess(command, 0)
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(checkpoint, "install", install)
    monkeypatch.setattr(checkpoint, "gates", verify)
    monkeypatch.setattr(subprocess, "run", execute)
    assert checkpoint.run(Namespace(repo=repo, output=out, writer=["fixture-writer"])) == 1
    receipt = json.loads((out / "checkpoint.json").read_text())
    assert receipt["base"] == base and receipt["commit"] == git("rev-parse", "HEAD")
    assert receipt["overlap_seconds"] > 0
    assert {k: v["exit_code"] for k, v in receipt["checks"].items()} == {
        "provider": 1,
        "other-provider": 0,
    }


def test_consumer_change_checks_the_unchanged_provider_authorization_cases(tmp_path):
    path = "tests/component/listing/test_listing_page.py"
    case = tmp_path / "services/user-listing-service" / path
    case.parent.mkdir(parents=True)
    case.touch()
    selected = {
        name: argv
        for name, _, argv in checkpoint.gates(tmp_path, ["apps/assistant-connector/src/listing.ts"])
    }
    assert path in selected["user-listing-service-component"]
    assert {"user-listing-service-provider", "user-profile-service-provider"} <= selected.keys()


def test_removed_authorization_case_is_still_required(tmp_path):
    case = checkpoint.REQUIRED_AUTH_CASE["user-profile-service"]
    selected = {
        name: argv
        for name, _, argv in checkpoint.gates(tmp_path, ["services/user-profile-service/" + case])
    }
    assert case in selected["user-profile-service-component"]
