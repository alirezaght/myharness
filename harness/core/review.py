"""One fresh, tool-less review over a bounded packet: the request, the diff and the checks.

The reviewer cannot read or run anything; everything it judges is in the packet, so its cost is one
call (or parallel batches when a large diff exceeds the review limit, #317). It answers four
questions (cause, removal, requirement, risk) and returns a verdict and findings, each with the
kind of question it answers; they go back to the writer unchanged.
"""

import json
import re

from . import architecture as arch_check
from . import coordination as coordination_check
from . import risk, slop, untrusted
from . import test_quality as tq_check

KINDS = ("cause", "remove", "reuse", "requirement", "risk")
# A reviewer may name the question instead of the kind.
TITLES = {"removal": "remove"}

CHECKLIST = """Answer four questions, against the request:
1. Cause (`cause`). Does the change fix the cause in the component that owns it? A new flag,
   cookie, header, retry or follow-up message the outcome now depends on only moves the problem:
   name the owner-side fix. When the writer's CHANGE block says the change it delivers (CHOICE,
   CHANGE) still leaves part of the request broken (an order, a race, a path) in code the request
   lets it change, that is a finding: name what closes it. Also check any architecture or module
   boundary signal above (cycles, reversed dependencies, mixed responsibilities).
2. Removal (`remove`, `reuse`). What can be deleted, or replaced with existing code, without
   losing a stated behavior? Look for defensive checks on values every caller already guarantees,
   locks or other synchronization neither the request nor the cause needs, unrequested fallback
   or legacy paths, superseded code left behind without callers, comments that restate the next
   line, docstrings on new private helpers, tests that assert on internals, single-use interfaces
   or wrappers, and code that breaks the existing patterns or names (unless a clarified design
   decision or the cause fix replaces that pattern). Name the lines to delete or the existing
   code to use.
3. Requirement (`requirement`). Is a requirement the request states, error cases included, broken
   or untested, is existing behavior broken, or does the change invent validation limits,
   rejections, or restrictions the request did not ask for? Nothing the request does not state.
4. Risk (`risk`). Does the change add a security hole, a per-item or unbounded cost, or a
   scalability limit on a real path: a query, network or paid call per item in a loop, an
   unbounded read on a request path, a new route without the guard its sibling routes share? Only
   with evidence from the diff or the risk signals, and name the size at which it hurts."""

# A re-review checks the correction, not the whole change again (it was reviewed already).
RECHECK = """This is a re-review of a correction. Answer only these two questions:
1. Is each finding from the previous round resolved? One that is not stays a finding, with its
   kind (`cause`, `remove`, `reuse`, `requirement`, `risk`).
2. Do the lines the correction changed break a requirement the request states, add a risk, or
   move the cause into a new flag, cookie, header, retry or follow-up message?
Raise nothing else (still answer `ownership` when asked): the rest was reviewed already."""

# A correction too large for one packet is rechecked in batches (#419); `routed` gives each batch
# the findings it judges, so the reviewer is not asked to work that out.
RECHECK_BATCH = """The correction is reviewed in batches and this is one of them. The findings from
the previous round listed here are the ones this batch is to judge; the others are judged with
other batches."""

FORMAT = """Reply with only a JSON object:
{"verdict": "APPROVE" | "REQUEST_CHANGES",
 "findings": [{"kind": "cause" | "remove" | "reuse" | "requirement" | "risk",
               "where": "file:line or area", "problem": "what is wrong, concretely",
               "fix": "the smallest correct change"}]}
Use REQUEST_CHANGES only for a finding you can point to in the code shown above; list at most 6
findings, most important first. No other style remarks. You cannot open files: what depends on code
you were not shown (another file, a service, a caller) is not a finding; list it in one line under
"unverified" ("unverified": ["…"]) and it does not count against the change.
A finding is something the writer must fix before this merges: a concrete input or sequence in the
code shown that gives a wrong result, a requirement the request states that is broken, or a cost on
a path the code shows to be large or unbounded. These are not findings; leave them out or list them
under "unverified": a failure that needs an exception, a crash or a race the request does not
mention and the change does not make likelier than the code was before; hardening and style
preferences; a cost whose size the code does not show; tests missing for behavior the request does
not state. When every concern you have is of that kind, APPROVE."""

OWNERSHIP_FORMAT = (
    FORMAT.replace(
        '"REQUEST_CHANGES",\n', '"REQUEST_CHANGES",\n "ownership": "owner" | "coordination",\n', 1
    )
    + '\n"ownership" answers the coordination check above.'
)


# The one follow-up to a review that listed code it could not see (#377).
FOLLOW_UP = """Harness read this code from the captured commit because you listed it as unverified.
An excerpt of long code stops before its end.
Settle each item you listed: when the code shows a defect, make it a finding; when it does not,
drop the item; when it still does not tell, keep the item under "unverified". This is the only
follow-up, and its reply replaces your first one: repeat every earlier finding that still stands,
and give your final verdict."""


def has_change_block(analysis):
    """Whether the writer's analysis (executor.analysis) is a CHANGE block: two fields or more.
    One matched field is a prose line that happens to start with a field name, not a block."""
    return bool(analysis) and "\n" in analysis.strip()


def _change_block(analysis):
    """The writer's CHANGE block, or the note that it gave none."""
    if has_change_block(analysis):
        return "## The writer's CHANGE block\n" + untrusted.data(analysis.strip())
    note = "The writer gave no CHANGE block."
    return f"{note} What it gave:\n{untrusted.data(analysis.strip())}" if analysis else note


def packet(
    request,
    diff,
    analysis=None,
    context=None,
    candidates=None,
    risks=None,
    coordination=None,
    outside=None,
    previous=None,
    command=None,
    correction=None,
    architecture=None,
    test_quality=None,
    diff_summary=None,
    batch_label=None,
    answers=None,
    correction_label=None,
):
    """The reviewer's prompt. When `correction` and `diff_summary` are both given (a slim round-2
    re-review of an already-reviewed change, #323), only the whole-change `--stat` summary and the
    correction diff are included instead of resending unchanged files. `correction_label` names
    the batch when `correction` is one batch of the correction's diff; `previous` and `answers`
    are then the ones that batch judges (`routed`)."""
    part = f"; {correction_label}" if correction_label else ""
    asked = coordination_check.reviewer_section(coordination) if coordination else ""
    diff_section = (
        f"## Whole change summary\n{untrusted.data(diff_summary)}"
        if (correction is not None and diff_summary is not None)
        else f"## Diff{f' ({batch_label})' if batch_label else ''}\n{untrusted.data(diff)}"
    )
    parts = [
        f"You are reviewing a change made for this request. {untrusted.RULE}",
        "## Request",
        request.strip(),
        _change_block(analysis),
        f"## The writer's OUT_OF_SCOPE line\n{untrusted.data(outside.strip())}\n"
        "The writer says the request rules this fix out. If the request allows "
        "it, a gap the change leaves is still a finding."
        if outside
        else None,
        diff_section,
        context,
        slop.reviewer_section(candidates),
        risk.reviewer_section(risks),
        arch_check.reviewer_section(architecture),
        tq_check.reviewer_section(test_quality),
        asked,
    ]
    if command:
        parts += [
            "## Test command Harness runs on the captured commit",
            untrusted.data(f"`{command}`")
            + "\nA test file the change adds or edits that this command plainly leaves out (it "
            "names only other test files or another directory, or excludes that file) is a "
            "`requirement` finding. Any other doubt about what the command runs is not a finding: "
            'list it under "unverified".',
        ]
    if previous:
        parts += [
            "## Findings from the previous round (check each is resolved; where the writer calls a "
            "surviving mutant unobservable, raise a finding if that is wrong)",
            untrusted.data("\n".join(f"- {f}" for f in previous)),
        ]
    elif correction_label:
        parts.append("## Findings from the previous round\nNone is for this batch to judge.")
    if correction is not None:
        parts.append(
            f"## The correction (diff since the reviewed change{part})\n"
            + (untrusted.data(correction) if correction else "The correction changed no file.")
            + "\nCHANGE block lines the correction did not restate predate it: where they differ, "
            "this diff decides."
        )
    if answers:
        parts += [
            "## The writer's answers to those findings",
            untrusted.data("\n".join(f"- {finding}\n  Answer: {why}" for finding, why in answers)),
            "A finding the writer answered stays a finding only when the answer is wrong or the "
            "code shown contradicts it; then say why. Otherwise do not raise it again.",
        ]
    parts += [
        CHECKLIST if correction is None else RECHECK,
        RECHECK_BATCH if correction_label else None,
        OWNERSHIP_FORMAT if asked else FORMAT,
    ]
    return "\n\n".join(p for p in parts if p)


def follow_up(code, refused, ownership=False, first=None):
    """The prompt that serves a reviewer the `code` it listed as unverified. `first` is (packet,
    reply) of its first turn, for a host whose reviewer cannot resume its session."""
    parts = [
        *(
            [
                first[0],
                "## Your reply to the packet above (your first verdict)\n"
                + untrusted.data(first[1]),
            ]
            if first
            else [untrusted.RULE]
        ),
        "## The code you listed as unverified",
        untrusted.data(code),
        "Not served:\n"
        + untrusted.data("\n".join(f"- {what}: {why}" for what, why in refused.items()))
        if refused
        else None,
        FOLLOW_UP,
        OWNERSHIP_FORMAT if ownership else FORMAT,
    ]
    return "\n\n".join(p for p in parts if p)


def final(first, reply):
    """The follow-up's `reply` as the review's reply; the first answer to the coordination check
    stands when the follow-up does not repeat it."""
    if ownership(first) and not ownership(reply):
        return json.dumps(dict(_data(reply), ownership=ownership(first)))
    return reply


def _kind(value):
    """A known kind, read in any case or by its question's title; otherwise "requirement"."""
    if not isinstance(value, str):
        return "requirement"
    value = value.strip().strip("`'\"").lower()
    value = TITLES.get(value, value)
    return value if value in KINDS else "requirement"


# A finding that says the reviewer could not see what it judges is a question, not a defect.
UNSEEN = re.compile(
    r"(?i)\b(?:could\s?n[o']t|can\s?not|can't|unable to|did not|didn't)\s+(?:read|see|open|view|"
    r"verify|confirm|find|check)\b|\bunconfirmed\b|\bunverified\b|\bnot shown\b"
    r"|\boutside (?:this|the) (?:batch|diff|packet)\b"
)


def _data(reply):
    match = re.search(r"\{.*\}", reply or "", re.DOTALL)
    try:
        data = json.loads(match[0]) if match else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _read(reply):
    """(verdict, findings, unverified) from the reply; the verdict is None when it gave none."""
    data = _data(reply)
    verdict = data and data.get("verdict")
    if verdict not in ("APPROVE", "REQUEST_CHANGES"):
        return None, [], []
    found = data.get("findings")
    findings, unverified = [], []
    for f in found if isinstance(found, list) else []:
        if isinstance(f, dict):
            text = f"{f.get('where', '?')}: {str(f.get('problem') or '').strip()}"
            if f.get("fix"):
                text += f" Fix: {str(f['fix']).strip()}"
            item = dict(kind=_kind(f.get("kind")), text=text)
        elif isinstance(f, str):
            item = dict(kind="requirement", text=f)
        else:
            continue
        (unverified if UNSEEN.search(item["text"]) else findings).append(item)
    claimed = data.get("unverified")
    claims = (
        [str(c).strip() for c in claimed if str(c).strip()] if isinstance(claimed, list) else []
    )
    return verdict, findings[:6], claims + [i["text"] for i in unverified]


def parse(reply):
    """(verdict, [{kind, text}]) from the reviewer's reply; None verdict when it gave none.
    What the reviewer says it could not see is not a finding (see `unverified`)."""
    verdict, findings, _ = _read(reply)
    return verdict, findings


def unverified(reply):
    """What the reviewer could not check from its packet: its `unverified` lines and the findings
    that say they rest on code it was not shown. Reported, and never counted against the change;
    the ones that name tracked code or quote what the change touches also go to the writer's
    correction round (#408, #425)."""
    return _read(reply)[2]


def _words(text):
    return {w for w in re.findall(r"[a-z0-9_]+", text.lower()) if len(w) > 2}


def _similar(a, b):
    """Whether two findings say the same thing: the same kind of question and most of the same
    words, or the same file and many of them."""
    wa, wb = _words(a["text"]), _words(b["text"])
    if not wa or not wb:
        return a["text"] == b["text"]
    overlap = len(wa & wb) / len(wa | wb)
    if a["kind"] == b["kind"]:
        return overlap >= 0.6
    same_file = a["text"].split(":", 1)[0] == b["text"].split(":", 1)[0]
    return overlap >= 0.8 or (same_file and overlap >= 0.7)


def merge(findings):
    """The findings with repeats removed, first one kept (batches of one diff raise the same
    finding about the same lines)."""
    kept = []
    for f in findings:
        if not any(_similar(f, k) for k in kept):
            kept.append(f)
    return kept


def _names(text, path):
    """Whether `text` names this path itself, not a longer path or name that contains it. A path
    with no folder or extension (`test`, `Makefile`) is a word of prose too: it is named only
    with a line number."""
    after = r"(?![\w/-]|\.\w)" if re.search(r"[./]", path) else r":\d"
    return bool(re.search(rf"(?<![\w./-]){re.escape(path)}{after}", text))


def routed(findings, shown):
    """The previous findings each batch of a correction is to judge (#419); `shown` is the
    repo-relative paths each batch shows. A finding goes to the batches that show a path its text
    names, and to those alone. One that names no shown path (a lockfile or generated file, a file
    the correction left alone, no file at all) goes to every batch, so none is left without a
    judge; a finding two batches then repeat is one that `merge` removes."""
    places = [
        {i for i, paths in enumerate(shown) if any(_names(f, p) for p in paths)} for f in findings
    ]
    return [
        [f for f, at in zip(findings, places, strict=True) if not at or i in at]
        for i in range(len(shown))
    ]


def ownership(reply):
    """The reviewer's answer to the coordination check: "owner", "coordination" or None."""
    match = re.search(r"\{.*\}", reply or "", re.DOTALL)
    try:
        value = json.loads(match[0]).get("ownership") if match else None
    except (ValueError, AttributeError):
        return None
    return value if value in ("owner", "coordination") else None
