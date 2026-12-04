#!/usr/bin/env python3
"""Generate the self-contained parts of the myharness plugin from this source tree (#177).

The plugin (`plugins/myharness`) carries AL and Harness so that a plugin session has the AL skill,
the AL role agents, `alctl` and `harness` without any global install. Those parts are generated
here, never edited by hand:

  skills/al/                 al/claude/skills/al (SKILL.md, scripts/*.py, reference/**), rewritten
  skills/harness/SKILL.md    .claude/commands/harness.md as a skill, rewritten
  agents/al-*.md             al/claude/agents/al-*.md without the frontmatter `hooks:` block
  vendor/al/                 exactly al/installer/validator_origin.py:closure_paths(al)
  vendor/review/             the standalone reference adapter for repository review hooks
  vendor/harness/harness/    the `harness` package (tracked files only)
  codex-skills/myharness/    a copy of skills/myharness for Codex, which must not load the
                             Claude-only AL and Harness skills
  version                    `version` in .claude-plugin/plugin.json and .codex-plugin/plugin.json

Rewrites (deterministic; the build fails if a source form it does not know remains). Runtime
scripts and data files are copied byte for byte:

  skills/al/**.md    "$HOME/.local/bin/alctl", $HOME/.local/bin/alctl, ~/.local/bin/alctl
                     -> ${CLAUDE_PLUGIN_ROOT}/scripts/alctl (the plugin's private launcher)
                     $HOME/.claude/skills/al/ -> ${CLAUDE_PLUGIN_ROOT}/skills/al/
                     the `/al` skill self-reference -> /myharness:al
  skills/harness     (H = ${CLAUDE_PLUGIN_ROOT}/scripts/harness)
                     uv run python -m harness.dashboard -> H dashboard
                     uv run python -m harness.<m> -> H -m harness.<m>
                     uv run harness / `harness ... -> H
                     /al -> /myharness:al
  agents             only the frontmatter `hooks:` block is removed (plugin agents ignore it; the
                     Architect read-only guard runs from hooks/hooks.json instead)

Usage:
  python3 scripts/build_plugin.py [--version X.Y.Z]          write the generated parts
  python3 scripts/build_plugin.py --check [--version X.Y.Z]  exit 1 when the plugin differs

`--version` is the AL release the plugin is built for (the release tag without `v`). Without it,
the version already recorded in .claude-plugin/plugin.json is kept. Release: run
`scripts/build_plugin.py --version X.Y.Z`, commit, then tag vX.Y.Z.
"""

import argparse
import importlib
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/myharness"
AL = ROOT / "al"
GENERATED_DIRS = ("skills/al", "skills/harness", "agents", "vendor", "codex-skills")
MANIFESTS = (".claude-plugin/plugin.json", ".codex-plugin/plugin.json")
VERSION = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
MANIFEST_VERSION = re.compile(r'("version"\s*:\s*")([^"]*)(")')

ROOT_VAR = "${CLAUDE_PLUGIN_ROOT}"
ALCTL = ROOT_VAR + "/scripts/alctl"
HARNESS = ROOT_VAR + "/scripts/harness"
AL_SKILL_REWRITES = (
    ('"$HOME/.local/bin/alctl"', '"' + ALCTL + '"'),
    ("$HOME/.local/bin/alctl", ALCTL),
    ("${HOME}/.local/bin/alctl", ALCTL),
    ("~/.local/bin/alctl", ALCTL),
    ("$HOME/.claude/skills/al/", ROOT_VAR + "/skills/al/"),
)
# `/al` as a command: not part of a path (`skills/al/`, `al/claude`) or a longer word.
SLASH_AL = re.compile(r"(?<![\w/.:$-])/al(?![\w/.:-])")
HARNESS_REWRITES = (
    ("../../harness/skills/harness/desktop.md", "desktop.md"),
    ("../../../docs/native-ui.md", "native-ui.md"),
    ("uv run python -m harness.dashboard", HARNESS + " dashboard"),
    ("uv run python -m harness.", HARNESS + " -m harness."),
    ("uv run harness", HARNESS),
    ("`harness ", "`" + HARNESS + " "),
    ("\n   harness dashboard-desktop ", "\n   " + HARNESS + " dashboard-desktop "),
)


class BuildError(Exception):
    pass


def closure_paths():
    """The bootstrap closure, from the same function `alctl bootstrap` uses."""
    if str(AL) not in sys.path:
        sys.path.insert(0, str(AL))
    origin = importlib.import_module("installer.validator_origin")
    return [Path(p) for p in origin.closure_paths(AL)]


def canonical_storage_modules():
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from harness.storage import CANONICAL_MODULES

    return CANONICAL_MODULES


def mode_of(path):
    return 0o755 if path.stat().st_mode & 0o111 else 0o644


def rewrite_al_skill(text):
    for old, new in AL_SKILL_REWRITES:
        text = text.replace(old, new)
    text = SLASH_AL.sub("/myharness:al", text)
    if ".local/bin/alctl" in text or "$HOME/.claude/skills/al" in text:
        raise BuildError("AL skill keeps a global path the build does not know how to rewrite")
    return text


def rewrite_harness_skill(text):
    match = re.match(r"---\n(.*?)\n---\n", text, re.S)
    if not match:
        raise BuildError(".claude/commands/harness.md has no frontmatter")
    head = [line for line in match.group(1).splitlines() if not line.startswith("name:")]
    body = rewrite_harness_body(text[match.end() :])
    return "---\nname: harness\n" + "\n".join(head) + "\n---\n" + body


def rewrite_harness_body(body):
    for old, new in HARNESS_REWRITES:
        body = body.replace(old, new)
    body = SLASH_AL.sub("/myharness:al", body)
    if "uv run" in body or "python -m harness" in body:
        raise BuildError("Harness skill keeps a `uv run` form the build does not know")
    return body


def strip_hooks(text, name):
    match = re.match(r"---\n(.*?\n)---\n", text, re.S)
    if not match:
        raise BuildError(name + " has no frontmatter")
    lines, kept, skipping = match.group(1).splitlines(keepends=True), [], False
    for line in lines:
        if line.startswith("hooks:"):
            skipping = True
            continue
        if skipping and (line.startswith((" ", "\t")) or not line.strip()):
            continue
        skipping = False
        kept.append(line)
    return "---\n" + "".join(kept) + "---\n" + text[match.end() :]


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
    """{plugin-relative path: (bytes, mode)} for every generated file."""
    files = {}

    def put(name, data, mode=0o644):
        if name in files:
            raise BuildError("duplicate generated path " + name)
        files[name] = (data if isinstance(data, bytes) else data.encode(), mode)

    put(
        "vendor/review/verification_review_handoff.py",
        (AL / "verification_review_handoff.py").read_bytes(),
    )
    skill_root = AL / "claude/skills/al"
    for path in closure_paths():
        relative = path.relative_to(AL).as_posix()
        raw = path.read_bytes()
        put("vendor/al/" + relative, raw, mode_of(path))
        if skill_root in path.parents:
            name = "skills/al/" + path.relative_to(skill_root).as_posix()
            if path.suffix == ".md":
                put(name, rewrite_al_skill(raw.decode("utf-8")), mode_of(path))
            elif b".local/bin/alctl" in raw:
                raise BuildError(name + " names the global alctl outside the skill's Markdown")
            else:
                put(name, raw, mode_of(path))
    for path in sorted((AL / "claude/agents").glob("al-*.md")):
        put("agents/" + path.name, strip_hooks(path.read_text(), path.name))
    put(
        "skills/harness/SKILL.md",
        rewrite_harness_skill((ROOT / ".claude/commands/harness.md").read_text()),
    )
    put(
        "skills/harness/desktop.md",
        rewrite_harness_body((ROOT / "harness/skills/harness/desktop.md").read_text()),
    )
    put("skills/harness/native-ui.md", (ROOT / "docs/native-ui.md").read_bytes())
    for path in harness_files():
        put("vendor/harness/" + path.relative_to(ROOT).as_posix(), path.read_bytes(), mode_of(path))
    paired_storage = AL / "installer"
    for name in (*canonical_storage_modules(), "__init__.py"):
        path = paired_storage / name
        put(
            "vendor/harness/al/installer/" + name,
            path.read_bytes(),
            mode_of(path),
        )
    for name in ("myharness", "native-work", "light", "work"):
        put(f"codex-skills/{name}/SKILL.md", (PLUGIN / f"skills/{name}/SKILL.md").read_bytes())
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
