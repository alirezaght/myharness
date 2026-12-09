#!/usr/bin/env python3
"""Prompt hook: hand a `/harness <request>` prompt to `harness intake`; ignore every other prompt.

Runs on every prompt, so it checks the prefix itself (any Python 3) and starts Harness only for a
Harness request. Supports Claude Code (`UserPromptSubmit`), Codex (`--plain`), and Antigravity
(`--antigravity` / `PreInvocation` payloads with `lastUserInput`, #320). Never blocks a prompt.
"""

import json
import os
import re
import subprocess
import sys

ENTRY = re.compile(r"^\s*[/$](?:myharness:)?harness(?:\s|$)")


def main():
    data = sys.stdin.read()
    is_agy = "--antigravity" in sys.argv[1:]
    try:
        event = json.loads(data)
        if "lastUserInput" in event and "prompt" not in event:
            is_agy = True
        prompt = (event.get("lastUserInput") if is_agy else event.get("prompt")) or ""
    except (ValueError, AttributeError):
        if is_agy:
            print("{}")
        return 0
    if not ENTRY.match(prompt):
        if is_agy:
            print("{}")
        return 0
    harness = os.path.join(os.path.dirname(os.path.abspath(__file__)), "harness")
    subprocess.run(
        [sys.executable, harness, "intake", *sys.argv[1:]], input=data, text=True, timeout=25
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
