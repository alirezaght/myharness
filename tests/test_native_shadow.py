import importlib
import json
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "plugins/myharness/scripts"


@pytest.fixture
def shadow(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    return importlib.import_module("native_shadow")


def contract():
    return {
        "sources": ["old.py", "handler.py", "other.py"],
        "command": ["python", "handler.py"],
        "port": 8000,
        "scenarios": {k: [{"path": "/", "status": 200}] for k in ("handler", "other")},
        "shadow": {
            "always": [],
            "external": [],
            "roots": {"handler": ["handler.py"], "other": ["other.py"]},
        },
    }


def test_removed_edge_and_mandatory_gate(shadow):
    spec = contract()
    base = {"handler.py": b"import old", "old.py": b"x=1", "other.py": b""}
    candidate = {**base, "handler.py": b"", "old.py": b"x=2"}
    assert shadow.select(spec, base, candidate, {"old.py"})["gates"] == ["handler"]
    spec["shadow"]["always"] = ["other"]
    assert shadow.select(spec, base, candidate, {"old.py"})["gates"] == ["handler", "other"]


@pytest.mark.parametrize("change", ["unknown.py", "outside.conf"])
def test_uncertain_or_partly_unmapped_change_runs_full_reference(shadow, change):
    spec = contract()
    files = {"handler.py": b"", "other.py": b"", "unknown.py": b""}
    result = shadow.select(spec, files, files, {"handler.py", change})
    assert result["mode"] == "full_fallback" and result["gates"] == ["handler", "other"]


def test_pinned_commits_delete_sources_preserve_mode_and_grade_the_whole_suite(
    shadow, tmp_path, monkeypatch
):
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "user.name=fixture", "-c", "user.email=t@example.org", *args],
            cwd=repo,
            text=True,
        ).strip()

    git("init", "-q")
    for path, contents in [("handler.py", "import old"), ("old.py", "x=1"), ("other.py", "")]:
        (repo / path).write_text(contents)
    (repo / "handler.py").chmod(0o755)
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    (repo / "old.py").unlink()
    (repo / "handler.py").write_text("x=2")
    git("commit", "-qam", "remove import and module")
    candidate = git("rev-parse", "HEAD")
    (repo / "handler.py").write_text("dirty uncommitted content")
    trusted = tmp_path / "contract.json"
    trusted.write_text(json.dumps(contract()))
    called = []

    def observe(root, image, spec, steps, metrics):
        assert (root / "handler.py").read_text() == "x=2"
        assert (root / "handler.py").stat().st_mode & 0o111
        assert not (root / "old.py").exists()
        called.append(steps)
        metrics.update(container_starts=1, setup_seconds=0)
        return [[200, "ok"]]

    monkeypatch.setattr(shadow.verifier, "observe", observe)
    image = "sha256:" + "0" * 64
    report = shadow.audit(repo, base, candidate, trusted, image)
    assert report["verdict"] == "PASS" and report["shadow"]["gates"] == ["handler"]
    assert len(called) == report["comparison"]["reference_gates"] == 2

    (repo / "config.json").write_text("{}")
    git("add", "config.json")
    git("commit", "-qm", "change unmaterialized configuration")
    report = shadow.audit(repo, base, git("rev-parse", "HEAD"), trusted, image)
    assert report["reference_verdict"] == "PASS" and report["verdict"] == "INCOMPLETE"
    assert report["unmaterialized_changed_paths"] == ["config.json"]
    assert report["shadow"]["mode"] == "full_fallback" and len(called) == 4


def test_delivered_observations_only_name_tests_that_ran(shadow, tmp_path, monkeypatch):
    import os
    import sys

    import native_pytest_gate as gate
    import native_verify

    suite = tmp_path / "tests"
    suite.mkdir()
    (suite / "test_stock.py").write_text(
        "import pytest\n"
        "@pytest.mark.parametrize('value', ['x' * 600])\n"
        "def test_long(value): assert value\n"
        "def test_selected(): assert True\ndef test_deselected(): assert False\n"
    )
    (suite / "conftest.py").write_text(
        "def pytest_collection_modifyitems(config, items):\n"
        "    excluded = [item for item in items if item.name == 'test_deselected']\n"
        "    items[:] = [item for item in items if item not in excluded]\n"
        "    config.hook.pytest_deselected(items=excluded)\n"
    )
    command = []

    def docker(*args):
        if args[0] == "create":
            # Run the production verifier with its container mount paths translated locally.
            runner = args[-2].replace("/oracle", str(suite)).replace("/work", str(tmp_path))
            runner = runner.replace("/tmp/test.log", str(tmp_path / "test.log"))
            command.extend([sys.executable, "-B", "-c", runner, args[-1]])
        elif args[0] == "start":
            return subprocess.check_output(
                command,
                cwd=suite,
                text=True,
                env={**os.environ, "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"},
            )
        elif args[0] == "inspect":
            return "0"
        return ""

    monkeypatch.setattr(native_verify, "docker", docker)
    receipt = gate._run_container(tmp_path, suite, None, "test-image")
    assert receipt == dict(
        exit=0,
        passed=2,
        skipped=0,
        python_version=".".join(map(str, sys.version_info[:3])),
        delivered_checks_complete=False,
        delivered_checks=["test_stock.py::test_selected"],
        verdict="PASS",
    )
