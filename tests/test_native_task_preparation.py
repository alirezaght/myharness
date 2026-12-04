import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.fixture
def checkout(tmp_path, monkeypatch):
    scripts = Path(__file__).resolve().parents[1] / "plugins/myharness/scripts"
    monkeypatch.syspath_prepend(str(scripts))
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()

    git("init", "-q")
    (repo / "service.py").write_text("value = 1\n")
    git("add", "service.py")
    git("-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "-qm", "seed")
    return repo, git, scripts


def test_preparation_preserves_inputs_and_current_tree(checkout, tmp_path):
    repo, git, scripts = checkout
    spec = tmp_path / "accepted.txt"
    spec.write_bytes(b"Implement a quoted rule.\r\nKeep all callers compatible.\r\n")
    (repo / "service.py").write_text("value = 3\n")
    nested = repo / "nested"
    nested.mkdir()
    cmd = [
        sys.executable,
        "-B",
        str(scripts / "prepare_task.py"),
        "--spec",
        str(spec),
        "--repository",
        str(nested),
    ]
    result = json.loads(subprocess.check_output([*cmd, "--route", "STANDARD"], text=True))
    packet = json.loads(Path(result["packet"]).read_bytes())
    assert result["dirty"] is True
    assert result["accepted_spec"] == packet["accepted_spec"]
    assert packet["accepted_spec"].encode() == spec.read_bytes()
    assert packet["base"] == git("rev-parse", "HEAD") and packet["dirty"]
    assert packet["tracked_path_sample"] == ["service.py"]
    assert (repo / "service.py").read_text() == "value = 3\n"
    spec.write_text("é" * 2049)
    large = json.loads(subprocess.check_output([*cmd, "--route", "STANDARD"], text=True))
    assert "accepted_spec" not in large
    assert json.loads(Path(large["packet"]).read_bytes())["accepted_spec"] == spec.read_text()
    prepare = importlib.import_module("prepare_task").prepare
    with pytest.raises(ValueError, match="name the algorithm"):
        prepare("COMPLEX", spec, repo)
    assert prepare("COMPLEX", spec, repo, "convergence")["hard_part"] == "convergence"


def test_host_pytest_runs_selected_snapshot_and_records_failure(checkout, tmp_path):
    import shutil

    if sys.platform != "darwin" and not (
        sys.platform.startswith("linux") and shutil.which("bwrap")
    ):
        pytest.skip("local sandbox unavailable")
    repo, _, _ = checkout
    pytest_host = importlib.import_module("light_pytest")
    python = Path(sys.executable)
    if not (python.parent.parent / "pyvenv.cfg").is_file():
        pytest.skip("test requires a prepared venv")
    frozen = tmp_path / "frozen"
    tests = frozen / "tests"
    tests.mkdir(parents=True)
    (frozen / "pytest.py").write_text("raise AssertionError('shadowed pytest')")
    file = tests / "test_answer.py"
    file.write_text("def test_answer(): assert 1 + 1 == 2\n")
    passing = pytest_host.run(repo, "candidate-a", frozen, python, "tests")
    assert passing["candidate"] == "candidate-a" and passing["cwd"] == str(frozen.resolve())
    assert passing["argv"][-2:] == ["--", "tests"] and passing["exit"] == 0
    file.write_text("def test_answer(): assert 1 + 1 == 3\n")
    failing = pytest_host.run(repo, "candidate-b", frozen, python, "tests")
    assert failing["exit"] == 1 and failing["verdict"] == "FAIL"
    (frozen / "pytest.ini").write_text("[pytest]\naddopts = --unsupported-option-for-regression\n")
    with pytest.raises(ValueError, match="did not complete normally .*exit 4"):
        pytest_host.run(repo, "candidate-c", frozen, python, "tests")


def test_host_python_requires_separate_matching_opt_in(checkout):
    host = importlib.import_module("light_pytest")
    policy = {"host_pytest_python": "/external/bin/python"}
    with pytest.raises(ValueError, match="opt-in"):
        host.check_opt_in(policy, None)
    with pytest.raises(ValueError, match="opt-in"):
        host.check_opt_in({}, policy["host_pytest_python"])
    host.check_opt_in(policy, policy["host_pytest_python"])


def test_venv_may_not_contain_the_candidate(checkout, tmp_path):
    repo, _, _ = checkout
    (tmp_path / "pyvenv.cfg").touch()
    (tmp_path / "bin").mkdir()
    python = tmp_path / "bin/python"
    python.symlink_to(sys.executable)
    with pytest.raises(ValueError, match="outside"):
        importlib.import_module("light_pytest").interpreter(python, repo)
