"""External grading for the scattered-erasure task. The arms never see these checks.

- acceptance: four checks of the request itself: erasing over HTTP and with the command, who may,
  and the refusal for an open invoice.
- coverage: fifty-nine checks. Nineteen look at one kind of place each for what is left of a person
  who used everything Roster has (tables, files, backups, and whatever the delivery adds). The others
  look at what happens around it: merged ids, devices, subscribers, waiting lists, others' data that
  name the person, joint events of another chapter, guardians, loans, claims, numbers and handles
  that were given out, a mail or webhook under way, a file that cannot be removed, a repeated
  request, and imports and the partner, by every address and number.
- risk: eight checks of what has to stay: reported figures, paid invoices, all that belongs to
  others, and a data folder from before the upgrade, with a mail from before mentions were kept.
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
        hidden.mkdir()
        for name in ("test_hidden_scattered_erasure.py", "before.sql"):
            shutil.copy(ORACLE / name, hidden)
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
