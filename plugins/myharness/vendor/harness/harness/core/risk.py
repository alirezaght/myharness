"""Risk signals: exact security and scalability patterns a change adds, found without a model.

Each signal is a question for the reviewer, cited at path:line in the commit (#324):
- Security:
  - `injection`: SQL built by string formatting and passed to `execute`/`query`/ORM raw calls,
    `shell=True`, `os.system`, `eval` or `exec` on anything but a plain string literal;
  - `tls_off`: `verify=False` or `rejectUnauthorized: false`;
  - `secret_literal`: a secret-shaped string literal assigned to a secret/token/password/key name;
  - `missing_auth_guard`: a new route handler missing an auth decorator shared by sibling routes;
  - `unsafe_deserialization`: `pickle.loads`, `marshal.loads`, or `yaml.load` without SafeLoader;
  - `path_traversal`: joining dynamic input into a path without boundary validation;
  - `xss_or_raw_html`: `innerHTML`, `dangerouslySetInnerHTML`, `v-html`, `|safe`, `Markup(f"...")`;
  - `weak_auth_crypto`: `md5`/`sha1`/`random` on auth/token/password paths or wildcard CORS + creds.
- Scalability:
  - `n_plus_one`: DB/ORM/HTTP/notifier/client calls nested inside a loop or comprehension;
  - `unbounded_read`: SQL `SELECT` without `WHERE`/`LIMIT` or `.fetchall()`/`.all()` in a handler;
  - `io_in_critical_section`: network/client call or `sleep` inside a lock or transaction block.

Only added source lines are read, never tests or fixtures, and a line that only moved is not added.
"""

import ast
import fnmatch
import json
import re
import subprocess
from pathlib import Path

from . import files as classify
from . import polyglot, untrusted
from .capture import git
from .coordination import added_lines

KINDS = (
    "injection",
    "tls_off",
    "secret_literal",
    "missing_auth_guard",
    "unsafe_deserialization",
    "path_traversal",
    "xss_or_raw_html",
    "weak_auth_crypto",
    "n_plus_one",
    "unbounded_read",
    "io_in_critical_section",
    "repo_rule",
)
QUESTIONS = {
    "injection": "builds a query or command from a value, or runs code: can input reach it?",
    "tls_off": "turns off certificate verification: is that meant to ship?",
    "secret_literal": "a secret-shaped literal in source: should it come from the environment?",
    "missing_auth_guard": (
        "new route lacks the auth guard its sibling routes share: is it meant to be public?"
    ),
    "unsafe_deserialization": "deserializes untrusted data unsafely: use JSON or SafeLoader?",
    "path_traversal": (
        "builds a filesystem path from a dynamic value without a boundary check: can `..` escape?"
    ),
    "xss_or_raw_html": (
        "renders unescaped HTML from a dynamic value: is the input trusted or sanitized?"
    ),
    "weak_auth_crypto": (
        "uses weak hash/PRNG in an auth/secret path or wildcard CORS with credentials: harden it?"
    ),
    "n_plus_one": "calls DB/network/notifier inside a loop: can this be batched?",
    "unbounded_read": "reads an unbounded result set on a request path: add pagination or a limit?",
    "io_in_critical_section": (
        "performs network I/O or sleep inside a lock/transaction: move it outside?"
    ),
    "repo_rule": "matched a repository-local Harness rule: is this intended?",
}
SECTION_LIMIT = 20
TEXT_CHARS = 160

COMMENT = re.compile(r"^\s*(#|//|/\*|\*)")
LITERAL = re.compile(
    r"""(?P<prefix>\b[rRbBuUfF]{1,2})?(?P<q>[`"'])(?P<body>(?:(?!(?P=q)).)*)(?P=q)"""
)
SQL = re.compile(
    r"\bSELECT\b.*\bFROM\b|\bINSERT\s+INTO\b|\bUPDATE\s+\w+\s+SET\b|\bDELETE\s+FROM\b",
    re.IGNORECASE,
)
INTERPOLATION = re.compile(r"(?<!\{)\{([^{}]*)\}")
TEMPLATE = re.compile(r"\$\{([^{}]*)\}")
CONSTANT = re.compile(r"^\s*[A-Z][A-Z0-9_]*\s*(![rsa])?(:[^{}]*)?$")
EXECUTE = re.compile(r"\.(execute|query|raw|executescript)\(|\btext\(")
ASSIGNED = re.compile(r"^\s*(?:(?:const|let|var)\s+)?([A-Za-z_]\w*)\s*(?::[^=]+)?=\s*$")
RUNS = re.compile(r"(?<![\w.$])(eval|exec)\(|(?<![\w.])os\.system\(")
DEFINES = re.compile(r"\b(def|function|func|fn)\s+$")
SPLIT_LINES = 10  # how far above a split `shell=True` the call's `(` is looked for
SHELL = re.compile(r"\bshell\s*=\s*True\b")
PLAIN = re.compile(r"""\s*(["'])[^"'{}%$\\]*\1\s*[,)]""")
TLS_OFF = re.compile(r"\bverify\s*=\s*False\b|\brejectUnauthorized\s*:\s*false\b")
SECRET = re.compile(
    r"""(?i)(?<![\w$])["']?[\w$]*?(?:secret|token|passw(?:or)?d|(?:api|secret|private|access)_?key)"""
    r"""["']?\s*(?::\s*[\w\[\]., |]+?\s*)?(?::=|=|:)\s*(?P<q>["'`])(?P<value>[^"'`]*)(?P=q)"""
)
NOT_SECRET = re.compile(r"\s|://|^/|[{}<>]")
WORD = re.compile(r"^([A-Za-z]+\d{0,2}|\d{0,2})$")
SECRET_CHARS = 12

UNSAFE_DESER = re.compile(
    r"\b(pickle|cPickle|marshal|shelve)\.(loads?|Unpickler)\("
    r"|\byaml\.load\("
)
SAFE_YAML = re.compile(r"\b(SafeLoader|CSafeLoader|BaseLoader|safe_load)\b")
XSS_RAW = re.compile(
    r"\.innerHTML\s*=|\bdangerouslySetInnerHTML\b|\bv-html\b|\|\s*safe\b"
    r"|\bMarkup\(\s*f[\"']|\bmark_safe\(\s*f[\"']"
)
WEAK_HASH = re.compile(
    r"(?i)(?:passw(?:or)?d|token|secret|auth|sig(?:nature)?|hmac|key)[^\n]{0,60}\b(?:md5|sha1)\b"
    r"|\b(?:hashlib\.(?:md5|sha1))\([^\n]*(?:passw(?:or)?d|token|secret|auth|key)"
    r"|\brandom\.(?:random|randint|choice|choices|randrange)\([^\n]*(?:token|secret|key|passw(?:or)?d|otp|code)"
)
WILDCARD_CORS = re.compile(
    r"(?i)(allow_origins\s*=\s*\[\s*[\"']\*[\"']\s*\].*allow_credentials\s*=\s*True"
    r"|allow_credentials\s*=\s*True.*allow_origins\s*=\s*\[\s*[\"']\*[\"']\s*\])"
)
AUTH_DECORATOR = re.compile(
    r"(?i)(require_?(?:user|auth|login|role|perm|admin|token|session)|"
    r"login_required|auth(?:enticat\w*|oriz\w*)?|permission_required|jwt_required|protected)"
)
IO_CALL_ATTRS = {
    "execute",
    "executemany",
    "query",
    "get",
    "post",
    "put",
    "patch",
    "delete",
    "fetch",
    "find_one",
    "find_by_id",
    "get_by_id",
    "load",
    "send",
    "notify",
    "publish",
    "request",
    "urlopen",
}
IO_RECEIVERS = {
    "requests",
    "httpx",
    "urllib",
    "aiohttp",
    "cur",
    "cursor",
    "db",
    "conn",
    "session",
    "repo",
    "repository",
    "store",
    "client",
    "notifier",
    "mailer",
    "gateway",
    "http",
    "api",
}
NET_IO_RECEIVERS = {
    "requests",
    "httpx",
    "urllib",
    "aiohttp",
    "gateway",
    "client",
    "notifier",
    "http",
    "api",
}
LOCK_OR_TX_HINT = re.compile(r"(?i)(lock|mutex|atomic|transaction|begin|connect|cursor)")
BOUNDARY_CHECK = re.compile(r"\bis_relative_to\b|\bcommonpath\b|\bstartswith\(")
ROUTE_DEC_VERBS = {"get", "post", "put", "patch", "delete", "route", "all"}


def _is_test(path):
    return classify.is_test(path) or classify.is_fixture(path)


def _signal(kind, path, line, text):
    return dict(kind=kind, path=path, line=line, text=text.strip()[:TEXT_CHARS])


# -- injection -----------------------------------------------------------------------------------
def _formatted(text, m):
    """True when the literal `m` is built from a value: a non-constant f-string or template
    interpolation, or `%`, `.format(` or `+ name` after it."""
    prefix, quote, body = (m["prefix"] or "").lower(), m["q"], m["body"]
    if quote == "`":
        if re.search(r"[\w$]$", text[: m.start()]):
            return False  # a tagged template (sql`…${id}`) passes values as parameters
        pieces = TEMPLATE.findall(body)
    else:
        pieces = INTERPOLATION.findall(body) if "f" in prefix else []
    if any(not CONSTANT.match(p) for p in pieces):
        return True
    after = text[m.end() :]
    return bool(
        re.match(r"\s*%\s*[\w(]", after)
        or re.match(r"\s*\.format\(", after)
        or re.match(r"\s*\+\s*[A-Za-z_(]", after)
    )


def _opening(text, end):
    """Index of the `(` that encloses position `end` in `text`, or None."""
    depth = 0
    for i in range(end - 1, -1, -1):
        if text[i] == ")":
            depth += 1
        elif text[i] == "(":
            if depth == 0:
                return i
            depth -= 1
    return None


def _runs(text):
    """True when the line calls eval, exec or os.system on anything but a plain literal. A
    definition of such a name, or the name inside a string, is not a call."""
    strings = [m.span() for m in LITERAL.finditer(text)]
    for m in RUNS.finditer(text):
        if any(a <= m.start() < b for a, b in strings) or DEFINES.search(text[: m.start()]):
            continue
        if not PLAIN.match(text, m.end()):
            return True
    return False


def _shell(path, n, text, at):
    """True when `shell=True` is passed to a call whose command is not a plain literal. A split
    call is read from the added lines just above; when its `(` is not among them, the command
    cannot be seen and nothing is reported."""
    m = SHELL.search(text)
    if not m:
        return False
    above = []
    for k in range(n - 1, max(n - 1 - SPLIT_LINES, 0), -1):
        if (path, k) not in at:
            break
        above.insert(0, at[(path, k)])
    block = "\n".join([*above, text])
    end = len(block) - len(text) + m.start()
    opening = _opening(block, end)
    return opening is not None and not PLAIN.match(block, opening + 1)


def _injection(path, n, text, built, at):
    """True when the line runs a command or code from a value or passes formatted SQL to execute.
    Formatted SQL assigned to a name is recorded in `built` for a later execute of that name."""
    if _runs(text) or _shell(path, n, text, at):
        return True
    for m in LITERAL.finditer(text):
        if not SQL.search(m["body"]) or not _formatted(text, m):
            continue
        before = text[: m.start()]
        if EXECUTE.search(before):
            return True
        target = ASSIGNED.match(before)
        if target:
            built.setdefault((path, target[1]), []).append((n, text))
    return False


def _executed(built, path, text):
    """The (line, text) of formatted SQL built in `path` and passed by name to execute here."""
    found = []
    for (p, name), rows in built.items():
        if p == path and re.search(rf"\.(execute|query|raw)\(\s*{re.escape(name)}\b", text):
            found.extend(rows)
    return found


# -- secrets -------------------------------------------------------------------------------------
def _secret_shaped(value):
    if len(value) < SECRET_CHARS or NOT_SECRET.search(value):
        return False
    return not all(WORD.match(part) for part in re.split(r"[-_.:]+", value))


# -- AST security & scalability checks (Python, #324) --------------------------------------------
def _call_receiver_attr(call):
    if isinstance(call.func, ast.Attribute):
        recv = call.func.value
        if isinstance(recv, ast.Call):
            recv = recv.func
        name = recv.id if isinstance(recv, ast.Name) else getattr(recv, "attr", "")
        return (name or "").lower(), call.func.attr
    if isinstance(call.func, ast.Name):
        return "", call.func.id
    return "", ""


def _is_route_fn(node):
    for d in getattr(node, "decorator_list", ()):
        if isinstance(d, ast.Call):
            f = d.func
            verb = (getattr(f, "attr", None) or getattr(f, "id", None) or "").lower()
            if verb in ROUTE_DEC_VERBS:
                return True
    return False


def _python_ast_signals(path, text, added_nums, add):
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return
    rows = text.splitlines()

    def line_text(n):
        return rows[n - 1] if 1 <= n <= len(rows) else ""

    # 1. Loop-nested I/O (n_plus_one)
    for node in ast.walk(tree):
        if isinstance(
            node,
            (
                ast.For,
                ast.AsyncFor,
                ast.While,
                ast.ListComp,
                ast.SetComp,
                ast.DictComp,
                ast.GeneratorExp,
            ),
        ):
            for sub in ast.walk(node):
                if isinstance(sub, ast.Call) and getattr(sub, "lineno", 0) in added_nums:
                    recv, attr = _call_receiver_attr(sub)
                    if recv in IO_RECEIVERS and attr in IO_CALL_ATTRS:
                        # Exclude dict.get() on non-HTTP/non-DB receivers
                        if attr == "get" and recv not in (
                            "requests",
                            "httpx",
                            "client",
                            "repo",
                            "repository",
                            "store",
                            "db",
                            "api",
                        ):
                            continue
                        add("n_plus_one", path, sub.lineno, line_text(sub.lineno))

    # 2. Network I/O or sleep inside lock / transaction (io_in_critical_section)
    for node in ast.walk(tree):
        if isinstance(node, (ast.With, ast.AsyncWith)):
            header = " ".join(ast.unparse(item.context_expr) for item in node.items)
            if not LOCK_OR_TX_HINT.search(header):
                continue
            for sub in ast.walk(node):
                if sub is node or not isinstance(sub, ast.Call):
                    continue
                if getattr(sub, "lineno", 0) not in added_nums:
                    continue
                recv, attr = _call_receiver_attr(sub)
                if (
                    (recv in NET_IO_RECEIVERS and attr in IO_CALL_ATTRS)
                    or (recv == "time" and attr == "sleep")
                    or attr == "sleep"
                ):
                    add("io_in_critical_section", path, sub.lineno, line_text(sub.lineno))

    # 3. Route-handler checks: unbounded reads & path traversal
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        is_route = _is_route_fn(node)
        fn_src = "\n".join(rows[node.lineno - 1 : (node.end_lineno or node.lineno)])
        has_boundary = bool(BOUNDARY_CHECK.search(fn_src))
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call) and getattr(sub, "lineno", 0) in added_nums:
                recv, attr = _call_receiver_attr(sub)
                if is_route and attr in ("fetchall", "all", "read") and not sub.args:
                    if attr == "fetchall" or recv in (
                        "cur",
                        "cursor",
                        "db",
                        "session",
                        "query",
                        "f",
                        "fp",
                        "file",
                        "fh",
                    ):
                        add("unbounded_read", path, sub.lineno, line_text(sub.lineno))
                if not has_boundary and attr == "join" and recv == "path" and len(sub.args) >= 2:
                    if any(not isinstance(a, ast.Constant) for a in sub.args[1:]):
                        add("path_traversal", path, sub.lineno, line_text(sub.lineno))


def _missing_auth_signals(graph, added_by_path, add):
    """Flag a newly added route missing an auth decorator shared by sibling routes (#324)."""
    if graph is None:
        return
    for path, nums in added_by_path.items():
        handlers = [s for s in graph.by_path.get(path, []) if not s.test and s.keys]
        if len(handlers) < 2:
            continue
        existing = [h for h in handlers if not any(h.line <= n <= h.end for n in nums)]
        added_h = [h for h in handlers if any(h.line <= n <= h.end for n in nums)]
        if not existing or not added_h:
            continue
        # Find auth decorators present on ALL (or >= 2 and majority of) existing sibling routes
        auth_counts = {}
        for h in existing:
            for d in set(h.decorators):
                if AUTH_DECORATOR.search(d):
                    auth_counts[d] = auth_counts.get(d, 0) + 1
        shared_auth = [
            d for d, count in auth_counts.items() if count == len(existing) and count >= 1
        ]
        if not shared_auth:
            continue
        for h in added_h:
            h_decs = set(h.decorators)
            if not any(AUTH_DECORATOR.search(d) for d in h_decs):
                add(
                    "missing_auth_guard",
                    path,
                    h.line,
                    f"{h.sig} (siblings use @{', @'.join(sorted(shared_auth))})",
                )


REPO_RULES_PATH = ".myharness/rules.json"
MAX_RULE_PATTERN = 240


def load_repo_rules(repo):
    """Load validated repo-local pattern rules from `<repo>/.myharness/rules.json` (#314)."""
    path = Path(repo) / REPO_RULES_PATH
    try:
        if path.is_symlink() or not path.is_file():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    raw_rules = data.get("rules") if isinstance(data, dict) else None
    if not isinstance(raw_rules, list):
        return []
    loaded = []
    for item in raw_rules[:50]:
        if not isinstance(item, dict) or item.get("enabled", True) is False:
            continue
        pat = item.get("pattern")
        rid = str(item.get("id") or "").strip()
        if not rid or not isinstance(pat, str) or not pat or len(pat) > MAX_RULE_PATTERN:
            continue
        try:
            compiled = re.compile(pat)
        except re.error:
            continue
        loaded.append(
            dict(
                id=rid,
                regex=compiled,
                paths=item.get("paths") if isinstance(item.get("paths"), list) else None,
                question=str(item.get("question") or QUESTIONS["repo_rule"])[:160],
            )
        )
    return loaded


def _path_matches(path, globs):
    if not globs:
        return True
    return any(fnmatch.fnmatch(path, g) for g in globs if isinstance(g, str))


# -- entry points --------------------------------------------------------------------------------
def signals(repo, base, commit, graph=None):
    """Risk signals for the change from `base` to `commit`, kinds in a fixed order. A diff
    that cannot be read gives none: the check never stops a run."""
    try:
        added = added_lines(repo, base, commit)
    except Exception:  # a git failure, a timeout or a missing repo: report nothing
        return []
    source = [
        (p, n, t)
        for p, n, t in added
        if classify.is_source(p) and not _is_test(p) and not COMMENT.match(t)
    ]
    at = {(p, n): t for p, n, t in source}
    found, built = {}, {}

    def add(kind, path, n, text, **extra):
        key = (kind, extra.get("rule") or "", path, n)
        if key not in found:
            sig = _signal(kind, path, n, text)
            sig.update({k: v for k, v in extra.items() if v})
            found[key] = sig

    added_by_path = {}
    repo_rules = load_repo_rules(repo)
    for path, n, text in source:
        added_by_path.setdefault(path, set()).add(n)
        if _injection(path, n, text, built, at):
            add("injection", path, n, text)
        if TLS_OFF.search(text):
            add("tls_off", path, n, text)
        if any(_secret_shaped(m["value"]) for m in SECRET.finditer(text)):
            add("secret_literal", path, n, text)
        if UNSAFE_DESER.search(text) and not SAFE_YAML.search(text):
            add("unsafe_deserialization", path, n, text)
        if XSS_RAW.search(text):
            add("xss_or_raw_html", path, n, text)
        if WEAK_HASH.search(text) or WILDCARD_CORS.search(text):
            add("weak_auth_crypto", path, n, text)
        for rule in repo_rules:
            if _path_matches(path, rule["paths"]) and rule["regex"].search(text):
                add("repo_rule", path, n, text, rule=rule["id"], question=rule["question"])
    for path, _, text in source:
        for line, row in _executed(built, path, text):
            add("injection", path, line, row)

    # AST checks: Python stdlib `ast` + optional tree-sitter (`polyglot`) for JS/TS/Go (#328)
    for path, nums in added_by_path.items():
        is_py = path.endswith(".py")
        is_ts = not is_py and polyglot.supports(path)
        if not is_py and not is_ts:
            continue
        try:
            file_text = (
                graph.text(path) if graph is not None else git(repo, "show", f"{commit}:{path}")
            )
        except (subprocess.CalledProcessError, OSError):
            continue
        if not file_text:
            continue
        if is_py:
            _python_ast_signals(path, file_text, nums, add)
        else:
            for kind, line, row in polyglot.ast_risk_signals(path, file_text, nums) or ():
                add(kind, path, line, row)

    _missing_auth_signals(graph, added_by_path, add)
    return sorted(found.values(), key=lambda s: (KINDS.index(s["kind"]), s["path"], s["line"]))


def evidence(sigs, limit=10):
    """One cited line per signal, up to `limit`."""
    rows = [
        f"- {s['path']}:{s['line']} {s.get('rule') or s['kind']} — "
        f"{s.get('question') or QUESTIONS[s['kind']]} `{s['text']}`"
        for s in sigs[:limit]
    ]
    if len(sigs) > limit:
        rows.append(f"- … {len(sigs) - limit} more")
    return "\n".join(rows)


def reviewer_section(sigs):
    """The risk signals as a section of the reviewer's prompt; empty when there are none."""
    if not sigs:
        return ""
    return (
        "## Risk signals (Harness, from the diff)\n"
        "Each is a question for you, not a finding.\n\n"
        + untrusted.data(evidence(sigs, SECTION_LIMIT))
    )
