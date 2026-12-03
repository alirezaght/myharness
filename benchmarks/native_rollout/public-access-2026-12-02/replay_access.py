"""Replay frozen HTTP acceptance on a PUBLIC SYNTHETIC access snapshot."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

CHILD = """
import os
import socket
import sys

sys.dont_write_bytecode = True
import pytest

def denied(*args, **kwargs):
    raise AssertionError("Application networking is forbidden in this public fixture")

socket.socket.connect = denied
socket.create_connection = denied
socket.getaddrinfo = denied
candidate, checks, maintenance, listing = sys.argv[1:]
sys.path.insert(0, candidate)
paths = [os.path.join(checks, "test_access.py")]
if maintenance == "yes":
    paths.append(os.path.join(checks, "test_favorites.py"))
paths.append(os.path.join(checks, "test_review_finding.py"))
if listing == "yes":
    paths.append(os.path.join(checks, "test_listing_scope.py"))
raise SystemExit(pytest.main(["-q", "-p", "no:cacheprovider", "-c", os.devnull,
                             "--confcutdir", checks, *paths]))
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--maintenance", action="store_true")
    parser.add_argument(
        "--review-finding",
        action="store_true",
        help="compatibility flag; the listing error check is always required",
    )
    parser.add_argument("--listing-repair", action="store_true")
    arguments = parser.parse_args()
    candidate = arguments.candidate.resolve(strict=True)
    if not (candidate / "service.py").is_file():
        parser.error("candidate must contain the public fixture's service.py")
    here = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="public-access-checks-") as directory:
        checks = Path(directory)
        for name in ("test_access", "test_favorites", "test_review_finding"):
            shutil.copyfile(here / (name + ".py.txt"), checks / (name + ".py"))
        if arguments.listing_repair:
            shutil.copyfile(here / "test_listing_scope.py.txt", checks / "test_listing_scope.py")
        shutil.copyfile(
            here / "original-anonymous-contract.json",
            checks / "original-anonymous-contract.json",
        )
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-c",
                CHILD,
                str(candidate),
                str(checks),
                "yes" if arguments.maintenance else "no",
                "yes" if arguments.listing_repair else "no",
            ],
            cwd=checks,
            env={
                "PATH": os.environ.get("PATH", ""),
                "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            },
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
    print(
        json.dumps(
            {
                "scope": "public synthetic HTTP access only",
                "maintenance": arguments.maintenance,
                "exit": result.returncode,
                "log": result.stdout,
            },
            indent=2,
        )
    )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
