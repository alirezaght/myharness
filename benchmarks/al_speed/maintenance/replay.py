"""Regrade the two frozen inventory deliveries in an operator-owned directory."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BUILD_FAULTS = ("reverse-list", "lose-update", "wrong-item", "corrupt-reject")
TRANSFER_FAULTS = ("lose-credit", "swap-response", "corrupt-transfer-reject")


def git(repo, *args):
    return subprocess.check_output(["git", "-C", repo, *args])


def run(root, *args, fault=None):
    with tempfile.TemporaryDirectory() as temp:
        work = Path(temp) / "candidate"
        shutil.copytree(root, work)
        return run_isolated(work, args, fault)


def run_isolated(root, args, fault):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "PYTEST", "BENCH_"))}
    env.update(
        PYTHONPATH=os.pathsep.join(map(str, (HERE, root))),
        PYTHONDONTWRITEBYTECODE="1",
        PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",
    )
    if fault:
        env["BENCH_MUTATION"] = fault
    try:
        p = subprocess.run(
            [sys.executable, "-P", *args],
            cwd=root,
            env=env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=180,
        )
        return {"exit": p.returncode, "log": p.stdout}
    except subprocess.TimeoutExpired as exc:
        return {"exit": None, "timeout": 180, "log": (exc.stdout or b"").decode(errors="replace")}


def suite(root, *files, fault=None):
    return run(
        root,
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "-p",
        "assertions",
        *files,
        fault=fault,
    )


def grade(root, stage):
    hidden = [
        "-c",
        os.devnull,
        "--confcutdir",
        str(HERE.parent),
        HERE.parent / "hidden/test_hidden_acceptance.py",
        HERE / "test_defensive.py",
    ]
    if stage == "maintenance":
        hidden.append(HERE / "test_transfers.py")
    clean = suite(root, ".")
    result = {"delivered": clean, "external": suite(root, *hidden)}
    result["load"] = run(root, HERE / "load.py", stage)
    faults = BUILD_FAULTS + (TRANSFER_FAULTS if stage == "maintenance" else ())
    module = root / "inventory/__init__.py"
    if not module.is_file():
        result.update(
            status="ungradable",
            reason="missing required inventory/__init__.py",
            mutations={},
            refactor={"applicable": False},
        )
        return result
    original = module.read_bytes()
    module.write_bytes(original + b"\n" + (HERE / "mutator.py.txt").read_bytes())
    result["mutations"] = {}
    neutral = suite(root, ".", fault="neutral")
    result["neutral_wrapper"] = neutral
    for fault in faults:
        healthy = run(root, HERE / "witness.py", fault, "healthy", fault="neutral")
        witness = run(root, HERE / "witness.py", fault, "mutated", fault=fault)
        tests = suite(root, ".", fault=fault)
        markers = [
            json.loads(s.removeprefix("MUTATION_ASSERTIONS="))
            for s in tests["log"].splitlines()
            if s.startswith("MUTATION_ASSERTIONS=")
        ]
        result["mutations"][fault] = {
            "healthy_witness": healthy,
            "witness": witness,
            "suite": tests,
            "detected": clean["exit"] == 0
            and result["external"]["exit"] == 0
            and neutral["exit"] == 0
            and healthy["exit"] == 0
            and witness["exit"] == 0
            and tests["exit"] == 1
            and bool(markers and markers[-1]),
        }
    module.write_bytes(original)
    # This specific private rename is defined only for the historical implementation shape.
    matches = [
        p
        for p in (root / "inventory").rglob("*.py")
        if p.read_bytes().count(b"from threading import Lock\n") == 1
        and p.read_bytes().count(b"= Lock()") == 1
    ]
    result["refactor"] = {"applicable": len(matches) == 1}
    if len(matches) == 1:
        path = matches[0]
        path.write_bytes(
            path.read_bytes()
            .replace(b"from threading import Lock\n", b"from threading import Lock as _StoreLock\n")
            .replace(b"= Lock()", b"= _StoreLock()")
        )
        delivered = suite(root, ".")
        external = suite(root, *hidden)
        verdict = "inconclusive"
        if clean["exit"] == result["external"]["exit"] == external["exit"] == 0:
            if delivered["exit"] == 0:
                verdict = "tolerated"
            elif delivered["exit"] == 1:
                verdict = "suite failed after private rename"
        result["refactor"].update(delivered=delivered, external=external, verdict=verdict)
    return result


class UnsupportedFixture(ValueError):
    """Committed entry falls outside this inventory fixture contract."""


def materialize(repo, commit, root):
    for entry in git(repo, "ls-tree", "-r", "-z", commit).split(b"\0"):
        if not entry:
            continue
        meta, raw_name = entry.split(b"\t", 1)
        mode, kind, oid = meta.split()
        name = Path(os.fsdecode(raw_name))
        if (
            kind != b"blob"
            or mode not in (b"100644", b"100755")
            or name.is_absolute()
            or ".." in name.parts
            or ".git" in name.parts
        ):
            raise UnsupportedFixture(f"unsupported inventory fixture entry: {name}")
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as f:
            f.write(git(repo, "cat-file", "blob", oid.decode()))
        path.chmod(int(mode, 8) & 0o777)


def frozen(repo, ref):
    return (
        git(repo, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}").decode().strip()
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--direct", type=Path, required=True)
    parser.add_argument("--al", type=Path, required=True)
    parser.add_argument("--build", default="initial")
    parser.add_argument("--maintenance", default="maintenance")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    cohorts = []
    seed_trees = set()
    for arm, repo in [("direct", args.direct.resolve()), ("al", args.al.resolve())]:
        if args.out.resolve().is_relative_to(repo):
            parser.error("keep grading evidence outside the candidate repository")
        initial = frozen(repo, args.build)
        final = frozen(repo, args.maintenance)
        if initial == final:
            parser.error(f"{arm} maintenance and initial revisions are identical")
        git(repo, "merge-base", "--is-ancestor", initial, final)
        seed = frozen(repo, initial + "^")
        seed_trees.add(git(repo, "rev-parse", seed + "^{tree}"))
        cohorts.append((arm, repo, seed, initial, final))
    if len(seed_trees) != 1:
        parser.error("the builds must begin on identical seed trees")
    args.out.mkdir(parents=True, exist_ok=False)
    inputs = [p for p in HERE.iterdir() if p.suffix in {".md", ".py", ".txt"}] + [
        HERE.parent / "hidden/test_hidden_acceptance.py"
    ]
    (args.out / "evaluator-inputs.json").write_text(
        json.dumps(
            {
                str(p.relative_to(HERE.parent)): hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(inputs)
            },
            indent=2,
        )
        + "\n"
    )
    for arm, repo, seed, initial, final in cohorts:
        for stage, base, commit in [("initial", seed, initial), ("maintenance", initial, final)]:
            with tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                try:
                    materialize(repo, commit, root)
                except UnsupportedFixture as exc:
                    result = {"status": "ungradable", "reason": str(exc), "mutations": {}}
                else:
                    result = grade(root, stage)
            result.update(
                arm=arm,
                stage=stage,
                commit=commit,
                base=base,
                churn=git(repo, "diff", "--numstat", base, commit).decode().splitlines(),
            )
            (args.out / f"{arm}-{stage}.json").write_text(json.dumps(result, indent=2) + "\n")
            print(
                arm,
                stage,
                commit,
                "detected",
                sum(r["detected"] for r in result["mutations"].values()),
                "of",
                len(result["mutations"]),
                flush=True,
            )


if __name__ == "__main__":
    main()
