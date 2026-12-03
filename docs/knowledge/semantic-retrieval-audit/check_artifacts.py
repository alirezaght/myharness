#!/usr/bin/env python3
"""Offline corruption checks on disposable copies; never changes the audit inputs."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
UPSTREAM = "c26e4c5a8b06ab782c2b6381299e9bbef358fc8b"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def inventory(root):
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }


def load(path):
    return json.loads(path.read_bytes())


def save(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n")


def change(bundle, relative, update, rehash=True):
    path = bundle / relative
    data = load(path)
    update(data)
    save(path, data)
    if rehash:
        manifest_path = bundle / "manifest.json"
        manifest = load(manifest_path)
        manifest["public_files"][relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        save(manifest_path, manifest)


def main():
    repository = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else HERE.parents[2]
    original = inventory(HERE)
    checks = []
    with tempfile.TemporaryDirectory(prefix="semantic-audit-") as scratch:
        scratch = Path(scratch)
        home = scratch / "empty-home"
        home.mkdir()
        env = {
            "PATH": os.defpath,
            "HOME": str(home),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        # An independent object store; no alternates, hard links, model or private artifacts.
        repo = scratch / "public-repository"
        subprocess.run(["git", "init", "--quiet", str(repo)], env=env, check=True)
        subprocess.run(
            ["git", "-C", str(repo), "fetch", "--quiet", "--no-tags", str(repository), UPSTREAM],
            env=env,
            check=True,
        )
        require(not (repo / ".git/objects/info/alternates").exists(), "unexpected Git alternates")
        cases = [
            "positive",
            "optimized-python",
            "missing-input",
            "citation-span",
            "missing-case-arm",
            "al-binding",
            "public-hash",
            "missing-revision",
        ]
        for name in cases:
            bundle = scratch / name
            shutil.copytree(HERE, bundle)
            if name == "missing-input":
                (bundle / "heldout-source-labels.json").unlink()
            elif name == "citation-span":
                change(
                    bundle,
                    "four-arm-semantic-frozen2/1-semantic.json",
                    lambda d: d["citations"][0].update(start_byte=1),
                )
            elif name == "missing-case-arm":
                change(bundle, "four-arm-semantic-frozen2/results.json", lambda d: d.pop())
            elif name == "al-binding":
                change(bundle, "al-packet.json", lambda d: d["binding"].update(run_id="unrelated"))
            elif name == "public-hash":
                change(bundle, "al-capture.json", lambda d: d.update(status="COMPLETE"), False)
            target = repo
            if name == "missing-revision":
                target = scratch / "empty-repository"
                subprocess.run(["git", "init", "--quiet", str(target)], env=env, check=True)
            before, git_before = inventory(bundle), inventory(target)
            argv = [sys.executable] + (["-O"] if name == "optimized-python" else [])
            argv += [str(bundle / "verify.py"), "--repository", str(target)]
            result = subprocess.run(argv, env=env, capture_output=True, text=True, check=False)
            require(inventory(bundle) == before, name + " modified published inputs")
            require(inventory(target) == git_before, name + " modified Git inputs")
            if name in ["positive", "optimized-python"]:
                require(result.returncode == 0, name + ": " + result.stderr)
                report = json.loads(result.stdout)
                require(
                    report["source_span_citations_verified"] == 359
                    and report["four_arm_outputs_verified"] == 24
                    and report["public_sources_verified"] == 86,
                    "incomplete positive audit",
                )
                require(
                    report["metrics"]["semantic"]["full_span_support_cases"] == [1, 2, 3, 5, 6],
                    "incorrect recomputed grades",
                )
            else:
                expected = {
                    "missing-input": "missing input:",
                    "citation-span": "citation span hash:",
                    "missing-case-arm": "case/arm coverage:",
                    "al-binding": "AL binding:",
                    "public-hash": "public hash:",
                    "missing-revision": "missing pinned Git source:",
                }[name]
                require(
                    result.returncode != 0 and expected in result.stderr,
                    name + " failed to reject corruption: " + result.stdout + result.stderr,
                )
            checks.append(
                {
                    "case": name,
                    "exit_code": result.returncode,
                    "inputs_unchanged": True,
                    "diagnostic": result.stderr.strip(),
                }
            )
    require(inventory(HERE) == original, "original publication changed")
    print(
        json.dumps(
            {
                "status": "PASS",
                "checks": checks,
                "count": len(checks),
                "limits": (
                    "Independent public Git object-store proof, not a committed candidate checkout."
                ),
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print("FAIL: " + str(exc), file=sys.stderr)
        sys.exit(1)
