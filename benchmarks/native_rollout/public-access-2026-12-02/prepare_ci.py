"""Install the public operator acceptance checks before writer dispatch."""

import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent


WRITER_SCOPE = """# Public benchmark checkout

The fixture owner has selected one direct Codex writer for this disposable task.
Implement the assigned source and tests here. The external operator handles orchestration,
independent verification, issue reporting and publication. Use local repository tools.
There is no AL dispatch, workflow discovery or external issue lookup in this assignment.
"""


def install(repo, stage):
    if stage not in {"build", "maintenance", "listing-repair"}:
        raise ValueError("unknown workload stage")
    scope = repo / "AGENTS.md"
    if scope.exists() or scope.is_symlink():
        if scope.is_symlink() or not scope.is_file() or scope.read_text() != WRITER_SCOPE:
            raise ValueError("fixture setup cannot replace existing project instructions")
    else:
        scope.write_text(WRITER_SCOPE)
    checks = repo / "operator_checks"
    checks.mkdir(exist_ok=True)
    names = ["test_access", "test_review_finding"] + (
        ["test_favorites"] if stage == "maintenance" else []
    )
    if stage == "listing-repair":
        names.append("test_listing_scope")
    for name in names:
        shutil.copyfile(HERE / (name + ".py.txt"), checks / (name + ".py"))
    shutil.copyfile(
        HERE / "original-anonymous-contract.json", checks / "original-anonymous-contract.json"
    )
    (repo / ".gitlab-ci.yml").write_text(
        "verify:\n  script:\n    - python3 -m pytest -q\n"
        "    - python3 -m pytest -q -c /dev/null --confcutdir operator_checks operator_checks\n"
    )
