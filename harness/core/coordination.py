"""Coordination-patch detection: no model, only the request and the diff (#257).

A defect fix can repair the component that owns the facts the outcome depends on, or it can add
coordination around it: a new flag, cookie, header, retry or follow-up message between components,
so that one more request settles what the owner could settle itself. The second kind passes the
failing test and only moves the race: the outcome still depends on a message that can be lost,
duplicated or reordered.

The signals, each with its evidence line:
- `new_key`: a name that did not exist anywhere in the repository (a string, object key, property,
  route or query parameter) added in two or more changed source files: it crosses a boundary
  between components. A new route that the change both calls and serves is a follow-up message.
- `gated`: an added condition that tests that new name.
- `tests_send`: an existing test changed to send the new name.
- `side_channel`: an added cookie, browser storage, header, retry, sleep, timer or resend.
- `ordering`: the request talks about order, races, timing, retries or lost and duplicate
  messages.

A defect request with a crossing key that a new condition tests or changed existing tests send, or
with a new side channel, is a suspected coordination patch. That is only a question: the reviewer
gets the evidence and answers who owns the facts, and only its "coordination" answer sends a
finding back to the writer. Names are matched across spellings (`X-Account-Update`,
`accountUpdate`, `account_update`); a name the repository already used anywhere is not new, so a
patch that reuses an existing word is left to the reviewer's checklist.
"""

import re
import subprocess

# A defect report, not a feature spec: "returns 400 when validation fails" is not one, while
# "CI fails on …", "a bug", "flaky", "broken", "crashes" and "regressed" are.
DEFECT = re.compile(
    r"\b(bugs?|defects?|broken|flaky|intermittent(ly)?|crash(es|ed|ing)?|regress(ed|es)|"
    r"hotfix|does(n't| not) work|no longer work\w*|sometimes|occasionally|exceptions?|"
    r"traceback|stack trace)\b"
    r"|^\s*fix(es|ed)?\b"
    r"|\b(is|are|was|were|comes? out|shows?|looks?)\s+(now\s+)?(wrong|incorrect)\b"
    r"|\b(returns?|throws?|gives?|responds? with)\s+(an?\s+)?(HTTP\s+)?5\d\d\b"
    r"|\b(CI|build|pipeline|tests?|suite|job|checks?)\b[^.\n]{0,40}\b(fails?|failing|failed|red)\b"
    r"|\b(fails?|failing|failed)\b[^.\n]{0,20}\b(on|in) (CI|the pipeline|tests?[/:.])",
    re.IGNORECASE,
)
ORDERING = re.compile(
    r"\b(race( condition)?s?|racing|out of order|ordering|in (either|the other|any) order|"
    r"wrong order|reorder\w*|order (that|in which)|intermittent(ly)?|flaky|sometimes|"
    r"occasionally|under load|timing|concurren\w*|simultaneous\w*|at the same time|in parallel|"
    r"deadlock\w*|idempoten\w*|lost|duplicat\w*|retr(y|ies|ied|ying)|twice|more than once|"
    r"double[- ](charg|bill|book|process|submi)\w*)\b",
    re.IGNORECASE,
)
SIDE_CHANNEL = re.compile(
    r"(set_cookie|delete_cookie|document\.cookie|\bcookies?\.(set|delete|remove)\b|Set-Cookie|"
    r"localStorage|sessionStorage|setHeader|\bretr(y|ies|ied)\b|backoff|\bsleep\(|setTimeout|"
    r"setInterval|\bresend\w*|\bre-send\w*)",
    re.IGNORECASE,
)
CONDITION = re.compile(r"(^\s*(if|elif|else if|unless|when|while)\b|\bif\s*\(|\?\s|&&|\|\|)")
QUOTED = re.compile(r"""["'`]([A-Za-z_][A-Za-z0-9_-]{3,})["'`]""")
ROUTE = re.compile(r"""["'`](/[A-Za-z0-9_\-/{}:<>.]*[A-Za-z0-9_}>])(?:\?[^"'`]*)?["'`]""")
QUERY = re.compile(r"[?&]([A-Za-z_][A-Za-z0-9_]{2,})=")
OBJECT_KEY = re.compile(r"(?:^\s*|[{,(]\s*)([A-Za-z_][A-Za-z0-9_]{3,})\s*\??:(?!:)")
PROPERTY = re.compile(r"\.([A-Za-z_][A-Za-z0-9_]{3,})\b(?!\s*\()")
NOT_KEYS = {"default", "case", "else", "finally", "return", "lambda", "self", "this", "true"}
SCRIPT = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue", ".svelte")
TEST = re.compile(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*$|_test\.\w+$|\.(test|spec)\.\w+$")
SOURCE = re.compile(
    r"\.(py|js|jsx|ts|tsx|mjs|cjs|vue|svelte|go|rb|java|kt|cs|php|rs|swift|scala|ex|exs)$"
)


def _git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, timeout=120).stdout.decode(
        "utf-8", "replace"
    )


def added_lines(repo, base, commit):
    """[(path, line, text)] of lines the change adds; a line that only moved is not added."""
    diff = _git(repo, "diff", "-U0", "--no-color", "--no-ext-diff", base, commit)
    added, removed, path, line = [], set(), None, 0
    for raw in diff.split("\n"):
        if raw.startswith("+++ "):
            path = raw[6:] if raw.startswith("+++ b/") else None
        elif raw.startswith("@@"):
            match = re.search(r"\+(\d+)", raw)
            line = int(match[1]) if match else 0
        elif raw.startswith("+") and path:
            added.append((path, line, raw[1:]))
            line += 1
        elif raw.startswith("-") and not raw.startswith("--- "):
            removed.add(raw[1:].strip())
    return [a for a in added if a[2].strip() and a[2].strip() not in removed]


def normalize(name):
    """One spelling for a name across components: `X-Account-Update`, `accountUpdate` and
    `account_update` are the same key; a route keeps its path without parameters."""
    if name.startswith("/"):
        return re.sub(r"\{[^}]*\}|<[^>]*>|:\w+", "*", name.lower()).rstrip("/")
    lowered = name.lower()
    if lowered.startswith("x-"):
        lowered = lowered[2:]
    return re.sub(r"[^a-z0-9]", "", lowered)


def _names(path, text):
    """Names a line sends or reads: quoted strings, routes, query parameters, object keys and
    property reads."""
    names = set(QUOTED.findall(text)) | set(ROUTE.findall(text)) | set(QUERY.findall(text))
    names |= set(PROPERTY.findall(text))
    if path.endswith(SCRIPT):
        names |= set(OBJECT_KEY.findall(text))
    return {n for n in names if n.lower() not in NOT_KEYS}


def _existed(repo, base, spellings):
    """Whether any spelling of the name occurs as a word in the repository before the change."""
    argv = ["git", "grep", "-q", "-F", "-w", "-i"]
    for s in spellings:
        argv += ["-e", s]
    found = subprocess.run([*argv, base, "--"], cwd=repo, capture_output=True, timeout=120)
    return found.returncode == 0


def detect(repo, base, commit, request):
    """{defect, suspected, keys, signals: [{kind, path, line, text}]} for the change."""
    defect = bool(DEFECT.search(request or ""))
    lines = added_lines(repo, base, commit)
    existing = set(_git(repo, "ls-tree", "-r", "--name-only", "--full-tree", base).split("\n"))
    signals = []
    by_key = {}  # normalized name -> [(path, line, text, spelling)]
    for path, n, text in lines:
        if not SOURCE.search(path):
            continue
        for name in _names(path, text):
            by_key.setdefault(normalize(name), []).append((path, n, text, name))
    crossing = {}
    for key, uses in by_key.items():
        source_files = {p for p, *_ in uses if not TEST.search(p)}
        if len(source_files) >= 2 and not _existed(repo, base, {u[3] for u in uses}):
            crossing[key] = uses
    for uses in (crossing[k] for k in sorted(crossing)):
        name = uses[0][3]
        seen = set()
        for path, n, text, _ in uses:
            if path in seen:
                continue
            seen.add(path)
            if TEST.search(path):
                if path in existing:
                    signals.append(dict(kind="tests_send", path=path, line=n, text=text.strip()))
                continue
            signals.append(dict(kind="new_key", path=path, line=n, text=text.strip(), key=name))
        for path, n, text, _ in uses:
            if CONDITION.search(text) and not TEST.search(path):
                signals.append(dict(kind="gated", path=path, line=n, text=text.strip(), key=name))
    for path, n, text in lines:
        if SOURCE.search(path) and not TEST.search(path) and SIDE_CHANNEL.search(text):
            signals.append(dict(kind="side_channel", path=path, line=n, text=text.strip()))
    if defect and ORDERING.search(request or ""):
        signals.append(dict(kind="ordering", path="request", line=0, text=""))
    kinds = {s["kind"] for s in signals}
    new_route = any(k.startswith("/") for k in crossing)  # a new endpoint, called and served
    suspected = defect and (
        ("new_key" in kinds and kinds & {"gated", "tests_send"})
        or "side_channel" in kinds
        or new_route
    )
    names = sorted({uses[0][3] for uses in crossing.values()})
    return dict(defect=defect, suspected=bool(suspected), keys=names, signals=signals)


def evidence(report, limit=8):
    """The signals as cited lines."""
    out = []
    for s in report["signals"]:
        if s["kind"] == "ordering":
            out.append("- ordering: the request is about order, timing or lost messages")
        else:
            out.append(f"- {s['kind']}: {s['path']}:{s['line']} `{s['text'][:160]}`")
        if len(out) >= limit:
            break
    return "\n".join(out)


def reviewer_section(report):
    """The ownership question for the reviewer, with the evidence; '' when nothing was found."""
    if not report["suspected"]:
        return ""
    names = ", ".join(f"`{k}`" for k in report["keys"]) or "a new side channel"
    return f"""## Coordination check (Harness, from the diff)
This is a defect fix that adds coordination between components ({names}):
{evidence(report)}
A flag, cookie, header, retry or follow-up message added so that one more request settles the
outcome only moves the race: the outcome still depends on a message that can be lost, duplicated
or reordered. Decide which component owns the facts the outcome depends on, and whether the fix
belongs there (the owner acts when its own facts change, with no follow-up from another component).
Answer in the JSON with "ownership": "owner" when the change repairs the owner (or no
coordination is involved), or "coordination" when it coordinates around it; for "coordination",
name the owner-side fix in a finding, and ask for a test where the follow-up never arrives."""
