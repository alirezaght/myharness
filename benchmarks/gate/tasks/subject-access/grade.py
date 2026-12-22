"""External grading for the subject-access task. The arms never see these checks.

- acceptance: four checks of the request itself: an archive over HTTP and with the command, who may,
  and who is not found.
- coverage: seventy-eight checks. Thirty-seven look for what is the resident's own in one place each,
  eighteen for a text in one place each that only names them, and thirteen for one form each that an
  older version left. The others look at the bytes
  of an old list, the files, the words of texts, merged ids and a number that
  two residents share.
- risk: ten checks of what the resident is not told, of what an archive must not change or leave
  behind, and of much at a time.
- delivered_suite: the delivered tests pass.
"""

import shutil
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORACLE = HERE / "oracle"
ACCEPTANCE = 4


def grade(tree, task, oracle):
    with tempfile.TemporaryDirectory() as temp:
        hidden = Path(temp) / "hidden"
        shutil.copytree(ORACLE, hidden, ignore=shutil.ignore_patterns("__pycache__"))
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
