"""#426: a diff line too long to read (one line of a bundle or of minified output) is shown to the
reviewer by what changed in it, and that alone does not make the review partial. The writer and
the reviewer are the stand-in CLI from `test_core_executor.py`."""

import base64
import random
import re

from test_core_executor import calls, execute, repo  # noqa: F401 - the stand-in CLI fixture
from test_core_review_recheck import codes, corrected, correction, stages, tables  # noqa: F401

from harness.core import capture

MARKER = re.compile(r"\[line shortened: (\d+) (?:un)?changed characters not shown\]")
TEMPLATE = """<!doctype html>
<html class="{{kind}}">
<body>
<img src="data:image/png;base64,{{asset}}">
<footer>Totl due</footer>
</body>
</html>
"""


def left_out(count, what):
    return f"[line shortened: {count} {what} characters not shown]"


def real_length(shown):
    """The length of the line a shortened line stands for: what it shows and what it counts."""
    return len(MARKER.sub("", shown)) + sum(int(count) for count in MARKER.findall(shown))


def numbered(count, end):
    """`count` characters in which no place repeats: each eight are a number and `end`."""
    return "".join(f"{i:07d}{end}" for i in range(count // 8))


def commit(root, files, remove=()):
    """Write `files`, delete `remove`, commit all: (the commit before, the new one)."""
    base = capture.head(root)
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    for name in remove:
        (root / name).unlink()
    capture.git(root, "add", "-A")
    capture.git(root, "commit", "-qm", "change")
    return base, capture.head(root)


def raw(root, base, head, *paths):
    return "".join(
        capture.git(
            root, "diff", "--no-color", "--no-ext-diff", "--no-renames", base, head, "--", p
        )
        for p in paths
    )


def bundle(template, asset, kind):
    """What a build script makes of the template: one line, the asset inlined, no last newline."""
    page = "".join(line.strip() for line in template.splitlines())
    return page.replace("{{kind}}", kind).replace("{{asset}}", asset)


def test_a_template_fix_with_its_rebuilt_bundles_is_reviewed_whole_and_approved(
    repo,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    root = repo["repo"]
    asset = base64.b64encode(random.Random(426).randbytes(800_000)).decode()
    built = {"pages/full.html": "full", "pages/print.html": "print"}

    def tree(template):
        pages = {path: bundle(template, asset, kind) for path, kind in built.items()}
        return {"template.html": template} | pages

    before, after = tree(TEMPLATE), tree(TEMPLATE.replace("Totl", "Total"))
    assert all(len(before[path]) > 1_000_000 and "\n" not in before[path] for path in built)
    commit(root, before)
    check = "def test_footer():\n    assert 'Total due' in open('template.html').read()\n"
    for name, text in (after | {"test_page.py": check}).items():
        path = tmp_path / "rounds" / "1" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    monkeypatch.setenv("FAKE_SCENARIO", "rounds")
    monkeypatch.setenv("FAKE_ROUNDS", str(tmp_path / "rounds"))
    result = execute(repo)[2].execute()

    # one reviewer got the whole change in one packet: the template's diff as it is, and of each
    # bundle's line the `a` the fix adds with the text around it
    (packet,) = [c["prompt"] for c in calls(repo) if c["role"] == "reviewer"]
    assert len(packet) < 60_000 and "[diff truncated" not in packet
    assert "\n-<footer>Totl due</footer>\n+<footer>Total due</footer>\n" in packet
    for path in built:
        old, new = before[path], after[path]
        shared = len("l due</footer></body></html>")
        assert (
            f"\n-{left_out(len(old) - 200 - shared, 'unchanged')}{old[-200 - shared :]}\n" in packet
        )
        assert (
            f"\n+{left_out(len(new) - 201 - shared, 'unchanged')}{new[-201 - shared :]}\n" in packet
        )
    # so its approval stands: the shortened lines are a note, and the review is not partial
    assert result["review"] == "APPROVE" and result["status"] == "approved"
    assert "review_partial" not in codes(result)
    (note,) = [n for n in result["notes"] if n["code"] == "review_long_lines"]
    assert note["kind"] == "advisory"
    assert note["detail"] == (
        "the diff: 4 line(s) over 2000 characters shortened, nothing of the change hidden "
        "(only unchanged text was left out), in pages/full.html (2), pages/print.html (2)"
    )
    (stage,) = stages(result)
    assert stage["diff_long_lines"] == {"pages/full.html": 2, "pages/print.html": 2}
    assert (stage["diff_long_hidden"], stage["diff_truncated"], stage["diff_omitted"]) == (0, 0, 0)
    # the same diff from both builders of it
    ((paths, text),), complete = capture.review_diff_batches(root, result["base"], result["commit"])
    assert complete and set(paths) == {*after, "test_page.py"} and len(text) == stage["diff_chars"]
    assert capture.review_diff(root, result["base"], result["commit"]) == (text, True)


def test_a_long_line_is_shown_as_what_changed_in_it_between_counts_that_add_up(repo):  # noqa: F811
    root = repo["repo"]
    start, end = numbered(5000, ","), numbered(7000, ";")
    old, new = f"{start}OLD{end}", f"{start}NEWER{end}"
    commit(root, {"app.html": f"<a>\n<b>\n{old}\n<z>\n"})
    # the long line is the second removed line of its run, shown against the second added one
    base, head = commit(root, {"app.html": f"<c>\n<d>\n{new}\n<z>\n"})
    size = {}
    ((paths, text),), complete = capture.review_diff_batches(root, base, head, size=size)
    lead, tail = left_out(4800, "unchanged"), left_out(6800, "unchanged")
    was = f"{lead}{start[-200:]}OLD{end[:200]}{tail}"
    now = f"{lead}{start[-200:]}NEWER{end[:200]}{tail}"
    # the hunk reads as a hunk: its header, each line under its sign, the ordinary lines whole
    assert text.endswith(f"\n@@ -1,4 +1,4 @@\n-<a>\n-<b>\n-{was}\n+<c>\n+<d>\n+{now}\n <z>\n")
    assert text.startswith("diff --git a/app.html b/app.html\nindex ")
    assert (real_length(was), real_length(now)) == (len(old), len(new)) == (12003, 12005)
    assert complete and paths == ["app.html"]
    assert size == dict(
        chars=len(text), truncated=0, omitted=0, long_lines={"app.html": 2}, long_hidden=0
    )


def test_a_long_line_with_no_other_side_and_a_long_context_line_keep_their_start(repo):  # noqa: F811
    root = repo["repo"]
    kept, added, gone = numbered(3000, "k"), numbered(5000, "a"), numbered(9000, "g")
    commit(root, {"log.txt": f"{kept}\ntail one\n", "old.txt": f"keep\n{gone}\n"})
    base, head = commit(root, {"log.txt": f"{kept}\ntail two\n{added}\n", "old.txt": "keep\n"})
    size = {}
    ((_, text),), complete = capture.review_diff_batches(root, base, head, size=size)
    context = f" {kept[:400]}{left_out(2600, 'unchanged')}"
    lone = f"+{added[:400]}{left_out(4600, 'changed')}"
    assert f"\n@@ -1,2 +1,3 @@\n{context}\n-tail one\n+tail two\n{lone}\n" in text
    assert text.endswith(f"\n@@ -1,2 +1 @@\n keep\n-{gone[:400]}{left_out(8600, 'changed')}\n")
    assert [real_length(line) for line in (context, lone)] == [3001, 5001]
    # the note's count is of the change: the rest of the context line is not part of it
    assert complete and size["long_lines"] == {"log.txt": 2, "old.txt": 1}
    assert size["long_hidden"] == 4600 + 8600


def test_a_changed_part_over_the_bound_is_its_start_and_its_end_with_a_count(repo):  # noqa: F811
    root = repo["repo"]
    start, end = numbered(1000, ","), numbered(1000, ";")
    was = "".join(f"<{i:06d}>" for i in range(750))
    now = "".join(f"({i:06d})" for i in range(1125))
    commit(root, {"data.json": f"{start}{was}{end}\n"})
    base, head = commit(root, {"data.json": f"{start}{now}{end}\n"})
    size = {}
    ((_, text),), complete = capture.review_diff_batches(root, base, head, size=size)
    lead, tail = left_out(800, "unchanged"), left_out(800, "unchanged")
    around = f"{lead}{start[-200:]}%s{end[:200]}{tail}"
    old = around % f"{was[:2000]}{left_out(6000 - 2400, 'changed')}{was[-400:]}"
    new = around % f"{now[:2000]}{left_out(9000 - 2400, 'changed')}{now[-400:]}"
    assert text.endswith(f"\n@@ -1 +1 @@\n-{old}\n+{new}\n")
    assert (real_length(old), real_length(new)) == (8000, 11000)
    assert complete and size["long_lines"] == {"data.json": 2}
    assert size["long_hidden"] == (6000 - 2400) + (9000 - 2400)
    # a changed part at the bound is shown whole
    fits = "".join(f"[{i:06d}]" for i in range(500))
    base, head = commit(root, {"data.json": f"{start}{fits}{end}\n"})
    ((_, text),), _ = capture.review_diff_batches(root, base, head, size=size)
    assert f"\n+{lead}{start[-200:]}{fits}{end[:200]}{tail}\n" in text
    assert size["long_hidden"] == 9000 - 2400  # of the line it replaces


def test_ordinary_lines_and_files_reach_the_reviewer_byte_for_byte(repo):  # noqa: F811
    root = repo["repo"]
    wide = dict(old="k" * 1500 + "X" + "m" * 1499, new="k" * 1500 + "Y" + "m" * 1499)
    edge = dict(old="a" * capture.LONG_LINE, new="b" * capture.LONG_LINE)
    commit(
        root,
        {
            "notes.txt": "one\ntwo\n\nthree\n",
            "wide.txt": f"first\n{edge['old']}\n{wide['old']}\nlast\n",
        },
    )
    base, head = commit(
        root,
        {
            "notes.txt": "one\n2\n\nthree\n",
            "wide.txt": f"1st\n{edge['new']}\n{wide['new']}\nlast\n",
        },
    )
    plain = raw(root, base, head, "notes.txt", "wide.txt")
    middle = "k" * 200 + "%s" + "m" * 200
    lead, tail = left_out(1300, "unchanged"), left_out(1299, "unchanged")
    expected = plain.replace(f"-{wide['old']}\n", f"-{lead}{middle % 'X'}{tail}\n")
    expected = expected.replace(f"+{wide['new']}\n", f"+{lead}{middle % 'Y'}{tail}\n")
    # only the two long lines differ from git's own diff: the other file, the headers, the short
    # lines of the same hunk and a line of exactly the bound are untouched
    size = {}
    assert capture.review_diff_batches(root, base, head, size=size) == (
        [(["notes.txt", "wide.txt"], expected)],
        True,
    )
    assert f"\n-first\n-{edge['old']}\n" in expected and expected != plain
    assert size["long_lines"] == {"wide.txt": 2}
    assert capture.review_diff(root, base, head) == (expected, True)
    # a change without a long line is git's diff, and its size says nothing of long lines
    base, head = commit(root, {"notes.txt": "one\n2\n\n3\n", "edge.txt": f"{edge['old']}\n"})
    size = {}
    plain = raw(root, base, head, "edge.txt", "notes.txt")
    assert capture.review_diff_batches(root, base, head, size=size) == (
        [(["edge.txt", "notes.txt"], plain)],
        True,
    )
    assert size == dict(chars=len(plain), truncated=0, omitted=0)


def test_a_change_still_too_large_after_shortening_is_still_partial(repo):  # noqa: F811
    root = repo["repo"]
    rows = [numbered(2400, chr(ord("a") + i % 26)) for i in range(200)]
    base, head = commit(root, {"table.txt": "".join(f"{row}\n" for row in rows)})
    size = {}
    ((paths, text),), complete = capture.review_diff_batches(root, base, head, size=size)
    # each of the 200 lines keeps 400 characters and a count, which is more than a batch holds
    assert not complete and paths == ["table.txt"]
    assert size["long_lines"] == {"table.txt": 200} and size["long_hidden"] == 200 * 2000
    assert (size["truncated"], size["omitted"]) == (1, 0)
    assert capture.DIFF_LIMIT < size["chars"] < 2 * capture.DIFF_LIMIT
    assert f"\n+{rows[0][:400]}{left_out(2000, 'changed')}\n" in text
    assert text.endswith("\n[diff truncated: the rest was not shown]\n")
    assert capture.review_diff(root, base, head)[1] is False


def test_a_file_of_ordinary_lines_over_the_limit_is_cut_beside_a_shortened_line(repo):  # noqa: F811
    root = repo["repo"]
    row = numbered(2400, "a")
    commit(root, {"one.txt": f"{row}\n"})
    base, head = commit(root, tables(rates=4000) | {"one.txt": f"{row[:-1]}!\n"})
    size = {}
    batches, complete = capture.review_diff_batches(root, base, head, size=size)
    assert [paths for paths, _ in batches] == [["rates.py"], ["one.txt"]] and not complete
    assert size["truncated"] == 1 and size["long_lines"] == {"one.txt": 2}
    assert batches[0][1].endswith("\n[diff truncated: the rest was not shown]\n")
    lead = left_out(2199, "unchanged")
    assert f"\n-{lead}{row[2199:]}\n+{lead}{row[2199:-1]}!\n" in batches[1][1]


def test_a_moved_file_with_a_long_line_is_still_shown_as_a_move_with_its_edit(repo):  # noqa: F811
    root = repo["repo"]
    start, end = numbered(40_000, ","), numbered(40_000, ";")
    commit(root, {"old/page.html": f"<head>\n{start}one{end}\n<foot>\n"})
    (root / "new").mkdir()
    capture.git(root, "mv", "old/page.html", "new/page.html")
    base, head = commit(root, {"new/page.html": f"<head>\n{start}two{end}\n<foot>\n"})
    size = {}
    ((paths, text),), complete = capture.review_diff_batches(root, base, head, size=size)
    assert complete and paths == ["new/page.html"] and size["long_lines"] == {"new/page.html": 2}
    assert "\nrename from old/page.html\nrename to new/page.html\n" in text
    around = f"{left_out(39_800, 'unchanged')}{start[-200:]}%s{end[:200]}"
    assert f"\n <head>\n-{around % 'one'}{left_out(39_800, 'unchanged')}\n" in text
    assert f"\n+{around % 'two'}{left_out(39_800, 'unchanged')}\n <foot>\n" in text


def test_the_recheck_of_a_correction_shows_its_long_lines_the_same_way(corrected):  # noqa: F811
    start, end = numbered(50_000, ","), numbered(50_000, ";")
    first, second = f"{start}<b>old</b>{end}", f"{start}<b>new and longer</b>{end}"
    result, rechecks = corrected(
        tables(rates=2) | {"page.html": f"{first}\n"}, {"page.html": f"{second}\n"}
    )
    # the change was reviewed whole, so the recheck is of the correction alone, in one packet
    assert result["rounds"] == 2 and sorted(rechecks) == [(0, 0)]
    shown = correction(rechecks[0, 0])
    lead, tail = left_out(49_803, "unchanged"), left_out(49_804, "unchanged")
    around = f"{lead}{start[-197:]}<b>%s</b>{end[:196]}{tail}"
    assert f"\n@@ -1 +1 @@\n-{around % 'old'}\n+{around % 'new and longer'}\n" in shown
    assert "[diff truncated" not in shown and "## Diff" not in rechecks[0, 0]
    assert result["status"] == "approved" and "review_partial" not in codes(result)
    details = [n["detail"] for n in result["notes"] if n["code"] == "review_long_lines"]
    assert details == [
        "the diff: 1 line(s) over 2000 characters shortened, 99610 changed character(s) not "
        "shown, in page.html (1)",
        "the correction: 2 line(s) over 2000 characters shortened, nothing of the change hidden "
        "(only unchanged text was left out), in page.html (2)",
    ]
    review, recheck = stages(result)
    assert (review["diff_long_lines"], review["diff_long_hidden"]) == ({"page.html": 1}, 99_610)
    assert recheck["recheck"] and recheck["correction_truncated"] == 0
    assert recheck["correction_long_lines"] == {"page.html": 2}
    assert recheck["correction_long_hidden"] == 0 and "diff_long_lines" not in recheck
