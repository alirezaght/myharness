"""`harness run <task> --continue` (#378): one more round on a finished task, asked for by the
developer, through the CLI with the stand-in `claude` of tests/test_core_executor.py."""

import json
import subprocess

import pytest
from test_core_executor import (
    PY,
    _seed_asset_project,
    calls,
    repo,  # noqa: F401 - a fixture
)

from harness.core import checks, cli
from harness.core.store import Store

REQUEST = "Add fee(x): values up to 10 are free, others cost 5."
FINDING = "the fee is read once per item in a loop."


@pytest.fixture
def harness(repo, monkeypatch):  # noqa: F811
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    monkeypatch.setenv("HOME", str(repo["home"]))
    store = Store(repo["repo"])
    task = store.create(REQUEST)

    def run(*flags, foreground=True):
        argv = ["run", task, "--repository", str(repo["repo"]), "--executable", str(repo["fake"])]
        return cli.main([*argv, *["--foreground"] * foreground, *flags])

    return dict(
        repo,
        store=store,
        task=task,
        run=run,
        result=lambda: json.loads(store.get(task)["result"]),
        writers=lambda: [c for c in calls(repo) if c["role"] == "writer"],
        reviewers=lambda: [c for c in calls(repo) if c["role"] == "reviewer"],
    )


@pytest.fixture
def left_open(harness, monkeypatch):
    """A one-round run whose reviewer raised one finding; every later review approves."""
    monkeypatch.setenv("FAKE_REVIEW", "risk")
    assert harness["run"]("--rounds", "1") == 2
    assert len(harness["result"]()["open_findings"]) == 1
    return harness


def archived(h, attempt):
    return json.loads((h["store"].folder(h["task"]) / f"receipt-{attempt}.json").read_text())


def codes(result):
    return [n["code"] for n in result["notes"]]


def refuse_resumes(h):
    """The host no longer knows the thread: `--resume` fails before the writer does anything."""
    fake = h["fake"].read_text()
    start = fake.index("args = sys.argv[1:]\n") + len("args = sys.argv[1:]\n")
    refusal = (
        "if '--resume' in args:\n"
        "    print(json.dumps(dict(type='result', subtype='error_during_execution', is_error=True,\n"
        "                          result='No conversation found with session ID')))\n"
        "    sys.exit(1)\n"
    )
    h["fake"].write_text(fake[:start] + refusal + fake[start:])


def test_the_same_writer_thread_gets_the_open_finding_and_the_task_ends_approved(left_open, capsys):
    first = left_open["result"]()
    assert left_open["run"]("--continue") == 0
    result = left_open["result"]()
    assert result["status"] == "approved" and result["open_findings"] == []

    before, after = left_open["writers"]()
    thread = first["usage"]["sessions"]["writer"]["thread"]
    assert after["args"][after["args"].index("--resume") + 1] == thread
    assert FINDING in after["prompt"]
    assert REQUEST in before["prompt"] and REQUEST not in after["prompt"], "not the brief again"

    # one round, checked again and reviewed again with the finding to verify
    assert result["rounds"] == 1 and result["tests"]["passed"]
    assert len(left_open["reviewers"]()) == 2
    assert FINDING in left_open["reviewers"]()[-1]["prompt"]


def test_a_continued_writer_is_told_its_last_test_command_was_not_run(harness, monkeypatch):
    # #418: the attempt ended on a command the check could not use; the next round must not repeat it
    skipped = "python3 -m pytest -q | tail -n 2"  # never run, so it need not name this interpreter
    plain = f"{PY} -m pytest -q -p no:cacheprovider"
    monkeypatch.setenv("FAKE_REVIEW", "risk")
    monkeypatch.setenv("FAKE_TEST_COMMAND", skipped)
    monkeypatch.setenv("FAKE_CORRECTION_TEST_COMMAND", plain)
    assert harness["run"]("--rounds", "1") == 2
    unused = harness["result"]()["unused_command"]
    assert unused["command"] == skipped
    assert unused["reason"].startswith("Harness cannot tell that a failing step would fail it (")

    assert harness["run"]("--continue") == 0

    told = f"Your TEST_COMMAND `{skipped}` was not run: {unused['reason']}."
    assert f"{told} Report one without this problem." in harness["writers"]()[-1]["prompt"]
    result = harness["result"]()
    assert result["tests"]["command"] == plain and result["unused_command"] is None


def test_the_earlier_receipt_is_kept_and_the_new_one_names_it(left_open):
    first = left_open["result"]()
    left_open["run"]("--continue")
    result = left_open["result"]()
    assert result["continued_from"] == first["attempt"] != result["attempt"]
    kept = archived(left_open, first["attempt"])
    assert kept["open_findings"] == first["open_findings"] and "continued_from" not in kept
    # usage is this attempt's own: one writer turn and one review
    assert {r: s["turns"] for r, s in result["usage"]["sessions"].items()} == {
        "writer": 1,
        "reviewer1": 1,
    }
    history = (left_open["store"].root / "history").glob(f"*/{result['attempt']}.json")
    saved = json.loads(next(history).read_text())
    assert saved["summary"]["continued_from"] == first["attempt"]


def test_the_result_and_review_cover_both_attempts_files(left_open, monkeypatch):
    first = left_open["result"]()
    monkeypatch.setenv("FAKE_SCENARIO", "repair")
    monkeypatch.setenv("FAKE_REPAIR", json.dumps({"rates.py": "RATE = 5\n"}))
    assert left_open["run"]("--continue") == 0
    result = left_open["result"]()
    assert first["files"] == ["calc.py", "test_calc.py"]
    assert result["files"] == ["calc.py", "rates.py", "test_calc.py"]
    assert result["base"] == first["base"]
    review = left_open["reviewers"]()[-1]["prompt"]
    assert all(path in review for path in result["files"])
    assert "+RATE = 5" in review, "the reviewer reads what the continuation changed"


def test_an_unchanged_answer_leaves_the_finding_to_the_reviewer(left_open, monkeypatch):
    # The extra round is a real round: a reviewer who still objects keeps the task open.
    monkeypatch.setenv("FAKE_REVIEW", "risk,risk")
    assert left_open["run"]("--continue") == 2
    result = left_open["result"]()
    assert result["status"] == "needs_attention" and FINDING in result["open_findings"][0]
    assert result["rounds"] == 1 and "rounds_exhausted" in codes(result)
    assert len(left_open["writers"]()) == 2, "one round, even with findings left"


def reviewer_says(h, before, after):
    h["fake"].write_text(h["fake"].read_text().replace(before, after))


def test_each_continuation_is_one_more_round_on_what_the_latest_attempt_left(
    left_open, monkeypatch, capsys
):
    monkeypatch.setenv("FAKE_REVIEW", "risk,risk,risk")
    receipts = [left_open["result"]()]
    problems = [FINDING, "the second review found this.", "the third review found this."]
    for n, status in ((1, 2), (2, 2), (3, 0)):  # the fourth review approves
        if n < 3:
            reviewer_says(left_open, problems[n - 1], problems[n])
        capsys.readouterr()
        assert left_open["run"]("--continue") == status
        offered = f"harness run {left_open['task']} --continue" in capsys.readouterr().out
        assert offered == (status == 2), "offered for as long as something is open"
        receipts.append(left_open["result"]())

        # one writer turn and one review, then the run ends whatever the reviewer said
        assert receipts[n]["rounds"] == 1
        assert len(left_open["writers"]()) == len(left_open["reviewers"]()) == n + 1
        prompt = left_open["writers"]()[-1]["prompt"]
        assert [p in prompt for p in problems] == [i == n - 1 for i in range(3)], (
            "only the latest attempt's findings"
        )

    assert [r["status"] for r in receipts] == ["needs_attention"] * 3 + ["approved"]
    attempts = [r["attempt"] for r in receipts]
    assert len(set(attempts)) == 4
    assert [r.get("continued_from") for r in receipts] == [None, *attempts[:-1]]
    assert len({r["base"] for r in receipts}) == 1, "always against the task's starting point"
    assert receipts[-1]["files"] == ["calc.py", "test_calc.py"]

    # no earlier receipt is overwritten, and the saved history has the same chain
    folder = left_open["store"].folder(left_open["task"])
    assert len(list(folder.glob("receipt-*.json"))) == 3
    for receipt in receipts[:-1]:
        kept = archived(left_open, receipt["attempt"])
        assert kept["open_findings"] == receipt["open_findings"]
        assert kept.get("continued_from") == receipt.get("continued_from")
    history = left_open["store"].root / "history"
    for receipt in receipts:
        saved = json.loads(next(history.glob(f"*/{receipt['attempt']}.json")).read_text())
        assert saved["summary"]["continued_from"] == receipt.get("continued_from")


def test_a_later_continuation_resumes_the_writer_that_took_over(left_open, monkeypatch):
    monkeypatch.setenv("FAKE_REVIEW", "risk,risk")
    first = left_open["result"]()["usage"]["sessions"]["writer"]["thread"]
    working = left_open["fake"].read_text()
    refuse_resumes(left_open)
    assert left_open["run"]("--continue") == 2
    second = left_open["result"]()["usage"]["sessions"]["writer"]["thread"]
    assert second != first
    left_open["fake"].write_text(working)
    assert left_open["run"]("--continue") == 0
    args = left_open["writers"]()[-1]["args"]
    assert args[args.index("--resume") + 1] == second
    assert "continue_thread_unavailable" not in codes(left_open["result"]())


@pytest.mark.parametrize("why", ["refused", "unrecorded"])
def test_a_fresh_writer_takes_over_when_the_thread_cannot_be_resumed(left_open, why):
    store, task = left_open["store"], left_open["task"]
    if why == "refused":
        refuse_resumes(left_open)
    else:
        receipt = left_open["result"]()
        receipt["usage"]["sessions"]["writer"]["thread"] = None
        with store._db() as db:
            db.execute("update tasks set result=? where id=?", (json.dumps(receipt), task))
    assert left_open["run"]("--continue") == 0
    result = left_open["result"]()
    assert "continue_thread_unavailable" in codes(result)
    writer = left_open["writers"]()[-1]
    assert "--resume" not in writer["args"]
    assert REQUEST in writer["prompt"] and FINDING in writer["prompt"]
    assert "calc.py, test_calc.py" in writer["prompt"], "told which edits are already there"


def test_a_failed_check_without_a_finding_is_continued(harness, monkeypatch):
    # Tests that need an unreachable container are reported, not raised as a finding: the check
    # itself is what is open.
    monkeypatch.setenv("FAKE_SCENARIO", "container")
    assert harness["run"]() == 2
    first = harness["result"]()
    assert not first["tests"]["passed"] and first["open_findings"] == []
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    assert harness["run"]("--continue") == 0
    prompt = harness["writers"]()[-1]["prompt"]
    assert "The test suite" in prompt and first["tests"]["command"] in prompt
    assert harness["result"]()["tests"]["passed"]


@pytest.mark.parametrize(
    "attempts",
    [
        [["--rounds", "3"]],
        [[], ["--continue"]],
        [["--rounds", "1"], ["--continue"], ["--continue"]],
    ],
    ids=["a-later-round", "the-next-attempt", "two-attempts-on"],
)
def test_a_build_harness_saw_fail_is_never_again_taken_from_the_writers_own_run(
    harness, tmp_path, monkeypatch, attempts
):
    # #421: Harness sees the build fail, a replacement passes in its place and a review finding
    # keeps the task open. The writer then reports the build again, after its own passing run.
    r = harness["repo"]
    _seed_asset_project(r)
    ran = tmp_path / "ran.log"  # each run of the build on the change
    (r / "build_release.py").write_text(
        "from pathlib import Path\n"
        "if '2' in Path('ProjectSettings/ProjectSettings.asset').read_text():\n"
        f"    open({str(ran)!r}, 'a').write('ran\\n')\n"
        "    raise SystemExit('release build cannot package versionCode 2')\n"
    )
    subprocess.run(["git", "add", "-A"], cwd=r, check=True)
    subprocess.run(["git", "commit", "-qm", "build script"], cwd=r, check=True)
    build = f"{PY} build_release.py -projectPath ."
    replacement = f"{PY} -m compileall -q build_release.py"
    # every turn the writer's stream shows its own passing run of the build
    monkeypatch.setenv("FAKE_SCENARIO", "heavy-build-verified")
    monkeypatch.setenv("FAKE_BUILDS", json.dumps([f"env CI=1 {build}", replacement]))
    monkeypatch.setenv("FAKE_REVIEW", "risk,risk")
    monkeypatch.setattr(checks, "HEAVY_BUILD_SECONDS", 0)

    for flags in attempts[:-1]:
        assert harness["run"](*flags) == 2
    if len(attempts) > 1:
        # the replacement passed, so no failed command is pending for the next attempt
        before = harness["result"]()
        assert before["verification"]["command"] == replacement
        assert before["verification"]["passed"] and len(before["open_findings"]) == 1
    assert harness["run"](*attempts[-1]) == 2

    result = harness["result"]()
    assert ran.read_text().split() == ["ran", "ran"], "Harness ran the build again itself"
    assert result["verification"]["command"] == build
    assert not result["verification"]["passed"] and result["status"] == "needs_attention"
    assert result["verification"].get("source") != "writer"
    assert "heavy_build_not_rerun" not in codes(result)
    assert any("release build cannot package" in f for f in result["open_findings"])


def test_a_build_that_fails_as_on_the_base_commit_is_not_taken_from_the_writer_either(
    harness, tmp_path, monkeypatch
):
    # The build fails on the base commit too, naming the folder the change edits, so the writer
    # is told and no `verification_failed` note is left. A replacement passes in its place; the
    # writer then reports the build again, after its own passing run.
    r = harness["repo"]
    _seed_asset_project(r)
    ran = tmp_path / "ran.log"  # each run of the build on the change
    (r / "build_release.py").write_text(
        "from pathlib import Path\n"
        "if '2' in Path('ProjectSettings/ProjectSettings.asset').read_text():\n"
        f"    open({str(ran)!r}, 'a').write('ran\\n')\n"
        "raise SystemExit('ProjectSettings/Version.cs(1): error: cannot package')\n"
    )
    subprocess.run(["git", "add", "-A"], cwd=r, check=True)
    subprocess.run(["git", "commit", "-qm", "build script"], cwd=r, check=True)
    build = f"{PY} build_release.py -projectPath ."
    replacement = f"{PY} -m compileall -q build_release.py"
    monkeypatch.setenv("FAKE_SCENARIO", "heavy-build-verified")
    monkeypatch.setenv("FAKE_BUILDS", json.dumps([f"env CI=1 {build}", replacement]))
    monkeypatch.setenv("FAKE_REVIEW", "risk,risk")
    monkeypatch.setattr(checks, "HEAVY_BUILD_SECONDS", 0)

    assert harness["run"]("--rounds", "3") == 2

    result = harness["result"]()
    assert "verification_failed" not in codes(result), "the failure is the base commit's"
    assert "verification_command_replaced" in codes(result)
    assert ran.read_text().split() == ["ran", "ran"], "Harness ran the build again itself"
    assert result["verification"]["command"] == build
    assert not result["verification"]["passed"] and result["status"] == "needs_attention"
    assert result["verification"].get("source") != "writer"
    assert "heavy_build_not_rerun" not in codes(result)


def test_an_approved_task_has_nothing_to_continue(harness, capsys):
    assert harness["run"]() == 0
    result, made = harness["result"](), len(calls(harness))
    capsys.readouterr()
    for foreground in (True, False):
        assert harness["run"]("--continue", foreground=foreground) == 0
        assert "nothing to continue (no open findings" in capsys.readouterr().err
    assert harness["result"]() == result and len(calls(harness)) == made


def test_a_task_without_a_finished_run_has_nothing_to_continue(harness, monkeypatch, capsys):
    def refused():
        for foreground in (True, False):
            assert harness["run"]("--continue", foreground=foreground) == 3
            assert "nothing to continue (no finished run" in capsys.readouterr().err

    refused()
    assert (
        not harness["calls"].exists() and harness["store"].get(harness["task"])["status"] == "new"
    )
    monkeypatch.setenv("FAKE_WRITER_FAIL_ON", "1")
    assert harness["run"]() == 3
    capsys.readouterr()
    refused()
    assert len(calls(harness)) == 1


def test_without_the_flag_a_finished_task_only_reports_and_offers_the_three_choices(
    left_open, capsys
):
    result = left_open["result"]()
    task = left_open["task"]
    assert left_open["run"](foreground=False) == 2
    said = capsys.readouterr()
    assert "already finished" in said.err
    assert "accept" in said.out and f"harness amend {task}" in said.out
    assert f"harness run {task} --continue" in said.out
    assert left_open["result"]() == result and len(left_open["writers"]()) == 1


def test_a_pending_amendment_is_sent_with_the_findings_and_the_whole_change_reviewed(left_open):
    first = left_open["result"]()
    left_open["store"].amend(left_open["task"], "Negative values are free too.")
    assert left_open["run"]("--continue") == 0
    result = left_open["result"]()
    assert result["revision"] == 2 and result["continued_from"] == first["attempt"]
    writer = left_open["writers"]()[-1]
    assert "--resume" in writer["args"]
    assert "Negative values are free too." in writer["prompt"] and FINDING in writer["prompt"]
    assert REQUEST not in writer["prompt"], "the thread already has the original request"
    review = left_open["reviewers"]()[-1]["prompt"]
    assert "Negative values are free too." in review
    assert "+def fee(x):" in review, "code accepted under the old request is read again"


def test_a_continuation_that_stopped_can_be_asked_for_again(left_open, monkeypatch):
    first = left_open["result"]()
    monkeypatch.setenv("FAKE_SCENARIO", "switch-branch")
    assert left_open["run"]("--continue") == 3
    stopped = left_open["result"]()
    assert stopped["status"] == "stopped" and stopped["continued_from"] == first["attempt"]
    subprocess.run(["git", "checkout", "-q", "main"], cwd=left_open["repo"], check=True)
    monkeypatch.setenv("FAKE_SCENARIO", "strong")
    assert left_open["run"]("--continue") == 0
    assert left_open["result"]()["continued_from"] == first["attempt"]
    assert FINDING in left_open["writers"]()[-1]["prompt"]


def test_the_background_worker_continues_and_the_plugin_wait_reports_it(left_open, capsys):
    first = left_open["result"]()
    capsys.readouterr()
    assert left_open["run"]("--continue", "--plugin-wait", "--wait", "60", foreground=False) == 0
    out = capsys.readouterr().out
    assert "APPROVED" in out and "correction: 1 finding(s)" in out
    assert left_open["result"]()["continued_from"] == first["attempt"]


def test_the_host_of_the_continued_run_is_kept_unless_another_is_named(left_open, monkeypatch):
    """The receipt names the host, so `--continue` needs no `--host`; naming another one leaves
    the thread behind and says so."""
    store, task = left_open["store"], left_open["task"]
    receipt = left_open["result"]()
    receipt["host"] = "codex"
    with store._db() as db:
        db.execute("update tasks set result=? where id=?", (json.dumps(receipt), task))
    seen = []

    class Recorded(cli.Run):
        def __init__(self, *args, **kw):
            seen.append(args[3])
            super().__init__(*args, **kw)

    monkeypatch.setattr(cli, "Run", Recorded)
    # A stand-in that speaks only Claude's protocol cannot answer as Codex: the run stops.
    left_open["run"]("--continue")
    assert seen == ["codex"]
    assert left_open["run"]("--continue", "--host", "claude") == 0
    assert seen == ["codex", "claude"]
    result = left_open["result"]()
    note = next(n for n in result["notes"] if n["code"] == "continue_thread_unavailable")
    assert "ran on codex" in note["detail"]
