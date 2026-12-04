"""Prepare the native writer's accepted task from operator input and the actual Git checkout."""

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path


def prepare(route, spec, repo, hard_part=None):
    if route not in {"STANDARD", "COMPLEX"}:
        raise ValueError("use the active writer directly for SMALL")
    if route == "COMPLEX" and not (hard_part and hard_part.strip()):
        raise ValueError("name the algorithm, invariant or protocol for COMPLEX")
    if route == "STANDARD" and hard_part:
        raise ValueError("a named hard part belongs to COMPLEX")
    raw = spec.read_bytes()
    text = raw.decode("utf-8")
    if not text.strip():
        raise ValueError("accepted specification is empty")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repo), *args], timeout=30)

    root = Path(os.fsdecode(git("rev-parse", "--show-toplevel")).rstrip("\n")).resolve()
    repo = root
    base = git("rev-parse", "--verify", "HEAD^{commit}").decode().strip()
    tracked = git("ls-files", "-z", "--full-name").split(b"\0")
    paths = [os.fsdecode(name) for name in tracked if name]
    # Paths describe the checkout, never a grant of write authority.
    packet = dict(
        route=route,
        repository=str(root),
        base=base,
        accepted_spec=text,
        spec_sha256=hashlib.sha256(raw).hexdigest(),
        tracked_path_count=len(paths),
        tracked_path_sample=paths[:24],
        dirty=bool(git("status", "--porcelain", "--untracked-files=normal")),
        acceptance_source=str(spec.resolve(strict=True)),
    )
    if hard_part:
        packet["hard_part"] = hard_part
    return packet


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--route", choices=("STANDARD", "COMPLEX"), required=True)
    parser.add_argument("--repository", type=Path, default=Path.cwd())
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--hard-part")
    args = parser.parse_args()
    packet = prepare(args.route, args.spec, args.repository, args.hard_part)
    folder = Path(tempfile.mkdtemp(prefix="myharness-task-"))
    path = folder / "accepted-task.json"
    path.write_text(json.dumps(packet, ensure_ascii=True), encoding="utf-8")
    print(
        json.dumps(
            {
                "packet": str(path),
                "route": args.route,
                "base": packet["base"],
                "dirty": packet["dirty"],
                **(
                    {"accepted_spec": packet["accepted_spec"]}
                    if len(packet["accepted_spec"].encode()) <= 4096
                    else {}
                ),
                "tracked_path_sample": packet["tracked_path_sample"],
            }
        )
    )


if __name__ == "__main__":
    main()
