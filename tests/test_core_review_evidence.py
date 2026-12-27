"""#377: a reviewer that lists code it could not see is shown that code once, from the capture,
and its answer is the review. The writer and reviewer are the stand-in CLI from
`test_core_executor.py`."""

import json
import re
import subprocess
import sys
import textwrap

import pytest
from test_core_executor import calls, execute, repo  # noqa: F401 - the stand-in CLI fixture

from harness.core import context, review
from harness.core.store import Store

RATES = "def base_rate(kind):\n    return {'small': 0, 'large': 5}[kind]\n"
UNSEEN = "could not see rates.py:base_rate"
FINDING = dict(kind="risk", where="calc.py:1", problem="The fee ignores base_rate.", fix="Use it.")


def says(verdict="APPROVE", *findings, unverified=(), **more):
    return json.dumps(
        dict(verdict=verdict, findings=list(findings), unverified=list(unverified), **more)
    )


def commit(root, files):
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "more"], cwd=root, check=True)


@pytest.fixture
def scripted(repo, monkeypatch):  # noqa: F811
    """A repository with code outside the change, and the reviewer's replies in order."""
    commit(repo["repo"], {"rates.py": RATES})
    monkeypatch.setenv("FAKE_SCENARIO", "strong")

    def script(*replies):
        monkeypatch.setenv("FAKE_REPLIES", json.dumps(replies))
        return repo

    return script


def reviews(r):
    return [c for c in calls(r) if c["role"] == "reviewer"]


def details(result, code):
    return [n["detail"] for n in result["notes"] if n["code"] == code]


def stages(result):
    return [s for s in result["stages"] if s["stage"] == "review"]


def test_the_reviewer_is_shown_the_code_and_its_answer_is_the_review(scripted):
    r = scripted(says(unverified=[UNSEEN]), says("REQUEST_CHANGES", FINDING), says())
    result = execute(r)[2].execute()
    first, shown, again = reviews(r)
    assert "return {'small': 0, 'large': 5}[kind]" not in first["prompt"]
    assert "rates.py:1-2\n```\n1 def base_rate(kind):\n2     return {'small'" in shown["prompt"]
    # the same tool-less session answers, and it is not sent its packet again
    session = first["args"][first["args"].index("--session-id") + 1]
    assert shown["args"][shown["args"].index("--resume") + 1] == session
    assert shown["args"][shown["args"].index("--tools") + 1] == ""
    assert "## Diff" not in shown["prompt"]
    # the finding reaches the writer, whose correction gets a fresh review
    writers = [c for c in calls(r) if c["role"] == "writer"]
    assert len(writers) == 2 and "The fee ignores base_rate." in writers[1]["prompt"]
    assert "--resume" not in again["args"]
    assert [s["verdict"] for s in stages(result)] == ["REQUEST_CHANGES", "APPROVE"]


def test_settled_items_leave_the_run_approved_in_one_round_without_the_note(scripted):
    r = scripted(says(unverified=[UNSEEN]), says())
    result = execute(r)[2].execute()
    assert result["status"] == "approved" and result["rounds"] == 1
    assert [c["role"] for c in calls(r)] == ["writer", "reviewer", "reviewer"]
    assert not details(result, "review_unverified")
    assert details(result, "review_evidence_served") == ["1 of 1 unverified item(s) served"]
    [stage] = stages(result)
    assert stage["evidence_served"] == 1 and stage["unverified"] == 0
    # both turns are the one reviewer session's usage
    session = result["usage"]["sessions"]["reviewer1"]
    assert session["turns"] == 2 and session["tokens"] == 2 * 1110
    assert session["breakdown"]["output"] == 20
    assert result["usage"]["tokens"] == 3 * 1110


def test_a_second_request_is_not_served_and_stays_in_the_note(scripted):
    commit_more = {"limits.py": "def top_limit():\n    return 99\n"}
    r = scripted(says(unverified=[UNSEEN]), says(unverified=["could not see limits.py:top_limit"]))
    commit(r["repo"], commit_more)
    result = execute(r)[2].execute()
    assert len(reviews(r)) == 2 and result["status"] == "approved"
    assert "return 99" not in reviews(r)[1]["prompt"]
    assert details(result, "review_unverified") == ["could not see limits.py:top_limit"]


def test_nothing_that_names_captured_code_means_one_review_call(scripted):
    items = ["whether the payment service retries", "could not see absent.py:gone"]
    r = scripted(says(unverified=items))
    result = execute(r)[2].execute()
    assert len(reviews(r)) == 1 and result["status"] == "approved"
    assert details(result, "review_unverified") == ["; ".join(items)]
    assert not details(result, "review_evidence_served")


def test_without_the_context_graph_nothing_is_served(scripted):
    r = scripted(says(unverified=[UNSEEN]))
    result = execute(r, use_context=False)[2].execute()
    assert len(reviews(r)) == 1 and details(result, "review_unverified") == [UNSEEN]


@pytest.mark.parametrize("answer", ["Looks fine to me.", "fail"])
def test_a_follow_up_without_a_verdict_leaves_the_first_review(scripted, answer):
    r = scripted(says("REQUEST_CHANGES", FINDING, unverified=[UNSEEN]), answer)
    result = execute(r, rounds=1)[2].execute()
    assert len(reviews(r)) == 2, "a failed follow-up is not retried"
    assert result["review"] == "REQUEST_CHANGES"
    assert "The fee ignores base_rate." in result["open_findings"][0]
    assert details(result, "review_unverified") == [UNSEEN]
    [failed] = details(result, "review_evidence_failed")
    assert ("no verdict" if answer != "fail" else "overloaded") in failed
    assert not details(result, "review_evidence_served")


def test_a_follow_up_that_uses_a_tool_fails_the_isolation_check(scripted):
    r = scripted(says(unverified=[UNSEEN]), "tool-used")
    result = execute(r)[2].execute()
    assert result["review"] is None and result["status"] == "needs_attention"
    assert result["tests"]["passed"]
    assert details(result, "reviewer_isolation_failed")
    assert not details(result, "review_evidence_failed")


def test_the_code_is_served_as_captured_not_as_the_checkout_has_it_now(scripted, monkeypatch):
    r = scripted(says(unverified=[UNSEEN]), says())
    run = execute(r)[2]
    send = run._send_review

    def edited_meanwhile(session, text):
        reply = send(session, text)
        (r["repo"] / "rates.py").write_text("def base_rate(kind):\n    return 'edited later'\n")
        return reply

    monkeypatch.setattr(run, "_send_review", edited_meanwhile)
    run.execute()
    shown = reviews(r)[1]["prompt"]
    assert "'large': 5" in shown and "edited later" not in shown


def test_secret_vendored_and_untracked_paths_are_refused_and_reported(scripted):
    asked = ["config/secrets.py:1", "vendor/lib.py:1", "local.py:1"]
    r = scripted(says(unverified=[UNSEEN, *(f"could not see {a}" for a in asked)]), says())
    commit(
        r["repo"],
        {
            ".gitignore": "local.py\n",
            "config/secrets.py": "KEY = 'hidden-key'\n",
            "vendor/lib.py": "V = 'vendored-code'\n",
        },
    )
    (r["repo"] / "local.py").write_text("L = 'untracked-code'\n")
    result = execute(r)[2].execute()
    shown = reviews(r)[1]["prompt"]
    assert "'large': 5" in shown
    assert not re.search("hidden-key|vendored-code|untracked-code", shown)
    reasons = [
        "config/secrets.py: secret-like path",
        "vendor/lib.py: vendored folder",
        "could not see local.py:1: names no tracked code in the capture",
    ]
    assert stages(result)[0]["evidence_refused"] == reasons
    assert all(f"- {reason}" in shown for reason in reasons), "the reviewer is told what is missing"
    [note] = details(result, "review_evidence_served")
    assert note.startswith("1 of 4") and "config/secrets.py (secret-like path)" in note


def test_only_refused_paths_cost_no_second_call_but_are_reported(scripted):
    r = scripted(says(unverified=["could not see deploy/server.key.py or .ssh/config.py:1"]))
    commit(r["repo"], {".ssh/config.py": "K = 1\n"})
    result = execute(r)[2].execute()
    assert len(reviews(r)) == 1
    assert ".ssh/config.py: secret-like path" in stages(result)[0]["evidence_refused"]


def test_each_batch_that_needs_it_gets_its_own_code(scripted, monkeypatch):
    from harness.core import capture

    r = scripted()
    monkeypatch.setattr(
        capture,
        "review_diff_batches",
        lambda *a, **k: ([(["calc.py"], "part one"), (["test_calc.py"], "part two")], True),
    )
    run = execute(r)[2]
    make, asked = run.make_reviewer, {}

    def reviewer(n):  # parallel batches: answer by what is asked, not by order
        session = make(n)

        def send(text):
            asked.setdefault(session.role, []).append(text)
            return says(unverified=[UNSEEN] if "part two" in text else [])

        session.send = send
        return session

    run.make_reviewer = reviewer
    result = run.execute()
    assert sorted(len(texts) for texts in asked.values()) == [1, 2]
    assert result["review"] == "APPROVE" and not details(result, "review_unverified")
    assert len(details(result, "review_evidence_served")) == 1


def test_a_reviewer_that_cannot_resume_gets_its_packet_and_reply_again(scripted, tmp_path):
    # the Codex reviewer is ephemeral: a resumed turn would find no session
    log, fake = tmp_path / "codex.json", tmp_path / "codex"
    fake.write_text(
        textwrap.dedent(f"""\
        #!{sys.executable}
        import json, sys
        from pathlib import Path
        log = Path({str(log)!r})
        seen = json.loads(log.read_text()) if log.exists() else []
        seen.append(dict(args=sys.argv[1:], prompt=sys.stdin.read()))
        log.write_text(json.dumps(seen))
        reply = [{says(unverified=[UNSEEN])!r}, {says()!r}][len(seen) - 1]
        print(json.dumps(dict(type="thread.started", thread_id=f"t{{len(seen)}}")))
        print(json.dumps(dict(type="item.completed", item=dict(type="agent_message", text=reply))))
        print(json.dumps(dict(type="turn.completed", usage=dict(input_tokens=7, output_tokens=1))))
        """)
    )
    fake.chmod(0o755)
    r = scripted()
    result = execute(r, reviewer_host="codex", reviewer_executable=str(fake))[2].execute()
    first, shown = json.loads(log.read_text())
    assert "resume" not in shown["args"]
    assert shown["prompt"].startswith(first["prompt"])
    assert UNSEEN in shown["prompt"] and "'large': 5" in shown["prompt"]
    assert result["status"] == "approved"
    assert result["usage"]["sessions"]["reviewer1"]["tokens"] == 16


def graph(r, files):
    commit(r["repo"], files)
    return context.Graph(Store(r["repo"]), r["repo"], "HEAD")


def test_what_is_served_stays_within_the_budget(repo):  # noqa: F811
    body = "".join(f"    x{i} = {i}\n" for i in range(200))
    g = graph(repo, {f"m{i}.py": f"def long_{i}():\n{body}" for i in range(9)})
    items = [f"could not see m{i}.py:long_{i}" for i in range(9)]
    text, served, refused = context.evidence(g, "HEAD", items, budget=2_000)
    assert 0 < len(text) <= 2_000 and 0 < len(served) < 9
    assert "- m0.py:1-56\n" in text, "a long function is cut, its start is shown"
    assert refused == dict.fromkeys(items[len(served) :], "over the size budget")
    # the default budget holds too, and so does the number of items
    text, served, refused = context.evidence(g, "HEAD", items * 3)
    assert len(text) <= context.EVIDENCE_BUDGET and "over the item limit" in refused.values()


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        ("`Store.finish_task` was not shown", "pkg/store.py:1-3"),
        ("could not see finish_task()", "pkg/store.py:2-3"),
        ("could not see store.py", "pkg/store.py:1-3"),  # named without its folder
        ("could not see pkg/store.py:3", "pkg/store.py:2-3"),
        ("could not see page.html:1", "page.html:1-1"),  # tracked, not in the graph
        ("could not see `run` in one.py", "one.py:3-4"),  # ambiguous alone, not in its file
        ("could not see run()", None),  # two definitions
        ("could not see `two.run()`", "two.py:1-2"),  # of two, the member of what is named
        # the words between two quoted spans are prose, though `settle` is a function
        ("whether `Store` orders settle as `finish_task` says", "pkg/store.py:1-3"),
        ("whether orders settle after a crash", None),  # prose, though `settle` is a function
    ],
)
def test_which_code_an_item_names(repo, item, expected):  # noqa: F811
    g = graph(
        repo,
        {
            "pkg/store.py": "class Store:\n    def finish_task(self):\n        return 1\n",
            "one.py": "A = 1\n\ndef run():\n    return 1\n",
            "two.py": "def run():\n    return 2\n",
            "three.py": "def settle():\n    return 3\n",
            "page.html": "<p>\n",
        },
    )
    text, served, refused = context.evidence(g, "HEAD", [item])
    if expected:
        assert re.findall(r"^- (\S+)$", text, re.M) == [expected] and served == [item]
    else:
        assert not text and not served and list(refused) == [item]


def test_the_first_ownership_answer_stands_when_the_follow_up_leaves_it_out():
    first = says(unverified=[UNSEEN], ownership="coordination")
    assert review.ownership(review.final(first, says())) == "coordination"
    assert review.ownership(review.final(first, says(ownership="owner"))) == "owner"
    assert review.parse(review.final(first, says("REQUEST_CHANGES", FINDING))) == review.parse(
        says("REQUEST_CHANGES", FINDING)
    )


LIMITS = "def top_limit():\n    return 99\n"
OPEN = "could not see limits.py:top_limit"  # still unsettled after the follow-up


def writers(r):
    return [c for c in calls(r) if c["role"] == "writer"]


def test_an_unverified_concern_that_names_code_goes_to_the_writers_correction(scripted):
    """#408: the reviewer's concrete doubt that the follow-up could not settle reaches the writer,
    which can run the code; the verdict and the rounds are the review's own."""
    r = scripted(
        says(unverified=[UNSEEN]),
        says("REQUEST_CHANGES", FINDING, unverified=[OPEN]),
        says(),
    )
    commit(r["repo"], {"limits.py": LIMITS})
    result = execute(r)[2].execute()
    first, correction = writers(r)
    assert "could not confirm the concerns below" not in first["prompt"]
    assert "could not confirm the concerns below" in correction["prompt"]
    assert f"- {OPEN}" in correction["prompt"]
    assert "The fee ignores base_rate." in correction["prompt"], "the finding is still first"
    assert details(result, "review_unverified_forwarded") == [
        f"1 sent of 1 that name code or the change, 1 unverified in all: {OPEN}"
    ]
    # it is still only listed: the verdicts are the reviewer's, and the second review approves
    assert [s["verdict"] for s in stages(result)] == ["REQUEST_CHANGES", "APPROVE"]
    assert result["status"] == "approved" and result["rounds"] == 2


@pytest.mark.parametrize(
    "remark",
    [
        "whether the payment service retries",
        "could not see gone.py:vanished",  # a file the capture does not hold
        "the test command was not run, so a green suite is not confirmed",
        "the `orders.total` column was not shown",  # quoted, and nothing the change touches
    ],
)
def test_a_remark_that_names_no_captured_code_is_not_sent_to_the_writer(scripted, remark):
    r = scripted(says("REQUEST_CHANGES", FINDING, unverified=[remark]), says())
    result = execute(r)[2].execute()
    assert len(writers(r)) == 2
    assert "could not confirm the concerns below" not in writers(r)[1]["prompt"]
    assert not details(result, "review_unverified_forwarded")


def test_unverified_concerns_alone_start_no_correction_round(scripted):
    r = scripted(says(unverified=[UNSEEN]), says(unverified=[OPEN]))
    commit(r["repo"], {"limits.py": LIMITS})
    result = execute(r)[2].execute()
    assert len(writers(r)) == 1 and result["status"] == "approved"
    assert not details(result, "review_unverified_forwarded")
    assert details(result, "review_unverified") == [OPEN]


def test_without_the_context_graph_no_concern_is_sent(scripted):
    r = scripted(says("REQUEST_CHANGES", FINDING, unverified=[UNSEEN]), says())
    result = execute(r, use_context=False)[2].execute()
    assert len(writers(r)) == 2
    assert "could not confirm the concerns below" not in writers(r)[1]["prompt"]
    assert not details(result, "review_unverified_forwarded")


def test_the_correction_prompt_caps_the_concerns_and_a_removal_round_gets_none():
    from harness.core.prompts import UNPROVEN_LIMIT, correction

    many = [f"concern {n} " + "x" * 600 for n in range(UNPROVEN_LIMIT + 3)]
    prompt = correction(["one finding"], False, False, False, unproven=many)
    assert prompt.count("\n- concern ") == UNPROVEN_LIMIT and "x" * 401 not in prompt
    assert f"concern {UNPROVEN_LIMIT} " not in prompt
    assert "could not confirm" not in correction(["one"], True, False, False, unproven=many)
    assert "could not confirm" not in correction(["one"], False, False, False)


# -- #425: which concerns are for the writer, where a name is, and which are sent ----------------
RENUMBER = (
    "def renumber(db, old, new):\n"
    '    db.execute("update replies set path = replace(path, ?, ?)", (old, new))\n'
)
RENUMBER_TEST = (
    "import pytest\n\nfrom store import renumber\n\n\nclass Db:\n    def execute(self, sql, args):\n"
    "        self.ran = sql\n\n\ndef test_renumber():\n    db = Db()\n"
    '    renumber(db, "7", "8")\n    assert "replies" in db.ran\n'
)
COLUMN = "the `replies.path` column may still hold the old number"
ARCHIVE = "def stored():\n    return []\n"  # an unrelated module with the name of the helper
HELPER = "from calc import fee\n\n\ndef stored():\n    return fee(3)\n"
HELPER_TEST = HELPER + "\n\ndef test_fee():\n    assert stored() == 0\n"


def change(r, before, after):
    """The graph of a capture that turned `before` into `after`, and the commit it began at."""
    commit(r["repo"], before)
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=r["repo"], text=True)
    return graph(r, after), base.strip()


@pytest.mark.parametrize(
    "item",
    [
        COLUMN,  # a data location: no file, but the change writes it
        "readers of `legacy_number` may remain",  # only in a line the change removed
        "`db.execute(sql)` may run outside a transaction",  # a call of the change
        "whether `self.ran` is reset between two calls",  # a member the change sets
        # a statement of the change as it stands there, in part or whole
        "`set path = replace(path, ?, ?)` also rewrites a 7 inside 17",
        "`update replies set path` runs for every row",
        "`(path, ?, ?)` binds one value twice",  # it begins after a word, and cuts none
    ],
)
def test_a_concern_that_quotes_what_the_change_touches_is_for_the_writer(repo, item):  # noqa: F811
    g, base = change(
        repo,
        {"store.py": "legacy_number = 7\n"},
        {"store.py": RENUMBER, "test_store.py": RENUMBER_TEST},
    )
    assert context.named(g, base, [[item]]) == [item]


@pytest.mark.parametrize(
    "remark",
    [
        # as before #425: nothing here is of the change
        "the `threads.slug` column was not shown",
        "`pat` may be stale",  # a piece of a word of the change, not a whole word
        "`pytest -q` could not be run",  # a command line the change does not hold
        "replies.path may still hold the old number",  # not quoted as code
        # a word that any change holds says nothing about this one
        "`self` of the payment service was not shown",
        "the CI job's `assert` step could not be run",
        "`import` order of the other packages was not shown",
        "whether the payment service does `return None` on a timeout",
        # a file or module of which the change holds one part only
        "the migration `schema.sql` was not shown",
        "the caller in `billing.old` was not shown",
        "whether `os.path` handling on another system is right was not checked",
        # or holds every part, but no line of it holds them together
        "the `store.path` setting of the deployment was not shown",
        "whether `pytest.args` are passed on by the CI job was not checked",
        # a piece of a statement of the change that cuts a word at one end
        "`_number = 7` is assigned twice",
        "`ath = replace(pa` looks wrong",
        "`update replies set pa` runs for every row",  # at its right end only
    ],
)
def test_a_remark_that_quotes_nothing_of_the_change_stays_out(repo, remark):  # noqa: F811
    g, base = change(
        repo,
        {"store.py": "legacy_number = 7\n"},
        {"store.py": RENUMBER + "    return None\n", "test_store.py": RENUMBER_TEST},
    )
    assert context.named(g, base, [[remark]]) == []


def test_a_quoted_statement_that_begins_with_a_call_is_read_whole(repo):  # noqa: F811
    """The arguments of a quoted call end at the parenthesis that matches their first. What
    goes on after it is a statement, which quotes the change when it stands in one of its
    lines, and is no call of its first name with all the rest as arguments."""
    g, base = change(
        repo,
        {"store.py": "legacy_number = 7\n"},
        {
            "store.py": "def pick(cache, old, new):\n"
            "    value = cache.get(old) or compute(old)\n"
            "    return value, set(old) - set(new)\n"
        },
    )
    stands = [
        "`get(old) or compute(old)` may compute twice",
        "`set(old) - set(new)` drops duplicates",
        "`compute(str(old), new)` may be slow",  # one call, of a name the change holds
    ]
    # each begins with a call of a name the change holds, and stands in no line of it
    absent = [
        "`compute(new) or cache.get(new)` may compute twice",
        "`compute(old) + compute(new)` may overflow",
    ]
    assert context.named(g, base, [stands + absent]) == stands


def test_a_concern_about_a_column_the_change_writes_reaches_the_writer_as_text(
    scripted, tmp_path, monkeypatch
):
    """A data location is no tracked file, so no code is served for it: the writer, which can
    query it, gets the concern as the reviewer wrote it."""
    remark = "the `threads.slug` column was not shown"
    finding = dict(kind="risk", where="store.py:2", problem="Closed threads are skipped.", fix="x")
    r = scripted(says("REQUEST_CHANGES", finding, unverified=[COLUMN, remark]), says())
    for turn, more in (("1", ""), ("2", '    assert "path" in db.ran\n')):
        (tmp_path / "rounds" / turn).mkdir(parents=True)
        (tmp_path / "rounds" / turn / "store.py").write_text(RENUMBER)
        (tmp_path / "rounds" / turn / "test_store.py").write_text(RENUMBER_TEST + more)
    monkeypatch.setenv("FAKE_SCENARIO", "rounds")
    monkeypatch.setenv("FAKE_ROUNDS", str(tmp_path / "rounds"))
    result = execute(r)[2].execute()
    correction = writers(r)[1]["prompt"]
    assert f"- {COLUMN}" in correction and remark not in correction
    assert len(reviews(r)) == 2, "nothing can be served for a column: no follow-up call"
    assert details(result, "review_unverified_forwarded") == [
        f"1 sent of 1 that name code or the change, 2 unverified in all: {COLUMN}"
    ]


def test_a_helper_the_change_defines_is_the_place_not_an_unrelated_symbol_of_its_name(repo):  # noqa: F811
    """The graph leaves out the helpers of a test file, so `stored` has one definition in it: an
    unrelated module's. The new test file calls its own."""
    g, base = change(
        repo,
        {"archive.py": ARCHIVE, "calc.py": "def fee(x):\n    return 1\n"},
        {"calc.py": "def fee(x):\n    return 0\n", "test_calc.py": HELPER_TEST},
    )
    item = "could not confirm what `stored()` returns for a large value"
    text, served, refused = context.evidence(g, base, [item])
    assert re.findall(r"^- (\S+)$", text, re.M) == ["test_calc.py:1-9"] and served == [item]
    assert "return []" not in text and not refused


CALC = "def fee(x):\n    return 1\n"
SHARED = "from conftest import stored\n\n\ndef test_fee():\n    assert stored() == 0\n"
STORED = "\n\ndef stored(number):\n    return number\n"  # the change's, with the helper's name


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        (  # the helper is in one new test file and its caller in another
            {},
            {"conftest.py": HELPER, "test_calc.py": SHARED},
            ["conftest.py:1-5"],
        ),
        (  # the helper was there already: the change adds a test that calls it
            {"test_calc.py": HELPER_TEST},
            {"test_calc.py": HELPER_TEST + "\n\ndef test_more():\n    assert stored() >= 0\n"},
            ["test_calc.py:1-13"],
        ),
        (  # the change also adds tracked code of that name, whole, and calls it
            {},
            {"calc.py": CALC + STORED + "\n\nSEEN = stored(1)\n", "test_calc.py": HELPER_TEST},
            ["test_calc.py:1-9"],
        ),
    ],
)
def test_the_helper_a_changed_test_calls_stands_for_its_name(repo, before, after, expected):  # noqa: F811
    g, base = change(repo, {"archive.py": ARCHIVE, "calc.py": CALC, **before}, after)
    item = "could not confirm what `stored()` returns for a large value"
    text, served, refused = context.evidence(g, base, [item])
    assert re.findall(r"^- (\S+)$", text, re.M) == expected and served == [item]
    assert "return []" not in text and not refused


ORDERS = "def make_order(n):\n    return n\n"
FACTORY = "from orders import make_order as real\n\n\ndef make_order(n=1):\n    return real(n)\n"
ORDER_TEST = "from factories import make_order\n\n\ndef test_one():\n    assert make_order() == 1\n"
ORDER_TESTS = ORDER_TEST + "\n\ndef test_two():\n    assert make_order(2) == 2\n"
CHECKOUT = "from orders import make_order\n\n\ndef checkout(n):\n    return make_order(n)\n"


@pytest.mark.parametrize(
    ("edit", "item", "expected"),
    [
        # the change edits the tracked definition: it is the place, and no helper it left alone
        (
            {"orders.py": ORDERS.replace("return n", "return n + 0")},
            "could not see `make_order()`: whether it rounds",
            ["orders.py:1-2"],
        ),
        # it does not: the helper that its new test calls is the place
        ({}, "could not see `make_order()`: whether it rounds", ["tests/factories.py:1-5"]),
        # it edits a line of the tracked definition and the helper too: both, the tracked first
        (
            {
                "orders.py": ORDERS.replace("return n", "return n + 0"),
                "tests/factories.py": FACTORY.replace("n=1", "n=2"),
            },
            "could not confirm what `make_order()` returns after the edit",
            ["orders.py:1-2", "tests/factories.py:1-5"],
        ),
        # the same when it rewrites every line of the tracked definition: it was there before
        (
            {
                "orders.py": "def make_order(count):\n    return count\n",
                "tests/factories.py": FACTORY.replace("n=1", "n=2"),
            },
            "could not confirm what `make_order()` returns after the edit",
            ["orders.py:1-2", "tests/factories.py:1-5"],
        ),
        # it edits tracked code that calls the definition: what that relies on is the place
        (
            {"checkout.py": CHECKOUT.replace("make_order(n)", "make_order(n + 1)")},
            "could not see `make_order()`: whether it rounds",
            ["orders.py:1-2"],
        ),
        # it edits the helper alone: the helper, unless the item says which file it means
        (
            {"tests/factories.py": FACTORY.replace("n=1", "n=2")},
            "could not confirm what `make_order()` returns after the edit",
            ["tests/factories.py:1-5"],
        ),
        (
            {"tests/factories.py": FACTORY.replace("n=1", "n=2")},
            "could not see `make_order()` in orders.py",
            ["orders.py:1-2", "tests/factories.py:1-5"],
        ),
    ],
)
def test_a_definition_the_change_edits_is_a_place_whatever_helper_has_its_name(
    repo,  # noqa: F811
    edit,
    item,
    expected,
):
    g, base = change(
        repo,
        {
            "orders.py": ORDERS,
            "checkout.py": CHECKOUT,
            "tests/factories.py": FACTORY,
            "tests/test_orders.py": ORDER_TEST,
        },
        {"tests/test_orders.py": ORDER_TESTS, **edit},
    )
    text, served, refused = context.evidence(g, base, [item])
    assert re.findall(r"^- (\S+)$", text, re.M) == expected and served == [item]


def test_a_helper_the_change_left_alone_does_not_stand_for_what_its_tracked_code_calls(repo):  # noqa: F811
    """The change edits `total`, which calls `fee`, and so does not show `fee`. Its new test
    reaches `fee` through a fixture; the `fee` of `tests/helpers.py` is something else."""
    calc = "def fee(x):\n    return 1\n\n\ndef total(x):\n    return fee(x)\n"
    test = "def test_a(client):\n    assert client.fee(3) == 1\n"
    g, base = change(
        repo,
        {
            "calc.py": calc,
            "tests/helpers.py": "def fee():\n    return 'unrelated'\n",
            "tests/test_api.py": test,
        },
        {
            "calc.py": calc.replace("fee(x)\n", "fee(x) + 1\n"),
            "tests/test_api.py": test + "\n\ndef test_b(client):\n    assert client.fee(4) == 1\n",
        },
    )
    item = "could not see `fee()`: whether it rounds"
    text, served, refused = context.evidence(g, base, [item])
    assert re.findall(r"^- (\S+)$", text, re.M) == ["calc.py:1-2"] and served == [item]


def test_a_test_that_imports_tracked_code_calls_it_and_not_a_helper_beside_it(repo):  # noqa: F811
    """`tests/helpers.py` has a `fee` of its own that nothing uses: the new test's `fee` is the
    one it imports."""
    test = "from calc import fee\n\n\ndef test_a():\n    assert fee(3) == 1\n"
    g, base = change(
        repo,
        {
            "calc.py": CALC,
            "tests/helpers.py": "def fee():\n    return 'unrelated'\n",
            "tests/test_calc.py": test,
        },
        {"tests/test_calc.py": test + "\n\ndef test_b():\n    assert fee(4) == 1\n"},
    )
    item = "could not see `fee()`"
    text, served, refused = context.evidence(g, base, [item])
    assert re.findall(r"^- (\S+)$", text, re.M) == ["calc.py:1-2"] and served == [item]


FIXTURE = "import pytest\n\n\n@pytest.fixture\ndef fee():\n    return lambda x: 9\n"


@pytest.mark.parametrize(
    ("before", "test", "more", "expected"),
    [
        (  # the changed test imports the function through its package, which hands it on
            {
                "shop/__init__.py": "from .orders import fee\n",
                "shop/orders.py": CALC,
                "tests/factories.py": "def fee(x=1):\n    return {'id': x}\n",
            },
            "from shop import fee\n\n\ndef test_one():\n    assert fee(1) == 1\n",
            "\n\ndef test_two():\n    assert fee(2) == 1\n",
            ["shop/orders.py:1-2", "tests/factories.py:1-2"],
        ),
        (  # it calls a member of that name, on what a fixture gives it
            {"calc.py": CALC, "tests/helpers.py": "def fee():\n    return 'unrelated'\n"},
            "def test_a(client):\n    assert client.fee(3) == 1\n",
            "\n\ndef test_b(client):\n    assert client.fee(4) == 1\n",
            ["calc.py:1-2", "tests/helpers.py:1-2"],
        ),
        (  # it does call the fixture beside it: nothing in the test file says so
            {"calc.py": CALC, "tests/conftest.py": FIXTURE},
            "def test_a(fee):\n    assert fee(3) == 9\n",
            "\n\ndef test_b(fee):\n    assert fee(4) == 9\n",
            ["calc.py:1-2", "tests/conftest.py:1-6"],
        ),
        (  # it imports a tracked file whose name the helper's file shares: not the helper's file
            {
                "calc.py": CALC,
                "app/__init__.py": "",
                "app/utils.py": "def slug(x):\n    return x\n",
                "tests/utils.py": "def fee():\n    return 'unrelated'\n",
            },
            "from app.utils import slug\n\n\ndef test_a(till):\n    assert till.fee(1) == 1\n",
            "\n\ndef test_b(till):\n    assert till.fee(2) == 1\n",
            ["calc.py:1-2", "tests/utils.py:1-2"],
        ),
        (  # or one from outside the repository that ends in that name
            {"calc.py": CALC, "tests/models.py": "def fee():\n    return 'unrelated'\n"},
            "from django.db import models\n\n\ndef test_a(till):\n    assert till.fee(1) == 1\n",
            "\n\ndef test_b(till):\n    assert till.fee(2) == 1\n",
            ["calc.py:1-2", "tests/models.py:1-2"],
        ),
    ],
)
def test_a_helper_that_only_stands_beside_a_changed_test_does_not_stand_for_tracked_code(
    repo,  # noqa: F811
    before,
    test,
    more,
    expected,
):
    """The change adds a test and touches neither the tracked `fee` nor the helper of that name.
    The test file does not define the helper and names its file in no import, so the helper is
    linked to the test only by its folder: the one tracked definition is served first and the
    helper after it, not in its place."""
    g, base = change(
        repo, {**before, "tests/test_api.py": test}, {"tests/test_api.py": test + more}
    )
    item = "could not see `fee()`: whether it rounds"
    text, served, refused = context.evidence(g, base, [item])
    assert re.findall(r"^- (\S+)$", text, re.M) == expected and served == [item]


@pytest.mark.parametrize(
    "imported",
    ["from utils import fee", "from tests.utils import fee", "from .utils import fee"],
)
def test_a_helper_the_changed_test_imports_by_its_file_stands_for_its_name(repo, imported):  # noqa: F811
    """The test file names the helper's own file in an import, so the call is the helper's:
    the tracked function of that name is not what the concern is about."""
    test = f"{imported}\n\n\ndef test_one():\n    assert fee() == 1\n"
    g, base = change(
        repo,
        {
            "calc.py": CALC,
            "tests/__init__.py": "",
            "tests/utils.py": "def fee():\n    return 'unrelated'\n",
            "tests/test_api.py": test,
        },
        {"tests/test_api.py": test + "\n\ndef test_two():\n    assert fee() == 2\n"},
    )
    item = "could not see `fee()`: whether it rounds"
    text, served, refused = context.evidence(g, base, [item])
    assert re.findall(r"^- (\S+)$", text, re.M) == ["tests/utils.py:1-2"] and served == [item]


def test_one_changed_test_that_only_stands_beside_a_helper_keeps_the_tracked_code_first(repo):  # noqa: F811
    """Two changed tests call `fee`: one imports the helper's file, the other only stands beside
    it. Not every caller says it means the helper, so the tracked function is served first."""
    helper = "def fee():\n    return 'unrelated'\n"
    states = "from utils import fee\n\n\ndef test_one():\n    assert fee() == 1\n"
    beside = "def test_a(till):\n    assert till.fee(1) == 1\n"
    g, base = change(
        repo,
        {
            "calc.py": CALC,
            "tests/utils.py": helper,
            "tests/test_a.py": states,
            "tests/test_b.py": beside,
        },
        {
            "tests/test_a.py": states + "\n\ndef test_two():\n    assert fee() == 2\n",
            "tests/test_b.py": beside + "\n\ndef test_b(till):\n    assert till.fee(2) == 1\n",
        },
    )
    item = "could not see `fee()`: whether it rounds"
    text, served, refused = context.evidence(g, base, [item])
    assert re.findall(r"^- (\S+)$", text, re.M) == ["calc.py:1-2", "tests/utils.py:1-2"]


def test_edited_definitions_are_served_in_the_order_of_their_files(repo):  # noqa: F811
    """Two tracked definitions of the name are edited; the one in the first file starts on a
    later line than the one in the second."""
    late = "def other(x):\n    return x\n\n\n" + PART
    g, base = change(
        repo,
        {"calc.py": CALC, "a.py": late, "b.py": PART},
        {"a.py": late.replace("return y", "return y * 2"), "b.py": EDITED},
    )
    item = "could not confirm what `stored()` returns"
    text, served, refused = context.evidence(g, base, [item])
    assert re.findall(r"^- (\S+)$", text, re.M) == ["a.py:5-7", "b.py:1-3"] and served == [item]


def test_two_definitions_the_change_calls_and_does_not_edit_are_no_place(repo):  # noqa: F811
    """Changed lines call both definitions of the name and edit neither: nothing says which one
    the concern is about, so none is served and the item is not for the writer."""
    use = "import a\nimport b\n\n\ndef run(x):\n    return a.stored(x)\n"
    g, base = change(
        repo,
        {"calc.py": CALC, "a.py": PART, "b.py": PART, "use.py": use},
        {"use.py": use.replace("a.stored(x)", "a.stored(x) + b.stored(x)")},
    )
    item = "could not confirm what `stored()` returns"
    text, served, refused = context.evidence(g, base, [item])
    assert (text, served, list(refused)) == ("", [], [item])


SERVER = "function withServer(fn) {\n  return fn(1);\n}\nmodule.exports = { withServer };\n"
SPEC = (
    "const { withServer } = require('../lib/server');\ndescribe('server', function() {\n"
    "  withServer(function(server) {\n    expect(server).toBe(2);\n  });\n});\n"
)


@pytest.mark.parametrize(
    "edit",
    [
        {"lib/server.js": SERVER.replace("fn(1)", "fn(2)")},  # the change edits the definition
        {"app.js": "const x = 2;\n"},  # or leaves it alone: it is the only one there is
    ],
)
def test_what_only_the_line_patterns_call_a_helper_does_not_stand_for_tracked_code(
    repo,  # noqa: F811
    monkeypatch,
    edit,
):
    """Without a parser for the language, a call that is handed a function reads as a
    definition, and the new spec file calls `withServer` so. What only the line patterns found
    is served after the function and not in its place; a helper that a parser found stands for
    its name, as in the tests above."""
    monkeypatch.setattr(context.polyglot, "_cached_parser", lambda lang: None)
    g, base = change(
        repo,
        {"lib/server.js": SERVER, "app.js": "const x = 1;\n"},
        {"spec/server.spec.js": SPEC, **edit},
    )
    assert g.helpers["withServer"] == [("spec/server.spec.js", 3, 6)], "read as a definition"
    item = "could not see `withServer()`: whether it closes the server"
    text, served, refused = context.evidence(g, base, [item])
    assert re.findall(r"^- (\S+)$", text, re.M) == ["lib/server.js:1-4", "spec/server.spec.js:1-6"]
    assert served == [item] and "return fn(" in text


def test_every_definition_an_item_names_is_served_before_a_helper_beside_one(repo):  # noqa: F811
    """An item is served its first four places. It quotes three names: the change edits the
    definition of each, and its new test file has a helper of each name."""
    names = ("alpha", "beta", "gamma")
    body = "def {}(x):\n    y = x\n    return y\n"
    helpers = "".join(f"def {name}():\n    return 1\n\n\n" for name in names)
    g, base = change(
        repo,
        {f"{name}.py": body.format(name) for name in names},
        {
            **{f"{name}.py": body.format(name).replace("return y", "return -y") for name in names},
            "test_all.py": helpers
            + "def test_all():\n    assert alpha() + beta() + gamma() == 3\n",
        },
    )
    item = "could not see `alpha()`, `beta()` or `gamma()`: whether any rounds"
    text, served, refused = context.evidence(g, base, [item])
    assert re.findall(r"^- (\S+)$", text, re.M) == [
        "alpha.py:1-3",
        "beta.py:1-3",
        "gamma.py:1-3",
        "test_all.py:1-14",
    ]
    assert served == [item]


POOL = "async def acquire():\n    return object()\n\n\nasync def fetch(q):\n    yield q\n"
SERVICE = (
    "from pool import acquire, fetch\n\n\nasync def load(q):\n    async with acquire() as conn:\n"
    "        async for row in fetch(q):\n            return row\n"
)


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        ("could not see `acquire()`: whether it releases on error", "pool.py:1-2"),
        ("could not see `fetch()`", "pool.py:5-6"),
        ("could not see `only()`", "far.py:1-2"),
    ],
)
def test_a_call_or_a_document_of_the_change_defines_no_name(repo, item, expected):  # noqa: F811
    """`async with acquire() as conn:` calls `acquire`, and a document that shows `def only():`
    is no code: the place is still the one tracked definition."""
    g, base = change(
        repo,
        {
            "pool.py": POOL,
            "service.py": "async def load(q):\n    return None\n",
            "far.py": "def only():\n    return 5\n",
        },
        {"service.py": SERVICE, "docs/guide.md": "Example:\n\n    def only():\n        ...\n"},
    )
    text, served, refused = context.evidence(g, base, [item])
    assert re.findall(r"^- (\S+)$", text, re.M) == [expected] and served == [item]


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        ("could not see `run()`", ["one.py:1-2"]),  # of two, the one the changed lines call
        ("could not see `top()`", ["four.py:1-2"]),  # of two, the one the change edits
        ("could not see `spare()`", []),  # of two, neither is near the change
        ("could not see `only()`", ["far.py:1-2"]),  # the only tracked definition, as before
        # of two, neither is edited: the change only adds a line beside each
        ("whether the client's `session.low()` retries was not shown", []),
        # of two, the change edits both: each of them, in the order of their files
        ("could not see `both()`", ["five.py:8-9", "six.py:8-9"]),
        ("could not see `lone()`", []),  # of two, one is in a file of the change, and not edited
        ("could not see `Late.both()`", ["six.py:5-9"]),  # of two, the member of what is named
        # of two, the one the change edits, also when a test of the change calls the other one
        ("could not see `mid()`", ["seven.py:1-3"]),
        # or calls its own helper of that name, which reads as a call of both
        ("could not confirm what `kept()` returns", ["nine.py:1-3"]),
    ],
)
def test_a_shared_name_is_the_definition_the_change_is_about(repo, item, expected):  # noqa: F811
    two = "def {}():\n    return {}\n\n\ndef spare():\n    return {}\n"
    kind = "def low():\n    return 1\n\n\nclass {}:\n    {}\n\n    def both(self):\n        return {}\n"
    part = "def {}():\n    rows = []\n    return rows{}\n"
    kept = "def kept():\n    return 3\n\n\ndef test_kept():\n    assert kept() == 3\n"
    g, base = change(
        repo,
        {
            "one.py": two.format("run", 1, 1),
            "two.py": two.format("run", 2, 2),
            "three.py": "def top():\n    return 3\n\n\ndef lone():\n    return 3\n",
            "four.py": "def top():\n    return 4\n\n\ndef lone():\n    return 4\n",
            "five.py": kind.format("Early", "pass", 5),
            "six.py": kind.format("Late", "pass", 6),
            "far.py": "def only():\n    return 5\n",
            "calc.py": "def fee(x):\n    return 0\n",
            "seven.py": part.format("mid", ""),
            "eight.py": "def mid():\n    return 8\n",
            "nine.py": part.format("kept", ""),
            "ten.py": "def kept():\n    return 10\n",
            "test_kept.py": kept,
        },
        {
            "seven.py": part.format("mid", "[:1]"),
            "test_eight.py": "from eight import mid\n\n\ndef test_mid():\n    assert mid() == 8\n",
            "nine.py": part.format("kept", "[:1]"),
            "test_kept.py": kept + "\n\ndef test_more():\n    assert kept() >= 0\n",
            "calc.py": "from one import run\n\n\ndef fee(x):\n    return run()\n",
            "four.py": "def top():\n    return 44\n\n\ndef lone():\n    return 4\n",
            "five.py": kind.format("Early", "LIMIT = 5", 55),
            "six.py": kind.format("Late", "LIMIT = 6", 66),
        },
    )
    text, served, refused = context.evidence(g, base, [item])
    assert re.findall(r"^- (\S+)$", text, re.M) == expected
    assert (served, list(refused)) == (([item], []) if expected else ([], [item]))


PART = "def stored(x):\n    y = x\n    return y\n"
EDITED = PART.replace("return y", "return y * 2")
OWN_TEST = "def stored():\n    return 3\n\n\ndef test_stored():\n    assert stored() == 3\n"


@pytest.mark.parametrize(
    ("before", "after", "expected"),
    [
        (  # the change edits both definitions and adds a helper of their name: all three
            {"a.py": PART, "b.py": PART},
            {"a.py": EDITED, "b.py": EDITED, "test_calc.py": OWN_TEST},
            ["a.py:1-3", "b.py:1-3", "test_calc.py:1-6"],
        ),
        (  # it edits one and adds the other whole: both are of the change
            {"a.py": PART},
            {"a.py": EDITED, "b.py": PART},
            ["a.py:1-3", "b.py:1-3"],
        ),
        (  # with its own helper as well: the definition it adds whole gives way to the helper
            {"a.py": PART},
            {"a.py": EDITED, "b.py": PART, "test_calc.py": OWN_TEST},
            ["a.py:1-3", "test_calc.py:1-6"],
        ),
        (  # as do two that it adds whole: none of them was there before
            {},
            {"a.py": PART, "b.py": PART, "test_calc.py": OWN_TEST},
            ["test_calc.py:1-6"],
        ),
    ],
)
def test_every_definition_of_a_name_that_the_change_edits_is_served(repo, before, after, expected):  # noqa: F811
    """Of several tracked definitions of a quoted name, each one the change edits is a place,
    in the order of their files, and the change's own helper comes after them."""
    g, base = change(repo, {"calc.py": CALC, **before}, after)
    item = "could not confirm what `stored()` returns"
    text, served, refused = context.evidence(g, base, [item])
    assert re.findall(r"^- (\S+)$", text, re.M) == expected and served == [item]


def test_the_changed_lines_come_first_and_the_review_batches_take_turns(repo):  # noqa: F811
    g, base = change(
        repo,
        {
            "rates.py": RATES,
            "calc.py": "def fee(x):\n    return 1\n\n\ndef vat(x):\n    return 2\n",
        },
        {
            "calc.py": "def fee(x):\n    return 0\n\n\ndef vat(x):\n    return 2\n",
            "test_calc.py": HELPER_TEST,
        },
    )
    beside = "could not see calc.py:6"  # in a file of the change, not in its lines
    one = [
        UNSEEN,  # tracked code the change does not touch
        "whether `fee` rounds a half down",
        "the test command was not run",
        "what `stored()` returns for a large value",  # the helper of the change's own test
        "could not see calc.py:2",
    ]
    two = [
        "whether the payment service retries",
        beside,
        "whether `calc.fee` is read once per order",
        "whether `test_fee` covers a negative value",
        one[1],  # raised by both batches: sent once
    ]
    assert context.named(g, base, [one, two]) == [
        one[1],
        two[2],
        one[3],
        two[3],
        one[4],
        UNSEEN,
        beside,
    ]
    # a word of prose that is the name of changed code is for the writer, as before, but it is
    # not what puts a concern among those about the changed lines
    prose = "whether the fee is rounded down for a large value"
    assert context.named(g, base, [[prose, one[4]]]) == [one[4], prose]


def test_a_helper_the_change_edits_in_its_body_is_about_the_changed_lines(repo):  # noqa: F811
    """The graph has no symbol for a helper of a test file. The change leaves the helper's first
    line alone and its name is in no changed line: the line it changes is still inside it."""
    calc = "def fee(x):\n    return 1\n\n\ndef vat(x):\n    return 2\n"
    g, base = change(
        repo,
        {
            "rates.py": RATES,
            "orders.py": ORDERS,
            "calc.py": calc,
            "tests/factories.py": FACTORY,
            "tests/test_orders.py": ORDER_TEST,
        },
        {
            "calc.py": calc.replace("return 2", "return 3"),
            "tests/factories.py": FACTORY.replace("return real(n)", "return real(n) + 0"),
        },
    )
    helper = "could not confirm what `make_order()` returns after the edit"
    edited = "whether `vat` rounds a half down"
    # with the concerns about the changed lines, in the reviewer's order, before the others
    assert context.named(g, base, [[UNSEEN, helper, edited]]) == [helper, edited, UNSEEN]


def test_no_batch_fills_what_is_sent_and_a_repeated_concern_takes_one_turn(repo):  # noqa: F811
    g, base = change(
        repo,
        {"rates.py": RATES, "calc.py": "def fee(x):\n    return 1\n"},
        {"calc.py": "def fee(x):\n    return 0\n"},
    )
    many = [f"whether `fee` holds in case {n}" for n in range(9)]  # all about the changed lines
    other = [UNSEEN, "could not see rates.py:1", "could not see rates.py:2"]  # none is
    assert context.named(g, base, [many, other]) == [many[0], other[0], *many[1:], *other[1:]]
    # three times the same concern is one turn of its batch, not three
    again = [many[0], many[0], many[0], many[1]]
    assert context.named(g, base, [again, many[2:6]]) == [
        many[0],
        many[2],
        many[1],
        *many[3:6],
    ]
    # and a concern that an earlier batch raised leaves its turn to the batch's next one
    both = [many[:2], [many[0], *many[2:4]]]
    assert context.named(g, base, both) == [many[0], many[2], many[1], many[3]]


def test_the_changed_lines_are_read_alike_under_any_hunk_setting_of_the_user(repo):  # noqa: F811
    """`diff.interHunkContext` joins hunks that are near each other: lines the change left alone
    then stand inside a hunk, and the file after it must still be read as its own."""
    rows = [f"a{n} = {n}\n" for n in range(12)]
    g, base = change(
        repo,
        {"rates.py": RATES, "table.py": "".join(rows), "calc.py": "def fee(x):\n    return 1\n"},
        {
            "table.py": "".join(rows)
            .replace("a2 = 2\n", "a2 = 20\n")
            .replace("a5 = 5\n", "a5 = 50\n"),
            "zone.py": "def tariff(x):\n    return 0\n",
        },
    )
    items = [UNSEEN, "could not see zone.py:2", "whether `a3` is still read"]
    expected = context.named(g, base, [items])
    assert expected == [items[1], items[0]], "a3 is in no changed line"
    subprocess.run(["git", "config", "diff.interHunkContext", "3"], cwd=repo["repo"], check=True)
    assert context.named(g, base, [items]) == expected


def test_a_name_in_lines_the_change_only_removes_is_quoted_too(repo):  # noqa: F811
    """The hunk has no line on its new side: what it removed is still what the change touched."""
    g, base = change(
        repo,
        {"calc.py": CALC + "\n\nlegacy_number = 7\n"},
        {"calc.py": CALC},
    )
    items = ["readers of `legacy_number` may remain", "readers of `other_number` may remain"]
    assert context.named(g, base, [items]) == items[:1]


def test_a_large_change_is_read_once_for_what_the_concerns_quote(repo):  # noqa: F811
    """A regenerated lock file is in the change. Every quoted token of every concern used to be
    searched for in all of its text."""
    import time

    lock = "".join(
        f'  "pkg{n}": {{"version": "1.{n}.0", "from": "registry/pkg{n}"}},\n' for n in range(60_000)
    )
    g, base = change(
        repo,
        {"calc.py": "def fee(x):\n    return 1\n"},
        {"calc.py": "def fee(x):\n    return 0\n", "deps.lock.json": lock},
    )
    items = [
        f"whether `absent_{n}` and `other.missing_{n}.thing` and `third_{n}()` hold"
        for n in range(24)
    ]
    started = time.process_time()
    assert context.named(g, base, [[*items, "whether `fee` rounds"]]) == ["whether `fee` rounds"]
    assert time.process_time() - started < 1, "seconds of this process, not of the clock"
    # nor is every line read again for each token whose parts the change holds in separate lines
    apart = [
        "whether " + " and ".join(f"`pkg{n}.pkg{n + 7}`" for n in range(m, m + 40)) + " hold"
        for m in range(0, 960, 40)
    ]
    started = time.process_time()
    assert context.named(g, base, [[*apart, "the `pkg7.version` may be stale"]]) == [
        "the `pkg7.version` may be stale"
    ]
    assert time.process_time() - started < 1


def test_more_concerns_than_are_sent_come_from_every_batch_and_the_note_counts_them(
    scripted, monkeypatch
):
    from harness.core import capture
    from harness.core.prompts import UNPROVEN_LIMIT

    r = scripted()
    parts = [(["calc.py"], "part one"), (["test_calc.py"], "part two")]
    monkeypatch.setattr(capture, "review_diff_batches", lambda *a, **k: (parts, True))
    one = [f"whether `fee` holds in case {n}" for n in range(7)] + ["the suite was not run"]
    # the second batch also raises the first one's first concern: that is no turn of its own
    two = [one[0]] + [f"whether `test_edges` covers case {n}" for n in range(3)]
    two.append("whether it retries")
    run = execute(r)[2]
    make = run.make_reviewer

    def reviewer(n):  # parallel batches: answer by what was asked first, also in the follow-up
        session, shown = make(n), []

        def send(text):
            if "re-review of a correction" in text:
                return says()
            shown.append(text)
            if "part two" in shown[0]:
                return says(unverified=two)
            return says("REQUEST_CHANGES", FINDING, unverified=one)

        session.send = send
        return session

    run.make_reviewer = reviewer
    result = run.execute()
    # each batch in turn while both have one, then the next of the batch that has more
    sent = [one[0], two[1], one[1], two[2], one[2], two[3], one[3], one[4]]
    assert re.findall(r"^- (whether .*)$", writers(r)[1]["prompt"], re.M) == sent
    assert len(sent) == UNPROVEN_LIMIT
    assert details(result, "review_unverified_forwarded") == [
        "8 sent of 10 that name code or the change, 12 unverified in all: " + "; ".join(sent)
    ]
