#!/usr/bin/env python3
"""Fast offline evaluation of model-free Harness checks across benchmark task variants (#329).

Applies each task's `reference.patch` and every `variants/*.patch` under `benchmarks/gate/tasks/`
onto a fresh temporary clone of the task's `seed.bundle` and runs `slop`, `risk`, `coordination`,
`architecture`, and `test_quality` with zero model calls or Docker containers.

`--check` compares that output with each task's `expect.json` (#374): it prints per detector kind
the counts and the precision and recall they give, and exits 1 on any difference the file does
not record.

Usage:
    python3 benchmarks/gate/eval_detectors.py [--tasks stale-cache,reuse-layer] [--check] [--json]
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
FAMILIES = ("slop", "risk", "coordination", "architecture", "test_quality")


def _git(cwd, *args):
    return subprocess.check_output(["git", *args], cwd=cwd, text=True, stderr=subprocess.DEVNULL)


def task_dirs(wanted=None):
    """The task folders, or only those named in `wanted`."""
    return [
        folder
        for folder in sorted(TASKS_DIR.iterdir())
        if folder.is_dir() and (not wanted or folder.name in wanted)
    ]


def patches(task_dir):
    """The task's patches, the reference fix first. A patch's name is its file stem."""
    reference = task_dir / "reference.patch"
    found = [reference] if reference.is_file() else []
    return found + sorted((task_dir / "variants").glob("*.patch"))


def expectations(task_dir):
    """The task's `expect.json`, {patch name: entry}; empty when it has none."""
    path = task_dir / "expect.json"
    return json.loads(path.read_text()) if path.is_file() else {}


def seed_clone(task_dir, tmp):
    """(clone, base): a clone of the task's `seed.bundle` under `tmp`, and the head its patches
    apply to."""
    clone = Path(tmp) / "repo"
    _git(tmp, "clone", "-q", str(task_dir / "seed.bundle"), str(clone))
    _git(clone, "config", "user.name", "eval")
    _git(clone, "config", "user.email", "eval@localhost")
    return clone, _git(clone, "rev-parse", "HEAD").strip()


def commit_patch(clone, base, patch):
    """The commit of `patch` applied to `base` in `clone`, or None when it does not apply. The
    message does not name the patch: a name can say what the patch is (`bloated`)."""
    _git(clone, "reset", "-q", "--hard", base)
    _git(clone, "clean", "-qfd")
    applied = subprocess.run(
        ["git", "apply", str(patch)], cwd=clone, capture_output=True, text=True
    )
    if applied.returncode != 0:
        return None
    _git(clone, "add", "-A")
    _git(clone, "commit", "-qm", "Apply the change")
    return _git(clone, "rev-parse", "HEAD").strip()


def evaluate_task(task_dir):
    spec_file = task_dir / "spec.md"
    found = patches(task_dir)
    if not ((task_dir / "seed.bundle").is_file() and spec_file.is_file() and found):
        return []
    spec = spec_file.read_text()
    rows = []
    with tempfile.TemporaryDirectory(prefix=f"eval-{task_dir.name}-") as tmp:
        clone, base = seed_clone(task_dir, tmp)
        store = Store(clone)
        old_g = context.Graph(store, clone, base)
        for patch in found:
            commit = commit_patch(clone, base, patch)
            if not commit:
                rows.append(dict(task=task_dir.name, variant=patch.stem, error="patch_failed"))
                continue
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


def fired(row, family):
    """The kinds of `family` that fired on the row's patch; coordination has one, `suspected`."""
    if family == "coordination":
        return {"suspected"} if row["coordination"] else set()
    return set(row[family])


def check(task_dir, rows, counts):
    """The differences between the task's rows and its `expect.json` that the file does not record.
    Adds each patch's [true positive, false positive, false negative] per (family, kind) to
    `counts`: a kind is truly present when it is expected or a known miss."""
    expect = expectations(task_dir)
    failures = []

    def fail(patch, problem, family=None, kind=None):
        failures.append(
            dict(task=task_dir.name, patch=patch, family=family, kind=kind, problem=problem)
        )

    for name in sorted(set(expect) - {row["variant"] for row in rows}):
        fail(name, "entry without a patch")
    for row in rows:
        entry = expect.get(row["variant"])
        if entry is None:
            fail(row["variant"], "patch without an entry")
            continue
        if row.get("error"):
            fail(row["variant"], row["error"])
            continue
        for family in FAMILIES:
            got = fired(row, family)
            expected = set(entry.get("expected", {}).get(family, ()))
            misses = set(entry.get("misses", {}).get(family, {}))
            alarms = set(entry.get("false_alarms", {}).get(family, {}))
            for kind in sorted(expected - got):
                fail(row["variant"], "expected, did not fire", family, kind)
            for kind in sorted(got - expected - misses - alarms):
                fail(row["variant"], "fired, not expected", family, kind)
            for kind in sorted(misses & got):
                fail(row["variant"], "known miss now fires: update expect.json", family, kind)
            for kind in sorted(alarms - got):
                fail(
                    row["variant"],
                    "known false alarm no longer fires: update expect.json",
                    family,
                    kind,
                )
            truth = expected | misses
            for kind in got | truth:
                tally = counts.setdefault((family, kind), [0, 0, 0])
                tally[0 if kind in got & truth else 1 if kind in got else 2] += 1
    return failures


def score(counts):
    """Per kind, its counts and the precision and recall they give (None when undefined)."""
    return [
        dict(
            family=family,
            kind=kind,
            tp=tp,
            fp=fp,
            fn=fn,
            precision=round(tp / (tp + fp), 2) if tp + fp else None,
            recall=round(tp / (tp + fn), 2) if tp + fn else None,
        )
        for (family, kind), (tp, fp, fn) in sorted(counts.items())
    ]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tasks", help="comma-separated subset of tasks")
    parser.add_argument("--check", action="store_true", help="compare with each expect.json")
    parser.add_argument("--json", action="store_true", help="print JSON output")
    args = parser.parse_args(argv)
    wanted = set(args.tasks.split(",")) if args.tasks else None
    results, failures, counts = [], [], {}
    for task_dir in task_dirs(wanted):
        rows = evaluate_task(task_dir)
        results.extend(rows)
        if args.check:
            failures += check(task_dir, rows, counts)
    if args.check:
        kinds = score(counts)
        if args.json:
            print(json.dumps(dict(kinds=kinds, failures=failures), indent=2))
            return 1 if failures else 0
        print(f"{'kind':<44} {'tp':>3} {'fp':>3} {'fn':>3} {'precision':>9} {'recall':>6}")
        for k in kinds:
            p, r = (f"{v:.2f}" if v is not None else "-" for v in (k["precision"], k["recall"]))
            name = f"{k['family']}.{k['kind']}"
            print(f"{name:<44} {k['tp']:>3} {k['fp']:>3} {k['fn']:>3} {p:>9} {r:>6}")
        for f in failures:
            kind = f" {f['family']}.{f['kind']}" if f["kind"] else ""
            print(f"FAIL {f['task']}/{f['patch']}{kind}: {f['problem']}")
        return 1 if failures else 0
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
