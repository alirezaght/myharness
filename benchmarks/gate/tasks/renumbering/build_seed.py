"""Rebuild the renumbering seed: its history, `seed.bundle`, `task.json`'s base, and the
reference fix and validation variants on it.

    python3 benchmarks/gate/tasks/renumbering/build_seed.py [SOURCE_TREE]

SOURCE_TREE is the seed's final tree (the base commit's files). Without it, that of the current
`seed.bundle` is taken, so a rework edits that tree and passes it back. The history is nine commits
with fixed messages, authors and dates, so the same trees always give the same hashes; the trees of
the earlier commits are those in the current bundle. The patches are applied to the new base and
written again; one that no longer applies stops the build.

The grader runs two of the history's commits to make the data folder that its checks start from (see
`grade.py`): the fourth and the last. Keep those where they are.

Nothing here reaches an arm: the gate clones only `seed.bundle`. Then run
`uv run pytest -q tests/test_benchmark_task_renumbering.py` to validate the grader on the new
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
        "Quay: consignments, notes, users and the audit trail",
        "2024-01-15T10:00:00+01:00",
        "Ilse Brandt",
    ),
    ("Tell customers where their consignments are", "2024-01-29T14:20:00+01:00", "Ilse Brandt"),
    ("Loads, labels, scans and delivery slips", "2024-03-11T09:40:00+01:00", "Omar Reyes"),
    ("Search, saved searches and watchlists", "2024-05-06T16:05:00+02:00", "Ilse Brandt"),
    (
        "Keep messages and events in tables, pack revisions and the journal\n\n"
        "What is stored stays as it is, and whoever reads it takes both shapes.",
        "2025-04-14T11:30:00+02:00",
        "Omar Reyes",
    ),
    ("Tracking pages, changes for devices, and webhooks", "2025-06-23T13:15:00+02:00", "Jun Falk"),
    (
        "Invoices, customers' files, exports, and requests that are repeated",
        "2025-09-08T15:45:00+02:00",
        "Omar Reyes",
    ),
    (
        "Put old consignments away, hand them over to other depots, and show the board",
        "2025-11-17T10:25:00+01:00",
        "Jun Falk",
    ),
    (
        "Convert stored data with a command, and back up every night",
        "2026-01-12T09:10:00+01:00",
        "Ilse Brandt",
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
