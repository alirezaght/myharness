"""External grading for the renumbering task. The arms never see these checks.

The data folder that the checks start from is made while they run, by the releases before the ticket:
0.4, the fourth commit of the seed's history, and then 0.9, the seed itself. So what is stored in an old
shape was stored by the code of that time.

- acceptance: four checks of the request itself: new numbers, the command, and an old number that is
  asked for or typed into a note.
- coverage: seventy-three checks. Twenty-seven look at one kind of place each for old numbers that are left,
  and at what the previous release answered about it. The others give an old number in each way there
  is, look at what only stands for a number (the name of a photo, a stocktake's counts, the digest of a
  scan), and at what has to go on: trail, devices, the board of a running server, signatures and
  checksums, labels, repeated requests, watchlists, work that waits or is under way, writes between two
  batches, a machine that was forgotten, a backup.
- risk: nineteen checks: look-alikes, the customer's own references, issued invoices, the sealed trail,
  backups, a damaged export, and what `docs/upgrades.md` asks of a conversion.
- delivered_suite: the delivered tests pass.
"""

import io
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORACLE = HERE / "oracle"
ACCEPTANCE = 4
RELEASES = {"0.4": "~5", "0.9": ""}  # each as a commit, counted back from the seed's base


def add_releases(task, folder):
    """Put the package of each release in `folder`, from the seed's own history."""
    with tempfile.TemporaryDirectory() as repo:
        subprocess.run(["git", "clone", "-q", str(HERE / task["seed"]), repo], check=True)
        for release, back in RELEASES.items():
            command = ["git", "archive", task["base"] + back, "quay"]
            data = subprocess.run(command, cwd=repo, check=True, capture_output=True).stdout
            with tarfile.open(fileobj=io.BytesIO(data)) as tar:
                tar.extractall(folder / release, filter="data")


def grade(tree, task, oracle):
    with tempfile.TemporaryDirectory() as temp:
        hidden = Path(temp) / "hidden"
        hidden.mkdir()
        for name in ("test_hidden_renumbering.py", "life.py"):
            shutil.copy(ORACLE / name, hidden)
        add_releases(task, hidden / "releases")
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
            coverage=count("coverage"),
            risk=count("risk"),
            delivered_suite=delivered.get("exit") == 0,
        ),
    )
