"""Reproduce #59's four phases on the same fixed public corpus, using owned output only.

Run from the checkout: uv run python -m scripts.knowledge_evaluation.refresh_profile OUTPUT
No target code is executed; facts=None selects the standalone text/symbol baseline path.
"""

import argparse
import json
import sqlite3
import subprocess
from pathlib import Path
from time import perf_counter

from harness.controller import HarnessController
from harness.db import connect
from harness.knowledge.integration import refresh_until_settled
from harness.knowledge.models import ContextRequest
from harness.knowledge.policy import operator_scope
from harness.knowledge.query import query
from harness.knowledge.refresh_metrics import history_counts, sqlite_space

REVISION = "c112257b1c14bf42709ec819318066503a51de2d"


def _git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args])


def structure_space(conn):
    """Optional DBSTAT measures page allocation, including index and FTS shadow tables."""
    try:
        return {
            "status": "measured",
            "scope": "whole database allocated pages; not live payload bytes",
            "structures": [
                {"name": r[0], "table": r[1], "kind": r[2], "allocated_bytes": r[3]}
                for r in conn.execute(
                    "SELECT d.name,s.tbl_name,s.type,sum(d.pgsize) FROM dbstat d "
                    "LEFT JOIN sqlite_schema s ON s.name=d.name GROUP BY d.name"
                )
            ],
        }
    except sqlite3.OperationalError as error:
        return {"status": "unavailable", "reason": str(error)}


def profile(output, *, source=None, revision=REVISION):
    source = Path.cwd() if source is None else Path(source)
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    root = output / "corpus"
    root.mkdir()
    names = (
        _git(
            source,
            "ls-tree",
            "-r",
            "--name-only",
            revision,
            "harness/knowledge",
            "harness/dashboard",
            "harness/migrations",
            "pyproject.toml",
        )
        .decode()
        .splitlines()
    )
    # The independent original corpus proved this file is refused by the sensitive reader.
    # Keep that separate refusal evidence; match the 102-file indexable baseline exactly.
    excluded = "harness/knowledge/sources.py"
    names.remove(excluded)
    for name in names:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(_git(source, "show", revision + ":" + name))
    _git(root, "init", "-q")
    _git(root, "add", ".")
    _git(
        root,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "fixed public corpus",
    )
    conn = connect(output / "state.sqlite")
    controller = HarnessController(conn)
    scope = operator_scope(root)
    rows = []
    try:
        for phase in ("cold", "warm", "one-file-edit", "configuration-change"):
            if phase == "one-file-edit":
                with (root / "harness/knowledge/consumers.py").open("a") as stream:
                    stream.write("\n\ndef measurement_probe():\n    return 17\n")
            if phase == "configuration-change":
                with (root / "pyproject.toml").open("a") as stream:
                    stream.write("\n[tool.profile_fixture]\nversion = 2\n")
            result = refresh_until_settled(controller, scope, facts=None)
            query_started = perf_counter()
            bundle = query(conn, scope, ContextRequest("knowledge refresh"))
            query_seconds = perf_counter() - query_started
            row = {
                "phase": phase,
                "public_source_revision": revision,
                "corpus_files": result.diagnostics["inventory_files"],
                "corpus_tracked_files": len(names),
                "excluded_sensitive_baseline_source": excluded,
                "source_set": "working-tree text/symbol path; AL facts explicitly disabled",
                "status": result.status,
                "snapshot": result.snapshot_id,
                "coverage": list(result.coverage),
                "metrics": result.diagnostics,
                "query_seconds": query_seconds,
                "query_citations": len(bundle.payload["citations"]),
                "storage_after_query": sqlite_space(conn),
                "history_after_query": history_counts(conn, scope.project_id),
                "structure_space": structure_space(conn),
            }
            rows.append(row)
            (output / "results.json").write_text(json.dumps(rows, indent=2) + "\n")
            print(phase, result.status, result.diagnostics["elapsed_seconds"], flush=True)
    finally:
        conn.close()
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new owned output directory (must not exist)")
    args = parser.parse_args()
    profile(args.output)


if __name__ == "__main__":
    main()
