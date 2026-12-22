"""Removal candidates: what a change may add without need, found without a model in the diff.

Each candidate is a question for the reviewer, cited at path:line in the commit:
- `new_file`: a new non-test source file;
- `dead_symbol`: a new function with no caller outside tests;
- `orphaned_symbol`: an existing function whose callers were removed by this change;
- `single_use`: a short new function with exactly one caller (inline it?);
- `new_layer`: a new class, or a new function that only forwards to an existing one;
- `duplicated_logic`: a new function whose normalized AST matches an existing function (#326);
- `speculative_complexity`: unrequested synchronization or retry loops when the request is not
  about concurrency/ordering (#326);
- `broad_except`: an added `except Exception`, bare `except`, `catch (Exception …)` or a catch
  that ignores the error;
- `format_only`: a changed file whose code is the same once whitespace and comments are ignored.

Only exact patterns live here. Judgment calls (a check every caller already rules out, a comment
that restates its line, a docstring on a private helper, a test that reaches into internals) are
questions on the reviewer's checklist instead.

Symbol checks read the context graph and are Python only, like the graph's call resolution;
line checks apply to every source language.
"""

import ast
import re
from collections import defaultdict
from pathlib import PurePosixPath

from . import context, coordination, polyglot, untrusted
from . import files as classify
from .capture import git
from .coordination import added_lines

KINDS = (
    "new_file",
    "dead_symbol",
    "orphaned_symbol",
    "single_use",
    "new_layer",
    "duplicated_logic",
    "speculative_complexity",
    "broad_except",
    "format_only",
)
QUESTIONS = {
    "new_file": "new file: could this live in an existing module?",
    "dead_symbol": "no caller outside tests: is it needed?",
    "orphaned_symbol": "lost all callers in this change: delete it?",
    "single_use": "one caller: inline it?",
    "new_layer": "new class or pass-through: would the existing code do?",
    "duplicated_logic": "near-duplicate of existing code: reuse the existing symbol?",
    "speculative_complexity": (
        "adds synchronization/retries the request did not ask for: remove it?"
    ),
    "broad_except": "broad or silent catch: which error is expected here?",
    "format_only": "formatting or comments only: revert this file?",
}
SINGLE_USE_LINES = 15  # a longer helper with one caller is a fair extraction, not slop
DUP_MIN_LINES = 5
DUP_THRESHOLD = 0.80
SECTION_LIMIT = 20
TEXT_CHARS = 160

HASH_COMMENT = (".py", ".rb", ".ex", ".exs")
BROAD = re.compile(
    r"^\s*except\s*(\(\s*)?(Base)?Exception\b[^:]*:|^\s*except\s*:"  # Python
    r"|\bsuppress\(\s*(Base)?Exception\b"  # contextlib.suppress
    r"|\bcatch\s*\(\s*(final\s+)?([\w.]+\.)?(Exception|Throwable)\b"  # Java, C#
    r"|\bcatch\s*\(\s*\w+\s*:\s*(Exception|Throwable)\b"  # Kotlin
    r"|\bcatch\s*(\([^)]*\))?\s*\{\s*\}"  # an empty catch block
    r"|\.catch\(\s*(\(\s*\w*\s*\)|\w+)\s*=>\s*(\{\s*\}|null|undefined)\s*\)"  # .catch(() => {})
    r"|^\s*rescue\s*(=>\s*\w+\s*)?$"  # bare Ruby rescue
)
OPEN_CATCH = re.compile(r"\bcatch\s*(\([^)]*\))?\s*\{\s*$")
# Comment lines a tool reads, so a change to one changes behaviour: they count as code.
DIRECTIVE = re.compile(
    r"^(#!|#\s*(noqa|type:|pragma|fmt:|pylint:|region|endregion)|//\s*(eslint|@ts-|prettier|"
    r"istanbul|nolint|go:)|//\s*#)",
    re.IGNORECASE,
)
SPECULATIVE_SYNC = re.compile(
    r"\b(?:threading\.)?(?:R?Lock|Semaphore|BoundedSemaphore|Condition)\(\)"
    r"|\basyncio\.Lock\(\)"
)
SYNC_REQUESTED = re.compile(
    r"\b(lock|rlock|mutex|semaphore|thread|concurren\w*|parallel|race|atomic|sync\w*)\b",
    re.IGNORECASE,
)


def _cand(kind, path, line, text, symbol=None):
    found = dict(kind=kind, path=path, line=line, text=text.strip()[:TEXT_CHARS])
    if symbol:
        found["symbol"] = symbol
    return found


def _is_test(path):
    return classify.is_test(path)


# -- symbols (Python, graph-backed) --------------------------------------------------------------
def _def_line(s, rows):
    """The `def`/`class` line of a symbol whose recorded line may be its first decorator."""
    for n in range(s.line, s.end + 1):
        if rows.get(n, "").strip()[: len(s.sig)] == s.sig:
            return n
    return s.line


def _references(name, lines):
    pattern = re.compile(rf"(?<![\w$]){re.escape(name)}(?![\w$])")
    return [(p, n) for p, n, t in lines if pattern.search(t)]


def _body(g, s, texts):
    if (g.commit, s.path) not in texts:
        texts[(g.commit, s.path)] = g.text(s.path).splitlines()
    return [row.strip() for row in texts[(g.commit, s.path)][s.line - 1 : s.end]]


def _new_symbols(new, old):
    """New non-test Python symbols. A symbol whose qualified name and body existed at base, in
    any file, was moved, not added."""
    before = defaultdict(list)
    for o in old.symbols:
        if not o.test:
            before[o.qual].append(o)
    texts = {}
    return [
        s
        for s in new.symbols
        if not s.test
        and (s.path.endswith(".py") or polyglot.supports(s.path))
        and s.id not in old.by_id
        and not any(_body(old, o, texts) == _body(new, s, texts) for o in before[s.qual])
    ]


def _ast_shingles(code_lines):
    """Normalized AST node-type + operator shingles for near-duplicate detection (#326)."""
    try:
        # Dedent class methods so ast.parse succeeds
        indent = min((len(r) - len(r.lstrip()) for r in code_lines if r.strip()), default=0)
        dedented = "\n".join(r[indent:] if len(r) >= indent else r for r in code_lines)
        tree = ast.parse(dedented)
    except (SyntaxError, ValueError, RecursionError):
        return set()
    tokens = []
    for n in ast.walk(tree):
        t = type(n).__name__
        if isinstance(n, ast.Constant) and isinstance(n.value, (str, int, float, bool)):
            tokens.append(f"{t}:{type(n.value).__name__}")
        elif isinstance(n, ast.Attribute):
            tokens.append(f"Attr:{n.attr}")
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name):
            tokens.append(f"Call:{n.func.id}")
        elif t not in ("Load", "Store", "Del", "Name", "arg", "arguments"):
            tokens.append(t)
    if len(tokens) < 8:
        return set()
    return {tuple(tokens[i : i + 3]) for i in range(len(tokens) - 2)}


def _fingerprints(graph, symbols):
    if not symbols:
        return
    cache = graph.duplicate_fingerprints
    keys = [(graph.blobs[s.path], s.line, s.end) for s in symbols]
    missing = dict.fromkeys(key[0] for key in keys if key not in cache)
    texts = context.read_blobs(graph.repo, missing) if missing else {}
    lines = {sha: text.splitlines() for sha, text in texts.items()}
    for s, key in zip(symbols, keys, strict=True):
        if key not in cache and key[0] in lines:
            cache[key] = _ast_shingles(lines[key[0]][s.line - 1 : s.end])
        yield s, cache.get(key)


def _duplicates(new, old, fresh, rows):
    """Flag newly added functions whose normalized AST matches an existing function (#326)."""

    def eligible(symbol):
        return (
            symbol.path.endswith(".py")
            and not symbol.test
            and symbol.kind == "function"
            and symbol.end - symbol.line + 1 >= DUP_MIN_LINES
        )

    def package(symbol):
        return symbol.path.rpartition("/")[0]

    candidates = [s for s in fresh if eligible(s)]
    if not candidates:
        return []
    packages = {package(s) for s in candidates}
    # Graphs are immutable per capture. Cache normalized fingerprints only, never source.
    by_pkg = old.duplicate_index
    missing = packages - by_pkg.keys()
    if missing:
        baseline = [o for o in old.symbols if eligible(o) and package(o) in missing]
        buckets = {pkg: [] for pkg in missing}
        for o, sh in _fingerprints(old, baseline):
            if sh:
                buckets[package(o)].append((o, sh))
        by_pkg.update(buckets)
    out = []
    for s, sh in _fingerprints(new, [s for s in candidates if by_pkg[package(s)]]):
        pkg = package(s)
        pool = by_pkg.get(pkg)
        if not pool:
            continue
        if not sh:
            continue
        best_sim, best_other = 0.0, None
        for o, osh in pool:
            if o.qual == s.qual and o.path == s.path:
                continue
            union = len(sh | osh)
            sim = len(sh & osh) / union if union else 0.0
            if sim > best_sim:
                best_sim, best_other = sim, o
        if best_other is not None and best_sim >= DUP_THRESHOLD:
            mine = rows.get(s.path, {})
            at = _def_line(s, mine)
            out.append(
                _cand(
                    "duplicated_logic",
                    s.path,
                    at,
                    f"{s.sig} (similar to {best_other.cite()} `{best_other.qual}`)",
                    s.qual,
                )
            )
    return out


def _symbols(new, old, fresh, added):
    """dead_symbol, single_use, new_layer and duplicated_logic for the `fresh` symbols."""
    rows = {}
    for p, n, t in added:
        rows.setdefault(p, {})[n] = t
    out = []
    for s in fresh:
        mine = rows.get(s.path, {})
        at = _def_line(s, mine)
        cite = (s.path, at, mine.get(at, s.sig))
        dunder = s.name.startswith("__") and s.name.endswith("__")
        decorated = mine.get(s.line, "").lstrip().startswith("@")
        if s.kind == "class":
            out.append(_cand("new_layer", *cite, s.qual))
        elif not dunder:
            callers = {c.id for c in new.callers.get(s.id, [])}
            uses = [r for r in _references(s.name, added) if r != (s.path, at)]
            forwards = len(s.calls) == 1 and s.end - s.line <= 2
            existing = any(t.id in old.by_id for t in new.callees.get(s.id, []))
            if not callers and not uses and not decorated:
                out.append(_cand("dead_symbol", *cite, s.qual))
            elif forwards and existing:
                out.append(_cand("new_layer", *cite, s.qual))
            elif len(callers) == 1 and len(uses) == 1 and s.end - s.line < SINGLE_USE_LINES:
                out.append(_cand("single_use", *cite, s.qual))
    out.extend(_duplicates(new, old, fresh, rows))
    return out


_ENTRY_STEMS = {"__init__", "index", "mod"}


def _referenced_outside(graph, symbol, texts, extra_paths=()):
    """Whether `symbol.name` appears in non-comment code outside `symbol`'s own definition,
    in its own file (e.g. `__all__`, callback tables) or in non-test importers."""
    pattern = re.compile(rf"(?<![\w$]){re.escape(symbol.name)}(?![\w$])")
    seen = set()
    for path in (symbol.path, *extra_paths):
        if path in seen or path not in graph.blobs:
            continue
        seen.add(path)
        if (graph.commit, path) not in texts:
            texts[(graph.commit, path)] = graph.text(path).splitlines()
        is_entry = PurePosixPath(path).stem in _ENTRY_STEMS
        for n, row in enumerate(texts[(graph.commit, path)], 1):
            if path == symbol.path and symbol.line <= n <= symbol.end:
                continue
            stripped = row.strip()
            if not stripped or _is_comment(path, row):
                continue
            if (
                path != symbol.path
                and not is_entry
                and (stripped.startswith(("import ", "from ")) or "require(" in stripped)
            ):
                continue
            if pattern.search(row):
                return True
    return False


def _orphaned(new, old, changed_paths, added):
    """Existing non-test functions that had callers at `base`, lost them because a caller file
    changed, and are no longer referenced anywhere outside their own definition."""
    if not changed_paths:
        return []
    importers = defaultdict(list)
    for src, dsts in new.import_edges.items():
        if not _is_test(src):
            for dst in dsts:
                importers[dst].append(src)
    loaded = defaultdict(set)
    for sym in new.symbols:
        if not sym.test:
            for name in sym.loads:
                loaded[name].add(sym.id)
    texts = {}
    out = []
    for s in new.symbols:
        if (
            s.test
            or s.kind != "function"
            or not (s.path.endswith(".py") or polyglot.supports(s.path))
            or s.id not in old.by_id
            or s.decorators
            or (s.name.startswith("__") and s.name.endswith("__"))
            or s.sig.lstrip().startswith("export ")
        ):
            continue
        prev_callers = old.callers.get(s.id, ())
        if not prev_callers or new.callers.get(s.id):
            continue
        if not any(c.path in changed_paths for c in prev_callers):
            continue
        if len(new.by_name.get(s.name, ())) > context.AMBIGUOUS:
            continue
        if loaded.get(s.name, set()) - {s.id}:
            continue
        if any(p != s.path or not (s.line <= n <= s.end) for p, n in _references(s.name, added)):
            continue
        extra = (*importers.get(s.path, ()), *(c.path for c in prev_callers if c.path != s.path))
        if _referenced_outside(new, s, texts, extra):
            continue
        out.append(_cand("orphaned_symbol", s.path, s.line, s.sig, s.qual))
    return out


# -- lines ---------------------------------------------------------------------------------------
def _is_comment(path, text):
    """A comment line that no tool reads; a directive (a shebang, `# noqa`, `// @ts-ignore`) is
    not one."""
    stripped = text.strip()
    marker = "#" if path.endswith(HASH_COMMENT) else "//"
    return stripped.startswith(marker) and not DIRECTIVE.match(stripped)


def _broad(source, at):
    """broad_except: a broad catch, or an empty one (also over two added lines)."""
    out = []
    for path, n, text in source:
        if BROAD.search(text) or (
            OPEN_CATCH.search(text) and at.get((path, n + 1), "").strip() == "}"
        ):
            out.append(_cand("broad_except", path, n, text))
    return out


def _speculative(source, request):
    """speculative_complexity: unrequested synchronization when request is not about concurrency."""
    if not request:
        return []
    if coordination.ORDERING.search(request) or SYNC_REQUESTED.search(request):
        return []
    return [
        _cand("speculative_complexity", path, n, text)
        for path, n, text in source
        if SPECULATIVE_SYNC.search(text)
    ]


# -- files ---------------------------------------------------------------------------------------
def _code_only(path, text):
    """The file's code with formatting and comments removed, or None when it cannot be read."""
    if path.endswith(".py"):
        directives = [row.strip() for row in text.splitlines() if DIRECTIVE.match(row.strip())]
        try:
            return ast.dump(ast.parse(text)) + "\n".join(directives)
        except (SyntaxError, ValueError, RecursionError):
            return None
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    kept = [row for row in text.splitlines() if not _is_comment(path, row)]
    return re.sub(r"\s+", "", "\n".join(kept))


def _files(repo, base, commit, new, old, added):
    status = git(repo, "diff", "--name-status", "-M", base, commit)
    # a renamed file (R<score> old new) is a move, not a new file
    rows = [row.split("\t") for row in status.splitlines() if "\t" in row]
    changed = [(parts[0], parts[-1]) for parts in rows]
    first = {}
    for p, n, t in added:
        if p not in first:
            first[p] = (n, t)
    out = []
    modified = []
    for flag, path in changed:
        if not classify.is_source(path) or _is_test(path):
            continue
        if flag == "A":
            n, t = first.get(path, (1, path))
            out.append(_cand("new_file", path, n, t))
        elif flag == "M" and path in new.blobs and path in old.blobs:
            modified.append(path)
    if modified:
        texts = context.read_blobs(
            repo, [new.blobs[p] for p in modified] + [old.blobs[p] for p in modified]
        )
        lines = context.changed_lines(repo, base, commit)
        for path in modified:
            before, after = texts.get(old.blobs[path]), texts.get(new.blobs[path])
            if before is None or after is None or before == after:
                continue
            code = _code_only(path, after)
            if code is not None and code == _code_only(path, before):
                n = min(lines.get(path) or {1})
                rows = after.splitlines()
                out.append(_cand("format_only", path, n, rows[n - 1] if n <= len(rows) else ""))
    return out


# -- entry points --------------------------------------------------------------------------------
def scan(store, repo, base, commit, new=None, old=None, request=""):
    """(removal candidates, most telling kinds first; the number of new non-test Python symbols)
    for the change from `base` to `commit`."""
    added = [a for a in added_lines(repo, base, commit) if classify.is_source(a[0])]
    source = [a for a in added if not _is_test(a[0])]
    at = {(p, n): t for p, n, t in source}
    new = new or context.Graph(store, repo, commit)
    old = old or context.Graph(store, repo, base)
    fresh = _new_symbols(new, old)
    changed_paths = {
        p for p in git(repo, "diff", "--name-only", "--no-renames", base, commit).splitlines() if p
    }
    found = (
        _files(repo, base, commit, new, old, added)
        + _symbols(new, old, fresh, source)
        + _orphaned(new, old, changed_paths, source)
        + _speculative(source, request)
        + _broad(source, at)
    )
    return sorted(found, key=lambda c: (KINDS.index(c["kind"]), c["path"], c["line"])), len(fresh)


def evidence(cands, limit=10):
    """One cited line per candidate, up to `limit`."""
    rows = []
    for c in cands[:limit]:
        name = f" `{c['symbol']}`" if c.get("symbol") else ""
        rows.append(
            f"- {c['path']}:{c['line']} {c['kind']}{name} — {QUESTIONS[c['kind']]} `{c['text']}`"
        )
    if len(cands) > limit:
        rows.append(f"- … {len(cands) - limit} more")
    return "\n".join(rows)


def reviewer_section(cands):
    """The removal candidates as a section of the reviewer's prompt; empty when there are none."""
    if not cands:
        return ""
    return (
        "## Removal candidates (Harness, from the diff)\n"
        "Each is a question for you, not a finding.\n\n"
        + untrusted.data(evidence(cands, SECTION_LIMIT))
    )
