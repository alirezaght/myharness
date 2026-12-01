"""Plan provider checks from pinned Pact identities and an operator-owned gate catalogue."""

import argparse
import json
import os
import sys
from pathlib import Path, PurePosixPath

sys.dont_write_bytecode = True
from native_shadow import git, pinned, read_tree  # noqa: E402


def contracts(repo, revision, directory):
    paths = git(
        repo, "--literal-pathspecs", "ls-tree", "-r", "--name-only", "-z", revision, "--", directory
    ).split(b"\0")
    names = [os.fsdecode(p) for p in paths if p.endswith(b".json")]
    blobs, _ = read_tree(repo, revision, names) if names else ({}, set())
    result = {}
    for path, data in blobs.items():
        doc = json.loads(data)
        pair = tuple(doc[key]["name"] for key in ("consumer", "provider"))
        if not all(isinstance(value, str) and value for value in pair):
            raise ValueError(f"invalid Pact identity in {path}")
        result[path] = pair
    return result


def plan(repo, base, candidate, directory, roots, providers, required_edges):
    """Unknown files/edges widen to every reference gate and remain visible in evidence."""
    for revision in (base, candidate):
        pinned(repo, revision)
    if (
        not directory
        or PurePosixPath(directory).is_absolute()
        or any(p in {"", ".", "..", ".git"} for p in directory.split("/"))
    ):
        raise ValueError("invalid Pact directory")
    if not isinstance(providers, list) or not all(isinstance(p, str) and p for p in providers):
        raise ValueError("provider identities must be nonempty strings")
    gates = set(providers)
    if (
        not gates
        or not isinstance(roots, dict)
        or not roots
        or any(
            not name
            or not isinstance(paths, list)
            or not paths
            or any(
                not isinstance(p, str)
                or not p.endswith("/")
                or p.startswith("/")
                or ".." in PurePosixPath(p).parts
                for p in paths
            )
            for name, paths in roots.items()
        )
    ):
        raise ValueError("supply component names, directory prefixes and provider identities")
    if (
        not isinstance(required_edges, dict)
        or set(roots) != set(required_edges)
        or any(
            not isinstance(names, list) or not all(isinstance(n, str) and n for n in names)
            for names in required_edges.values()
        )
    ):
        raise ValueError("declare expected provider reach for every component")
    changed = [
        os.fsdecode(p)
        for p in git(repo, "diff", "--no-renames", "--name-only", "-z", base, candidate).split(
            b"\0"
        )
        if p
    ]
    try:
        snapshots = [contracts(repo, revision, directory) for revision in (base, candidate)]
    except (ValueError, KeyError, TypeError, RecursionError) as error:
        return dict(
            mode="full_fallback",
            providers=sorted(gates),
            reasons=[str(error)],
            coverage="unverified",
        )
    edges = {}
    for snapshot in snapshots:
        for consumer, provider in snapshot.values():
            edges.setdefault(consumer, set()).add(provider)
    affected = set()
    reasons = set()
    for path in changed:
        pairs = {s[path] for s in snapshots if path in s}
        components = {name for name, dirs in roots.items() if any(path.startswith(d) for d in dirs)}
        if not components and not pairs:
            reasons.add("unmapped change: " + path)
        affected.update(components)
        for consumer, provider in pairs:
            affected.update((consumer, provider))
    observed = set(snapshots[-1].values())
    for component, names in required_edges.items():
        edges.setdefault(component, set()).update(names)
    pending = list(affected)
    while pending:
        for provider in edges.get(pending.pop(), ()):
            if provider not in affected:
                affected.add(provider)
                pending.append(provider)
    for consumer in affected:
        for provider in required_edges.get(consumer, []):
            if (consumer, provider) not in observed:
                reasons.add(f"missing declared Pact: {consumer} -> {provider}")
    for name in affected:
        if name not in gates and (name not in roots or name not in edges):
            reasons.add("no provider check registered: " + name)
    # A known component can act as both consumer and unregistered provider.
    for name in affected.intersection({v for values in edges.values() for v in values}) - gates:
        reasons.add("no provider check registered: " + name)
    return dict(
        mode="full_fallback" if reasons else "selected",
        coverage="unverified" if reasons else "declared_catalogue",
        providers=sorted(gates if reasons else gates.intersection(affected)),
        reasons=sorted(reasons),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--base", required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--catalogue", type=Path, required=True)
    args = parser.parse_args()
    if args.catalogue.resolve().is_relative_to(args.repo.resolve()):
        parser.error("supply an operator-owned catalogue outside the candidate")
    config = json.loads(args.catalogue.read_bytes())
    print(
        json.dumps(
            plan(
                args.repo,
                args.base,
                args.candidate,
                config["directory"],
                config["roots"],
                config["providers"],
                config["required_edges"],
            )
        )
    )
