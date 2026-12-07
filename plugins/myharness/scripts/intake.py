#!/usr/bin/env python3
"""Prompt hook: hand a `/harness <request>` prompt to `harness intake`; ignore every other prompt.

Runs on every prompt, so it checks the prefix itself (any Python 3) and starts Harness only for a
Harness request. It never blocks or alters the developer's prompt.
"""

import json
import os
import re
import subprocess
import sys

ENTRY = re.compile(r"^\s*[/$](?:myharness:)?harness(?:\s|$)")


def main():
    data = sys.stdin.read()
    try:
        prompt = json.loads(data).get("prompt") or ""
    except (ValueError, AttributeError):
        return 0
    if not ENTRY.match(prompt):
        return 0
    harness = os.path.join(os.path.dirname(os.path.abspath(__file__)), "harness")
    subprocess.run(
        [sys.executable, harness, "intake", *sys.argv[1:]], input=data, text=True, timeout=25
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
