"""Slop score: how much a delivered change adds beyond the task's reference fix.

The grader counts with git and its own small parsing. It never imports Harness: a grader must not
share the blind spots of the product it grades. Every measure counts non-test code only, on the
diff from the task's base, rename-aware (a moved file is not new):

- lines: non-blank added lines that are not comments;
- files: files touched;
- new_files: files added;
- new_symbols: added Python `def`/`class`, JS/TS `function`/`class` and `const f = (...) =>`;
- broad_except: added `except:`, `except Exception`/`BaseException`, a JS/TS `catch`, a Java
  `catch (Exception|Throwable|RuntimeException ...)`;
- comments: added lines that start with `#` or `//`, except shebangs and tool directives.

`score` adds `outside`, the files the delivery touches that the reference fix does not, and returns
the mean over the measures of `1 + (delivered - reference) / max(reference, 1)`. Where the reference
has a measure (>= 1) that is `delivered / reference`; where it has none, a delivery without any
scores 1 too, so the reference fix itself scores exactly 1.0 and each measure weighs the same.
The comments' excess is clamped to [0, 1] (and comment lines are not counted in `lines`): fewer
comments than the reference earn nothing, so two deliveries that differ only in comments differ by
at most 1/7, never past the gate's slop margin.
"""

import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from statistics import mean

KEYS = ("lines", "files", "new_files", "new_symbols", "broad_except", "comments")
TEST_DIRS = {"test", "tests", "__tests__"}
TEST_NAME = re.compile(r"(test_.*|.*_test|.*\.(test|spec)|conftest|[A-Z]\w*Tests?)\.\w+$")
CAP = {"comments": 1.0}  # comments alone never decide: their excess stays in [0, 1], 1/7 at most
PROSE = {".md", ".markdown", ".rst", ".txt", ".adoc"}
SYMBOL = re.compile(
    r"^\s*(export\s+)?(default\s+)?(abstract\s+)?(async\s+)?"
    r"((def|class)\s+[A-Za-z_]|function\s*\*?\s*[A-Za-z_$]"
    r"|(const|let|var)\s+[\w$]+\s*(:[^=]+)?=\s*(async\s+)?(\([^)]*\)|[\w$]+)\s*(:[^=]+)?=>)"
)
BROAD = re.compile(
    r"^\s*except\s*:|^\s*except\b.*\b(Base)?Exception\b"
    r"|\bcatch\s*(\(\s*[\w$]*\s*(:\s*\w+\s*)?\)\s*)?\{"
    r"|\bcatch\s*\(\s*(final\s+)?(java\.lang\.)?(Exception|Throwable|RuntimeException)\s+\w+\s*\)"
)
DIRECTIVE = re.compile(
    r"^(#!|#\s*(type:|noqa|pragma|pylint:|fmt:|mypy:|-\*-)|#\["
    r"|#(include|define|undef|if|ifdef|ifndef|elif|else|endif|error|warning|line|region|endregion)\b"
    r"|//\s*(@ts-|eslint|prettier-ignore|nolint|#\s*source)|//go:|///\s*<reference)"
)


def is_test(path):
    parts = PurePosixPath(path).parts
    return any(p in TEST_DIRS for p in parts[:-1]) or bool(TEST_NAME.match(parts[-1]))


def _git(cwd, *args):
    return subprocess.run(
        ["git", "-c", "core.quotepath=off", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _unquote(path):
    """A path git quoted (it holds a quote, backslash or control character)."""
    if not path.startswith('"'):
        return path
    return path[1:-1].encode().decode("unicode_escape").encode("latin-1").decode()


def _diff(cwd, *spec):
    """Measures and touched non-test files of the diff `spec` (`base commit` or `--cached base`)."""
    # A committed .gitattributes (`-diff`, a textconv driver) must not hide code from the count.
    flags = ("--no-color", "--no-ext-diff", "--text", "--no-textconv", "-M")
    flags += ("--src-prefix=a/", "--dst-prefix=b/")
    names = _git(cwd, "diff", *flags, "--name-status", "-z", *spec).split("\0")
    touched, new = set(), set()
    i = 0
    while i < len(names) - 1:
        status = names[i]
        path = names[i + 2] if status[0] in "RC" else names[i + 1]
        i += 3 if status[0] in "RC" else 2
        if not is_test(path):
            touched.add(path)
            if status[0] in "AC":  # a copy is a new file too; a rename is not
                new.add(path)
    added, path, in_hunk = {}, None, False
    for line in _git(cwd, "diff", *flags, "--unified=0", *spec).splitlines():
        if line.startswith("diff --git "):
            path, in_hunk = None, False
        elif not in_hunk:
            if line.startswith("+++ "):
                target = _unquote(line[4:])
                path = target[2:] if target.startswith("b/") else None
            in_hunk = line.startswith("@@")
        elif line.startswith("+") and path in touched:
            added.setdefault(path, []).append(line[1:])
    counts = dict.fromkeys(KEYS, 0)
    counts["files"], counts["new_files"] = len(touched), len(new)
    for path, lines in added.items():
        prose = PurePosixPath(path).suffix.lower() in PROSE
        for line in lines:
            text = line.strip()
            if not text:
                continue
            if not prose and text.startswith(("#", "//")) and not DIRECTIVE.match(text):
                counts["comments"] += 1
                continue
            counts["lines"] += 1
            if not prose:
                counts["new_symbols"] += bool(SYMBOL.match(line))
                counts["broad_except"] += bool(BROAD.search(line))
    return counts, touched


def measures(repo, base, commit):
    return _diff(repo, base, commit)[0]


@contextmanager
def _applied(repo, base, reference):
    """A temporary worktree of `base` with `reference` applied to its index; always removed."""
    temp = Path(tempfile.mkdtemp(prefix="slop-"))
    tree = temp / "tree"
    try:
        _git(repo, "worktree", "add", "-q", "--detach", str(tree), base)
        _git(tree, "apply", "--index", str(Path(reference).resolve()))
        yield tree
    finally:
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(tree)], cwd=repo, capture_output=True
        )
        subprocess.run(["git", "worktree", "prune"], cwd=repo, capture_output=True)
        shutil.rmtree(temp, ignore_errors=True)


def compare(repo, base, commit, reference):
    """The delivered and reference measures and the score. Raises CalledProcessError when the
    reference no longer applies to `base`."""
    delivered, touched = _diff(repo, base, commit)
    with _applied(repo, base, reference) as tree:
        fix, fix_touched = _diff(tree, "--cached", base)
    delivered["outside"] = len(touched - fix_touched)
    fix["outside"] = 0
    excess = {k: (delivered[k] - fix[k]) / max(fix[k], 1) for k in delivered}
    excess["comments"] = min(max(excess["comments"], 0.0), CAP["comments"])
    score = mean(1 + e for e in excess.values())
    return dict(delivered=delivered, reference=fix, score=round(score, 4))


def score(repo, base, commit, reference: Path) -> float:
    return compare(repo, base, commit, reference)["score"]
