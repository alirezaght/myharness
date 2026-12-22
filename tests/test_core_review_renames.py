"""The review diff pairs a moved file with its old path, so a move costs its edits (#413)."""

import subprocess

from harness.core import capture


def git(repo, *argv):
    return subprocess.check_output(["git", *argv], cwd=repo, text=True).strip()


def body(tag, n=400):
    return "".join(f"def {tag}_{i}():\n    return {i}\n" for i in range(n))


def repo_with(tmp_path, files):
    r = tmp_path / "r"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    git(r, "config", "user.name", "t")
    git(r, "config", "user.email", "t@t")
    for rel, content in files.items():
        (r / rel).parent.mkdir(parents=True, exist_ok=True)
        (r / rel).write_text(content)
    git(r, "add", "-A")
    git(r, "commit", "-qm", "seed")
    return r, git(r, "rev-parse", "HEAD")


def move(r, old, new, content=None):
    (r / new).parent.mkdir(parents=True, exist_ok=True)
    git(r, "mv", old, new)
    if content is not None:
        (r / new).write_text(content)
    git(r, "add", "-A")
    git(r, "commit", "-qm", "move")
    return git(r, "rev-parse", "HEAD")


def test_a_moved_file_costs_its_edits_not_a_deletion_and_an_addition(tmp_path):
    big = body("a")
    r, base = repo_with(tmp_path, {"people/export.py": big, "app.py": "x = 1\n"})
    commit = move(r, "people/export.py", "privacy/export.py", big + "def added():\n    return 9\n")
    # Rename-blind, this diff deletes and adds 12 KB each, far over the limit.
    text, complete = capture.review_diff(r, base, commit, limit=4000)
    assert complete, len(text)
    assert "rename from people/export.py" in text and "rename to privacy/export.py" in text
    assert "+def added():" in text
    assert "def a_0()" not in text  # the unchanged body is not shown again


def test_the_batches_list_a_moved_file_once_under_its_new_path(tmp_path):
    big = body("b")
    r, base = repo_with(tmp_path, {"old/mod.py": big, "keep.py": "k = 1\n"})
    commit = move(r, "old/mod.py", "new/mod.py", big + "def edit():\n    return 1\n")
    batches, complete = capture.review_diff_batches(r, base, commit, limit=4000)
    assert complete and len(batches) == 1
    paths = batches[0][0]
    assert paths == ["new/mod.py"]
    assert "old/mod.py" in batches[0][1]  # named by the rename header, not as a deletion


def test_a_move_without_edits_is_shown_as_a_move(tmp_path):
    big = body("c")
    r, base = repo_with(tmp_path, {"a/x.py": big})
    commit = move(r, "a/x.py", "b/x.py")
    text, complete = capture.review_diff(r, base, commit, limit=2000)
    assert complete and "rename from a/x.py" in text
    assert "def c_0" not in text
    assert "x.py" in capture.stat_summary(r, base, commit)
    assert "=>" in capture.stat_summary(r, base, commit)


def test_an_unrelated_delete_and_add_are_not_paired(tmp_path):
    r, base = repo_with(tmp_path, {"gone.py": body("g", 60), "keep.py": "k = 1\n"})
    git(r, "rm", "-q", "gone.py")
    (r / "fresh.py").write_text("".join(f"print('z{i}')\n" for i in range(60)))
    git(r, "add", "-A")
    git(r, "commit", "-qm", "swap")
    commit = git(r, "rev-parse", "HEAD")
    paths, moved = capture.review_files(r, base, commit)
    assert moved == {}
    assert sorted(paths) == ["fresh.py", "gone.py"]
    text, complete = capture.review_diff(r, base, commit)
    assert complete and "-def g_0" in text and "+print('z0')" in text


def test_the_changed_files_still_name_one_path_per_change(tmp_path):
    big = body("d", 40)
    r, base = repo_with(tmp_path, {"a.py": big})
    commit = move(r, "a.py", "b.py", big + "# more\n")
    assert sorted(capture.changed_files(r, base, commit)) == ["a.py", "b.py"]
    paths, moved = capture.review_files(r, base, commit)
    assert paths == ["b.py"] and moved == {"b.py": "a.py"}


def test_a_move_inside_a_larger_change_keeps_the_other_files_and_the_order(tmp_path):
    big = body("e")
    r, base = repo_with(
        tmp_path, {"pkg/m.py": big, "pkg/n.py": "n = 1\n", "tests/test_n.py": "t = 1\n"}
    )
    (r / "pkg/n.py").write_text("n = 2\n")
    (r / "tests/test_n.py").write_text("t = 2\n")
    commit = move(r, "pkg/m.py", "core/m.py", big + "def tail():\n    return 0\n")
    batches, complete = capture.review_diff_batches(r, base, commit, limit=4000)
    assert complete
    paths = [p for b in batches for p in b[0]]
    assert paths == ["core/m.py", "pkg/n.py", "tests/test_n.py"]
    assert "pkg/m.py" not in paths
