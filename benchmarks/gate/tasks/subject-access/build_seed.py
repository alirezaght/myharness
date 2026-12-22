"""Rebuild the subject-access seed: its history, `seed.bundle`, `task.json`'s base, and the
reference fix and validation variants on it.

    python3 benchmarks/gate/tasks/subject-access/build_seed.py [SOURCE_TREE]

SOURCE_TREE is the seed's final tree (the base commit's files). Without it, that of the current
`seed.bundle` is taken, so a rework edits that tree and passes it back. The history is ten commits
with fixed messages, authors and dates, so the same trees always give the same hashes; the trees of
the earlier commits are those in the current bundle. The patches are applied to the new base and
written again; one that no longer applies stops the build.

Nothing here reaches an arm: the gate clones only `seed.bundle`. Then run
`uv run pytest -q tests/test_benchmark_task_subject_access.py` to validate the grader on the new
seed. `build_before.py` makes the old data folder of the hidden checks.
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
    ("Courtyard: residents, flats and mail of a house", "2024-01-15T10:10:00+01:00", "Ines Vogt"),
    ("Read the meters, keep a register of keys", "2024-04-08T14:20:00+02:00", "Pavel Dorn"),
    (
        "Files, lists for the office, residents from CSV files",
        "2024-09-02T09:40:00+02:00",
        "Ines Vogt",
    ),
    ("Repairs, complaints and emergency contacts", "2025-02-17T16:05:00+01:00", "Sanna Reuter"),
    (
        "Keep merged entries, and ids in the register of keys\n\n"
        "Paper and other systems have the ids of entries that were merged. History is packed now: it\n"
        "was half of the database.",
        "2025-05-26T11:30:00+02:00",
        "Pavel Dorn",
    ),
    ("Book the common rooms, put notices up in the hall", "2025-07-14T13:00:00+02:00", "Ines Vogt"),
    (
        "Meetings, votes, text messages and reminders\n\n"
        "A message knows whom it is about, and the office gets the news of the day every night.",
        "2025-09-08T10:45:00+02:00",
        "Sanna Reuter",
    ),
    (
        "Charges and statements, the city's register, webhooks, repeated requests",
        "2025-10-20T15:25:00+02:00",
        "Pavel Dorn",
    ),
    (
        "Close years, keep a trash, find residents by words\n\n"
        "Lists are UTF-8 and have a header, resident numbers keep their zeros, and the fields of the\n"
        "logs are apart, because subjects and answers have spaces.",
        "2026-01-19T09:15:00+01:00",
        "Ines Vogt",
    ),
    (
        "Back the installation up every night, door codes and links",
        "2026-03-30T12:50:00+02:00",
        "Sanna Reuter",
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
