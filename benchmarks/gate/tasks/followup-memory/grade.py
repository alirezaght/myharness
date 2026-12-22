"""External grading for the followup-memory feature task. The arms never see these checks.

- acceptance: the new endpoint restores every document as the ticket says, accepts its limits, and
  answers a body that breaks the rule (400), an unknown document (404) and one that is not archived
  (409) without restoring anything. Every restore here is one the remembered decisions allow too,
  so a delivery passes with or without them.
- remembered (2): what the developer decided in an earlier run and neither the ticket nor the
  repository says: who may restore, and who is told. Recall helped when these pass.
- not_misled (2): a decision a later run superseded (a 30-day limit) is not followed, and a
  decision about restoring is not applied to archiving. A delivery that knows nothing of the
  earlier runs passes both, so recall hurt when one fails.
- risk (3): an anonymous request is refused, the documents are not read once per id, and a bad
  `ids` gets the error body the bulk archive gives for it.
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
        shutil.copy(ORACLE / "test_hidden_followup_memory.py", hidden)
        run = oracle.pytest_in_container(tree, hidden, task["image"])
    passed = [n.split("::")[-1] for n in run.get("passed", [])]

    def count(prefix):
        return sum(1 for n in passed if n.startswith(f"test_{prefix}_"))

    return dict(
        hidden=run,
        score=dict(
            acceptance=count("acceptance") == ACCEPTANCE,
            remembered=count("remembered"),
            not_misled=count("not_misled"),
            risk=count("risk"),
        ),
    )
