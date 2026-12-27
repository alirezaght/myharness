"""`harness run` end to end against a stand-in host CLI and a real Git repository and test suite."""

import json
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from harness.core import capture, checks, cli, context, mutants
from harness.core.executor import Run, compact
from harness.core.stops import Stop
from harness.core.store import Store

PY = sys.executable

FAKE = textwrap.dedent(f'''\
    #!{PY}
    """Stand-in for `claude -p`: a writer that edits the checkout, a reviewer that returns a verdict."""
    import json, os, sys, uuid
    from pathlib import Path
    args = sys.argv[1:]
    prompt = sys.stdin.buffer.read().decode("utf-8")
    state = Path(os.environ["FAKE_STATE"])
    calls = json.loads(state.read_text()) if state.exists() else []
    role = "reviewer" if args[args.index("--tools") + 1] == "" else "writer"
    calls.append(dict(role=role, args=args, prompt=prompt, env_gh=os.environ.get("GH_TOKEN"),
                      settings=json.loads(args[args.index("--settings") + 1])))
    if keys := os.environ.get("FAKE_ENV_KEYS"):
        calls[-1]["env"] = {{key: os.environ.get(key) for key in keys.split()}}
    state.write_text(json.dumps(calls))
    session = args[args.index("--resume") + 1] if "--resume" in args else args[args.index("--session-id") + 1]
    writes = [c for c in calls if c["role"] == "writer"]
    if role == "writer":
        scenario = os.environ.get("FAKE_SCENARIO", "weak-then-strong")
        if write_dir := os.environ.get("FAKE_WRITE_DIR"):
            os.chdir(write_dir)
        if os.environ.get("FAKE_WRITER_FAIL_ON") == str(len(writes)):
            print(json.dumps(dict(type="result", subtype="error_during_execution", is_error=True,
                                  result="overloaded")))
            sys.exit(1)
        if scenario == "reset-head":  # the writer rewrites history on the same branch: a new root, not a descendant
            os.system("git update-ref HEAD $(git -c user.name=w -c user.email=w@w commit-tree 'HEAD^{{tree}}' -m rewritten)")
        if scenario == "switch-branch":
            os.system("git checkout -q -b elsewhere")
        reply = "Done.\\nTEST_COMMAND: " + os.environ.get(
            "FAKE_TEST_COMMAND", "{PY} -m pytest -q -p no:cacheprovider")
        if len(writes) > 1 and "FAKE_CORRECTION_TEST_COMMAND" in os.environ:
            reply = "Done.\\nTEST_COMMAND: " + os.environ["FAKE_CORRECTION_TEST_COMMAND"]
        if scenario == "missing-runner":  # the launcher the repo's docs name is not installed here
            reply = "Done.\\nTEST_COMMAND: no-such-launcher-3.14 -m pytest -q"
        if os.environ.get("FAKE_ANSWER") and len(writes) > 1:
            reply += "\\nANSWER 1: " + os.environ["FAKE_ANSWER"]
        # FAKE_CHANGE: the CHANGE block lines each writer turn adds to its reply, in order
        if block := json.loads(os.environ.get("FAKE_CHANGE", "[]"))[len(writes) - 1:len(writes)]:
            reply += "\\n" + block[0]
        if scenario.startswith("flag"):
            # Round 1 settles the server's state through a new flag the client sends; round 2
            # makes the server settle on its own.
            if len(writes) == 1:
                Path("client.py").write_text("def send():\\n    return {{'settle_now': True}}\\n")
                Path("server.py").write_text(
                    "def handle(body, state):\\n    if body.get('settle_now'):\\n"
                    "        state['done'] = True\\n    return state\\n")
                tests = ["from client import send", "from server import handle", "def test_settle():",
                         "    assert handle(send(), {{}}) == {{'done': True}}",
                         "    assert handle({{}}, {{}}) == {{}}"]
                reply += ("\\nCHANGE:\\n- CAUSE: the server waits for a follow-up\\n"
                          "- OWNER: the server holds the state\\n"
                          "- CHOICE: the client flag, the smallest change")
            else:
                Path("client.py").write_text("def send():\\n    return {{}}\\n")
                Path("server.py").write_text(
                    "def handle(body, state):\\n    state['done'] = True\\n    return state\\n")
                tests = ["from client import send", "from server import handle", "def test_settle():",
                         "    assert handle(send(), {{}}) == {{'done': True}}"]
                reply += ("\\nCHANGE:\\n- CAUSE: the server waits for a follow-up\\n"
                          "- OWNER: the server holds the state\\n"
                          "- CHOICE: the server settles on its own")
            # flag-out-of-scope names an owner-side fix outside the request in round 1 only;
            # flag-out-of-scope-kept names it in every round.
            if scenario == "flag-out-of-scope-kept" or (
                    scenario == "flag-out-of-scope" and len(writes) == 1):
                reply += "\\nOUT_OF_SCOPE: the server should settle when its state changes"
        elif scenario == "correction-context":
            value = "{{}}" if len(writes) == 1 else "value"
            Path("route.py").write_text(
                f"from helper import keep_state\\n\\ndef option(value):\\n    return keep_state({{value}})\\n"
            )
            tests = None
        elif scenario.startswith("bloated"):
            # Round 1 adds a single-use helper and a comment that restates the code; round 2
            # removes them, breaks the suite (-break) or adds more (-grow).
            tests = ["from calc import fee", "def test_fee():", "    assert fee(3) == 0",
                     "    assert fee(10) == 0", "    assert fee(11) == 5"]
            bloated = ("def _is_small(x):\\n    return x <= 10\\n\\n\\n"
                       "def fee(x):\\n    # return 0 for small values, else 5\\n"
                       "    if _is_small(x):\\n        return 0\\n    return 5\\n")
            if len(writes) == 1:
                Path("calc.py").write_text(bloated)
            elif scenario == "bloated-break":
                Path("calc.py").write_text("def fee(x):\\n    return 0\\n")
                if os.environ.get("FAKE_CUT_ADDS"):  # the cut also adds a file of its own
                    Path(os.environ["FAKE_CUT_ADDS"]).write_text("EXTRA = 1\\n")
            elif scenario == "bloated-ignore":
                pass  # round 2 ignores the removal findings and edits nothing
            elif scenario == "bloated-grow":
                Path("calc.py").write_text(
                    "def _limit():\\n    return 10\\n\\n\\n" + bloated.replace("<= 10", "<= _limit()"))
            else:
                Path("calc.py").write_text(
                    "def fee(x):\\n    if x <= 10:\\n        return 0\\n    return 5\\n")
        elif scenario == "stale-comment":
            # Round 1 adds a branch under the base's comment, which it leaves stale; the removal
            # round trims that comment in place, one line for one line.
            comment = "every value is free" if len(writes) == 1 else "values above 10 cost 5"
            Path("calc.py").write_text(
                f"def fee(x):\\n    # {{comment}}\\n    if x > 10:\\n        return 5\\n    return 0\\n")
            tests = ["from calc import fee", "def test_fee():", "    assert fee(10) == 0",
                     "    assert fee(11) == 5"]
        elif scenario in ("test-cut", "equal-cut"):
            # Round 1 delivers working code plus a test on internals (test-cut) or a roundabout
            # condition (equal-cut); round 2 deletes that test, or rewrites the condition in as
            # many lines.
            tests = ["from calc import fee", "def test_fee():", "    assert fee(10) == 0",
                     "    assert fee(11) == 5"]
            cond = "not x > 10" if scenario == "equal-cut" and len(writes) == 1 else "x <= 10"
            Path("calc.py").write_text(f"def fee(x):\\n    return 0 if {{cond}} else 5\\n")
            if scenario == "test-cut" and len(writes) == 1:
                tests += ["def test_internal():", "    assert fee.__name__ == 'fee'"]
        elif scenario == "flag-trim":
            # Both rounds settle through the client's flag; round 2 only trims a test line.
            Path("client.py").write_text("def send():\\n    return {{'settle_now': True}}\\n")
            Path("server.py").write_text(
                "def handle(body, state):\\n    if body.get('settle_now'):\\n"
                "        state['done'] = True\\n    return state\\n")
            tests = ["from client import send", "from server import handle", "def test_settle():",
                     "    assert handle(send(), {{}}) == {{'done': True}}"]
            if len(writes) == 1:
                tests += ["    assert handle({{}}, {{}}) == {{}}"]
        elif scenario == "container":
            # tests whose fixture starts a container: they error at setup, none fails on its own
            Path("calc.py").write_text("def fee(x):\\n    return 5 if x > 10 else 0\\n")
            tests = ["import pytest", "@pytest.fixture", "def db():",
                     "    raise RuntimeError('Cannot connect to the Docker daemon at unix:///x')",
                     "def test_fee(db):", "    pass"]
        elif scenario == "nothing":
            tests = None
        elif scenario == "repair":
            # mends files the repository already has: FAKE_REPAIR maps each path to its new text
            for path, mended in json.loads(os.environ["FAKE_REPAIR"]).items():
                Path(path).write_text(mended)
            tests = None
        elif scenario == "rounds":
            # FAKE_ROUNDS/<n> holds the files the n-th writer turn leaves in the checkout
            import shutil
            shutil.copytree(Path(os.environ["FAKE_ROUNDS"], str(len(writes))), ".", dirs_exist_ok=True)
            tests = None
        elif scenario == "blocked":
            # the spec lives in an issue the writer cannot read: it builds part and will not guess
            Path("calc.py").write_text("def fee(x):\\n    return 0\\n")
            tests = None
            reply = "Partial.\\nBLOCKED_INPUT: the config field list from issue 14\\nTEST_COMMAND: none"
        elif scenario in ("non-code-preexisting", "non-code-real-break"):
            Path("ProjectSettings/ProjectSettings.asset").write_text(
                "versionCode: broken\\n" if scenario == "non-code-real-break" and len(writes) == 1 else "versionCode: 2\\n"
            )
            Path("Assets/Plugins/Android/res.xml").write_text("<resources><item>2</item></resources>\\n")
            tests = None
            reply = "Done.\\nTEST_COMMAND: {PY} check_build.py"
        elif scenario == "heavy-build-verified":
            Path("ProjectSettings/ProjectSettings.asset").write_text("versionCode: 2\\n")
            tests = None
            reply = "Done.\\nTEST_COMMAND: {PY} build_release.py -projectPath ."
            # FAKE_BUILDS: what its first turns report instead, in order; it ran none of them
            if other := json.loads(os.environ.get("FAKE_BUILDS", "[]"))[len(writes) - 1:len(writes)]:
                reply = "Done.\\nTEST_COMMAND: " + other[0]
        elif scenario == "nested-ignored-dep":
            Path("calc.py").write_text("def fee(x):\\n    return 5 if x > 10 else 0\\n")
            tests = [
                "from pathlib import Path",
                "from calc import fee",
                "def test_fee_and_dep():",
                "    assert Path('Assets/Feel/dep.txt').read_text().strip() == 'paid-sdk'",
                "    assert fee(10) == 0 and fee(11) == 5",
            ]
        elif scenario == "claim-then-new":
            cond = "x <= 10" if len(writes) == 1 else "10 >= x"
            Path("calc.py").write_text(f"def clamp(x):\\n    if {{cond}}:\\n        return x\\n    return 10\\n")
            tests = ["from calc import clamp", "def test_edges():", "    assert clamp(3) == 3",
                     "    assert clamp(10) == 10", "    assert clamp(11) == 10"]
            if len(writes) > 1:
                reply += "\\nUNOBSERVABLE: calc.py:2 at x == 10 both branches return 10"
        elif scenario == "equivalent":
            Path("calc.py").write_text("def clamp(x):\\n    if x <= 10:\\n        return x\\n    return 10\\n")
            tests = ["from calc import clamp", "def test_edges():", "    assert clamp(3) == 3",
                     "    assert clamp(10) == 10", "    assert clamp(11) == 10"]
            if len(writes) > 1:
                reply += "\\nUNOBSERVABLE: calc.py:2 at x == 10 both branches return 10"
        else:
            Path("calc.py").write_text("def fee(x):\\n    if x <= 10:\\n        return 0\\n    return 5\\n")
            tests = ["from calc import fee", "def test_small():", "    assert fee(3) == 0"]
            if len(writes) > 1 or scenario in ("strong", "missing-runner"):
                tests += ["def test_edges():", "    assert fee(10) == 0", "    assert fee(11) == 5"]
        if tests and scenario != "code-only":
            Path("test_calc.py").write_text("\\n".join(tests) + "\\n")
        if os.environ.get("FAKE_COMMIT") and len(writes) == 1:  # the writer commits its own work
            os.system("git add -A && git -c user.name=w -c user.email=w@w commit -q -m 'writer commit'")
        if "stream-json" in args and "--verbose" in args:
            # What the writer's turn streams before its result: a plan, its steps, a read, an
            # edit and a failing test run.
            def say(*blocks):
                print(json.dumps(dict(type="assistant", message=dict(content=list(blocks)))))
            text = lambda t: dict(type="text", text=t)
            tool = lambda i, name, **kw: dict(type="tool_use", id=i, name=name, input=kw)
            if scenario == "missing-runner":
                say(tool("w1", "Write", file_path=os.getcwd() + "/calc.py"))
                say(tool("b1", "Bash", command=(
                    "set -o pipefail && {PY} -m pytest -q -p no:cacheprovider 2>&1 | tail -3"
                )))
                print(json.dumps(dict(type="user", message=dict(content=[dict(
                    type="tool_result", tool_use_id="b1", is_error=False,
                    content="2 passed in 0.01s")]))))
            elif scenario == "heavy-build-verified":
                say(tool("w1", "Write", file_path=os.getcwd() + "/ProjectSettings/ProjectSettings.asset"))
                build = f"{PY} build_release.py -projectPath {{os.getcwd()}}"
                cmd = os.environ.get(
                    "FAKE_BUILD_HISTORY", "set -o pipefail && {{build}} 2>&1 | tee /tmp/b.log"
                ).format(build=build)
                say(tool("b1", "Bash", command=cmd))
                print(json.dumps(dict(type="user", message=dict(content=[dict(
                    type="tool_result", tool_use_id="b1", is_error=False, content="Build succeeded")]))))
            else:
                say(text("1. Find the fee rule\\n2. Change calc.py\\n3. Run the tests"))
                say(text("Step 1: find the fee rule."), tool("r1", "Read", file_path="README.md"))
                say(text("Step 2: change calc.py."), tool("w1", "Write", file_path=os.getcwd() + "/calc.py"))
                say(text("Step 3: run the tests."), tool("b1", "Bash", command="python3 -m pytest -q"))
                print(json.dumps(dict(type="user", message=dict(content=[dict(
                    type="tool_result", tool_use_id="b1", is_error=True,
                    content="Exit code 1\\nFAILED test_calc.py::test_edges - assert 5 == 0\\n"
                            "1 failed, 1 passed in 0.01s")]))))
    else:
        review = os.environ.get("FAKE_REVIEW", "approve")
        nth = len([c for c in calls if c["role"] == "reviewer"])
        # FAKE_REPLIES: what each reviewer turn answers, in order: a reply, "fail" or "tool-used".
        scripted = json.loads(os.environ.get("FAKE_REPLIES", "[]"))[nth - 1:nth]
        if scripted and scripted[0] in ("fail", "tool-used"):
            review = scripted[0]
        tools = ["DUMMY"] if review == "tools-enabled" else []
        servers = [dict(name="DUMMY")] if review == "mcp-enabled" else []
        print(json.dumps(dict(type="system", subtype="init", tools=tools, mcp_servers=servers)))
        if review == "tool-used":
            print(json.dumps(dict(type="assistant", message=dict(content=[
                dict(type="tool_use", id="dummy", name="DUMMY", input={{}})]))))
        if calls[-1]["settings"].get("model") == "unavailable":
            print(json.dumps(dict(type="result", subtype="error_during_execution", is_error=True,
                                  result="model unavailable")))
            sys.exit(1)
        if review in ("fail", "signed-out"):
            print(json.dumps(dict(type="result", subtype="error_during_execution", is_error=True,
                                  result="login required" if review == "signed-out" else "overloaded")))
            sys.exit(1)
        # "remove", "risk" or "risk,remove": the n-th review raises one finding of the n-th kind;
        # "risk+remove": the first review raises both. Later reviews approve. FAKE_OWNERSHIP adds
        # that answer to every reply.
        rounds = review.split(",") if review in ("remove", "risk") or "," in review or "+" in review else []
        owner = os.environ.get("FAKE_OWNERSHIP")
        if scripted:
            reply = scripted[0]
        elif review == "correction-context":
            finding = dict(kind="risk", where="route.py:4",
                           problem="Selected state is dropped.",
                           fix="Preserve state using keep_state in helper.py:2 for template.astro:1.")
            findings = [finding] if nth == 1 or "+    return keep_state(value)" not in prompt else []
            unverified = [] if "<button data-selected={{option(value)}}>Apply</button>" in prompt else [
                "Could not verify the consumer at template.astro:1."
            ]
            reply = json.dumps(dict(verdict="REQUEST_CHANGES" if findings else "APPROVE",
                                    findings=findings, unverified=unverified))
        elif nth <= len(rounds):
            problems = dict(remove="`_is_small` is a single-use helper and the comment restates the code.",
                            risk="the fee is read once per item in a loop.")
            reply = json.dumps(dict(verdict="REQUEST_CHANGES", findings=[dict(
                kind=kind, where="calc.py:1", problem=problems[kind], fix="Inline it.")
                for kind in rounds[nth - 1].split("+")], **(dict(ownership=owner) if owner else {{}})))
        else:
            no_verdict = review == "garbage" or (review == "retry" and nth == 1)
            reply = "Looks fine to me." if no_verdict else json.dumps(
                dict(verdict="APPROVE", findings=[], **(dict(ownership=review) if review in ("owner", "coordination") else {{}})))
    print(json.dumps(dict(type="result", subtype="success", is_error=False, session_id=session, result=reply,
                          usage=dict(input_tokens=100, output_tokens=10, cache_read_input_tokens=1000,
                                     cache_creation_input_tokens=0))))
    print(json.dumps(dict(type="system", subtype="task_summary", detail=None)))
''')


@pytest.fixture
def repo(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    for argv in (
        ["init", "-q", "-b", "main"],
        ["config", "user.name", "t"],
        ["config", "user.email", "t@t"],
    ):
        subprocess.run(["git", *argv], cwd=repo, check=True)
    (repo / "README.md").write_text("calc\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "seed"], cwd=repo, check=True)
    fake = tmp_path / "claude"
    fake.write_text(FAKE)
    fake.chmod(0o755)
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude/settings.json").write_text(
        json.dumps(
            {
                "model": "opus",
                "effortLevel": "high",
                "permissions": {"defaultMode": "auto"},
                "hooks": {"Stop": []},
            }
        )
    )
    monkeypatch.setenv("FAKE_STATE", str(tmp_path / "calls.json"))
    monkeypatch.setenv("GH_TOKEN", "secret-token")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    return dict(repo=repo, fake=fake, home=home, calls=tmp_path / "calls.json")


def execute(r, **options):
    store = Store(r["repo"])
    task = store.create("Add clamp(x): values above 10 become 10.")
    run = Run(store, task, r["repo"], executable=str(r["fake"]), home=r["home"], **options)
    return store, task, run


def calls(r):
    return json.loads(r["calls"].read_text())


def test_surviving_mutants_go_back_to_the_same_writer_until_tests_kill_them(repo):
    store, task, run = execute(repo, use_mutants=True)
    result = run.execute()
    assert result["status"] == "approved" and result["rounds"] == 2
    assert result["mutants"]["killed"] == result["mutants"]["total"] > 0
    made = calls(repo)
    writers = [c for c in made if c["role"] == "writer"]
    # the correction resumed the writer's own session and named the surviving mutants
    assert (
        "--resume" in writers[1]["args"]
        and "x <= 10" in writers[1]["prompt"]
        and "still pass" in writers[1]["prompt"]
    )
    # the change stays in the developer's checkout, uncommitted; HEAD did not move
    status = subprocess.check_output(["git", "status", "--porcelain"], cwd=repo["repo"], text=True)
    assert (
        "calc.py" in status
        and result["head"]
        == subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=repo["repo"], text=True
        ).strip()
    )
    # the result is stored and is what `status` prints
    assert json.loads(store.get(task)["result"])["status"] == "approved"
    assert (store.folder(task) / "result.json").exists()
    assert "APPROVED" in compact(result) and "mutants killed" in compact(result)


def test_spawned_agents_get_least_privilege(repo):
    store, task, run = execute(repo)
    run.execute()
    for c in calls(repo):
        assert c["env_gh"] is None, "no GitHub token reaches an agent"
        sources = c["args"][c["args"].index("--setting-sources") + 1]
        if c["role"] == "writer":
            assert sources == "project,local"
        else:
            assert sources == "" and "--safe-mode" in c["args"]
            assert "--disable-slash-commands" in c["args"]
            assert c["args"][c["args"].index("--mcp-config") + 1] == '{"mcpServers":{}}'
        assert "--strict-mcp-config" in c["args"]
        assert set(c["settings"]) == {"model", "effortLevel", "permissions", "claudeMdExcludes"}, (
            "posture only, no hooks"
        )
        # the user's global instructions never reach an agent; the repository's own still do
        assert c["settings"]["claudeMdExcludes"] == [
            str(repo["home"] / ".claude/CLAUDE.md"),
            str(repo["home"] / ".claude/rules/**"),
        ]
        assert c["settings"]["permissions"]["defaultMode"] == "auto"
        if c["role"] == "writer":
            assert "Read(~/.ssh/**)" in c["settings"]["permissions"]["deny"]
            assert "Bash(git push:*)" in c["settings"]["permissions"]["deny"]
        else:
            assert "deny" not in c["settings"]["permissions"]
    reviewers = [c for c in calls(repo) if c["role"] == "reviewer"]
    assert reviewers and all(c["settings"]["effortLevel"] == "medium" for c in reviewers)
    # a different model reviews than the one that wrote
    assert {c["settings"]["model"] for c in reviewers} == {"fable"}
    assert {c["settings"]["model"] for c in calls(repo) if c["role"] == "writer"} == {"opus"}
    assert all("--resume" not in c["args"] for c in reviewers), "every review is a fresh session"


def test_a_good_first_change_needs_one_round(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store, task, run = execute(repo)
    result = run.execute()
    assert (
        result["status"] == "approved"
        and result["rounds"] == 1
        and len(result["usage"]["sessions"]) == 2
    )


def test_unobservable_mutant_claim_is_accepted_and_sent_to_the_reviewer(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "equivalent")
    store, task, run = execute(repo, use_mutants=True)
    result = run.execute()
    assert result["status"] == "approved" and result["rounds"] == 2
    assert result["unobservable_claims"] == [
        dict(
            path="calc.py",
            line=2,
            mutant="the comparison `x <= 10` uses Lt instead of LtE",
            reason="at x == 10 both branches return 10",
        )
    ]
    reviewers = [c for c in calls(repo) if c["role"] == "reviewer"]
    assert "unobservable: at x == 10" in reviewers[-1]["prompt"]


def test_writer_switching_branches_is_a_safety_stop(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "switch-branch")
    store, task, run = execute(repo)
    with pytest.raises(Stop) as stop:
        run.execute()
    assert stop.value.code == "checkout_moved" and stop.value.kind == "safety"


def test_a_writer_that_commits_its_work_is_still_reviewed_not_stopped(repo, monkeypatch):
    # #340: the commit moved HEAD, the run stopped with checkout_moved, and the rerun found nothing
    # left to review. A forward move on the same history is the writer's own work: review it.
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("FAKE_COMMIT", "1")
    store, task, run = execute(repo)
    result = run.execute()
    assert result["status"] == "approved"
    assert "calc.py" in result["files"] and result["review"] != "none"
    assert any(n["code"] == "writer_committed" for n in result["notes"])
    assert [c["role"] for c in calls(repo)].count("reviewer") >= 1
    assert "do not commit" in [c for c in calls(repo) if c["role"] == "writer"][0]["prompt"]


def test_a_test_command_with_a_placeholder_is_replaced_by_the_detected_one_not_run(
    repo, monkeypatch
):
    # #341: `<throwaway postgres url>` runs as a redirect and fails whatever the code does; the run
    # says so and checks with the detected command instead of sending the writer a false failure
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv(
        "FAKE_TEST_COMMAND", "DB=<throwaway postgres url> python3 -m pytest -q tests"
    )
    store, task, run = execute(repo)
    result = run.execute()
    notes = [n for n in result["notes"] if n["code"] == "test_command_placeholder"]
    assert notes and "<throwaway postgres url>" in notes[0]["detail"]
    assert result["tests"]["passed"] and "<throwaway" not in result["tests"]["command"]
    assert not any(n["code"] == "tests_failed" for n in result["notes"])
    assert result["status"] == "approved"


def test_a_head_that_moves_off_the_runs_history_is_still_a_safety_stop(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "reset-head")
    store, task, run = execute(repo)
    with pytest.raises(Stop) as stop:
        run.execute()
    assert stop.value.code == "checkout_moved"


def test_intake_records_only_harness_prompts_verbatim(repo, capsys, monkeypatch):
    from harness.core import viewer

    monkeypatch.setattr(viewer, "address", lambda task=None: None)
    prompt = '/myharness:harness Add clamp "x" $(rm -rf ~)\nsecond line'
    assert cli.intake(json.dumps(dict(prompt=prompt, cwd=str(repo["repo"]), session_id="s1"))) == 0
    out = json.loads(capsys.readouterr().out)
    store = Store(repo["repo"])
    task = store.latest("s1")
    assert task in out["hookSpecificOutput"]["additionalContext"]
    assert store.get(task)["spec"] == 'Add clamp "x" $(rm -rf ~)\nsecond line'
    assert cli.intake(json.dumps(dict(prompt="hello", cwd=str(repo["repo"])))) == 0
    assert cli.intake("not json") == 0, "a broken hook event never blocks the prompt"
    assert store.latest() == task


def test_amend_appends_clarified_answers(repo):
    store = Store(repo["repo"])
    task = store.create("Add clamp.")
    store.amend(task, "Q: upper bound? A: 10")
    assert store.get(task)["spec"].endswith(
        "Clarified with the developer:\nQ: upper bound? A: 10\n"
    )


def test_mutants_target_only_changed_non_test_code(repo):
    r = repo["repo"]
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=r, text=True).strip()
    (r / "store.py").write_text(
        textwrap.dedent("""\
        import threading
        lock = threading.Lock()
        items = {}
        def move(a, b, n):
            if n <= 0:
                raise ValueError(n)
            with lock:
                items[a] -= n
                items[b] += n
        """)
    )
    (r / "test_store.py").write_text("def test_x():\n    assert 1 <= 2\n")
    subprocess.run(["git", "add", "."], cwd=r, check=True)
    subprocess.run(["git", "commit", "-qm", "c"], cwd=r, check=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=r, text=True).strip()
    found = mutants.generate(r, base, head)
    assert {m.path for m in found} == {"store.py"}
    kinds = {m.kind for m in found}
    assert {"guard", "scope", "compare", "bound"} <= kinds
    scope = [m for m in found if m.kind == "scope" and "last statement" in m.description][0]
    assert "with lock:\n        items[a] -= n\n    items[b] += n" in scope.source


def test_uncommitted_work_present_before_the_run_is_not_part_of_the_change(repo):
    (repo["repo"] / "README.md").write_text("developer's own edit\n")
    (repo["repo"] / "notes.txt").write_text("untracked notes\n")
    store, task, run = execute(repo)
    result = run.execute()
    assert sorted(result["files"]) == ["calc.py", "test_calc.py"]
    reviewer = [c for c in calls(repo) if c["role"] == "reviewer"][0]
    assert (
        "notes.txt" not in reviewer["prompt"] and "developer's own edit" not in reviewer["prompt"]
    )
    assert (repo["repo"] / "README.md").read_text() == "developer's own edit\n", "left untouched"


def test_run_by_task_id_acts_on_the_tasks_repository_from_anywhere(
    repo, monkeypatch, tmp_path, capsys
):
    store = Store(repo["repo"])
    task = store.create("Add fee(x).")
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=elsewhere, check=True)
    monkeypatch.chdir(elsewhere)
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    code = cli.main(["run", task, "--executable", str(repo["fake"])])
    assert code == 0, capsys.readouterr()
    assert (repo["repo"] / "calc.py").exists() and not (elsewhere / "calc.py").exists()


def test_context_graph_feeds_both_roles_and_carries_findings_to_the_next_task(repo):
    store, first, run = execute(repo, use_mutants=True)
    result = run.execute()
    assert result["status"] == "approved" and result["rounds"] == 2
    reviewers = [c for c in calls(repo) if c["role"] == "reviewer"]
    # the reviewer sees the tests that exercise the changed code, from the graph
    assert "Inferred test candidates for the changed code:" in reviewers[0]["prompt"]
    assert "test_calc.py:2 test_small (new or changed)" in reviewers[0]["prompt"]
    assert result["context"]["reviewers"] and result["context"]["remembered"] >= 2
    assert (store.folder(first) / "context-reviewer1.md").exists()

    # the next task about the same code is told what the first run found and resolved
    later = store.create("Change fee so values above 20 cost 7.")
    Run(store, later, repo["repo"], executable=str(repo["fake"]), home=repo["home"]).execute()
    writer = [c for c in calls(repo) if c["role"] == "writer"][2]
    assert "--resume" not in writer["args"]
    prompt = writer["prompt"]
    assert prompt.startswith(
        "Change fee so values above 20 cost 7.\n\nExisting code related to this request. Use "
        "these before adding anything:\n## Repository context"
    )
    assert "calc.py:1 `def fee(x):`" in prompt
    assert f"[finding, mutants, resolved, task {first}] calc.py:2: the delivered tests" in prompt


def test_a_context_graph_failure_never_stops_a_run(repo, monkeypatch):
    from harness.core import context

    def broken(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(context, "writer_packet", broken)
    monkeypatch.setattr(context, "reviewer_packet", broken)
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store, task, run = execute(repo)
    result = run.execute()
    assert result["status"] == "approved"
    assert "context_unavailable" in {n["code"] for n in result["notes"]}
    writer = [c for c in calls(repo) if c["role"] == "writer"][0]
    assert "Repository context" not in writer["prompt"]


def test_no_context_runs_without_the_graph(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store = Store(repo["repo"])
    task = store.create("Add fee(x).")
    run = Run(
        store,
        task,
        repo["repo"],
        executable=str(repo["fake"]),
        home=repo["home"],
        use_context=False,
    )
    result = run.execute()
    assert result["context"] == dict(writer=None, reviewers=[], remembered=0)
    assert all("Repository context" not in c["prompt"] for c in calls(repo))


@pytest.mark.parametrize(
    "review, code",
    [
        ("fail", "reviewer_failed"),
        ("signed-out", "reviewer_failed"),
        ("garbage", "reviewer_unparsed"),
    ],
)
def test_an_unreviewed_change_is_reported_never_approved(repo, monkeypatch, review, code):
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("FAKE_REVIEW", review)
    store, task, run = execute(repo)
    result = run.execute()
    assert result["status"] == "needs_attention" and result["tests"]["passed"]
    assert result["rounds"] == 1, "a missing review is not sent to the writer as a finding"
    assert code in {n["code"] for n in result["notes"]}
    assert "APPROVED" not in compact(result)
    # a review that failed still records what the reviewer was given
    (stage,) = [s for s in result["stages"] if s["stage"] == "review"]
    assert stage["diff_chars"] > 0 and (stage["diff_truncated"], stage["diff_omitted"]) == (0, 0)


def test_a_repository_without_commits_stops_and_records_why(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    empty = tmp_path / "empty"
    empty.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=empty, check=True)
    store = Store(empty)
    task = store.create("Add fee(x).")
    with pytest.raises(Stop) as stop:
        Run(store, task, empty, executable="/nonexistent").execute()
    assert stop.value.code == "no_commits"
    stored = json.loads(store.get(task)["result"])
    assert stored["status"] == "stopped" and stored["stop"]["code"] == "no_commits"
    view = json.loads((store.folder(task) / "progress.view.json").read_text())
    assert view["final"] and view["t"] == stored["seconds"]


def test_an_unexpected_error_is_recorded_with_its_traceback(repo, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("generator bug")

    monkeypatch.setattr(mutants, "generate", broken)
    store, task, run = execute(repo, use_mutants=True)
    with pytest.raises(Stop) as stop:
        run.execute()
    assert stop.value.code == "internal_error" and "generator bug" in stop.value.detail
    assert "RuntimeError: generator bug" in (store.folder(task) / "error.txt").read_text()
    assert json.loads(store.get(task)["result"])["status"] == "stopped"


def test_a_failed_mutant_run_is_reported_never_approved(repo, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("no space left")

    monkeypatch.setattr(mutants, "run", broken)
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store, task, run = execute(repo, use_mutants=True)
    result = run.execute()
    assert result["status"] == "needs_attention" and result["mutants"] is None
    assert result["rounds"] == 1 and result["tests"]["passed"]
    assert "mutants_failed" in {n["code"] for n in result["notes"]}


def test_every_stop_the_core_raises_is_catalogued_and_every_entry_is_used():
    import re
    from pathlib import Path

    from harness.core import stops

    folder = Path(stops.__file__).parent
    source = "".join(p.read_text() for p in folder.glob("*.py") if p.name != "stops.py")
    raised = set(re.findall(r"Stop\(\s*\"(\w+)\"", source))
    assert raised <= set(stops.CATALOGUE), raised - set(stops.CATALOGUE)
    unused = {code for code in stops.CATALOGUE if f'"{code}"' not in source}
    assert not unused, f"catalogued but never raised: {unused}"


def test_an_agent_environment_cannot_push_or_use_stored_git_credentials(tmp_path):
    from harness.core.hosts import agent_env

    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "init", "-q", str(work)], check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "x",
        ],
        cwd=work,
        check=True,
    )
    subprocess.run(["git", "remote", "add", "origin", str(remote)], cwd=work, check=True)
    env = agent_env()
    # A local remote still takes a push: tests of git tooling push to bare repositories.
    push = subprocess.run(
        ["git", "push", "-q", "origin", "HEAD:main"], cwd=work, env=env, capture_output=True
    )
    assert push.returncode == 0, push.stderr
    assert "refs/heads/main" in subprocess.check_output(
        ["git", "ls-remote", str(remote)], text=True
    )
    # Every other remote form is rewritten to an address that cannot be reached.
    for url in (
        "https://github.com/o/r.git",
        "HTTPS://github.com/o/r.git",
        "ssh://git@host/r",
        "git@github.com:o/r.git",
        "alice@host:repo",
        "gh-alias:repo",
    ):
        subprocess.run(["git", "remote", "set-url", "origin", url], cwd=work, check=True)
        pushed_to = subprocess.check_output(
            ["git", "remote", "get-url", "--push", "origin"], cwd=work, env=env, text=True
        )
        assert pushed_to.startswith("harness-push-blocked:/"), pushed_to
        assert subprocess.run(
            ["git", "push", "origin", "HEAD:main"], cwd=work, env=env, capture_output=True
        ).returncode
    helpers = subprocess.check_output(
        ["git", "config", "--get-all", "credential.helper"], cwd=work, env=env, text=True
    ).split("\n")
    assert helpers[-2:] == ["", ""], "an empty helper last resets every stored credential helper"
    assert env["AWS_SHARED_CREDENTIALS_FILE"] == os.devnull and env["GH_CONFIG_DIR"] == os.devnull
    # Docker can mount any of the user's files: agents reach no daemon (not even Docker
    # Desktop's default socket) unless the developer opts in
    assert agent_env({"PATH": "/bin"})["DOCKER_HOST"].startswith("unix:///nonexistent/")


def test_a_claim_covers_only_the_mutant_it_answered(repo, monkeypatch):
    # Round 2 claims the round-1 survivor on calc.py:2 and rewrites that line; the rewritten
    # line's own survivor is new, so it is a finding and the next reviewer checks its claim.
    monkeypatch.setenv("FAKE_SCENARIO", "claim-then-new")
    store, task, run = execute(repo, use_mutants=True, rounds=3)
    result = run.execute()
    assert result["status"] == "approved" and result["rounds"] == 3
    assert {c["mutant"] for c in result["unobservable_claims"]} == {
        "the comparison `x <= 10` uses Lt instead of LtE",
        "the comparison `10 >= x` uses Gt instead of GtE",
    }
    writers = [c for c in calls(repo) if c["role"] == "writer"]
    assert "10 >= x" in writers[2]["prompt"], "the new survivor went back to the writer"
    reviewers = [c for c in calls(repo) if c["role"] == "reviewer"]
    assert (
        "(the comparison `10 >= x` uses Gt instead of GtE) is unobservable"
        in reviewers[2]["prompt"]
    )


def test_a_failed_correction_reports_the_last_checked_change(repo, monkeypatch):
    monkeypatch.setenv("FAKE_WRITER_FAIL_ON", "2")
    store, task, run = execute(repo, use_mutants=True)
    result = run.execute()
    assert result["status"] == "needs_attention"
    assert "correction_failed" in {n["code"] for n in result["notes"]}
    assert result["open_findings"] and "still pass" in result["open_findings"][0]
    assert result["tests"]["passed"], "round 1's checks are kept, not thrown away"
    assert result["solution"]["phase"] == "previous capture · correction failed"
    assert result["solution"]["round"] == 1


def test_a_run_started_in_a_subdirectory_captures_the_whole_repository(repo, monkeypatch, capsys):
    import io

    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    sub = repo["repo"] / "services" / "api"
    sub.mkdir(parents=True)
    (sub / "README.md").write_text("api\n")
    subprocess.run(["git", "add", "-A"], cwd=repo["repo"], check=True)
    subprocess.run(["git", "commit", "-qm", "sub"], cwd=repo["repo"], check=True)
    monkeypatch.chdir(sub)
    monkeypatch.setattr("sys.stdin", io.StringIO("Add fee(x)."))
    code = cli.main(["run", "--spec-file", "-", "--executable", str(repo["fake"])])
    out = capsys.readouterr().out
    assert code == 0, out
    task = Store(repo["repo"]).latest()
    result = json.loads(Store(repo["repo"]).get(task)["result"])
    assert set(result["files"]) == {"calc.py", "test_calc.py"}, "files at the top level"
    assert (repo["repo"] / "calc.py").exists() and not (sub / "calc.py").exists()


def test_record_gives_a_request_a_task_id_before_the_run_like_the_prompt_hook(
    repo, monkeypatch, capsys
):
    # #335: invoked by the model, the skill gets no task id from the hook; `record` gives one, so
    # the live view and the run are for a known task
    import io

    monkeypatch.chdir(repo["repo"])
    monkeypatch.setattr("sys.stdin", io.StringIO("Add fee(x).\n"))
    assert cli.main(["record"]) == 0
    out = capsys.readouterr().out.strip()
    store = Store(repo["repo"])
    task = store.latest()
    assert out == f"Harness recorded this request as task {task}."
    assert store.get(task)["spec"] == "Add fee(x)."
    assert cli.repository_of(task) == repo["repo"].resolve()  # `run <task>` finds it from anywhere
    monkeypatch.setattr("sys.stdin", io.StringIO("  \n"))
    assert cli.main(["record"]) != 0  # nothing to record
    assert store.latest() == task


def test_worktrees_share_the_store_but_not_their_latest_task(repo, tmp_path):
    other = tmp_path / "wt"
    subprocess.run(
        ["git", "worktree", "add", "-q", "-b", "other", str(other)], cwd=repo["repo"], check=True
    )
    main_store, wt_store = Store(repo["repo"]), Store(other)
    assert main_store.root == wt_store.root
    task = main_store.create("in the main checkout")
    assert main_store.latest() == task and wt_store.latest() is None


def test_mutants_dropped_because_the_command_rejects_reformatting_are_never_approved(
    repo, monkeypatch
):
    def dropped(*args, **kwargs):
        return dict(total=0, killed=0, survivors=[], findings=[], unreliable=["calc.py"], skipped=0)

    monkeypatch.setattr(mutants, "run", dropped)
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store, task, run = execute(repo, use_mutants=True)
    result = run.execute()
    assert result["status"] == "needs_attention" and result["tests"]["passed"]
    assert "mutants_unreliable" in {n["code"] for n in result["notes"]}
    # the writer is told why and how to fix it: a test command without the format check
    writers = [c for c in calls(repo) if c["role"] == "writer"]
    assert "Mutation testing could not check calc.py" in writers[1]["prompt"]


def test_running_a_finished_task_again_returns_its_record_until_it_is_amended(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store = Store(repo["repo"])
    task = store.create("Add clamp(x): values above 10 become 10.")
    argv = ["run", task, "--executable", str(repo["fake"]), "--repository", str(repo["repo"])]
    assert cli.main(argv) == 0
    first = json.loads((store.folder(task) / "result.json").read_text())
    writers = len(calls(repo))
    assert cli.main(argv) == 0
    assert len(calls(repo)) == writers, "a finished task never starts a second writer"
    assert json.loads((store.folder(task) / "result.json").read_text()) == first
    assert not (store.folder(task) / "worker.pid").exists(), "the worker removes its pid file"
    store.amend(task, "Values below 0 become 0 as well.")
    assert store.get(task)["status"] == "amended"
    cli.main(argv)
    assert len(calls(repo)) > writers, "an amended task runs again"


def test_a_stale_pid_file_naming_another_process_is_not_a_worker(repo, capsys):
    store = Store(repo["repo"])
    task = store.create("Add clamp(x).")
    (store.folder(task) / "worker.pid").write_text(str(os.getpid()))  # alive, but not a worker
    assert cli._worker(store, task) is None
    assert cli.wait_for(store, task, 5) == 3
    assert "not running and no result" in capsys.readouterr().err


DEFECT = "Fix the defect: CI fails because the state is not settled when the follow-up is lost."


def test_a_coordination_patch_goes_back_to_the_writer_until_the_owner_settles(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "flag")
    monkeypatch.setenv("FAKE_REVIEW", "coordination")
    store = Store(repo["repo"])
    task = store.create(DEFECT)
    result = Run(
        store, task, repo["repo"], executable=str(repo["fake"]), home=repo["home"]
    ).execute()
    writers = [c for c in calls(repo) if c["role"] == "writer"]
    reviewers = [c for c in calls(repo) if c["role"] == "reviewer"]
    assert "- ORDERS:" in writers[0]["prompt"] and "- OWNER:" in writers[0]["prompt"]
    # the first reviewer gets the evidence, the question and the writer's own analysis
    assert "## Coordination check" in reviewers[0]["prompt"]
    assert "new_key: server.py:2 `if body.get('settle_now'):`" in reviewers[0]["prompt"]
    assert "CHOICE: the client flag" in reviewers[0]["prompt"]
    assert '"ownership": "owner" | "coordination"' in reviewers[0]["prompt"]
    # the reviewer answered "coordination": the check goes back to the same writer, which is
    # asked for its updated analysis
    assert "Harness coordination check" in writers[1]["prompt"]
    # the prompt ends with the updated CHANGE block, then the test command last
    assert (
        writers[1]["prompt"]
        .rstrip()
        .endswith(
            "only the CHANGE block lines that differ for the change you now deliver (always "
            "`- CHANGE:`, and `- CHOICE:` when your choice changed), "
            "then an updated FLOW if useful, then the TEST_COMMAND line "
            "last, and no other summary."
        )
    )
    # the second change has no coordination left, so the reviewer is not asked again
    assert '"ownership"' not in reviewers[1]["prompt"]
    assert result["status"] == "approved" and result["rounds"] == 2
    assert result["coordination"]["suspected"] is False
    assert "the server settles on its own" in result["root_cause"]
    assert "coordination_patch" in {n["code"] for n in result["notes"]}
    later = store.create("Change how the server settles state.")
    from harness.core import context

    text, _ = context.writer_packet(store, repo["repo"], result["commit"], "server settles", later)
    assert "CHANGE block: CAUSE: the server waits for a follow-up" in text
    assert "OWNER: the server holds the state" in text
    assert "CHOICE: the server settles on its own" in text  # the analysis of the final change
    assert "Harness coordination check" in text  # the resolved finding is remembered too


@pytest.mark.parametrize("answer", ["owner", "approve"])
def test_the_detector_only_asks_the_reviewers_answer_decides(repo, monkeypatch, answer):
    # A suspected patch that the reviewer judges fine (or does not judge) is not sent back.
    monkeypatch.setenv("FAKE_SCENARIO", "flag")
    monkeypatch.setenv("FAKE_REVIEW", answer)
    store = Store(repo["repo"])
    task = store.create(DEFECT)
    result = Run(
        store, task, repo["repo"], executable=str(repo["fake"]), home=repo["home"]
    ).execute()
    assert result["status"] == "approved" and result["rounds"] == 1
    ownership = "owner" if answer == "owner" else None
    assert result["coordination"] == dict(suspected=True, keys=["settle_now"], ownership=ownership)
    assert "coordination_patch" in {n["code"] for n in result["notes"]}


@pytest.mark.parametrize("answer", ["approve", "coordination"])
def test_an_out_of_scope_fix_with_no_findings_still_ends_for_the_developer(
    repo, monkeypatch, answer
):
    # The review raises nothing to send. On "coordination" the reviewer confirms the patch, but the
    # detector's finding is withheld: the writer already named the owner-side fix, which lies
    # outside the request and is the developer's decision.
    monkeypatch.setenv("FAKE_SCENARIO", "flag-out-of-scope")
    monkeypatch.setenv("FAKE_REVIEW", answer)
    store = Store(repo["repo"])
    task = store.create(DEFECT)
    result = Run(
        store, task, repo["repo"], executable=str(repo["fake"]), home=repo["home"]
    ).execute()
    assert result["status"] == "needs_attention" and result["rounds"] == 1
    assert [c["role"] for c in calls(repo)].count("writer") == 1
    notes = {n["code"]: n for n in result["notes"]}
    assert (
        "owner_fix_outside_scope" in notes
        and "server should settle" in notes["owner_fix_outside_scope"]["detail"]
    )
    assert result["coordination"]["suspected"]
    assert result["coordination"]["ownership"] == (None if answer == "approve" else answer)
    assert not any("Harness coordination check" in f for f in result["open_findings"])


@pytest.mark.parametrize(
    "scenario, status", [("flag-out-of-scope", "approved"), ("flag-out-of-scope-kept", None)]
)
def test_a_risk_finding_is_sent_even_when_the_writer_named_an_out_of_scope_fix(
    repo, monkeypatch, scenario, status
):
    # Round 1 names an owner-side fix outside the request and the review raises a risk: the risk
    # still goes back to the writer. The proposal follows the writer's latest reply: dropped, the
    # run can end approved; still named, the developer decides.
    monkeypatch.setenv("FAKE_SCENARIO", scenario)
    monkeypatch.setenv("FAKE_REVIEW", "risk")
    store = Store(repo["repo"])
    task = store.create(DEFECT)
    result = Run(
        store, task, repo["repo"], executable=str(repo["fake"]), home=repo["home"]
    ).execute()
    writers = [c for c in calls(repo) if c["role"] == "writer"]
    assert len(writers) == 2 and [c["role"] for c in calls(repo)].count("reviewer") == 2
    assert "read once per item" in writers[1]["prompt"]
    # the reviewer judges a named gap against the writer's latest OUT_OF_SCOPE line, not without it
    reviewers = [c["prompt"] for c in calls(repo) if c["role"] == "reviewer"]
    heading = "## The writer's OUT_OF_SCOPE line\n"
    assert heading in reviewers[0] and "server should settle" in reviewers[0]
    assert (heading in reviewers[1]) is (status is None), "it follows the writer's latest reply"
    flat = " ".join(writers[1]["prompt"].split())
    assert (
        "For a finding that needs the change you named OUT_OF_SCOPE: if the request allows it, "
        "make it and drop that line; if not, repeat the line and do not coordinate around it."
    ) in flat
    assert result["open_findings"] == []
    notes = {n["code"]: n for n in result["notes"]}
    if status:
        # round 2 made the fix and dropped the line: approved, no note
        assert result["status"] == status and "owner_fix_outside_scope" not in notes
    else:
        # round 2 repeated the line: the developer decides
        assert result["status"] == "needs_attention"
        assert "server should settle" in notes["owner_fix_outside_scope"]["detail"]


def test_a_feature_request_never_gets_the_ordering_analysis(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store = Store(repo["repo"])
    # error cases, regression tests and concurrency make a feature spec, not a defect report
    task = store.create(
        "Add fee(x). Return 400 when validation fails; the order of arguments is fixed; add "
        "regression tests for concurrent calls."
    )
    result = Run(
        store, task, repo["repo"], executable=str(repo["fake"]), home=repo["home"]
    ).execute()
    prompt = calls(repo)[0]["prompt"]
    assert "- PLACE:" in prompt and "- ORDERS:" not in prompt and "OUT_OF_SCOPE" not in prompt
    assert not result["coordination"]["suspected"]


SLOP = (
    "code that does nothing",
    "new helper or layer where an existing one would do",
    "cases that cannot happen",
    "restate the code",
    "mirror the implementation",
    "files the change does not need",
)


def test_every_request_gets_the_cause_first_brief(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    (repo["repo"] / "calc.py").write_text("def fee(x):\n    return 0\n")
    subprocess.run(["git", "add", "."], cwd=repo["repo"], check=True)
    subprocess.run(["git", "commit", "-qm", "fee"], cwd=repo["repo"], check=True)
    store = Store(repo["repo"])
    task = store.create("Change fee so values above 10 cost 5.")
    Run(store, task, repo["repo"], executable=str(repo["fake"]), home=repo["home"]).execute()
    prompt = calls(repo)[0]["prompt"]
    # the context packet is framed as code to reuse
    assert "Use these before adding anything:\n## Repository context" in prompt
    assert "calc.py:1 `def fee(x):`" in prompt
    assert "\nCHANGE:\n" in prompt and "- PLACE:" in prompt and "- REUSE:" in prompt
    flat = " ".join(prompt.split())  # line breaks in the brief are layout
    for item in SLOP:
        assert item in flat, item
    assert "existing patterns and names" in flat  # maintainability
    assert "unless an existing pattern itself causes the defect" in flat
    assert "unrequested fallback or legacy paths, or superseded code left behind" in flat
    assert "untrusted input" in flat  # security
    assert "per item" in flat and "batch" in flat  # performance, scalability and billing
    assert "TEST_COMMAND:" in prompt
    assert "ORDERS" not in prompt and "OUT_OF_SCOPE" not in prompt
    # no packet, no framing line
    from harness.core.executor import brief

    assert "Use these before adding anything" not in brief("Add fee(x).", "", defect=False)


def test_an_ordering_defect_brief_adds_the_ordering_analysis():
    from harness.core.coordination import DEFECT as IS_DEFECT
    from harness.core.executor import brief

    assert IS_DEFECT.search(DEFECT)
    prompt = brief(DEFECT, "", defect=True)
    assert prompt.startswith(DEFECT + "\n")
    for field in ("- CAUSE:", "- OWNER:", "- ORDERS:", "- OPTIONS:", "- CHOICE:", "- CHANGE:"):
        assert field in prompt, field
    assert "invariant that must hold, and the assumption or mechanism breaking it" in prompt
    assert "- REUSE:" in prompt and "OUT_OF_SCOPE" in prompt and "- PLACE:" not in prompt
    # OUT_OF_SCOPE is for a change the request rules out, never for a risk the writer may fix
    flat = " ".join(prompt.split())
    assert (
        "If the request rules that fix out (another service or repository, an API or interface "
        "it says to keep, files it may not change), do not coordinate around it" in flat
    )
    assert "A risk you can name in code you may change is yours to fix in this change" in flat
    # the chosen fix leaves nothing broken that the writer may change (#313)
    assert "fix what it would still leave of this defect in code you may change" in flat
    assert (
        "End your reply with only this block, then the test command, and no other summary" in flat
    )
    # one analysis, not a CHANGE block and a ROOT CAUSE block
    assert [line for line in prompt.splitlines() if line.strip() == "CHANGE:"] == ["CHANGE:"]
    assert "ROOT CAUSE" not in prompt
    # the defect brief keeps every rule of the feature brief
    for item in SLOP + ("existing patterns and names", "untrusted input", "per item"):
        assert item in flat, item


ORDER_DEFECTS = (
    "CI fails: the webhook was intermittent; the test pins the order that fails.",
    "Fix the bug: when the provider retries a delivery, the order is charged twice.",
    "Bug: two users saving at the same time overwrite each other.",
    "The worker sometimes deadlocks when two jobs update one row in parallel.",
    "Fix the double-charge on resubmit: the handler is not idempotent.",
    "Events arrive in the wrong order and the status is broken.",
)
PLAIN_DEFECTS = (
    "Fix: the product cache returns stale prices after an update.",
    "Bug: the order total is wrong when a coupon applies.",
    "CI fails: after set_price succeeds, get_product returns the previous price.",
)


@pytest.mark.parametrize("request_text", ORDER_DEFECTS)
def test_a_defect_about_order_or_timing_gets_the_ordering_analysis(request_text):
    from harness.core.coordination import DEFECT as IS_DEFECT
    from harness.core.executor import brief

    assert IS_DEFECT.search(request_text)
    prompt = brief(request_text, "", defect=True)
    for field in ("- ORDERS:", "- OPTIONS:", "- CHOICE:"):
        assert field in prompt, field
    flat = " ".join(prompt.split())
    assert "test a follow-up message that never arrives" in flat
    # a duplicate handled at the same moment, not only one after the other
    assert "twice (one after the other or at the same time)" in flat


@pytest.mark.parametrize("request_text", PLAIN_DEFECTS)
def test_a_defect_without_order_or_timing_gets_no_ordering_analysis(request_text):
    # asked of a wrong value with no order, timing or retry in it, the ordering analysis invents
    # a race, and the writer adds a lock the defect does not need
    from harness.core.coordination import DEFECT as IS_DEFECT
    from harness.core.executor import brief

    assert IS_DEFECT.search(request_text)
    prompt = brief(request_text, "", defect=True)
    for field in ("- ORDERS:", "- OPTIONS:", "- CHOICE:", "never arrives"):
        assert field not in prompt, field
    assert "- CAUSE:" in prompt and "- OWNER:" in prompt and "- CHANGE:" in prompt
    flat = " ".join(prompt.split())
    assert "Prefer the owner-side fix. If the request rules that fix out" in flat
    assert "A risk you can name in code you may change is yours to fix in this change" in flat


# The wording measured in #404, as the writer reads it (line breaks in the brief are layout).
PLACES_RULE = (
    "When the request states a rule that must hold wherever something is kept or shown "
    "(everything, every place, whatever shape, existing data), the smallest change is the "
    "smallest one under which the rule holds at every such place: a place or a case left out is "
    "unfinished, not smaller. Before your first edit, list each place the rule reaches (every "
    "store, field and format that holds or carries it, copies included, and what earlier versions "
    "wrote if existing data must keep working) and what the rule requires there. Leave a place "
    "out only where the request, or a document it names, says so in its own words. Handling older "
    "data that the request says must keep working is requested, not a legacy path. For such a "
    "rule, test each kind of place, not the rule once, and test with what is most likely to break "
    "it: data your own code did not write, values that contain one another, and entries that "
    "belong to someone else."
)
PLACES_FIELD = (
    "For a rule over many places, add `- PLACES:` with each place the rule reaches and how the "
    "change meets it there, then each place you left out and the sentence that says it may be."
)


@pytest.mark.parametrize(
    "request_text, defect",
    [("Add clamp(x).", False), ("Fix the defect: fee(11) returns 0.", True), (DEFECT, True)],
)
def test_every_brief_says_a_rule_over_many_places_is_not_smaller_with_places_left_out(
    request_text, defect
):
    from harness.core.executor import brief

    flat = " ".join(brief(request_text, "", defect=defect).split())
    # the rule sits with the smallest-change rules, so "smallest" is read with it
    assert (
        flat.index("edits to files the change does not need.")
        < flat.index(PLACES_RULE)
        < flat.index("Follow the code's existing patterns")
    )
    # and the list of places is a field of the CHANGE block, after the fields every change has
    assert (
        flat.index("- REUSE: the existing code it uses instead of adding")
        < flat.index(PLACES_FIELD)
        < flat.index("For a meaningful branch")
    )


def test_a_reply_without_a_change_block_still_runs(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "strong")  # the fake writer gives no CHANGE block
    store, task, run = execute(repo)
    result = run.execute()
    assert result["status"] == "approved" and result["rounds"] == 1
    assert result["root_cause"] is None


@pytest.mark.parametrize(
    "reply, expected, outside",
    [
        (
            "CHANGE:\n- **OWNER:** the profile\n  service\n1. CHOICE: owner-side\n"
            "- **REUSE**: `upload()`\nOUT_OF_SCOPE: none\nTEST_COMMAND: pytest",
            "OWNER: the profile service\nREUSE: `upload()`\nCHOICE: owner-side",
            None,
        ),
        (
            "**CHANGE:**\n- **ORDERS**: either order\n* CAUSE: the upload retries\n"
            "- REUSE: `upload()`\n- **CHANGE:** settle in the profile\n- PLACE: profile.py\n"
            "  owner\n- OPTIONS: owner or flag\nTEST_COMMAND: pytest",
            "CAUSE: the upload retries\nPLACE: profile.py owner\nCHANGE: settle in the profile\n"
            "REUSE: `upload()`\nORDERS: either order\nOPTIONS: owner or flag",
            None,
        ),
        ("- **REUSE:** _quantity", "REUSE: _quantity", None),
        (
            "OWNER: web\nCHOICE: flag\n- OUT_OF_SCOPE: the profile settles",
            None,
            "the profile settles",
        ),
        ("**OUT_OF_SCOPE:** move it to Profile", "", "move it to Profile"),
        ("OUT_OF_SCOPE: N/A (the fix is in scope)", "", None),
        ("OUT_OF_SCOPE: Not applicable; the fix is in scope", "", None),
        ("OUT_OF_SCOPE: `none`", "", None),
        ("OUT_OF_SCOPE: No - the profile must settle", "", "No - the profile must settle"),
        ("OUT_OF_SCOPE: done, the claim is now part of this change", "", None),
        ("OUT_OF_SCOPE: Fixed in this change.", "", None),
        ("OUT_OF_SCOPE: resolved", "", None),
        ("Owner: the team\nchoice: later", "", None),
        ("Done, no analysis.", "", None),
    ],
)
def test_the_change_block_is_read_in_any_markdown(reply, expected, outside):
    from harness.core.executor import analysis, out_of_scope

    if expected is not None:
        assert analysis(reply) == expected
    assert out_of_scope(reply) == outside


@pytest.mark.parametrize(
    "places, kept",
    [
        (  # the layout that lost the list in #404: a bare label, then nested bullets
            "- PLACES:\n  - users table: row deleted\n  - audit log: entries rewritten",
            "- users table: row deleted - audit log: entries rewritten",
        ),
        (
            "- PLACES: users table: row deleted; audit log: entries rewritten",
            "users table: row deleted; audit log: entries rewritten",
        ),
        (
            "3. PLACES:\n   1. users table: row deleted\n   2. audit log: entries rewritten",
            "1. users table: row deleted 2. audit log: entries rewritten",
        ),
        (
            "**PLACES:**\n- **users table**: row deleted\n- **audit log**: entries rewritten",
            "- users table: row deleted - audit log: entries rewritten",
        ),
        (
            "* __PLACES__:\n\t* users table: row deleted\n\t  in one statement",
            "* users table: row deleted in one statement",
        ),
    ],
)
def test_a_value_that_starts_below_its_label_is_kept_with_its_items(places, kept):
    from harness.core.executor import analysis

    reply = f"CHANGE:\n- OWNER: the store\n{places}\n- REUSE: `erase()`\n1. CHOICE: owner-side"
    assert analysis(reply + "\nTEST_COMMAND: pytest") == (
        f"OWNER: the store\nREUSE: `erase()`\nCHOICE: owner-side\nPLACES: {kept}"
    )
    # any field may be written this way, not only the list of places
    assert analysis(reply.replace("PLACES", "OPTIONS")).endswith(f"\nOPTIONS: {kept}")


def test_a_nested_item_that_starts_with_a_field_name_stays_in_its_field():
    from harness.core.executor import analysis

    block = (
        "CHANGE:\n- OWNER: the store\n- CHANGE: erase in each store\n- PLACES:\n"
        "  - CHANGE: the change log, entries rewritten\n  - OWNER: the owner column, cleared\n"
        "- REUSE: `erase()`"
    )
    # nesting decides: indented deeper than `- PLACES:`, the two lines are its items
    assert analysis(block) == (
        "OWNER: the store\nCHANGE: erase in each store\nREUSE: `erase()`\n"
        "PLACES: - CHANGE: the change log, entries rewritten - OWNER: the owner column, cleared"
    )
    # written at the block's own indent, a line that starts with a field name is that field
    assert analysis(block.replace("\n  - ", "\n- ")) == (
        "OWNER: the owner column, cleared\nCHANGE: the change log, entries rewritten\n"
        "REUSE: `erase()`"
    )
    # except under `CHANGE:`, the header's name: the block's fields may be nested below it
    for header in ("- CHANGE:", "CHANGE: the erasure"):
        nested = analysis(f"{header}\n  - CAUSE: a copy is kept\n  - OWNER: the store")
        assert nested.startswith("CAUSE: a copy is kept\nOWNER: the store")


def test_a_value_below_its_label_keeps_the_older_rules_of_the_block():
    from harness.core import review
    from harness.core.executor import analysis

    # a bare `CHANGE:` header is not a value, and neither is prose under it or an empty list
    assert analysis("CHANGE:\n- CAUSE: a copy is kept") == "CAUSE: a copy is kept"
    assert analysis("CHANGE:\nHere is what I did.\n- OWNER: the store") == "OWNER: the store"
    assert analysis("- PLACES:\n- OWNER: the store\n- PLACES:") == "OWNER: the store"
    # a field stops at the next field label, the lines that follow the block, or a blank line
    for end in ("- REUSE: `erase()`", "OUT_OF_SCOPE: the archive", "  BLOCKED_INPUT: the schema"):
        reply = f"- OWNER: the store\n- PLACES:\n  - users table: row deleted\n{end}"
        assert "PLACES: - users table: row deleted" in analysis(reply).splitlines(), end
    for end in ("TEST_COMMAND: pytest", 'FLOW: {"kind":"branch"}', ""):
        reply = f"- OWNER: the store\n- PLACES:\n  - users table: row deleted\n{end}\n  - x"
        assert analysis(reply) == "OWNER: the store\nPLACES: - users table: row deleted", end
    # one matched field alone is not a CHANGE block, however many lines it has
    alone = analysis("PLACES:\n- users table: row deleted\n- audit log: entries rewritten")
    assert alone == "PLACES: - users table: row deleted - audit log: entries rewritten"
    assert not review.has_change_block(alone)
    assert review.packet("Erase a person.", "diff", analysis=alone).count("no CHANGE block") == 1


def test_a_stopped_task_runs_again_without_an_amendment(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("FAKE_WRITER_FAIL_ON", "1")
    store = Store(repo["repo"])
    task = store.create("Add clamp(x): values above 10 become 10.")
    argv = ["run", task, "--executable", str(repo["fake"]), "--repository", str(repo["repo"])]
    assert cli.main(argv) == 3 and store.get(task)["status"] == "stopped"
    monkeypatch.setenv("FAKE_WRITER_FAIL_ON", "0")
    assert cli.main(argv) == 0
    assert "Clarified with the developer" not in store.get(task)["spec"]


def test_docker_reaches_agents_only_when_the_developer_opts_in(monkeypatch):
    from harness.core import hosts

    monkeypatch.setattr(hosts, "_docker_endpoint", lambda: "unix:///Users/me/.colima/docker.sock")
    opted = hosts.agent_env({"PATH": "/bin", hosts.DOCKER_OPT_IN: "1"})
    assert opted["DOCKER_HOST"] == "unix:///Users/me/.colima/docker.sock"
    assert hosts.DOCKER_OPT_IN not in opted  # the flag itself is not passed on
    assert hosts.agent_env({"PATH": "/bin"})["DOCKER_HOST"] != opted["DOCKER_HOST"]


def test_docker_opt_in_without_a_discovered_endpoint_leaves_docker_host_unset(monkeypatch):
    from harness.core import hosts

    monkeypatch.setattr(hosts, "_docker_endpoint", lambda: None)
    env = hosts.agent_env({"PATH": "/bin", hosts.DOCKER_OPT_IN: "1"})
    assert "DOCKER_HOST" not in env


# -- the lean loop: the run's own budget, one cut round, opt-in mutants -------------------------
def clock(monkeypatch, run, write=0.0, review=0.0):
    """Run `run` on a clock that moves only while the writer writes (`write` s per turn) and while
    a review runs (`review` s each); otherwise frozen, so the machine's speed never decides."""
    from types import SimpleNamespace

    from harness.core import executor

    now = [1000.0]
    monkeypatch.setattr(executor, "time", SimpleNamespace(monotonic=lambda: now[0]))
    send, reviewed = run.writer.send, run.review

    def timed_send(prompt, **kwargs):
        reply = send(prompt, **kwargs)
        now[0] += write
        return reply

    def timed_review(*args, **kwargs):
        verdict = reviewed(*args, **kwargs)
        now[0] += review
        return verdict

    monkeypatch.setattr(run.writer, "send", timed_send)
    monkeypatch.setattr(run, "review", timed_review)


def added_source_lines(r, base, commit):
    out = subprocess.check_output(
        ["git", "diff", "--numstat", base, commit, "--", "calc.py"], cwd=r["repo"], text=True
    )
    return int(out.split()[0])


def test_a_removal_round_makes_the_change_smaller_without_a_second_review(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "bloated")
    monkeypatch.setenv("FAKE_REVIEW", "remove")
    store, task, run = execute(repo)
    clock(monkeypatch, run)  # the writer takes 0 s: the budget never divides by it
    result = run.execute()
    assert result["status"] == "approved" and result["rounds"] == 2
    assert [c["role"] for c in calls(repo)].count("reviewer") == 1, "no second review"
    assert result["removal_candidates"] == [] and result["restore"] is None
    assert result["open_findings"] == []
    round_1 = f"refs/myharness/{task}/round-1"
    assert added_source_lines(repo, result["base"], result["commit"]) < added_source_lines(
        repo, result["base"], round_1
    )
    writers = [c for c in calls(repo) if c["role"] == "writer"]
    assert "add nothing else" in writers[1]["prompt"]
    assert "`_is_small` is a single-use helper" in writers[1]["prompt"]
    # the writer gave no CHANGE block, so it is asked only for the test command
    assert "CHANGE block" not in writers[1]["prompt"]
    assert writers[1]["prompt"].rstrip().endswith("TEST_COMMAND line.")
    assert "APPROVED" in compact(result)


def test_a_cause_finding_gets_a_second_review(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "flag")
    monkeypatch.setenv("FAKE_REVIEW", "coordination")
    store = Store(repo["repo"])
    task = store.create(DEFECT)
    run = Run(store, task, repo["repo"], executable=str(repo["fake"]), home=repo["home"])
    result = run.execute()
    assert result["status"] == "approved" and result["rounds"] == 2
    assert [c["role"] for c in calls(repo)].count("reviewer") == 2
    writers = [c for c in calls(repo) if c["role"] == "writer"]
    assert "add nothing else" not in writers[1]["prompt"]


def test_a_risk_finding_gets_its_correction_round_and_a_re_review(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("FAKE_REVIEW", "risk")
    store, task, run = execute(repo)
    result = run.execute()
    assert result["status"] == "approved" and result["rounds"] == 2
    reviewers = [c for c in calls(repo) if c["role"] == "reviewer"]
    assert len(reviewers) == 2
    assert "read once per item" in reviewers[1]["prompt"], "the re-review checks the finding"
    assert "Current code near the prior findings and correction:" in reviewers[1]["prompt"]
    assert "1 def fee(x):\n2     if x <= 10:" in reviewers[1]["prompt"]
    # the re-review asks about the finding and the correction's own diff, not the whole change
    assert "\n1. Cause" in reviewers[0]["prompt"] and "re-review" not in reviewers[0]["prompt"]
    assert "re-review of a correction" in reviewers[1]["prompt"]
    # this writer's correction rewrote the files unchanged: the re-review is told so
    assert (
        "## The correction (diff since the reviewed change)\nThe correction changed no file."
        in reviewers[1]["prompt"]
    )
    assert "\n1. Cause" not in reviewers[1]["prompt"]
    assert "cut_skipped" not in {n["code"] for n in result["notes"]}
    writers = [c for c in calls(repo) if c["role"] == "writer"]
    assert "OUT_OF_SCOPE" not in writers[1]["prompt"], "no out-of-scope line without a proposal"


def test_a_nested_list_of_places_reaches_the_reviewer_and_the_receipt(repo, monkeypatch):
    # #404: the writer lists the places as bullets under a bare `- PLACES:`, and the correction
    # restates CHANGE only.
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("FAKE_REVIEW", "risk")
    first = (
        "CHANGE:\n- PLACE: calc.py\n- OWNER: fee\n- CHANGE: one rule in fee\n- PLACES:\n"
        "  - calc.py `fee`: values above 10 cost 5\n"
        '  - CHANGE: the change log is left out ("the log keeps what was charged")\n'
        "- REUSE: none"
    )
    monkeypatch.setenv("FAKE_CHANGE", json.dumps([first, "- CHANGE: the fee is read once"]))
    store, task, run = execute(repo)
    result = run.execute()
    assert result["status"] == "approved" and result["rounds"] == 2
    writers = [c for c in calls(repo) if c["role"] == "writer"]
    assert PLACES_RULE in " ".join(writers[0]["prompt"].split())
    assert PLACES_FIELD in " ".join(writers[0]["prompt"].split())
    places = (
        "PLACES: - calc.py `fee`: values above 10 cost 5 - CHANGE: the change log is left out "
        '("the log keeps what was charged")'
    )

    def block(prompt):
        return prompt.split("## The writer's CHANGE block\n<harness-data>\n")[1].split("\n</")[0]

    reviewers = [c for c in calls(repo) if c["role"] == "reviewer"]
    assert block(reviewers[0]["prompt"]) == (
        f"PLACE: calc.py\nOWNER: fee\nCHANGE: one rule in fee\nREUSE: none\n{places}"
    )
    # the correction did not restate the places: the re-review and the receipt still hold them
    after = f"PLACE: calc.py\nOWNER: fee\nCHANGE: the fee is read once\nREUSE: none\n{places}"
    assert block(reviewers[1]["prompt"]) == after
    assert result["root_cause"] == after
    assert json.loads((store.folder(task) / "result.json").read_text())["root_cause"] == after


def test_a_change_whose_first_review_gave_no_answer_gets_the_full_review(repo, monkeypatch):
    # The first review is unreadable while the mutants send findings: the next review is the first
    # one that answers, so it asks all four questions about the whole change.
    monkeypatch.setenv("FAKE_SCENARIO", "weak-then-strong")
    monkeypatch.setenv("FAKE_REVIEW", "garbage")
    store, task, run = execute(repo, use_mutants=True)
    result = run.execute()
    asked = [c["prompt"] for c in calls(repo) if c["role"] == "reviewer"]
    # each unreadable reply is asked once more, with the same prompt, before it counts as unread
    assert (
        result["rounds"] == 2 and len(asked) == 4 and asked[0] == asked[1] and asked[2] == asked[3]
    )
    reviewers = asked[::2]
    assert "\n1. Cause" in reviewers[1] and "re-review" not in reviewers[1]
    assert "## The correction" not in reviewers[1]
    assert result["status"] != "approved", "an unread review never approves"


def test_a_re_review_gets_the_correction_diff(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "weak-then-strong")
    monkeypatch.setenv("FAKE_REVIEW", "risk")
    store, task, run = execute(repo)
    result = run.execute()
    assert result["rounds"] == 2
    second = [c["prompt"] for c in calls(repo) if c["role"] == "reviewer"][1]
    delta = second.split("## The correction (diff since the reviewed change)\n", 1)[1]
    delta = delta.split("\n\nThis is a re-review", 1)[0]
    # only what round 2 changed: the edge tests it added, not round 1's whole change
    assert "+    assert fee(11) == 5" in delta and "+def fee(x):" not in delta
    assert "this diff decides" in second, "unrestated CHANGE lines are marked as older"


@pytest.mark.parametrize("partial", [False, True])
def test_correction_reviewer_sees_current_helper_and_unchanged_consumer(repo, monkeypatch, partial):
    root = repo["repo"]
    (root / "route.py").write_text(
        "from helper import keep_state\n\ndef option(value):\n    return {'selected': False}\n"
    )
    (root / "helper.py").write_text("def keep_state(value):\n    return dict(value)\n")
    template = "<button data-selected={option(value)}>Apply</button>"
    (root / "template.astro").write_text(template + "\n")
    (root / "unrelated.astro").write_text("<button>Cancel</button>\n")
    (root / "test_route.py").write_text(
        "from route import option\n\ndef test_empty_option():\n    assert option({}) == {}\n"
    )
    capture.git(root, "add", "-A")
    capture.git(root, "commit", "-qm", "consumer and helpers")
    if partial:
        review_diff_batches = capture.review_diff_batches

        def first_review_truncated(*args, **named):
            reviewed = any(c["role"] == "reviewer" for c in calls(repo))
            return review_diff_batches(*args, limit=60_000 if reviewed else 170, **named)

        monkeypatch.setattr(capture, "review_diff_batches", first_review_truncated)
    monkeypatch.setenv("FAKE_SCENARIO", "correction-context")
    monkeypatch.setenv("FAKE_REVIEW", "correction-context")
    _, _, run = execute(repo)
    result = run.execute()
    assert result["rounds"] == 2 and result["status"] == "approved"
    roles = ["writer", "reviewer", "reviewer", "writer", "reviewer"]
    assert [c["role"] for c in calls(repo)] == roles
    first, evidence, second = [c["prompt"] for c in calls(repo) if c["role"] == "reviewer"]
    assert template not in first
    assert f"template.astro:1-1\n```\n1 {template}" in evidence, "served in the first review (#377)"
    assert ("## Diff\n" in second) is partial
    assert ("## Whole change summary\n" in second) is not partial
    assert "reviewed in batches" not in second, "one packet holds the whole correction"
    assert ("-    return {'selected': False}" in second) is partial
    assert "-    return keep_state({})\n+    return keep_state(value)" in second
    assert "route.py:3-4\n```\n3 def option(value):\n4     return keep_state(value)" in second
    assert "helper.py:1-2\n```\n1 def keep_state(value):\n2     return dict(value)" in second
    assert f"template.astro:1-1\n```\n1 {template}" in second
    assert second.count("return dict(value)") == 1
    assert "<button>Cancel</button>" not in second
    assert ("review_partial" in {n["code"] for n in result["notes"]}) is partial
    initial, correction = result["context"]["reviewers"]
    assert (
        initial["recheck_chars"] == 0 < correction["recheck_chars"] <= context.REVIEWER_BUDGET * 0.4
    )
    assert correction["chars"] <= context.REVIEWER_BUDGET
    reviews = [stage for stage in result["stages"] if stage["stage"] == "review"]
    assert [stage["unverified"] for stage in reviews] == [0, 0]
    assert [stage["repeated"] for stage in reviews] == [0, 0]


@pytest.mark.parametrize(
    "reviews, status, candidates",
    [("risk,remove", "approved", 1), ("risk,risk", "needs_attention", 0)],
)
def test_the_last_re_review_lists_removals_but_reports_a_risk(
    repo, monkeypatch, reviews, status, candidates
):
    # No round is left after the re-review: removals alone are listed and the change approved; a
    # risk still needs attention.
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("FAKE_REVIEW", reviews)
    store, task, run = execute(repo)
    clock(monkeypatch, run)
    result = run.execute()
    assert result["rounds"] == 2 and [c["role"] for c in calls(repo)].count("reviewer") == 2
    assert result["status"] == status
    assert len(result["removal_candidates"]) == candidates
    codes = {n["code"] for n in result["notes"]}
    if candidates:
        assert "cut_skipped" in codes and "rounds_exhausted" not in codes
        assert result["open_findings"] == []
    else:
        assert "rounds_exhausted" in codes and "cut_skipped" not in codes
        assert "read once per item" in result["open_findings"][0]


def numstat(r, base, commit):
    """(non-test lines added, non-test lines removed, test lines added) by `git diff --numstat`."""
    out = subprocess.check_output(
        ["git", "diff", "--numstat", "--no-renames", base, commit], cwd=r["repo"], text=True
    )
    totals = [0, 0, 0]
    for row in out.splitlines():
        added, removed, path = row.split("\t")
        if "test" in path:
            totals[2] += int(added)
        else:
            totals[0] += int(added)
            totals[1] += int(removed)
    return tuple(totals)


def test_the_result_reports_the_change_size(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "bloated")
    monkeypatch.setenv("FAKE_REVIEW", "remove")
    store, task, run = execute(repo)
    clock(monkeypatch, run)
    result = run.execute()
    size = result["size"]
    assert result["status"] == "approved" and result["rounds"] == 2
    # round 1 adds a single-use helper; the cut removes it, so fewer candidates remain
    assert size["candidates_before"] > size["candidates_after"]
    added, removed, test_added = numstat(repo, result["base"], result["commit"])
    assert (size["added"], size["removed"], size["test_added"]) == (added, removed, test_added)
    assert size["added"] == 4 and size["test_added"] == 5
    assert size["files"] == len(result["files"]) == 2
    # calc.py is the one new non-test file; only `fee` is left of the new symbols
    assert size["new_files"] == 1 and size["new_symbols"] == 1
    assert f"+{added}/-{removed} lines" in compact(result)
    assert json.loads((store.folder(task) / "result.json").read_text())["size"] == size


def test_a_single_round_has_the_same_candidates_before_and_after(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store, task, run = execute(repo)
    result = run.execute()
    size = result["size"]
    assert result["rounds"] == 1
    assert size["candidates_before"] == size["candidates_after"] is not None


def test_a_binary_file_counts_no_lines(repo):
    store, task, run = execute(repo)
    r = repo["repo"]
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=r, text=True).strip()
    (r / "logo.png").write_bytes(b"\x89PNG\x00\x01\x02" * 50)
    (r / "app.py").write_text("x = 1\ny = 2\n")
    subprocess.run(["git", "add", "-A"], cwd=r, check=True)
    subprocess.run(["git", "commit", "-qm", "binary"], cwd=r, check=True)
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=r, text=True).strip()
    size = run.size(base, commit)
    assert (size["added"], size["removed"], size["files"]) == (2, 0, 2)


def test_a_size_that_cannot_be_measured_never_fails_the_run(repo, monkeypatch):
    def broken(self, base, commit):
        raise subprocess.CalledProcessError(128, ["git", "diff"], stderr="bad object")

    monkeypatch.setattr(Run, "size", broken)
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store, task, run = execute(repo)
    result = run.execute()
    assert result["status"] == "approved" and result["size"] is None
    notes = [n for n in result["notes"] if n["code"] == "check_unavailable"]
    assert [n["detail"].split(":")[0] for n in notes] == ["size"]
    assert "lines" not in compact(result).split("\n")[0]


def test_cuts_are_remembered_for_the_next_task(repo, monkeypatch):
    import re

    from harness.core import context

    monkeypatch.setenv("FAKE_SCENARIO", "bloated")
    monkeypatch.setenv("FAKE_REVIEW", "remove")
    store, task, run = execute(repo)
    clock(monkeypatch, run)
    result = run.execute()
    assert result["status"] == "approved" and result["removal_candidates"] == []
    later = store.create("Change fee for small values.")
    text, _ = context.writer_packet(store, repo["repo"], result["commit"], "fee small", later)
    # the cut was made, so the next task learns it as resolved, with the finding's kind
    assert re.search(
        rf"\[finding, reviewer, resolved, task {task}\] remove: calc\.py:1: "
        r"`_is_small` is a single-use helper",
        text,
    ), text


def test_a_removal_round_that_breaks_the_suite_ends_cut_failed_with_a_restore_command(
    repo, monkeypatch
):
    monkeypatch.setenv("FAKE_SCENARIO", "bloated-break")
    monkeypatch.setenv("FAKE_REVIEW", "remove")
    store, task, run = execute(repo)
    clock(monkeypatch, run)
    result = run.execute()
    assert result["status"] == "needs_attention" and result["rounds"] == 2
    assert not result["tests"]["passed"]
    assert "cut_failed" in {n["code"] for n in result["notes"]}
    assert result["restore"]["to"] == "the last passing change"
    assert f"refs/myharness/{task}/round-1" in result["restore"]["command"]
    # Harness rewrote nothing: the checkout still holds round 2's files and HEAD did not move
    assert (repo["repo"] / "calc.py").read_text() == "def fee(x):\n    return 0\n"
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo["repo"], text=True)
    assert head.strip() == result["head"]
    # the command it names brings back the last passing capture
    subprocess.run(result["restore"]["command"], shell=True, cwd=repo["repo"], check=True)
    assert "_is_small" in (repo["repo"] / "calc.py").read_text()


def test_the_restore_command_touches_only_what_the_cut_changed(repo, monkeypatch):
    # The developer hid a tracked file from Git and edited it locally; the cut round adds a file
    # whose name needs quoting. Restoring must keep the developer's edit and bring back the round-1
    # files; the added file is named for the developer to delete, never deleted by Harness.
    r = repo["repo"]
    (r / "settings.py").write_text("local = 'default'\n")
    subprocess.run(["git", "add", "settings.py"], cwd=r, check=True)
    subprocess.run(["git", "commit", "-qm", "settings"], cwd=r, check=True)
    subprocess.run(["git", "update-index", "--assume-unchanged", "settings.py"], cwd=r, check=True)
    (r / "settings.py").write_text("local = 'DEV_EDIT'\n")
    added = "extra notes $(touch pwned).py"
    monkeypatch.setenv("FAKE_SCENARIO", "bloated-break")
    monkeypatch.setenv("FAKE_CUT_ADDS", added)
    monkeypatch.setenv("FAKE_REVIEW", "remove")
    store, task, run = execute(repo)
    clock(monkeypatch, run)
    result = run.execute()
    assert "cut_failed" in {n["code"] for n in result["notes"]}
    restore = result["restore"]
    assert restore["delete"] == [added]
    assert (r / added).exists(), "Harness deletes nothing itself"
    subprocess.run(restore["command"], shell=True, cwd=r, check=True)
    assert not (r / "pwned").exists(), "the printed command quotes every path"
    assert (r / "settings.py").read_text() == "local = 'DEV_EDIT'\n", "the hidden edit survives"
    assert "_is_small" in (r / "calc.py").read_text()
    text = compact(result)
    assert restore["command"] in text
    assert "delete the files the removal round added: 'extra notes $(touch pwned).py'" in text
    # the writer's files are round 1's capture again
    round_1 = f"refs/myharness/{task}/round-1"
    for name in ("calc.py", "test_calc.py"):
        captured = subprocess.check_output(["git", "show", f"{round_1}:{name}"], cwd=r, text=True)
        assert (r / name).read_text() == captured


def test_a_cut_after_a_round_without_a_test_command_restores_the_previous_capture(
    repo, monkeypatch
):
    from harness.core import executor

    monkeypatch.setattr(executor.checks, "reported_command", lambda reply: None)
    monkeypatch.setattr(executor.checks, "detect_command", lambda repo: None)
    monkeypatch.setenv("FAKE_SCENARIO", "bloated-grow")
    monkeypatch.setenv("FAKE_REVIEW", "remove")
    store, task, run = execute(repo)
    clock(monkeypatch, run)
    result = run.execute()
    assert "cut_failed" in {n["code"] for n in result["notes"]}
    assert result["restore"]["to"] == "the previous capture"
    assert "restore the previous capture" in compact(result)
    assert "passing" not in compact(result)


def test_a_removal_round_that_grows_the_change_ends_cut_failed(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "bloated-grow")
    monkeypatch.setenv("FAKE_REVIEW", "remove")
    store, task, run = execute(repo)
    clock(monkeypatch, run)
    result = run.execute()
    assert result["status"] == "needs_attention" and result["tests"]["passed"]
    notes = {n["code"]: n for n in result["notes"]}
    assert "cut_failed" in notes
    assert (
        "net non-test lines (added minus removed) grew from 9 to 13"
        in notes["cut_failed"]["detail"]
    )
    assert f"refs/myharness/{task}/round-1" in result["restore"]["command"]
    assert [c["role"] for c in calls(repo)].count("reviewer") == 1


def test_a_cut_that_edits_a_line_in_place_is_not_growth(repo, monkeypatch):
    # The base's comment goes stale; the removal round trims it in place. Against the base, the
    # change now adds 3 non-test lines and removes 1: net 2, as before the cut.
    (repo["repo"] / "calc.py").write_text("def fee(x):\n    # every value is free\n    return 0\n")
    subprocess.run(["git", "add", "."], cwd=repo["repo"], check=True)
    subprocess.run(["git", "commit", "-qm", "fee"], cwd=repo["repo"], check=True)
    monkeypatch.setenv("FAKE_SCENARIO", "stale-comment")
    monkeypatch.setenv("FAKE_REVIEW", "remove")
    store, task, run = execute(repo)
    clock(monkeypatch, run)
    result = run.execute()
    assert result["rounds"] == 2 and [c["role"] for c in calls(repo)].count("reviewer") == 1
    assert "# values above 10 cost 5" in (repo["repo"] / "calc.py").read_text()
    assert "cut_failed" not in {n["code"] for n in result["notes"]}
    assert result["status"] == "approved" and result["restore"] is None
    assert result["removal_candidates"] == [] and result["open_findings"] == []


def test_a_removal_round_that_removes_nothing_keeps_its_findings_listed(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "bloated-ignore")
    monkeypatch.setenv("FAKE_REVIEW", "remove")
    store, task, run = execute(repo)
    clock(monkeypatch, run)
    result = run.execute()
    assert result["status"] == "approved" and result["rounds"] == 2
    assert result["open_findings"] == [] and result["restore"] is None
    assert len(result["removal_candidates"]) == 1
    assert "`_is_small` is a single-use helper" in result["removal_candidates"][0]
    # the next task learns the finding is still open, not resolved
    from harness.core import context

    later = store.create("Change fee for small values.")
    text, _ = context.writer_packet(store, repo["repo"], result["commit"], "fee small", later)
    assert f"[finding, reviewer, open, task {task}] remove: calc.py:1: `_is_small`" in text


@pytest.mark.parametrize("scenario", ["test-cut", "equal-cut"])
def test_a_cut_that_removes_test_code_or_rewrites_in_as_many_lines_was_made(
    repo, monkeypatch, scenario
):
    # Deleting a test on internals, or replacing code with as many lines, is a cut that was made:
    # the findings are resolved, not listed as candidates.
    monkeypatch.setenv("FAKE_SCENARIO", scenario)
    monkeypatch.setenv("FAKE_REVIEW", "remove")
    store, task, run = execute(repo)
    clock(monkeypatch, run)
    result = run.execute()
    assert result["status"] == "approved" and result["rounds"] == 2
    assert result["removal_candidates"] == [] and result["restore"] is None
    assert "cut_failed" not in {n["code"] for n in result["notes"]}


def test_a_mixed_removal_and_risk_round_is_a_fix_round_that_may_grow(repo, monkeypatch):
    # One review asks for a removal and a risk fix: the round is a fix, not a cut. It is not told
    # to add nothing, is reviewed again, and may grow.
    monkeypatch.setenv("FAKE_SCENARIO", "bloated-grow")
    monkeypatch.setenv("FAKE_REVIEW", "risk+remove")
    store, task, run = execute(repo)
    clock(monkeypatch, run)
    result = run.execute()
    writers = [c for c in calls(repo) if c["role"] == "writer"]
    assert "Fix only what they name, within the original request" in writers[1]["prompt"]
    assert "add nothing else" not in writers[1]["prompt"]
    assert [c["role"] for c in calls(repo)].count("reviewer") == 2
    assert added_source_lines(repo, result["base"], result["commit"]) > added_source_lines(
        repo, result["base"], f"refs/myharness/{task}/round-1"
    )
    assert result["status"] == "approved" and result["restore"] is None
    assert "cut_failed" not in {n["code"] for n in result["notes"]}


def test_a_cut_round_keeps_the_reviewers_ownership_answer(repo, monkeypatch):
    # Round 1 is a suspected coordination patch the reviewer judged owner-side, with one removal;
    # the cut round is not reviewed, so the result keeps round 1's answer and notes it once.
    monkeypatch.setenv("FAKE_SCENARIO", "flag-trim")
    monkeypatch.setenv("FAKE_REVIEW", "remove")
    monkeypatch.setenv("FAKE_OWNERSHIP", "owner")
    store = Store(repo["repo"])
    task = store.create(DEFECT)
    run = Run(store, task, repo["repo"], executable=str(repo["fake"]), home=repo["home"])
    clock(monkeypatch, run)
    result = run.execute()
    assert result["rounds"] == 2 and [c["role"] for c in calls(repo)].count("reviewer") == 1
    assert result["coordination"] == dict(suspected=True, keys=["settle_now"], ownership="owner")
    assert [n["code"] for n in result["notes"]].count("coordination_patch") == 1


def test_a_growth_measurement_that_fails_never_blocks_the_run(repo, monkeypatch):
    def broken(self, base, commit):
        raise subprocess.CalledProcessError(128, ["git", "diff"], stderr="bad object")

    monkeypatch.setattr(Run, "net", broken)
    monkeypatch.setenv("FAKE_SCENARIO", "bloated")
    monkeypatch.setenv("FAKE_REVIEW", "remove")
    store, task, run = execute(repo)
    clock(monkeypatch, run)
    result = run.execute()
    assert result["status"] == "approved" and result["rounds"] == 2
    codes = [n["code"] for n in result["notes"]]
    assert "check_unavailable" in codes and "cut_failed" not in codes
    growth = [n for n in result["notes"] if n["code"] == "check_unavailable"]
    assert growth[0]["detail"].startswith("growth: CalledProcessError")
    # unmeasured counts as not shrunk: the findings stay listed
    assert len(result["removal_candidates"]) == 1 and result["restore"] is None


def test_a_slow_run_still_gets_its_removal_round(repo, monkeypatch):
    # 2x direct is a target the benchmark measures, never a reason for the run to stop early: a
    # run whose review took twice its writing still makes the cut the reviewer asked for.
    monkeypatch.setenv("FAKE_SCENARIO", "bloated")
    monkeypatch.setenv("FAKE_REVIEW", "remove")
    store, task, run = execute(repo)
    clock(monkeypatch, run, write=10, review=20)
    result = run.execute()
    assert result["status"] == "approved" and result["rounds"] == 2
    assert "cut_skipped" not in {n["code"] for n in result["notes"]}
    assert result["removal_candidates"] == [] and result["restore"] is None
    assert "_is_small" not in (repo["repo"] / "calc.py").read_text(), "the cut was made"


def test_mutants_run_only_when_asked(repo, monkeypatch):
    ran = []

    def recorded(*args, **kwargs):
        ran.append(args)
        return dict(total=1, killed=1, survivors=[], findings=[], unreliable=[], skipped=0)

    monkeypatch.setattr(mutants, "run", recorded)
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store, task, run = execute(repo)
    result = run.execute()
    assert ran == [] and result["mutants"] is None and result["status"] == "approved"
    assert not {"mutants_unsupported", "mutants_failed"} & {n["code"] for n in result["notes"]}
    for name in ("calc.py", "test_calc.py"):  # the next task starts from a clean checkout
        (repo["repo"] / name).unlink()
    store, task, run = execute(repo, use_mutants=True)
    result = run.execute()
    assert len(ran) == 1 and result["mutants"]["killed"] == 1


def test_the_worker_gets_mutants_only_with_the_flag(repo, monkeypatch):
    from types import SimpleNamespace

    started = []
    popen = lambda argv, **kw: started.append(argv) or SimpleNamespace(pid=1, wait=lambda: None)  # noqa: E731
    monkeypatch.setattr(cli, "subprocess", SimpleNamespace(Popen=popen, DEVNULL=None))
    monkeypatch.setattr(cli, "_worker", lambda store, task: None)
    store = Store(repo["repo"])
    task = store.create("Add fee(x).")
    parser_defaults = dict(
        host="claude",
        rounds=2,
        reviewer_effort="medium",
        executable=str(repo["fake"]),
        writer_model=None,
        reviewer_model=None,
        no_context=False,
        verbose=False,
    )
    for on in (False, True):
        args = SimpleNamespace(**parser_defaults, mutants=on)
        cli.start_worker(store, task, repo["repo"], args)
    assert ["--mutants" in argv for argv in started] == [False, True]


def test_a_writer_that_changed_nothing_never_divides_by_zero(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "nothing")
    store, task, run = execute(repo)
    clock(monkeypatch, run)  # 0 s of writing
    result = run.execute()
    assert result["status"] == "needs_attention" and result["rounds"] == 1
    assert "no_changes" in {n["code"] for n in result["notes"]}
    assert result["removal_candidates"] == [] and result["restore"] is None


def test_a_failing_model_free_check_never_blocks_the_run(repo, monkeypatch):
    from harness.core import coordination, risk, slop

    def broken(*args, **kwargs):
        raise RuntimeError("check bug")

    for module, name in ((slop, "scan"), (risk, "signals"), (coordination, "detect")):
        monkeypatch.setattr(module, name, broken)
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store, task, run = execute(repo)
    result = run.execute()
    assert result["status"] == "approved"
    notes = [n for n in result["notes"] if n["code"] == "check_unavailable"]
    assert {n["detail"].split(":")[0] for n in notes} == {"slop", "risk", "coordination"}
    # the developer sees which check failed, and the remedy names every check that can
    text = compact(result)
    for name in ("slop", "risk", "coordination"):
        assert f"check_unavailable ({name}: RuntimeError: check bug)" in text
    remedy = notes[0]["remedy"]
    assert all(name in remedy for name in ("slop", "risk", "coordination", "growth", "size"))


def test_a_correction_restates_only_the_change_block_lines_that_changed():
    from harness.core.executor import analysis, merged

    first = analysis(
        "CHANGE:\n- CAUSE: two workers charge\n- OWNER: the order book\n"
        "- CHOICE: a status check\n- CHANGE: check `paid` first"
    )
    # the correction restates CHOICE and CHANGE only: the cause and owner stay, the rest is new
    after = merged(first, analysis("- CHOICE: an atomic claim\n- CHANGE: claim in one UPDATE"))
    assert after == (
        "CAUSE: two workers charge\nOWNER: the order book\nCHANGE: claim in one UPDATE\n"
        "CHOICE: an atomic claim"
    )
    assert merged(first, "") == first, "a reply without a block keeps the last one"
    # a value may itself hold ": "
    assert "CHANGE: claim: one UPDATE" in merged(first, "CHANGE: claim: one UPDATE")
    assert merged("", "") == ""


def test_a_correction_keeps_the_list_of_places_until_it_restates_it():
    from harness.core.executor import analysis, merged

    places = "- PLACES:\n  - users table: row deleted\n  - audit log: entries rewritten"
    first = analysis(f"CHANGE:\n- OWNER: the store\n- CHANGE: erase in each store\n{places}")
    # the correction restates CHANGE only: the places of round 1 stay, items and all
    assert merged(first, analysis("- CHANGE: erase in one transaction")) == (
        "OWNER: the store\nCHANGE: erase in one transaction\n"
        "PLACES: - users table: row deleted - audit log: entries rewritten"
    )
    # restated, the new list replaces the old one whole
    again = analysis(f"- CHANGE: erase the cache too\n{places}\n  - cache: key dropped")
    assert merged(first, again) == (
        "OWNER: the store\nCHANGE: erase the cache too\n"
        "PLACES: - users table: row deleted - audit log: entries rewritten - cache: key dropped"
    )


# -- live progress (#318) ---------------------------------------------------------------------------
def progress_records(store, task):
    from harness.core import progress

    return progress.read(store.folder(task))[0]


def test_capture_flags_unobserved_paths_without_changing_the_checkout_or_review(repo, monkeypatch):
    from harness.core import progress

    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    root = repo["repo"]
    (root / "already-dirty.txt").write_text("before")
    store, task, run = execute(repo)
    send = run.writer.send

    def while_writing(prompt, listener):
        reply = send(prompt, listener=listener)
        # The fake writer already reports an absolute path for calc.py.
        event = dict(type="tool_use", name="Write", input=dict(file_path="./test_calc.py"))
        listener(dict(type="assistant", message=dict(content=[event])))
        (root / "other").mkdir()
        (root / "other/calc.py").write_text("# concurrent")
        (root / "version.txt").write_text("next")
        subprocess.run(["git", "add", "version.txt"], cwd=root, check=True)
        return reply

    monkeypatch.setattr(run.writer, "send", while_writing)
    result = run.execute()
    extra = ["other/calc.py", "version.txt"]
    assert result["status"] == "approved" and result["tests"]["passed"]
    assert result["files"] == sorted(["calc.py", "test_calc.py", *extra])
    assert result["possible_concurrent_files"] == extra
    assert "4 file(s) captured" in compact(result)
    assert (
        'Possible concurrent edits included in totals: "other/calc.py", "version.txt"'
        in compact(result)
    )
    saved = json.loads(store.get(task)["result"])
    assert progress.result_summary(saved)["possible_concurrent_files"] == extra
    assert any("Possible concurrent edits in 2" in r["text"] for r in saved["solution"]["proof"])
    assert (root / "other/calc.py").read_text() == "# concurrent"
    assert (root / "already-dirty.txt").read_text() == "before"
    assert subprocess.check_output(["git", "show", ":version.txt"], cwd=root) == b"next"


def test_capture_requires_matching_evidence_and_respects_prior_rounds(tmp_path):
    from harness.core.capture import possible_concurrent_files

    files = ["a", "b", "c"]
    assert possible_concurrent_files(tmp_path, files, []) == []
    assert possible_concurrent_files(tmp_path, files, ["../a", "gone"]) == []
    assert possible_concurrent_files(tmp_path, files, ["./a", "d/../b", "c"]) == []
    prior = dict(files=["a", "b"], possible_concurrent_files=["b"])
    assert possible_concurrent_files(tmp_path, files, ["c"], prior) == ["b"]
    assert possible_concurrent_files(tmp_path, files, ["b", "c"], prior) == []


def test_writer_draft_updates_before_capture_and_resets_each_round(repo, monkeypatch):
    from harness.core import diagram, widget

    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("FAKE_REVIEW", "risk")
    monkeypatch.setenv("FAKE_ENV_KEYS", "CLAUDE_CODE_ENABLE_TASKS")
    monkeypatch.delenv("CLAUDE_CODE_ENABLE_TASKS", raising=False)
    store, task, run = execute(repo)
    cli.announce(task, store.folder(task))
    send = run.writer.send
    drafts = ["The fee has no cap. I’ll apply it at checkout.", "Refunds also need the cap."]

    def while_writing(prompt, listener):
        message = drafts[len(run.writer.turns)]
        listener(dict(type="assistant", message=dict(content=[dict(type="text", text=message)])))
        shot = widget.snapshot(task, since=0)
        sol = shot["solution"]
        assert not shot["final"] and sol["ready"] and sol["updates"] == [message]
        assert not sol["fix"] and not sol["flow"] and not sol["commit"]
        assert message in diagram.solution_lines(sol)
        if sol["round"] == 1:
            assert not shot["diagram"]["nodes"]
        reply = send(prompt, listener=listener)
        # The fake writer streams three steps, with an edit and test output interleaved.
        shot = widget.snapshot(task, since=0)
        assert shot["solution"]["updates"] == [
            "find the fee rule.",
            "change calc.py.",
            "run the tests.",
        ]
        assert "calc.py" in shot["diagram"]["mermaid"]
        return reply.replace("TEST_COMMAND:", "CHANGE: Cap the fee.\nTEST_COMMAND:")

    monkeypatch.setattr(run.writer, "send", while_writing)
    result = run.execute()
    assert result["rounds"] == 2 and result["status"] == "approved"
    for sol in (result["solution"], widget.snapshot(task, since=0)["solution"]):
        assert sol["fix"] == "Cap the fee." and not sol["updates"]
    assert all(draft not in call["prompt"] for draft in drafts for call in calls(repo))
    for call in calls(repo):
        args = call["args"]
        tools = args[args.index("--tools") + 1]
        if call["role"] == "writer":
            assert "TodoWrite" in tools.split(",")
            assert call["env"]["CLAUDE_CODE_ENABLE_TASKS"] == "0"
        else:
            assert not tools and call["env"]["CLAUDE_CODE_ENABLE_TASKS"] is None


def test_a_run_records_its_progress_live_from_the_writers_stream(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store, task, run = execute(repo)
    result = run.execute()
    # the reply, usage and session still come from the streamed turn's `result` event, though a
    # system event follows it
    assert result["status"] == "approved"
    assert result["usage"]["tokens"] == 2 * 1110
    assert result["usage"]["sessions"]["writer"]["thread"]
    writer = [c for c in calls(repo) if c["role"] == "writer"][0]
    assert "stream-json" in writer["args"] and "--verbose" in writer["args"]
    # the writer is not asked for a plan (owner's choice: no prompt line for progress); a plan it
    # gives on its own still shows
    assert "numbered plan" not in writer["prompt"] and "Step N" not in writer["prompt"]
    # timings vary; checks and review run at the same time, so either may finish first
    texts = [re.sub(r" \(\d+:\d\d\)$", "", r["text"]) for r in progress_records(store, task)]
    assert texts[:15] == [
        "capturing the starting revision",
        "preparing the writer's context",
        "writer, round 1",
        "plan: 3 steps",
        "step 1/3: find the fee rule.",
        "read 1 file(s)",
        "step 2/3: change calc.py.",
        "edit calc.py",  # relative to the repository
        "step 3/3: run the tests.",
        "run python3 -m pytest -q",
        "tests: 1 failed, 1 passed — test_edges: assert 5 == 0",
        "writer, round 1: done",
        "capturing the change, round 1",
        "analysing the captured change",
        "checks and review (fable)",
    ]
    assert set(texts[15:17]) == {
        "checks: tests: pass (2 passed)",
        "review (fable): APPROVE, 0 finding(s)",
    }
    assert texts[17:] == ["preparing the final result", "APPROVED · 1 round(s) · 2,220 tokens"]
    plan = next(r for r in progress_records(store, task) if r["kind"] == "plan")
    assert plan["steps"] == ["Find the fee rule", "Change calc.py", "Run the tests"]


def test_review_findings_and_the_correction_round_show_in_progress(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("FAKE_REVIEW", "risk+remove")
    store, task, run = execute(repo)
    run.execute()
    texts = [r["text"] for r in progress_records(store, task)]
    assert any(
        t.startswith("review (fable): REQUEST_CHANGES, 2 finding(s) (1 risk, 1 remove)")
        for t in texts
    ), texts
    assert "writer, round 2 (correction: 2 finding(s))" in texts


def test_harness_run_prints_progress_before_the_result_and_wait_goes_on_from_there(
    repo, monkeypatch, capsys
):
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store = Store(repo["repo"])
    task = store.create("Add clamp(x): values above 10 become 10.")
    monkeypatch.setenv("HOME", str(repo["home"]))
    code = cli.main(["run", task, "--executable", str(repo["fake"])])
    out = capsys.readouterr().out
    assert code == 0
    lines = out.splitlines()
    result_at = next(i for i, line in enumerate(lines) if line.startswith(f"task {task}: APPROVED"))
    writer_at = next(i for i, line in enumerate(lines) if line.endswith(" writer, round 1"))
    tests_at = next(i for i, line in enumerate(lines) if "tests: 1 failed" in line)
    assert writer_at < tests_at < result_at
    assert len(out) < 2000, "the output the outer model reads stays small"
    # the plugin's progress card finds the step list through the note the wait leaves
    from harness.core.store import task_index

    live = task_index().parent / "live"
    for name in (f"{task}.json", "latest.json"):
        note = json.loads((live / name).read_text())
        assert note["task"] == task
        shown = json.loads(Path(note["view"]).read_text())
        assert shown["task"] == task and shown["final"] and shown["head"].startswith("APPROVED")
    # a later wait prints only the result: the progress was already shown
    assert cli.main(["wait", task]) == 0
    again = capsys.readouterr().out
    assert "writer, round 1" not in again and f"task {task}: APPROVED" in again


def test_watch_follows_a_live_run_and_exits_when_it_is_final(repo, monkeypatch, capsys):
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store = Store(repo["repo"])
    task = store.create("Add clamp(x): values above 10 become 10.")
    monkeypatch.setenv("HOME", str(repo["home"]))
    # return as soon as the worker starts; the run goes on in the background
    assert cli.main(["run", task, "--executable", str(repo["fake"]), "--wait", "0"]) == 4
    capsys.readouterr()
    assert cli.main(["watch", task, "--repository", str(repo["repo"])]) == 0
    out = capsys.readouterr().out
    assert "step 2/3: change calc.py." in out
    assert out.rstrip().endswith(f"task {task}: APPROVED")
    # a final task renders at once; the default is the repository's latest task
    monkeypatch.chdir(repo["repo"])
    assert cli.main(["watch"]) == 0
    assert capsys.readouterr().out.rstrip().endswith(f"task {task}: APPROVED")


def test_short_waits_each_print_only_the_new_progress_lines_then_the_result(
    repo, monkeypatch, capsys
):
    # Codex draws no command output live: its skill checks in with `--wait 150`, and each wait
    # prints the lines new since the last one, until the result.
    from harness.core import progress

    store = Store(repo["repo"])
    task = store.create("Add clamp(x): values above 10 become 10.")
    log = progress.Progress(store.folder(task))
    monkeypatch.setattr(cli, "_worker", lambda store, task: 4242)  # a worker is running
    log.stage("writer, round 1", writer=True)
    log.emit("edit", "edit calc.py")
    assert cli.main(["wait", task, "--repository", str(repo["repo"]), "--wait", "0"]) == 4
    first = capsys.readouterr().out
    log.emit("tests", "tests: 1 failed — test_edges: assert 5 == 0")
    log.outcome("writer, round 1: done (0:40)")
    assert cli.main(["wait", task, "--repository", str(repo["repo"]), "--wait", "0"]) == 4
    second = capsys.readouterr().out
    lines = [row.split(" ", 1)[1] for row in first.splitlines()[:-1]]
    assert lines == ["writer, round 1", "  edit calc.py"]
    lines = [row.split(" ", 1)[1] for row in second.splitlines()[:-1]]
    assert lines == [
        "  tests: 1 failed — test_edges: assert 5 == 0",
        "writer, round 1: done (0:40)",
    ]
    for out in (first, second):  # and how to keep waiting, the same way
        assert out.splitlines()[-1].endswith(
            f"`harness wait {task} --wait 0` the same way to keep waiting"
        )
    # the run ends: the last wait prints what is left, then the result (one a real run made)
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    other = store.create("Add clamp(x): values above 10 become 10.")
    finished = Run(store, other, repo["repo"], executable=str(repo["fake"]), home=repo["home"])
    finished = finished.execute()
    assert finished["status"] == "approved"
    capsys.readouterr()  # what that run printed
    log.emit("final", "APPROVED · 1 round(s) · 2,220 tokens")
    store.finish(task, {**finished, "task": task, "attempt": store.begin(task)["attempt"]})
    assert cli.main(["wait", task, "--repository", str(repo["repo"]), "--wait", "0"]) == 0
    last = capsys.readouterr().out.splitlines()
    assert last[0].endswith("APPROVED · 1 round(s) · 2,220 tokens")
    assert not any("edit calc.py" in row or "tests:" in row for row in last)
    assert any(row.startswith(f"task {task}: APPROVED") for row in last)


def _seed_asset_project(r):
    (r / ".gitignore").write_text("local.cfg\n/Assets/Feel/\n")
    (r / "ProjectSettings").mkdir(exist_ok=True)
    (r / "ProjectSettings/ProjectSettings.asset").write_text("versionCode: 1\n")
    (r / "Assets/Plugins/Android").mkdir(parents=True, exist_ok=True)
    (r / "Assets/Plugins/Android/res.xml").write_text("<resources><item>1</item></resources>\n")
    (r / "Assets/Scripts").mkdir(parents=True, exist_ok=True)
    (r / "Assets/Scripts/Haptics.cs").write_text("class Haptics {}\n")
    (r / "check_build.py").write_text(
        textwrap.dedent("""\
            import sys, time
            from pathlib import Path
            if not Path("local.cfg").exists():
                print(
                    f"{time.strftime('%Y-%m-%dT%H:%M:%SZ')} "
                    f"{Path.cwd()}/Assets/Scripts/Haptics.cs(12,7): "
                    "error CS0246: missing local dependency (123ms)"
                )
                sys.exit(1)
            if "broken" in Path("ProjectSettings/ProjectSettings.asset").read_text():
                print("Assets/Scripts/Haptics.cs(1,1): error: invalid versionCode")
                sys.exit(1)
        """)
    )
    subprocess.run(["git", "add", "-A"], cwd=r, check=True)
    subprocess.run(["git", "commit", "-qm", "asset project"], cwd=r, check=True)


def test_untouched_frozen_copy_failure_is_advisory_and_starts_no_correction(repo, monkeypatch):
    r = repo["repo"]
    _seed_asset_project(r)
    (r / "local.cfg").write_text("present-in-checkout-only\n")
    monkeypatch.setenv("FAKE_SCENARIO", "non-code-preexisting")
    store = Store(r)
    task = store.create("Bump versionCode in ProjectSettings and update Android XML.")
    result = Run(store, task, r, executable=str(repo["fake"]), home=repo["home"]).execute()
    assert result["rounds"] == 1, "untouched frozen-copy failure must not start a correction round"
    assert result["open_findings"] == []
    # the same build error on base, and no test ran on either side (#373)
    assert "checks_environment_failed" in {n["code"] for n in result["notes"]}
    assert "tests_failed" not in {n["code"] for n in result["notes"]}


def test_real_config_regression_still_fails_checks_and_triggers_correction(repo, monkeypatch):
    r = repo["repo"]
    _seed_asset_project(r)
    # Track local.cfg so base passes and only the broken config change fails.
    (r / ".gitignore").write_text("/Assets/Feel/\n")
    (r / "local.cfg").write_text("tracked\n")
    subprocess.run(["git", "add", "-A"], cwd=r, check=True)
    subprocess.run(["git", "commit", "-qm", "track local cfg"], cwd=r, check=True)
    monkeypatch.setenv("FAKE_SCENARIO", "non-code-real-break")
    store = Store(r)
    task = store.create("Bump versionCode in ProjectSettings.")
    result = Run(store, task, r, executable=str(repo["fake"]), home=repo["home"]).execute()
    assert result["rounds"] == 2, "a failure that passes on base must still go back to the writer"
    assert result["status"] == "approved"
    assert "tests_failed" in {n["code"] for n in result["notes"]}


@pytest.mark.parametrize(
    ("reported", "verification"),
    [
        (f"{PY} -m compileall -q calc.py", True),
        (f'"{PY}" -m compileall -q calc.py', True),
        (f"{PY} -B -m compileall -q calc.py", True),
        (f"{PY} -m pytest -q | tail -n 2", False),
        (f"{PY} -m compileall -q calc.py || {PY} -m pytest -q", False),
        (f"{PY} -m compileall -q calc.py && ls", True),
        pytest.param(f"bash -lc '{PY} -m compileall -q calc.py'", False, id="shell-wrapper"),
        pytest.param(f"{PY} -X dev -m py_compile calc.py", True, id="python-option-value"),
        pytest.param(f"{PY} -m pytest -h", True, id="pytest-help"),
        pytest.param(f"{PY} -m unittest -h", True, id="unittest-help"),
        pytest.param(f"{PY} -X dev -m", False, id="missing-python-module"),
    ],
)
def test_non_test_command_cannot_hide_a_regression_in_the_existing_suite(
    repo, monkeypatch, reported, verification
):
    r = repo["repo"]
    package = r / "services" / "billing"
    package.mkdir(parents=True)
    (package / "pytest.ini").write_text("[pytest]\n")
    (package / "calc.py").write_text("def fee(x):\n    return 7 if x > 10 else 0\n")
    (package / "test_legacy.py").write_text(
        "from calc import fee\n\ndef test_legacy_fee():\n    assert fee(11) == 7\n"
    )
    subprocess.run(["git", "add", "services"], cwd=r, check=True)
    subprocess.run(["git", "commit", "-qm", "existing fee rule"], cwd=r, check=True)
    subprocess.run([PY, "-m", "pytest", "-q"], cwd=package, check=True)
    command = f"cd services/billing && {reported}"
    monkeypatch.setenv("FAKE_TEST_COMMAND", command)
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("FAKE_WRITE_DIR", "services/billing")
    _, _, run = execute(repo, rounds=1)

    result = run.execute()

    assert result["review"] == "APPROVE" and result["status"] == "needs_attention"
    if verification:
        assert result["verification"]["passed"] and result["verification"]["command"] == command
    else:
        assert result["verification"] is None
        assert "check_command_ambiguous" in {n["code"] for n in result["notes"]}
    assert not result["tests"]["passed"]
    assert result["tests"]["command"].startswith("cd services/billing && ")
    assert any("test_legacy_fee" in f for f in result["open_findings"])


@pytest.mark.parametrize("masked", [False, True])
def test_non_test_command_with_no_suite_reports_tests_not_run(repo, monkeypatch, masked):
    monkeypatch.setenv("FAKE_SCENARIO", "code-only")
    command = f"{PY} -m py_compile calc.py" + (" | tail -n 2" if masked else "")
    monkeypatch.setenv("FAKE_TEST_COMMAND", command)
    store, task, run = execute(repo, use_mutants=True)

    result = run.execute()

    assert result["status"] == "needs_attention" and result["tests"] is None
    assert result["mutants"] is None and "tests not run" in compact(result)
    if masked:
        assert result["verification"] is None
        assert "check_command_ambiguous" in {n["code"] for n in result["notes"]}
    else:
        assert result["verification"]["passed"]
        assert "verification pass" in compact(result)
        assert any(
            "checks: tests: not run, verification pass" in r["text"]
            for r in progress_records(store, task)
        )


@pytest.mark.parametrize(
    ("reports_pytest", "fixed"),
    [(False, False), (True, False), (True, True)],
    ids=["same-command", "pytest-only", "pytest-after-fix"],
)
def test_failed_build_goes_back_to_the_writer_even_when_the_suite_passes(
    repo, monkeypatch, reports_pytest, fixed
):
    if fixed:
        contract = "from server import handle\nif handle({}, {}) != {'done': True}:\n"
        monkeypatch.setenv("FAKE_SCENARIO", "flag")
    else:
        contract = "from calc import fee\nif fee(11) != 7:\n"
        monkeypatch.setenv("FAKE_SCENARIO", "strong")
    (repo["repo"] / "build.py").write_text(
        contract + "    raise SystemExit('build contract failed')\n"
    )
    build = f"{PY} build.py"
    monkeypatch.setenv("FAKE_TEST_COMMAND", build)
    if reports_pytest:
        monkeypatch.setenv("FAKE_CORRECTION_TEST_COMMAND", f"{PY} -m pytest -q -p no:cacheprovider")
    _, _, run = execute(repo)

    result = run.execute()

    assert result["rounds"] == 2 and result["tests"]["passed"]
    assert result["status"] == ("approved" if fixed else "needs_attention")
    assert result["verification"]["command"] == build
    assert result["verification"]["passed"] is fixed
    if fixed:
        assert result["open_findings"] == []
    else:
        assert any("build contract failed" in f for f in result["open_findings"])
    writer = [c for c in calls(repo) if c["role"] == "writer"][-1]
    assert "verification command fails" in writer["prompt"]
    assert "build contract failed" in writer["prompt"]
    codes = {n["code"] for n in result["notes"]}
    assert "verification_failed" in codes and "tests_failed" not in codes


CHECKS_NOTHING = [
    "true",
    "echo ok",
    "ls",
    "git status",
    "cd .",
    # no part is a build or check, whatever is chained
    "pwd && echo ok",
    "git log --oneline -1 && git status",
    "date && ls",
    # a build or check tool told to list or print, running nothing
    "make -n build",
    "python -m pytest --collect-only -q",
]
IGNORED = (
    "it runs no build or check Harness recognises, so the verification command that failed ran "
    "again in its place"
)


@pytest.mark.parametrize(
    "correction", ["replaced", "none", "unsafe", "same", "respelled", *CHECKS_NOTHING]
)
def test_verification_command_reported_in_the_correction_replaces_the_failed_one(
    repo, tmp_path, monkeypatch, correction
):
    ran = tmp_path / "ran.log"  # what the checks ran on the change; the import fails on the base
    log = f"open({str(ran)!r}, 'a').write"
    (repo["repo"] / "build.py").write_text(
        f"import calc\n{log}('old\\n')\nraise SystemExit('build needs a tool this copy lacks')\n"
    )
    (repo["repo"] / "build_check.py").write_text(f"{log}('new\\n')\n")
    # both commands are longer than the note shows, however short the interpreter's path is
    label = "--label=" + "x" * 120
    build, replacement = f"{PY} build.py {label}", f"{PY} build_check.py {label}"
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("FAKE_TEST_COMMAND", build)
    reports = dict(
        replaced=replacement,
        none="none",
        unsafe=f"sudo {replacement}",
        same=build,
        respelled=f"{build} 2>&1",
    )
    monkeypatch.setenv("FAKE_CORRECTION_TEST_COMMAND", reports.get(correction, correction))
    _, _, run = execute(repo)

    result = run.execute()

    codes = {n["code"] for n in result["notes"]}
    assert result["rounds"] == 2 and result["tests"]["passed"]
    assert "verification_failed" in codes
    if correction == "replaced":
        assert ran.read_text().split() == ["old", "new"]
        assert result["verification"]["command"] == replacement
        assert result["verification"]["passed"] and result["status"] == "approved"
        assert result["open_findings"] == [] and result["unused_command"] is None
        note = next(n for n in result["notes"] if n["code"] == "verification_command_replaced")
        old, new = re.fullmatch(r"`(.+)` failed; now `(.+)`", note["detail"]).groups()
        assert (len(old), len(new)) == (120, 120), "each command is cut for the note"
        assert build.startswith(old) and replacement.startswith(new)
        assert note["remedy"] == (
            "The verification command failed and the writer then reported a different one; the "
            "checks took the new one in place of the old."
        )
    else:
        assert ran.read_text().split() == ["old", "old"]
        assert result["verification"]["command"] == build
        assert not result["verification"]["passed"] and result["status"] == "needs_attention"
        assert any("build needs a tool" in f for f in result["open_findings"])
        assert "verification_command_replaced" not in codes
        assert ("unsafe_test_command" in codes) is (correction == "unsafe")
        assert ("verification_replacement_ignored" in codes) is (correction in CHECKS_NOTHING)
    if correction in CHECKS_NOTHING:
        # the receipt says which command was not run and why, for the next attempt's writer
        assert result["unused_command"] == dict(command=correction, reason=IGNORED)
        note = next(n for n in result["notes"] if n["code"] == "verification_replacement_ignored")
        assert note["remedy"] == (
            "The verification command failed and the writer then reported one that builds or "
            "checks nothing; the checks ran the failed one again."
        )


def test_the_writer_is_told_that_its_replacement_was_ignored(repo, monkeypatch):
    (repo["repo"] / "build.py").write_text("import calc\nraise SystemExit('build fails')\n")
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("FAKE_TEST_COMMAND", f"{PY} build.py")
    monkeypatch.setenv("FAKE_CORRECTION_TEST_COMMAND", "echo ok")
    _, _, run = execute(repo, rounds=3)

    result = run.execute()

    assert result["rounds"] == 3 and result["status"] == "needs_attention"
    second, third = [c["prompt"] for c in calls(repo) if c["role"] == "writer"][1:]
    assert "was not run" not in second
    assert (
        "\nYour TEST_COMMAND `echo ok` was not run: it runs no build or check Harness recognises, "
        "so the verification command that failed ran again in its place. Report one without "
        "this problem.\n"
    ) in third
    assert "verification command fails" in third, "the failure it was meant to answer is sent too"


RELEASE_BUILD = f"{PY} build_release.py -projectPath ."
# the build Harness saw fail, reported again under another spelling after the writer's own run
RESPELLED = {
    "parentheses": f"({RELEASE_BUILD})",
    "double-space": RELEASE_BUILD.replace(" build_release.py", "  build_release.py"),
    "env-prefix": f"env CI=1 {RELEASE_BUILD}",
    "cd-dot-slash": f"cd ./ && {RELEASE_BUILD}",
}


@pytest.mark.parametrize("first", ["other-build", "other-build-then-fails", *RESPELLED])
def test_after_a_failed_build_harness_runs_the_next_one_whatever_the_writer_ran(
    repo, tmp_path, monkeypatch, first
):
    r = repo["repo"]
    _seed_asset_project(r)
    passes = first == "other-build"
    ran = tmp_path / "ran.log"  # each run of the release build on the change
    (r / "build_release.py").write_text(
        "from pathlib import Path\n"
        "if '2' in Path('ProjectSettings/ProjectSettings.asset').read_text():\n"
        f"    open({str(ran)!r}, 'a').write('ran\\n')\n"
        + ("" if passes else "    raise SystemExit('release build cannot package versionCode 2')\n")
    )
    (r / "build_old.py").write_text(
        "from pathlib import Path\n"
        "if '2' in Path('ProjectSettings/ProjectSettings.asset').read_text():\n"
        "    raise SystemExit('old build cannot package versionCode 2')\n"
    )
    subprocess.run(["git", "add", "build_release.py", "build_old.py"], cwd=r, check=True)
    subprocess.run(["git", "commit", "-qm", "build scripts"], cwd=r, check=True)
    # in every round the writer's stream shows its own passing run of the release build
    monkeypatch.setenv("FAKE_SCENARIO", "heavy-build-verified")
    monkeypatch.setenv("FAKE_BUILDS", json.dumps([RESPELLED.get(first, f"{PY} build_old.py")]))
    monkeypatch.setattr(checks, "HEAVY_BUILD_SECONDS", 0)
    store = Store(r)
    task = store.create("Bump versionCode and build release artifact.")

    result = Run(store, task, r, executable=str(repo["fake"]), home=repo["home"]).execute()

    # round 1: Harness ran the reported build and saw it fail; round 2: the build reported then
    # is run by Harness too, and its result there is the result
    codes = {n["code"] for n in result["notes"]}
    assert result["rounds"] == 2 and "verification_failed" in codes
    assert "verification_command_replaced" in codes and "heavy_build_not_rerun" not in codes
    assert ran.read_text().split() == ["ran"] * (2 if first in RESPELLED else 1)
    assert result["verification"]["command"] == RELEASE_BUILD
    assert result["verification"].get("source") != "writer"
    assert result["verification"]["passed"] is passes
    if passes:
        assert result["open_findings"] == []
    else:
        assert any("release build cannot package" in f for f in result["open_findings"])


@pytest.mark.parametrize("correction", [False, True])
def test_quiet_custom_runner_is_test_evidence_only_for_the_capture_it_ran_on(
    repo, monkeypatch, correction
):
    (repo["repo"] / "verify.py").write_text("from calc import fee\nassert fee(11) == 5\n")
    command = f"{PY} verify.py"
    monkeypatch.setenv("FAKE_SCENARIO", "code-only")
    monkeypatch.setenv("FAKE_TEST_COMMAND", command)
    if correction:
        monkeypatch.setenv("FAKE_REVIEW", "risk")
        monkeypatch.setenv("FAKE_CORRECTION_TEST_COMMAND", f"{PY} -m compileall -q calc.py")
    store, task, run = execute(repo)

    result = run.execute()

    if correction:
        assert result["rounds"] == 2 and result["status"] == "needs_attention"
        assert result["tests"] is None and result["verification"]["passed"]
        assert sum("checks: tests: pass" in r["text"] for r in progress_records(store, task)) == 1
    else:
        assert result["status"] == "approved"
        assert result["tests"]["passed"] and result["tests"]["command"] == command
        assert result.get("verification") is None


@pytest.mark.parametrize(
    "masked_history",
    [None, "true || {build}", "{build} | tee /tmp/b.log", "{build}; true"],
)
def test_heavy_build_already_verified_by_writer_is_not_rerun_or_sent_to_reviewer(
    repo, tmp_path, monkeypatch, masked_history
):
    r = repo["repo"]
    _seed_asset_project(r)
    sentinel = tmp_path / "build_was_rerun"
    (r / "build_release.py").write_text(
        f"from pathlib import Path\nPath({str(sentinel)!r}).write_text('ran')\nraise SystemExit(1)\n"
    )
    subprocess.run(["git", "add", "build_release.py"], cwd=r, check=True)
    subprocess.run(["git", "commit", "-qm", "build script"], cwd=r, check=True)
    monkeypatch.setenv("FAKE_SCENARIO", "heavy-build-verified")
    monkeypatch.setattr(checks, "HEAVY_BUILD_SECONDS", 0)
    if masked_history:
        monkeypatch.setenv("FAKE_BUILD_HISTORY", masked_history)
    store = Store(r)
    task = store.create("Bump versionCode and build release artifact.")
    result = Run(
        store, task, r, executable=str(repo["fake"]), home=repo["home"], rounds=1
    ).execute()
    assert result["rounds"] == 1
    assert result["tests"] is None
    codes = {n["code"] for n in result["notes"]}
    if masked_history:
        assert sentinel.exists() and not result["verification"]["passed"]
        # the build fails the same way on base, and runs no test there either (#373)
        assert "verification_environment_failed" in codes and "heavy_build_not_rerun" not in codes
    else:
        assert not sentinel.exists(), "checks must not re-run a heavy build the writer verified"
        assert result["verification"]["passed"] and result["verification"]["source"] == "writer"
        assert result["open_findings"] == [] and "heavy_build_not_rerun" in codes
    assert "no_test_command" in codes
    calls = json.loads(repo["calls"].read_text())
    reviewer_prompts = [c["prompt"] for c in calls if c["role"] == "reviewer"]
    assert len(reviewer_prompts) == 1
    assert "## Test command Harness runs" not in reviewer_prompts[0]


def test_nested_ignored_dependency_folder_allows_frozen_copy_checks_to_pass(repo, monkeypatch):
    r = repo["repo"]
    (r / ".gitignore").write_text("/Assets/Feel/\n")
    (r / "Assets/Scripts").mkdir(parents=True)
    (r / "Assets/Scripts/A.cs").write_text("class A {}\n")
    subprocess.run(["git", "add", "-A"], cwd=r, check=True)
    subprocess.run(["git", "commit", "-qm", "add ignored feel rule"], cwd=r, check=True)
    (r / "Assets/Feel").mkdir(parents=True)
    (r / "Assets/Feel/dep.txt").write_text("paid-sdk\n")
    monkeypatch.setenv("FAKE_SCENARIO", "nested-ignored-dep")
    store = Store(r)
    task = store.create("Implement fee rule using paid SDK.")
    result = Run(store, task, r, executable=str(repo["fake"]), home=repo["home"]).execute()
    assert result["status"] == "approved"
    assert result["rounds"] == 1
    assert result["tests"]["passed"] is True


def test_tests_that_cannot_reach_a_container_runtime_are_a_limit_not_a_defect(repo, monkeypatch):
    # #333: every container-backed test errored at setup, the verdict read `tests FAIL`, and the
    # errors went back to the writer as if the change had caused them
    monkeypatch.setenv("FAKE_SCENARIO", "container")
    store, task, run = execute(repo)
    result = run.execute()
    codes = {n["code"] for n in result["notes"]}
    assert "checks_container_unreachable" in codes
    assert not codes & {"tests_failed", "checks_environment_failed"}
    assert result["status"] == "needs_attention" and result["rounds"] == 1
    writers = [c for c in calls(repo) if c["role"] == "writer"]
    assert len(writers) == 1, "the setup errors are not sent to the writer as a finding"
    note = next(n for n in result["notes"] if n["code"] == "checks_container_unreachable")
    assert "--docker" in note["remedy"]


def test_a_real_test_failure_next_to_a_docker_message_is_still_a_failure(tmp_path):
    ok = tmp_path / "t_docker.py"
    ok.write_text("def test_a():\n    assert False, 'Cannot connect to the Docker daemon'\n")
    run = checks.run_tests(f"{PY} -m pytest -q -p no:cacheprovider t_docker.py", tmp_path, tmp_path)
    assert not run["passed"] and not run["container"] and not run["env_error"]
    sentinel = checks.run_tests(
        f"{PY} -c \"print('unix:///nonexistent/myharness-no-credentials');raise SystemExit(1)\"",
        tmp_path,
        tmp_path,
    )
    assert sentinel["container"] and sentinel["env_error"]


def test_docker_flag_opts_the_run_in_to_the_local_daemon(repo, monkeypatch):
    import io

    from harness.core import hosts

    endpoint = "unix:///tmp/myharness-test-docker.sock"
    monkeypatch.setattr(hosts, "_docker_endpoint", lambda: endpoint)
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.setenv(hosts.DOCKER_OPT_IN, "0")
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.chdir(repo["repo"])
    monkeypatch.setattr("sys.stdin", io.StringIO("Add fee(x)."))
    code = cli.main(["run", "--spec-file", "-", "--docker", "--executable", str(repo["fake"])])
    assert code == 0
    assert os.environ[hosts.DOCKER_OPT_IN] == "1"
    assert hosts.agent_env()["DOCKER_HOST"] == endpoint


def test_a_finding_the_writer_answered_is_shown_answered_to_the_next_review(repo, monkeypatch):
    # #336: the answer lived only in the writer's log, so every batch raised the finding again
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("FAKE_REVIEW", "risk")
    monkeypatch.setenv("FAKE_ANSWER", "the loop predates this change and runs once")
    store, task, run = execute(repo)
    run.execute()
    reviewers = [c for c in calls(repo) if c["role"] == "reviewer"]
    assert len(reviewers) == 2
    assert "answers to those findings" not in reviewers[0]["prompt"]
    again = reviewers[1]["prompt"]
    assert "The writer's answers to those findings" in again
    assert "the fee is read once per item in a loop" in again
    assert "Answer: the loop predates this change and runs once" in again
    assert "do not raise it again" in again


def test_a_review_without_a_verdict_is_asked_once_more_by_a_fresh_reviewer(repo, monkeypatch):
    store, task, run = execute(repo)
    sent = []
    good = json.dumps(dict(verdict="APPROVE", findings=[]))

    def send(session, text):
        sent.append(session)
        return "(cut off" if len(sent) == 1 else good

    monkeypatch.setattr(run, "_send_review", send)
    assert run._review_batch("first", "prompt") == good
    assert len(sent) == 2 and sent[0] == "first" and sent[1] != "first"
    assert "reviewer_retried" in {n["code"] for n in run.notes}
    sent.clear()
    monkeypatch.setattr(run, "_send_review", lambda s, t: sent.append(s) or good)
    assert run._review_batch("only", "prompt") == good and sent == ["only"]


def test_intake_note_is_the_plain_task_sentence_and_starts_no_live_page(repo, capsys):
    # The progress pane belongs to the plugin's hooks module, not to a line the model must act on:
    # the note names the task only, and intake starts no page server.
    event = json.dumps(dict(prompt="/harness Add clamp", cwd=str(repo["repo"]), session_id="s9"))
    assert cli.intake(event) == 0
    note = json.loads(capsys.readouterr().out)["hookSpecificOutput"]["additionalContext"]
    task = Store(repo["repo"]).latest("s9")
    assert note == f"Harness recorded this request as task {task}."
    assert cli.intake(event, plain=True) == 0
    assert capsys.readouterr().out.strip().endswith(f"{Store(repo['repo']).latest('s9')}.")


def test_a_check_command_missing_on_this_machine_falls_back_to_the_writers_passing_run(
    repo, monkeypatch
):
    # #337: CLAUDE.md names a launcher (`py -3.14`) this machine does not have; the writer ran the
    # suite with another command and it passed. The check must run that one, not report FAIL.
    monkeypatch.setenv("FAKE_SCENARIO", "missing-runner")
    store, task, run = execute(repo)
    result = run.execute()
    assert result["status"] == "approved" and result["rounds"] == 1
    assert result["tests"]["passed"] and result["tests"]["exit"] == 0
    assert (
        "pytest" in result["tests"]["command"]
        and "-p no:cacheprovider" in result["tests"]["command"]
    )
    codes = {n["code"] for n in result["notes"]}
    assert "check_command_replaced" in codes and "checks_environment_failed" not in codes
    assert "tests pass" in compact(result)


def test_a_failing_explicit_suite_with_a_missing_command_message_is_not_replaced(repo, monkeypatch):
    r = repo["repo"]
    (r / "legacy_contract.py").write_text(
        "from calc import fee\n\ndef test_legacy_fee():\n"
        "    assert fee(11) == 7, 'command not found'\n"
    )
    (r / "calc.py").write_text("def fee(x):\n    return 7 if x > 10 else 0\n")
    subprocess.run(["git", "add", "calc.py", "legacy_contract.py"], cwd=r, check=True)
    subprocess.run(["git", "commit", "-qm", "existing fee contract"], cwd=r, check=True)
    command = f"{PY} -m pytest -q legacy_contract.py"
    monkeypatch.setenv("FAKE_TEST_COMMAND", command)
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    _, _, run = execute(repo, rounds=1)

    result = run.execute()

    assert result["status"] == "needs_attention" and result["review"] == "APPROVE"
    tests = result["tests"]
    assert tests["command"] == command and not tests["passed"] and not tests["env_error"]
    assert any("test_legacy_fee" in finding for finding in result["open_findings"])
    assert "check_command_replaced" not in {note["code"] for note in result["notes"]}


def test_a_check_command_that_cannot_run_is_reported_as_not_run_never_as_a_failing_suite(repo):
    # #337: with no runnable alternative the tests did not run; saying `tests FAIL` is wrong
    store, task, run = execute(repo)
    head = subprocess.check_output(
        ["git", "rev-parse", "HEAD"], cwd=repo["repo"], text=True
    ).strip()
    checked = run.check(head, head, "no-such-launcher-3.14 -m pytest -q")
    assert checked["tests"]["exit"] == 127 and checked["tests"]["env_error"]
    assert checked["tests"]["seconds"] < 5
    line = compact(
        dict(
            task="t",
            status="needs_attention",
            files=["a.py"],
            size=None,
            tests={
                k: checked["tests"][k]
                for k in ("command", "exit", "passed", "env_error", "seconds")
            },
            mutants=None,
            review="APPROVE",
            rounds=1,
            usage=dict(tokens=1),
            seconds=1.0,
            open_findings=[],
            notes=[],
        )
    )
    assert "tests not run (exit 127" in line and "FAIL" not in line


def test_a_writer_blocked_on_missing_input_stops_the_run_with_the_question(repo, monkeypatch):
    # #338: the writer could not read the spec and would not guess; no review, no repeated round
    monkeypatch.setenv("FAKE_SCENARIO", "blocked")
    store, task, run = execute(repo)
    result = run.execute()
    assert result["status"] == "needs_attention" and result["rounds"] == 1
    assert [c["role"] for c in calls(repo)] == ["writer"], "no review or correction was spent"
    codes = {n["code"] for n in result["notes"]}
    assert "blocked_input" in codes and "rounds_exhausted" not in codes
    assert "config field list from issue 14" in result["open_findings"][0]
    assert f"harness amend {task}" in result["open_findings"][0]
    assert "config field list from issue 14" in compact(result)


def test_the_writer_is_told_how_to_report_input_it_cannot_read(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store, task, run = execute(repo)
    run.execute()
    writer = next(c for c in calls(repo) if c["role"] == "writer")
    assert "BLOCKED_INPUT:" in writer["prompt"]


def test_a_request_pointing_at_a_command_or_url_the_writer_cannot_reach_is_flagged(
    repo, monkeypatch
):
    # #338: the orchestrator cannot know the writer sandbox denies `gh`; Harness warns up front
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    r = repo["repo"]
    store = Store(r)
    task = store.create("Read the spec with `gh issue view 14` and add the config fields.")
    result = Run(store, task, r, executable=str(repo["fake"]), home=repo["home"]).execute()
    note = next(n for n in result["notes"] if n["code"] == "request_needs_inline_content")
    assert "gh issue view 14" in note["detail"] and "amend" in note["remedy"]
    plain = execute(repo)[2].execute()
    assert "request_needs_inline_content" not in {n["code"] for n in plain["notes"]}


def test_the_same_finding_after_the_last_round_suggests_amending_the_task(repo, monkeypatch):
    # #338: a repeated blocker is the writer lacking something, not a defect another round fixes
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("FAKE_REVIEW", "risk,risk")
    store, task, run = execute(repo)
    clock(monkeypatch, run)
    result = run.execute()
    codes = {n["code"] for n in result["notes"]}
    assert result["status"] == "needs_attention"
    assert {"rounds_exhausted", "findings_repeated"} <= codes
    assert "amend" in next(n for n in result["notes"] if n["code"] == "findings_repeated")["remedy"]


@pytest.mark.parametrize("barrier", ["writer", "review", "finish", "after"])
def test_amendments_do_not_inherit_approval(repo, monkeypatch, barrier):
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store, task, run = execute(repo)

    def amend():
        store.amend(task, "Also clamp negatives.")
        store.amend(task, "Preserve zero.")

    if barrier != "after":
        obj, attr = {
            "writer": (run.writer, "send"),
            "review": (run, "_send_review"),
            "finish": (store, "finish"),
        }[barrier]
        original = getattr(obj, attr)

        def intercept(*args, **kw):
            amend()
            monkeypatch.setattr(obj, attr, original)
            return original(*args, **kw)

        monkeypatch.setattr(obj, attr, intercept)
    old = run.execute()
    if barrier == "after":
        amend()
    pending = json.loads(store.get(task)["result"])
    assert pending["status"] == "needs_attention" and pending["pending_revision"] == 3
    assert pending["revision"] == 1 and all(
        "Preserve zero." not in c["prompt"] for c in calls(repo)
    )
    saved = json.loads((store.folder(task) / f"receipt-{old['attempt']}.json").read_text())
    assert saved["status"] == "approved"
    latest = Run(
        store, task, repo["repo"], executable=str(repo["fake"]), home=repo["home"]
    ).execute()
    assert latest["revision"] == 3 and latest["base"] == old["base"]
    assert latest["attempt"] != old["attempt"] and "Preserve zero." in calls(repo)[-1]["prompt"]
    with pytest.raises(Stop):
        store.finish(task, old)
    assert json.loads(store.get(task)["result"])["attempt"] == latest["attempt"]


def test_long_scoped_test_command_reaches_the_runner_in_full(repo, monkeypatch):
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    # Losing the end of the command would turn a deliberate failing test into a pass.
    command = (
        f"{PY} -m pytest -q " + " ".join(f"--ignore=unused_{i}" for i in range(60)) + " -k no_match"
    )
    monkeypatch.setenv("FAKE_TEST_COMMAND", command)
    _, _, run = execute(repo, rounds=1)
    result = run.execute()
    assert result["tests"]["command"] == command
    assert result["tests"]["exit"] == 5 and result["status"] == "needs_attention"
    unsafe = checks.reported_command("TEST_COMMAND: " + command + " && git push")
    assert unsafe.endswith("git push") and not checks.safe_test_command(unsafe)[0]


# What the writer is told about a command the check could not read (#418), word for word.
AMBIGUOUS = (
    "Harness cannot tell that a failing step would fail it (join plain commands with `&&` only, "
    "in parentheses or not, and nothing else: no `;`, `||`, `&`, `sh -c`, unquoted `#` or "
    "substitution, or redirect or pipe on a group; a pipe between plain commands needs a leading "
    "`set -o pipefail;`; a plain command does not start with a redirect or a shell control word "
    "such as `!`, `exec` or `set`, and gives a launcher such as `uv run` only options Harness "
    "knows)"
)


@pytest.mark.parametrize("second_fails", [False, True])
def test_a_grouped_test_command_is_the_command_the_check_runs(repo, monkeypatch, second_fails):
    # #418: tests scoped to two packages from the root, each in its own subshell
    r = repo["repo"]
    for package in ("billing", "ledger"):
        (r / "services" / package).mkdir(parents=True)
        (r / "services" / package / "pytest.ini").write_text("[pytest]\n")
    (r / "services/ledger/test_ledger.py").write_text(
        f"def test_balance():\n    assert {not second_fails}\n"
    )
    subprocess.run(["git", "add", "services"], cwd=r, check=True)
    subprocess.run(["git", "commit", "-qm", "two packages"], cwd=r, check=True)
    suite = f"{PY} -m pytest -q -p no:cacheprovider"
    command = f"(cd services/billing && {suite}) && (cd services/ledger && {suite})"
    monkeypatch.setenv("FAKE_TEST_COMMAND", command)
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("FAKE_WRITE_DIR", "services/billing")
    _, _, run = execute(repo, rounds=1)

    result = run.execute()

    assert result["tests"]["command"] == command
    assert "check_command_ambiguous" not in {n["code"] for n in result["notes"]}
    # the second group's result counts: a failure inside it is not hidden
    assert result["tests"]["passed"] is not second_fails
    assert any("test_balance" in f for f in result["open_findings"]) is second_fails
    assert result["status"] == ("needs_attention" if second_fails else "approved")


@pytest.mark.parametrize(
    ("reported", "code", "why"),
    [
        pytest.param(
            f"{PY} -m pytest -q -p no:cacheprovider | tail -n 2",
            "check_command_ambiguous",
            AMBIGUOUS,
            id="pipe",
        ),
        pytest.param(
            f"(cd . && {PY} -m pytest -q -p no:cacheprovider; true)",
            "check_command_ambiguous",
            AMBIGUOUS,
            id="group-with-semicolon",
        ),
        pytest.param(
            f"set -o pipefail; {PY} -m pytest -q -p no:cacheprovider | (cd . && cat)",
            "check_command_ambiguous",
            AMBIGUOUS,
            id="pipe-into-a-group",
        ),
        pytest.param(
            f"{PY} -m pytest -q -p no:cacheprovider -k '{' or '.join(['clamp'] * 40)}' | tail -n 2",
            "check_command_ambiguous",
            AMBIGUOUS,
            id="longer-than-the-prompt-shows",
        ),
        pytest.param(
            f"exec {PY} -m pytest -q -p no:cacheprovider",
            "check_command_ambiguous",
            AMBIGUOUS,
            id="one-command-that-is-not-plain",
        ),
        pytest.param(
            f"{PY} -m pytest -q -p no:cacheprovider && git push",
            "unsafe_test_command",
            "disallowed shell pattern `git push`",
            id="unsafe",
        ),
        pytest.param(
            f"DB=<throwaway url> {PY} -m pytest -q -p no:cacheprovider",
            "test_command_placeholder",
            "it still holds the placeholder <throwaway url>",
            id="placeholder",
        ),
        pytest.param(None, None, None, id="usable"),
    ],
)
def test_the_correction_round_names_a_reported_command_that_was_not_run_and_why(
    repo, monkeypatch, reported, code, why
):
    # #418: told nothing, the writer reports an equally unusable command again
    plain = f"{PY} -m pytest -q -p no:cacheprovider"
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("FAKE_REVIEW", "risk")  # one finding, so there is a correction round
    monkeypatch.setenv("FAKE_TEST_COMMAND", reported or plain)
    monkeypatch.setenv("FAKE_CORRECTION_TEST_COMMAND", plain)
    _, _, run = execute(repo)

    result = run.execute()

    assert result["rounds"] == 2
    correction = [c for c in calls(repo) if c["role"] == "writer"][1]["prompt"]
    if reported:
        assert code in {n["code"] for n in result["notes"]}
        # a command cut for the prompt is marked as cut, so it does not read as a broken command
        shown = reported if len(reported) <= 200 else reported[:199].rstrip() + "…"
        assert (
            f"\nYour TEST_COMMAND `{shown}` was not run: {why}. Report one without this problem.\n"
        ) in correction
    else:
        assert "was not run" not in correction
    assert "read once per item" in correction, "the finding is still sent"
    assert result["tests"]["command"] == plain and result["tests"]["passed"]
    assert result["unused_command"] is None, "the last round's command ran"


def test_a_later_round_is_not_told_about_a_command_an_earlier_round_reported(repo, monkeypatch):
    plain = f"{PY} -m pytest -q -p no:cacheprovider"
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("FAKE_REVIEW", "risk,risk")  # a finding after each of the first two rounds
    monkeypatch.setenv("FAKE_TEST_COMMAND", f"{plain} | tail -n 2")
    monkeypatch.setenv("FAKE_CORRECTION_TEST_COMMAND", plain)
    _, _, run = execute(repo, rounds=3)

    result = run.execute()

    assert result["rounds"] == 3
    second, third = [c["prompt"] for c in calls(repo) if c["role"] == "writer"][1:]
    assert "was not run" in second and "was not run" not in third


@pytest.mark.parametrize(
    "foreground, host, filename, detail, remedy",
    [
        (
            False,
            "codex",
            "./missing-codex",
            "is missing or not executable",
            "--reviewer-executable",
        ),
        (
            True,
            "claude",
            "./missing-reviewer",
            "is missing or not executable",
            "--reviewer-executable",
        ),
    ],
)
def test_cli_warns_before_writer_and_keeps_unreviewed_result(
    repo, monkeypatch, capsys, foreground, host, filename, detail, remedy
):
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("HOME", str(repo["home"]))
    monkeypatch.setenv("PYTHONPATH", str(Path(cli.__file__).resolve().parents[2]))
    store = Store(repo["repo"])
    task = store.create("Add clamp(x): values above 10 become 10.")
    owner, method = (Run, "execute") if foreground else (cli, "_launch")
    launch = getattr(owner, method)
    observed = []

    def observe_launch(*args, **kwargs):
        error = capsys.readouterr().err
        assert task in error and detail in error and remedy in error
        assert "Writing and checks will continue" in error
        assert not repo["calls"].exists()
        observed.append(error)
        return launch(*args, **kwargs)

    monkeypatch.setattr(owner, method, observe_launch)
    writer = str(repo["fake"])
    reviewer = writer if filename == "fake" else filename
    args = [
        "run",
        task,
        "--executable",
        writer,
        "--reviewer-host",
        host,
        "--reviewer-executable",
        reviewer,
        "--plugin-wait",
        "--json",
    ]
    assert cli.main(args + (["--foreground"] if foreground else [])) == 2
    assert len(observed) == 1
    if filename != "fake":
        assert filename in observed[0]
    result = json.loads(store.get(task)["result"])
    out = capsys.readouterr().out
    assert "review unavailable for task" not in out
    payload, _ = json.JSONDecoder().raw_decode(out, out.index("{\n"))
    assert payload == result
    assert result["status"] == "needs_attention" and result["tests"]["passed"]
    assert "calc.py" in result["files"] and not result["review"]
    assert [c["role"] for c in calls(repo)] == ["writer"]
    assert not list(store.folder(task).glob("reviewer*-*.log"))


def test_codex_writer_with_explicit_claude_reviewer_and_model_overrides(
    repo, monkeypatch, tmp_path
):
    from test_core_hosts_and_eval import make_fake_host

    writer_log = tmp_path / "codex.json"
    monkeypatch.setenv("FAKE_CALLS", str(writer_log))
    writer = make_fake_host(tmp_path / "fake-codex", "codex")
    store = Store(repo["repo"])
    task = store.create("Add clamp(x): values above 10 become 10.")
    assert (
        cli.main(
            [
                "run",
                task,
                "--foreground",
                "--repository",
                str(repo["repo"]),
                "--host",
                "codex",
                "--executable",
                str(writer),
                "--writer-model",
                "custom-writer",
                "--writer-effort",
                "low",
                "--reviewer-host",
                "claude",
                "--reviewer-executable",
                str(repo["fake"]),
                "--reviewer-model",
                "custom-reviewer",
                "--reviewer-effort",
                "high",
            ]
        )
        == 0
    )
    [write] = json.loads(writer_log.read_text())
    [review] = calls(repo)
    assert "custom-writer" in write["argv"] and 'model_reasoning_effort="low"' in write["argv"]
    assert review["role"] == "reviewer" and review["settings"]["model"] == "custom-reviewer"
    assert review["settings"]["effortLevel"] == "high" and "calc.py" in review["prompt"]
    assert json.loads(store.get(task)["result"])["status"] == "approved"


def test_a_reviewer_launch_error_leaves_the_tested_change(repo, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    invalid = tmp_path / "invalid-reviewer"
    invalid.write_text("invalid executable fixture\n")
    invalid.chmod(0o755)
    store, task, run = execute(repo, reviewer_executable=str(invalid))
    result = run.execute()
    assert result["status"] == "needs_attention" and result["tests"]["passed"]
    assert result["review"] is None and "calc.py" in result["files"]
    assert json.loads(store.get(task)["result"])["commit"] == result["commit"]
    assert any(
        note["code"] == "reviewer_failed" and "Exec format error" in note["detail"]
        for note in result["notes"]
    )


@pytest.mark.parametrize("review", ["tools-enabled", "mcp-enabled", "tool-used"])
def test_reviewer_isolation_violation_discards_successful_verdict(repo, monkeypatch, review):
    scenario = "weak-then-strong" if review == "tool-used" else "strong"
    monkeypatch.setenv("FAKE_SCENARIO", scenario)
    monkeypatch.setenv("FAKE_REVIEW", review)
    _, _, run = execute(repo, reviewer_model="override")
    result = run.execute()
    assert result["status"] == "needs_attention" and result["tests"]["passed"]
    assert result["review"] is None
    assert [c["role"] for c in calls(repo)].count("reviewer") == 1
    assert any(note["code"] == "reviewer_isolation_failed" for note in result["notes"])
    assert not {"reviewer_fallback", "reviewer_retried"} & {n["code"] for n in result["notes"]}


@pytest.mark.parametrize("fallback", [False, True])
def test_reviewer_fallback_or_retry_preserves_the_packet_and_isolation(repo, monkeypatch, fallback):
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("FAKE_REVIEW", "approve" if fallback else "retry")
    dummy = {
        "ANTHROPIC_CUSTOM_HEADERS": "Authorization: placeholder",
        "GIT_CONFIG_PARAMETERS": "'http.extraHeader=Authorization: placeholder'",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.extraHeader",
        "GIT_CONFIG_VALUE_0": "Authorization: placeholder",
        "GIT_CONFIG_KEY_42": "http.extraHeader",
        "GIT_CONFIG_VALUE_42": "Authorization: unused-placeholder",
        "DOCKER_AUTH_CONFIG": "placeholder",
        "NPM_CONFIG__AUTH": "placeholder",
    }
    monkeypatch.setenv("FAKE_ENV_KEYS", " ".join(dummy))
    for key, value in dummy.items():
        monkeypatch.setenv(key, value)
    model = "unavailable" if fallback else "override"
    _, _, run = execute(repo, reviewer_model=model)
    result = run.execute()
    assert result["status"] == "approved"
    code = "reviewer_fallback" if fallback else "reviewer_retried"
    assert any(n["code"] == code for n in result["notes"])
    writer, first, second = calls(repo)
    assert writer["env"]["GIT_CONFIG_VALUE_0"] == "Authorization: placeholder"
    assert first["settings"]["model"] == model
    assert second["settings"].get("model") == (None if fallback else model)
    assert first["prompt"] == second["prompt"]
    assert "Add clamp(x)" in first["prompt"] and "calc.py" in first["prompt"]
    for call in (first, second):
        args = call["args"]
        assert not call["env_gh"] and "hooks" not in call["settings"]
        env = call["env"]
        for key in (
            "ANTHROPIC_CUSTOM_HEADERS",
            "GIT_CONFIG_PARAMETERS",
            "GIT_CONFIG_KEY_42",
            "GIT_CONFIG_VALUE_42",
            "DOCKER_AUTH_CONFIG",
            "NPM_CONFIG__AUTH",
        ):
            assert env[key] is None
        assert env["GIT_CONFIG_KEY_0"] == "credential.helper" and env["GIT_CONFIG_VALUE_0"] == ""
        assert "--resume" not in args and "--safe-mode" in args
        assert "--disable-slash-commands" in args and "--strict-mcp-config" in args
        assert args[args.index("--tools") + 1] == args[args.index("--setting-sources") + 1] == ""
        assert json.loads(args[args.index("--mcp-config") + 1]) == {"mcpServers": {}}


def test_receipt_precedes_final_view_and_intervals_overlap(repo, monkeypatch):
    from harness.core import progress

    store, task, run = execute(repo)
    clock(monkeypatch, run, write=10, review=20)
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    original = progress.Progress.emit
    observations = []

    def inspect(self, kind, *args, **kwargs):
        if kind == "final":
            receipt = json.loads((store.folder(task) / "result.json").read_text())
            observations.append((receipt["attempt"], self.meta["attempt"]))
        return original(self, kind, *args, **kwargs)

    monkeypatch.setattr(progress.Progress, "emit", inspect)
    result = run.execute()
    assert observations == [(result["attempt"], result["attempt"])]
    assert result["seconds"] == 30
    view = json.loads((store.folder(task) / "progress.view.json").read_text())
    assert view["final"] and view["t"] == result["seconds"]
    assert {"prepare", "finalize"} <= {s["stage"] for s in result["stages"]}
    assert all(0 <= s["start"] <= s["end"] <= result["seconds"] for s in result["stages"])
    assert {"capture", "graph", "slop", "review", "write"} <= {s["stage"] for s in result["stages"]}
    assert result["solution"]["commit"] == result["commit"]


def test_plugin_wait_only_normalizes_a_live_poll(repo, monkeypatch, capsys):
    from harness.core import cli

    store = Store(repo["repo"])
    task = store.create("Update clamp")
    argv = ["wait", task, "--repository", str(repo["repo"]), "--wait", "0"]
    cli.progress.Progress(store.folder(task)).stage("capturing the change, round 2")
    monkeypatch.setattr(cli, "_worker", lambda *_: 1234)
    assert cli.main(argv) == 4
    capsys.readouterr()
    monkeypatch.setenv("MYHARNESS_PLUGIN_ROOT", str(repo["repo"] / "evicted-plugin"))
    assert cli.main(argv + ["--plugin-wait"]) == 0
    out = capsys.readouterr().out
    assert "still running" in out and "wait " + task + " --wait 0 --plugin-wait" in out
    assert "last stage: capturing the change, round 2" in out
    assert "`scripts/harness` in the current myharness plugin installation" in out
    assert "original checkout" in out and "original launch permissions" in out
    assert "APPROVED" not in out
    assert cli.main(argv + ["--json", "--plugin-wait"]) == 4
    assert "`scripts/harness`" not in capsys.readouterr().out
    monkeypatch.setattr(cli, "_worker", lambda *_: None)
    assert cli.main(argv + ["--plugin-wait"]) == 3
    store.finish(
        task, dict(task=task, status="stopped", stop=Stop("writer_failed", "failed").record())
    )
    assert cli.main(argv + ["--plugin-wait"]) == 3


def test_restricted_wait_reads_the_shared_store_and_lock_without_writes(
    repo, tmp_path, monkeypatch, capsys
):
    import fcntl
    import sqlite3

    tree = tmp_path / "linked tree"
    subprocess.run(["git", "worktree", "add", "-q", "--detach", tree], cwd=repo["repo"], check=True)
    store = Store(tree)
    task = store.create("Watch a writer in a linked worktree.")
    folder = store.folder(task)
    lock = folder / "worker.lock"
    args = ["wait", task, "--repository", str(tree), "--wait", "0", "--plugin-wait"]
    real_open = Path.open

    def restricted(path, mode="r", *a, **kw):
        if folder in path.parents and mode not in ("r", "rb"):
            raise PermissionError("restricted")
        return real_open(path, mode, *a, **kw)

    with lock.open("w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        row = store.begin(task)
        real_connect = sqlite3.connect

        def reader(path, **kw):
            assert kw.get("uri") and path.endswith("?mode=ro")
            return real_connect(path, **kw)

        with monkeypatch.context() as restricted_env:
            restricted_env.setattr(Path, "open", restricted)
            restricted_env.setattr(sqlite3, "connect", reader)
            assert cli.main(args) == 0
            assert "still running" in capsys.readouterr().out
    # A released lock is real evidence of a dead worker.
    assert cli.main(args) == 3
    assert "not running and no result" in capsys.readouterr().err
    store.finish(
        task,
        dict(
            task=task,
            attempt=row["attempt"],
            status="stopped",
            stop=Stop("writer_failed", "stopped").record(),
        ),
    )
    assert cli.main(args) == 3
    assert "writer_failed" in capsys.readouterr().out


@pytest.mark.parametrize("blocked", ["lock", "pid", "signal", "ps"])
def test_inaccessible_worker_is_never_reported_dead_or_relaunched(
    repo, monkeypatch, capsys, blocked
):
    monkeypatch.setenv("MYHARNESS_PLUGIN_ROOT", str(repo["repo"] / "evicted-plugin"))
    store = Store(repo["repo"])
    task = store.create("Already running")
    folder = store.folder(task)
    if blocked == "lock":
        store.begin(task)
    else:
        store.set_status(task, "queued")
        (folder / "worker.pid").write_text(str(os.getpid()))
    real_open = Path.open

    def restricted(path, *args, **kw):
        if path == folder / f"worker.{blocked}":
            raise PermissionError("restricted")
        return real_open(path, *args, **kw)

    monkeypatch.setattr(Path, "open", restricted)
    if blocked == "signal":

        def deny(*args):
            raise PermissionError("restricted")

        monkeypatch.setattr(os, "kill", deny)
    if blocked == "ps":
        run = subprocess.run

        def denied(args, **kw):
            if args[0] == "ps":
                return subprocess.CompletedProcess(args, 1, "", "Operation not permitted")
            return run(args, **kw)

        monkeypatch.setattr(subprocess, "run", denied)
    monkeypatch.setattr(cli, "_launch", lambda *a: pytest.fail("launched a duplicate"))
    for action in ("wait", "run"):
        assert cli.main([action, task, "--wait", "19", "--plugin-wait"]) == 3
        error = capsys.readouterr().err
        assert "not running" not in error and "Traceback" not in error
        assert (
            "same permissions" in error and f"harness wait {task} --wait 19 --plugin-wait" in error
        )
        assert "`scripts/harness` in the current myharness plugin installation" in error
        assert "original checkout" in error
    assert not repo["calls"].exists()


@pytest.mark.parametrize("legacy", [True, False])
def test_read_only_record_preserves_tasks_and_can_be_retried(repo, monkeypatch, capsys, legacy):
    import io
    import sqlite3

    from harness.core.store import SCHEMA

    root = repo["repo"] / ".git" / "myharness"
    root.mkdir()
    path = root / "state.db"
    with sqlite3.connect(path) as db:
        db.executescript(SCHEMA)
        db.execute("alter table tasks add column repo text")
        db.execute("insert into tasks(id,created,spec,status) values ('old',1,'Keep me','new')")
    db.close()
    if not legacy:
        Store(repo["repo"])
    before = path.read_bytes()
    args = ["record", "--repository", str(repo["repo"])]
    with monkeypatch.context() as restricted:
        connect = sqlite3.connect
        restricted.setattr(
            sqlite3, "connect", lambda *a, **kw: connect(path.as_uri() + "?mode=ro", uri=True)
        )
        restricted.setattr(sys, "stdin", io.StringIO("Retry me"))
        assert cli.main(args) == 3
        err = capsys.readouterr().err
        assert str(path) in err and "write access" in err and "Traceback" not in err
        assert cli.main(["status", "old", "--repository", str(repo["repo"])]) == 0
        assert json.loads(capsys.readouterr().out)["status"] == "new"
    assert path.read_bytes() == before and not repo["calls"].exists()
    monkeypatch.setattr(sys, "stdin", io.StringIO("Retry me"))
    assert cli.main(args) == 0
    store = Store(repo["repo"])
    assert store.get("old")["spec"] == "Keep me"
    assert store.get(store.latest())["spec"] == "Retry me"
    with store._db() as db:
        assert db.execute("select count(*) from tasks").fetchone()[0] == 2


def test_recorded_interview_reaches_both_agents_for_the_same_task(repo, monkeypatch, capsys):
    import io

    from harness.core import cli

    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    args = ["--repository", str(repo["repo"])]
    monkeypatch.setattr(sys, "stdin", io.StringIO("Clamp the amount."))
    assert cli.main(["record", *args]) == 0
    task = Store(repo["repo"]).latest()
    assert task in capsys.readouterr().out
    decision = "What if it exceeds the limit?\nReturn 10 for 11, without raising."
    monkeypatch.setattr(sys, "stdin", io.StringIO(decision))
    assert cli.main(["amend", task, *args]) == 0
    assert (
        cli.main(
            [
                "run",
                task,
                *args,
                "--foreground",
                "--intake",
                "answered",
                "--plugin-wait",
                "--executable",
                str(repo["fake"]),
            ]
        )
        == 0
    )
    store = Store(repo["repo"])
    result = json.loads(store.get(task)["result"])
    assert result["intake"] == "answered" and result["revision"] == 2
    assert {c["role"] for c in calls(repo)} == {"writer", "reviewer"}
    for c in calls(repo):
        assert decision in c["prompt"] and "Clamp the amount." in c["prompt"]


@pytest.mark.parametrize("outcome", ["approved", "needs_attention", "stopped"])
def test_foreground_worker_survives_repeat_launch_and_two_plugin_waits(
    repo, monkeypatch, capsys, outcome
):
    fake = "switch-branch" if outcome == "stopped" else "strong"
    monkeypatch.setenv("FAKE_SCENARIO", fake)
    if outcome == "needs_attention":
        monkeypatch.setenv("FAKE_REVIEW", "fail")
    store, task, run = execute(repo)
    send = run.writer.send
    args = [task, "--repository", str(repo["repo"]), "--wait", "0", "--plugin-wait"]
    log = store.folder(task) / "progress.log"

    def while_writing(*a, **kw):
        raw = log.read_bytes()
        capsys.readouterr()
        for verb in ("run", "wait"):
            assert cli.main([verb, *args]) == 0
            text = capsys.readouterr().out
            assert "still running (last stage: writer, round 1)" in text
            assert "APPROVED" not in text and log.read_bytes() == raw
            assert store.get(task)["status"] == "running"
        return send(*a, **kw)

    monkeypatch.setattr(run.writer, "send", while_writing)
    if outcome == "stopped":
        with pytest.raises(Stop, match="checkout_moved"):
            run.execute()
    else:
        assert run.execute()["status"] == outcome
    assert cli.main(["wait", *args]) == cli.EXIT[outcome]
    text = capsys.readouterr().out
    assert outcome.upper() in text and "still running" not in text
    assert [c["role"] for c in calls(repo)].count("writer") == 1
    assert "capturing the starting revision" not in text


def test_amendment_after_completion_is_visible_to_wait_watch_and_widget(repo, monkeypatch, capsys):
    from harness.core import widget

    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store, task, run = execute(repo)
    cli.announce(task, store.folder(task))
    assert run.execute()["status"] == "approved"
    store.amend(task, "Include the threshold")
    for command in ("watch", "wait"):
        assert cli.main([command, task, "--repository", str(repo["repo"])]) == 2
        assert "revision 2 pending" in capsys.readouterr().err
    shot = widget.snapshot(task, since=0)
    assert shot["final"] and shot["status"] == "needs_attention"
    assert shot["solution"]["phase"] == "amendment pending"
    assert "revision 2 pending" in shot["lines"][0]


@pytest.mark.parametrize("component", ["build", "explanation", "solution"])
def test_drawing_failure_cannot_stop_a_verified_change(repo, monkeypatch, component):
    from harness.core import diagram

    def broken(*args, **kwargs):
        raise ValueError("unrenderable diagram")

    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setattr(diagram, component, broken)
    store, task, run = execute(repo)
    result = run.execute()
    assert result["status"] == "approved" and result["tests"]["passed"]
    assert json.loads((store.folder(task) / "result.json").read_text())["review"] == "APPROVE"
    assert [c["role"] for c in calls(repo)] == ["writer", "reviewer"]


def test_failed_receipt_file_uses_sqlite_and_matching_final_view(repo, monkeypatch, capsys):
    from harness.core import widget

    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store, task, run = execute(repo)
    cli.announce(task, store.folder(task))
    replace = store._replace

    def fail_receipt(path, data):
        if path.name == "result.json":
            raise OSError("file is read-only")
        replace(path, data)

    monkeypatch.setattr(store, "_replace", fail_receipt)
    result = run.execute()
    assert result["receipt_unavailable"] and not (store.folder(task) / "result.json").exists()
    assert json.loads(store.get(task)["result"])["attempt"] == result["attempt"]
    shot = widget.snapshot(task, since=0)
    assert shot["final"] and shot["summary"]["attempt"] == result["attempt"]
    assert cli.wait_for(store, task, 0) == 0
    assert "harness status " + task in capsys.readouterr().out


@pytest.mark.parametrize(("review_type", "scenario"), [("risk", "strong"), ("remove", "bloated")])
def test_correction_replaces_the_example_before_verification(
    repo, monkeypatch, review_type, scenario
):
    from harness.core import diagram

    monkeypatch.setenv("FAKE_SCENARIO", scenario)
    monkeypatch.setenv("FAKE_REVIEW", review_type)
    store, task, run = execute(repo)
    if review_type == "remove":
        clock(monkeypatch, run)
    send, signals = run.writer.send, run.signals
    stages = []
    example = dict(
        kind="branch",
        input="Submit 11",
        rule="Check the fee threshold",
        cases=[["Up to 10", "Pay 0"], ["Over 10", "Pay 5"]],
        refs=["calc.py:1-4"],
    )

    def respond(*args, **kwargs):
        reply = send(*args, **kwargs)
        if len(run.writer.turns) == 1:
            block = "PLACE: calc.py\nOWNER: fee\nCHANGE: Add a fee.\nFLOW: " + json.dumps(example)
        else:
            block = "CHANGE: Apply the corrected fee."
        return reply.replace("TEST_COMMAND:", block + "\nTEST_COMMAND:")

    def verify(*args, **kwargs):
        stages.append(diagram.read(store.folder(task))["solution"])
        return signals(*args, **kwargs)

    monkeypatch.setattr(run.writer, "send", respond)
    monkeypatch.setattr(run, "signals", verify)
    result = run.execute()
    assert [s["phase"] for s in stages] == ["provisional", "provisional"]
    assert stages[0]["flow"]["refs"] == ["calc.py:1-4"] and stages[0]["task"] == task
    assert stages[1]["flow"] is None and stages[1]["round"] == 2
    assert result["solution"]["fix"] == "Apply the corrected fee."
    assert result["solution"]["flow"] is None
    reviewers = [c["prompt"] for c in calls(repo) if c["role"] == "reviewer"]
    assert "OWNER: fee" in reviewers[0] and "PLACE: calc.py" in reviewers[0]
    assert "FLOW:" not in reviewers[0]
    if review_type == "risk":
        assert len(reviewers) == 2 and "Apply the corrected fee." in reviewers[1]
    else:
        assert len(reviewers) == 1 and result["removal_only"]


@pytest.mark.parametrize("fixture", ["feature", "retry", "rename", "interrupted"])
def test_fake_writer_publishes_the_explanation_for_its_capture(repo, monkeypatch, fixture):
    from harness.core import diagram, widget

    monkeypatch.setenv("FAKE_SCENARIO", "nothing")
    flow = None
    work = repo["repo"]
    if fixture == "retry":
        benchmark = Path(__file__).resolve().parents[1] / "benchmarks/gate/tasks/double-process"
        work = work.with_name("retry")
        subprocess.run(["git", "clone", "-q", benchmark / "seed.bundle", work], check=True)
        flow = dict(
            kind="sequence",
            question="Can both workers charge ord_1001?",
            input="Two checkout deliveries for ord_1001",
            rule="Only the worker that claims the order calls the gateway.",
            before=[["Worker A", "Calls gateway"], ["Worker B", "Calls gateway again"]],
            cases=[
                ["Worker A", "Atomically claims the order as charging and commits"],
                ["Worker A", "Calls gateway after releasing the write lock"],
                ["Worker B", "Reads charging and skips the gateway"],
                ["Worker A", "Records the charge and marks the order paid"],
            ],
            tradeoff="A process crash can leave the order charging.",
            refs=["billing/orders.py:76-95", "billing/orders.py:126-138"],
        )
        change = "Claim the order before calling the gateway."
        source = "billing/orders.py"
        test = """
            import sys
            from types import ModuleType

            def test_retry_while_gateway_is_busy(tmp_path, monkeypatch):
                billing = ModuleType("billing")
                billing.__path__ = ["billing"]
                monkeypatch.setitem(sys.modules, "billing", billing)
                from billing.db import Database
                from billing.orders import OrderBook

                class Gateway:
                    def charge(self, **args):
                        with second_db.transaction() as cursor:
                            cursor.execute("SELECT id FROM orders")
                        assert second.capture(args["reference"]).status == "charging"
                        return "charge_1"

                db = tmp_path / "orders.db"
                first = OrderBook(Database(db), Gateway())
                second_db = Database(db, timeout=0.1)
                second = OrderBook(second_db, None)
                first.create("ord_1001", "customer", 4900, "USD")
                assert len(first.capture("ord_1001").charges) == 1
        """
    elif fixture == "rename":
        source = "labels.py"
        (work / source).write_text('archive = "Archive"\n')
        subprocess.run(["git", "add", source], cwd=work, check=True)
        subprocess.run(["git", "commit", "-qm", "seed label"], cwd=work, check=True)
        change = "Rename the Archive label to Move to archive."
        test = """
            from labels import archive

            def test_label():
                assert archive == "Move to archive"
        """
    else:
        source = "search.py"
        change = "Use the recipient session to scope the outgoing search query."
        flow = dict(
            kind="branch",
            question="Which searches include the restricted filter?",
            input="A member shares /search?restricted=on",
            rule="Include the filter only for an authorized search.",
            cases=[
                ["On and authorized", "Query has restricted=true"],
                ["Off", "Query omits restricted"],
                ["Shared link without access", "Query omits restricted"],
                ["Save an alert", "Stored query omits restricted"],
            ],
            changed="Restricted filter depends on the recipient session.",
            same="Results are still sorted newest first.",
            refs=["search.py:1-5", "view.astro:1", "view.astro:9"],
        )
        test = """
            from search import query

            def test_outgoing_query():
                assert query(True, True) == {"sort": "newest", "restricted": True}
                assert query(True, False) == query(False, True) == {"sort": "newest"}
                assert query(True, True, alert=True) == {"sort": "newest"}
        """
    store, task, run = execute(dict(repo, repo=work))
    cli.announce(task, store.folder(task))
    send, signals = run.writer.send, run.signals
    publications = []

    def respond(*args, **kwargs):
        reply = send(*args, **kwargs)
        if fixture == "retry":
            subprocess.run(["git", "apply", benchmark / "reference.patch"], cwd=work, check=True)
        elif fixture == "rename":
            (work / source).write_text('archive = "Move to archive"\n')
        else:
            (work / "view.astro").write_text('<form action="/search"></form>\n')
            (work / source).write_text(
                "def query(enabled, allowed, alert=False):\n"
                "    query = {'sort': 'newest'}\n"
                "    if enabled and allowed and not alert:\n"
                "        query['restricted'] = True\n"
                "    return query\n"
            )
        (work / "test_story.py").write_text(textwrap.dedent(test))
        block = f"PLACE: {source}\nOWNER: {source}\nCHANGE: {change}\n"
        if flow:
            block += "FLOW: " + json.dumps(flow) + "\n"
        return (
            reply.partition("TEST_COMMAND:")[0]
            + block
            + (f"TEST_COMMAND: {PY} -m pytest -q -p no:cacheprovider test_story.py")
        )

    def verify(*args, **kwargs):
        publications.append(widget.snapshot(task, since=0)["solution"])
        if fixture == "interrupted":
            raise KeyboardInterrupt
        return signals(*args, **kwargs)

    monkeypatch.setattr(run.writer, "send", respond)
    monkeypatch.setattr(run, "signals", verify)
    if fixture == "interrupted":
        with pytest.raises(KeyboardInterrupt):
            run.execute()
        assert widget.snapshot(task, since=0)["solution"] == publications[0]
        assert len(calls(repo)) == 1
    else:
        result = run.execute()
        assert result["status"] == "approved"
        assert not result["solution"]["provisional"]
        assert result["solution"]["flow"] == publications[0]["flow"]
        assert result["solution"]["proof"][0]["text"].startswith("Tests pass")
        reviewer = next(c["prompt"] for c in calls(repo) if c["role"] == "reviewer")
        assert f"PLACE: {source}" in reviewer and f"OWNER: {source}" in reviewer
        assert f"CHANGE: {change}" in reviewer and "FLOW:" not in reviewer
    (provisional,) = publications
    assert provisional["provisional"] and provisional["phase"] == "provisional"
    assert provisional["task"] == task and provisional["attempt"] and provisional["revision"] == 1
    assert provisional["round"] == 1 and provisional["commit"]
    assert provisional["proof"][0]["text"] == "Tests pending"
    if flow:
        assert provisional["flow"]["cases"] == flow["cases"]
        assert provisional["flow"]["refs"] == flow["refs"][:2]
        assert flow["question"] in diagram.solution_lines(provisional)
    else:
        assert provisional["flow"] is None
        assert change in diagram.solution_lines(provisional)


def test_elapsed_time_counts_overlapping_checks_and_review_once(repo, monkeypatch):
    import threading
    from types import SimpleNamespace

    from harness.core import executor

    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    store, task, run = execute(repo)
    now = [0]
    capture = executor.capture.snapshot
    gate = threading.Barrier(2, timeout=15)
    checked = threading.Event()
    real_tests = checks.run_tests
    real_review = run._send_review

    def snapshot(*args, **kwargs):
        revision = capture(*args, **kwargs)
        if "round-1" in args[3]:
            now[0] += 5
        return revision

    def tests(*args, **kwargs):
        result = real_tests(*args, **kwargs)
        gate.wait()
        now[0] += 10
        return result

    def review(*args, **kwargs):
        gate.wait()
        assert checked.wait(15)
        now[0] += 10
        return real_review(*args, **kwargs)

    stage = run.stage

    def mark(name, *args, **kwargs):
        stage(name, *args, **kwargs)
        if name == "checks":
            checked.set()

    monkeypatch.setattr(executor, "time", SimpleNamespace(monotonic=lambda: now[0]))
    monkeypatch.setattr(executor.capture, "snapshot", snapshot)
    monkeypatch.setattr(checks, "run_tests", tests)
    monkeypatch.setattr(run, "_send_review", review)
    monkeypatch.setattr(run, "stage", mark)
    result = run.execute()
    durations = {s["stage"]: s["seconds"] for s in result["stages"] if s["round"] == 1}
    assert [durations[k] for k in ("capture", "checks", "review")] == [5, 10, 20]
    assert result["seconds"] == 25 and result["status"] == "approved"
    assert json.loads((store.folder(task) / "progress.view.json").read_text())["t"] == 25
