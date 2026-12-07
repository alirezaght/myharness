"""Checks never touch the developer's checkout, see every tracked file, and give a reviewer the
code rather than lockfiles."""

import subprocess
import sys

import pytest

from harness.core import capture, checks, mutants

PY = sys.executable
CALC = "def fee(n):\n    # keep this comment\n    if n > 10:\n        return 5\n    return 0\n"
TEST = "from tools.calc import fee\n\n\ndef test_fee():\n    assert fee(3) == 0\n"


def git(repo, *argv):
    return subprocess.check_output(["git", *argv], cwd=repo, text=True).strip()


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "r"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.name", "t")
    git(r, "config", "user.email", "t@t")
    # export-ignore would drop these from `git archive`; they are tracked and must be copied.
    (r / ".gitattributes").write_text("/tools export-ignore\n/tests export-ignore\n")
    (r / ".gitignore").write_text("env/\n.pytest_cache/\n")
    (r / "tools").mkdir()
    (r / "tools/__init__.py").write_text("")
    (r / "tools/calc.py").write_text("def fee(n):\n    return 0\n")
    (r / "tests").mkdir()
    (r / "tests/test_calc.py").write_text(TEST)
    git(r, "add", "-A")
    git(r, "commit", "-qm", "seed")
    base = git(r, "rev-parse", "HEAD")
    (r / "tools/calc.py").write_text(CALC)
    git(r, "commit", "-qam", "change")
    # ignored folders: a dependency environment (linked) and a cache (never linked)
    (r / "env").mkdir()
    (r / "env/marker").write_text("deps\n")
    (r / ".pytest_cache").mkdir()
    return r, base, git(r, "rev-parse", "HEAD")


def test_the_frozen_copy_has_every_tracked_file_and_links_only_dependencies(repo):
    r, base, commit = repo
    with checks.frozen_copy(r, commit) as tree:
        assert (tree / "tools/calc.py").read_text() == CALC
        assert not (tree / "tools").is_symlink() and not (tree / "tests").is_symlink()
        assert (tree / "env").is_symlink() and (tree / "env/marker").read_text() == "deps\n"
        assert not (tree / ".pytest_cache").exists(), "caches are never shared with the checkout"
        assert checks.inside(tree, "tools/calc.py") and not checks.inside(tree, "env/marker")


def test_mutants_never_write_the_developers_checkout(repo):
    r, base, commit = repo
    generated = mutants.generate(r, base, commit)
    assert generated, "the changed guard yields mutants"
    outcome = mutants.run(
        r, commit, f"{PY} -m pytest -q -p no:cacheprovider tests", generated, confirm=0
    )
    assert (r / "tools/calc.py").read_text() == CALC, "the checkout is untouched, comments too"
    assert git(r, "status", "--porcelain") == ""
    # the weak test lets the guard mutants live, which is what a mutant run should report
    assert outcome["total"] == len(generated) and outcome["survivors"]


def test_a_mutant_is_never_written_through_a_link(repo, tmp_path):
    r, base, commit = repo
    target = r / "env" / "lib.py"
    target.write_text("ORIGINAL\n")
    m = mutants.Mutant("env/lib.py", 1, "line", "x", "MUTATED\n")
    outcome = mutants.run(r, commit, "true", [m], confirm=0)
    assert target.read_text() == "ORIGINAL\n"
    assert outcome["total"] == 0 and outcome["skipped"] == 1


def test_a_test_command_that_rejects_reformatted_code_disables_that_files_mutants(repo):
    r, base, commit = repo
    # A formatter-like check: fails whenever the comment is gone (ast.unparse drops comments).
    command = "grep -q 'keep this comment' tools/calc.py"
    outcome = mutants.run(r, commit, command, mutants.generate(r, base, commit), confirm=0)
    assert outcome["unreliable"] == ["tools/calc.py"]
    assert outcome["total"] == 0, "no mutant is counted as killed by the formatting check"


def test_a_file_in_another_encoding_is_reviewed_but_not_mutated(repo):
    r, base, commit = repo
    (r / "tools/legacy.py").write_bytes("def name():\n    return 'Jos\xe9'\n".encode("latin-1"))
    git(r, "add", "-A")
    git(r, "commit", "-qm", "latin-1")
    head = git(r, "rev-parse", "HEAD")
    assert [m for m in mutants.generate(r, commit, head) if m.path == "tools/legacy.py"] == []
    text, complete = capture.review_diff(r, commit, head)
    assert complete and "tools/legacy.py" in text


def test_lockfiles_are_summarized_so_the_reviewer_sees_the_code(repo):
    r, base, commit = repo
    (r / "package-lock.json").write_text("".join(f'"pkg{i}": "1.0.{i}",\n' for i in range(9000)))
    (r / "tools/calc.py").write_text(CALC.replace("return 5", "return 6"))
    git(r, "add", "-A")
    git(r, "commit", "-qm", "deps")
    head = git(r, "rev-parse", "HEAD")
    text, complete = capture.review_diff(r, commit, head)
    assert complete and "+        return 6" in text
    assert "Lockfiles changed (not shown" in text and "9000\t0\tpackage-lock.json" in text
    (r / "tools/big.py").write_text("".join(f"X{i} = {i}\n" for i in range(9000)))
    git(r, "add", "-A")
    git(r, "commit", "-qm", "big")
    text, complete = capture.review_diff(r, head, git(r, "rev-parse", "HEAD"), limit=5000)
    assert not complete and text.endswith("[diff truncated: the rest was not shown]\n")


def test_hidden_files_are_captured_only_when_the_writer_changes_them(repo):
    r, base, commit = repo
    (r / "settings.py").write_text("DEBUG = False\n")
    (r / "local.py").write_text("TOKEN = ''\n")
    (r / "link").symlink_to("missing-target")
    git(r, "add", "settings.py", "local.py", "link")
    git(r, "commit", "-qm", "settings")
    head = git(r, "rev-parse", "HEAD")
    git(r, "update-index", "--skip-worktree", "settings.py", "local.py", "link")
    git(r, "update-index", "--assume-unchanged", "tools/calc.py")
    # the developer's hidden local edit (a secret) and a dangling hidden link
    (r / "local.py").write_text("TOKEN = 'developer-secret'\n")
    hidden = capture.hidden_state(r)
    start = capture.snapshot(r, head, head, "refs/myharness/t/start", "start", hidden)
    assert git(r, "diff", "--name-only", head, start) == ""
    # the writer edits two hidden files and the one the developer had edited
    (r / "settings.py").write_text("DEBUG = True\n")
    (r / "tools/calc.py").write_text(CALC + "\nLIMIT = 3\n")
    (r / "local.py").write_text("TOKEN = 'developer-secret'\nTIMEOUT = 3\n")
    withheld = []
    snap = capture.snapshot(r, head, start, "refs/myharness/t/round-1", "round 1", hidden, withheld)
    assert git(r, "diff", "--name-only", start, snap).split() == ["settings.py", "tools/calc.py"]
    assert withheld == ["local.py"], "reported, never shown"
    assert "developer-secret" not in git(r, "log", "-p", "--all")
    # the developer's own marks are untouched
    assert git(r, "ls-files", "-v", "settings.py").startswith("S ")
    assert git(r, "ls-files", "-v", "tools/calc.py").startswith("h ")
