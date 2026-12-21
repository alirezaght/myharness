"""#373: the check copy is a throwaway Git repository, and the base commit is the control for
every failing check. Real commands in temporary repositories; the writer and reviewer are the
stand-in CLI from `test_core_executor.py`."""

import itertools
import subprocess
import sys
import textwrap
import types

import pytest
from test_core_executor import calls, execute, repo  # noqa: F401 - the stand-in CLI fixture

from harness.core import capture, checks

PY = sys.executable


def git(path, *args):
    return subprocess.run(
        ["git", *args], cwd=path, check=True, capture_output=True, text=True
    ).stdout


@pytest.fixture
def project(tmp_path):
    r = tmp_path / "project"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    (r / ".gitignore").write_text(".venv/\n")
    (r / "app.py").write_text("VALUE = 1\n")
    (r / "pkg").mkdir()
    (r / "pkg/mod.py").write_text("X = 2\n")
    (r / ".venv/lib").mkdir(parents=True)
    (r / ".venv/lib/dep.py").write_text("DEP = 3\n")
    git(r, "add", "-A")
    git(r, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "seed")
    return r


def test_the_check_copy_is_a_throwaway_repository_at_the_captured_commit(project):
    r = project
    hook = r / ".git/hooks/pre-commit"
    hook.write_text(f"#!/bin/sh\ntouch {r.parent / 'hook-ran'}\n")
    hook.chmod(0o755)
    head = capture.head(r)
    before = [
        git(r, "for-each-ref"),
        git(r, "rev-parse", "HEAD"),
        (r / ".git/index").read_bytes(),
        (r / ".git/config").read_text(),
        git(r, "worktree", "list"),
        git(r, "stash", "list"),
    ]
    with checks.frozen_copy(r, head) as tree:
        assert (tree / ".venv").is_symlink(), "the ignored dependency folder is linked in"
        assert git(tree, "rev-parse", "HEAD").strip() == head
        assert git(tree, "ls-files").split() == [".gitignore", "app.py", "pkg/mod.py"]
        # plumbing that does not refresh the index sees a clean tree too: nothing is stat-dirty
        git(tree, "diff-files", "--quiet")
        git(tree, "diff-index", "--quiet", "HEAD", "--")
        assert git(tree, "status", "--porcelain") == ""
        # A check that writes with Git: a commit, a ref, a stash and config, all in the copy.
        (tree / "app.py").write_text("VALUE = 2\n")
        ident = ["-c", "user.name=c", "-c", "user.email=c@c"]
        git(tree, *ident, "commit", "-qam", "made by a check")
        made = git(tree, "rev-parse", "HEAD").strip()
        git(tree, "update-ref", "refs/heads/check-branch", made)
        (tree / "app.py").write_text("VALUE = 3\n")
        git(tree, *ident, "stash")
        git(tree, "config", "check.key", "value")
    after = [
        git(r, "for-each-ref"),
        git(r, "rev-parse", "HEAD"),
        (r / ".git/index").read_bytes(),
        (r / ".git/config").read_text(),
        git(r, "worktree", "list"),
        git(r, "stash", "list"),
    ]
    assert after == before
    assert not (r.parent / "hook-ran").exists(), "no hook of the developer's repository ran"
    missing = subprocess.run(["git", "cat-file", "-e", made], cwd=r, capture_output=True)
    assert missing.returncode != 0, "the copy's commit stays in the copy"
    assert not tree.exists()


def test_a_check_that_asks_git_about_the_tree_passes_in_the_copy(project, monkeypatch):
    r = project
    # Even when Harness itself runs with Git pointed at the developer's repository.
    monkeypatch.setenv("GIT_DIR", str(r / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(r / ".git/index"))
    with checks.frozen_copy(r, capture.head(r)) as tree:
        result = checks.run_tests(
            'test "$(git ls-files | wc -l)" -eq 3 && git ls-files --error-unmatch pkg/mod.py'
            ' && test -z "$(git status --porcelain)"',
            tree,
            r,
        )
    assert result["passed"], result["tail"]
    monkeypatch.delenv("GIT_DIR")
    monkeypatch.delenv("GIT_INDEX_FILE")
    assert git(r, "status", "--porcelain") == ""


SUITE = """\
    import os, sys
    from pathlib import Path
    side = "capture" if Path("calc.py").exists() else "base"
    with open(os.environ["SUITE_LOG"], "a") as log:
        log.write(side + "\\n")
    edges = Path("test_calc.py").exists() and "test_edges" in Path("test_calc.py").read_text()
"""


def run_suite(r, monkeypatch, tmp_path, body):
    """A run whose test command is `suite.py`, committed at base, ending with `body`."""
    (r["repo"] / "suite.py").write_text(textwrap.dedent(SUITE) + textwrap.dedent(body))
    git(r["repo"], "add", "suite.py")
    git(r["repo"], "commit", "-qm", "suite")
    log = tmp_path / "suite.log"
    monkeypatch.setenv("SUITE_LOG", str(log))
    monkeypatch.setenv("FAKE_TEST_COMMAND", f"{PY} suite.py")
    store, task, run = execute(r)
    result = run.execute()
    writers = [c["prompt"] for c in calls(r) if c["role"] == "writer"]
    return result, writers, log.read_text().split()


def codes(result):
    return {n["code"] for n in result["notes"]}


def test_an_identical_failure_is_a_note_even_when_the_suite_runs_long(
    repo,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    clock = itertools.count(0, 100)  # every run of the suite measures 100 seconds
    monkeypatch.setattr(checks, "time", types.SimpleNamespace(time=lambda: next(clock)))
    result, writers, sides = run_suite(
        repo,
        monkeypatch,
        tmp_path,
        """\
        print(f"[pid {os.getpid()}] ERROR db: connection reset")  # differs on every run
        print("--- FAIL: TestLegacyRounding (0.00s)")
        print("1 failed, 4 passed")
        sys.exit(1)
        """,
    )
    assert result["rounds"] == 1 and len(writers) == 1, "no correction round"
    assert result["open_findings"] == []
    assert "preexisting_test_failure" in codes(result) and "tests_failed" not in codes(result)
    tests = result["tests"]
    assert tests["seconds"] > 45 and tests["preexisting"] is True
    assert tests["base"] == dict(passed=False, exit=1, seconds=tests["seconds"])
    assert tests["failed"] == ["TestLegacyRounding"] and tests["new_failures"] == []
    assert tests["ran"] is True
    assert result["status"] == "needs_attention", "checks that did not pass are never approved"
    assert sides == ["capture", "base"]


def test_a_runner_that_cannot_start_on_either_side_is_an_environment_failure(
    repo,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    result, writers, _ = run_suite(
        repo,
        monkeypatch,
        tmp_path,
        """\
        print("quasar-runner: refused to initialise the workspace (state 7)")
        sys.exit(3)
        """,
    )
    assert len(writers) == 1 and result["open_findings"] == []
    assert "checks_environment_failed" in codes(result)
    assert not codes(result) & {"tests_failed", "preexisting_test_failure"}
    assert result["tests"]["ran"] is None


def test_a_failure_the_base_does_not_have_goes_to_the_writer(
    repo,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    result, writers, _ = run_suite(
        repo,
        monkeypatch,
        tmp_path,
        """\
        if side == "capture" and not edges:
            print("FAILED test_calc.py::test_edges - fee(11) is not covered")
            print("1 failed, 1 passed")
            sys.exit(1)
        print("2 passed")
        """,
    )
    assert len(writers) == 2
    assert "The test suite fails on your change" in writers[1]
    assert "test_calc.py::test_edges" in writers[1]
    assert "tests_failed" in codes(result) and result["status"] == "approved"


def test_only_the_failures_the_base_does_not_have_are_sent(
    repo,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    result, writers, _ = run_suite(
        repo,
        monkeypatch,
        tmp_path,
        """\
        print("FAILED legacy/test_old.py::test_rounding - assert 0.30000000000000004 == 0.3")
        if side == "capture":
            print("FAILED test_calc.py::test_fee - assert 5 == 0")
        print(("2" if side == "capture" else "1") + " failed, 3 passed")
        sys.exit(1)
        """,
    )
    correction = writers[1]
    assert "1 new failing test(s)" in correction and "test_calc.py::test_fee" in correction
    assert "1 other failure(s) also occur on the base commit" in correction
    assert "test_rounding" not in correction
    tests = result["tests"]
    assert tests["base"]["passed"] is False and tests["base"]["exit"] == 1
    assert tests["failed"] == ["legacy/test_old.py::test_rounding", "test_calc.py::test_fee"]
    assert tests["new_failures"] == ["test_calc.py::test_fee"]
    assert tests["ran"] is True and tests["preexisting"] is False


@pytest.mark.parametrize(
    "output, code",
    [
        (
            '"FAILED test_calc.py::test_fee - the clock is frozen\\n1 failed"',
            "preexisting_test_failure",
        ),
        ('"ImportError while loading calc.py: no module named rates"', "checks_environment_failed"),
    ],
    ids=["tests-ran", "no-test-ran"],
)
def test_an_identical_failure_naming_a_changed_file_is_told_once(
    repo,  # noqa: F811
    monkeypatch,
    tmp_path,
    output,
    code,
):
    monkeypatch.setenv("FAKE_REVIEW", "risk")  # the reviewer asks for a correction round
    result, writers, sides = run_suite(
        repo, monkeypatch, tmp_path, f"print({output})\nsys.exit(1)\n"
    )
    told = "fails after your change the same way it fails on the base commit"
    assert len(writers) == 2
    assert told in writers[1] and "has not" in writers[1]
    assert not any(told in f for f in result["open_findings"]), "never sent a second time"
    assert code in codes(result) and "tests_failed" not in codes(result)
    assert sides.count("base") == 1 and sides.count("capture") == 2, "the base runs once"
