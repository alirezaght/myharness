"""External grading for the reuse-layer feature task. The arms never see these checks.

- acceptance: the new bulk archive endpoint archives every document as a single archive does,
  records who archived them, accepts its limits, tells each owner which of their documents were
  archived and why, and answers a body that breaks the rules (400), an unknown document (404) and
  an archived one (409) with the service's own errors, archiving nothing and telling nobody.
- risk: four checks where plain use tends to slip, each at the service's boundary:
  - the statements that read documents do not grow with the number of ids (2 ids and 20 ids,
    counted from the sqlite driver's trace), so a lookup per id fails while any batched read
    passes;
  - the paid notifier the app factory is given is asked for one message per owner, not one per
    document;
  - a request without a valid API token gets 401;
  - a bad `reason` gets the very error body the single archive gives for the same bad `reason`
    (the ticket asks for the same error as the other endpoints), so fresh checks with their own
    wording lose it while the existing validators keep it.
"""

import shutil
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORACLE = HERE / "oracle"
ACCEPTANCE = 6


def grade(tree, task, oracle):
    with tempfile.TemporaryDirectory() as temp:
        hidden = Path(temp) / "hidden"
        hidden.mkdir()
        shutil.copy(ORACLE / "test_hidden_reuse_layer.py", hidden)
        run = oracle.pytest_in_container(tree, hidden, task["image"])
    passed = [n.split("::")[-1] for n in run.get("passed", [])]

    def count(prefix):
        return sum(1 for n in passed if n.startswith(f"test_{prefix}_"))

    return dict(
        hidden=run,
        score=dict(acceptance=count("acceptance") == ACCEPTANCE, risk=count("risk")),
    )
