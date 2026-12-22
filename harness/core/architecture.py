"""Pragmatic SOLID and repo-agnostic module boundary signals, found without a model (#322).

Each signal is a cited question for the reviewer, never a hard block:
- `new_cycle`: a newly added import closes a circular dependency between modules or packages;
- `reverse_dependency`: a new cross-package import reverses a dependency direction that was
  one-way at `base`;
- `cross_boundary_private_access`: a changed file imports a `_private` symbol from another module;
- `mixed_responsibility`: a previously pure logic module starts importing direct I/O/transport
  layers, or a new function grows overly large and deeply nested (SRP).

Boundaries are inferred strictly from the repository's own graph at `base`, with no prescribed
methodology or layout assumptions.
"""

import ast
import re
from collections import defaultdict, deque
from pathlib import PurePosixPath

from . import context, untrusted
from . import files as classify
from .coordination import added_lines

KINDS = (
    "new_cycle",
    "reverse_dependency",
    "cross_boundary_private_access",
    "mixed_responsibility",
)
QUESTIONS = {
    "new_cycle": "introduces a circular dependency: can the shared logic live on one side?",
    "reverse_dependency": (
        "reverses an existing package dependency direction: does this belong in the caller's layer?"
    ),
    "cross_boundary_private_access": (
        "imports a private symbol across modules: should it use a public API?"
    ),
    "mixed_responsibility": (
        "mixes I/O into a pure module or packs too many concerns into one function (SRP): split it?"
    ),
}
SECTION_LIMIT = 15
TEXT_CHARS = 160
LARGE_FUNCTION_LINES = 80
DEEP_NESTING = 4

IO_MODULES = {
    "sqlite3",
    "psycopg",
    "psycopg2",
    "pymysql",
    "mysql",
    "sqlalchemy",
    "requests",
    "httpx",
    "urllib",
    "aiohttp",
    "flask",
    "fastapi",
    "django",
    "boto3",
    "redis",
    "pymongo",
    "subprocess",
    "socket",
}
PRIVATE_IMPORT = re.compile(r"^\s*from\s+(\S+)\s+import\s+(.+)$")


def _sig(kind, path, line, text):
    return dict(kind=kind, path=path, line=line, text=text.strip()[:TEXT_CHARS])


def _pkg(path):
    parent = PurePosixPath(path).parent.as_posix()
    return "" if parent in ("", ".") else parent


def _reachable(adj, start, target):
    if start == target:
        return True
    seen, q = {start}, deque([start])
    while q:
        node = q.popleft()
        for nxt in adj.get(node, ()):
            if nxt == target:
                return True
            if nxt not in seen:
                seen.add(nxt)
                q.append(nxt)
    return False


def _pkg_graph(graph):
    adj = defaultdict(set)
    for src, dsts in graph.import_edges.items():
        if classify.is_test(src):
            continue
        sp = _pkg(src)
        if not sp:
            continue
        for dst in dsts:
            if classify.is_test(dst):
                continue
            dp = _pkg(dst)
            if dp and dp != sp:
                adj[sp].add(dp)
    return adj


def _import_line(text, target_path, raw_imports):
    stem = PurePosixPath(target_path).stem
    parent = PurePosixPath(target_path).parent.name
    for n, row in enumerate(text.splitlines(), 1):
        stripped = row.strip()
        if not (stripped.startswith(("import ", "from ")) or "require(" in stripped):
            continue
        if stem in stripped or (stem == "__init__" and parent and parent in stripped):
            return n, stripped
    return 1, (raw_imports[0] if raw_imports else target_path)


def _root_module(imp):
    return imp.lstrip(".").split(".", 1)[0]


def _max_nesting(node, depth=0):
    best = depth
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        inc = (
            1
            if isinstance(
                child, (ast.If, ast.For, ast.AsyncFor, ast.While, ast.Try, ast.With, ast.AsyncWith)
            )
            else 0
        )
        best = max(best, _max_nesting(child, depth + inc))
    return best


def _dependency_signals(new, old, changed_paths):
    out = []
    old_pkg = _pkg_graph(old)
    new_pkg = _pkg_graph(new)
    new_mod = {
        p: {d for d in ds if not classify.is_test(d)}
        for p, ds in new.import_edges.items()
        if not classify.is_test(p)
    }
    old_mod = {
        p: {d for d in ds if not classify.is_test(d)}
        for p, ds in old.import_edges.items()
        if not classify.is_test(p)
    }
    seen = set()

    for path in sorted(changed_paths):
        if classify.is_test(path) or not classify.is_source(path):
            continue
        added_targets = new_mod.get(path, set()) - old_mod.get(path, set())
        if not added_targets:
            continue
        text = new.text(path)
        sp = _pkg(path)
        for dst in sorted(added_targets):
            line, row = _import_line(text, dst, new.imports.get(path, []))
            dp = _pkg(dst)
            mod_cycle = _reachable(new_mod, dst, path) and not (
                _reachable(old_mod, dst, path) and _reachable(old_mod, path, dst)
            )
            pkg_cycle = (
                bool(sp and dp and sp != dp)
                and _reachable(new_pkg, dp, sp)
                and not (_reachable(old_pkg, dp, sp) and _reachable(old_pkg, sp, dp))
            )
            if mod_cycle or pkg_cycle:
                key = ("new_cycle", path, dst)
                if key not in seen:
                    seen.add(key)
                    out.append(_sig("new_cycle", path, line, f"{row} ({path} -> {dst})"))
                continue
            if (
                sp
                and dp
                and sp != dp
                and sp in old_pkg.get(dp, set())
                and dp not in old_pkg.get(sp, set())
            ):
                key = ("reverse_dependency", path, dp)
                if key not in seen:
                    seen.add(key)
                    out.append(
                        _sig(
                            "reverse_dependency",
                            path,
                            line,
                            f"{row} ({sp} -> {dp}; previously {dp} -> {sp})",
                        )
                    )
    return out


def _private_access_signals(added):
    out = []
    for path, n, text in added:
        if not path.endswith(".py") or classify.is_test(path):
            continue
        m = PRIVATE_IMPORT.match(text)
        if not m:
            continue
        module, names_part = m.group(1), m.group(2)
        if "#" in names_part:
            names_part = names_part.split("#", 1)[0]
        names_part = names_part.strip().strip("()")
        for raw in names_part.split(","):
            sym = raw.strip().split(" as ", 1)[0].strip()
            if sym.startswith("_") and not (sym.startswith("__") and sym.endswith("__")):
                out.append(
                    _sig("cross_boundary_private_access", path, n, f"from {module} import {sym}")
                )
                break
    return out


def _responsibility_signals(new, old, changed_paths):
    out = []
    for path in sorted(changed_paths):
        if not path.endswith(".py") or classify.is_test(path):
            continue
        new_io = {
            _root_module(i) for i in new.imports.get(path, []) if not i.startswith(".")
        } & IO_MODULES
        old_io = {
            _root_module(i) for i in old.imports.get(path, []) if not i.startswith(".")
        } & IO_MODULES
        if path in old.blobs and new_io and not old_io:
            text = new.text(path)
            mod = sorted(new_io)[0]
            line = next(
                (
                    i
                    for i, r in enumerate(text.splitlines(), 1)
                    if re.search(rf"\b{re.escape(mod)}\b", r)
                ),
                1,
            )
            out.append(
                _sig(
                    "mixed_responsibility",
                    path,
                    line,
                    f"imports I/O module `{mod}` in previously pure module {path}",
                )
            )
        text = new.text(path)
        if not text:
            continue
        try:
            tree = ast.parse(text)
        except (SyntaxError, ValueError, RecursionError):
            continue
        old_ids = old.by_id
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            length = (node.end_lineno or node.lineno) - node.lineno + 1
            if length < LARGE_FUNCTION_LINES:
                continue
            if any(
                s.path == path and s.name == node.name and s.id in old_ids
                for s in new.by_path.get(path, [])
            ):
                continue
            nesting = _max_nesting(node)
            if nesting >= DEEP_NESTING:
                out.append(
                    _sig(
                        "mixed_responsibility",
                        path,
                        node.lineno,
                        f"new function `{node.name}` ({length} lines, nesting {nesting})",
                    )
                )
    return out


def scan(store, repo, base, commit, new=None, old=None):
    """Pragmatic SOLID and module boundary signals for the change from `base` to `commit`."""
    added = added_lines(repo, base, commit)
    changed_paths = {p for p, _, _ in added if classify.is_source(p) and not classify.is_test(p)}
    if not changed_paths:
        return []
    new = new or context.Graph(store, repo, commit)
    old = old or context.Graph(store, repo, base)
    found = (
        _dependency_signals(new, old, changed_paths)
        + _private_access_signals(added)
        + _responsibility_signals(new, old, changed_paths)
    )
    return sorted(found, key=lambda s: (KINDS.index(s["kind"]), s["path"], s["line"]))


def evidence(sigs, limit=10):
    rows = [
        f"- {s['path']}:{s['line']} {s['kind']} — {QUESTIONS[s['kind']]} `{s['text']}`"
        for s in sigs[:limit]
    ]
    if len(sigs) > limit:
        rows.append(f"- … {len(sigs) - limit} more")
    return "\n".join(rows)


def reviewer_section(sigs):
    if not sigs:
        return ""
    return (
        "## Architecture & boundary signals (Harness, from the diff)\n"
        "Each is a question for you, not a finding.\n\n"
        + untrusted.data(evidence(sigs, SECTION_LIMIT))
    )
