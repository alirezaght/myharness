"""Offline context and duplicate-detector profile. No host calls or wall-clock gates.

Use PYTHONHASHSEED=0 for comparisons. The output contains aggregate counts and digests only.
"""

import argparse
import hashlib
import json
import resource
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from harness.core import context, slop  # noqa: E402
from harness.core.store import Store  # noqa: E402


def measure(repo, count):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()

    def commit(description):
        git("add", "-A")
        git(
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=t@example.org",
            "commit",
            "-qm",
            description,
        )
        return git("rev-parse", "HEAD")

    git("init", "-q")
    for n in range(count):
        package = repo / f"pkg{n}"
        package.mkdir()
        (package / "logic.py").write_text(
            f"def price(x):\n    a = max(x, {n})\n    if a > 9:\n        return 9\n    return a\n"
            "def total(x):\n    return price(x)\n"
        )
        (package / "test_logic.py").write_text("def test_total():\n    assert total(10) == 9\n")
        (package / "main.ts").write_text(f"export const number = {n};\n")
    base = commit("base")
    store = Store(repo)
    graphs = {}

    def build(label, rev):
        start = time.perf_counter()
        g = context.Graph(store, repo, rev)
        elapsed = time.perf_counter() - start
        graphs[rev] = g
        edges = hashlib.sha256()
        for table in (g.callers, g.callees, g.import_edges, g.covers, g.covered_by):
            for src, targets in sorted(table.items()):
                ids = sorted(getattr(t, "id", t) for t in targets)
                edges.update(json.dumps([src, ids]).encode())
        print(
            json.dumps(
                dict(
                    stage=label,
                    seconds=elapsed,
                    parsed=g.parsed,
                    hits=len(g.blobs) - g.parsed,
                    retained=len(graphs),
                    edges=edges.hexdigest(),
                    peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
                    * (1 if sys.platform == "darwin" else 1024),
                )
            )
        )
        return g

    build("cold", base)
    old = build("warm", base)
    (repo / "pkg0/main.ts").write_text("export const number = -1;\n")
    rev = commit("correction")
    new = build("correction", rev)
    start = time.perf_counter()
    with (
        patch.object(context, "read_blobs", wraps=context.read_blobs) as reads,
        patch.object(subprocess, "run", wraps=subprocess.run) as processes,
    ):
        findings = slop.scan(store, repo, base, rev, old=old, new=new)
    print(
        json.dumps(
            dict(
                stage="scan",
                seconds=time.perf_counter() - start,
                reads=reads.call_count,
                processes=processes.call_count,
                findings=hashlib.sha256(repr(findings).encode()).hexdigest(),
            )
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--packages", type=int, default=300)
    with tempfile.TemporaryDirectory() as root:
        measure(Path(root), parser.parse_args().packages)
