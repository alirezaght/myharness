"""One fresh, tool-less review over a bounded packet: the request, the diff and the checks.

The reviewer cannot read or run anything; everything it judges is in the packet, so its cost is one
call. It returns a verdict and concrete findings, which go back to the writer unchanged.
"""

import json
import re

CHECKLIST = """Check, against the request:
1. Every stated requirement is implemented, including each error case and its exact status/shape.
2. Input validation at the public boundary: wrong and look-alike types, missing or extra fields,
   values at and beyond every limit (including input the parser or a conversion cannot handle),
   oversized or malformed payloads, and validation happening before any lookup or write.
3. Atomicity and concurrency where the request asks for it: every read and write that must be
   atomic happens under the same lock or transaction, and concurrent paths share it.
4. Existing behavior is retained.
5. The delivered tests would fail if each requirement above were broken: they exercise the
   boundaries and, for writes, check the right records changed and bystanders did not.
6. The test command Harness runs covers the repository's existing tests as well as the new ones;
   a command that runs only the new tests, or no tests, is a finding.
7. For a defect fix: the change repairs the component that owns the facts the outcome depends
   on. A new flag, cookie, header, retry or follow-up message between components, which the
   outcome now depends on arriving, is a finding that names the owner-side fix."""

FORMAT = """Reply with only a JSON object:
{"verdict": "APPROVE" | "REQUEST_CHANGES",
 "findings": [{"where": "file:line or area", "problem": "what is wrong, concretely",
               "fix": "the smallest correct change"}]}
Use REQUEST_CHANGES only for a defect or a missing test you can point to in the diff; list at most
6 findings, most important first. No style remarks."""


OWNERSHIP_FORMAT = """Reply with only a JSON object:
{"verdict": "APPROVE" | "REQUEST_CHANGES",
 "ownership": "owner" | "coordination",
 "findings": [{"where": "file:line or area", "problem": "what is wrong, concretely",
               "fix": "the smallest correct change"}]}
"ownership" answers the coordination check above. Use REQUEST_CHANGES only for a defect or a
missing test you can point to in the diff; list at most 6 findings, most important first. No style
remarks."""


def packet(request, diff, tests=None, previous=None, context=None, command=None, ownership=False):
    parts = [
        "You are reviewing a change made for this request.",
        "## Request",
        request.strip(),
        "## Diff",
        diff,
    ]
    if context:
        parts.append(context)
    if command:
        parts += ["## Test command Harness runs on the captured commit", f"`{command}`"]
    if tests:
        parts += [
            "## Delivered tests on the captured commit",
            f"command: {tests['command']}\nexit: {tests['exit']}\n{tests['tail'][-1500:]}",
        ]
    if previous:
        parts += [
            "## Findings from the previous round (check each is resolved)",
            "\n".join(f"- {f}" for f in previous),
        ]
    parts += [CHECKLIST, OWNERSHIP_FORMAT if ownership else FORMAT]
    return "\n\n".join(parts)


def parse(reply):
    """(verdict, findings) from the reviewer's reply; None verdict when it gave none."""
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
    findings = []
    for f in data.get("findings") or []:
        if isinstance(f, dict):
            text = f"{f.get('where', '?')}: {f.get('problem', '').strip()}"
            if f.get("fix"):
                text += f" Fix: {f['fix'].strip()}"
            findings.append(text)
        elif isinstance(f, str):
            findings.append(f)
    return verdict, findings[:6]


def ownership(reply):
    """The reviewer's answer to the coordination check: "owner", "coordination" or None."""
    match = re.search(r"\{.*\}", reply or "", re.DOTALL)
    try:
        value = json.loads(match[0]).get("ownership") if match else None
    except (ValueError, AttributeError):
        return None
    return value if value in ("owner", "coordination") else None
