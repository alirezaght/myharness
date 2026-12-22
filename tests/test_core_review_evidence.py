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
    assert details(result, "review_unverified_forwarded") == [f"1 of 1 unverified item(s): {OPEN}"]
    # it is still only listed: the verdicts are the reviewer's, and the second review approves
    assert [s["verdict"] for s in stages(result)] == ["REQUEST_CHANGES", "APPROVE"]
    assert result["status"] == "approved" and result["rounds"] == 2


@pytest.mark.parametrize(
    "remark",
    [
        "whether the payment service retries",
        "could not see gone.py:vanished",  # a file the capture does not hold
        "the test command was not run, so a green suite is not confirmed",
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
