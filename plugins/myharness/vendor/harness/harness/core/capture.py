"""Snapshot the writer's working tree as a commit on a private ref, without touching the checkout.

The developer's index, HEAD and files stay exactly as the writer left them (the change is there,
uncommitted, as after a direct session). Checks and the final re-run use the snapshot commit, so
what is verified is exactly what was captured.
"""

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .stops import Stop


def git(repo, *args, env=None, text=True, timeout=120):
    """Run git in `repo`. Text output is decoded as UTF-8 with replacement, so a file in another
    encoding never stops a run."""
    out = subprocess.check_output(
        ["git", *args], cwd=repo, env=env, stderr=subprocess.PIPE, timeout=timeout
    )
    return out.decode("utf-8", "replace") if text else out


def _index_path(repo):
    path = Path(git(repo, "rev-parse", "--git-path", "index").strip())
    return path if path.is_absolute() else Path(repo) / path


def head(repo):
    return git(repo, "rev-parse", "HEAD").strip()


def branch(repo):
    try:
        return git(repo, "symbolic-ref", "-q", "HEAD").strip()
    except subprocess.CalledProcessError:
        return None  # detached


def _hidden(repo, env=None):
    """Present files the index marks skip-worktree or assume-unchanged. `add -A` skips them, and
    developers use the marks to keep local edits (often secrets) out of Git."""
    listed = git(repo, "ls-files", "-v", "-z", env=env, timeout=900).split("\0")
    return [
        entry[2:]
        for entry in listed
        if len(entry) > 2
        and (entry[0] == "S" or entry[0].islower())
        and (Path(repo, entry[2:]).is_file() or Path(repo, entry[2:]).is_symlink())
    ]


def hidden_state(repo):
    """{path: content hash} of the hidden files, taken before the writer starts (nothing is
    written to the object store)."""
    state = {}
    files = []
    for path in _hidden(repo):
        full = Path(repo, path)
        if full.is_symlink():  # a link (dangling or not) is its target text
            state[path] = "link:" + os.readlink(full)
        else:
            files.append(path)
    if files:
        hashes = (
            subprocess.run(
                ["git", "hash-object", "--stdin-paths"],
                cwd=repo,
                input="\n".join(files).encode(),
                capture_output=True,
                check=True,
                timeout=900,
            )
            .stdout.decode()
            .split()
        )
        state.update(zip(files, hashes, strict=True))
    return state


def _index_blobs(repo, env, paths):
    out = git(repo, "ls-files", "-s", "-z", "--", *paths, env=env) if paths else ""
    blobs = {}
    for entry in out.split("\0"):
        if "\t" in entry:
            meta, path = entry.split("\t", 1)
            blobs[path] = meta.split()[1]
    return blobs


def _reveal(repo, env, before, withheld):
    """Clear the marks on the copied index for hidden files whose content changed since `before`,
    so a writer's edit to one is captured; untouched hidden files stay out of every snapshot."""
    now = hidden_state(repo)
    changed = [p for p, h in now.items() if before.get(p) != h]
    # A file the developer had already changed while hiding it holds their hidden lines too:
    # it is withheld from the snapshot (the result says so) rather than shown to anyone.
    index = _index_blobs(repo, env, changed)
    edited = {p for p in changed if before.get(p) not in (None, index.get(p))}
    edited = {p for p in edited if not before[p].startswith("link:")}
    withheld.extend(sorted(edited))
    changed = [p for p in changed if p not in edited]
    # One flag per call: given both, update-index applies only the last.
    for flag in ("--no-skip-worktree", "--no-assume-unchanged"):
        for i in range(0, len(changed), 500):
            git(repo, "update-index", flag, "--", *changed[i : i + 500], env=env)


def snapshot(repo, start_head, parent, ref, message, hidden_before=None, withheld=None):
    """Commit the working tree (tracked changes and untracked, non-ignored files) onto `parent`.

    `start_head` is the HEAD the run started on; a moved HEAD is a safety stop. The run's first
    snapshot (parent = HEAD) records what was already uncommitted, so later diffs show only the
    writer's work, never the developer's unrelated edits. With `hidden_before` (from
    `hidden_state` at the start), hidden files the writer changed are captured too, except those
    the developer had changed locally, which are added to `withheld`.
    """
    if head(repo) != start_head:
        raise Stop(
            "checkout_moved", f"HEAD is {head(repo)[:12]}, the run started at {start_head[:12]}"
        )
    with tempfile.TemporaryDirectory() as temp:
        index = Path(temp) / "index"
        env = {**os.environ, "GIT_INDEX_FILE": str(index)}
        # Start from a copy of the developer's index so unchanged files are not hashed again;
        # `add -A` from the top level then makes it match the whole working tree.
        real = _index_path(repo)
        if real.exists():
            shutil.copyfile(real, index)
        else:
            git(repo, "read-tree", parent, env=env)
        if hidden_before is not None:
            _reveal(repo, env, hidden_before, withheld if withheld is not None else [])
        git(repo, "add", "-A", "--", ":/", env=env, timeout=900)
        tree = git(repo, "write-tree", env=env, timeout=900).strip()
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


LOCKFILE = re.compile(
    r"(^|/)(package-lock\.json|npm-shrinkwrap\.json|yarn\.lock|pnpm-lock\.yaml|bun\.lockb?|"
    r"poetry\.lock|uv\.lock|Pipfile\.lock|Cargo\.lock|go\.sum|Gemfile\.lock|composer\.lock|"
    r"Package\.resolved|packages\.lock\.json|gradle\.lockfile)$"
)


def review_diff(repo, base, commit, limit=60000):
    """(text, complete): the diff a reviewer reads. Lockfiles are summarized, not shown, so they
    cannot crowd the code out; `complete` is False when the rest still exceeds `limit`."""
    files = changed_files(repo, base, commit)
    locks = [f for f in files if LOCKFILE.search(f)]
    code = [f for f in files if f not in locks]
    text = (
        git(repo, "diff", "--no-color", "--no-ext-diff", base, commit, "--", *code) if code else ""
    )
    if locks:
        stat = git(repo, "diff", "--numstat", base, commit, "--", *locks).strip()
        text += "\nLockfiles changed (not shown; added/removed lines):\n" + stat + "\n"
    if len(text) <= limit:
        return text, True
    return text[:limit] + "\n[diff truncated: the rest was not shown]\n", False


def diff(repo, base, commit, limit=60000):
    text = git(repo, "diff", "--no-color", "--no-ext-diff", base, commit)
    return text if len(text) <= limit else text[:limit] + "\n[diff truncated]\n"


def materialize(repo, commit, dest):
    """Write exactly the committed tree, every tracked path of it, into `dest` (a fresh
    directory). Unlike `git archive`, `export-ignore` attributes leave nothing out."""
    with tempfile.TemporaryDirectory() as temp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(temp) / "index")}
        git(repo, "read-tree", commit, env=env, timeout=600)
        git(repo, "checkout-index", "-a", "-f", f"--prefix={dest}/", env=env, timeout=900)
