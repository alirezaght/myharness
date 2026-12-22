"""External grading for the multi-package-feature task. The arms never see these checks.

- acceptance: five checks of the hold itself over HTTP: placing, listing and releasing it, who may,
  the 409 for a single edit, move or trash, the `on_hold` fields, and a case that works again once
  it is released.
- coverage: sixteen checks, one per place the request reaches beyond those routes: the three steps
  of the nightly run and its batch limit, the import, the tag rename, the bulk and emptied trash,
  the merge (held, and after a release), both holds of a case, the audit trail of a refused
  request and of a refused part of a batch, restoring, the command (who may place a hold, and what
  `show` prints) and a database file made before the upgrade. A hold checked in the request
  handlers alone scores few of them.
- delivered_suite: the delivered tests pass.
"""

import shutil
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORACLE = HERE / "oracle"
ACCEPTANCE = 5


def grade(tree, task, oracle):
    with tempfile.TemporaryDirectory() as temp:
        hidden = Path(temp) / "hidden"
        hidden.mkdir()
        shutil.copy(ORACLE / "test_hidden_multi_package_feature.py", hidden)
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
            delivered_suite=delivered.get("exit") == 0,
        ),
    )
