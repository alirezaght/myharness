"""Install the public operator acceptance checks before writer dispatch."""

import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent


def install(repo, stage):
    if stage not in {"build", "maintenance", "listing-repair"}:
        raise ValueError("unknown workload stage")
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
