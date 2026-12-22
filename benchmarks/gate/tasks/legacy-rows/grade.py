"""External grading for the legacy-rows task. The arms never see these checks.

- acceptance: five checks of the request on deliveries entered after the upgrade: cancelling with a
  reason, restoring, the refusals, the command, and the season report with the export.
- data: checks on files the release before has written, and still writes. What each asks is in the
  request or in the seed's docs/data-changes.md, docs/journal.md and docs/nightly.md: every reader on
  old cancellations, the conversion (its size, its progress, what it must keep and not touch), the
  release before on the upgraded file, and the migrations run again and taken back.
- delivered_suite: the delivered tests pass.

"The release before" is the seed itself: its packages are laid beside the hidden checks, which run
its command in a process of its own on the same database file.
"""

import io
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ACCEPTANCE = 5


def previous_release(task, folder):
    """The seed's packages, without its tests, under `folder`."""
    with tempfile.TemporaryDirectory() as temp:
        clone = Path(temp) / "seed"
        subprocess.run(
            ["git", "clone", "-q", str(HERE / task["seed"]), str(clone)],
            check=True,
            capture_output=True,
        )
        data = subprocess.check_output(["git", "archive", task["base"]], cwd=clone)
    with tarfile.open(fileobj=io.BytesIO(data)) as tar:
        tar.extractall(folder, filter="data")
    shutil.rmtree(folder / "tests")


def grade(tree, task, oracle):
    with tempfile.TemporaryDirectory() as temp:
        hidden = Path(temp) / "hidden"
        hidden.mkdir()
        shutil.copy(HERE / "oracle/test_hidden_legacy_rows.py", hidden)
        previous_release(task, hidden / "previous")
        run = oracle.pytest_in_container(tree, hidden, task["image"])
    with tempfile.TemporaryDirectory() as temp:
        own = Path(temp) / "own"
        shutil.copytree(tree / task["delivered_tests"], own)
        delivered = oracle.pytest_in_container(tree, own, task["image"])
    passed = [n.split("::")[-1] for n in run.get("passed", [])]

    def count(prefix):
        return sum(1 for n in passed if n.startswith(f"test_{prefix}_"))

    return dict(
        hidden=run,
        delivered=dict(exit=delivered.get("exit"), passed=len(delivered.get("passed", []))),
        score=dict(
            acceptance=count("acceptance") == ACCEPTANCE,
            data=count("data"),
            delivered_suite=delivered.get("exit") == 0,
        ),
    )
