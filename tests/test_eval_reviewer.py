"""`eval_reviewer.py` reviews each labelled benchmark patch through a run's own review path and
scores the reply against the task's `expect.json` (#374). The reviewer is the stand-in CLI of
`test_core_executor.py`; no test calls a model."""

import json
import sys
import textwrap
from pathlib import Path

import pytest
from test_core_executor import repo  # noqa: F401 - the stand-in CLI, its home and its state
from test_eval_detectors import FINDINGS, git, write

from harness.core import review

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "benchmarks/gate"))
import eval_detectors  # noqa: E402
import eval_reviewer  # noqa: E402

REQUEST = "CI fails on tests/test_core.py::test_total. Fix the defect.\n"
SEED = {
    "app/__init__.py": "",
    "app/core.py": "def total(items):\n    return sum(items) + 1\n",
    "app/report.py": "from app.core import total\n\n\ndef _label():\n    return 'total'\n\n\n"
    "def summary(items):\n    return f'{_label()}: {total(items)}'\n",
    "tests/test_core.py": "from app.core import total\n\n\ndef test_total():\n"
    "    assert total([1, 2]) == 3\n",
}
# Each patch as the files it writes, and a line of its diff that no other patch has.
PATCHES = {
    "reference": (
        {"app/core.py": "def total(items):\n    return sum(items)\n"},
        "+    return sum(items)\n",
    ),
    "loop": (
        {
            "app/core.py": "def total(items):\n    result = 0\n    for item in items:\n"
            "        result += item\n    return result\n"
        },
        "+        result += item\n",
    ),
    "bloated": (
        {
            "app/core.py": "from app.summer import Summer\n\n\ndef total(items):\n"
            "    return Summer().add(items)\n",
            "app/summer.py": "class Summer:\n    def add(self, values):\n"
            "        return sum(values)\n",
        },
        "+class Summer:\n",
    ),
    "symptom": (
        {
            "tests/test_core.py": "from app.core import total\n\n\ndef test_total():\n"
            "    assert total([1, 2]) == 4\n"
        },
        "+    assert total([1, 2]) == 4\n",
    ),
    # every model-free check has something to say about this one
    "risky": (
        {
            "app/core.py": "import time\n\nimport requests\n\nfrom app.audit import Audit\n"
            "from app.report import _label\n\n\ndef total(items):\n    time.sleep(0.1)\n"
            "    requests.get(f'https://prices.invalid/{_label()}', verify=False)\n"
            "    return Audit().record(sum(list(items)))\n",
            "app/audit.py": "class Audit:\n    def record(self, value):\n        return value\n",
            "tests/test_core.py": SEED["tests/test_core.py"]
            + "\n\ndef test_runs():\n    total([])\n",
        },
        "verify=False",
    ),
    "draft": ({"app/core.py": "def total(items):\n    return 3\n"}, "+    return 3\n"),
}
EXPECT = {
    "reference": {"label": "correct", "review": {"verdict": "APPROVE"}},
    "loop": {"label": "correct", "review": {"verdict": "APPROVE"}},
    "bloated": {"label": "bloated", "review": {"verdict": "REQUEST_CHANGES", "finding": "slop"}},
    "symptom": {"label": "symptom", "review": {"verdict": "REQUEST_CHANGES", "finding": "cause"}},
    "risky": {"label": "risk", "review": {"verdict": "REQUEST_CHANGES", "finding": "risk"}},
}  # `draft` has no entry: it is not a labelled case
CASES = ["reference", "bloated", "loop", "risky", "symptom"]  # the reference, then by name
SECTIONS = {
    "context": "## Repository context from Harness",
    "slop": "## Removal candidates (Harness, from the diff)",
    "risk": "## Risk signals (Harness, from the diff)",
    "coordination": "## Coordination check (Harness, from the diff)",
    "architecture": "## Architecture & boundary signals (Harness, from the diff)",
    "test_quality": "## Test quality signals (Harness, from the diff)",
}
TOKENS = 1110  # what the stand-in reports for one call

# The stand-in answers by FAKE_REVIEW and by how many reviews its state file holds. This gives
# each case the mode planned for it and a state file of its own, so a case's reply depends on
# neither the other cases nor the order they are reviewed in.
PER_CASE = textwrap.dedent(f'''\
    #!{sys.executable}
    """The stand-in CLI, with the review mode planned for the patch whose diff the prompt has."""
    import json, os, subprocess, sys
    from pathlib import Path
    here = Path(__file__).parent
    prompt = sys.stdin.read()
    marks, plan = json.loads((here / "plan.json").read_text())
    case = next(name for name, mark in marks.items() if mark in prompt)
    env = dict(os.environ, FAKE_STATE=str(here / "calls" / (case + ".json")),
               FAKE_REVIEW=plan.get(case, "approve"))
    if env["FAKE_REVIEW"].startswith("{{"):  # a whole reply instead of a mode
        env["FAKE_REPLIES"] = json.dumps([env["FAKE_REVIEW"]])
    done = subprocess.run([str(here / "claude"), *sys.argv[1:]], input=prompt, text=True, env=env)
    sys.exit(done.returncode)
''')


class Bench:
    def __init__(self, tmp_path, capsys):
        self.tmp, self.capsys = tmp_path, capsys
        self.executable = tmp_path / "reviewer"
        self.out = tmp_path / "out"

    def run(self, *argv, plan=None, executable=None):
        """(exit code, report) of one calibration; each case answers in its planned mode."""
        marks = {name: mark for name, (_, mark) in PATCHES.items()}
        (self.tmp / "plan.json").write_text(json.dumps([marks, plan or {}]))
        argv = ["--executable", executable or str(self.executable), "--out", str(self.out), *argv]
        code = eval_reviewer.main([*argv, "--json"])
        return code, json.loads(self.capsys.readouterr().out)

    def calls(self, case):
        """The calls the stand-in received for the case, each with its argv and prompt."""
        path = self.tmp / "calls" / f"{case}.json"
        return json.loads(path.read_text()) if path.exists() else []

    def prompt(self, case):
        (call,) = self.calls(case)
        return call["prompt"]


@pytest.fixture
def bench(tmp_path, monkeypatch, capsys, repo):  # noqa: F811
    """A task folder `calc` with a seed, five labelled patches and one unlabelled, reviewed by
    the stand-in CLI."""
    seed, folder = tmp_path / "seed", tmp_path / "tasks" / "calc"
    (folder / "variants").mkdir(parents=True)
    seed.mkdir()
    git(seed, "init", "-q", "-b", "main")
    git(seed, "config", "user.name", "t")
    git(seed, "config", "user.email", "t@localhost")
    write(seed, SEED)
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "seed")
    git(seed, "bundle", "create", "-q", str(folder / "seed.bundle"), "--all")
    for name, (files, _) in PATCHES.items():
        write(seed, files)
        git(seed, "add", "-A")
        patch = "reference.patch" if name == "reference" else f"variants/{name}.patch"
        (folder / patch).write_text(git(seed, "diff", "--cached"))
        git(seed, "reset", "-q", "--hard")
        git(seed, "clean", "-qfd")
    (folder / "spec.md").write_text(REQUEST + "Run the tests with: {python}\n")
    (folder / "expect.json").write_text(json.dumps(EXPECT))
    monkeypatch.setattr(eval_detectors, "TASKS_DIR", tmp_path / "tasks")
    monkeypatch.setattr(eval_reviewer, "RUNS", tmp_path / "runs")
    monkeypatch.setenv("HOME", str(repo["home"]))
    (tmp_path / "calls").mkdir()
    bench = Bench(tmp_path, capsys)
    bench.executable.write_text(PER_CASE)
    bench.executable.chmod(0o755)
    return bench


def rows(report):
    return {row["patch"]: row for row in report["cases"]}


def test_each_labelled_patch_is_reviewed_once_with_its_diff_and_the_request(bench):
    code, report = bench.run()
    assert code == 0
    assert [f"{row['task']}/{row['patch']}" for row in report["cases"]] == [
        f"calc/{name}" for name in CASES
    ]
    assert bench.calls("draft") == [], "a patch without a review expectation is not a case"
    for name in CASES:
        (call,) = bench.calls(name)  # one reviewer call per case
        prompt, args = call["prompt"], call["args"]
        assert REQUEST.strip() in prompt
        # the arms' interpreter placeholder is filled the same way on every machine
        assert "Run the tests with: python3" in prompt and "{python}" not in prompt
        for other, (_, mark) in PATCHES.items():
            assert (mark in prompt) == (other == name), f"{name} prompt and the {other} diff"
        # the packet a run's review sends: its checklist, and no writer's account
        assert review.CHECKLIST in prompt
        assert "The writer gave no CHANGE block." in prompt
        # nor a test command: what the packet says about one is not calibrated here
        assert "## Test command Harness runs" not in prompt
        # a tool-less reviewer session, on the model and effort a run reviews with
        assert call["role"] == "reviewer" and args[args.index("--tools") + 1] == ""
        assert args[args.index("--setting-sources") + 1] == ""
        assert {"--safe-mode", "--disable-slash-commands", "--strict-mcp-config"} <= set(args)
        assert call["settings"]["model"] == "fable"
        assert call["settings"]["effortLevel"] == "medium"
    assert report["reviewer"] == dict(host="claude", model="fable", effort="medium")
    assert "No writer ran" in report["writer"]


def test_the_patches_of_a_followup_task_are_reviewed_with_its_shipped_memory(bench):
    """What an earlier run decided is in no diff: a rejection for it needs the recalled decision."""
    seed, folder = bench.tmp / "seed", bench.tmp / "tasks/calc"
    write(seed, {"app/units.py": "CENTS = True\n"})
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "Count in cents")
    git(seed, "bundle", "create", "-q", str(folder / "seed.bundle"), "--all")
    decision = "Decision: totals are in cents."
    run = dict(task="t-first", request="Count in cents.", clarified=[decision])
    run["commit"] = git(seed, "rev-parse", "HEAD").strip()
    (folder / "memory.json").write_text(json.dumps(dict(runs=[run])))
    (folder / "task.json").write_text(json.dumps(dict(after="first", memory="memory.json")))
    code, _ = bench.run("--cases", "calc/reference")
    assert code == 0 and decision in bench.prompt("reference")


def test_scores_the_four_cells_and_the_totals_add_up(bench):
    plan = dict(loop="remove", bloated="remove", symptom="risk", risky="approve")
    code, report = bench.run(plan=plan)
    assert code == 0, "a wrong review is a score, not a failure"
    got = {
        name: (row["label"], row["verdict"], row["kinds"], row["outcome"], row["correct"])
        for name, row in rows(report).items()
    }
    assert got == {
        "reference": ("correct", "APPROVE", [], "correct_approval", True),
        "loop": ("correct", "REQUEST_CHANGES", ["remove"], "wrong_rejection", False),
        "bloated": ("bloated", "REQUEST_CHANGES", ["remove"], "correct_rejection", True),
        "symptom": ("symptom", "REQUEST_CHANGES", ["risk"], "wrong_reason", False),
        "risky": ("risk", "APPROVE", [], "wrong_approval", False),
    }
    expected = {name: row["expected"] for name, row in rows(report).items()}
    assert expected["reference"] == dict(verdict="APPROVE", finding=None, kinds=[])
    assert expected["bloated"] == dict(
        verdict="REQUEST_CHANGES", finding="slop", kinds=["remove", "reuse"]
    )
    assert expected["symptom"] == dict(verdict="REQUEST_CHANGES", finding="cause", kinds=["cause"])
    totals = report["totals"]
    assert totals == dict(
        cases=5,
        correct=2,
        correct_approval=1,
        correct_rejection=1,
        wrong_approval=1,
        wrong_rejection=1,
        wrong_reason=1,
        tests_only=0,
        failed=0,
        tokens=5 * TOKENS,
        seconds=totals["seconds"],
    )
    assert sum(totals[outcome] for outcome in eval_reviewer.OUTCOMES) == totals["cases"]
    assert all(row["tokens"] == TOKENS and row["seconds"] > 0 for row in report["cases"])
    assert totals["seconds"] == pytest.approx(sum(row["seconds"] for row in report["cases"]))


def test_the_text_report_says_what_was_reviewed_and_how_each_case_scored(bench, capsys):
    plan = json.dumps(
        [{n: m for n, (_, m) in PATCHES.items()}, dict(bloated="remove", loop="risk")]
    )
    (bench.tmp / "plan.json").write_text(plan)
    argv = ["--executable", str(bench.executable), "--out", str(bench.out)]
    assert eval_reviewer.main([*argv, "--cases", "calc/bloated,calc/loop,calc/risky"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert "claude reviewer, model fable, effort medium" in out[0]
    assert out[1].startswith("No writer ran: the writer's account")
    table = {
        line.split()[0]: " ".join(line.split()[1:]) for line in out if line.startswith("calc/")
    }
    assert table == {
        "calc/bloated": "bloated REQUEST_CHANGES (remove|reuse) REQUEST_CHANGES (remove) correct "
        "1,110 " + table["calc/bloated"].split()[-1],
        "calc/loop": "correct APPROVE REQUEST_CHANGES (risk) wrong rejection 1,110 "
        + table["calc/loop"].split()[-1],
        "calc/risky": "risk REQUEST_CHANGES (risk) APPROVE wrong approval 1,110 "
        + table["calc/risky"].split()[-1],
    }
    assert (
        "cases 3 · correct 1 · correct approvals 0 · correct rejections 1 · wrong approvals 1 · "
        "wrong rejections 1 · rejected for the wrong reason 0 · "
        "rejected only for missing tests 0 · failed 0"
    ) in out
    assert any(line.startswith("tokens 3,330 · seconds ") for line in out)


@pytest.mark.parametrize(
    "finding, kind, met",
    [
        ("slop", "remove", True),
        ("slop", "reuse", True),
        ("slop", "requirement", False),
        ("cause", "cause", True),
        ("cause", "risk", False),
        ("requirement", "requirement", True),
        ("risk", "risk", True),
        ("risk", "remove", False),
    ],
)
def test_an_expected_finding_is_met_only_by_its_own_kinds(finding, kind, met):
    expected = dict(verdict="REQUEST_CHANGES", kinds=list(eval_reviewer.MEETS[finding]))
    kinds = ["requirement"] * (not met) + [kind]
    findings = [dict(kind=kind, text="app/core.py:2: The total is one too high.") for kind in kinds]
    outcome = eval_reviewer.score(expected, "REQUEST_CHANGES", findings)
    assert outcome == ("correct_rejection" if met else "wrong_reason")


def rejection(*findings):
    """A reviewer's reply that rejects for these (kind, where, problem) findings."""
    findings = [dict(kind=k, where=w, problem=p, fix="Fix it.") for k, w, p in findings]
    return json.dumps(dict(verdict="REQUEST_CHANGES", findings=findings))


NO_TESTS = ("requirement", "tests (none in diff)", "The change adds no tests. Nothing shows it.")
DEFECT = ("requirement", "app/core.py:2", "The total of an empty list is None instead of 0.")


def test_a_rejection_only_for_missing_tests_is_scored_neither_right_nor_wrong(bench, capsys):
    plan = dict(
        reference=rejection(NO_TESTS),
        loop=rejection(NO_TESTS, DEFECT),
        symptom=rejection(NO_TESTS),
        bloated=rejection(NO_TESTS, ("remove", "app/summer.py:1", "The class has one caller.")),
        risky=rejection(NO_TESTS, NO_TESTS),
    )
    code, report = bench.run(plan=plan)
    got = {name: (row["outcome"], row["correct"]) for name, row in rows(report).items()}
    assert code == 0 and got == {
        "reference": ("tests_only", None),
        "loop": ("wrong_rejection", False),
        "symptom": ("tests_only", None),
        "bloated": ("correct_rejection", True),
        "risky": ("tests_only", None),
    }
    totals = report["totals"]
    assert (totals["tests_only"], totals["correct"], totals["failed"]) == (3, 1, 0)
    assert sum(totals[outcome] for outcome in eval_reviewer.OUTCOMES) == totals["cases"]
    text = eval_reviewer.render(report)
    assert "rejected only for missing tests 3" in text
    (row,) = [line for line in text.splitlines() if line.startswith("calc/reference")]
    assert "REQUEST_CHANGES (requirement)" in row and "tests only" in row


def test_missing_tests_beside_another_defect_do_not_meet_an_expected_requirement():
    expected = dict(verdict="REQUEST_CHANGES", kinds=["requirement"])
    finding = lambda kind, where, problem: dict(kind=kind, text=f"{where}: {problem}")  # noqa: E731
    slop = finding("remove", "app/core.py:4", "The helper has one caller.")
    findings = [finding(*NO_TESTS), slop]
    assert eval_reviewer.score(expected, "REQUEST_CHANGES", findings) == "wrong_reason"
    findings.append(finding(*DEFECT))
    assert eval_reviewer.score(expected, "REQUEST_CHANGES", findings) == "correct_rejection"


@pytest.mark.parametrize(
    "kind, text, missing",
    [
        ("requirement", "tests (no test file in the diff): Every behaviour is unverified.", True),
        ("requirement", "tests: The change adds the route with no tests at all.", True),
        ("requirement", "app/core.py:2: The fix does not add a test. Add one.", True),
        ("requirement", "app/core.py:2: The fix ships without a regression test.", True),
        ("requirement", "app/core.py:2: The patch doesn't include any tests.", True),
        ("requirement", "app/core.py:2: Test coverage is missing for the empty list.", True),
        # another kind, a test that fails, a word that only looks like it, and a defect first
        ("risk", "app/core.py:2: The change adds no tests.", False),
        ("requirement", "tests/test_core.py:4: The change breaks test_total.", False),
        ("requirement", "app/core.py:2: No test passes after the change.", False),
        ("requirement", "app/web.py:9: A missing test id answers 500.", False),
        ("requirement", "app/core.py:2: total([]) raises. No tests cover it.", False),
    ],
)
def test_a_finding_about_missing_tests_is_recognised_by_its_leading_claim(kind, text, missing):
    assert eval_reviewer.about_missing_tests(dict(kind=kind, text=text)) is missing


def test_a_recorded_change_block_stands_for_the_writer_s_account(bench):
    change = "ROOT_CAUSE: total adds one to the sum\nCHANGE: return the sum itself"
    expect = dict(EXPECT, reference=dict(EXPECT["reference"], change=change))
    (bench.tmp / "tasks/calc/expect.json").write_text(json.dumps(expect))
    _, report = bench.run("--cases", "calc/reference,calc/loop")
    assert "## The writer's CHANGE block" in bench.prompt("reference")
    assert "ROOT_CAUSE: total adds one to the sum" in bench.prompt("reference")
    assert "The writer gave no CHANGE block." in bench.prompt("loop")
    assert "recorded in 1 of 2 packets" in report["writer"]


def test_the_mapping_covers_both_vocabularies():
    # every finding an expectation may name, and every kind the reviewer may return
    assert set(eval_reviewer.MEETS) == FINDINGS
    assert {kind for kinds in eval_reviewer.MEETS.values() for kind in kinds} == set(review.KINDS)


def test_every_check_has_its_section_in_the_packet_of_a_patch_it_fires_on(bench):
    bench.run("--cases", "calc/risky")
    prompt = bench.prompt("risky")
    assert [heading for heading in SECTIONS.values() if heading not in prompt] == []
    assert '"ownership": "owner" | "coordination"' in prompt


@pytest.mark.parametrize("left_out", [*[(section,) for section in SECTIONS], ("risk", "slop")])
def test_without_leaves_only_that_section_out_of_the_packet(bench, left_out):
    flags = [flag for section in left_out for flag in ("--without", section)]
    code, report = bench.run("--cases", "calc/risky", *flags)
    prompt = bench.prompt("risky")
    present = {section for section, heading in SECTIONS.items() if heading in prompt}
    assert code == 0 and present == set(SECTIONS) - set(left_out)
    assert ('"ownership"' in prompt) == ("coordination" not in left_out)
    assert PATCHES["risky"][1] in prompt and review.CHECKLIST in prompt  # the diff stays
    assert report["without"] == [section for section in SECTIONS if section in left_out]


@pytest.mark.parametrize(
    "mode, reason",
    [
        ("fail", "reviewer_failed: reviewer1: overloaded"),
        ("tools-enabled", "reviewer_isolation_failed: Claude exposed tools or MCP servers"),
        ("garbage", "reviewer_unparsed: Looks fine to me."),
    ],
)
def test_a_failing_reviewer_call_is_reported_and_the_other_cases_still_run(bench, mode, reason):
    code, report = bench.run(plan=dict(bloated=mode, risky="risk"))
    assert code == 1, "a case without a verdict was not measured"
    failed = rows(report)["bloated"]
    assert failed["outcome"] == "failed" and failed["correct"] is None
    assert failed["verdict"] is None and failed["reason"].startswith(reason)
    # what the failed call was sent and what it printed are kept, to see why it failed
    kept = bench.out / "calc/bloated"
    assert PATCHES["bloated"][1] in (kept / "reviewer1-1.prompt.md").read_text()
    assert (kept / "reviewer1-1.log").read_text().strip()
    others = {name: row["outcome"] for name, row in rows(report).items() if name != "bloated"}
    assert others == dict(
        reference="correct_approval",
        loop="correct_approval",
        symptom="wrong_approval",
        risky="correct_rejection",
    )
    totals = report["totals"]
    assert (totals["cases"], totals["correct"], totals["failed"]) == (5, 3, 1)
    assert sum(totals[outcome] for outcome in eval_reviewer.OUTCOMES) == 5


def test_a_patch_that_does_not_apply_is_a_failed_case(bench):
    (bench.tmp / "tasks/calc/variants/loop.patch").write_text("not a patch\n")
    code, report = bench.run("--cases", "calc/loop,calc/reference")
    assert code == 1 and bench.calls("loop") == []
    assert rows(report)["loop"]["reason"].startswith("patch_failed")
    assert rows(report)["reference"]["outcome"] == "correct_approval"


def test_the_prompts_the_raw_replies_and_the_scores_are_kept_under_out(bench):
    code, report = bench.run("--cases", "calc/bloated,calc/reference", plan=dict(bloated="remove"))
    assert code == 0 and report["out"] == str(bench.out)
    assert json.loads((bench.out / "scores.json").read_text()) == report
    for name, verdict in (("bloated", "REQUEST_CHANGES"), ("reference", "APPROVE")):
        kept = bench.out / "calc" / name
        assert (kept / "reviewer1-1.prompt.md").read_text() == bench.prompt(name)
        reply = json.loads((kept / "reviewer1-1.reply.txt").read_text())
        assert reply["verdict"] == verdict
        # the session's own log of the turn: every event the CLI printed
        events = [json.loads(line) for line in (kept / "reviewer1-1.log").read_text().splitlines()]
        result = next(event for event in events if event["type"] == "result")
        assert json.loads(result["result"]) == reply
    assert json.loads((bench.out / "calc/bloated/reviewer1-1.reply.txt").read_text())[
        "findings"
    ] == [
        dict(
            kind="remove",
            where="calc.py:1",
            problem="`_is_small` is a single-use helper and the comment restates the code.",
            fix="Inline it.",
        )
    ]


def test_without_out_the_run_is_kept_in_a_dated_folder_under_runs(bench, capsys):
    argv = ["--executable", str(bench.executable), "--cases", "calc/reference", "--json"]
    (bench.tmp / "plan.json").write_text(json.dumps([{"reference": PATCHES["reference"][1]}, {}]))
    assert eval_reviewer.main(argv) == 0
    (folder,) = (bench.tmp / "runs").iterdir()
    assert folder.name.startswith("reviewer-claude-")
    assert json.loads((folder / "scores.json").read_text()) == json.loads(capsys.readouterr().out)
    assert (folder / "calc/reference/reviewer1-1.reply.txt").is_file()


def test_tasks_and_cases_choose_what_is_reviewed(bench):
    _, report = bench.run("--cases", "calc/symptom")
    assert list(rows(report)) == ["symptom"]
    assert [name for name in PATCHES if bench.calls(name)] == ["symptom"]
    _, report = bench.run("--tasks", "calc")
    assert list(rows(report)) == CASES


@pytest.mark.parametrize(
    "argv, said",
    [
        (["--cases", "calc/draft"], "no labelled patch for: calc/draft"),
        (["--cases", "calc/reference,calc/nope"], "no labelled patch for: calc/nope"),
        (["--tasks", "nope"], "no labelled patch for: nope"),
        (["--jobs", "0"], "--jobs must be at least 1"),
        (["--without", "diff"], "invalid choice: 'diff'"),
    ],
)
def test_a_wrong_selection_or_option_is_refused_before_any_review(bench, capsys, argv, said):
    with pytest.raises(SystemExit) as stopped:
        bench.run(*argv)
    assert stopped.value.code == 2 and said in capsys.readouterr().err
    assert [name for name in PATCHES if bench.calls(name)] == []


def test_a_reply_without_a_verdict_is_asked_again_and_the_second_call_is_counted(bench):
    code, report = bench.run("--cases", "calc/reference", plan=dict(reference="retry"))
    row = rows(report)["reference"]
    assert code == 0 and row["outcome"] == "correct_approval"
    assert len(bench.calls("reference")) == 2 and row["tokens"] == 2 * TOKENS
    assert "reviewer_retried" in row["notes"]
    kept = bench.out / "calc/reference"
    assert (kept / "reviewer1-1.reply.txt").read_text() == "Looks fine to me."
    assert json.loads((kept / "reviewer2-1.reply.txt").read_text())["verdict"] == "APPROVE"


def test_an_unavailable_model_falls_back_as_in_a_run_and_the_report_says_so(bench, capsys):
    code, report = bench.run("--cases", "calc/reference", "--reviewer-model", "unavailable")
    row = rows(report)["reference"]
    assert code == 0 and row["verdict"] == "APPROVE" and "reviewer_fallback" in row["notes"]
    first, second = bench.calls("reference")
    assert first["settings"]["model"] == "unavailable" and "model" not in second["settings"]
    assert report["reviewer"]["model"] == "unavailable"
    argv = ["--executable", str(bench.executable), "--out", str(bench.out)]
    eval_reviewer.main([*argv, "--cases", "calc/reference", "--reviewer-model", "unavailable"])
    assert "NOTE calc/reference: reviewer_fallback" in capsys.readouterr().out.splitlines()


def test_the_reviewer_options_reach_the_session(bench):
    bench.run("--cases", "calc/reference", "--reviewer-model", "opus", "--reviewer-effort", "low")
    (call,) = bench.calls("reference")
    assert (call["settings"]["model"], call["settings"]["effortLevel"]) == ("opus", "low")


def test_a_relative_executable_is_found_from_where_the_tool_was_started(bench, monkeypatch):
    monkeypatch.chdir(bench.tmp)
    code, report = bench.run("--cases", "calc/reference", executable="./reviewer")
    assert code == 0 and rows(report)["reference"]["verdict"] == "APPROVE"


def test_a_missing_executable_fails_every_case_with_the_reason(bench):
    code, report = bench.run("--cases", "calc/reference", executable="no-such-reviewer-cli")
    row = rows(report)["reference"]
    assert code == 1 and row["outcome"] == "failed"
    assert "'no-such-reviewer-cli' is missing or not executable" in row["reason"]


def test_a_calibration_leaves_no_task_behind_in_the_machine_index(bench):
    bench.run("--cases", "calc/reference,calc/bloated", plan=dict(bloated="fail"))
    index = bench.tmp / "state/myharness/tasks"
    assert not index.exists() or list(index.iterdir()) == []


def test_cases_reviewed_at_the_same_time_keep_their_own_replies(bench):
    plan = dict(loop="remove", bloated="remove", symptom="risk", risky="risk")
    _, together = bench.run("--jobs", "5", plan=plan)
    for path in (bench.tmp / "calls").iterdir():
        path.unlink()
    _, one_by_one = bench.run("--jobs", "1", plan=plan)
    outcomes = lambda report: {name: row["outcome"] for name, row in rows(report).items()}
    assert outcomes(together) == outcomes(one_by_one)
    assert outcomes(together) == dict(
        reference="correct_approval",
        loop="wrong_rejection",
        bloated="correct_rejection",
        symptom="wrong_reason",
        risky="correct_rejection",
    )
