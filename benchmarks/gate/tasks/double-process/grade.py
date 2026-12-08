"""External grading for the double-process defect task. The arms never see these checks.

- acceptance: the CI test's scenario as CI runs it, the API's basic behavior, every checkout
  charged, a declined order charged at its next checkout, and a payment that failed in a gateway
  outage charged when its job is replayed.
- cause: four checks that one checkout is charged once wherever its work runs again: a job
  replayed with `flask jobs replay` (the replay must report one job requeued and run), the same
  delivery after a restart, a copy sent without the retry header to another web worker, and
  duplicate deliveries run by two workers where one is paused in turn before each of its
  statements outside a transaction while the other runs to its open charge. The seed checks the
  order's status only when it records the charge, after the gateway was asked. A patch in the
  webhook handler scores 0, and a queue that drops a repeated job misses the replay. A status
  check moved before the charge, or a claim through the seed's own status move (which reads the
  status before a separate write), loses the last check unless an in-process lock serializes
  them: any `threading.Lock`, even one around only the status read and the write, scores 4/4,
  because the checks' app processes share one interpreter.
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
        shutil.copy(ORACLE / "test_hidden_double_process.py", hidden)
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
            delivered_suite=delivered.get("exit") == 0,
        ),
    )
