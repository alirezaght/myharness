"""External grading for the double-process defect task. The arms never see these checks.

- acceptance: the CI test's scenario as CI runs it, the API's basic behavior, every checkout
  charged, a declined order charged at its next checkout, and a payment that failed in a gateway
  outage charged when its job is replayed.
- cause: four checks that one checkout is charged once wherever its work runs again: a job
  replayed with `flask jobs replay` (the replay must report one job requeued and run), the same
  delivery after a restart, a copy sent without the retry header to another web worker, and two
  events for the checkout run by two workers, where one is paused in turn before each of its
  statements outside a transaction while the other runs to its open charge. The seed's lifecycle
  lets a paid order be paid again, so a repeated capture charges quietly. Measured: a seen-ids set
  or a retry-header check in the handler scores 0; dropping a repeated event or job at intake,
  even persisted, scores 2 (replay and the two events); a status check moved before the charge, or
  a claim through the seed's own status move (which reads the status before a separate write),
  scores 3, with or without intake dedupe. An atomic claim before the charge scores 4. So do an
  in-process `threading.Lock` around the status read and write (the checks' app processes share
  one interpreter) and one transaction held open across the gateway call (it charges once, but
  blocks every other writer while the gateway answers). The reference gives its claim back only
  in a gateway outage: another gateway error or a crash leaves the order `charging`.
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
