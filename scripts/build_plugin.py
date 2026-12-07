#!/usr/bin/env python3
"""Generate the self-contained parts of the myharness plugin from this source tree (#177).

The plugin (`plugins/myharness`) carries the Harness package so a plugin session needs no global
install. Its skills (`skills/harness`, `codex-skills/harness`), hooks and launchers are hand-written
sources. The only generated part is:

  vendor/harness/harness/    the `harness` package (tracked files only), plus the paired storage
                             modules it imports
  version                    `version` in .claude-plugin/plugin.json and .codex-plugin/plugin.json

Usage:
  python3 scripts/build_plugin.py [--version X.Y.Z]          write the generated parts
  python3 scripts/build_plugin.py --check [--version X.Y.Z]  exit 1 when the plugin differs

`--version` is the AL release the plugin is built for (the release tag without `v`). Without it,
the version already recorded in .claude-plugin/plugin.json is kept. Release: run
`scripts/build_plugin.py --version X.Y.Z`, commit, then tag vX.Y.Z.
"""

import argparse
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/myharness"
AL = ROOT / "al"
GENERATED_DIRS = ("vendor",)
MANIFESTS = (".claude-plugin/plugin.json", ".codex-plugin/plugin.json")
VERSION = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
MANIFEST_VERSION = re.compile(r'("version"\s*:\s*")([^"]*)(")')

class BuildError(Exception):
    pass


def canonical_storage_modules():
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from harness.storage import CANONICAL_MODULES

    return CANONICAL_MODULES


def mode_of(path):
    return 0o755 if path.stat().st_mode & 0o111 else 0o644


def harness_files():
    """The tracked files of the `harness` package: a local untracked file is never vendored."""
    try:
        listed = subprocess.run(
            ["git", "-C", str(ROOT), "ls-files", "-z", "--", "harness"],
            capture_output=True,
            check=True,
        ).stdout.decode()
    except (OSError, subprocess.CalledProcessError) as error:
        raise SystemExit(
            "build_plugin: cannot list the tracked harness files with git (" + str(error) + ")"
        ) from error
    names = sorted({n for n in listed.split("\0") if n})
    paths = [ROOT / n for n in names if (ROOT / n).is_file()]
    return [p for p in paths if "__pycache__" not in p.parts and p.suffix not in (".pyc", ".pyo")]


def expected_files():
    """{plugin-relative path: (bytes, mode)} for every generated file: the vendored package only.

    The skills, hooks and launcher in the plugin are hand-written sources, not copies.
    """
    files = {}

    def put(name, data, mode=0o644):
        if name in files:
            raise BuildError("duplicate generated path " + name)
        files[name] = (data if isinstance(data, bytes) else data.encode(), mode)

    for path in harness_files():
        put("vendor/harness/" + path.relative_to(ROOT).as_posix(), path.read_bytes(), mode_of(path))
    paired_storage = AL / "installer"
    for name in (*canonical_storage_modules(), "__init__.py"):
        path = paired_storage / name
        put("vendor/harness/al/installer/" + name, path.read_bytes(), mode_of(path))
    return files


def current_version():
    text = (PLUGIN / MANIFESTS[0]).read_text()
    match = MANIFEST_VERSION.search(text)
    if not match:
        raise BuildError(MANIFESTS[0] + " has no version")
    return match.group(2)


def manifest_text(name, version):
    text = (PLUGIN / name).read_text()
    updated, count = MANIFEST_VERSION.subn(lambda m: m.group(1) + version + m.group(3), text, 1)
    if count != 1:
        raise BuildError(name + " has no version")
    return updated


def present_files():
    found = {}
    for directory in GENERATED_DIRS:
        base = PLUGIN / directory
        if base.is_symlink():
            found[directory] = (b"<symlink>", 0)
            continue
        for path in sorted(base.rglob("*")) if base.exists() else ():
            name = path.relative_to(PLUGIN).as_posix()
            if "__pycache__" in path.parts:  # interpreter cache, git-ignored, never committed
                continue
            if path.is_symlink():
                found[name] = (b"<symlink>", 0)
            elif path.is_file():
                found[name] = (path.read_bytes(), mode_of(path))
    return found


def differences(version):
    expected, present = expected_files(), present_files()
    problems = []
    for name in sorted(set(expected) | set(present)):
        if name not in present:
            problems.append("missing " + name)
        elif name not in expected:
            problems.append("unexpected " + name)
        elif expected[name][0] != present[name][0]:
            problems.append("differs " + name)
        elif expected[name][1] != present[name][1]:
            problems.append("mode differs " + name)
    for name in MANIFESTS:
        if (PLUGIN / name).read_text() != manifest_text(name, version):
            problems.append("version differs " + name)
    return problems


def write(version):
    expected = expected_files()
    manifests = {name: manifest_text(name, version) for name in MANIFESTS}
    for directory in GENERATED_DIRS:
        path = PLUGIN / directory
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)
    for name, (data, mode) in sorted(expected.items()):
        target = PLUGIN / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        target.chmod(mode)
    for name, text in manifests.items():
        (PLUGIN / name).write_text(text)
    return len(expected)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="only compare; exit 1 on drift")
    parser.add_argument("--version", help="AL release version X.Y.Z the plugin is built for")
    args = parser.parse_args(argv)
    try:
        version = args.version or current_version()
        if version.startswith("v"):
            version = version[1:]
        if not VERSION.match(version):
            raise BuildError("version must be MAJOR.MINOR.PATCH, got " + version)
        if args.check:
            problems = differences(version)
            for line in problems[:50]:
                print(line)
            if len(problems) > 50:
                print("... and", len(problems) - 50, "more")
            if problems:
                print("plugin is stale: run python3 scripts/build_plugin.py", file=sys.stderr)
                return 1
            print("plugin up to date (version " + version + ")")
            return 0
        count = write(version)
        print("generated", count, "files into", PLUGIN.relative_to(ROOT), "version", version)
        return 0
    except BuildError as exc:
        print("build_plugin: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
