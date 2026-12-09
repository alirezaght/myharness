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
from . import risk, slop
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
   locks or other synchronization neither the request nor the cause needs, comments that restate
   the next line, docstrings on new private helpers, tests that assert on internals, single-use
   interfaces or wrappers, and code that breaks the existing patterns or names. Name the lines to
   delete or the existing code to use.
3. Requirement (`requirement`). Is a requirement the request states, error cases included, broken
   or untested, is existing behavior broken, or does the change invent validation limits,
   rejections, or restrictions the request did not ask for? Nothing the request does not state.
4. Risk (`risk`). Does the change add a security hole, a per-item or unbounded cost, or a
   scalability limit on a real path: a query, network or paid call per item in a loop, an
   unbounded read on a request path, a new route without the guard its sibling routes share? Only
   with evidence from the diff or the risk signals."""

# A re-review checks the correction, not the whole change again (it was reviewed already).
RECHECK = """This is a re-review of a correction. Answer only these two questions:
1. Is each finding from the previous round resolved? One that is not stays a finding, with its
   kind (`cause`, `remove`, `reuse`, `requirement`, `risk`).
2. Do the lines the correction changed break a requirement the request states, add a risk, or
   move the cause into a new flag, cookie, header, retry or follow-up message?
Raise nothing else (still answer `ownership` when asked): the rest was reviewed already."""

FORMAT = """Reply with only a JSON object:
{"verdict": "APPROVE" | "REQUEST_CHANGES",
 "findings": [{"kind": "cause" | "remove" | "reuse" | "requirement" | "risk",
               "where": "file:line or area", "problem": "what is wrong, concretely",
               "fix": "the smallest correct change"}]}
Use REQUEST_CHANGES only for a finding you can point to in the diff; list at most 6 findings, most
important first. No other style remarks."""

OWNERSHIP_FORMAT = (
    FORMAT.replace(
        '"REQUEST_CHANGES",\n', '"REQUEST_CHANGES",\n "ownership": "owner" | "coordination",\n', 1
    )
    + '\n"ownership" answers the coordination check above.'
)


def has_change_block(analysis):
    """Whether the writer's analysis (executor.analysis) is a CHANGE block: two fields or more.
    One matched field is a prose line that happens to start with a field name, not a block."""
    return bool(analysis) and "\n" in analysis.strip()


def _change_block(analysis):
    """The writer's CHANGE block, or the note that it gave none."""
    if has_change_block(analysis):
        return "## The writer's CHANGE block\n" + analysis.strip()
    note = "The writer gave no CHANGE block."
    return f"{note} The one field it gave: {analysis.strip()}" if analysis else note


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
):
    """The reviewer's prompt. When `correction` and `diff_summary` are both given (a slim round-2
    re-review of an already-reviewed change, #323), only the whole-change `--stat` summary and the
    correction diff are included instead of resending unchanged files."""
    asked = coordination_check.reviewer_section(coordination) if coordination else ""
    diff_section = (
        f"## Whole change summary\n{diff_summary}"
        if (correction is not None and diff_summary is not None)
        else (f"## Diff ({batch_label})\n{diff}" if batch_label else f"## Diff\n{diff}")
    )
    parts = [
        "You are reviewing a change made for this request.",
        "## Request",
        request.strip(),
        _change_block(analysis),
        f"## The writer's OUT_OF_SCOPE line\n{outside.strip()}\nThe writer says the request rules "
        "this fix out. If the request allows it, a gap the change leaves is still a finding."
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
            f"`{command}`\nIt must run the repository's existing tests as well as the new ones; "
            "if it does not, that is a `requirement` finding.",
        ]
    if previous:
        parts += [
            "## Findings from the previous round (check each is resolved)",
            "\n".join(f"- {f}" for f in previous),
            None
            if correction is None
            else "## The correction (diff since the reviewed change)\n"
            + (correction or "The correction changed no file.")
            + "\nCHANGE block lines the correction did not restate predate it: where they differ, "
            "this diff decides.",
        ]
    parts += [CHECKLIST if correction is None else RECHECK, OWNERSHIP_FORMAT if asked else FORMAT]
    return "\n\n".join(p for p in parts if p)


def _kind(value):
    """A known kind, read in any case or by its question's title; otherwise "requirement"."""
    if not isinstance(value, str):
        return "requirement"
    value = value.strip().strip("`'\"").lower()
    value = TITLES.get(value, value)
    return value if value in KINDS else "requirement"


def parse(reply):
    """(verdict, [{kind, text}]) from the reviewer's reply; None verdict when it gave none."""
    match = re.search(r"\{.*\}", reply or "", re.DOTALL)
    if not match:
        return None, []
    try:
        data = json.loads(match[0])
    except ValueError:
        return None, []
    verdict = data.get("verdict")
    if verdict not in ("APPROVE", "REQUEST_CHANGES"):
        return None, []
    found = data.get("findings")
    findings = []
    for f in found if isinstance(found, list) else []:
        if isinstance(f, dict):
            text = f"{f.get('where', '?')}: {str(f.get('problem') or '').strip()}"
            if f.get("fix"):
                text += f" Fix: {str(f['fix']).strip()}"
            findings.append(dict(kind=_kind(f.get("kind")), text=text))
        elif isinstance(f, str):
            findings.append(dict(kind="requirement", text=f))
    return verdict, findings[:6]


def ownership(reply):
    """The reviewer's answer to the coordination check: "owner", "coordination" or None."""
    match = re.search(r"\{.*\}", reply or "", re.DOTALL)
    try:
        value = json.loads(match[0]).get("ownership") if match else None
    except (ValueError, AttributeError):
        return None
    return value if value in ("owner", "coordination") else None
