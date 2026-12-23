"""#419: a correction larger than one review packet is rechecked in batches, as a first review
is, and the review stage records how much of each diff the reviewer was given. The writer is the
stand-in CLI from `test_core_executor.py`."""

import json
import re

import pytest
from test_core_executor import execute, repo  # noqa: F401 - the stand-in CLI fixture

from harness.core import capture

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

    def run_it(first, second, recheck=lambda change, correction: says(), cut_first=False):
        test = "import rates\n\n\ndef test_rows():\n    assert rates.ROWS\n"
        for turn, files in ((1, first | {"test_tables.py": test}), (2, second)):
            for name, text in files.items():
                path = tmp_path / "rounds" / str(turn) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text)
        monkeypatch.setenv("FAKE_SCENARIO", "rounds")
        monkeypatch.setenv("FAKE_ROUNDS", str(tmp_path / "rounds"))
        monkeypatch.setenv("FAKE_ANSWER", ANSWER)
        run = execute(repo)[2]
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
                    return says("REQUEST_CHANGES", FIRST)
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
    # each batch is a recheck of its own: the previous finding, the writer's answer, the two
    # questions, and how to read a finding about a file that another batch shows
    for (_, batch), packet in rechecks.items():
        assert f"change; batch {batch}/2: " in packet
        # once under the previous findings and once above the writer's answer to it
        assert packet.count("- rates.py:1: The table is too short. Fix: Fill it.") == 2
        assert f"Answer: {ANSWER}" in packet
        assert "Raise nothing else" in packet and "\n1. Cause" not in packet
        assert "is judged by the batch that shows it: leave it out here" in packet
        # a finding about a file the correction left alone is in no batch: no batch may drop it
        assert "a file the correction did not\nchange is in no batch: judge it here." in packet
        assert "## Whole change summary\n" in packet and "## Diff" not in packet
        assert correction(packet).count("Whole correction summary:\nrates.py") == 1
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
    result, rechecks = corrected(
        tables(**dict.fromkeys(grown, 2)) | kept, tables(**grown), cut_first=True
    )
    assert sorted(rechecks) == [(1, 1), (2, 2), (3, 1)]
    for (change, part), packet in rechecks.items():
        assert f"## Diff (batch {change}/3: " in packet and f"change; batch {part}/2: " in packet
    assert '+    ("towns-row-999", 999),\n' in correction(rechecks[2, 2])
    assert "review_partial" in codes(result) and result["status"] == "approved"
    assert stages(result)[1]["batches"] == 3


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


def test_the_summary_of_many_files_leaves_the_batches_to_the_code(repo):  # noqa: F811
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
    assert capture.stat_summary(root, base, commit, 60_000) == capture.stat_summary(
        root, base, commit
    )
