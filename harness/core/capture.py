"""Snapshot the writer's working tree as a commit on a private ref, without touching the checkout.

The developer's index, HEAD and files stay exactly as the writer left them (the change is there,
uncommitted, as after a direct session). Checks and the final re-run use the snapshot commit, so
what is verified is exactly what was captured.
"""

import os
import subprocess
import tempfile
from pathlib import Path

from .stops import Stop


def git(repo, *args, env=None, text=True):
    return subprocess.check_output(
        ["git", *args], cwd=repo, env=env, text=text, stderr=subprocess.PIPE, timeout=60
    )


def head(repo):
    return git(repo, "rev-parse", "HEAD").strip()


def branch(repo):
    try:
        return git(repo, "symbolic-ref", "-q", "HEAD").strip()
    except subprocess.CalledProcessError:
        return None  # detached


def snapshot(repo, start_head, parent, ref, message):
    """Commit the working tree (tracked changes and untracked, non-ignored files) onto `parent`.

    `start_head` is the HEAD the run started on; a moved HEAD is a safety stop. The run's first
    snapshot (parent = HEAD) records what was already uncommitted, so later diffs show only the
    writer's work, never the developer's unrelated edits.
    """
    if head(repo) != start_head:
        raise Stop(
            "checkout_moved", f"HEAD is {head(repo)[:12]}, the run started at {start_head[:12]}"
        )
    with tempfile.TemporaryDirectory() as temp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(temp) / "index")}
        git(repo, "read-tree", parent, env=env)
        git(repo, "add", "-A", "--", ".", env=env)
        tree = git(repo, "write-tree", env=env).strip()
    commit = git(
        repo,
        "-c",
        "user.name=myharness",
        "-c",
        "user.email=harness@localhost",
        "commit-tree",
        tree,
        "-p",
        parent,
        "-m",
        message,
    ).strip()
    git(repo, "update-ref", ref, commit)
    return commit


def changed_files(repo, base, commit):
    out = git(repo, "diff", "--name-only", "--no-renames", "-z", base, commit)
    return [p for p in out.split("\0") if p]


def diff(repo, base, commit, limit=60000):
    text = git(repo, "diff", "--no-color", "--no-ext-diff", base, commit)
    return text if len(text) <= limit else text[:limit] + "\n[diff truncated]\n"


def materialize(repo, commit, dest):
    """Write exactly the committed tree into `dest` (a fresh directory)."""
    data = subprocess.check_output(
        ["git", "archive", "--format=tar", commit], cwd=repo, timeout=120
    )
    subprocess.run(["tar", "-xf", "-", "-C", str(dest)], input=data, check=True, timeout=120)
