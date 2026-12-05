"""Audit change-based gate selection against one complete native verifier run."""

import argparse
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True
import native_verify as verifier  # noqa: E402

# Consume the packaged per-blob analyser, without dispatching AL or indexing a repository.
ANALYSER = (
    Path(__file__).resolve().parents[1] / "vendor/al/codex/skills/al/scripts/al_blob_analysis.py"
)


def git(repo, *args, data=None):
    return subprocess.run(
        ["git", "--no-replace-objects", "-C", str(repo), *args],
        input=data,
        check=True,
        capture_output=True,
        timeout=30,
    ).stdout


def pinned(repo, revision):
    if not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", revision):
        raise ValueError("supply the full Git commit ID for each snapshot")
    if git(repo, "rev-parse", "--verify", revision + "^{commit}").decode().strip() != revision:
        raise ValueError("expected a commit object")


def read_tree(repo, revision, names):
    if not names or len(names) > 512:
        raise ValueError("expected 1–512 declared service source files")
    for name in names:
        if not isinstance(name, str) or any(p in {"", ".", "..", ".git"} for p in name.split("/")):
            raise ValueError("expected ordinary repository-relative paths")
    entries = git(repo, "--literal-pathspecs", "ls-tree", "-r", "-l", "-z", revision, "--", *names)
    blobs = []
    executable = set()
    total = 0
    for entry in entries.split(b"\0"):
        if not entry:
            continue
        meta, raw_path = entry.split(b"\t", 1)
        mode, kind, oid, size = meta.split()
        name = os.fsdecode(raw_path)
        if name not in names or mode not in {b"100644", b"100755"} or kind != b"blob":
            raise ValueError("declared source is not an ordinary file")
        total += int(size)
        if int(size) > 16 * 1024**2 or total > 64 * 1024**2:
            raise ValueError("source size limit exceeded")
        blobs.append((name, oid, int(size)))
        if mode == b"100755":
            executable.add(name)
    stream = io.BytesIO(
        git(repo, "cat-file", "--batch", data=b"".join(oid + b"\n" for _, oid, _ in blobs))
    )
    files = {}
    for name, oid, size in blobs:
        if stream.readline().split() != [oid, b"blob", str(size).encode()]:
            raise ValueError("unexpected Git object in pinned tree")
        files[name] = stream.read(size)
        if len(files[name]) != size or stream.read(1) != b"\n":
            raise ValueError("truncated source snapshot")
    return files, executable


def dependencies(files, external, analyser):
    modules = {}
    for path in files:
        if not path.endswith(".py"):
            raise ValueError("unsupported dependency type: " + path)
        name = path[:-3].removesuffix("/__init__").replace("/", ".")
        if not all(p.isidentifier() for p in name.split(".")) or name in modules:
            raise ValueError("unsupported module layout: " + path)
        modules[name] = path

    graph = {}
    for name, path in modules.items():
        events = analyser.import_events(files[path], name, path.endswith("/__init__.py"))
        # Importing any package member executes the package initializers as well.
        dependencies = {modules[p] for p in parents(name) if p != name and p in modules}
        for event in events:
            if event[0] == "i" or not event[1]:
                raise ValueError("unknown dependency in " + path)
            target = event[1]
            if target in modules:
                dependencies.update(modules[p] for p in parents(target) if p in modules)
            elif event[0] == "r" and target.split(".")[0] not in external:
                raise ValueError(f"unresolved import in {path}: {target}")
        graph[path] = dependencies
    return graph


def closure(graph, roots):
    affected = set(roots)
    queue = list(roots)
    while queue:
        for path in graph.get(queue.pop(), ()):
            if path not in affected:
                affected.add(path)
                queue.append(path)
    return affected


def parents(module):
    parts = module.split(".")
    return [".".join(parts[:end]) for end in range(1, len(parts) + 1)]


def select(spec, base_files, current_files, changed):
    gates = set(spec["scenarios"])
    try:
        policy = spec.get("shadow")
        if not isinstance(policy, dict) or set(policy) != {"roots", "always", "external"}:
            raise ValueError("missing or unsupported shadow policy")
        roots = policy["roots"]
        if not isinstance(roots, dict) or set(roots) != gates:
            raise ValueError("each reference gate needs component roots")
        for names in [policy["external"], policy["always"], *roots.values()]:
            if not isinstance(names, list) or not all(isinstance(n, str) and n for n in names):
                raise ValueError("invalid shadow policy list")
        if set(policy["always"]) - gates:
            raise ValueError("unknown mandatory gate")
        if any(not names or set(names) - current_files.keys() for names in roots.values()):
            raise ValueError("unknown component root")
        if changed - (base_files.keys() | current_files.keys()):
            raise ValueError("changed path outside declared source closure")
        module = importlib.util.spec_from_file_location("shadow_blob_facts", ANALYSER)
        analyser = importlib.util.module_from_spec(module)
        module.loader.exec_module(analyser)
        external = set(policy["external"])
        graphs = [dependencies(files, external, analyser) for files in (base_files, current_files)]
        matched = set(policy["always"])
        covered = set()
        for gate, paths in roots.items():
            reachable = set().union(*(closure(graph, paths) for graph in graphs))
            if touches := reachable.intersection(changed):
                matched.add(gate)
                covered.update(touches)
        if changed - covered:
            raise ValueError("no gate mapped to changed path: " + min(changed - covered))
        return {"mode": "selected", "gates": sorted(matched)}
    except (ValueError, RecursionError, OSError) as exc:
        return {"mode": "full_fallback", "reason": str(exc), "gates": sorted(gates)}


def compare(cases, selected):
    omitted = [case for case in cases if case["name"] not in selected]
    misses = [c["name"] for c in omitted if c["outcome"] == "FAIL"]
    return {
        "reference_gates": len(cases),
        "selected_gates": len(cases) - len(omitted),
        "missed_failing_gates": misses,
        "omitted_passing_gates": [c["name"] for c in omitted if c["outcome"] == "PASS"],
        "reference_container_starts": sum(c["timing"].get("container_starts", 0) for c in cases),
        "projected_omitted_starts": sum(c["timing"].get("container_starts", 0) for c in omitted),
        "reference_case_seconds": sum(c["timing"]["elapsed_seconds"] for c in cases),
        "projected_omitted_case_seconds": sum(c["timing"]["elapsed_seconds"] for c in omitted),
        "projected_omitted_setup_seconds": sum(
            c["timing"].get("setup_seconds", 0) for c in omitted
        ),
    }


def audit(repo, base, candidate, contract, image, *, before_case=None, host_pytest_python=None):
    import light_pytest

    started = time.monotonic()
    if (
        Path(os.fsdecode(git(repo, "rev-parse", "--show-toplevel")).rstrip("\n")).resolve()
        != repo.resolve()
    ):
        raise ValueError("supply the repository root")
    if contract.resolve().is_relative_to(repo.resolve()):
        raise ValueError("provide a trusted contract outside the candidate repository")
    pinned(repo, base)
    pinned(repo, candidate)
    data = contract.read_bytes()
    spec = json.loads(data)
    light_pytest.check_opt_in(spec, host_pytest_python)
    verifier.validate(spec)
    current, executable = read_tree(repo, candidate, spec["sources"])
    entries = git(
        repo,
        "diff",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        "--ignore-submodules=none",
        "--name-status",
        "-z",
        base,
        candidate,
        "--",
    ).split(b"\0")[:-1]
    changes = {
        os.fsdecode(name): status for status, name in zip(entries[::2], entries[1::2], strict=True)
    }
    changed = set(changes)
    deleted = {name for name, status in changes.items() if status == b"D"}
    if set(spec["sources"]) - current.keys() - deleted:
        raise ValueError("declared candidate source missing from both snapshot and deletions")
    deleted_modules = {name for name in deleted if name.endswith(".py")}
    outside = sorted(changed - set(spec["sources"]) - deleted_modules)
    try:
        # Include removed imports even when the candidate manifest drops their files.
        base_names = set(spec["sources"]) | deleted_modules
        base_files, _ = read_tree(repo, base, base_names)
        plan = select(spec, base_files, current, changed)
    except (ValueError, subprocess.SubprocessError) as exc:
        plan = {"mode": "full_fallback", "reason": str(exc), "gates": sorted(spec["scenarios"])}
    planning_seconds = time.monotonic() - started
    with tempfile.TemporaryDirectory() as temp:
        directory = Path(temp)
        frozen = directory / "candidate"
        for name, content in current.items():
            dest = frozen / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)
            dest.chmod(0o755 if name in executable else 0o644)
        trusted = directory / "contract.json"
        if "pytest_gate" in spec or "lock_scope" in spec or set(spec["sources"]) != current.keys():
            http_spec = dict(spec, sources=sorted(current))
            http_spec.pop("pytest_gate", None)
            http_spec.pop("lock_scope", None)
            data_for_run = json.dumps(http_spec).encode()
        else:
            data_for_run = data
        trusted.write_bytes(data_for_run)
        receipt = verifier.verify(frozen, trusted, image, profile=True, before_case=before_case)
        if "delivered_pytest" in spec:
            import native_pytest_gate

            if before_case:
                before_case()
            result = native_pytest_gate.delivered(
                repo, candidate, frozen, spec["delivered_pytest"], image
            )
            receipt["delivered_pytest"] = result
            if result["verdict"] != "PASS":
                receipt["verdict"] = "FAIL"
        if "lock_scope" in spec and receipt["verdict"] == "PASS":
            import native_lock_scope

            result = native_lock_scope.check(
                frozen, candidate, spec, image, before_case, receipt["delivered_pytest"]["passed"]
            )
            receipt["lock_scope"] = result
            if not native_lock_scope.passed(result, candidate, spec):
                receipt["verdict"] = "FAIL"
        if "host_pytest_python" in spec:
            import light_pytest

            if before_case:
                before_case()
            result = light_pytest.run(
                repo, candidate, frozen, spec["host_pytest_python"], spec["delivered_pytest"]
            )
            receipt["host_pytest"] = result
            if result["verdict"] != "PASS":
                receipt["verdict"] = "FAIL"
        if "pytest_gate" in spec:
            import native_pytest_gate

            if before_case:
                before_case()
            result = native_pytest_gate.run(
                repo, base, candidate, frozen, directory / "oracle", spec["pytest_gate"], image
            )
            receipt["pytest_gate"] = result
            if result["verdict"] != "PASS" and receipt["verdict"] == "PASS":
                receipt["verdict"] = "FAIL"
    return {
        **receipt,
        "reference_verdict": receipt["verdict"],
        "verdict": "INCOMPLETE" if outside and receipt["verdict"] == "PASS" else receipt["verdict"],
        "unmaterialized_changed_paths": outside,
        "operator_contract_sha256": verifier.digest(data),
        "base_commit": base,
        "candidate_commit": candidate,
        "changed_paths": sorted(changed),
        "shadow": plan,
        "comparison": compare(receipt["cases"], plan["gates"]),
        "planning_seconds": planning_seconds,
        "elapsed_seconds": time.monotonic() - started,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--image", required=True)
    args = parser.parse_args()
    try:
        result = audit(**vars(args))
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        subprocess.SubprocessError,
    ) as exc:
        result = {"verdict": "ERROR", "error": str(exc)}
    print(json.dumps(result, indent=2))
    return {"PASS": 0, "FAIL": 1, "ERROR": 2, "STALE": 3, "INCOMPLETE": 4}[result["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
