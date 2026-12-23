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
import queue
import re
import shlex
import subprocess
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from . import files as classify
from . import polyglot
from .capture import git
from .checks import GROUP_TEXT, frozen_copy, inside, resolve_sandbox, run_tests

LIMIT = 24
TEST_PATH = classify.TEST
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
    control: str | None = None  # the file reformatted the same way, unmutated (Python)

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
        if "\ufffd" in text:
            continue  # not UTF-8: a rewritten file would change more than the mutant
        if path.endswith(".py"):
            try:
                found = _Python(path, text, lines).generate()
                control = ast.unparse(ast.parse(text))
            except SyntaxError:
                continue
            for m in found:
                m.control = control
            mutants += found
        elif Path(path).suffix in LINE_LANGS:
            ts_found = polyglot.ast_mutants(path, text, lines)
            if ts_found is not None:
                mutants += [Mutant(**item) for item in ts_found]
            else:
                mutants += _line_mutants(path, text, lines)
    unique, seen = [], set()
    for m in sorted(mutants, key=lambda m: (PRIORITY[m.kind], m.path, m.line)):
        if m.source not in seen:
            seen.add(m.source)
            unique.append(m)
    return unique[:limit]


def _targeted_command(command, test_paths, tree):
    """Narrow a pytest command to covering `test_paths` when present in `tree` (#327)."""
    if not test_paths or "pytest" not in command:
        return None
    # Any operator, line break, unquoted parenthesis or expansion: narrowed as one plain call of
    # quoted words it would not run what was reported.
    if any(
        op in command for op in ("&&", "||", ";", "|", "\n", "$", "`")
    ) or not GROUP_TEXT.fullmatch(command):
        return None
    present = sorted({p for p in test_paths if (tree / p).is_file()})
    if not present:
        return None
    try:
        tokens = shlex.split(command)
    except ValueError:
        return None
    # Strip trailing positional test path arguments while keeping pytest flags.
    kept = []
    i = 0
    seen_pytest = False
    while i < len(tokens):
        tok = tokens[i]
        if "pytest" in tok:
            seen_pytest = True
            kept.append(tok)
            i += 1
            continue
        if not seen_pytest:
            kept.append(tok)
            i += 1
            continue
        if tok.startswith("-"):
            kept.append(tok)
            if tok in ("-k", "-m", "-p", "-c", "-o", "--rootdir", "--confcutdir") and i + 1 < len(
                tokens
            ):
                kept.append(tokens[i + 1])
                i += 2
            else:
                i += 1
            continue
        i += 1
    return " ".join(shlex.quote(t) for t in [*kept, *present])


def run(
    repo,
    commit,
    command,
    mutants,
    workers=None,
    confirm=2,
    baseline_seconds=None,
    targeted=None,
    changed=None,
    sandbox=None,
):
    """Run the tests against each mutant, reusing one frozen copy per worker (#327).

    Only concurrency/`scope` mutants repeat `1 + confirm` times (deterministic operators run once).
    When `targeted` maps a mutated path to covering test files (from `Graph.tests_for()`), those
    tests run first before falling back to the full `command`. Python mutants rewrite the whole
    file, so each such file first gets an unmutated control rewritten the same way.
    """
    workers = workers or max(1, min(8, (os.cpu_count() or 2) // 2))
    limit = int(5 * (baseline_seconds or 60) + 60)
    targeted = targeted or {}
    sandbox = sandbox or resolve_sandbox(repo)[0]

    with ExitStack() as stack:
        pool_copies = queue.Queue()
        for _ in range(workers):
            pool_copies.put(stack.enter_context(frozen_copy(repo, commit, changed=changed)))

        def passes(path, source, repeats, use_targeted=False):
            tree = pool_copies.get()
            try:
                if not inside(tree, path):
                    return None  # the file sits behind a link to the checkout: never write it
                target_file = tree / path
                orig = target_file.read_bytes() if target_file.exists() else None
                cmd = (
                    _targeted_command(command, targeted.get(path), tree) if use_targeted else None
                ) or command
                try:
                    target_file.write_text(source)
                    for _ in range(repeats):
                        res = run_tests(cmd, tree, repo, timeout=limit, sandbox=sandbox)
                        if not res["passed"]:
                            # Exit 5 in pytest means no tests collected; fall back to full command.
                            if cmd != command and res["exit"] == 5:
                                res = run_tests(command, tree, repo, timeout=limit, sandbox=sandbox)
                                if not res["passed"]:
                                    return False
                            else:
                                return False
                finally:
                    if orig is not None:
                        target_file.write_bytes(orig)
                    elif target_file.exists():
                        target_file.unlink()
                return True
            finally:
                pool_copies.put(tree)

        controls = {m.path: m.control for m in mutants if m.control is not None}
        with ThreadPoolExecutor(workers) as pool:
            checked = dict(
                zip(controls, pool.map(lambda p: passes(p, controls[p], 1), controls), strict=True)
            )
            # A control can fail by chance (a flaky suite): it must fail twice to drop the file.
            again = [p for p, ok in checked.items() if ok is False]
            checked.update(
                zip(again, pool.map(lambda p: passes(p, controls[p], 1), again), strict=True)
            )
            unreliable = sorted(p for p, ok in checked.items() if ok is False)
            usable = [m for m in mutants if m.path not in unreliable]
            outcomes = list(
                pool.map(
                    lambda m: (
                        m,
                        passes(
                            m.path,
                            m.source,
                            (1 + confirm) if m.kind == "scope" else 1,
                            use_targeted=True,
                        ),
                    ),
                    usable,
                )
            )
    skipped = [m for m, survived in outcomes if survived is None]
    survivors = [m for m, survived in outcomes if survived]
    tested = len(outcomes) - len(skipped)
    return dict(
        total=tested,
        killed=tested - len(survivors),
        survivors=[
            dict(path=m.path, line=m.line, kind=m.kind, description=m.description)
            for m in survivors
        ],
        findings=[m.finding() for m in survivors],
        unreliable=unreliable,
        skipped=len(skipped) + len(mutants) - len(usable),
    )
