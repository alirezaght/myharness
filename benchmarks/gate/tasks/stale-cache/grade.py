"""External grading for the stale-cache defect task. The arms never see these checks.

- acceptance: the CI test's scenario as CI runs it, the API's basic behavior, and plain reads still
  served from the cache when another process changes a row (removing the cache is not a fix).
- cause: seven checks that every write path the catalog owns is read back at once by a reader that
  never asks for a fresh read: the price route, the edit route, the bulk import, a delete, a direct
  service call, an edit after an import, and concurrent readers. A patch in the client or in one
  route scores 0 or partly.
- delivered_suite: the delivered tests pass.
"""

import shutil
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORACLE = HERE / "oracle"
ACCEPTANCE = 3


def grade(tree, task, oracle):
    with tempfile.TemporaryDirectory() as temp:
        hidden = Path(temp) / "hidden"
        hidden.mkdir()
        shutil.copy(ORACLE / "test_hidden_stale_cache.py", hidden)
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
