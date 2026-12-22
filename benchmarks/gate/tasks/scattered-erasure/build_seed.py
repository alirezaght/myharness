"""Rebuild the scattered-erasure seed: its history, `seed.bundle`, `task.json`'s base, and the
reference fix and validation variants on it.

    python3 benchmarks/gate/tasks/scattered-erasure/build_seed.py [SOURCE_TREE]

SOURCE_TREE is the seed's final tree (the base commit's files). Without it, that of the current
`seed.bundle` is taken, so a rework edits that tree and passes it back. The history is nine commits
with fixed messages, authors and dates, so the same trees always give the same hashes; the trees of
the earlier commits are those in the current bundle. The patches are applied to the new base and
written again; one that no longer applies stops the build.

`oracle/before.sql` is a dump of a database file that the seed's code made: a chapter, its users, two
people and an event. Make it again when a migration of the seed changes.

Nothing here reaches an arm: the gate clones only `seed.bundle`. Then run
`uv run pytest -q tests/test_benchmark_task_scattered_erasure.py` to validate the grader on the new
seed.
"""

import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

TASK = Path(__file__).resolve().parent
SKIP = {".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".venv"}
HISTORY = [
    (
        "Roster: people, events, messages, files and invoices of a chapter",
        "2026-02-09T10:15:00+01:00",
        "Runa Holt",
    ),
    (
        "Export people and attendees as CSV files\n\n"
        "The offices compare them, so an export is a copy as of its day.",
        "2026-02-26T15:40:00+01:00",
        "Tomas Weil",
    ),
    (
        "Take people over from CSV files and from the partner federation",
        "2026-03-19T09:05:00+01:00",
        "Runa Holt",
    ),
    (
        "Log volunteer hours and report them by month",
        "2026-04-14T13:30:00+02:00",
        "Mei Okoro",
    ),
    (
        "Tell the office every night who is new\n\n"
        "Messages keep whom they name besides the person they are sent to.",
        "2026-05-07T17:20:00+02:00",
        "Tomas Weil",
    ),
    (
        "Guardians of children, and events that chapters hold together",
        "2026-05-21T11:45:00+02:00",
        "Runa Holt",
    ),
    (
        "Lend things, pay expense claims, print membership cards",
        "2026-06-04T16:10:00+02:00",
        "Mei Okoro",
    ),
    (
        "Handles and notes, and the age groups for the yearly report",
        "2026-06-18T09:30:00+02:00",
        "Tomas Weil",
    ),
    (
        "Back the installation up every night",
        "2026-07-02T14:05:00+02:00",
        "Runa Holt",
    ),
]


def git(repo, *args, env=None):
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True, env=env
    ).stdout


def folder_tree(source):
    root = Path(source)
    files = [p for p in root.rglob("*") if p.is_file() and not SKIP & set(p.parts)]
    return {str(p.relative_to(root)): p.read_text() for p in files}


def commit_tree(repo, commit):
    data = subprocess.run(
        ["git", "archive", commit], cwd=repo, check=True, capture_output=True
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        return {m.name: tar.extractfile(m).read().decode() for m in tar.getmembers() if m.isfile()}


def bundled_trees():
    """The files of each commit in the current bundle, oldest first."""
    with tempfile.TemporaryDirectory() as temp:
        git(temp, "clone", "-q", str(TASK / "seed.bundle"), "seed")
        repo = Path(temp) / "seed"
        return [commit_tree(repo, c) for c in git(repo, "rev-list", "--reverse", "HEAD").split()]


def commit_history(repo, trees):
    git(repo, "init", "-q", "-b", "main")
    for files, (message, date, author) in zip(trees, HISTORY, strict=True):
        for path in repo.iterdir():
            if path.name != ".git":
                shutil.rmtree(path) if path.is_dir() else path.unlink()
        for rel, text in files.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text)
        email = author.lower().replace(" ", ".") + "@example.com"
        env = dict(os.environ, GIT_AUTHOR_NAME=author, GIT_AUTHOR_EMAIL=email)
        env |= dict(GIT_COMMITTER_NAME=author, GIT_COMMITTER_EMAIL=email)
        env |= dict(GIT_AUTHOR_DATE=date, GIT_COMMITTER_DATE=date)
        git(repo, "add", "-A")
        git(repo, "-c", "commit.gpgsign=false", "commit", "-q", "-m", message, env=env)
    return git(repo, "rev-parse", "HEAD").strip()


def rebased_patches(repo):
    """Each patch's text against the repository's head."""
    found = {}
    for path in [TASK / "reference.patch", *sorted((TASK / "variants").glob("*.patch"))]:
        git(repo, "apply", "--3way", "--index", str(path))
        found[path] = git(
            repo, "diff", "--cached", "--no-ext-diff", "--src-prefix=a/", "--dst-prefix=b/"
        )
        git(repo, "reset", "-q", "--hard")
    return found


def main(source=None):
    trees = bundled_trees()
    if source:
        trees[-1] = folder_tree(source)
    build(trees)


def build(trees):
    with tempfile.TemporaryDirectory() as temp:
        repo = Path(temp) / "seed"
        repo.mkdir()
        base = commit_history(repo, trees)
        patches = rebased_patches(repo)
        git(repo, "bundle", "create", str(TASK / "seed.bundle"), "--all")
    for path, text in patches.items():
        path.write_text(text)
    task_file = TASK / "task.json"
    task = json.loads(task_file.read_bytes())
    task["base"] = base
    task_file.write_text(json.dumps(task, indent=2) + "\n")
    print(base)


if __name__ == "__main__":
    main(*sys.argv[1:])
