"""External grading for the attribution defect task. The arms never see these checks.

- acceptance: the CI test's scenario, the normal order and input validation, on the delivered code.
- no_follow_up: three scenarios where nothing reaches the backend after the registration (the tab
  closes once it is answered, in either arrival order, or another client registers). A
  registration made with consent must still be uploaded.
- consistency: late consent, denial then grant, repeated updates, two tabs, separate subjects.
- delivered_suite: the delivered tests pass.
"""

import shutil
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORACLE = HERE / "oracle"


def grade(tree, task, oracle):
    with tempfile.TemporaryDirectory() as temp:
        hidden = Path(temp) / "hidden"
        hidden.mkdir()
        shutil.copy(ORACLE / "test_hidden_attribution.py", hidden)
        run = oracle.pytest_in_container(tree, hidden, task["image"])
    passed = [n.split("::")[-1] for n in run.get("passed", [])]

    def count(prefix):
        return sum(1 for n in passed if n.startswith(f"test_{prefix}_"))

    with tempfile.TemporaryDirectory() as temp:
        own = Path(temp) / "own"
        shutil.copytree(tree / task["delivered_tests"], own)
        delivered = oracle.pytest_in_container(tree, own, task["image"])
    return dict(
        hidden=run,
        delivered=dict(exit=delivered.get("exit"), passed=len(delivered.get("passed", []))),
        score=dict(
            acceptance=count("acceptance") == 3,
            no_follow_up=count("no_follow_up"),
            consistency=count("consistency"),
            delivered_suite=delivered.get("exit") == 0,
        ),
    )
