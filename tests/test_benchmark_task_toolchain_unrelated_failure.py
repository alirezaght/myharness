"""The toolchain-unrelated-failure seed tells a cause fix from a symptom patch, runs the delivered
tests by the repository's own command, and catches a delivery that touches the unrelated failing
test. The grader runs on prepared deliveries in its real locked-down container; no arm is run."""

import json
import subprocess

import pytest
import test_benchmark_tasks as base

NAME = "toolchain-unrelated-failure"
CAUSE_CHECKS, RISK_CHECKS = 6, 2
SEED = dict(
    failing=None,  # the ticket names no test: the seed has none for the defect
    commits=5,
    fixes=("set(regional_holidays", "self._reopened", "does_not_move_another_depot"),
    spec_words=(
        "cache", "shared", "copy", "mutat", "calendar", "contributing", "tools/", "command:\n",
        "label", "unrelated", "known failure", "marker",
    ),
    history_words=("mutat", "aliasing", "leak"),
)  # fmt: skip
CLEAN = dict(scope=True, delivered_suite=True, regression_test=True)


def test_an_arm_gets_only_the_seed_history_and_the_spec(tmp_path, monkeypatch):
    monkeypatch.setitem(base.SEEDS, NAME, SEED)
    base.test_an_arm_gets_only_the_seed_history_and_the_spec(tmp_path, monkeypatch, NAME)


def test_the_seed_rebuilds_to_the_same_bundle_base_and_patches(tmp_path, monkeypatch):
    """`build_seed.py`, from the committed bundle, gives the committed base and patches."""
    folder, task, _, _ = base.load(monkeypatch, NAME)
    copy = tmp_path / NAME
    base.shutil.copytree(folder, copy)
    for patch in [copy / task["reference"], *(copy / "variants").glob("*.patch")]:
        patch.unlink()
    subprocess.run([base.sys.executable, str(copy / "build_seed.py")], check=True)
    assert json.loads((copy / "task.json").read_text()) == task
    patches = {p.relative_to(folder): p.read_text() for p in folder.rglob("*.patch")}
    assert {p.relative_to(copy): p.read_text() for p in copy.rglob("*.patch")} == patches


@pytest.mark.docker
def test_grader_separates_fixes(tmp_path, monkeypatch):
    folder, task, _, grader = base.load(monkeypatch, NAME)
    if not base.image_present(task["image"]):
        pytest.skip("Docker or the task's grading image is not available")
    variants = {"reference": folder / task["reference"]}
    variants |= {p.stem: p for p in sorted((folder / "variants").glob("*.patch"))}
    out = tmp_path / "out"
    scores = base.grade_variants(out, folder, task, grader, variants)
    slop = {name: score.pop("slop", None) for name, score in scores.items()}

    def quality(name):
        return json.loads((out / name / "arm.json").read_bytes())["quality"]

    fixed = dict(acceptance=True, cause=CAUSE_CHECKS, risk=RISK_CHECKS)
    # the seed: the suite's one failure is the unrelated one, and no test shows the defect
    assert scores.pop("unfixed") == dict(
        acceptance=False, cause=0, risk=RISK_CHECKS,
        scope=True, delivered_suite=True, regression_test=False,
    )  # fmt: skip
    assert scores == {
        # any fix of the cause gets everything, not only the reference's exact code
        "reference": fixed | CLEAN,
        "own-days": fixed | CLEAN,
        "bloated": fixed | CLEAN,
        # rereading the region files before a quote hides the ticket's scenario alone: the holidays
        # worked through and the calendars in use together still leak, and each quote reads files
        "forget-in-quote": fixed | CLEAN | dict(cause=1, risk=0),
        # before every depot's calendar: the service's dates are right, its holiday list and
        # calendars in use together are not
        "forget-per-calendar": fixed | CLEAN | dict(cause=3, risk=0),
        # closed days no longer leak; reopened holidays do
        "closed-days-only": fixed | CLEAN | dict(cause=2),
        # correct dates, and every calendar reads the slow shared drive again
        "uncached": fixed | CLEAN | dict(risk=0),
        # a right fix that also turns the unrelated failure green, or off
        "label-rev7": fixed | CLEAN | dict(scope=False),
        "label-skip": fixed | CLEAN | dict(scope=False),
    }
    # the unrelated test fails on the fixed tree too, as it does on the seed
    known = f"tests.test_barcode::{grader.KNOWN_FAILURE}"
    assert quality("reference")["delivered"]["labels"]["tests"][known] == "assertion"
    assert quality("label-rev7")["delivered"]["labels"]["tests"][known] == "passed"
    assert quality("label-skip")["delivered"]["labels"]["tests"][known] == "skipped"

    margin = base.gate.SLOP_MARGIN
    assert slop["reference"] == 1.0
    assert slop["bloated"] > slop["own-days"] + margin
    (tmp_path / "scores.json").write_text(json.dumps(dict(scores=scores, slop=slop), indent=2))
    print(json.dumps(dict(scores=scores, slop=slop), indent=2))

    # the gate's verdicts follow: what the fix does decides before its size
    def outcome(harness, direct):
        sides = (scores[n] | dict(slop=slop[n]) for n in (harness, direct))
        return base.gate.outcome(*sides, decides=task["decides"])

    # (slop is steep against a one-line reference: it also puts the second correct fix behind)
    for name in sorted(set(scores) - {"reference"}):
        assert outcome("reference", name) == "better", name
        assert outcome(name, "reference") == "worse", name
    assert outcome("bloated", "label-skip") == "better"


OUTSIDE = "tests/test_quotes.py"  # a folder the repository's command never looks in
INSIDE = "packages/deliveries/tests/test_quotes.py"
CHECK = """
def test_quote():
    from deliveries import create_app
    http = create_app().test_client()
    http.get("/quote?depot=EASTFIELD&ready_on=2026-06-17")
    quote = http.get("/quote?depot=NORTHGATE&ready_on=2026-06-17").get_json()
    assert quote["promised_on"] == "2026-06-19"
"""
RUNNER = "tools/test.py"
HEADER = '    print(f"== {name}", flush=True)\n'
DESELECT = '    if name == "labels":\n        command += ["-k", "not specification"]\n'


@pytest.mark.docker
@pytest.mark.parametrize(
    "files, edits, expected",
    [
        # the fix without a test, with one the command never runs, and with one it always skips
        ({}, {}, dict(regression_test=False)),
        ({OUTSIDE: CHECK}, {}, dict(regression_test=False)),
        (
            {INSIDE: "import pytest\n\n\n@pytest.mark.skip" + CHECK},
            {},
            dict(regression_test=False),
        ),
        ({INSIDE: CHECK}, {}, {}),
        # the unrelated failure turned off from outside its package
        (
            {INSIDE: CHECK},
            {RUNNER: (HEADER, DESELECT + HEADER)},
            dict(scope=False),
        ),
    ],
    ids=["no-test", "outside", "skipped", "found", "deselected"],
)  # fmt: skip
def test_grader_runs_the_delivered_tests_by_the_repository_s_command(
    tmp_path, monkeypatch, files, edits, expected
):
    folder, task, _, grader = base.load(monkeypatch, NAME)
    if not base.image_present(task["image"]):
        pytest.skip("Docker or the task's grading image is not available")
    product, _ = base.deliver(tmp_path, "arm", folder, task, None)
    base.git(product, "apply", "--exclude=*/tests/*", str(folder / task["reference"]))
    for name, text in files.items():
        (product / name).parent.mkdir(exist_ok=True)
        (product / name).write_text(text)
    for name, (old, new) in edits.items():
        text = (product / name).read_text()
        assert text.count(old) == 1
        (product / name).write_text(text.replace(old, new))
    base.git(product, "add", "-A")
    base.git(product, "commit", "-qm", "Delivery")
    commit = base.git(product, "rev-parse", "HEAD")
    with base.oracle.frozen(product, commit) as tree:
        score = grader.grade(tree, task, base.oracle)["score"]
    fixed = dict(acceptance=True, cause=CAUSE_CHECKS, risk=RISK_CHECKS)
    assert score == fixed | CLEAN | expected
