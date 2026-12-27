"""Snapshot the writer's working tree as a commit on a private ref, without touching the checkout.

The developer's index, HEAD and files stay exactly as the writer left them (the change is there,
uncommitted, as after a direct session). Checks and the final re-run use the snapshot commit, so
what is verified is exactly what was captured.
"""

import os
import shutil
import subprocess
import tempfile
from itertools import islice
from pathlib import Path

from . import files as classify
from . import untrusted
from .stops import Stop

# Characters of diff in one review packet; the data block around it counts against them.
DIFF_LIMIT = 60_000 - len(untrusted.data(""))
# A diff line longer than this cannot be read by a reviewer: in a diff that would be cut,
# unchanged text is left out of it.
LONG_LINE = 2000
LONG_CONTEXT = 200  # unchanged characters kept on each side of what changed in a long line
LONG_HEAD = 400  # characters kept of a long unchanged line
LONG_CANDIDATES = 8  # long lines of the other side a long line is compared with whole for its pair
LONG_PROBE = 200  # characters compared at each end of the long lines after those
# What points Git at one repository; a command meant for a check copy must not inherit it.
LOCAL_GIT_ENV = frozenset(
    "GIT_DIR GIT_WORK_TREE GIT_COMMON_DIR GIT_INDEX_FILE GIT_OBJECT_DIRECTORY "
    "GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_SHALLOW_FILE".split()
)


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


def advanced(repo, start_head):
    """True when HEAD moved forward from `start_head` on the same history: the writer committed its
    work. That is not a lost checkout (the run's diff base is its own start snapshot, and the
    working tree is captured whole), unlike a reset, a rebase or a switch to another history."""
    now = head(repo)
    if now == start_head:
        return False
    try:
        git(repo, "merge-base", "--is-ancestor", start_head, now)
    except subprocess.CalledProcessError:
        return False
    return True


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

    `start_head` is the HEAD the run started on; a HEAD that moved anywhere but forward on the same
    history (the writer's own commits) is a safety stop. The run's first
    snapshot (parent = HEAD) records what was already uncommitted, so later diffs show only the
    writer's work, never the developer's unrelated edits. With `hidden_before` (from
    `hidden_state` at the start), hidden files the writer changed are captured too, except those
    the developer had changed locally, which are added to `withheld`.
    """
    if head(repo) != start_head and not advanced(repo, start_head):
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
            # Preserve index mtime so Git's racy-git check still hashes same-second same-size edits.
            shutil.copy2(real, index)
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


def existing_start(repo, ref, start_head):
    """The task's recorded start snapshot if it still sits on `start_head`, else None (#319)."""
    try:
        commit = git(repo, "rev-parse", "--verify", "--quiet", ref).strip()
        if not commit:
            return None
        parent = git(repo, "rev-parse", "--verify", "--quiet", f"{commit}^").strip()
    except subprocess.CalledProcessError:
        return None
    return commit if parent == start_head else None


def changed_files(repo, base, commit):
    out = git(repo, "diff", "--name-only", "--no-renames", "-z", base, commit)
    return [p for p in out.split("\0") if p]


def review_files(repo, base, commit):
    """(paths, moved): the changed paths as a reviewer reads them, and `{new: old}` for each file
    that git detects as moved. A moved file is listed once, under its new path, so it costs its
    edits and not a full deletion plus a full addition (#413). `changed_files` stays one path per
    change for the code that maps paths to history."""
    out = git(repo, "diff", "--name-status", "-M", "-z", base, commit)
    fields = [f for f in out.split("\0") if f]
    paths, moved = [], {}
    i = 0
    while i < len(fields):
        status = fields[i]
        if status[:1] in ("R", "C") and i + 2 < len(fields):
            old, new = fields[i + 1], fields[i + 2]
            if status[:1] == "R":
                moved[new] = old
            paths.append(new)
            i += 3
        elif i + 1 < len(fields):
            paths.append(fields[i + 1])
            i += 2
        else:
            break
    return paths, moved


def possible_concurrent_files(repo, files, edits, prior=None):
    """Compare paths only. Shell commands and generators can also leave unobserved edits."""
    seen = set()
    for path in edits:
        # Compare lexically, including deleted paths. Never follow a checkout symlink.
        normalized = Path(os.path.normpath(repo / path))
        if normalized.is_relative_to(repo):
            seen.add(normalized.relative_to(repo).as_posix())
    # An amendment reviews the entire task again. Carry forward earlier uncertainty
    # until that file disappears from the diff or a writer explicitly edits it.
    prior = prior or {}
    uncertain = set(prior.get("possible_concurrent_files", []))
    earlier = set(prior.get("files", [])) - uncertain
    if seen.isdisjoint(files):
        return [p for p in files if p in uncertain]
    return [p for p in files if p not in seen and p not in earlier]


def stat_summary(repo, base, commit, limit=None):
    """Compact `--stat` overview of all files changed from `base` to `commit`. Longer than `limit`
    characters, it lists the files that fit, counts the rest and keeps the totals line."""
    # The widths are given: git would otherwise take them from the caller's COLUMNS and from the
    # developer's diff.statNameWidth and diff.statGraphWidth.
    widths = ("--stat=80", "--stat-name-width=80", "--stat-graph-width=80")
    text = git(repo, "diff", *widths, "--no-color", "-M", base, commit).strip()
    if limit is None or len(text) <= limit:
        return text
    *files, totals = text.split("\n")
    listed, used = [], 0
    for line in files:
        used += len(line) + 1
        if used > limit:
            break
        listed.append(line)
    cut = f"[{len(files) - len(listed)} more changed files are not listed]"
    return "\n".join([*listed, cut, totals])


LOCKFILE = classify.LOCKFILE


def _partition_review_files(files):
    """Split changed paths into (ordered_review_files, lockfiles, generated_files).

    Production source files come first, then other non-test files, then tests, so production code
    is never crowded out by tests, lockfiles, or generated snapshots (#317, #323).
    """
    locks, generated, prod, other, tests = [], [], [], [], []
    for f in files:
        if classify.is_lockfile(f):
            locks.append(f)
        elif classify.is_generated(f):
            generated.append(f)
        elif classify.is_test(f):
            tests.append(f)
        elif classify.is_source(f) and not classify.is_fixture(f):
            prod.append(f)
        else:
            other.append(f)
    return prod + other + tests, locks, generated


def _summary_tail(repo, base, commit, locks, generated):
    parts = []
    if locks:
        stat = git(repo, "diff", "--numstat", "--no-renames", base, commit, "--", *locks).strip()
        if stat:
            parts.append("Lockfiles changed (not shown; added/removed lines):\n" + stat)
    if generated:
        stat = git(
            repo, "diff", "--numstat", "--no-renames", base, commit, "--", *generated
        ).strip()
        if stat:
            parts.append(
                "Generated/snapshot files changed (not shown; added/removed lines):\n" + stat
            )
    return ("\n" + "\n\n".join(parts) + "\n") if parts else ""


def _file_diff(repo, base, commit, path, moved=None):
    """One file's diff as git wrote it, in bytes. A moved file is diffed with its old path, so
    git pairs the two and shows the move with only its edits."""
    old = (moved or {}).get(path)
    paths = (old, path) if old else (path,)
    flag = "-M" if old else "--no-renames"
    args = ("diff", "--no-color", "--no-ext-diff", flag, base, commit, "--", *paths)
    return git(repo, *args, text=False)


def _text(raw):
    """A file's diff (`_file_diff`) as its reviewer gets it when the diff fits: all of it, with
    what is no text in it replaced."""
    return raw.decode("utf-8", "replace")


def _shortened(raw):
    """(a file's diff for a diff that is too large as git wrote it, how many of its lines were
    shortened). Lines too long to read lose unchanged text (`_shorten`), in a diff that is UTF-8
    all through: there, equal text is equal bytes. Any other diff is all of it (`_text`)."""
    try:
        return _shorten(raw.decode())
    except UnicodeDecodeError:
        return _text(raw), 0


def _shared(a, b):
    """How many leading characters `a` and `b` share, in time linear in their length."""
    low, high = 0, min(len(a), len(b))
    while low < high:
        mid = (low + high + 1) // 2
        if a[low:mid] == b[low:mid]:
            low = mid
        else:
            high = mid - 1
    return low


def _ends(a, b):
    """(before, after): the characters `a` and `b` share at their start and, of the rest, at
    their end, at the cost of reading the shorter of the two."""
    before = _shared(a, b)
    rest = min(len(a), len(b)) - before
    return before, _shared(a[len(a) - rest :][::-1], b[len(b) - rest :][::-1])


def _long(line):
    return len(line) - 1 > LONG_LINE


def _left_out(text):
    """Unchanged `text` of a long line as it is shown: the marker that counts it, or the text
    itself where that is no longer."""
    mark = f"[line shortened: {len(text)} unchanged characters left out]"
    return mark if len(mark) < len(text) else text


def _read_against(lines, removed, added):
    """{line: (before, after)} for the long lines of a run of `removed` lines and the `added`
    lines that replace it: what each shares (`_ends`) with the line of the other side it is read
    against. Which line that is only decides how much is found to be unchanged. Long lines are
    read against long lines: each of the side with fewer takes, of the free ones of the other
    side, the one it shares most with. The next LONG_CANDIDATES free ones are compared whole.
    When the best of them shares less than half of the longer of the two, the line's own other
    side may lie further on (more long lines than that came or went before it): the free ones
    after are then compared by LONG_PROBE characters at each end, and of those the one that
    shares most there and the one nearest in length (lines of one format share their ends) are
    compared whole. The probes of a pass together read at most as many characters as the lines of
    the run have, so the cost stays linear in the diff. There are two passes: first only a line
    that shares that half with its best takes it, then the rest take theirs in order, so a long
    line that came or went does not take the other side of an edited line after it. A long line
    left over is read against the line at its place in the other run, when that one is free."""
    runs = ([at for at in run if _long(lines[at])] for run in (removed, added))
    (few, free), found = sorted(runs, key=len), {}

    def nearest(text, probes):
        """(the free line `text` shares most with, what the two share, whether that is at least
        half of the longer of the two, the probes left)."""
        ends = {other: _ends(text, lines[other][1:]) for other in free[:LONG_CANDIDATES]}

        def shared(other):
            return sum(ends[other])

        def half(other):
            return 2 * shared(other) >= max(len(text), len(lines[other]) - 1)

        best = max(ends, key=shared)  # the first of equals
        if not half(best):
            head, tail, far = text[:LONG_PROBE], text[-LONG_PROBE:][::-1], {}
            for other in islice(free, LONG_CANDIDATES, LONG_CANDIDATES + probes):
                line = lines[other]
                same = _shared(head, line[1 : 1 + LONG_PROBE])
                same += _shared(tail, line[-LONG_PROBE:][::-1])
                far[other] = (same, -abs(len(line) - 1 - len(text)))
            probes -= len(far)
            if far:
                for other in (max(far, key=far.get), max(far, key=lambda at: far[at][::-1])):
                    ends[other] = _ends(text, lines[other][1:])
                best = max(ends, key=shared)
        return best, ends[best], half(best), probes

    for sure in (True, False):
        probes = sum(len(lines[at]) for at in free) // (2 * LONG_PROBE)
        for at in few:
            if at in found:
                continue
            best, ends, half, probes = nearest(lines[at][1:], probes)
            if sure and not half:
                continue
            free.remove(best)
            found[at] = found[best] = ends
    taken, left = set(found), set(free)
    for run, other in ((removed, added), (added, removed)):
        for place, at in enumerate(run):
            if at in left and place < len(other) and other[place] not in taken:
                taken.add(other[place])
                found[at] = _ends(lines[at][1:], lines[other[place]][1:])
    return found


def _shorten(chunk):
    """(text, lines): one file's diff as a reviewer can read it (#426), for a diff that would be
    cut as git wrote it, and how many of its lines were shortened. Only unchanged text is ever
    left out, and only of a line of a hunk longer than LONG_LINE (one line of a bundle or of
    minified output is megabytes), each time as a marker with its count. A removed line and the
    added line it is read against (`_read_against`) lose the start and the end they share beyond
    LONG_CONTEXT characters, and a context line keeps its first LONG_HEAD. What changed is never
    cut here: all that lies between the first and the last difference of a pair is shown, and so
    is all of a line with no other side. A diff that is too large with that is batched and cut as
    any diff. Every other line, and a diff without a long line, is returned as it was."""
    lines = chunk.split("\n")
    if not any(map(_long, lines)):
        return chunk, 0
    out, cut, hunk, i = [], 0, False, 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("@@"):
            hunk = True
        elif line.startswith("diff --git "):
            hunk = False
        if not hunk or line[:1] not in ("-", "+", " "):
            out.append(line)
            i += 1
            continue
        if line[0] == " ":
            if _long(line):
                line = line[: 1 + LONG_HEAD] + _left_out(line[1 + LONG_HEAD :])
                cut += 1
            out.append(line)
            i += 1
            continue
        # A run of removed lines and the run of added lines that replaces it; the line that says
        # a file ends without a newline belongs to neither.
        start, removed, added = i, [], []
        for sign, run in (("-", removed), ("+", added)):
            while i < len(lines) and lines[i][:1] in (sign, "\\"):
                if lines[i][0] == sign:
                    run.append(i)
                i += 1
        against = _read_against(lines, removed, added)
        for at in range(start, i):
            sign, text = lines[at][:1], lines[at][1:]
            before, after = against.get(at, (0, 0))
            first, last = max(0, before - LONG_CONTEXT), len(text) - max(0, after - LONG_CONTEXT)
            shown = sign + _left_out(text[:first]) + text[first:last] + _left_out(text[last:])
            cut += shown != lines[at]
            out.append(shown)
    return "\n".join(out), cut


def review_diff(repo, base, commit, limit=DIFF_LIMIT):
    """(text, complete): the diff a reviewer reads, prioritized production-first. Lockfiles and
    generated/snapshot files are summarized, not shown, so they cannot crowd the code out. A diff
    that exceeds `limit` as git wrote it is shown without unchanged text of its lines too long to
    read (`_shorten`); `complete` is False when the rest still exceeds `limit`."""
    files, moved = review_files(repo, base, commit)
    ordered, locks, generated = _partition_review_files(files)
    raws = [_file_diff(repo, base, commit, f, moved) for f in ordered]
    tail = _summary_tail(repo, base, commit, locks, generated)
    text = "".join(map(_text, raws)) + tail
    if len(text) <= limit:
        return text, True
    text = "".join(_shortened(raw)[0] for raw in raws) + tail
    if len(text) <= limit:
        return text, True
    return text[:limit] + "\n[diff truncated: the rest was not shown]\n", False


def review_diff_batches(
    repo, base, commit, limit=DIFF_LIMIT, max_batches=4, size=None, what="change"
):
    """Split a large diff into prioritized bounded batches so every file is reviewed (#317).

    Returns `(batches, complete)` where each batch is `(paths, diff_text)`. For diffs that fit in
    one batch (`<= limit`), returns a single batch with zero extra overhead. Several batches each
    start with a summary of the whole diff, which `what` names; it takes at most a quarter of a
    batch, so a diff of very many files still leaves the room to the code. A `size` dict is filled
    with what the batches hold of the diff (#419): its `chars` uncut, and the files `truncated` or
    `omitted` (in no batch). A diff whose batches are complete is git's own text. Only one that
    would be cut is batched again without unchanged text of its lines too long to read
    (`_shorten`, #426), which is no cut: `size` is then of that diff, and also has the
    `long_lines` shortened so in each path of a batch.
    """
    files, moved = review_files(repo, base, commit)
    ordered, locks, generated = _partition_review_files(files)
    tail = _summary_tail(repo, base, commit, locks, generated)
    raws = [_file_diff(repo, base, commit, f, moved) for f in ordered]
    size = {} if size is None else size
    size.pop("long_lines", None)  # of an earlier diff, in a dict used again
    header = None  # the summary of the whole diff, made once, for a diff of several batches

    def batched(chunks):
        nonlocal header
        per_file = list(zip(ordered, chunks, strict=True))
        full = "".join(chunks) + tail
        size.update(chars=len(full), truncated=0, omitted=0)
        if len(full) <= limit:
            return [(ordered, full)], True
        if header is None:
            overview = stat_summary(repo, base, commit, limit // 4)
            header = f"Whole {what} summary:\n{overview}\n\n" if overview else ""
        batches, complete = [], True
        cur_paths, cur_chunks, cur_len = [], [], len(header)
        for idx, (path, chunk) in enumerate(per_file):
            extra_tail = tail if idx == len(per_file) - 1 else ""
            if cur_paths and cur_len + len(chunk) + len(extra_tail) > limit:
                batches.append((cur_paths, header + "".join(cur_chunks)))
                if len(batches) >= max_batches:
                    complete = False
                    break
                cur_paths, cur_chunks, cur_len = [], [], len(header)
            room = max(1, limit - cur_len - len(extra_tail))
            if len(chunk) > room:
                cur_paths.append(path)
                cur_chunks.append(chunk[:room] + "\n[diff truncated: the rest was not shown]\n")
                cur_len += room + 42
                size["truncated"] += 1
                complete = False
            else:
                cur_paths.append(path)
                cur_chunks.append(chunk)
                cur_len += len(chunk)
        if cur_paths and len(batches) < max_batches:
            text = header + "".join(cur_chunks) + tail
            if len(text) > limit:
                text = text[:limit] + "\n[diff truncated: the rest was not shown]\n"
                complete = False
            batches.append((cur_paths, text))
        elif cur_paths:
            complete = False
        size["omitted"] = len(per_file) - sum(len(paths) for paths, _ in batches)
        return batches or [([], tail)], complete

    batches, complete = batched([_text(raw) for raw in raws])
    if complete:
        return batches, complete
    shown = [_shortened(raw) for raw in raws]
    batches, complete = batched([chunk for chunk, _ in shown])
    sent = {path for paths, _ in batches for path in paths}
    long = {f: cut for f, (_, cut) in zip(ordered, shown, strict=True) if cut and f in sent}
    if long:
        size["long_lines"] = long
    return batches, complete


def diff(repo, base, commit, limit=60000):
    text = git(repo, "diff", "--no-color", "--no-ext-diff", base, commit)
    return text if len(text) <= limit else text[:limit] + "\n[diff truncated]\n"


def materialize(repo, commit, dest):
    """Write exactly the committed tree, every tracked path of it, into `dest` (a fresh
    directory). Unlike `git archive`, `export-ignore` attributes leave nothing out.

    `dest` becomes a throwaway repository at `commit` (#373) that borrows `repo`'s objects, so a
    check that asks Git about the tree works there, and what it writes with Git stays in the copy.
    Checking out into the copy's own index records each file's stat data: nothing is hashed again.
    If that cannot be set up, `dest` gets the files alone."""
    env = {k: v for k, v in os.environ.items() if k not in LOCAL_GIT_ENV}
    meta = Path(dest) / ".git"
    try:
        common = Path(repo, git(repo, "rev-parse", "--git-common-dir").strip()).resolve()
        git(dest, "init", "-q", "--template=", env=env)
        (meta / "objects" / "info").mkdir(parents=True, exist_ok=True)
        (meta / "objects" / "info" / "alternates").write_text(f"{common / 'objects'}\n")
        if (common / "shallow").is_file():
            shutil.copyfile(common / "shallow", meta / "shallow")
        (meta / "HEAD").write_text(f"{commit}\n")
        git(dest, "read-tree", commit, env=env, timeout=600)
        git(dest, "checkout-index", "-a", "-f", "-u", env=env, timeout=900)
        return
    except (OSError, subprocess.SubprocessError):
        shutil.rmtree(meta, ignore_errors=True)
    with tempfile.TemporaryDirectory() as temp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(temp) / "index")}
        git(repo, "read-tree", commit, env=env, timeout=600)
        git(repo, "checkout-index", "-a", "-f", f"--prefix={dest}/", env=env, timeout=900)
