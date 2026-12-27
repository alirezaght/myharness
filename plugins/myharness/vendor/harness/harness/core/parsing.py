"""Structured parsing of writer replies (CHANGE block, OUT_OF_SCOPE, UNOBSERVABLE) (#329)."""

import re

CLAIM = re.compile(r"^\s*UNOBSERVABLE:\s*(\S+?):(\d+)\s+(.+?)\s*$", re.MULTILINE)
ANSWER = re.compile(
    r"^[ \t]*(?:[-*+][ \t]*)?(?:\*\*)?ANSWER[ \t]+(\d{1,3})(?:\*\*)?[ \t]*:[ \t]*(.+?)[ \t]*$",
    re.MULTILINE,
)
FIELDS = (
    "CAUSE",
    "PLACE",
    "OWNER",
    "CHANGE",
    "REUSE",
    "CHOICE",
    "ORDERS",
    "OPTIONS",
    # Last: the one field that is a list, so a text cut by length loses places, not other fields.
    "PLACES",
)
# `- OWNER: …`, `1. OWNER: …`, `**OWNER:** …` and `- **OWNER**: …` all count.
_LABEL = r"^[ \t]*(?:[-*+]|\d+[.)])?[ \t]*(?:\*\*|__)?(%s)(?:\*\*|__)?[ \t]*:(?:\*\*|__)?[ \t]*"
ANALYSIS = re.compile(_LABEL % "|".join(FIELDS))  # a field's label; its value follows
_ENDS = re.compile(_LABEL % "OUT_OF_SCOPE|BLOCKED_INPUT|TEST_COMMAND|FLOW")
_ITEM = re.compile(r"[ \t]*(?:[-*+]|\d+[.)])[ \t]")
OUT_OF_SCOPE = re.compile(_LABEL % "OUT_OF_SCOPE" + r"(.+?)[ \t]*$", re.MULTILINE)
BLOCKED_INPUT = re.compile(_LABEL % "BLOCKED_INPUT" + r"(.+?)[ \t]*$", re.MULTILINE)
# What a writer session cannot fetch for itself: a `gh`/`curl`/`wget` call or a URL in the request.
UNREADABLE = re.compile(
    r"\b(?:gh\s+(?:issue|pr|api|run|release|gist)\b[^\n`'\"]*|(?:curl|wget)\s+\S+)|https?://[^\s)>`'\"]+"
)
NOT_A_PROPOSAL = re.compile(
    r"^(none|n/?a|not applicable|nothing|nil|in scope|done|fixed|resolved|-+)(\W|$)|^no\W*$",
    re.IGNORECASE,
)


def analysis(reply):
    """The writer's CHANGE block, in FIELDS order, one `KEY: value` per line; '' when none.
    A value runs to the next field label, OUT_OF_SCOPE, BLOCKED_INPUT, TEST_COMMAND, FLOW or blank
    line. Under a label with nothing after it, the value is the list below it (items, or lines
    indented deeper). A line indented deeper than its field's label belongs to that field even
    when it starts with a field name (an item `- CHANGE: …` under PLACES), except under CHANGE,
    the name of the block's header, whose fields may be nested below it."""
    found = []  # (key, the lines of its value), in the reply's order
    depth = None  # the indent of the label of the field being read; None between fields
    for line in (reply or "").expandtabs().splitlines():
        if not line.strip() or _ENDS.match(line):
            depth = None
            continue
        label = ANALYSIS.match(line)
        indent = len(line) - len(line.lstrip())
        if depth is not None:
            key, value = found[-1]
            if label:
                more = indent > depth and key != "CHANGE"
            else:
                more = value or indent > depth or _ITEM.match(line)
            if more:
                value.append(line)
                continue
        depth = indent if label else None
        if label:
            rest = line[label.end() :].replace("**", "").strip()
            found.append((label[1], [rest] if rest else []))
    fields = {}
    for key, value in found:
        if value := " ".join(" ".join(value).replace("**", "").split()):
            fields[key] = value  # a bare `CHANGE:` header is not a value
    return "\n".join(f"{k}: {fields[k]}" for k in FIELDS if k in fields)


def merged(previous, restated):
    """The CHANGE block after a correction: the fields the writer restated replace the earlier
    ones, and the rest stay (a correction restates only what changed)."""
    fields = dict(line.split(": ", 1) for line in f"{previous}\n{restated}".splitlines() if line)
    return "\n".join(f"{k}: {fields[k]}" for k in FIELDS if k in fields)


def out_of_scope(reply):
    """The owner-side fix the writer says lies outside the request, or None."""
    match = OUT_OF_SCOPE.search(reply or "")
    value = match and match[2].replace("**", "").strip().strip("`'\"").strip()
    return value if value and not NOT_A_PROPOSAL.match(value) else None


def answers(reply):
    """{finding number: the writer's reason} for each finding it answered without changing code
    (`ANSWER 2: the field predates this change`); the first answer to a number counts."""
    found = {}
    for number, why in ANSWER.findall(reply or ""):
        if why := why.replace("**", "").strip():
            found.setdefault(int(number), why[:600])
    return found


def blocked_input(reply):
    """The input the writer says it cannot get and will not guess (`BLOCKED_INPUT: <what>`), or
    None (#338)."""
    match = BLOCKED_INPUT.search(reply or "")
    value = match and match[2].replace("**", "").strip().strip("`'\"").strip()
    return value if value and not NOT_A_PROPOSAL.match(value) else None


def unreadable_inputs(spec):
    """Commands and URLs in the request that the writer's sandbox cannot run or fetch (#338)."""
    return list(dict.fromkeys(m.strip() for m in UNREADABLE.findall(spec or "")))
