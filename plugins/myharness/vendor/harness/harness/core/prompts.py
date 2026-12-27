"""Writer and correction prompt templates extracted from executor.py (#329, #316, #322)."""

from . import coordination, untrusted

# The line a writer's reply ends with, as every new writer session is told it.
TEST_COMMAND_LINE = """\
TEST_COMMAND: <the shell command from the repo root that runs automated tests for the changed
package, or none if none apply (never a release or full artifact build)>"""
# The writer's brief (#313, #316, #322): cause first, then the smallest change that reuses
# existing code, respects existing module boundaries and pragmatic SOLID cohesion without
# speculative abstractions, and reports a scoped TEST_COMMAND.
BRIEF = """{request}
{context}
Before your first edit, find {target} and the component that owns it.
Make the smallest change there, reusing existing code. Keep responsibilities cohesive and respect
existing module boundaries without introducing single-use interfaces or wrappers. Add none of this:
code that does nothing; a new helper or layer where an existing one would do; checks for cases
that cannot happen; unrequested fallback or legacy paths, or superseded code left behind;
comments or docs that restate the code; tests that mirror the implementation; edits to files
the change does not need.
When the request states a rule that must hold wherever something is kept or shown (everything,
every place, whatever shape, existing data), the smallest change is the smallest one under which
the rule holds at every such place: a place or a case left out is unfinished, not smaller. Before
your first edit, list each place the rule reaches (every store, field and format that holds or
carries it, copies included, and what earlier versions wrote if existing data must keep working)
and what the rule requires there. Leave a place out only where the request, or a document it
names, says so in its own words. Handling older data that the request says must keep working is
requested, not a legacy path. For such a rule, test each kind of place, not the rule once, and
test with what is most likely to break it: data your own code did not write, values that contain
one another, and entries that belong to someone else.
Follow the code's existing patterns and names unless an existing pattern itself causes the defect
or a clarified design decision replaces it. Validate untrusted input at the boundary and keep
the existing auth, secret and injection guards. Make no query, network or paid call per item where
a batch or an existing cache would do, and no unbounded read on a request path.
Test {tested} once, through public behavior, and run the tests.{defect}
Leave your edits uncommitted in the working tree: do not commit, and do not switch branches.
If the request depends on input you cannot read (a command you may not run, a page or file you
cannot open) and you cannot work out its content from the code, do not guess and do not build
part of it: make no change and end your reply with the one line
`BLOCKED_INPUT: <the exact input you need>`.
End your reply with only this block, then the test command, and no other summary:
CHANGE:
- {first}
- OWNER: {owner}{fields}
- CHANGE: the smallest change, in one or two lines
- REUSE: the existing code it uses instead of adding
For a rule over many places, add `- PLACES:` with each place the rule reaches and how the change
meets it there, then each place you left out and the sentence that says it may be.
For a meaningful branch, sequence or state change, add one compact JSON line before TEST_COMMAND.
Use a concrete input, the decision in one sentence, and up to four outcome pairs. Omit FLOW for
a simple edit. Optional fields are question, answer, changed, same, tradeoff and refs
(path:line or path:start-end). List the main case first. For competing actors follow the actual
order and chosen approach. Use "before" pairs for the old order and "cases" for the delivered order.
Use consistent actor names and include waits, rechecks and skipped work. Say what owns a claim
and how long it is held if that changes the outcome.
FLOW: {{"kind":"branch|sequence|state","input":"example input","rule":"decision",\
"cases":[["condition or actor","outcome or action"]]}}
"""
BRIEF += TEST_COMMAND_LINE

FEATURE_BRIEF = dict(
    target="the place this behavior belongs",
    tested="each stated behavior",
    defect="",
    first="PLACE: where the behavior belongs",
    owner="the component that owns it",
    fields="",
)
OWNER_SIDE = """
Prefer the owner-side fix{race}. If the request rules that fix out (another service or
repository, an API or interface it says to keep, files it may not change), do not coordinate around
it: add the line `OUT_OF_SCOPE: <the owner-side fix>` after the block. A risk you can name in code
you may change is yours to fix in this change, not OUT_OF_SCOPE."""
DEFECT_BRIEF = dict(
    target="the cause of the defect",
    tested="each stated behavior and the regression",
    defect=OWNER_SIDE.format(race=""),
    first="CAUSE: the invariant that must hold, and the assumption or mechanism breaking it today",
    owner="the component that holds the facts that outcome depends on",
    fields="",
)
ORDERING_BRIEF = dict(
    DEFECT_BRIEF,
    defect=OWNER_SIDE.format(
        race=", and test a follow-up message that never arrives: coordination added\n"
        "between components only moves the race"
    ),
    fields="""
- ORDERS: what happens when the messages involved arrive in either order, twice (one after the
  other or at the same time), or never
- OPTIONS: the owner-side fix (the owner settles the outcome when its own facts change) and the
  local patch (a new flag, cookie, header, retry or follow-up message), and what each leaves broken
- CHOICE: the one you implement, and why; fix what it would still leave of this defect in code
  you may change, so it leaves nothing""",
)
PACKET = "Existing code related to this request. Use these before adding anything:"

CORRECT = """Independent checks of your last change found the problems below. {task} Run the
tests again. Never install toolchains or dependencies or modify unrelated
lockfiles.{outside}{claim}{unused}

{findings}

For a finding you answer without changing code (the code is right, or it predates this change),
write one line `ANSWER <number>: <why>`; the next review reads it, and does not raise the finding
again unless your answer is wrong.

If a finding needs input you still cannot read, do not repeat the attempt: end your reply with
the one line `BLOCKED_INPUT: <the exact input you need>`.

When updating FLOW, replace the previous FLOW in full with one that describes the delivered change.

End your reply with {ending}"""
FIX = "Fix only what they name, within the original request, and keep every test passing."
CUT = "Make these deletions or replacements, add nothing else, and keep the suite passing."
OUTSIDE_LINE = """
For a finding that needs the change you named OUT_OF_SCOPE: if the request allows it, make it and
drop that line; if not, repeat the line and do not coordinate around it."""
CLAIM_LINE = """
A surviving mutant that cannot change any observable behavior needs no test: instead write one
line `UNOBSERVABLE: <path>:<line> <why>` (an independent reviewer checks the claim)."""
# A reported TEST_COMMAND that was not run, and why (#418), so the next one can run as reported.
UNUSED_LINE = """
Your TEST_COMMAND `{command}` was not run: {reason}. Report one without this problem."""
AMBIGUOUS_COMMAND = (
    "Harness cannot tell that a failing step would fail it (join plain commands with `&&` only, "
    "in parentheses or not, and nothing else: no `;`, `||`, `&`, `sh -c`, unquoted `#` or "
    "substitution, or redirect or pipe on a group; a pipe between plain commands needs a leading "
    "`set -o pipefail;`; a plain command does not start with a redirect or a shell control word "
    "such as `!`, `exec` or `set`, and gives a launcher such as `uv run` only options Harness "
    "knows)"
)
PLACEHOLDER_COMMAND = "it still holds the placeholder {placeholder}"
# A verification command that cannot stand in for the one Harness saw fail (#421).
NO_CHECK_COMMAND = (
    "it runs no build or check Harness recognises, so the verification command that failed ran "
    "again in its place"
)
ENDING = "the TEST_COMMAND line."
CHANGE_ENDING = (
    "only the CHANGE block lines that differ for the change you now deliver (always `- CHANGE:`, "
    "and `- CHOICE:` when your choice changed), then an updated FLOW if useful, "
    "then the TEST_COMMAND line last, and no other "
    "summary."
)
# `run --continue` (#378): the earlier writer's thread gets the correction prompt, after what
# `harness amend` added to the request since its last turn. When that thread cannot be resumed, a
# fresh writer first gets the request and the earlier account of the change.
AMENDED = """The request was amended since your last change. Apply this as well:

{amendment}

"""
TAKEOVER = """{request}

An earlier writer session made the change for this request and cannot be resumed, so the change is
yours now. Its edits are uncommitted in the working tree: build on them, leave your own edits
uncommitted too, and do not commit or switch branches.
Files it changed: {files}
Its account of the change:
{account}

{correction}
The TEST_COMMAND line is:
{test_command}"""
COORDINATION_FINDING = (
    "Harness coordination check: the reviewer found that this defect fix coordinates components "
    "({keys}) instead of repairing the component that owns the facts:\n{evidence}\nMake the owner "
    "settle the outcome itself when its facts change, with no follow-up message, and add a test "
    "where the follow-up never arrives. If the request rules that fix out, end with "
    "OUT_OF_SCOPE: <the owner-side fix>."
)
UNRELIABLE_FINDING = (
    "Mutation testing could not check {files}: the test command `{command}` fails on that code "
    "once it is reformatted (a format or lint check), so it cannot tell a mutant from formatting. "
    "Report a TEST_COMMAND that runs only the tests."
)


def brief(spec, packet, defect):
    """The writer's first prompt for `spec`, with the context packet framed as code to reuse."""
    context = f"\n{PACKET}\n{packet}\n{untrusted.RULE}\n" if packet else ""
    variant = FEATURE_BRIEF
    if defect:
        variant = ORDERING_BRIEF if coordination.ORDERING.search(spec) else DEFECT_BRIEF
    return BRIEF.format(request=spec.strip(), context=context, **variant)


UNPROVEN_LIMIT = 8  # concerns sent, and the characters of each
UNPROVEN = """
The reviewer could not confirm the concerns below from what it was shown. They are not findings
and the review does not count them against you. You can read and run the code: check each one. If
it holds, fix it within the original request; if it does not, change nothing for it.

{concerns}
"""


def correction(findings, cut, change_block, claims, outside=None, unproven=None, unused=None):
    """The writer's correction prompt; quoted output in `findings` is already in data blocks.
    `unproven` are the reviewer's unverified concerns that name code or quote what the change
    touches, in the order to send them (#408, #425); a removal round, which adds nothing, gets
    none. `unused` is the reported TEST_COMMAND that was not run and the reason (#418), as
    dict(command, reason)."""
    listed = "\n".join(f"{i}. {f}" for i, f in enumerate(findings, 1))
    if f"<{untrusted.TAG}>" in listed:
        listed = f"{untrusted.RULE}\n\n{listed}"
    if unproven and not cut:
        shown = [c.strip()[:400] for c in unproven[:UNPROVEN_LIMIT]]
        listed += UNPROVEN.format(concerns="\n".join(f"- {c}" for c in shown))
    return CORRECT.format(
        task=CUT if cut else FIX,
        outside=OUTSIDE_LINE if outside else "",
        claim=CLAIM_LINE if claims else "",
        unused=UNUSED_LINE.format(**unused) if unused else "",
        findings=listed,
        ending=CHANGE_ENDING if change_block else ENDING,
    )


def takeover(spec, files, account, correction):
    """A fresh writer's prompt for `correction`, the correction prompt of a change another writer
    session made: the request and that session's account of the change come first."""
    return TAKEOVER.format(
        request=spec.strip(),
        files=", ".join(files) or "none recorded",
        account=account or "none recorded",
        correction=correction,
        test_command=TEST_COMMAND_LINE,
    )
