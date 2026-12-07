#!/usr/bin/env python3
"""Package the /harness conversation flow for `harness skill show` (#294).

`.claude/commands/harness.md` is the source. Codex and globally installed skills receive it
through `harness skill show`, which reads `harness/skills/harness/conversation.md` from the
installed package, so that file is generated from the command, never edited by hand:

    python3 scripts/sync_conversation_skill.py          write it
    python3 scripts/sync_conversation_skill.py --check  exit 1 when it is stale
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMMAND = ROOT / ".claude" / "commands" / "harness.md"
TARGET = ROOT / "harness" / "skills" / "harness" / "conversation.md"
REWRITES = (
    ("../../harness/skills/harness/desktop.md", "desktop reference below"),
    ("uv run python -m harness.dashboard", "harness dashboard"),
    ("uv run python -m harness.", "python -m harness."),
    ("uv run harness", "harness"),
)
HEADER = (
    "<!-- Generated from .claude/commands/harness.md by scripts/sync_conversation_skill.py;"
    " do not edit. -->\n# Harness in this conversation\n\n"
)


def conversation_flow(command: str) -> str:
    match = re.match(r"---\n.*?\n---\n", command, re.S)
    if not match:
        raise ValueError(f"{COMMAND} has no frontmatter")
    body = command[match.end() :].lstrip("\n")
    body = body.replace('"$ARGUMENTS"', '"<the user\'s exact request>"')
    for old, new in REWRITES:
        body = body.replace(old, new)
    if "uv run" in body:
        raise ValueError("the command keeps a `uv run` form this script does not know")
    return HEADER + body


def main(argv: list[str]) -> int:
    expected = conversation_flow(COMMAND.read_text(encoding="utf-8"))
    if argv[1:] == ["--check"]:
        if TARGET.read_text(encoding="utf-8") != expected:
            print(f"{TARGET.relative_to(ROOT)} is stale: run {Path(__file__).name}")
            return 1
        return 0
    TARGET.write_text(expected, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
