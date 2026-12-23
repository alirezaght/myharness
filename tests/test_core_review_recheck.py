"""#419: a correction larger than one review packet is rechecked in batches, as a first review
is, and the review stage records how much of each diff the reviewer was given. The writer is the
stand-in CLI from `test_core_executor.py`."""

import json
import random
import re

import pytest
from test_core_executor import execute, repo  # noqa: F401 - the stand-in CLI fixture

from harness.core import capture, review, untrusted
from harness.core.stops import Stop

ANSWER = "the rows are read once at import"
FIRST = dict(kind="risk", where="rates.py:1", problem="The table is too short.", fix="Fill it.")
SHARED = dict(kind="risk", where="towns.py:2", problem="Row keys repeat a prefix.", fix="Drop it.")
ONLY_ONE = dict(kind="requirement", where="rates.py:9", problem="A rate is negative.", fix="Fix.")
ONLY_TWO = dict(kind="remove", where="towns.py:5", problem="An unused town is listed.", fix="Cut.")


def tables(tag="row", **rows):
    """One module per name, each a table of that many rows: 1000 rows are about 27 KB of diff."""
    return {
        f"{name}.py": "ROWS = [\n"
        + "".join(f'    ("{name}-{tag}-{i}", {i}),\n' for i in range(count))
        + "]\n"
        for name, count in rows.items()
    }


def says(verdict="APPROVE", *findings):
    return json.dumps(dict(verdict=verdict, findings=list(findings)))


@pytest.fixture
def corrected(repo, monkeypatch, tmp_path):  # noqa: F811
    """A run whose writer leaves `first` and then, asked for a correction, `second` in the
    checkout. Returns the result and the recheck packets, keyed by the batch of the change and
    the batch of the correction each one shows (0 when it is not one of several)."""

    def run_it(
        first,
        second,
        recheck=lambda change, correction: says(),
        cut_first=False,
        first_review=lambda text: says("REQUEST_CHANGES", FIRST),
        **options,
    ):
        test = "import rates\n\n\ndef test_rows():\n    assert rates.ROWS\n"
        for turn, files in ((1, first | {"test_tables.py": test}), (2, second)):
            for name, text in files.items():
                path = tmp_path / "rounds" / str(turn) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
        monkeypatch.setenv("FAKE_SCENARIO", "rounds")
        monkeypatch.setenv("FAKE_ROUNDS", str(tmp_path / "rounds"))
        monkeypatch.setenv("FAKE_ANSWER", ANSWER)
        run = execute(repo, **options)[2]
        make, rechecks, reviewed = run.make_reviewer, {}, []
        if cut_first:  # the first review sees part of the change; later ones use the real limit
            batches = capture.review_diff_batches

            def first_review_cut(*args, **named):
                return batches(*args, **named) if reviewed else batches(*args, limit=170, **named)

            monkeypatch.setattr(capture, "review_diff_batches", first_review_cut)

        def reviewer(n):  # parallel batches: answer by what is asked, not by order
            session = make(n)

            def send(text):
                reviewed.append(text)
                if "re-review of a correction" not in text:
                    return first_review(text)
                labels = (r"## Diff \(batch (\d)/", r"reviewed change; batch (\d)/")
                key = tuple(int(m[1]) if (m := re.search(p, text)) else 0 for p in labels)
                rechecks[key] = text
                return recheck(*key)

            session.send = send
            return session

        run.make_reviewer = reviewer
        return run.execute(), rechecks

    return run_it


def codes(result):
    return {n["code"] for n in result["notes"]}


def stages(result):
    return [s for s in result["stages"] if s["stage"] == "review"]


def correction(packet):
    shown = packet.split("## The correction (diff since the reviewed change", 1)[1]
    return shown.split("\n\nThis is a re-review", 1)[0]


def test_a_correction_larger_than_one_packet_is_rechecked_whole_in_batches(corrected):
    rows = dict(rates=1000, routes=1000, towns=1000)
    result, rechecks = corrected(tables(**dict.fromkeys(rows, 2)), tables(**rows))
    assert result["rounds"] == 2 and sorted(rechecks) == [(0, 1), (0, 2)]
    assert "review_partial" not in codes(result) and result["status"] == "approved"
    # every row of every file reaches one reviewer, and no batch is cut
    shown = "".join(correction(packet) for packet in rechecks.values())
    assert "[diff truncated" not in shown
    for name in rows:
        assert all(shown.count(f'+    ("{name}-row-{i}", {i}),\n') == 1 for i in (2, 500, 999))
    # each batch is a recheck of its own: the two questions about its part of the correction, and
    # that the previous findings it lists are the ones it judges
    for (_, batch), packet in rechecks.items():
        assert f"change; batch {batch}/2: " in packet
        assert "Raise nothing else" in packet and "\n1. Cause" not in packet
        assert review.RECHECK_BATCH in packet
        assert "## Whole change summary\n" in packet and "## Diff" not in packet
        assert correction(packet).count("Whole correction summary:\nrates.py") == 1
    # the previous finding names rates.py, and so does the writer's answer to it: the batch that
    # shows rates.py has both (the finding once more above its answer), the other has neither
    finding = "- rates.py:1: The table is too short. Fix: Fill it."
    one, two = rechecks[0, 1], rechecks[0, 2]
    assert one.count(finding) == 2 and f"Answer: {ANSWER}" in one
    assert "diff --git a/rates.py" in one and "diff --git a/rates.py" not in two
    assert finding not in two and "Answer:" not in two
    assert "## Findings from the previous round\nNone is for this batch to judge." in two
    assert '+    ("towns-row-999", 999),\n' in correction(two)
    first, recheck = stages(result)
    assert recheck["recheck"] and recheck["batches"] == 2
    # the stage records what the reviewer was given of each diff
    assert capture.DIFF_LIMIT < recheck["correction_chars"] < 4 * capture.DIFF_LIMIT
    assert (recheck["correction_truncated"], recheck["correction_omitted"]) == (0, 0)
    assert 0 < first["diff_chars"] < capture.DIFF_LIMIT
    assert (first["diff_truncated"], first["diff_omitted"]) == (0, 0)
    assert "correction_chars" not in first and "diff_chars" not in recheck


def test_the_batches_of_a_recheck_merge_their_findings(corrected):
    rows = dict(rates=1000, routes=1000, towns=1000)
    replies = {
        (0, 1): says("REQUEST_CHANGES", SHARED, ONLY_ONE),
        (0, 2): says("REQUEST_CHANGES", ONLY_TWO, SHARED),
    }
    result, rechecks = corrected(
        tables(**dict.fromkeys(rows, 2)), tables(**rows), lambda *key: replies[key]
    )
    assert result["review"] == "REQUEST_CHANGES"
    found = result["open_findings"]
    assert sorted(text.split(":", 1)[0] for text in found) == ["rates.py", "towns.py", "towns.py"]
    assert sum("Row keys repeat a prefix." in text for text in found) == 1
    assert stages(result)[1]["findings"] == 3
    assert "review_partial" not in codes(result) and result["status"] == "needs_attention"


def test_a_corrected_file_larger_than_a_batch_still_leaves_the_review_partial(corrected):
    rows = dict(rates=4000, routes=1000, towns=1000)
    result, rechecks = corrected(tables(**dict.fromkeys(rows, 2)), tables(**rows))
    assert sorted(rechecks) == [(0, 1), (0, 2)]
    assert "[diff truncated: the rest was not shown]" in correction(rechecks[0, 1])
    assert '+    ("towns-row-999", 999),\n' in correction(rechecks[0, 2])
    # both batches approve, and the run still does not: part of rates.py was never reviewed
    assert result["review"] == "APPROVE" and result["status"] == "needs_attention"
    assert "review_partial" in codes(result)
    recheck = stages(result)[1]
    assert recheck["correction_chars"] > capture.DIFF_LIMIT
    assert (recheck["correction_truncated"], recheck["correction_omitted"]) == (1, 0)


def test_a_change_first_reviewed_in_part_is_shown_again_with_the_correction_in_batches(corrected):
    # The correction rewrites two tables: the change still fits one packet, the correction (the
    # old rows out, the new ones in) does not. The second batch of it goes under a summary.
    rows = dict(rates=1000, routes=1000)
    result, rechecks = corrected(tables("old", **rows), tables("new", **rows), cut_first=True)
    assert sorted(rechecks) == [(0, 1), (0, 2)]
    whole, rest = rechecks[0, 1], rechecks[0, 2]
    assert "## Diff\n" in whole and whole.count('+    ("routes-new-999", 999),\n') == 1
    assert '-    ("rates-old-999", 999),\n' in correction(whole)
    assert "## Diff" not in rest and "## Whole change summary\n" in rest
    assert '-    ("routes-old-999", 999),\n' in correction(rest)
    # the first review was cut, the recheck was not: the run can end approved
    assert result["status"] == "approved"
    first, recheck = stages(result)
    assert first["diff_truncated"] > 0 and not recheck["recheck"]
    assert recheck["diff_chars"] < capture.DIFF_LIMIT < recheck["correction_chars"]


def test_each_batch_of_the_change_carries_a_batch_of_the_correction_in_turn(corrected):
    # Five tables need three batches; the correction fills three of them and needs two.
    grown = dict(rates=1000, routes=1000, towns=1000)
    kept = tables(yards=1000, zones=1000)
    on_zones = dict(kind="risk", where="zones.py:3", problem="A zone has no rate.", fix="Add one.")
    raised = says("REQUEST_CHANGES", ON_RATES, ON_TOWNS, on_zones)
    result, rechecks = corrected(
        tables(**dict.fromkeys(grown, 2)) | kept,
        tables(**grown),
        cut_first=True,
        first_review=lambda text: raised,
    )
    assert sorted(rechecks) == [(1, 1), (2, 2), (3, 1)]
    for (change, part), packet in rechecks.items():
        assert f"## Diff (batch {change}/3: " in packet and f"change; batch {part}/2: " in packet
    assert '+    ("towns-row-999", 999),\n' in correction(rechecks[2, 2])
    # a packet judges the findings about the files of both its batches: the last one shows
    # zones.py as changed and, with the first batch of the correction again, rates.py as corrected
    holders = {
        finding["where"]: sorted(key for key in rechecks if line(finding) in listed(rechecks[key]))
        for finding in (ON_RATES, ON_TOWNS, on_zones)
    }
    assert holders == {
        "rates.py:1": [(1, 1), (3, 1)],
        "towns.py:2": [(2, 2)],
        "zones.py:3": [(3, 1)],
    }
    assert "diff --git a/zones.py" in rechecks[3, 1] and "a/rates.py" in correction(rechecks[3, 1])
    assert "review_partial" in codes(result) and result["status"] == "approved"
    assert stages(result)[1]["batches"] == 3


GROWN = dict(rates=1000, routes=1000, towns=1000)  # two batches: rates and routes, then towns


def answering(replies):
    """A recheck stand-in that gives each batch its reply; a `Stop` is a call that fails."""

    def recheck(*key):
        if isinstance(replies[key], Stop):
            raise replies[key]
        return replies[key]

    return recheck


@pytest.mark.parametrize(
    "first_batch, status",
    [
        ("Looks fine to me.", "needs_attention"),
        (Stop("writer_failed", "reviewer exited 1: overloaded"), "needs_attention"),
        (says(), "approved"),
    ],
)
def test_a_recheck_batch_without_a_verdict_is_a_part_not_reviewed(corrected, first_batch, status):
    # The other batch raises a removal alone. No round is left, so it is listed, not sent, and a
    # run with nothing but listed removals ends approved: only when every batch was reviewed.
    replies = {(0, 1): first_batch, (0, 2): says("REQUEST_CHANGES", ONLY_TWO)}
    result, rechecks = corrected(
        tables(**dict.fromkeys(GROWN, 2)), tables(**GROWN), answering(replies)
    )
    assert sorted(rechecks) == [(0, 1), (0, 2)] and "cut_skipped" in codes(result)
    assert result["status"] == status and result["open_findings"] == []
    assert result["removal_candidates"] == ["towns.py:5: An unused town is listed. Fix: Cut."]
    if status == "approved":
        assert result["review"] == "REQUEST_CHANGES" and "reviewer_unparsed" not in codes(result)
    else:
        assert result["review"] is None
        # the note says why: the reply that could not be read, or the call that failed
        assert codes(result) & {"reviewer_unparsed", "reviewer_failed"}


@pytest.mark.parametrize("rounds", [1, 2])
def test_a_first_review_batch_without_a_verdict_is_a_part_not_reviewed(corrected, rounds):
    # The same on a change first reviewed in batches: one batch answers off-format, twice, and
    # another raises a removal. With a round left the writer makes the cut, which is not reviewed.
    def first_review(text):
        unread = "## Diff (batch 1/2: rates.py, routes.py)" in text
        return "Looks fine to me." if unread else says("REQUEST_CHANGES", ONLY_TWO)

    cut = tables(**GROWN)
    cut["towns.py"] = cut["towns.py"].replace('    ("towns-row-5", 5),\n', "")
    result, rechecks = corrected(tables(**GROWN), cut, first_review=first_review, rounds=rounds)
    assert not rechecks and result["rounds"] == rounds
    assert stages(result)[0]["batches"] == 2 and stages(result)[0]["verdict"] is None
    assert {"reviewer_retried", "reviewer_unparsed"} <= codes(result)
    assert result["open_findings"] == [] and result["tests"]["passed"]
    assert result["status"] == "needs_attention"


@pytest.mark.parametrize("code", ["writer_failed", "host_signed_out", "reviewer_failed"])
def test_a_recheck_batch_whose_call_fails_keeps_what_the_other_batches_found(corrected, code):
    failure = Stop(code, "reviewer exited 1: overloaded")
    replies = {(0, 1): failure, (0, 2): says("REQUEST_CHANGES", SHARED)}
    result, rechecks = corrected(
        tables(**dict.fromkeys(GROWN, 2)), tables(**GROWN), answering(replies)
    )
    # the call that failed did not keep the other batch from being asked, or from being heard
    assert sorted(rechecks) == [(0, 1), (0, 2)]
    assert result["open_findings"] == ["towns.py:2: Row keys repeat a prefix. Fix: Drop it."]
    assert result["review"] is None and result["status"] == "needs_attention"
    failed = [n["detail"] for n in result["notes"] if n["code"] == "reviewer_failed"]
    assert failed == ["reviewer exited 1: overloaded"]
    recheck = stages(result)[1]
    assert (recheck["verdict"], recheck["findings"], recheck["batches"]) == (None, 1, 2)


def test_a_reviewer_that_is_not_isolated_still_ends_the_whole_review(corrected):
    failure = Stop("reviewer_isolation_failed", "the reviewer had a tool")
    replies = {(0, 1): failure, (0, 2): says("REQUEST_CHANGES", SHARED)}
    result, _ = corrected(tables(**dict.fromkeys(GROWN, 2)), tables(**GROWN), answering(replies))
    assert result["review"] is None and result["status"] == "needs_attention"
    assert result["open_findings"] == [] and "reviewer_isolation_failed" in codes(result)
    assert "reviewer_failed" not in codes(result)
    recheck = stages(result)[1]
    assert (recheck["verdict"], recheck["findings"]) == (None, 0) and "batches" not in recheck


@pytest.mark.parametrize(
    "reply, note, detail",
    [
        (Stop("writer_failed", "reviewer exited 1: overloaded"), "reviewer_failed", "reviewer ex"),
        ("Looks fine to me.", "reviewer_unparsed", "Looks fine to me."),
    ],
)
def test_a_recheck_in_one_packet_that_gives_no_verdict_is_reported_as_it_was(
    corrected, reply, note, detail
):
    rows = dict(rates=5, towns=4)
    result, rechecks = corrected(
        tables(**dict.fromkeys(rows, 2)), tables(**rows), answering({(0, 0): reply})
    )
    assert sorted(rechecks) == [(0, 0)]
    assert result["review"] is None and result["status"] == "needs_attention"
    assert result["open_findings"] == []
    assert [n["detail"][:11] for n in result["notes"] if n["code"] == note] == [detail[:11]]
    recheck = stages(result)[1]
    assert (recheck["verdict"], recheck["findings"]) == (None, 0) and recheck["correction_chars"]
    # a call that failed records no reply to count; a reply without a verdict is one batch
    assert recheck.get("batches") == (None if note == "reviewer_failed" else 1)
    # one packet is the whole correction, not a part of it: the capture reviewed in round 1 stays
    # the one a continued attempt starts its re-review from
    assert result["reviewed"] and result["reviewed"] != result["commit"]


def test_a_recheck_in_one_packet_cut_short_and_without_a_verdict_stays_partial(corrected):
    # One table larger than a packet: the recheck is one packet, cut. Its reviewer gives no
    # verdict, and that does not make the review a whole one: no capture counts as reviewed.
    result, rechecks = corrected(
        tables(rates=2), tables(rates=4000), lambda *key: "Looks fine to me."
    )
    assert sorted(rechecks) == [(0, 0)]
    assert "[diff truncated: the rest was not shown]" in correction(rechecks[0, 0])
    assert {"review_partial", "reviewer_unparsed"} <= codes(result)
    assert result["status"] == "needs_attention" and result["reviewed"] is None


def test_a_recheck_in_one_packet_reads_as_it_did_before_batches(corrected, repo):  # noqa: F811
    # One packet holds the whole correction, so nothing is routed and nothing about batches is
    # said: the packet is this text to the byte.
    capture.git(repo["repo"], "config", "core.abbrev", "7")  # the length of the ids pinned below
    rows = dict(rates=5, towns=4)
    result, rechecks = corrected(
        tables(**dict.fromkeys(rows, 2)), tables(**rows), use_context=False
    )
    assert sorted(rechecks) == [(0, 0)] and result["status"] == "approved"
    finding = "- rates.py:1: The table is too short. Fix: Fill it."
    assert rechecks[0, 0] == "\n\n".join(
        [
            f"You are reviewing a change made for this request. {untrusted.RULE}",
            "## Request",
            "Add clamp(x): values above 10 become 10.",
            "The writer gave no CHANGE block.",
            "## Whole change summary\n<harness-data>\n"
            "rates.py       | 7 +++++++\n"
            " test_tables.py | 5 +++++\n"
            " towns.py       | 6 ++++++\n"
            " 3 files changed, 18 insertions(+)\n"
            "</harness-data>",
            "## Removal candidates (Harness, from the diff)\n"
            "Each is a question for you, not a finding.",
            "<harness-data>\n"
            "- rates.py:1 new_file — new file: could this live in an existing module? `ROWS = [`\n"
            "- towns.py:1 new_file — new file: could this live in an existing module? `ROWS = [`\n"
            "</harness-data>",
            "## Test command Harness runs on the captured commit",
            f"<harness-data>\n`{result['tests']['command']}`\n</harness-data>\n"
            "A test file the change adds or edits that this command plainly leaves out (it names "
            "only other test files or another directory, or excludes that file) is a "
            "`requirement` finding. Any other doubt about what the command runs is not a "
            'finding: list it under "unverified".',
            "## Findings from the previous round (check each is resolved; where the writer calls "
            "a surviving mutant unobservable, raise a finding if that is wrong)",
            f"<harness-data>\n{finding}\n</harness-data>",
            "## The correction (diff since the reviewed change)\n<harness-data>\n"
            "diff --git a/rates.py b/rates.py\n"
            "index 0530c38..1c638b3 100644\n"
            "--- a/rates.py\n"
            "+++ b/rates.py\n"
            "@@ -1,4 +1,7 @@\n"
            " ROWS = [\n"
            '     ("rates-row-0", 0),\n'
            '     ("rates-row-1", 1),\n'
            '+    ("rates-row-2", 2),\n'
            '+    ("rates-row-3", 3),\n'
            '+    ("rates-row-4", 4),\n'
            " ]\n"
            "diff --git a/towns.py b/towns.py\n"
            "index 6399834..a316e3b 100644\n"
            "--- a/towns.py\n"
            "+++ b/towns.py\n"
            "@@ -1,4 +1,6 @@\n"
            " ROWS = [\n"
            '     ("towns-row-0", 0),\n'
            '     ("towns-row-1", 1),\n'
            '+    ("towns-row-2", 2),\n'
            '+    ("towns-row-3", 3),\n'
            " ]\n"
            "\n</harness-data>\n"
            "CHANGE block lines the correction did not restate predate it: where they differ, "
            "this diff decides.",
            "## The writer's answers to those findings",
            f"<harness-data>\n{finding}\n  Answer: {ANSWER}\n</harness-data>",
            "A finding the writer answered stays a finding only when the answer is wrong or the "
            "code shown contradicts it; then say why. Otherwise do not raise it again.",
            review.RECHECK,
            review.FORMAT,
        ]
    )


LOCK = '{"lockfileVersion": 3, "packages": {%s}}\n'
ON_TOWNS = dict(kind="risk", where="towns.py:2", problem="Row keys repeat a prefix.", fix="Drop.")
ON_RATES = dict(kind="risk", where="rates.py:1", problem="The table is too short.", fix="Fill it.")
ON_LOCK = dict(
    kind="requirement",
    where="package-lock.json:1",
    problem="The lockfile gained a dependency nobody asked for.",
    fix="Revert it.",
)
ON_NO_FILE = dict(kind="cause", where="the import order", problem="Loads twice.", fix="Once.")
ON_UNTOUCHED = dict(
    kind="requirement", where="test_tables.py:4", problem="Never checks a negative.", fix="Add one."
)


def listed(packet):
    """The previous findings a recheck packet lists, as the lines of that section."""
    section = packet.split("## Findings from the previous round", 1)[1]
    return section.split("## The correction", 1)[0]


def line(finding):
    return f"- {finding['where']}: {finding['problem']} Fix: {finding['fix']}\n"


def test_each_batch_of_a_recheck_judges_the_findings_about_the_files_it_shows(corrected):
    # The correction grows three tables and the lockfile. A lockfile is counted, never shown, so
    # no batch shows the file of the finding about it; nor of the one about a file the correction
    # left alone, nor of the one that names no file. Those three go to every batch.
    first = tables(**dict.fromkeys(GROWN, 2)) | {"package-lock.json": LOCK % '"a": {}'}
    second = tables(**GROWN) | {"package-lock.json": LOCK % '"a": {}, "b": {}'}
    raised = says("REQUEST_CHANGES", ON_TOWNS, ON_RATES, ON_LOCK, ON_NO_FILE, ON_UNTOUCHED)

    def recheck(change, part):  # every batch finds the lockfile as it was
        return says("REQUEST_CHANGES", ON_LOCK)

    result, rechecks = corrected(first, second, recheck, first_review=lambda text: raised)
    assert sorted(rechecks) == [(0, 1), (0, 2)]
    one, two = rechecks[0, 1], rechecks[0, 2]
    for packet in (one, two):
        assert review.RECHECK_BATCH in packet
        assert "diff --git a/package-lock.json" not in packet
        for everywhere in (ON_LOCK, ON_NO_FILE, ON_UNTOUCHED):
            assert line(everywhere) in listed(packet)
    assert "diff --git a/rates.py" in one and "diff --git a/towns.py" in two
    assert line(ON_RATES) in listed(one) and line(ON_RATES) not in listed(two)
    assert line(ON_TOWNS) in listed(two) and line(ON_TOWNS) not in listed(one)
    # the writer answered the first finding, the one about towns.py: its answer goes with it
    assert f"{line(ON_TOWNS)}  Answer: {ANSWER}" in two and "Answer:" not in one
    # the finding no batch could see resolved stays open, once
    assert result["review"] == "REQUEST_CHANGES" and result["status"] == "needs_attention"
    assert result["open_findings"] == [line(ON_LOCK)[2:-1]]


def layout(seed):
    """A generated correction: which tables grow, and findings that name one of them, two of
    them, the lockfile, a file left alone or no file. Each finding is (its fields, the paths)."""
    rng = random.Random(seed)
    # rates.py is the module the run's test imports
    names = ["rates", *rng.sample(["depots", "fares", "lanes", "ports", "tolls", "zones"], 4)]
    rng.shuffle(names)
    grown = {name: rng.choice([700, 1000, 1300]) for name in names[: rng.choice([3, 4])]}
    kept = dict.fromkeys(names[len(grown) :], 30)
    problems = [
        "Skips the northern depots entirely.",
        "Row keys repeat a prefix nobody reads.",
        "A negative amount slips past validation.",
        "Totals drift when two clerks post together.",
        "Dates parse differently across locales.",
        "Retries hammer the ledger endpoint forever.",
    ]
    files = [f"{name}.py" for name in names]
    named = [
        [rng.choice(files[: len(grown)])],
        rng.sample(files[: len(grown)], 2),
        ["package-lock.json"],
        [files[-1]],
        [],
        [rng.choice(files)],
    ]
    rng.shuffle(named)
    findings = [
        dict(
            kind=rng.choice(["risk", "requirement", "cause"]),
            where=f"{paths[0]}:{rng.randint(1, 9)}" if paths else "the whole table set",
            problem=" ".join([problem, *(f"See {path} too." for path in paths[1:])]),
            fix="Mend it.",
        )
        for problem, paths in zip(problems, named, strict=True)
    ]
    return grown, kept, list(zip(findings, named, strict=True))


@pytest.mark.parametrize("seed, cut_first", [(1, False), (2, False), (3, True), (4, True)])
def test_no_previous_finding_is_left_without_a_batch_to_judge_it(corrected, seed, cut_first):
    grown, kept, findings = layout(seed)
    first = tables(**dict.fromkeys(grown, 2), **kept) | {"package-lock.json": LOCK % '"a": {}'}
    second = tables(**grown) | {"package-lock.json": LOCK % '"a": {}, "b": {}'}
    raised = says("REQUEST_CHANGES", *(finding for finding, _ in findings))
    result, rechecks = corrected(
        first, second, cut_first=cut_first, first_review=lambda text: raised
    )
    assert len(rechecks) > 1, "the correction needs more than one packet"
    for finding, paths in findings:
        holders = {key for key, packet in rechecks.items() if line(finding) in listed(packet)}
        # what a packet shows is read from its text: the diff of the change or of the correction
        showing = {
            key
            for key, packet in rechecks.items()
            if any(f"diff --git a/{path} b/{path}\n" in packet for path in paths)
        }
        assert holders, f"no batch judges {finding['where']}"
        assert holders == (showing or set(rechecks)), (finding["where"], paths)
    # the writer answered the first finding: the answer is in the packets that list it
    answered = line(findings[0][0])
    for packet in rechecks.values():
        assert (f"{answered}  Answer: {ANSWER}" in packet) == (answered in listed(packet))


def test_the_size_counts_the_files_that_no_batch_holds(repo):  # noqa: F811
    root = repo["repo"]
    base = capture.head(root)
    for name, text in tables(rates=100, routes=100, towns=100).items():
        (root / name).write_text(text)
    capture.git(root, "add", "-A")
    capture.git(root, "commit", "-qm", "tables")
    size = {}
    batches, complete = capture.review_diff_batches(
        root, base, capture.head(root), limit=4000, max_batches=2, size=size
    )
    assert [paths for paths, _ in batches] == [["rates.py"], ["routes.py"]] and not complete
    assert size == dict(chars=size["chars"], truncated=0, omitted=1) and size["chars"] > 8000


def test_the_summary_of_many_files_leaves_the_batches_to_the_code(repo, tmp_path, monkeypatch):  # noqa: F811
    # Sixty small modules under a long path: their summary alone is over half a batch. Listed in
    # full, four batches cannot hold all sixty; cut to a quarter of a batch, they can.
    root = repo["repo"]
    base = capture.head(root)
    folder = root / "packages" / "billing" / "internal" / "ledger"
    folder.mkdir(parents=True)
    for i in range(60):
        (folder / f"module_{i:03}.py").write_text(f"VALUE = {i}\n")
    capture.git(root, "add", "-A")
    capture.git(root, "commit", "-qm", "modules")
    commit = capture.head(root)
    limit, size = 6000, {}
    assert len(capture.stat_summary(root, base, commit)) > limit // 2
    batches, complete = capture.review_diff_batches(root, base, commit, limit=limit, size=size)
    assert complete and size == dict(chars=size["chars"], truncated=0, omitted=0)
    assert sum(len(paths) for paths, _ in batches) == 60 and size["chars"] > 2 * limit
    for _, text in batches:
        summary = text.split("diff --git", 1)[0]
        assert len(text) <= limit and len(summary) <= limit // 4 + 100
        # the files that fit are listed, the rest are counted, the totals stay
        assert summary.startswith(
            "Whole change summary:\npackages/billing/internal/ledger/module_000.py"
        )
        listed = summary.count("module_")
        assert 0 < listed < 60 and f"[{60 - listed} more changed files are not listed]" in summary
        assert summary.rstrip().endswith("60 files changed, 60 insertions(+)")
    # a summary that fits is given whole
    whole = capture.stat_summary(root, base, commit)
    assert capture.stat_summary(root, base, commit, 60_000) == whole
    # and it is the same from a narrow terminal: git would shorten the paths to fit COLUMNS
    monkeypatch.setenv("COLUMNS", "40")
    assert capture.stat_summary(root, base, commit) == whole
    # nor does it follow the widths a developer set for their own `git diff --stat`
    narrow = tmp_path / "gitconfig"
    narrow.write_text("[diff]\n\tstatNameWidth = 20\n\tstatGraphWidth = 10\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(narrow))
    assert capture.stat_summary(root, base, commit) == whole
    assert whole.startswith("packages/billing/internal/ledger/module_000.py | 1 +\n")
