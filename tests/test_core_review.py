"""The review packet and the reviewer's reply: four questions in, findings with their kind out."""

import json
import re

import pytest

from harness.core import review, untrusted

REQUEST = "Change fee so values above 10 cost 5."
DIFF = "--- a/calc.py\n+++ b/calc.py\n@@ -1 +1,3 @@\n+def fee(x):\n+    return 5 if x > 10 else 0\n"


def questions(text):
    """The checklist's numbered questions, joined across their wrapped lines."""
    items = re.split(r"(?m)^(\d)\. ", text)[1:]
    return {int(n): " ".join(body.split()) for n, body in zip(items[::2], items[1::2], strict=True)}


def reply(*findings, verdict="REQUEST_CHANGES", **extra):
    return "Here is my review:\n" + json.dumps(
        dict(verdict=verdict, findings=list(findings), **extra)
    )


def test_the_checklist_asks_cause_removal_requirement_and_risk():
    text = review.packet(REQUEST, DIFF)
    asked = questions(text)
    assert sorted(asked) == [1, 2, 3, 4]
    assert asked[1].startswith("Cause") and "component that owns it" in asked[1]
    # a gap the writer itself names in its CHANGE block is never approved past (#313)
    cause = " ".join(asked[1].split())
    assert "says the change it delivers (CHOICE, CHANGE) still leaves part of the request" in cause
    assert "in code the request lets it change, that is a finding: name what closes it" in cause
    assert asked[2].startswith("Removal") and "existing code" in asked[2]
    # a lock the request gives no reason for is removable code, not safety
    assert "locks or other synchronization neither the request nor the cause needs" in " ".join(
        asked[2].split()
    )
    assert asked[3].startswith("Requirement") and "untested" in asked[3]
    assert asked[4].startswith("Risk") and "security hole" in asked[4]
    # the judgment calls moved from the code checks (spec §3, 2026-12-08)
    for call in (
        "every caller already guarantees",
        "unrequested fallback or legacy paths",
        "superseded code left behind without callers",
        "restate the next line",
        "docstrings on new private helpers",
        "assert on internals",
        "existing patterns",
        "clarified design decision or the cause fix replaces that pattern",
    ):
        assert call in asked[2], call
    for call in (
        "per item in a loop",
        "unbounded read on a request path",
        "guard its sibling routes share",
    ):
        assert call in asked[4], call
    # mutation testing and boundary-value hunting left the default review
    assert "mutant" not in text.lower() and "boundary values" not in text.lower()
    # every finding names its kind
    assert '"kind": "cause" | "remove" | "reuse" | "requirement" | "risk"' in text
    assert '"ownership"' not in text


def test_the_severity_bar_rides_every_review_prompt():
    """What is not a finding is told to the reviewer in the first review, the re-review of a
    correction and the follow-up that serves unverified code (calibration #374)."""
    prompts = [
        review.packet(REQUEST, DIFF),
        review.packet(REQUEST, DIFF, previous=["x"], correction=DIFF, diff_summary="1 file"),
        review.follow_up("def fee(x): ...", {}),
    ]
    for text in prompts:
        flat = " ".join(text.split())
        assert "something the writer must fix before this merges" in flat
        assert (
            "a failure that needs an exception, a crash or a race the request does not mention"
            in flat
        )
        assert "tests missing for behavior the request does not state" in flat
        assert "When every concern you have is of that kind, APPROVE." in flat
    # a risk finding names the size at which it hurts, and the bar keeps real defects as findings
    assert "name the size at which it hurts" in " ".join(review.packet(REQUEST, DIFF).split())
    assert "a concrete input or sequence in the code shown that gives a wrong result" in " ".join(
        prompts[0].split()
    )


def test_findings_carry_their_kind():
    findings = [
        dict(kind=kind, where=f"calc.py:{n}", problem=f"problem {n}", fix=f"fix {n}")
        for n, kind in enumerate(review.KINDS, 1)
    ]
    verdict, parsed = review.parse(reply(*findings))
    assert verdict == "REQUEST_CHANGES"
    assert [f["kind"] for f in parsed] == list(review.KINDS)
    for n, f in enumerate(parsed, 1):
        assert f["text"] == f"calc.py:{n}: problem {n} Fix: fix {n}"


@pytest.mark.parametrize("given", [None, "style", "", 3, ["risk"], {"kind": "risk"}])
def test_a_finding_without_or_with_an_unknown_kind_is_a_requirement(given):
    finding = dict(where="calc.py:2", problem="fee(11) returns 0")
    if given is not None:
        finding["kind"] = given
    _, parsed = review.parse(reply(finding, "a finding given as plain text"))
    assert parsed == [
        dict(kind="requirement", text="calc.py:2: fee(11) returns 0"),
        dict(kind="requirement", text="a finding given as plain text"),
    ]


@pytest.mark.parametrize(
    "given, kind",
    [(" Remove ", "remove"), ("REUSE", "reuse"), ("Removal", "remove"), ("Risk", "risk")],
)
def test_a_kind_is_read_in_any_case_or_by_its_question(given, kind):
    _, parsed = review.parse(reply(dict(kind=given, where="calc.py:2", problem="p")))
    assert parsed[0]["kind"] == kind


@pytest.mark.parametrize(
    "text",
    [
        "Looks fine to me.",
        '{"verdict": "LGTM", "findings": []}',
        '{"verdict": "APPROVE", "findings": [}',
    ],
)
def test_a_reply_without_a_valid_verdict_is_unparsed(text):
    assert review.parse(text) == (None, [])


def test_findings_are_capped_and_a_malformed_list_is_empty():
    many = [dict(kind="remove", where=f"a.py:{n}", problem="p") for n in range(9)]
    assert len(review.parse(reply(*many))[1]) == 6
    assert review.parse(json.dumps(dict(verdict="APPROVE", findings="none"))) == ("APPROVE", [])


CANDIDATES = [
    dict(kind="single_use", path="calc.py", line=4, text="def _bump(x):", symbol="_bump"),
]
RISKS = [dict(kind="tls_off", path="client.py", line=7, text="requests.get(url, verify=False)")]
COORDINATION = dict(
    defect=True,
    suspected=True,
    keys=["settle_now"],
    signals=[
        dict(kind="new_key", path="client.py", line=2, text="return {'settle_now': True}"),
        dict(kind="gated", path="server.py", line=2, text="if body.get('settle_now'):"),
    ],
)
ANALYSIS = "CAUSE: the server waits for a follow-up\nOWNER: the server holds the state"


def test_the_packet_carries_analysis_candidates_risks_and_the_coordination_question():
    text = review.packet(
        REQUEST,
        DIFF,
        analysis=ANALYSIS,
        context="## Repository context\ncalc.py:1 `def fee(x):`",
        candidates=CANDIDATES,
        risks=RISKS,
        coordination=COORDINATION,
        command="pytest -q",
    )
    assert "## The writer's CHANGE block\n" + untrusted.data(ANALYSIS) in text
    assert "## Repository context\ncalc.py:1 `def fee(x):`" in text
    assert "## Removal candidates" in text and "calc.py:4 single_use `_bump`" in text
    assert "## Risk signals" in text and "client.py:7 tls_off" in text
    assert "## Coordination check" in text and "`settle_now`" in text
    assert '"ownership": "owner" | "coordination"' in text
    assert "## Test command Harness runs on the captured commit" in text and "`pytest -q`" in text
    assert "no CHANGE block" not in text
    # sections come before the questions they inform
    assert text.index("## Risk signals") < text.index("\n1. Cause")
    assert "re-review" not in text and "## The correction" not in text


def test_the_packet_carries_a_long_list_of_places_whole_with_the_fields_around_it():
    from harness.core import parsing

    items = [f"store {n}: the rows of the person are deleted" for n in range(60)]
    account = parsing.analysis(
        "CHANGE:\n- OWNER: the store\n- PLACES:\n"
        + "".join(f"  - {item}\n" for item in items)
        + "- CHOICE: the owner-side fix"
    )
    text = review.packet(REQUEST, DIFF, analysis=account)
    block = text.split("## The writer's CHANGE block\n")[1].split(f"\n</{untrusted.TAG}>")[0]
    # one line per field: the list is one of them, and no item is cut from it
    assert block.splitlines()[1:] == [
        "OWNER: the store",
        "CHOICE: the owner-side fix",
        "PLACES: - " + " - ".join(items),
    ]


def command_rule(text):
    """What the packet says about the test command, after the command itself, on one line."""
    section = text.split("## Test command Harness runs on the captured commit\n\n")[1]
    return " ".join(section.split("\n\n")[0].split(f"</{untrusted.TAG}>")[1].split())


SENT = dict(previous=["calc.py:2: wrong"], correction="")


@pytest.mark.parametrize("round_two", [{}, SENT, dict(SENT, diff_summary=" calc.py | 3 +++")])
def test_the_packet_asks_for_a_command_finding_only_where_the_change_shows_it(round_two):
    # The reviewer has no tools: it reads the command's text and the change, never what the command
    # collects. A changed test file the command names around is visible; the rest is a doubt, and
    # a finding about it sends the writer to widen a command that already passed (#422).
    text = review.packet(REQUEST, DIFF, command="pytest -q tests/test_calc.py", **round_two)
    assert untrusted.data("`pytest -q tests/test_calc.py`") in text
    # The whole rule: "names only other test files" keeps a command that names no test file (a
    # bare runner, a script, a config path) from drawing a finding, and "the change" is also
    # there in a re-review that carries a summary in place of the diff.
    assert command_rule(text) == (
        "A test file the change adds or edits that this command plainly leaves out (it names only "
        "other test files or another directory, or excludes that file) is a `requirement` finding. "
        'Any other doubt about what the command runs is not a finding: list it under "unverified".'
    )
    assert ("## Diff" in text) == ("diff_summary" not in round_two)
    # nothing asks it to judge what the command covers beyond the files it is shown
    assert "existing tests" not in text and "must run" not in text
    # and "unverified" is the list the reply format says never counts against the change
    assert '"unverified" ("unverified": ["…"]) and it does not count against the change' in text


def test_a_re_review_asks_only_whether_the_findings_are_resolved_and_the_correction_is_sound():
    # A correction is not reviewed from scratch: the four questions were answered on the change
    # already, so a re-review asks about the sent findings and the lines the correction changed.
    correction = "--- a/calc.py\n+++ b/calc.py\n-    return 0\n+    return x // 10"
    text = review.packet(
        REQUEST,
        DIFF,
        analysis=ANALYSIS,
        previous=["calc.py:2: fee(11) returns 0"],
        correction=correction,
        command="pytest -q",
    )
    assert "- calc.py:2: fee(11) returns 0" in text
    assert (
        "## The correction (diff since the reviewed change)\n" + untrusted.data(correction) in text
    )
    asked = questions(text)
    assert sorted(asked) == [1, 2]
    assert asked[1].startswith("Is each finding from the previous round resolved?")
    assert asked[2].startswith("Do the lines the correction changed break a requirement")
    assert "move the cause into a new flag" in asked[2]
    assert "Raise nothing else" in text and "\n1. Cause" not in text
    assert text.index("## The correction") < text.index("re-review of a correction")
    # a correction shown whole has no other batch to leave a finding to
    assert "reviewed in batches" not in text and review.RECHECK_BATCH not in text


def test_a_batch_of_a_correction_is_told_that_it_judges_the_findings_it_lists():
    # Harness decides which batch judges a previous finding (`routed`); the reviewer is told only
    # what follows from that, and nothing about the summary or about files it cannot see.
    assert review.RECHECK_BATCH == (
        "The correction is reviewed in batches and this is one of them. The findings from\n"
        "the previous round listed here are the ones this batch is to judge; the others are judged "
        "with\nother batches."
    )
    mine = dict(correction=DIFF, correction_label="batch 2/3: calc.py")
    text = review.packet(REQUEST, DIFF, previous=["calc.py:2: fee(11) returns 0"], **mine)
    assert "(diff since the reviewed change; batch 2/3: calc.py)\n" in text
    assert text.index("Raise nothing else") < text.index(review.RECHECK_BATCH)
    assert text.index(review.RECHECK_BATCH) < text.index("Reply with only a JSON object")
    # a batch that no previous finding is for still reviews its part of the correction
    alone = review.packet(REQUEST, DIFF, previous=[], **mine)
    assert "## Findings from the previous round\nNone is for this batch to judge.\n\n" in alone
    assert "(diff since the reviewed change; batch 2/3: calc.py)\n" + untrusted.data(DIFF) in alone
    assert review.RECHECK_BATCH in alone and "check each is resolved" not in alone
    # a first review has no previous round to speak of
    assert "## Findings from the previous round" not in review.packet(REQUEST, DIFF)


def test_a_previous_finding_goes_to_the_batches_that_show_the_file_it_names():
    shown = [["src/app/rates.py", "a.py"], ["rates.py", "docs/data.py"], ["tests/test_a.py"]]
    one = "a.py:3: The fee is read per item. Fix: Read it once."
    nested = "src/app/rates.py:9: A rate is negative."
    top = "A town is listed twice in rates.py."
    both = "a.py:1: Its caller in rates.py passes the old key."
    longer = "docs/data.py:4: The sample is stale."  # ends in "a.py", and is not a.py
    lock = "package-lock.json:1: A dependency nobody asked for."
    nowhere = "The request asks for a clamp and gets a floor."
    other = "tests/test_a.pyc and rates.py.orig are build leftovers."  # names no shown path
    routes = review.routed([one, nested, top, both, longer, lock, nowhere, other], shown)
    assert routes == [
        [one, nested, both, lock, nowhere, other],
        [top, both, longer, lock, nowhere, other],
        [lock, nowhere, other],
    ]
    # the order of the findings is kept, and no finding is in no batch
    assert review.routed([], shown) == [[], [], []]


@pytest.mark.parametrize(
    "path, finding, named",
    [
        # the path as it is written, not read as a pattern
        ("pages/[id]/index.tsx", "pages/[id]/index.tsx:3: The id is never checked.", True),
        ("a.py", "The axpy helper is called once per row.", False),
        ("bin/run", "The flag is read twice in bin/run.", True),
        # the end or the start of a longer name is another file
        ("test.js", "cart.test.js:3: Skips the empty cart.", False),
        ("lock.json", "package-lock.json gained a dependency.", False),
        ("bin/run", "bin/run-all starts the server twice.", False),
        ("lib/data", "lib/data/rows.csv keeps a stale row.", False),
        # a file name that is a plain word is, in a finding, most often that word
        ("test", "The test for the clamp is missing.", False),
        ("a", "A build step is a no-op where a real one is needed.", False),
        ("build", "build: The pipeline skips the lint step.", False),
        ("Makefile", "The Makefile target is stale.", False),
        ("Makefile", "Makefile:12: The target is stale.", True),
    ],
)
def test_a_finding_names_a_path_only_where_it_is_written_as_that_path(path, finding, named):
    # one that names no shown path is for every batch: repeated at worst, never left unjudged
    here, elsewhere = review.routed([finding], [[path], ["other.py"]])
    assert (here, elsewhere) == ([finding], [] if named else [finding])


def test_without_a_change_block_or_signals_the_packet_says_so_and_skips_their_sections():
    nothing = dict(COORDINATION, suspected=False, signals=[])
    text = review.packet(REQUEST, DIFF, candidates=[], risks=[], coordination=nothing)
    assert "The writer gave no CHANGE block" in text
    for section in (
        "CHANGE block\n",
        "## Removal candidates",
        "## Risk signals",
        "## Coordination",
    ):
        assert section not in text, section
    assert '"ownership"' not in text
    # one prose line that happens to start with a field is not a CHANGE block
    prose = review.packet(REQUEST, DIFF, analysis="CHANGE: I updated calc.py")
    assert "The writer gave no CHANGE block" in prose and "I updated calc.py" in prose
    assert "## The writer's CHANGE block" not in prose


@pytest.mark.parametrize(
    "analysis, block",
    [
        ("", False),
        (None, False),
        ("CHANGE: I updated calc.py", False),
        ("OWNER: the server\nCHOICE: settle on its own", True),
    ],
)
def test_a_change_block_needs_two_fields(analysis, block):
    # one predicate for the review packet, the correction prompt and the result's root cause
    assert review.has_change_block(analysis) is block


@pytest.mark.parametrize(
    "text, answer",
    [
        ('{"verdict": "APPROVE", "ownership": "owner", "findings": []}', "owner"),
        ('x {"verdict": "REQUEST_CHANGES", "ownership": "coordination"} y', "coordination"),
        ('{"verdict": "APPROVE", "ownership": "both"}', None),
        ('{"verdict": "APPROVE", "findings": []}', None),
        ("[1, 2]", None),
        ("{not json}", None),
        ("", None),
        (None, None),
    ],
)
def test_the_ownership_answer_is_owner_coordination_or_none(text, answer):
    assert review.ownership(text) == answer


def test_what_the_reviewer_could_not_see_is_reported_but_is_not_a_finding():
    # #336: batches reported code they were not shown as findings ("I could not read the service")
    seen = dict(kind="cause", where="calc.py:3", problem="the new branch is never reached", fix="x")
    unseen = dict(
        kind="remove", where="svc.py:9", problem="possibly dead; I could not read the service"
    )
    text = reply(seen, unseen, unverified=["whether the caller passes a tenant id"])
    verdict, findings = review.parse(text)
    assert verdict == "REQUEST_CHANGES"
    assert [f["text"].split(":")[0] for f in findings] == ["calc.py"]
    assert review.unverified(text) == [
        "whether the caller passes a tenant id",
        "svc.py:9: possibly dead; I could not read the service",
    ]
    assert review.unverified(reply(seen)) == []
    assert review.unverified("not json") == []
    assert '"unverified"' in review.packet(REQUEST, DIFF)


def test_the_same_finding_from_two_batches_is_one_finding():
    a = dict(
        kind="requirement", text="a.py:4: the test asserts a field the required tests do not name"
    )
    b = dict(
        kind="requirement",
        text="a.py:9: test asserts a field the required tests list does not name",
    )
    other = dict(kind="requirement", text="b.py:2: the date is parsed without a time zone")
    risky = dict(
        kind="risk", text="a.py:4: the test asserts a field the required tests do not name"
    )
    # a repeat merges whichever kind a batch filed it under; other words stay a finding of their own
    assert review.merge([a, b, other]) == [a, other]
    assert review.merge([a, risky]) == [a]
    assert review.merge([other, dict(kind="risk", text="b.py:2: an unbounded query per item")]) == [
        other,
        dict(kind="risk", text="b.py:2: an unbounded query per item"),
    ]
    assert review.merge([]) == []


def test_the_packet_carries_the_writers_answers_into_every_batch():
    answers = [("calc.py:3: unused field", "it predates this change")]
    text = review.packet(
        REQUEST,
        DIFF,
        previous=["calc.py:3: unused field"],
        correction=DIFF,
        answers=answers,
        batch_label="batch 2/3: calc.py",
    )
    assert "## The writer's answers to those findings" in text
    assert "- calc.py:3: unused field\n  Answer: it predates this change" in text
    assert "stays a finding only when the answer is wrong" in text
    assert "answers to those findings" not in review.packet(REQUEST, DIFF)


def test_the_writers_answer_lines_are_read_by_finding_number():
    from harness.core import parsing

    text = "Done.\nANSWER 2: the field predates this change\n- **ANSWER 1:** moved to the owner\nANSWER 2: second"
    assert parsing.answers(text) == {
        1: "moved to the owner",
        2: "the field predates this change",
    }
    assert parsing.answers("an ANSWER in prose, ANSWER 3: not at a line start") == {}
    assert parsing.answers(None) == {}
