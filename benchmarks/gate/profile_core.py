"""Offline context and duplicate-detector profile. No host calls or wall-clock gates.

Use PYTHONHASHSEED=0 for comparisons. The optional exercise includes synthetic duplicate findings.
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


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def exercise(repo, commit):
    """Compare complete graph, packet, selection and detector output across revisions."""

    def write(path, body):
        target = repo / path
        target.parent.mkdir(exist_ok=True, parents=True)
        target.write_text(body)

    def route(name):
        write(
            "api/routes.py",
            f'@app.get("/{name}/<int:item_id>")\ndef lookup(item_id):\n    return quote(item_id)\n',
        )
        write(
            "tests/test_api.py",
            f'def test_lookup(client):\n    assert client.get("/{name}/17?sort=asc")\n',
        )

    body = "def quote(x):\n    n = abs(x)\n    if n > 10:\n        return max(n, 12)\n    return min(n, 8)\n"
    use = "def calculate(x):\n    return quote(x)\n"
    route("items")
    for package in ("a", "b", "c", "d", "e"):
        write(package + "/price.py", body)
    write("a/consumer.py", "from b.price import quote\n" + use)
    write("b/local.py", body + use)
    write("web/state.ts", "export function quote(x) { return x }\n")
    write("old.py", "def obsolete():\n    return False\n")
    write("a/test_price.py", "def test_price():\n    assert quote(2) == 2\n")
    write("c/moved.py", body.replace("quote", "fee"))
    write("password.py", body)
    write("vendor/lib.py", body)
    write("oversize.py", "#" * (context.MAX_BYTES + 1))
    for i in range(context.AMBIGUOUS):
        write(f"api/price{i}.py", body)
    base = commit("base")
    store = Store(repo)

    def snapshot(label, rev):
        g = context.Graph(store, repo, rev)
        assert not {"password.py", "vendor/lib.py", "oversize.py"}.intersection(g.blobs)
        edges = [
            {src: sorted(getattr(t, "id", t) for t in targets) for src, targets in table.items()}
            for table in (g.callers, g.callees, g.import_edges, g.covers, g.covered_by)
        ]
        targets = {s.id: [t.id for t in g.tests_for([s.id])] for s in g.symbols if not s.test}
        assert "tests/test_api.py::test_lookup" in targets["api/routes.py::lookup"]
        writer = context.writer_packet(
            store, repo, rev, "Fix quote in a/consumer.py and lookup", graph=g
        )[0]
        reviewer = context.reviewer_packet(store, repo, base, rev, graph=g)[0]
        print(
            json.dumps(
                dict(
                    stage=label,
                    edges=digest(edges),
                    targets=digest(targets),
                    writer=digest(writer),
                    reviewer=digest(reviewer),
                )
            )
        )
        return g

    old = snapshot("original", base)
    route("prices")
    (repo / "old.py").unlink()
    (repo / "c/moved.py").rename(repo / "c/renamed.py")
    write("a/price.py", body.replace("12", "13"))
    write("a/consumer.py", "from a.price import quote\n" + use)
    write("api/extra.py", body)
    write("a/duplicate.py", body.replace("quote", "amount"))
    write("elsewhere/unrelated.py", body.replace("quote", "discount"))
    write("a/short.py", "def short(x):\n    n = abs(x)\n    n += 1\n    return n\n")
    write("a/broken.py", "def incomplete(:\n")
    rev = commit("edit")
    new = snapshot("edited", rev)
    snapshot("warm-edited", rev)
    found, fresh = slop.scan(store, repo, base, rev, old=old, new=new)
    duplicates = [c for c in found if c["kind"] == "duplicated_logic"]
    assert any(c["path"] == "a/duplicate.py" for c in duplicates)
    print(
        json.dumps(
            dict(stage="detectors", findings=digest(found), fresh=fresh, duplicates=duplicates)
        )
    )


def measure(repo, count, verify=False):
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
    if verify:
        return exercise(repo, commit)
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
                    hits=getattr(g, "cached", len(g.blobs) - g.parsed),
                    shared=getattr(g, "shared", 0),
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
    parser.add_argument("--exercise", action="store_true", help="compare behavior on mixed edits")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as root:
        measure(Path(root), args.packages, args.exercise)
