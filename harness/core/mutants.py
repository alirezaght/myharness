"""Diff-targeted mutants the delivered tests must kill (#305).

From the lines a candidate changed, generate small behavior changes a careful reviewer would ask
"would the tests notice?" about, run the delivered tests against each, and report every mutant the
tests let through as a concrete finding. Nothing here knows a particular repository: operators
apply to the language, and only to changed, non-test code.

Python operators (AST): drop a guard's early exit, shorten a `with` block (locks, transactions)
at its start and before its last statement, flip a comparison, shift an integer bound, negate a
condition, and delete a side-effecting statement. Other languages get line-level operators
(comparison and boolean flips).
"""

import ast
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from .capture import git
from .checks import frozen_copy, run_tests

LIMIT = 24
TEST_PATH = re.compile(
    r"(^|/)(tests?|spec|__tests__)(/|$)|(^|/)test_[^/]*$|_test\.\w+$|\.(test|spec)\.\w+$|(^|/)conftest\.py$"
)
LINE_LANGS = {
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".go",
    ".java",
    ".kt",
    ".rb",
    ".rs",
    ".cs",
    ".php",
    ".swift",
    ".c",
    ".cc",
    ".cpp",
    ".h",
}
FLIPS = {
    ast.Lt: ast.LtE,
    ast.LtE: ast.Lt,
    ast.Gt: ast.GtE,
    ast.GtE: ast.Gt,
    ast.Eq: ast.NotEq,
    ast.NotEq: ast.Eq,
    ast.Is: ast.IsNot,
    ast.IsNot: ast.Is,
    ast.In: ast.NotIn,
    ast.NotIn: ast.In,
}
LINE_FLIPS = [
    ("<=", "<"),
    (">=", ">"),
    ("===", "!=="),
    ("!==", "==="),
    ("==", "!="),
    ("!=", "=="),
    ("&&", "||"),
    ("||", "&&"),
    ("true", "false"),
    ("false", "true"),
]
PRIORITY = {"guard": 0, "scope": 1, "bound": 2, "compare": 3, "negate": 4, "delete": 5, "line": 6}


@dataclass
class Mutant:
    path: str
    line: int
    kind: str
    description: str
    source: str  # the whole mutated file

    def finding(self):
        return (
            f"{self.path}:{self.line}: the delivered tests still pass when {self.description}. "
            f"Add or strengthen a test that fails for this change in behavior (or explain in one "
            f"line why the behavior is unobservable)."
        )


def changed_lines(repo, base, commit):
    """{path: set(line numbers in the candidate)} for added or modified lines."""
    out = git(repo, "diff", "-U0", "--no-color", "--no-renames", base, commit)
    lines, path = {}, None
    for row in out.splitlines():
        if row.startswith("+++ "):
            path = row[6:] if row.startswith("+++ b/") else None
        elif row.startswith("@@") and path:
            m = re.match(r"@@ -\S+ \+(\d+)(?:,(\d+))? @@", row)
            start, count = int(m[1]), int(m[2] if m[2] is not None else 1)
            lines.setdefault(path, set()).update(range(start, start + count))
    return {p: s for p, s in lines.items() if s and not TEST_PATH.search(p)}


def _touches(node, lines):
    end = getattr(node, "end_lineno", node.lineno)
    return any(n in lines for n in range(node.lineno, end + 1))


def _exits(body):
    return bool(body) and all(
        isinstance(s, (ast.Return, ast.Raise, ast.Continue, ast.Break)) for s in body[-1:]
    )


class _Python:
    def __init__(self, path, text, lines):
        self.path, self.text, self.lines = path, text, lines

    def _variant(self, kind, node, description, change):
        tree = ast.parse(self.text)
        target = next(
            (
                n
                for n in ast.walk(tree)
                if type(n) is type(node)
                and (n.lineno, n.col_offset) == (node.lineno, node.col_offset)
            ),
            None,
        )
        if target is None:
            return None
        if change(target, tree) is False:
            return None
        try:
            source = ast.unparse(tree)
            compile(source, self.path, "exec")
        except (SyntaxError, ValueError):
            return None
        return Mutant(self.path, node.lineno, kind, description, source)

    def generate(self):
        tree = ast.parse(self.text)
        found = []
        for node in ast.walk(tree):
            if not hasattr(node, "lineno") or not _touches(node, self.lines):
                continue
            if isinstance(node, ast.If) and _exits(node.body) and node.lineno in self.lines:
                found.append(
                    self._variant(
                        "guard",
                        node,
                        "the early exit of the check on this line is skipped",
                        lambda n, t: setattr(n, "body", [ast.Pass()]),
                    )
                )
            if isinstance(node, (ast.With, ast.AsyncWith)) and len(node.body) >= 1:
                found.append(
                    self._variant(
                        "scope",
                        node,
                        "the whole body of this `with` block runs after the block exits",
                        lambda n, t: _move_out(t, n, 0),
                    )
                )
                if len(node.body) >= 2:
                    found.append(
                        self._variant(
                            "scope",
                            node,
                            "the last statement of this `with` block runs after the block exits",
                            lambda n, t: _move_out(t, n, len(n.body) - 1),
                        )
                    )
            if (
                isinstance(node, ast.Compare)
                and node.lineno in self.lines
                and type(node.ops[0]) in FLIPS
            ):
                op = type(node.ops[0])
                found.append(
                    self._variant(
                        "compare",
                        node,
                        f"the comparison `{ast.unparse(node)}` uses {FLIPS[op].__name__} "
                        f"instead of {op.__name__}",
                        lambda n, t: n.ops.__setitem__(0, FLIPS[type(n.ops[0])]()),
                    )
                )
                for side in [node.left, *node.comparators]:
                    if isinstance(side, ast.Constant) and type(side.value) is int:
                        found.append(
                            self._variant(
                                "bound",
                                side,
                                f"the bound {side.value} in `{ast.unparse(node)}` "
                                f"becomes {side.value + 1}",
                                lambda n, t: setattr(n, "value", n.value + 1),
                            )
                        )
            if isinstance(node, (ast.If, ast.While)) and node.lineno in self.lines:
                found.append(
                    self._variant(
                        "negate",
                        node,
                        f"the condition `{ast.unparse(node.test)[:80]}` is negated",
                        lambda n, t: setattr(n, "test", ast.UnaryOp(ast.Not(), n.test)),
                    )
                )
            if (
                isinstance(node, ast.Expr)
                and isinstance(node.value, ast.Call)
                and node.lineno in self.lines
            ):
                found.append(
                    self._variant(
                        "delete",
                        node,
                        f"the call `{ast.unparse(node.value)[:80]}` is removed",
                        lambda n, t: _replace(t, n, ast.Pass()),
                    )
                )
            if (
                isinstance(node, (ast.Assign, ast.AugAssign))
                and node.lineno in self.lines
                and any(
                    isinstance(x, (ast.Subscript, ast.Attribute))
                    for x in (node.targets if isinstance(node, ast.Assign) else [node.target])
                )
            ):
                found.append(
                    self._variant(
                        "delete",
                        node,
                        f"the write `{ast.unparse(node)[:80]}` is removed",
                        lambda n, t: _replace(t, n, ast.Pass()),
                    )
                )
        return [m for m in found if m]


def _parent_body(tree, node):
    for parent in ast.walk(tree):
        for field in ("body", "orelse", "finalbody", "handlers"):
            body = getattr(parent, field, None)
            if isinstance(body, list) and any(s is node for s in body):
                return body
    return None


def _replace(tree, node, new):
    body = _parent_body(tree, node)
    if body is None:
        return False
    body[[i for i, s in enumerate(body) if s is node][0]] = new


def _move_out(tree, node, start):
    body = _parent_body(tree, node)
    if body is None:
        return False
    tail = node.body[start:]
    node.body = node.body[:start] or [ast.Pass()]
    i = [i for i, s in enumerate(body) if s is node][0]
    body[i + 1 : i + 1] = tail


def _line_mutants(path, text, lines):
    rows = text.splitlines(keepends=True)
    found = []
    for n in sorted(lines):
        if n > len(rows):
            continue
        row = rows[n - 1]
        for old, new in LINE_FLIPS:
            pattern = r"\b" + old + r"\b" if old.isalpha() else re.escape(old)
            m = re.search(pattern, row)
            if m and not row.lstrip().startswith(("//", "#", "*")):
                mutated = row[: m.start()] + new + row[m.end() :]
                found.append(
                    Mutant(
                        path,
                        n,
                        "line",
                        f"`{old}` becomes `{new}` on this line",
                        "".join(rows[: n - 1] + [mutated] + rows[n:]),
                    )
                )
                break
    return found


def generate(repo, base, commit, limit=LIMIT):
    mutants = []
    for path, lines in changed_lines(repo, base, commit).items():
        try:
            text = git(repo, "show", f"{commit}:{path}")
        except subprocess.CalledProcessError:
            continue  # deleted
        if path.endswith(".py"):
            try:
                mutants += _Python(path, text, lines).generate()
            except SyntaxError:
                continue
        elif Path(path).suffix in LINE_LANGS:
            mutants += _line_mutants(path, text, lines)
    unique, seen = [], set()
    for m in sorted(mutants, key=lambda m: (PRIORITY[m.kind], m.path, m.line)):
        if m.source not in seen:
            seen.add(m.source)
            unique.append(m)
    return unique[:limit]


def run(repo, commit, command, mutants, workers=None, confirm=2):
    """Run the tests against each mutant in its own frozen copy. A mutant survives only if the
    tests pass on it in 1 + `confirm` runs (concurrency tests are probabilistic)."""
    workers = workers or max(1, min(8, (os.cpu_count() or 2) // 2))

    def one(m):
        with frozen_copy(repo, commit) as tree:
            (tree / m.path).write_text(m.source)
            for _ in range(1 + confirm):
                result = run_tests(command, tree, repo, timeout=300)
                if not result["passed"]:
                    return m, True
        return m, False

    with ThreadPoolExecutor(workers) as pool:
        outcomes = list(pool.map(one, mutants))
    survivors = [m for m, killed in outcomes if not killed]
    return dict(
        total=len(mutants),
        killed=len(mutants) - len(survivors),
        survivors=[
            dict(path=m.path, line=m.line, kind=m.kind, description=m.description)
            for m in survivors
        ],
        findings=[m.finding() for m in survivors],
    )
