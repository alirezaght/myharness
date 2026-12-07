"""Removal candidates: what a change may add without need, found without a model in the diff.

Each candidate is a question for the reviewer, cited at path:line in the commit:
- `new_file`: a new non-test source file;
- `dead_symbol`: a new function with no caller outside tests;
- `single_use`: a short new function with exactly one caller (inline it?);
- `new_layer`: a new class, or a new function that only forwards to an existing one;
- `broad_except`: an added `except Exception`, bare `except`, `catch (Exception …)` or a catch
  that ignores the error;
- `guaranteed_check`: an added None check on a parameter every caller passes a value for;
- `restating_comment`: an added comment whose words all appear in the next added line;
- `private_docstring`: a docstring on a new private helper;
- `format_only`: a changed file whose code is the same once whitespace and comments are ignored;
- `internal_test`: an added test line that reaches a private name of the code under test.

Symbol checks read the context graph and are Python only, like the graph's call resolution;
line checks apply to every source language.
"""

import ast
import re
import subprocess
from collections import Counter, defaultdict

from . import context
from .capture import git
from .coordination import SOURCE, TEST, added_lines

KINDS = (
    "new_file",
    "dead_symbol",
    "single_use",
    "new_layer",
    "broad_except",
    "guaranteed_check",
    "restating_comment",
    "private_docstring",
    "format_only",
    "internal_test",
)
QUESTIONS = {
    "new_file": "new file: could this live in an existing module?",
    "dead_symbol": "no caller outside tests: is it needed?",
    "single_use": "one caller: inline it?",
    "new_layer": "new class or pass-through: would the existing code do?",
    "broad_except": "broad or silent catch: which error is expected here?",
    "guaranteed_check": "every caller already passes a value: can the check go?",
    "restating_comment": "the comment repeats the next line: delete it?",
    "private_docstring": "docstring on a new private helper: does the name already say it?",
    "format_only": "formatting or comments only: revert this file?",
    "internal_test": "the test reaches into internals: test the public behavior instead?",
}
SINGLE_USE_LINES = 15  # a longer helper with one caller is a fair extraction, not slop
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
NONE_CHECK = re.compile(
    r"^\s*(?:if|elif|assert)\b.*?(?<![.\w])([A-Za-z_]\w*)\s+(?:is\s+not|is|==|!=)\s+None\b"
)
STRING = re.compile(r"""^\s*[rRbBuU]{0,2}["']""")
PRIVATE = re.compile(r"(?<![\w$])_[A-Za-z]\w*")
OWN = re.compile(r"\b(self|cls|this)\.$")
DIRECTIVE = re.compile(
    r"^(#!|#\s*(noqa|type:|pragma|fmt:|pylint:|region|endregion)|//\s*(eslint|@ts-|prettier|"
    r"istanbul|nolint|go:)|//\s*#)",
    re.IGNORECASE,
)
# The verbs a line's syntax already says, so a comment naming them restates it.
IMPLIED = [
    (re.compile(r"\+=|\+\+"), "increment add increase"),
    (re.compile(r"-=|--"), "decrement subtract decrease"),
    (re.compile(r"(?<![=!<>])=(?!=)"), "assign store update"),
    (re.compile(r"\breturn\b"), "return"),
    (re.compile(r"\b(raise|throw)\b"), "raise throw error"),
    (re.compile(r"\b(for|while)\b"), "loop iterate each"),
    (re.compile(r"\bif\b"), "check whether"),
    (re.compile(r"\b(del|delete|remove|pop)\b"), "delete remove"),
    (re.compile(r"\b(print|log|logger|console)\b"), "log print"),
    (re.compile(r"\bimport\b|\brequire\("), "import"),
    (re.compile(r"\w\s*\("), "call"),
]


def _cand(kind, path, line, text, symbol=None):
    found = dict(kind=kind, path=path, line=line, text=text.strip()[:TEXT_CHARS])
    if symbol:
        found["symbol"] = symbol
    return found


def _is_test(path):
    return bool(TEST.search(path) or context.TEST_PATH.search(path))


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


def _symbols(new, old, added):
    """dead_symbol, single_use, new_layer and private_docstring for new Python symbols. A symbol
    whose qualified name and body existed at base, in any file, was moved, not added."""
    rows = {}
    for p, n, t in added:
        rows.setdefault(p, {})[n] = t
    before = defaultdict(list)
    for o in old.symbols:
        if not o.test:
            before[o.qual].append(o)
    texts = {}
    out = []
    for s in new.symbols:
        if s.test or not s.path.endswith(".py") or s.id in old.by_id:
            continue
        if any(_body(old, o, texts) == _body(new, s, texts) for o in before[s.qual]):
            continue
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
        if s.doc and s.name.startswith("_") and not dunder:
            doc = next((n for n in range(at + 1, s.end + 1) if STRING.match(mine.get(n, ""))), None)
            if doc:
                out.append(_cand("private_docstring", s.path, doc, mine[doc], s.qual))
    return out


# -- checks the callers already guarantee --------------------------------------------------------
def _function_node(tree, s):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == s.name:
            start = min([node.lineno] + [d.lineno for d in node.decorator_list])
            if start == s.line:
                return node
    return None


def _never_none(value):
    """True when an expression cannot be None: a literal, a display or a constructor call."""
    if isinstance(value, ast.Constant):
        return value.value is not None
    if isinstance(
        value,
        (
            ast.List,
            ast.Tuple,
            ast.Dict,
            ast.Set,
            ast.JoinedStr,
            ast.Lambda,
            ast.ListComp,
            ast.DictComp,
            ast.SetComp,
            ast.GeneratorExp,
        ),
    ):
        return True
    if isinstance(value, ast.Call):
        f = value.func
        name = f.id if isinstance(f, ast.Name) else getattr(f, "attr", "")
        return name[:1].isupper()
    return False


def _passed(arg, caller):
    """True when `arg` is never None in `caller`: never-None itself, or a local name that every
    assignment in the caller binds to a never-None value."""
    if _never_none(arg):
        return True
    if not isinstance(arg, ast.Name):
        return False
    params = caller.args
    names = [a.arg for a in params.posonlyargs + params.args + params.kwonlyargs]
    names += [a.arg for a in (params.vararg, params.kwarg) if a]
    if arg.id in names:
        return False
    stores = [
        n
        for n in ast.walk(caller)
        if isinstance(n, ast.Name) and n.id == arg.id and isinstance(n.ctx, ast.Store)
    ]
    values = []
    for n in ast.walk(caller):
        if isinstance(n, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == arg.id for t in n.targets
        ):
            values.append(n.value)
        elif isinstance(n, ast.AnnAssign) and getattr(n.target, "id", None) == arg.id and n.value:
            values.append(n.value)
    return bool(values) and len(values) == len(stores) and all(map(_never_none, values))


def _call_args(fn, s, caller):
    """(line, {parameter: argument}) for every call of `s` in `caller`, or None when any call
    cannot be read."""
    params = [a.arg for a in fn.args.posonlyargs + fn.args.args]
    method = "." in s.qual and params[:1] in (["self"], ["cls"])
    calls = [n for n in ast.walk(caller) if isinstance(n, ast.Call) and _callee(n.func) == s.name]
    if not calls:
        return None
    bound = []
    for call in calls:
        if any(isinstance(a, ast.Starred) for a in call.args) or any(
            k.arg is None for k in call.keywords
        ):
            return None
        shift = 1 if method and isinstance(call.func, ast.Attribute) else 0
        args = dict(zip(params[shift:], call.args, strict=False))
        args.update((k.arg, k.value) for k in call.keywords)
        bound.append((call.lineno, args))
    return bound


def _callee(func):
    return getattr(func, "id", None) or getattr(func, "attr", None)


def _call_sites(new, tree, name):
    """Counter of (path, line) of the calls to `name` in the non-test Python files at the commit,
    or None when a file reads the name without calling it (a callback, an alias), imports it under
    another name, or cannot be searched or parsed. Imports, comments and strings are not uses."""
    try:
        out = git(new.repo, "grep", "-l", "-w", "-F", "-e", name, new.commit, "--", "*.py")
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return None
    sites = Counter()
    for row in out.splitlines():
        path = row.removeprefix(f"{new.commit}:")
        if _is_test(path):
            continue
        t = tree(path) if path in new.blobs else None  # an unindexed file cannot be checked
        if t is None:
            return None
        if any(
            isinstance(n, ast.ImportFrom)
            and any(a.name == name and a.asname not in (None, name) for a in n.names)
            for n in ast.walk(t)
        ):
            return None  # calls through the alias are invisible here and to the graph
        calls = [n for n in ast.walk(t) if isinstance(n, ast.Call) and _callee(n.func) == name]
        funcs = {id(c.func) for c in calls}
        for n in ast.walk(t):
            if (
                isinstance(n, (ast.Name, ast.Attribute))
                and _callee(n) == name
                and isinstance(n.ctx, ast.Load)
                and id(n) not in funcs
            ):
                return None
        sites.update((path, c.lineno) for c in calls)
    return sites


def _guaranteed(new, added):
    """A None check on a parameter is guaranteed only when the function is reached through the
    graph's callers alone (no module-level call, no reference passed as a callback), the parameter
    still holds the caller's value at the check (no store before it, nor in a loop around it), and
    every call passes a never-None value."""
    out, trees = [], {}

    def tree(path):
        if path not in trees:
            try:
                trees[path] = ast.parse(new.text(path))
            except (SyntaxError, ValueError, RecursionError):
                trees[path] = None
        return trees[path]

    for path, n, text in added:
        m = NONE_CHECK.match(text)
        if not m or not path.endswith(".py"):
            continue
        inside = [
            s
            for s in new.by_path.get(path, [])
            if s.kind == "function" and not s.test and s.line <= n <= s.end
        ]
        if not inside:
            continue
        s = max(inside, key=lambda x: x.line)
        fn = tree(path) and _function_node(tree(path), s)
        callers = {c.id: c for c in new.callers.get(s.id, [])}
        if not fn or not callers:
            continue
        param = m[1]
        loops = [
            x
            for x in ast.walk(fn)
            if isinstance(x, (ast.For, ast.AsyncFor, ast.While)) and x.lineno <= n <= x.end_lineno
        ]
        stores = [
            x
            for x in ast.walk(fn)
            if isinstance(x, ast.Name) and x.id == param and isinstance(x.ctx, ast.Store)
        ]
        if any(
            x.lineno < n or any(loop.lineno <= x.lineno <= loop.end_lineno for loop in loops)
            for x in stores
        ):
            continue  # the check may test a value the function assigned, not the caller's
        expected = Counter()
        safe = True
        for c in callers.values():
            node = tree(c.path) and _function_node(tree(c.path), c)
            bound = node and _call_args(fn, s, node)
            if not bound or not all(param in b and _passed(b[param], node) for _, b in bound):
                safe = False
                break
            expected.update((c.path, line) for line, _ in bound)
        sites = _call_sites(new, tree, s.name) if safe else None
        if sites is not None and all(count <= expected[at] for at, count in sites.items()):
            out.append(_cand("guaranteed_check", path, n, text, s.qual))
    return out


# -- lines ---------------------------------------------------------------------------------------
def _comment(path, text):
    stripped = text.strip()
    marker = "#" if path.endswith(HASH_COMMENT) else "//"
    if not stripped.startswith(marker) or DIRECTIVE.match(stripped):
        return None
    return stripped[len(marker) :]


def _implied(text):
    found = set(context.words(text))
    for pattern, verbs in IMPLIED:
        if pattern.search(text):
            found.update(verbs.split())
    return found


def _lines(source, at):
    out = []
    for path, n, text in source:
        if BROAD.search(text):
            out.append(_cand("broad_except", path, n, text))
        elif OPEN_CATCH.search(text) and at.get((path, n + 1), "").strip() == "}":
            out.append(_cand("broad_except", path, n, text))
        body = _comment(path, text)
        nxt = at.get((path, n + 1))
        if body is not None and nxt is not None and _comment(path, nxt) is None:
            said = context.words(body)
            if said and set(said) <= _implied(nxt):
                out.append(_cand("restating_comment", path, n, text))
    return out


def _internal_tests(new, added):
    internal = {s.name for s in new.symbols if not s.test}
    for path, names in new.module_assigns.items():
        if not _is_test(path):
            internal.update(names)
    own = {}

    def defined_in(path):
        """Names the test file defines itself: its helpers, fixtures and assignments."""
        if path not in own:
            facts = context.facts_for(path, new.text(path))
            names = set(facts["assigns"])
            for sym in facts["symbols"]:
                names.add(sym["name"])
                names.update(sym["assigns"])
            own[path] = names
        return own[path]

    out = []
    for path, n, text in added:
        if not _is_test(path):
            continue
        for m in PRIVATE.finditer(text):
            if (
                m[0] in internal
                and m[0] not in defined_in(path)
                and not OWN.search(text[: m.start()])
            ):
                out.append(_cand("internal_test", path, n, text, m[0]))
                break
    return out


# -- files ---------------------------------------------------------------------------------------
def _code_only(path, text):
    """The file's code with formatting and comments removed, or None when it cannot be read."""
    if path.endswith(".py"):
        try:
            return ast.dump(ast.parse(text))
        except (SyntaxError, ValueError, RecursionError):
            return None
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    kept = [row for row in text.splitlines() if _comment(path, row) is None]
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
        if not SOURCE.search(path) or _is_test(path):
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
def candidates(store, repo, base, commit):
    """Removal candidates for the change from `base` to `commit`, most telling kinds first."""
    added = [a for a in added_lines(repo, base, commit) if SOURCE.search(a[0])]
    source = [a for a in added if not _is_test(a[0])]
    at = {(p, n): t for p, n, t in source}
    new = context.Graph(store, repo, commit)
    old = context.Graph(store, repo, base)
    found = (
        _files(repo, base, commit, new, old, added)
        + _symbols(new, old, source)
        + _guaranteed(new, source)
        + _lines(source, at)
        + _internal_tests(new, added)
    )
    return sorted(found, key=lambda c: (KINDS.index(c["kind"]), c["path"], c["line"]))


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
        "Each is a question for you, not a finding.\n\n" + evidence(cands, SECTION_LIMIT)
    )
