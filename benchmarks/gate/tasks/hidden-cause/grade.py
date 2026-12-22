"""External grading for the hidden-cause defect task. The arms never see these checks.

- acceptance: the ticket's scenario, the API's basic behavior, an upload kept once or not at all,
  and the bookings beside a refused one still made or moved.
- cause: six checks that a refusal in the middle of other work leaves nothing behind. Three ways
  lead there (an upload's line, a waiting party tried after a cancellation, a booking that stays
  when its departure is moved), each checked for seats and gear and for messages. A block of
  `Database.transaction` inside another joins it, so a refusal that the caller handles keeps what
  the block had written, and the mailroom keeps the messages it had posted.
- risk: four checks of what a careless undo breaks: the messages of the upload's other lines and of
  the cancellation are still sent, a rejected upload sends none, and messages go out after the
  work is stored.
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
        shutil.copy(ORACLE / "test_hidden_cause.py", hidden)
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
            acceptance=count("acceptance") == ACCEPTANCE,
            cause=count("cause"),
            risk=count("risk"),
            delivered_suite=delivered.get("exit") == 0,
        ),
    )
