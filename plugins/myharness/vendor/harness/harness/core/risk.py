"""Risk signals: exact security patterns a change adds, found without a model in the diff.

Each signal is a question for the reviewer, cited at path:line in the commit:
- `injection`: SQL built by string formatting and passed to `execute`/`query`, `shell=True`,
  `os.system`, `eval` or `exec` on anything but a plain string literal;
- `tls_off`: `verify=False` or `rejectUnauthorized: false`;
- `secret_literal`: a secret-shaped string literal assigned to a secret, token, password or
  api/secret/private/access key name.

The rules read single added lines, plus the added lines just above a split `shell=True` call. They
match these spellings only: SQL keywords in upper case, the lower-case `.execute(`/`.query(` calls,
`def`/`function`/`func`/`fn` definitions. Only added source lines are read, never tests or
fixtures, and a line that only moved is not added. Judgment calls that need context
(per-item cost, unbounded reads, unguarded routes) are left to the reviewer's own question.
"""

import re

from .coordination import SOURCE, TEST, added_lines
from .mutants import TEST_PATH

KINDS = ("injection", "tls_off", "secret_literal")
QUESTIONS = {
    "injection": "builds a query or command from a value, or runs code: can input reach it?",
    "tls_off": "turns off certificate verification: is that meant to ship?",
    "secret_literal": "a secret-shaped literal in source: should it come from the environment?",
}
SECTION_LIMIT = 20
TEXT_CHARS = 160

FIXTURE = re.compile(r"(^|/)(fixtures?|__fixtures__|__mocks__|testdata)/")
COMMENT = re.compile(r"^\s*(#|//|/\*|\*)")
LITERAL = re.compile(
    r"""(?P<prefix>\b[rRbBuUfF]{1,2})?(?P<q>[`"'])(?P<body>(?:(?!(?P=q)).)*)(?P=q)"""
)
SQL = re.compile(r"\bSELECT\b.*\bFROM\b|\bINSERT\s+INTO\b|\bUPDATE\s+\w+\s+SET\b|\bDELETE\s+FROM\b")
INTERPOLATION = re.compile(r"(?<!\{)\{([^{}]*)\}")
TEMPLATE = re.compile(r"\$\{([^{}]*)\}")
CONSTANT = re.compile(r"^\s*[A-Z][A-Z0-9_]*\s*(![rsa])?(:[^{}]*)?$")
EXECUTE = re.compile(r"\.(execute|query)\(")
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


def _is_test(path):
    return bool(TEST.search(path) or TEST_PATH.search(path) or FIXTURE.search(path))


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
        if p == path and re.search(rf"\.(execute|query)\(\s*{re.escape(name)}\b", text):
            found.extend(rows)
    return found


# -- secrets -------------------------------------------------------------------------------------
def _secret_shaped(value):
    if len(value) < SECRET_CHARS or NOT_SECRET.search(value):
        return False
    return not all(WORD.match(part) for part in re.split(r"[-_.:]+", value))


# -- entry points --------------------------------------------------------------------------------
def signals(repo, base, commit):
    """Risk signals for the change from `base` to `commit`, security kinds in a fixed order. A diff
    that cannot be read gives none: the check never stops a run."""
    try:
        added = added_lines(repo, base, commit)
    except Exception:  # a git failure, a timeout or a missing repo: report nothing
        return []
    source = [
        (p, n, t)
        for p, n, t in added
        if SOURCE.search(p) and not _is_test(p) and not COMMENT.match(t)
    ]
    at = {(p, n): t for p, n, t in source}
    found, built = {}, {}

    def add(kind, path, n, text):
        found.setdefault((kind, path, n), _signal(kind, path, n, text))

    for path, n, text in source:
        if _injection(path, n, text, built, at):
            add("injection", path, n, text)
        if TLS_OFF.search(text):
            add("tls_off", path, n, text)
        if any(_secret_shaped(m["value"]) for m in SECRET.finditer(text)):
            add("secret_literal", path, n, text)
    for path, _, text in source:
        for line, row in _executed(built, path, text):
            add("injection", path, line, row)
    return sorted(found.values(), key=lambda s: (KINDS.index(s["kind"]), s["path"], s["line"]))


def evidence(sigs, limit=10):
    """One cited line per signal, up to `limit`."""
    rows = [
        f"- {s['path']}:{s['line']} {s['kind']} — {QUESTIONS[s['kind']]} `{s['text']}`"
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
        "Each is a question for you, not a finding.\n\n" + evidence(sigs, SECTION_LIMIT)
    )
