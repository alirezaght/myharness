"""Governed context graph: the cited code, tests, decisions and earlier findings a writer and a
reviewer need, chosen in code and given to each at the moment it needs them.

Built without model calls from the repository at one commit:
- nodes: files, symbols (functions, classes, methods), tests, and memory written back after every
  run (the developer's clarifications, findings raised by tests, mutants and reviewers, and the
  changes earlier tasks made);
- edges: defines, calls, imports, covers (a test calls a symbol or requests its route), co-changed
  (from history) and about (memory to the files it concerns).

Governance:
- provenance: every line is cited as path:line at a named commit, or as task and source;
- freshness: facts are cached by blob hash, so a changed file is read again; memory recorded
  against a file that has changed since is labelled as such;
- access: only tracked files are read; secret-like paths and vendored folders never are;
- budget: each packet has a size budget, and what was given is saved with the task; memory is
  pruned where it is written, to a cap per file and per repository.

The writer's packet comes before its first edit: the code, tests, decisions and earlier findings
most related to the request. The reviewer's packet comes with each review: what the diff relies on
and does not show (definitions it calls, shared state, callers, covering tests) and what earlier
tasks recorded about the files it touches. What a review still could not see is served once,
from the same capture and under the same rules (`evidence`).
"""

import ast
import functools
import json
import keyword
import re
import subprocess
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from . import checks, polyglot, untrusted
from . import files as classify
from .capture import git

VERIFICATION = "verification"  # the memory kind of a test command that passed in the check copy
CHECKOUT = "{checkout}"  # stands for the checkout's path in it: linked worktrees share memory
FACTS_VERSION = 5
MAX_BYTES = 256_000
MAX_FILES = 20_000
WRITER_BUDGET = 6_000  # characters, about 1.5k tokens
REVIEWER_BUDGET = 12_000  # about 3k tokens
EVIDENCE_BUDGET = 12_000  # the code served once for what a review could not see (#377)
EXCERPT_LINES = 14
EVIDENCE_LINES = 60
AMBIGUOUS = 4  # a call name with more definitions than this is not linked
TEST_PATH = classify.TEST

SCHEMA = """
create table if not exists context_facts (key text primary key, facts text not null);
create table if not exists context_memory (
  id integer primary key, task text not null, kind text not null, source text not null,
  text text not null, paths text not null, blobs text not null, commit_sha text,
  status text not null, created real not null);
create table if not exists context_memory_paths (
  memory_id integer not null, path text not null, scope text not null);
create index if not exists idx_context_memory_paths on context_memory_paths(scope, path);
"""

# Never read: a secret-like file name, or anything under a secret-like directory.
SECRET = classify.SECRET
SKIP = classify.SKIP
CODE = {
    ".py",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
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
    ".scala",
    ".c",
    ".cc",
    ".cpp",
    ".h",
    ".hpp",
}
# Suffixes whose code can call each other directly; any other suffix is a family of its own.
_FAMILIES = (
    {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"},
    {".java", ".kt", ".scala"},
    {".c", ".cc", ".cpp", ".h", ".hpp"},
)


@functools.cache
def family(path):
    """The language family of `path`: a call is linked by name only within one (#334)."""
    suffix = PurePosixPath(path).suffix.lower()
    return next((min(f) for f in _FAMILIES if suffix in f), suffix)


# Families where code in another directory is reached only through an import the file states.
# In the others (a shared namespace or autoloading) a file calls code it never names.
_STATED = {family("x" + s) for s in (".py", ".js", ".go", ".java", ".rs", ".c")}
_QUOTED_IMPORT = re.compile(
    r"""(?:\b(?:from|import|require|require_relative|include|use)\b\s*\(?\s*|\#\s*include\s*)"""
    r"""['"<]([^'"<>\n]{1,200})['">]"""
)
_NAMED_IMPORT = re.compile(
    r"^\s*(?:import|using|use)\s+(?:static\s+)?([A-Za-z_][\w.:\\]*)", re.MULTILINE
)
_IMPORT_BLOCK = re.compile(r"^\s*import\s*\(([^)]*)\)", re.MULTILINE)
_SEGMENT = re.compile(r"[\w-]+")
_ENTRY_FILES = {"index", "__init__", "mod"}  # a file that stands for its directory


def stated_imports(text):
    """Every module a file's text says it imports, as written: quoted (`from "x"`, `require("x")`,
    `#include "x.h"`, a Go import block) or named (`import a.b.C`, `use a::b`)."""
    found = [m[1] for m in _QUOTED_IMPORT.finditer(text)]
    found += [m[1] for m in _NAMED_IMPORT.finditer(text)]
    for block in _IMPORT_BLOCK.finditer(text):
        found += re.findall(r"""["`]([^"`\n]{1,200})["`]""", block[1])
    return sorted(set(found))[:200]


def _import_names(raw):
    """(the module names an import ends in, the names one step before): `a/b/consent.js` ends in
    `consent`; `com.x.consent.Store` ends in `Store`, with `consent` before it."""
    last, before = set(), set()
    for imp in raw:
        parts = _SEGMENT.findall(imp)
        if len(parts) > 1 and "." + parts[-1].lower() in CODE:
            parts.pop()  # the file's suffix
        if parts:
            last.add(parts[-1])
        if len(parts) > 1:
            before.add(parts[-2])
    return last, before


STOP = set(
    """the and for with that this from into must should will would can are was were been being
    have has had not but all any each every only also than then them they their there here when
    where which while what who how why use used using make made new add added keep kept same
    other such its our out over under about above below more most less least one two three very
    just like via per may might does did doing done get set run runs""".split()
)
KEYWORDS = {
    "if",
    "for",
    "while",
    "switch",
    "catch",
    "return",
    "function",
    "new",
    "typeof",
    "sizeof",
    "await",
    "yield",
    "super",
    "elif",
    "not",
    "and",
    "or",
    "def",
    "class",
    "lambda",
    "with",
    "assert",
    "in",
    "is",
    "fn",
    "func",
    "match",
}
_DEFS = [
    re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s+(\w+)\s*\("),
    re.compile(
        r"^\s*(?:export\s+)?(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s+)?"
        r"(?:function\b|\([^)]*\)\s*(?::[^=]+)?=>|\w+\s*=>)"
    ),
    re.compile(
        r"^\s*(?:export\s+)?(?:default\s+)?(?:(?:public|private|protected|internal|abstract|"
        r"static|final|sealed|data|open)\s+)*(?:class|interface|struct|enum|trait)\s+(\w+)"
    ),
    re.compile(r"^func\s+(?:\([^)]*\)\s*)?(\w+)\s*[\[(]"),
    re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?fn\s+(\w+)"),
    re.compile(r"^\s*def\s+(?:self\.)?(\w+[?!]?)"),
    re.compile(
        r"^\s*(?:(?:public|private|protected|internal|override|open|suspend|inline)\s+)*"
        r"fun\s+(?:<[^>]+>\s*)?(?:\w+\.)?(\w+)\s*\("
    ),
    re.compile(
        r"^\s*(?:(?:public|private|protected|internal|static|final|abstract|virtual|override|"
        r"async|synchronized)\s+)+[\w<>\[\],.?\s]*?\b(\w+)\s*\([^;]*$"
    ),
    re.compile(r"^\s{2,}(?:async\s+)?(?:static\s+)?(\w+)\s*\([^)]*\)\s*\{\s*$"),
]
_TEST_BLOCK = re.compile(r"""^\s*(?:it|test)(?:\.\w+)?\(\s*(['"`])(.+?)\1""")
_ROUTE_VERBS = polyglot.HTTP_METHODS | {"route", "all"}
_REQUEST_VERBS = polyglot.HTTP_METHODS | {"request"}
_BODY_CALL = re.compile(
    rf"""\.\s*(?P<verb>{"|".join(sorted(_ROUTE_VERBS))})\s*\("""
    r"""\s*(?P<quote>['"`])(?P<path>/[^'"`\n]*)(?P=quote)"""
    r"""|(?P<string>['"`])(?:\\.|(?!(?P=string))[^\\\n])*(?P=string)"""
    r"""|//[^\n]*|\#[^\n]*|/\*[\s\S]*?\*/|(?P<call>\b[A-Za-z_]\w*)\s*\(""",
    re.IGNORECASE,
)


# -- words --------------------------------------------------------------------------------------
def _stem(word):
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def words(text):
    """Lower-case content words of `text`, splitting snake and camel case."""
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text or "")
    out = []
    for w in re.findall(r"[A-Za-z][A-Za-z0-9]*", text):
        w = w.lower()
        if len(w) >= 3 and w not in STOP:
            out.append(_stem(w))
    return out


# -- facts for one file (cached by blob) --------------------------------------------------------
def _own(node):
    """Nodes of a definition's own body and arguments, not those of nested definitions."""
    stack = list(node.body) + ([node.args] if hasattr(node, "args") else [])
    while stack:
        n = stack.pop()
        yield n
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            stack.extend(ast.iter_child_nodes(n))


def _decorator_name(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _decorator_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    return None


def _fstring(node):
    return "".join(
        v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else "1"
        for v in node.values
    )


def _python_request(call, verb):
    kwargs = {kw.arg: kw.value for kw in call.keywords}
    position = 0
    if verb == "request":
        method = call.args[0] if call.args else kwargs.get("method")
        if not isinstance(method, ast.Constant) or not isinstance(method.value, str):
            return None
        verb = method.value.lower()
        position = 1
    if verb not in polyglot.HTTP_METHODS:
        return None
    url = (
        call.args[position] if len(call.args) > position else kwargs.get("url", kwargs.get("path"))
    )
    if isinstance(url, ast.JoinedStr):
        path = _fstring(url)
    elif isinstance(url, ast.Constant) and isinstance(url.value, str):
        path = url.value
    else:
        return None
    return (verb, path) if path.startswith("/") and len(path) <= 200 else None


def python_facts(text):
    tree = ast.parse(text)
    lines = text.splitlines()
    symbols, imports, assigns = [], [], {}

    def visit(node, stack, package_scope):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.Import, ast.ImportFrom)):
                if isinstance(child, ast.Import):
                    imports.extend(a.name for a in child.names)
                else:
                    module = "." * child.level + (child.module or "")
                    imports.append(module)
                    imports.extend(f"{module.rstrip('.')}.{a.name}" for a in child.names)
            if isinstance(child, (ast.Assign, ast.AnnAssign)) and package_scope:
                targets = child.targets if isinstance(child, ast.Assign) else [child.target]
                for t in targets:
                    if isinstance(t, ast.Name):
                        assigns.setdefault(t.id, child.lineno)
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                calls, loads, requests, local = set(), set(), set(), {}
                unresolved_requests = set()
                for sub in _own(child):
                    if isinstance(sub, ast.Call):
                        f = sub.func
                        name = f.id if isinstance(f, ast.Name) else getattr(f, "attr", None)
                        if isinstance(f, ast.Attribute) and name.lower() in _REQUEST_VERBS:
                            if isinstance(f.value, (ast.Dict, ast.DictComp)):
                                continue
                            if request := _python_request(sub, name.lower()):
                                requests.add(request)
                            else:
                                unresolved_requests.add(name)
                        elif name:
                            calls.add(name)
                    elif isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
                        loads.add(sub.id)
                    elif isinstance(sub, (ast.Assign, ast.AnnAssign)):
                        targets = sub.targets if isinstance(sub, ast.Assign) else [sub.target]
                        for t in targets:
                            if isinstance(t, ast.Name):
                                local.setdefault(t.id, sub.lineno)
                keys, decorators = [], []
                for d in child.decorator_list:
                    target = d.func if isinstance(d, ast.Call) else d
                    dec_name = _decorator_name(target)
                    if dec_name:
                        decorators.append(dec_name)
                    if isinstance(d, ast.Call):
                        f = d.func
                        verb = (getattr(f, "attr", None) or getattr(f, "id", None) or "").lower()
                        verbs = [verb]
                        if verb == "route":
                            for kw in d.keywords:
                                if kw.arg == "methods" and isinstance(
                                    kw.value, (ast.List, ast.Tuple, ast.Set)
                                ):
                                    methods = [
                                        el.value.lower()
                                        for el in kw.value.elts
                                        if isinstance(el, ast.Constant)
                                        and isinstance(el.value, str)
                                    ]
                                    if methods and len(methods) == len(kw.value.elts):
                                        verbs = methods
                        keys += [
                            f"{method} {a.value}"
                            for method in verbs
                            for a in d.args
                            if isinstance(a, ast.Constant) and isinstance(a.value, str)
                        ]
                start = min([child.lineno] + [d.lineno for d in child.decorator_list])
                doc = ast.get_docstring(child) or ""
                symbols.append(
                    dict(
                        name=child.name,
                        qual=".".join([*stack, child.name]),
                        kind="class" if isinstance(child, ast.ClassDef) else "function",
                        line=start,
                        end=child.end_lineno or child.lineno,
                        sig=lines[child.lineno - 1].strip()[:160],
                        doc=doc.strip().split("\n")[0][:160],
                        calls=sorted(calls | unresolved_requests),
                        loads=sorted(loads - calls - unresolved_requests)[:80],
                        requests=sorted(requests)[:60],
                        unresolved_requests=sorted(unresolved_requests - calls),
                        keys=keys,
                        decorators=decorators,
                        assigns=local,
                    )
                )
                visit(child, [*stack, child.name], False)
            elif not isinstance(child, (ast.Import, ast.ImportFrom)):
                visit(child, stack, package_scope)

    visit(tree, [], True)
    return dict(symbols=symbols, imports=imports, assigns=assigns)


def generic_facts(text):
    lines = text.splitlines()
    starts = []
    for n, row in enumerate(lines, 1):
        m = _TEST_BLOCK.match(row)
        if m:
            starts.append((n, m[2], "test", row))
            continue
        for pattern in _DEFS:
            m = pattern.match(row)
            if m and m[1] not in KEYWORDS:
                kind = (
                    "class"
                    if re.search(r"\b(class|interface|struct|enum|trait)\b", row)
                    else ("function")
                )
                starts.append((n, m[1], kind, row))
                break
    symbols = []
    for i, (n, name, kind, row) in enumerate(starts):
        end = (starts[i + 1][0] - 1) if i + 1 < len(starts) else len(lines)
        body = "\n".join(lines[n - 1 : end])
        calls, routes = set(), []
        for match in _BODY_CALL.finditer(body):
            if match["verb"]:
                routes.append((match["verb"].lower(), match["path"]))
            elif match["call"] and match["call"] not in KEYWORDS:
                calls.add(match["call"])
        symbols.append(
            dict(
                name=name,
                qual=name,
                kind=kind,
                line=n,
                end=end,
                sig=row.strip()[:160],
                doc="",
                calls=sorted(calls - {name}),
                loads=[],
                requests=sorted(
                    {r for r in routes if r[0] in polyglot.HTTP_METHODS and len(r[1]) <= 200}
                )[:60],
                keys=[f"{verb} {path}" for verb, path in routes],
                assigns={},
            )
        )
    imports = re.findall(r"""(?:from\s+|require\(\s*|import\s+)['"](\.{1,2}/[^'"]+)['"]""", text)
    return dict(symbols=symbols, imports=imports, assigns={})


def facts_for(path, text):
    try:
        if path.endswith(".py"):
            return python_facts(text)
        ts_facts = polyglot.extract_facts(path, text)
        facts = ts_facts if ts_facts is not None else generic_facts(text)
        return dict(facts, stated=stated_imports(text))
    except (SyntaxError, ValueError, RecursionError):
        return dict(symbols=[], imports=[], assigns={})


# -- git ----------------------------------------------------------------------------------------
def cited_sources(repo, commit, paths):
    """Read bounded, exact tracked paths, including templates outside the symbol graph."""
    safe = {
        p
        for p in paths
        if isinstance(p, str)
        and p
        and len(p) < 512
        and not p.startswith("/")
        and ".." not in p.split("/")
        and not any(ord(c) < 32 for c in p)
        and not SECRET.search(p)
        and not SKIP.search(p)
    }
    if not safe:
        return {}
    raw = subprocess.check_output(
        ["git", "--literal-pathspecs", "ls-tree", "-zl", commit, "--", *sorted(safe)],
        cwd=repo,
        timeout=10,
    )
    blobs = {}
    for entry in raw.decode("utf8", "replace").split("\0"):
        meta, _, path = entry.partition("\t")
        if path not in safe:
            continue
        mode, kind, sha, size = meta.split()
        if mode in ("100644", "100755") and kind == "blob" and int(size) <= MAX_BYTES:
            blobs[path] = sha
    texts = read_blobs(repo, blobs.values())
    return {path: texts[sha].splitlines() for path, sha in blobs.items() if sha in texts}


def _tree(repo, commit):
    """{path: blob} of indexable files at `commit`."""
    out = subprocess.run(
        ["git", "ls-tree", "-r", "-l", "-z", "--full-tree", commit],
        cwd=repo,
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8", "replace")
    files = {}
    for entry in out.split("\0"):
        if not entry or "\t" not in entry:
            continue
        meta, path = entry.split("\t", 1)
        mode, kind, sha, size = meta.split()
        if kind != "blob" or mode == "120000" or size == "-" or int(size) > MAX_BYTES:
            continue
        if SECRET.search(path) or SKIP.search(path):
            continue
        if "." + path.rsplit(".", 1)[-1] in CODE:
            files[path] = sha
        if len(files) >= MAX_FILES:
            break
    return files


def read_blobs(repo, shas):
    """{sha: text} for text blobs; binary content is skipped."""
    found = {}
    shas = list(dict.fromkeys(shas))
    for i in range(0, len(shas), 500):
        chunk = shas[i : i + 500]
        out = subprocess.run(
            ["git", "cat-file", "--batch"],
            cwd=repo,
            input="".join(s + "\n" for s in chunk).encode(),
            capture_output=True,
            check=True,
        ).stdout
        at = 0
        for _ in chunk:
            nl = out.index(b"\n", at)
            header = out[at:nl].split()
            if len(header) < 3 or header[1] != b"blob":
                at = nl + 1
                continue
            size = int(header[2])
            data = out[nl + 1 : nl + 1 + size]
            at = nl + 1 + size + 1
            if b"\0" not in data[:8000]:
                found[header[0].decode()] = data.decode("utf-8", "replace")
    return found


def _cochange(repo, commit, paths, limit=300):
    try:
        out = git(
            repo, "log", "-n", str(limit), "--no-merges", "--name-only", "--format=%x00", commit
        )
    except subprocess.CalledProcessError:
        return {}
    pairs = defaultdict(Counter)
    for block in out.split("\0"):
        files = [f for f in block.split("\n") if f in paths]
        if 2 <= len(files) <= 30:
            for a in files:
                for b in files:
                    if a != b:
                        pairs[a][b] += 1
    return pairs


# -- the graph ----------------------------------------------------------------------------------
@dataclass
class Symbol:
    path: str
    name: str
    qual: str
    kind: str
    line: int
    end: int
    sig: str
    doc: str
    calls: list
    loads: list
    requests: list
    keys: list
    assigns: dict
    test: bool
    decorators: list = field(default_factory=list)
    unresolved_requests: list = field(default_factory=list)

    @property
    def id(self):
        return f"{self.path}::{self.qual}"

    def cite(self):
        return f"{self.path}:{self.line}"


def resolve_imports(path, raw_imports, blobs):
    """Resolve raw import strings from `path` to tracked file paths in `blobs` (#321)."""
    targets = set()
    parent = PurePosixPath(path).parent
    if path.endswith(".py"):
        for imp in raw_imports:
            if not imp:
                continue
            dots = len(imp) - len(imp.lstrip("."))
            rest = imp[dots:]
            parts = [p for p in rest.split(".") if p]
            if dots:
                base = parent
                for _ in range(dots - 1):
                    if str(base) in ("", "."):
                        base = None
                        break
                    base = base.parent
                if base is None:
                    continue
                for n in (len(parts), max(0, len(parts) - 1)):
                    sub = parts[:n]
                    prefix = base.joinpath(*sub) if sub else base
                    if str(prefix) in ("", "."):
                        continue
                    hits = [
                        c
                        for c in (f"{prefix.as_posix()}.py", f"{prefix.as_posix()}/__init__.py")
                        if c in blobs and c != path
                    ]
                    if hits:
                        targets.update(hits)
                        break
            elif parts:
                for n in (len(parts), max(1, len(parts) - 1)):
                    rel = "/".join(parts[:n])
                    hits = [
                        c
                        for root in ("", "src/", "lib/")
                        for c in (f"{root}{rel}.py", f"{root}{rel}/__init__.py")
                        if c in blobs and c != path
                    ]
                    if hits:
                        targets.update(hits)
                        break
        return targets
    for imp in raw_imports:
        if not imp.startswith("."):
            continue
        joined = PurePosixPath(parent, imp)
        parts = []
        for part in joined.parts:
            if part == ".":
                continue
            if part == "..":
                if parts:
                    parts.pop()
            else:
                parts.append(part)
        if not parts:
            continue
        stem = "/".join(parts)
        for suffix in (
            "",
            ".ts",
            ".tsx",
            ".js",
            ".jsx",
            ".mjs",
            ".cjs",
            "/index.ts",
            "/index.tsx",
            "/index.js",
        ):
            cand = stem + suffix
            if cand in blobs and cand != path:
                targets.add(cand)
                break
    return targets


def _route_pattern(path):
    if not path.startswith("/"):
        return None
    parts = re.split(r"(<[^>]+>|\{[^}]+\}|:\w+)", path)
    body = "".join(
        "[^/]+" if re.fullmatch(r"<[^>]+>|\{[^}]+\}|:\w+", p) else re.escape(p) for p in parts
    )
    return re.compile(body + r"/?(\?.*)?")


class Graph:
    def __init__(self, store, repo, commit):
        self.repo, self.commit = repo, commit
        started = time.time()
        self.blobs = _tree(repo, commit)
        self.duplicate_index = {}
        self.duplicate_fingerprints = {}
        self._locations = {}
        for path in self.blobs:
            file = PurePosixPath(path)
            directory = file.parent
            module = directory.name if file.stem in _ENTRY_FILES else file.stem
            self._locations[path] = (str(directory), directory.name, module)
        facts = self._facts(store)
        self.symbols, self.module_assigns, self.imports, self.import_edges = [], {}, {}, {}
        self.import_names = {}
        self.import_texts = {}
        # {name: [(path, line, end)]} of what a test file defines beside its tests (#425)
        self.helpers = defaultdict(list)
        for path, data in facts.items():
            test = bool(TEST_PATH.search(path))
            self.module_assigns[path] = data.get("assigns", {})
            raw_imports = data.get("imports", [])
            self.imports[path] = raw_imports
            self.import_edges[path] = resolve_imports(path, raw_imports, self.blobs)
            self.import_names[path] = _import_names([*raw_imports, *data.get("stated", [])])
            self.import_texts[path] = [*raw_imports, *data.get("stated", [])]
            for s in data["symbols"]:
                is_test = s["kind"] == "test" or (test and s["name"].lower().startswith("test"))
                if test and not is_test:
                    # fixtures and helpers in test files are not code under test
                    self.helpers[s["name"]].append((path, s["line"], s["end"]))
                    continue
                self.symbols.append(Symbol(path=path, test=is_test, **s))
        self.by_name = defaultdict(list)
        for s in self.symbols:
            if not s.test:
                self.by_name[s.name].append(s)
        # A common name can have thousands of declarations. A caller with no
        # imports in a language with explicit imports can reach only its directory.
        self._local_candidates = defaultdict(list)
        for name, defs in self.by_name.items():
            if len(defs) > AMBIGUOUS:
                for sym in defs:
                    lang = family(sym.path)
                    if lang in _STATED:
                        self._local_candidates[name, lang, self._locations[sym.path][0]].append(sym)
        self.by_path = defaultdict(list)
        for s in self.symbols:
            self.by_path[s.path].append(s)
        self.callees, self.callers = defaultdict(list), defaultdict(list)
        self.covers, self.covered_by = defaultdict(set), defaultdict(set)
        routes = defaultdict(list)
        route_ids = set()
        for target in self.symbols:
            if target.test:
                continue
            for key in target.keys:
                verb, _, path = key.partition(" ")
                if verb in _ROUTE_VERBS and (pattern := _route_pattern(path)):
                    first = path[1:].partition("/")[0]
                    # Non-literal first segments need the general matcher.
                    bucket = None if any(c in first for c in "<{:?") else first
                    routes[bucket].append((target, verb, pattern))
                    route_ids.add(target.id)
        resolved = {}
        last_path = None
        for s in self.symbols:
            if s.path != last_path:
                resolved.clear()
                last_path = s.path
            for name in s.calls:
                pair = (name, s.path)
                if pair not in resolved:
                    resolved[pair] = self._resolve(name, s.path)
                for target in resolved[pair]:
                    if target is s:
                        continue
                    if s.test:
                        if name in s.unresolved_requests and target.id in route_ids:
                            continue
                        self.covers[s.id].add(target.id)
                        self.covered_by[target.id].add(s.id)
                    else:
                        self.callees[s.id].append(target)
                        self.callers[target.id].append(s)
            if s.test:
                for method, text in s.requests:
                    first = text[1:].partition("?")[0].partition("/")[0]
                    for bucket in (first, None):
                        for target, verb, pattern in routes.get(bucket, ()):
                            if (verb == method or verb in ("route", "all")) and pattern.fullmatch(
                                text
                            ):
                                self.covers[s.id].add(target.id)
                                self.covered_by[target.id].add(s.id)
        self.by_id = {s.id: s for s in self.symbols}
        self._cochange = None
        self.seconds = round(time.time() - started, 2)

    @property
    def cochange(self):
        if self._cochange is None:
            self._cochange = _cochange(self.repo, self.commit, set(self.blobs))
        return self._cochange

    def _facts(self, store):
        keys = {
            path: (
                f"{FACTS_VERSION}:{sha}:"
                f"{'py' if path.endswith('.py') else 'ts' if polyglot.supports(path) else 'x'}"
            )
            for path, sha in self.blobs.items()
        }
        found = {}
        with store._db() as db:
            db.executescript(SCHEMA)
            want = list(set(keys.values()))
            for i in range(0, len(want), 500):
                chunk = want[i : i + 500]
                marks = ",".join("?" * len(chunk))
                query = f"select key, facts from context_facts where key in ({marks})"
                rows = db.execute(query, chunk).fetchall()
                found.update((k, json.loads(f)) for k, f in rows)
        missing = {p: self.blobs[p] for p, k in keys.items() if k not in found}
        if missing:
            texts = read_blobs(self.repo, missing.values())
            new = {}
            for path, sha in missing.items():
                if keys[path] in new:
                    continue
                text = texts.get(sha)
                new[keys[path]] = (
                    facts_for(path, text)
                    if text is not None
                    else dict(symbols=[], imports=[], assigns={})
                )
            with store._db() as db:
                db.executemany(
                    "insert or replace into context_facts values (?,?)",
                    [(k, json.dumps(v)) for k, v in new.items()],
                )
            found.update(new)
        self.parsed = len(new) if missing else 0
        self.cached = len(keys) - len(missing)
        self.shared = len(missing) - self.parsed
        return {path: found[k] for path, k in keys.items()}

    def _resolve(self, name, path):
        candidates = self.by_name.get(name, [])
        if (
            len(candidates) > AMBIGUOUS
            and not self.import_edges.get(path)
            and not any(self.import_names[path])
            and family(path) in _STATED
        ):
            key = name, family(path), self._locations[path][0]
            local = self._local_candidates.get(key, [])
            same = [c for c in local if c.path == path]
            return same or (local if len(local) <= AMBIGUOUS else [])
        same = [c for c in candidates if c.path == path]
        if same:
            return same
        imported = self.import_edges.get(path)
        if imported:
            matched = [c for c in candidates if c.path in imported]
            if matched:
                return matched
        # by name alone: only code the caller's language can call, so `accept` in a TypeScript
        # module is never the `accept` of a Python or Go one (#334)
        own = family(path)
        candidates = [c for c in candidates if family(c.path) == own]
        if own in _STATED:
            # and only code the file can reach: beside it, or in a module it says it imports
            candidates = [c for c in candidates if self._reaches(path, c.path)]
        return candidates if len(candidates) <= AMBIGUOUS else []

    def _reaches(self, path, target):
        directory, package, module = self._locations[target]
        if self._locations[path][0] == directory:
            return True
        names = self.import_names.get(path)
        if not names:
            return False
        last, before = names
        return module in last or package in last or module in before

    def text(self, path):
        return (
            read_blobs(self.repo, [self.blobs[path]]).get(self.blobs[path], "")
            if path in self.blobs
            else ""
        )

    def tests_for(self, symbol_ids):
        counts = Counter()
        for sid in symbol_ids:
            for t in self.covered_by.get(sid, ()):
                counts[t] += 1
        return sorted(
            (self.by_id[t] for t in counts),
            key=lambda t: (-counts[t.id], t.path, t.line, t.qual),
        )


# -- memory (written back after a run) ----------------------------------------------------------
# Memory is bounded where it is written (#375). Recall shows 8 rows of the newest 500 it reads and
# one run writes about 15 rows on a file at most: a file keeps its last few runs, a repository
# four times what one recall reads. A resolved finding is a problem already fixed, so it goes
# after a quarter of a year whatever the caps say.
MEMORY_PER_FILE = 40
MEMORY_PER_REPOSITORY = 2_000
RESOLVED_FINDING_DAYS = 90
# Test commands are bounded where they are written instead (#373): the newest of each package.
COMMANDS_PER_PACKAGE = 5
# What pruning may remove, least valuable first: resolved findings, then changes and the writer's
# accounts, then findings still open. Every other row has no rank and is never removed: a
# developer's decision, and any kind or source this code does not know.
_REMOVAL_RANK = """case
  when m.kind = 'finding' and m.status = 'resolved' then 0
  when m.kind = 'change' or (m.kind = 'decision' and m.source = 'writer') then 1
  when m.kind = 'finding' then 2 end"""
_OF_FILE = "m.id in (select memory_id from context_memory_paths where scope = 'file' and path = ?)"


def _parent_dirs(paths):
    """Non-root parent directories of `paths` (for package-level memory recall, #321)."""
    dirs = set()
    for path in paths:
        cur = PurePosixPath(path).parent
        while str(cur) not in ("", "."):
            dirs.add(cur.as_posix())
            cur = cur.parent
    return dirs


def _ensure(store):
    with store._db() as db:
        db.executescript(SCHEMA)
        missing = db.execute(
            "select m.id, m.paths from context_memory m "
            "where not exists (select 1 from context_memory_paths p where p.memory_id = m.id)"
        ).fetchall()
        if missing:
            index_rows = []
            for mid, raw_paths in missing:
                paths = json.loads(raw_paths)
                index_rows.extend((mid, p, "file") for p in paths)
                index_rows.extend((mid, d, "dir") for d in sorted(_parent_dirs(paths)))
            db.executemany(
                "insert into context_memory_paths (memory_id, path, scope) values (?,?,?)",
                index_rows,
            )


def prune(store, paths=()):
    """Bound the memory after a write (#375); returns the number of rows removed. Resolved
    findings past the age limit go; then, for each file in `paths` (the files the written rows
    name) and for the repository, the rows beyond the cap go, least valuable first and within one
    rank those of a task the developer reverted, then the oldest. A row counts for every file it
    names and is removed whole, with its path index rows. A read-only store is left alone."""
    if store.read_only:
        return 0
    with store._db() as db:
        db.execute("begin immediate")  # worktrees share the store: count and remove in one state
        kept_last = ""  # a store that never judged an outcome has no table of them
        if db.execute(
            "select 1 from sqlite_master where type = 'table' and name = 'evolve_outcomes'"
        ).fetchone():
            kept_last = (
                "not exists (select 1 from evolve_outcomes o "
                "where o.task = m.task and o.outcome = 'reverted'), "
            )

        def beyond(scope, cap, *params):
            (held,) = db.execute(
                f"select count(*) from context_memory m where {scope}", params
            ).fetchone()
            if held <= cap:
                return 0
            return db.execute(
                "delete from context_memory where id in (select m.id from context_memory m "
                f"where {scope} and ({_REMOVAL_RANK}) is not null "
                f"order by {_REMOVAL_RANK}, {kept_last}m.created, m.id limit ?)",
                (*params, held - cap),
            ).rowcount

        removed = db.execute(
            "delete from context_memory "
            "where kind = 'finding' and status = 'resolved' and created < ?",
            (time.time() - RESOLVED_FINDING_DAYS * 86400,),
        ).rowcount
        for path in sorted(set(paths)):
            removed += beyond(_OF_FILE, MEMORY_PER_FILE, path)
        removed += beyond("1", MEMORY_PER_REPOSITORY)
        if removed:  # an index row left behind would attach to the next row given the same id
            db.execute(
                "delete from context_memory_paths "
                "where memory_id not in (select id from context_memory)"
            )
    return removed


def remember(store, repo, task, spec, result, raised):
    """Record what this run teaches later tasks: the change, the developer's clarifications, the
    writer's CHANGE block, and every finding raised (resolved or still open). `raised` holds
    (source, text, review kind or None). The memory is pruned after the write. Returns the number
    of items written."""
    _ensure(store)
    commit = result.get("commit")
    files = result.get("files") or []
    if not commit or not files:
        return 0
    blobs = _tree(repo, commit)
    known = set(git(repo, "ls-tree", "-r", "--name-only", "--full-tree", commit).split("\n"))
    open_ = set(result.get("open_findings") or []) | set(result.get("removal_candidates") or [])
    rows = []

    def add(kind, source, text, paths, status):
        paths = sorted(set(paths) & known) or files
        rows.append(
            (
                (
                    task,
                    kind,
                    source,
                    text.strip()[:600],
                    json.dumps(paths),
                    json.dumps({p: blobs.get(p) for p in paths}),
                    commit,
                    status,
                    time.time(),
                ),
                paths,
            )
        )

    request, _, clarified = spec.partition("Clarified with the developer:")
    add("change", "harness", request.strip().split("\n")[0][:300], files, result.get("status", "?"))
    for block in re.split(r"\n\s*Clarified with the developer:\s*\n", "\n" + clarified):
        if block.strip():
            add("decision", "developer", block, files, "agreed")
    if result.get("root_cause"):
        # The list of places comes last (parsing.FIELDS), so the cut at 600 characters falls
        # in it and keeps the owner and the choice.
        add("decision", "writer", "CHANGE block: " + result["root_cause"], files, "proposed")
    seen = set()
    for source, text, kind in raised:
        if text in seen:
            continue
        seen.add(text)
        mentioned = re.findall(r"([\w./-]+\.\w+)(?::\d+)?", text)
        status = "open" if text in open_ else "resolved"
        # A review finding keeps its kind first, so the cut at 600 characters keeps it.
        add("finding", source, f"{kind}: {text}" if kind else text, mentioned, status)
        if len(seen) >= 12:
            break
    with store._db() as db:
        for record, paths in rows:
            cur = db.execute(
                "insert into context_memory (task, kind, source, text, paths, blobs, commit_sha, "
                "status, created) values (?,?,?,?,?,?,?,?,?)",
                record,
            )
            mid = cur.lastrowid
            index_rows = [(mid, p, "file") for p in paths] + [
                (mid, d, "dir") for d in sorted(_parent_dirs(paths))
            ]
            db.executemany(
                "insert into context_memory_paths (memory_id, path, scope) values (?,?,?)",
                index_rows,
            )
    try:
        prune(store, {p for _, paths in rows for p in paths})
    except Exception as exc:  # the items are written: the caller notes this like any memory error
        raise RuntimeError(f"{len(rows)} item(s) written, memory not pruned: {exc}") from exc
    return len(rows)


def _task_outcomes(store, task_ids, repo=None):
    """{task_id: outcome} from `evolve_outcomes`, refreshing candidate tasks when `repo` is set."""
    if not task_ids:
        return {}
    if repo and not store.read_only:
        try:
            from . import evolve

            evolve.classify_outcomes(store, repo, tasks=task_ids)
        except Exception:  # noqa: BLE001 - outcome telemetry must never break recall
            pass
    marks = ",".join("?" * len(task_ids))
    try:
        with store._db() as db:
            rows = db.execute(
                f"select task, outcome from evolve_outcomes where task in ({marks})",
                sorted(task_ids),
            ).fetchall()
    except Exception:  # noqa: BLE001 - table may not exist on fresh or read-only stores
        return {}
    return {task: outcome for task, outcome in rows if outcome and outcome != "uncommitted"}


def recall(store, paths, blobs, exclude_task=None, limit=8, repo=None, kind=None):
    """Memory about `paths` or their packages, best first. Remembered test commands come only
    with `kind=VERIFICATION`; `blobs` then maps each package root to its manifest and lock files."""
    _ensure(store)
    paths = set(paths)
    if not paths:
        return []
    dirs = _parent_dirs(paths)
    clauses, params = [], []
    if paths:
        marks = ",".join("?" * len(paths))
        clauses.append(f"(p.scope = 'file' and p.path in ({marks}))")
        params.extend(sorted(paths))
    if dirs:
        marks = ",".join("?" * len(dirs))
        clauses.append(f"(p.scope = 'dir' and p.path in ({marks}))")
        params.extend(sorted(dirs))
    where = " or ".join(clauses)
    with store._db() as db:
        rows = db.execute(
            "select distinct m.id, m.task, m.kind, m.source, m.text, m.paths, m.blobs, "
            f"m.status, m.created from context_memory m "
            f"join context_memory_paths p on p.memory_id = m.id where ({where}) "
            f"and m.kind {'=' if kind else '!='} ? order by m.created desc limit 500",
            [*params, kind or VERIFICATION],
        ).fetchall()
    task_ids = {row[1] for row in rows if row[1] != exclude_task}
    outcomes = _task_outcomes(store, task_ids, repo=repo)
    found = []
    for _, task, item, source, text, p, b, status, created in rows:
        if task == exclude_task:
            continue
        p, b = json.loads(p), json.loads(b)
        overlap = paths & set(p)
        scope_rank = 0 if overlap else 1
        if item == VERIFICATION:  # fresh while its package's manifest and lock files are the same
            stale = blobs.get(source) != b
        else:
            check_paths = overlap if overlap else (set(p) & set(blobs))
            stale = any(blobs.get(x) != b.get(x) for x in check_paths)
        found.append(
            dict(
                task=task,
                kind=item,
                source=source,
                text=text,
                status=status,
                outcome=outcomes.get(task),
                stale=stale,
                scope="file" if scope_rank == 0 else "package",
                _rank=scope_rank,
                _created=created,
            )
        )
    order = {"decision": 0, "finding": 1, "change": 2}
    found.sort(
        key=lambda m: (
            m["_rank"],
            1 if m.get("outcome") == "reverted" else 0,
            m["stale"],
            order.get(m["kind"], 3),
            -m["_created"],
        )
    )
    return [{k: v for k, v in m.items() if not k.startswith("_")} for m in found[:limit]]


def _memory_line(m):
    label = f"{m['kind']}, {m['source']}, {m['status']}, task {m['task']}"
    if m.get("scope") == "package":
        label += ", package"
    outcome = m.get("outcome")
    if outcome == "reverted":
        label += ", reverted by developer"
    elif outcome == "edited":
        label += ", edited by developer"
    elif outcome == "kept":
        label += ", kept"
    if m["stale"]:
        label += ", file changed since"
    return f"- [{label}] {' '.join(m['text'].split())[:400]}"


def remember_command(store, repo, task, commit, files, command):
    """Record `command` as a test command that passed in the check copy of `commit` (#373): one
    `verification` item per command and package, a newer pass replacing the older item, and the
    newest `COMMANDS_PER_PACKAGE` of a package.

    `source` is the package root, `paths` the changed files in it (so it is recalled for them and
    their packages, like other memory) and `blobs` the package's manifest and lock files at
    `commit`: the item is fresh while those are unchanged. Returns the number of items written."""
    command = (command or "").strip().replace(str(Path(repo).resolve()), CHECKOUT)
    if not (commit and files and command):
        return 0
    _ensure(store)
    found = checks.packages(repo, commit, files)
    with store._db() as db:
        for root, (paths, manifests) in found.items():
            key = (VERIFICATION, root, command)
            held = (json.dumps(paths), json.dumps(manifests), commit, "passed", time.time())
            mid = db.execute(
                "insert into context_memory (task, kind, source, text, paths, blobs, commit_sha, "
                "status, created) values (?,?,?,?,?,?,?,?,?)",
                (task, *key, *held),
            ).lastrowid
            db.executemany(
                "insert into context_memory_paths (memory_id, path, scope) values (?,?,?)",
                [(mid, p, "file") for p in paths]
                + [(mid, d, "dir") for d in sorted(_parent_dirs(paths))],
            )
            older = db.execute(
                "select id, text from context_memory where kind = ? and source = ? and id != ? "
                "order by created desc, id desc",
                (VERIFICATION, root, mid),
            ).fetchall()
            keep = [i for i, text in older if text != command][: COMMANDS_PER_PACKAGE - 1]
            gone = [(i,) for i, _ in older if i not in keep]
            db.executemany("delete from context_memory_paths where memory_id = ?", gone)
            db.executemany("delete from context_memory where id = ?", gone)
    return len(found)


def verified(store, repo, commit, paths):
    """The remembered test commands for `paths` that are fresh at `commit`, best first as `recall`
    ranks them: dict(command, task). A command counts when it passed for every package holding
    code among `paths` (for every package when none is code) and passes the screen a reported
    command gets (the safety screen and the placeholder check): memory only supplies a candidate."""
    paths = [p for p in paths if classify.is_source(p) or classify.is_test(p)] or list(paths)
    if not paths:
        return []
    now = {root: manifests for root, (_, manifests) in checks.packages(repo, commit, paths).items()}
    passed = {}
    for m in recall(store, paths, now, limit=500, kind=VERIFICATION):
        if not m["stale"]:
            command = m["text"].replace(CHECKOUT, str(Path(repo).resolve()))
            passed.setdefault(command, dict(command=command, task=m["task"], roots=set()))
            passed[command]["roots"].add(m["source"])
    return [
        dict(command=c["command"], task=c["task"])
        for c in passed.values()
        if c["roots"] >= set(now)
        and checks.safe_test_command(c["command"])[0]
        and not checks.unresolved_placeholder(c["command"])
    ]


# -- packets ------------------------------------------------------------------------------------
class _Budget:
    """A packet's text: `header`, then one data block whose markers count against `chars`."""

    def __init__(self, chars, header):
        self.header = header
        self.left = chars - len(f"{header}\n{untrusted.data('')}")
        self.lines = []

    def text(self):
        if not self.lines:
            return ""
        body = "\n".join(self.lines).strip()
        return f"{self.header}\n{untrusted.data(body)}"

    def add(self, line):
        if len(line) + 1 > self.left:
            return False
        self.lines.append(line)
        self.left -= len(line) + 1
        return True

    def section(self, title, lines, share=None):
        heading = f"\n{title}"
        cap = self.left if share is None else min(self.left, share)
        cap -= len(heading) + 1
        block = []
        for line in lines:
            size = len(line) + 1
            if size <= cap:
                block.append(line)
                cap -= size
        if block:
            self.add(heading)
            for line in block:
                self.add(line)
        return block


HEADER = (
    "## Repository context from Harness (commit {commit})\n"
    "Chosen in code from the repository and earlier tasks; every line is cited. Read the files "
    "before relying on a line: the code wins where they disagree."
)


def sibling_conventions(g, paths):
    """Observed decorators and repo-owned helpers shared across sibling handlers (#322)."""
    lines = []
    for path in sorted(paths)[:6]:
        handlers = [s for s in g.by_path.get(path, []) if not s.test and s.keys]
        if len(handlers) < 2:
            continue
        decs, helpers = Counter(), Counter()
        for h in handlers:
            for d in set(h.decorators):
                leaf = d.rsplit(".", 1)[-1].lower()
                if leaf not in _ROUTE_VERBS:
                    decs[d] += 1
            for c in {c.name for c in g.callees.get(h.id, []) if not c.test and c.kind != "class"}:
                helpers[c] += 1
        threshold = max(2, (len(handlers) + 1) // 2)
        notes = []
        shared_decs = [
            f"@{d} ({n}/{len(handlers)})" for d, n in decs.most_common(4) if n >= threshold
        ]
        if shared_decs:
            notes.append("decorators " + ", ".join(shared_decs))
        shared_helpers = [
            f"`{h}` ({n}/{len(handlers)})" for h, n in helpers.most_common(5) if n >= threshold
        ]
        if shared_helpers:
            notes.append("helpers " + ", ".join(shared_helpers))
        if notes:
            lines.append(f"- {path}: {len(handlers)} sibling handlers share {'; '.join(notes)}")
    return lines


def _symbol_line(g, s):
    line = f"- {s.cite()} `{s.sig}`"
    if s.doc:
        line += f" — {s.doc}"
    if s.keys:
        line += f" [route {', '.join(s.keys[:2])}]"
    callees = [c.name for c in g.callees.get(s.id, [])][:5]
    if callees:
        line += f"; calls {', '.join(dict.fromkeys(callees))}"
    return line


def writer_packet(store, repo, commit, request, task=None, budget=WRITER_BUDGET, graph=None):
    """The code, tests, decisions and findings most related to `request`, before the first edit.
    Returns (text, stats)."""
    g = graph or Graph(store, repo, commit)
    terms = Counter(words(request))
    idents = set(re.findall(r"[A-Za-z_][A-Za-z0-9_]{2,}", request))
    mentioned = {p for p in g.blobs if p in request}
    scores = {}
    for s in g.symbols:
        if s.test:
            continue
        name_words = set(words(s.name))
        score = 2.0 * sum(1 for w in name_words if w in terms)
        score += 3.0 if s.name in idents else 0
        score += 1.0 * len({w for k in s.keys for w in words(k)} & set(terms))
        score += 0.3 * min(3, len(set(words(s.doc)) & set(terms)))
        score += 0.5 * len(set(words(s.path)) & set(terms)) + (2.0 if s.path in mentioned else 0)
        if score > 0:
            scores[s.id] = score
    seeds = sorted(scores, key=lambda i: -scores[i])[:8]
    ranked = dict((i, scores[i]) for i in seeds)
    for sid in seeds:
        for c in g.callees.get(sid, []):
            if not c.test:
                ranked[c.id] = max(ranked.get(c.id, 0), scores[sid] * 0.5)
        for c in g.callers.get(sid, []):
            ranked[c.id] = max(ranked.get(c.id, 0), scores[sid] * 0.35)
    code = sorted(ranked, key=lambda i: -ranked[i])[:14]
    files = {g.by_id[i].path for i in code} | mentioned
    tests = g.tests_for(code[:8])[:10]
    related = Counter()
    for f in files:
        for other, n in g.cochange.get(f, {}).items():
            if other not in files:
                related[(f, other)] = max(related[(f, other)], n)
    memory = recall(store, files, g.blobs, exclude_task=task, repo=repo)
    # Loosely related files can sit in other packages: then the best match decides.
    commands = verified(store, repo, commit, files) or verified(
        store, repo, commit, mentioned or {g.by_id[i].path for i in code[:1]}
    )
    # shown whole on its one line, or not at all
    commands = [c for c in commands if "\n" not in c["command"]][:1]
    if not code and not memory and not commands:
        return "", dict(
            chars=0, symbols=0, tests=0, memory=0, index_seconds=g.seconds, parsed=g.parsed
        )
    b = _Budget(budget, HEADER.format(commit=commit[:10]))
    b.section("Most related code:", [_symbol_line(g, g.by_id[i]) for i in code], budget * 0.45)
    b.section("Sibling conventions:", sibling_conventions(g, files), budget * 0.1)
    b.section("Inferred test candidates:", [f"- {t.cite()} {t.qual}" for t in tests], budget * 0.2)
    for c in commands:
        b.add(
            f"\nTest command that passed before in this repository (task {c['task']}): "
            f"`{c['command']}`"
        )
    b.section(
        "Decisions and findings from earlier tasks:",
        [_memory_line(m) for m in memory],
        budget * 0.2,
    )
    b.section(
        "Files often changed together:",
        [f"- {o} (with {f}, {n} commits)" for (f, o), n in related.most_common(4)],
    )
    text = b.text()
    return text, dict(
        chars=len(text),
        symbols=len(code),
        tests=len(tests),
        memory=len(memory),
        index_seconds=g.seconds,
        parsed=g.parsed,
    )


def changed_lines(repo, base, commit):
    """{path: set(line numbers in `commit`)} for added or modified lines, tests included."""
    out = git(repo, "diff", "-U0", "--no-color", "--no-renames", base, commit)
    lines, path = {}, None
    for row in out.splitlines():
        if row.startswith("+++ "):
            path = row[6:] if row.startswith("+++ b/") else None
        elif row.startswith("@@") and path:
            m = re.match(r"@@ -\S+ \+(\d+)(?:,(\d+))? @@", row)
            start, count = int(m[1]), int(m[2] if m[2] is not None else 1)
            # a pure deletion still touches the symbol around it
            lines.setdefault(path, set()).update(range(start, start + max(count, 1)))
    return lines


def _excerpt(text, s, limit=EXCERPT_LINES):
    rows = text.splitlines()[s.line - 1 : s.end]
    body = "\n".join(rows[:limit])
    more = f"\n    … {len(rows) - limit} more line(s)" if len(rows) > limit else ""
    return f"- {s.cite()}\n```\n{body}{more}\n```"


_REFERENCE = re.compile(r"(?<![\w./-])([\w./-]+\.[\w-]+)(?::([1-9]\d{0,6})\b)?")


def _named(g, text):
    """(the names in `text` with one definition, whether it calls or quotes an ambiguous one)."""
    names, ambiguous = [], False
    for name in dict.fromkeys(re.findall(r"\b[A-Za-z_]\w{2,}\b", text)):
        matches = g.by_name.get(name, ())
        if len(matches) == 1:
            names.append(name)
        elif len(matches) > 1 and (f"`{name}`" in text or f"{name}(" in text):
            ambiguous = True
    return names, ambiguous


def _near_change(g, sym, changed):
    return sym.path in changed or any(c.path in changed for c in g.callers.get(sym.id, ()))


def _window(g, path, n, rows, limit=EXCERPT_LINES, after=5):
    """The lines to show for `path:n`: the whole symbol around it when it is short enough."""
    around = [s for s in g.by_path.get(path, ()) if s.line <= n <= s.end]
    if around:
        sym = min(around, key=lambda s: s.end - s.line)
        if sym.end - sym.line < limit:
            return sym.line, min(sym.end, len(rows))
    return max(1, n - 4), min(len(rows), n + after)


def _numbered(path, start, end, rows):
    body = "\n".join(f"{i} {row}" for i, row in enumerate(rows[start - 1 : end], start))
    return f"- {path}:{start}-{end}\n```\n{body}\n```"


def _recheck_sources(g, changed, since, concerns):
    """Prioritize cited locations and correction sites, always from the latest capture."""
    delta = changed_lines(g.repo, since, g.commit)
    candidates = []
    names = set()
    unresolved = False
    for message in concerns[:24]:
        text = str(message)[:1200]
        for path, number in _REFERENCE.findall(text):
            # A line citation can reference an unchanged template outside the
            # symbol graph. cited_sources checks paths against the capture.
            if number or path in changed or path in delta or path in g.blobs:
                line = int(number) if number else min(delta.get(path) or changed.get(path) or {1})
                candidates.append((path, line))
        found, ambiguous = _named(g, text)
        names.update(found)
        unresolved |= ambiguous
    for name in sorted(names):
        sym = g.by_name[name][0]
        if _near_change(g, sym, changed):
            candidates.append((sym.path, sym.line))
    for path, lines in delta.items():
        if lines:
            candidates.append((path, min(lines)))
    # Include the use of a cited control even when only its definition was corrected.
    for path, n in candidates[:6]:
        around = [s for s in g.by_path.get(path, ()) if s.line <= n <= s.end]
        if around:
            inner = min(around, key=lambda s: s.end - s.line)
            candidates.extend((c.path, c.line) for c in g.callers.get(inner.id, ())[:2])
    locations = list(dict.fromkeys(candidates))[:16]
    sources = cited_sources(g.repo, g.commit, [path for path, _ in locations])
    ranges = {}
    for path, n in locations:
        rows = sources.get(path)
        if not rows or n > len(rows):
            unresolved = True
            continue
        start, end = _window(g, path, n, rows)
        intervals = ranges.setdefault(path, [])
        overlaps = [pair for pair in intervals if start <= pair[1] and end >= pair[0]]
        if overlaps:
            overlaps[0][:] = [
                min(start, *(pair[0] for pair in overlaps)),
                max(end, *(pair[1] for pair in overlaps)),
            ]
            for pair in overlaps[1:]:
                intervals.remove(pair)
        else:
            intervals.append([start, end])
    snippets = {}
    if unresolved:
        snippets[
            "Some prior references are ambiguous or unavailable in this capture. "
            "Treat unsupported claims as unverified."
        ] = None
    for path, intervals in ranges.items():
        for start, end in intervals:
            snippet = _numbered(path, start, end, sources[path])
            snippets[snippet] = (path, range(start, end + 1))
    return snippets


_SPAN = re.compile(r"`([^`\n]+)`")  # what a reply writes as code


def _is_code(name, text):
    """Whether `text` writes `name` as code (quoted, called, a member or a compound name), not as
    a word of prose that happens to be some function's name."""
    n = re.escape(name)
    return bool(
        "_" in name.strip("_")
        or re.search(r"[a-z][A-Z]", name)
        or re.search(rf"\b{n}\(|[.:]{n}\b", text)
        # inside one quoted span: the prose between two spans is not code (#425)
        or any(re.search(rf"\b{n}\b", span) for span in _SPAN.findall(text))
    )


class _Change:
    """What the change from `base` to the capture touched, for placing what a review names (#425):
    `lines` as `changed_lines` gives them, those of them that are `added` where nothing was
    removed, and the `rows` it added or removed (`text` in one)."""

    def __init__(self, g, base):
        # one hunk per run of changed lines, whatever diff.interHunkContext says
        flags = ("-U0", "--inter-hunk-context=0", "--no-color", "--no-renames")
        out = git(g.repo, "diff", *flags, base, g.commit)
        self.lines, self.added, rows = {}, {}, []
        path, old, new = None, 0, 0
        for row in out.split("\n"):
            # counted on each side, so a changed line of `++ ` or `-- ` is not read as a header
            # and a hunk that holds unchanged lines does not run into the next file
            if (old > 0 or new > 0) and row[:1] in ("+", "-", " "):
                old -= row[0] != "+"
                new -= row[0] != "-"
                if row[0] != " ":
                    rows.append(row[1:])
            elif row.startswith("+++ "):
                path = row[6:] if row.startswith("+++ b/") else None
            elif row.startswith("@@"):
                m = re.match(r"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", row)
                old, n, new = int(m[1] or 1), int(m[2]), int(m[3] or 1)
                if path:  # a pure deletion still touches the symbol around it
                    self.lines.setdefault(path, set()).update(range(n, n + max(new, 1)))
                if path and not old:
                    self.added.setdefault(path, set()).update(range(n, n + new))
        self.rows, self.text = rows, "\n".join(rows)

    @functools.cached_property
    def words(self):
        """Every whole word of the changed lines: read once, however large the change is."""
        return set(re.findall(r"\w+", self.text))

    @functools.cached_property
    def held(self):
        """{word: the numbers of the changed lines that hold it}: read once, and only when a
        token of several parts asks, however many of them a review quotes."""
        held = {}
        for n, row in enumerate(self.rows):
            for word in re.findall(r"\w+", row):
                held.setdefault(word, []).append(n)
        return held

    def together(self, words):
        """Whether one changed line holds every one of `words` as a whole word."""
        if len(words) < 2 or not self.words.issuperset(words):
            return self.words.issuperset(words)
        first, *others = sorted((self.held[w] for w in words), key=len)
        return bool(set(first).intersection(*others))

    def states(self, quoted):
        """Whether `quoted` stands in one changed line as written, blanks apart, and whole: it
        does not begin or end inside a word of that line."""
        if quoted not in self.flat:
            return False
        left = r"(?<!\w)" if re.match(r"\w", quoted) else ""
        right = r"(?!\w)" if re.search(r"\w$", quoted) else ""
        return bool(re.search(left + re.escape(quoted) + right, self.flat))

    @functools.cached_property
    def flat(self):
        """The changed lines with each run of blanks as one space."""
        return re.sub(r"[ \t]+", " ", self.text)


def _touched(change, path, start, end):
    """Whether the change has a line in `start`..`end` of `path`."""
    return any(start <= n <= end for n in change.lines.get(path, ()))


def _names_file(g, path, target, edges):
    """Whether an import of the file `path` names the file `target`: what it writes, read from
    its last part back, is the end of `target`'s own path, and it resolves to no other file."""
    file = PurePosixPath(target)
    parts = file.parent.parts if file.stem in _ENTRY_FILES else file.with_suffix("").parts
    if not parts or any(g._locations[e][2] == parts[-1] for e in edges):
        return False
    for imp in g.import_texts.get(path, ()):
        named = _SEGMENT.findall(imp)
        if len(named) > 1 and "." + named[-1].lower() in CODE:
            named.pop()
        if named and tuple(named) == parts[-len(named) :]:
            return True
    return False


def _helpers(g, path, name):
    """(the helpers named `name` that a call in the test file `path` reaches, whether the file
    says so), as the graph links a call: the file's own, else those of a file it imports or
    names in an import; else those beside it, which nothing in the file says it calls. A file
    that imports tracked code of that name reaches no helper but its own."""
    found = g.helpers.get(name, ())
    own = [h for h in found if h[0] == path]
    edges = g.import_edges.get(path, ())
    if own or not found or any(s.path in edges for s in g.by_name.get(name, ())):
        return own, True
    stated = [h for h in found if h[0] in edges or _names_file(g, path, h[0], edges)]
    return (stated, True) if stated else ([h for h in found if g._reaches(path, h[0])], False)


def _parsed(path):
    """Whether a parser read `path` (Python's own, or tree-sitter's where it is installed), as
    `Graph._facts` keys it. The line patterns that read the other files take a call that is
    handed a function (`withServer(function(server) {`) for a definition."""
    return path.endswith(".py") or polyglot.supports(path)


def _helper_places(g, name, change, called):
    """([(path, line)] of the helpers named `name` that the change is about, whether they are
    surely its own): the ones it adds or edits, else (`called`) the ones its changed tests
    call. Those are surely its own when every such test defines or imports the one it calls: a
    helper that only stands beside a test may not be what the test calls. The graph holds no
    helper of a test file, so without them a call of the change to its own helper reads as a
    call of whatever tracked code has that name (#425)."""
    found = g.helpers.get(name, ())
    hit = [h for h in found if _touched(change, *h)]
    sure = True
    if found and called and not hit:
        tests = [
            t
            for path in change.lines
            for t in g.by_path.get(path, ())
            if t.test and name in t.calls and _touched(change, path, t.line, t.end)
        ]
        reached = [_helpers(g, t.path, name) for t in tests]
        hit = [h for helpers, _ in reached for h in helpers]
        sure = all(stated for _, stated in reached)
    return list(dict.fromkeys(h[:2] for h in hit)), sure


def _member(g, sym, owner):
    """Whether `sym` is what `owner.sym` names: it is defined inside a symbol called `owner`, or
    in a module of that name."""
    return g._locations[sym.path][2] == owner or any(
        o is not sym and o.path == sym.path and o.line <= sym.line <= o.end
        for o in g.by_name.get(owner, ())
    )


def _called(g, sym, change):
    """Whether changed lines of tracked code, and not of a test, call `sym`."""
    return any(_touched(change, u.path, u.line, u.end) for u in g.callers.get(sym.id, ()))


def _used(g, sym, change):
    """Whether changed lines call `sym`, those of a test included."""
    tests = (g.by_id[t] for t in g.covered_by.get(sym.id, ()))
    return _called(g, sym, change) or any(_touched(change, t.path, t.line, t.end) for t in tests)


def _in_change(g, path, n, lines):
    """Whether `path:n` is a changed line, or in the innermost symbol that one of them is in."""
    hit = lines.get(path, ())
    around = [s for s in g.by_path.get(path, ()) if s.line <= n <= s.end]
    inner = min(around, key=lambda s: s.end - s.line, default=None)
    return n in hit or bool(inner and any(inner.line <= c <= inner.end for c in hit))


def _edits(g, sym, change):
    """Whether the change edits `sym`, a definition that was there before it: it has a line in
    it, and does not add every line of it where it removed nothing."""
    new = change.added.get(sym.path, ())
    edited = _in_change(g, sym.path, sym.line, change.lines)
    return edited and not all(n in new for n in range(sym.line, sym.end + 1))


def _places(g, text, change, prose=True):
    """([(path, line)], {path never read: why}) for the code one unverified item names. A name
    written as code is the definition the item is about (#425), the first of these that there
    is: the member of what the item writes before it (`Owner.name`); the helper of a test file
    that the change adds or edits, or that a changed test calls when the change neither edits a
    tracked definition of the name nor calls one from tracked code; the only tracked definition;
    of several, each one the change edits or, when it edits none, the one it calls, when that
    is one. So an unrelated symbol that shares the name is not the place. A helper stands beside
    a tracked definition and not for it in three cases: the change edits that definition, which
    was there before it (one that the change adds whole gives way to the change's own helper);
    only the line patterns found the helper, which may then be a call and no definition; or the
    helper is one that a changed test calls and it only stands beside that test, which neither
    defines it nor names its file in an import, so the test may as well call the tracked
    definition (through a package that hands it on, or as a member). What stands beside comes
    after every other place of the item: only the first few places are served. `prose` also
    takes a word that is not written as code."""
    places, beside, refused, rest = [], [], {}, text
    words = re.findall(r"\b[A-Za-z_]\w{2,}\b", text)
    for ref, number in _REFERENCE.findall(text):
        path = ref.removeprefix("./")
        if SECRET.search(path) or SKIP.search(path):
            refused[path] = "secret-like path" if SECRET.search(path) else "vendored folder"
            rest = rest.replace(ref, " ")
            continue
        if path not in g.blobs:  # a file named without its folder
            named = [p for p in g.blobs if p.endswith("/" + path)]
            path = named[0] if len(named) == 1 else path
        lines = [int(number)] if number else []
        if not number:
            symbols = {s.name: s.line for s in reversed(g.by_path.get(path, ()))}
            defined = {**g.module_assigns.get(path, {}), **symbols}
            lines = [defined[w] for w in dict.fromkeys(words) if w in defined] or [1]
        places += [(path, n) for n in lines]
        if path in g.blobs:
            rest = rest.replace(ref, " ")
    for name in dict.fromkeys(re.findall(r"\b[A-Za-z_]\w{2,}\b", rest)):
        defs = g.by_name.get(name, ())
        if not _is_code(name, rest):
            # a word of prose is a place only when nothing else is, and it is by the change
            if prose and len(defs) == 1 and not places and _near_change(g, defs[0], change.lines):
                places.append((defs[0].path, defs[0].line))
            continue
        owners = re.findall(rf"\b(\w+)\.{name}\b", rest)
        members = [s for s in defs if any(_member(g, s, owner) for owner in owners)]
        own, sure = [], True
        if members:
            defs = members
        else:
            # a helper the change left alone does not stand for what its tracked code relies on
            relied = any(
                _in_change(g, s.path, s.line, change.lines) or _called(g, s, change) for s in defs
            )
            own, sure = _helper_places(g, name, change, bool(defs) and not relied)
        if len(defs) > 1:
            # each one the change edits, in file order; when it edits none, the one it calls
            edited = [s for s in defs if _in_change(g, s.path, s.line, change.lines)]
            used = [] if edited else [s for s in defs if _used(g, s, change)]
            defs = sorted(edited, key=lambda s: (s.path, s.line)) or (used if len(used) < 2 else [])
        # the change's own helper stands for the name, except beside a definition it edits
        if own and sure and all(_parsed(path) for path, _ in own):
            defs = [s for s in defs if _edits(g, s, change)]
        places += [(s.path, s.line) for s in defs]
        if defs:
            beside += own
        else:
            places += own
    return list(dict.fromkeys(places + beside)), refused


_TOKEN = re.compile(r"\s*([A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*)\s*(\(.*\))?\s*")
# Words that any change is full of: quoting one says nothing about this change.
_PLAIN = {
    w.lower()
    for w in (
        *KEYWORDS,
        *STOP,
        *keyword.kwlist,
        *"self this cls null nil undefined void const let var export static public private".split(),
    )
}
_QUOTE = 8  # the characters of a quoted statement that can be told from a chance match


def _token(span):
    """The dotted name that `span` is, alone or as one call with its arguments, else None. The
    arguments end at the parenthesis that matches their first: `foo(a) + bar(b)` is a statement
    and no call of `foo`."""
    found = _TOKEN.fullmatch(span)
    depth, arguments = 0, (found and found[2]) or ""
    for n, char in enumerate(arguments, 1):
        depth += (char == "(") - (char == ")")
        if not depth and n < len(arguments):
            return None
    return found and found[1]


def _quotes_change(text, change):
    """Whether `text` quotes as code something the change touches (#425): a name that is a
    whole word of the lines it added or removed, a dotted token whose parts are all whole words
    of one of those lines (either may be written as one call), or eight characters or more that
    stand in one of them as written, without cutting a word. Each must hold a word of three
    characters or more that is not a keyword or a receiver, so `self`, `import`, `schema.sql`
    (a file name, where the change only holds `sql`) and `os.path` (where it holds `os` in one
    line and `path` in another) quote nothing. A data location (`table.column`) is such a
    token; no tracked file is. A plain word that the change does hold, such as the name of a
    tool it imports, still counts."""
    for span in _SPAN.findall(text):
        token, flat = _token(span), " ".join(span.split())
        words = token.split(".") if token else re.findall(r"\w+", flat)
        if not any(len(w) > 2 and w.lower() not in _PLAIN for w in words):
            continue
        if token and change.together(words):
            return True
        if not token and len(flat) >= _QUOTE and change.states(flat):
            return True
    return False


def _turn(queues, order):
    """Adds to `order` the next item of each queue that it does not hold yet."""
    for queue in queues:
        while queue and queue[0] in order:
            del queue[0]
        order.update(dict.fromkeys(queue[:1]))


def named(g, base, batches):
    """The unverified items for the writer, in the order to send them. `batches` holds what each
    review batch raised, in its reviewer's order. An item is for the writer when it names tracked
    code in the capture (a path, a path and line, or a symbol written as code: what the reviewer
    could not settle about a specific place, #408) or quotes as code something the change touches
    (#425), as against a remark about what it was not shown or could not run. Every batch's first
    comes first, so that no batch fills what is sent; then the items about the changed lines and
    then the others, the batches taken in turn. A helper of a test file is about the changed
    lines when the change has a line anywhere in it. A word of prose that happens to be the name
    of code by the change makes an item one for the writer, as before, and not one about the
    changed lines."""
    change = _Change(g, base)
    # the graph has no symbol for a helper: where each one that an item may be placed at ends
    ends = {(path, line): end for found in g.helpers.values() for path, line, end in found}
    near, far = [], []
    for items in batches:
        near.append([])
        far.append([])
        for item in dict.fromkeys(items):  # a concern a reviewer repeats takes one turn
            text = item[:1200]
            coded = _places(g, text, change, prose=False)[0]
            if _quotes_change(text, change) or any(
                _in_change(g, p, n, change.lines)
                or ((p, n) in ends and _touched(change, p, n, ends[p, n]))
                for p, n in coded
            ):
                near[-1].append(item)
            elif any(p in g.blobs for p, _ in _places(g, text, change)[0]):
                far[-1].append(item)
    order = {}
    _turn([n + f for n, f in zip(near, far, strict=True)], order)
    for tier in (near, far):
        while any(tier):
            _turn(tier, order)
    return list(order)


def evidence(g, base, items, budget=EVIDENCE_BUDGET):
    """The captured code that a review's unverified `items` name (#377), or why it is not served:
    (text, the items served, {item or path not served: why}). No item served gives no text."""
    change = _Change(g, base)
    wanted = [(item, *_places(g, item[:1200], change)) for item in items[:24]]
    sources = cited_sources(g.repo, g.commit, [p for _, places, _ in wanted for p, _ in places])
    b = _Budget(budget, "")  # review.follow_up puts the block around it
    shown, served, refused = defaultdict(set), [], {}
    for item, places, never_read in wanted:
        refused |= never_read
        found = [(p, n) for p, n in places if n <= len(sources.get(p, ()))]
        answered = False
        for path, n in found[:4]:
            start, end = _window(g, path, n, sources[path], EVIDENCE_LINES, EVIDENCE_LINES - 5)
            lines = set(range(start, end + 1))
            if lines <= shown[path] or b.add(_numbered(path, start, end, sources[path])):
                shown[path] |= lines
                answered = True
        if answered:
            served.append(item)
        elif found:
            refused[item] = "over the size budget"
        elif not never_read:
            refused[item] = "names no tracked code in the capture"
    refused |= dict.fromkeys(items[24:], "over the item limit")
    return "\n".join(b.lines), served, refused


def reviewer_packet(
    store,
    repo,
    base,
    commit,
    task=None,
    budget=REVIEWER_BUDGET,
    graph=None,
    since=None,
    concerns=None,
):
    """What the diff relies on but does not show, and what earlier tasks recorded about the files
    it touches. Returns (text, stats)."""
    g = graph or Graph(store, repo, commit)
    changed = changed_lines(repo, base, commit)
    texts = {}

    def text_of(path):
        if path not in texts:
            texts[path] = g.text(path)
        return texts[path]

    # A changed line touches the innermost symbol around it, not every enclosing one; a blank
    # line touches nothing.
    touched = []
    for path, numbers in changed.items():
        rows = text_of(path).splitlines() if path in g.by_path else []
        for n in numbers:
            if n > len(rows) or not rows[n - 1].strip():
                continue
            around = [s for s in g.by_path.get(path, []) if s.line <= n <= s.end]
            if around:
                inner = min(around, key=lambda s: s.end - s.line)
                if inner not in touched:
                    touched.append(inner)
    touched_ids = {s.id for s in touched}
    code = [s for s in touched if not s.test]
    relied = []
    for s in code:
        for c in g.callees.get(s.id, []):
            if c.id not in touched_ids and c not in relied and c.kind != "class":
                relied.append(c)
    shared = []
    for s in code:
        enclosing = sorted(
            (o for o in g.by_path[s.path] if o is not s and o.line <= s.line and s.end <= o.end),
            key=lambda o: o.end - o.line,
        )
        scopes = [(o, o.assigns) for o in enclosing] + [(None, g.module_assigns.get(s.path, {}))]
        for name in s.loads:
            for scope, assigns in scopes:
                line = assigns.get(name)
                if not line or line in changed.get(s.path, set()):
                    continue
                users = [
                    o
                    for o in g.by_path[s.path]
                    if o is not s
                    and name in o.loads
                    and (scope is None or (scope.line <= o.line and o.end <= scope.end))
                    and not o.assigns.get(name)
                ]
                row = text_of(s.path).splitlines()[line - 1].strip()
                item = (
                    f"- {s.path}:{line} `{row[:140]}` "
                    f"(in {scope.qual if scope else 'module'}; used by {s.qual}"
                )
                if users:
                    item += "; also used by " + ", ".join(
                        f"{o.qual} ({o.cite()})" for o in users[:6]
                    )
                item += ")"
                if item not in shared:
                    shared.append(item)
                break
    callers = []
    for s in code:
        for c in g.callers.get(s.id, []):
            if c.id in touched_ids:
                continue
            rows = text_of(c.path).splitlines()
            hit = next(
                (
                    n
                    for n in range(c.line, min(c.end, len(rows)) + 1)
                    if re.search(rf"\b{re.escape(s.name)}\s*\(", rows[n - 1])
                ),
                c.line,
            )
            callers.append(
                (
                    c.path,
                    hit,
                    f"- {c.path}:{hit} in {c.qual}: "
                    f"`{rows[hit - 1].strip()[:140]}` (calls {s.name})",
                )
            )
    tests = g.tests_for([s.id for s in code])
    new_tests = {t.id for t in touched if t.test}
    files = set(changed)
    memory = recall(store, files, g.blobs, exclude_task=task, repo=repo)
    conventions = sibling_conventions(g, files)
    focus = _recheck_sources(g, changed, since, concerns or []) if since else {}
    if not (relied or shared or callers or tests or memory or conventions or focus):
        return "", dict(
            chars=0,
            relied=0,
            callers=0,
            tests=0,
            memory=0,
            index_seconds=g.seconds,
            parsed=g.parsed,
        )
    b = _Budget(budget, HEADER.format(commit=commit[:10]))
    before = b.left
    shown = defaultdict(set)
    for snippet in b.section(
        "Current code near the prior findings and correction:", focus, budget * 0.4
    ):
        if focus[snippet] is not None:
            path, lines = focus[snippet]
            shown[path].update(lines)
    focus_chars = before - b.left
    b.section("Sibling conventions in changed files:", conventions, budget * 0.1)
    b.section(
        "Shared state the changed code uses (defined outside the diff):", shared[:10], budget * 0.15
    )
    remaining = [
        c
        for c in relied
        if not shown.get(c.path, set()).issuperset(
            range(c.line, min(c.end + 1, c.line + EXCERPT_LINES))
        )
    ]
    b.section(
        "Definitions the changed code calls (not in the diff):",
        [_excerpt(text_of(c.path), c) for c in remaining[:8]],
        budget * 0.4,
    )
    b.section(
        "Callers of changed code (outside the diff):",
        [item for path, line, item in callers if line not in shown.get(path, ())][:10],
        budget * 0.15,
    )
    b.section(
        "Inferred test candidates for the changed code:",
        [
            f"- {t.cite()} {t.qual}{' (new or changed)' if t.id in new_tests else ''}"
            for t in tests[:15]
        ],
        budget * 0.15,
    )
    b.section(
        "Decisions and findings from earlier tasks on these files:",
        [_memory_line(m) for m in memory],
    )
    text = b.text()
    return text, dict(
        chars=len(text),
        recheck_chars=focus_chars,
        relied=len(relied),
        callers=len(callers),
        tests=len(tests),
        memory=len(memory),
        index_seconds=g.seconds,
        parsed=g.parsed,
    )
