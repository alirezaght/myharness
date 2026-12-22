"""`eval_detectors.py --check` holds each benchmark patch's detector output to its task's
`expect.json` (#374): every difference the file does not record fails, naming the patch and kind."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "benchmarks/gate"))
import eval_detectors  # noqa: E402

LABELS = {"correct", "symptom", "partial", "bloated", "missing_requirement", "risk"}
FINDINGS = {"cause", "requirement", "risk", "slop"}

SEED = {"app/core.py": "def total(items):\n    return sum(items) + 1\n"}
FIX = {"app/core.py": "def total(items):\n    return sum(items)\n"}
BLOATED = {
    "app/core.py": "from app.summer import Summer\n\n\ndef total(items):\n"
    "    return Summer().add(items)\n",
    "app/summer.py": "class Summer:\n    def add(self, items):\n        return sum(items)\n",
}
# what each patch is, with one known miss and one known false alarm
EXPECT = {
    "reference": {
        "label": "correct",
        "misses": {"slop": {"new_file": "A synthetic miss: the reference adds no file."}},
        "review": {"verdict": "APPROVE"},
    },
    "bloated": {
        "label": "bloated",
        "expected": {"slop": ["new_file", "single_use"]},
        "false_alarms": {"slop": {"new_layer": "A synthetic false alarm."}},
        "review": {"verdict": "REQUEST_CHANGES", "finding": "slop"},
    },
}


def git(repo, *args):
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout


def write(repo, files):
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)


@pytest.fixture
def task(tmp_path, monkeypatch):
    """A task folder with a seed, a reference fix, a bloated variant and its `expect.json`."""
    repo, folder = tmp_path / "seed", tmp_path / "tasks" / "sum"
    (folder / "variants").mkdir(parents=True)
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@localhost")
    write(repo, SEED)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "seed")
    git(repo, "bundle", "create", "-q", str(folder / "seed.bundle"), "--all")
    for patch, files in (("reference.patch", FIX), ("variants/bloated.patch", BLOATED)):
        write(repo, files)
        git(repo, "add", "-A")
        (folder / patch).write_text(git(repo, "diff", "--cached"))
        git(repo, "reset", "-q", "--hard")
        git(repo, "clean", "-qfd")
    (folder / "spec.md").write_text("CI fails on tests/test_core.py::test_total. Fix the defect.\n")
    (folder / "expect.json").write_text(json.dumps(EXPECT))
    monkeypatch.setattr(eval_detectors, "TASKS_DIR", tmp_path / "tasks")
    return folder


def check(capsys, *argv):
    code = eval_detectors.main(["--check", *argv])
    return code, capsys.readouterr().out


def test_recorded_expectations_pass_and_give_precision_and_recall(task, capsys):
    code, out = check(capsys, "--json")
    assert code == 0
    report = json.loads(out)
    assert report["failures"] == []
    kinds = {(k["family"], k["kind"]): k for k in report["kinds"]}
    # new_file: fired where expected, missed on the reference
    assert kinds["slop", "new_file"] == dict(
        family="slop", kind="new_file", tp=1, fp=0, fn=1, precision=1.0, recall=0.5
    )
    # new_layer: only a known false alarm
    assert kinds["slop", "new_layer"] == dict(
        family="slop", kind="new_layer", tp=0, fp=1, fn=0, precision=0.0, recall=None
    )
    assert set(kinds) == {("slop", "new_file"), ("slop", "new_layer"), ("slop", "single_use")}


def test_without_check_the_reference_has_its_row(task, capsys):
    assert eval_detectors.main([]) == 0
    out = capsys.readouterr().out
    assert "sum/reference: slop=0[]" in out and "sum/bloated: slop=3" in out


def drop_expected(expect):
    expect["bloated"]["expected"]["slop"].remove("new_file")


def stale_miss(expect):
    drop_expected(expect)
    expect["bloated"]["misses"] = {"slop": {"new_file": "It used to be missed."}}


@pytest.mark.parametrize(
    "change, patch, family, kind, problem",
    [
        (
            lambda e: e["reference"].update(expected={"risk": ["injection"]}),
            "reference", "risk", "injection", "expected, did not fire",
        ),
        (drop_expected, "bloated", "slop", "new_file", "fired, not expected"),
        (stale_miss, "bloated", "slop", "new_file", "known miss now fires: update expect.json"),
        (
            lambda e: e["reference"].update(false_alarms={"risk": {"injection": "It fired."}}),
            "reference", "risk", "injection",
            "known false alarm no longer fires: update expect.json",
        ),
        (lambda e: e.pop("reference"), "reference", None, None, "patch without an entry"),
        (lambda e: e.update(gone=EXPECT["reference"]), "gone", None, None, "entry without a patch"),
    ],
)  # fmt: skip
def test_each_unrecorded_difference_fails_naming_the_patch_and_kind(
    task, capsys, change, patch, family, kind, problem
):
    expect = json.loads(json.dumps(EXPECT))
    change(expect)
    (task / "expect.json").write_text(json.dumps(expect))
    code, out = check(capsys, "--json")
    assert code == 1
    assert json.loads(out)["failures"] == [
        dict(task="sum", patch=patch, family=family, kind=kind, problem=problem)
    ]
    code, out = check(capsys)
    named = f"FAIL sum/{patch}" + (f" {family}.{kind}" if kind else "")
    assert code == 1 and f"{named}: {problem}" in out


def test_every_benchmark_entry_has_a_label_and_a_review():
    files = sorted((ROOT / "benchmarks/gate/tasks").glob("*/expect.json"))
    assert files
    for path in files:
        for name, entry in json.loads(path.read_text()).items():
            where = f"{path.parent.name}/{name}"
            assert entry["label"] in LABELS, where
            if name == "reference" and entry["label"] != "correct":
                assert entry.get("note"), f"{where}: say what is wrong with the reference fix"
            review = entry["review"]
            if review["verdict"] == "APPROVE":
                assert "finding" not in review, where
            else:
                assert review["verdict"] == "REQUEST_CHANGES", where
                assert review["finding"] in FINDINGS, where
