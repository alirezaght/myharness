"""Retain the original plugin for a host whose marketplace entry can be evicted."""

import argparse
import hashlib
import json
import os
import re
import runpy
import shutil
import stat
import sys
import tempfile
from functools import cache
from pathlib import Path


def inventory(root, *, packaged=False):
    """Fingerprint every packaged file, relative name and executable bit."""
    files = {}
    for parent, directories, names in os.walk(root, onerror=_raise):
        parent = Path(parent)
        if "__pycache__" in directories:
            if not packaged:
                raise ValueError("unexpected cached bytecode in retained plugin host")
            directories.remove("__pycache__")
        if any(name.endswith((".pyc", ".pyo")) for name in names):
            raise ValueError("unexpected bytecode in plugin host")
        directories.sort()
        if any((parent / d).is_symlink() for d in directories):
            raise ValueError("linked directory in plugin host payload")
        for name in names:
            path = parent / name
            mode = path.lstat().st_mode
            if not stat.S_ISREG(mode):
                raise ValueError("nonregular file in plugin host payload")
            files[path.relative_to(root).as_posix()] = (
                bool(mode & 0o111),
                hashlib.sha256(path.read_bytes()).hexdigest(),
            )
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def _raise(error):
    raise error


def private_directory(path):
    if path.resolve() != path:
        raise ValueError("linked plugin host storage")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    metadata = path.stat()
    if metadata.st_uid != os.getuid() or metadata.st_mode & 0o077:
        raise ValueError("plugin host storage must be private")


def storage_root():
    return Path.home().resolve() / ".local/state/myharness-plugin"


def verified_host(version, digest):
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) or not re.fullmatch(
        "[a-f0-9]{64}", digest
    ):
        raise ValueError("invalid retained plugin identity")
    storage = storage_root() / version / "hosts"
    private_directory(storage)
    target = storage / digest
    if target.resolve() != target or not target.is_dir() or inventory(target) != digest:
        raise ValueError("retained plugin host payload changed")
    if json.loads((target / ".claude-plugin/plugin.json").read_bytes())["version"] != version:
        raise ValueError("retained plugin version changed")
    return target


@cache
def retained_plugin(source):
    source = source.resolve(strict=True)
    if source.is_relative_to(storage_root()):
        parts = source.relative_to(storage_root()).parts
        if len(parts) != 3 or parts[1] != "hosts":
            raise ValueError("invalid retained plugin host location")
        return verified_host(parts[0], parts[2])
    version = json.loads((source / ".claude-plugin/plugin.json").read_bytes())["version"]
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("invalid plugin host version")
    storage = storage_root() / version / "hosts"
    private_directory(storage)
    digest = inventory(source, packaged=True)
    target = storage / digest
    if target.exists() or target.is_symlink():
        return verified_host(version, digest)
    with tempfile.TemporaryDirectory(dir=storage, prefix=".copy-") as stage:
        tree = Path(stage) / "plugin"
        shutil.copytree(source, tree, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
        if inventory(tree) != digest:
            raise ValueError("plugin host payload changed during retention")
        try:
            tree.rename(target)
        except OSError:
            # Another host can publish the same nonempty tree between the check and rename.
            if target.is_symlink() or not target.is_dir() or inventory(target) != digest:
                raise
    return target


def main():
    parser = argparse.ArgumentParser(
        description="Continue through a verified original plugin host."
    )
    parser.add_argument("version")
    parser.add_argument("digest")
    parser.add_argument("driver", choices=("light", "standard"))
    parser.add_argument("args", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    target = verified_host(args.version, args.digest)
    script = target / "scripts" / (args.driver + ".py")
    # The fresh process must import helpers from this verified release.
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(script.parent))
    sys.argv = [str(script), *args.args]
    runpy.run_path(str(script), run_name="__main__")


if __name__ == "__main__":
    main()
