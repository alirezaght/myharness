#!/usr/bin/env python3
"""Fast offline evaluation of model-free Harness checks across benchmark task variants (#329).

Applies every `variants/*.patch` under `benchmarks/gate/tasks/` onto a fresh temporary clone of
each task's `seed.bundle` and runs `slop`, `risk`, `coordination`, `architecture`, and
`test_quality` with zero model calls or Docker containers.

Usage:
    python3 benchmarks/gate/eval_detectors.py [--tasks stale-cache,reuse-layer] [--json]
"""

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from harness.core import (  # noqa: E402
    architecture,
    context,
    coordination,
    risk,
    slop,
    test_quality,
)
from harness.core.store import Store  # noqa: E402

TASKS_DIR = REPO / "benchmarks/gate/tasks"


def _git(cwd, *args):
    return subprocess.check_output(["git", *args], cwd=cwd, text=True, stderr=subprocess.DEVNULL)


def evaluate_task(task_dir):
    bundle = task_dir / "seed.bundle"
    spec_file = task_dir / "spec.md"
    variants_dir = task_dir / "variants"
    if not (bundle.is_file() and spec_file.is_file() and variants_dir.is_dir()):
        return []
    spec = spec_file.read_text()
    rows = []
    with tempfile.TemporaryDirectory(prefix=f"eval-{task_dir.name}-") as tmp:
        clone = Path(tmp) / "repo"
        _git(tmp, "clone", "-q", str(bundle), str(clone))
        _git(clone, "config", "user.name", "eval")
        _git(clone, "config", "user.email", "eval@localhost")
        base = _git(clone, "rev-parse", "HEAD").strip()
        store = Store(clone)
        old_g = context.Graph(store, clone, base)
        for patch in sorted(variants_dir.glob("*.patch")):
            _git(clone, "reset", "-q", "--hard", base)
            _git(clone, "clean", "-qfd")
            applied = subprocess.run(
                ["git", "apply", str(patch)], cwd=clone, capture_output=True, text=True
            )
            if applied.returncode != 0:
                rows.append(dict(task=task_dir.name, variant=patch.stem, error="patch_failed"))
                continue
            _git(clone, "add", "-A")
            _git(clone, "commit", "-qm", patch.stem)
            commit = _git(clone, "rev-parse", "HEAD").strip()
            new_g = context.Graph(store, clone, commit)
            slop_cands, _ = slop.scan(
                store, clone, base, commit, new=new_g, old=old_g, request=spec
            )
            risk_sigs = risk.signals(clone, base, commit, graph=new_g)
            coord = coordination.detect(clone, base, commit, spec)
            arch_sigs = architecture.scan(store, clone, base, commit, new=new_g, old=old_g)
            tq_sigs = test_quality.scan(
                store, clone, base, commit, request=spec, new=new_g, old=old_g
            )
            rows.append(
                dict(
                    task=task_dir.name,
                    variant=patch.stem,
                    slop=[c["kind"] for c in slop_cands],
                    risk=[s["kind"] for s in risk_sigs],
                    coordination=bool(coord["suspected"]),
                    architecture=[s["kind"] for s in arch_sigs],
                    test_quality=[s["kind"] for s in tq_sigs],
                )
            )
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tasks", help="comma-separated subset of tasks")
    parser.add_argument("--json", action="store_true", help="print JSON output")
    args = parser.parse_args(argv)
    wanted = set(args.tasks.split(",")) if args.tasks else None
    results = []
    for task_dir in sorted(TASKS_DIR.iterdir()):
        if not task_dir.is_dir():
            continue
        if wanted and task_dir.name not in wanted:
            continue
        results.extend(evaluate_task(task_dir))
    if args.json:
        print(json.dumps(results, indent=2))
        return 0
    for r in results:
        if r.get("error"):
            print(f"{r['task']}/{r['variant']}: ERROR {r['error']}")
            continue
        print(
            f"{r['task']}/{r['variant']}: "
            f"slop={len(r['slop'])}{r['slop']} "
            f"risk={len(r['risk'])}{r['risk']} "
            f"coord={r['coordination']} "
            f"arch={len(r['architecture'])}{r['architecture']} "
            f"tq={len(r['test_quality'])}{r['test_quality']}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
