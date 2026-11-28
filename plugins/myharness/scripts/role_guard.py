#!/usr/bin/env python3
"""PreToolUse Bash guard for the AL Architect roles when they run as plugin agents (#177, D5).

Plugin agents ignore the `hooks:` frontmatter that installs AL's read-only Bash guard for the
Architect, so the plugin applies it from hooks/hooks.json. For a call whose `agent_type` is an
Architect role (scoped `myharness:al-architect*` or bare `al-architect*`), this runs the plugin's
own copy of `al_readonly_guard.py` on the same input and denies exactly as it would. Any other
agent and the main session (no `agent_type`) are allowed. Input that cannot be read, or an
`agent_type` that is not a string, is denied: it cannot be shown not to be an Architect call.
"""

import contextlib
import io
import json
import sys
from pathlib import Path

ARCHITECTS = frozenset(
    {
        "al-architect",
        "al-architect-fallback",
        "myharness:al-architect",
        "myharness:al-architect-fallback",
    }
)
GUARD_DIR = Path(__file__).resolve().parent.parent / "skills/al/scripts"


def deny(reason):
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": "AL read-only agent: " + reason,
                }
            }
        )
    )
    print("AL read-only agent: " + reason, file=sys.stderr)
    return 2


def readonly_guard(raw):
    """Run al_readonly_guard.main on `raw`; its exit status (0 allow, 2 deny)."""
    sys.path.insert(0, str(GUARD_DIR))
    sys.dont_write_bytecode = True  # never write into the installed plugin
    try:
        import al_readonly_guard  # noqa: PLC0415 (from the plugin's own AL copy)
    except Exception as exc:  # the guard must exist: never allow without it
        return deny("read-only guard unavailable (" + type(exc).__name__ + ")")
    previous, output, code = sys.stdin, io.StringIO(), 0
    sys.stdin = io.StringIO(raw)
    try:
        with contextlib.redirect_stdout(output):
            al_readonly_guard.main()
    except SystemExit as exc:
        code = exc.code if exc.code in (0, 2) else 2
    finally:
        sys.stdin = previous
    if code == 0:
        return 0
    # The guard's own decision; its reason also goes to stderr, which Claude reads on exit 2.
    try:
        reason = json.loads(output.getvalue())["hookSpecificOutput"]["permissionDecisionReason"]
    except (ValueError, KeyError, TypeError):
        return deny("denied by the read-only guard")
    sys.stdout.write(output.getvalue())
    print(reason, file=sys.stderr)
    return 2


def main():
    try:
        raw = sys.stdin.read()
        data = json.loads(raw)
    except (ValueError, OSError, UnicodeDecodeError):
        return deny("unreadable hook input")
    if not isinstance(data, dict):
        return deny("malformed hook input")
    agent = data.get("agent_type")
    if agent is None:
        return 0
    if not isinstance(agent, str):
        return deny("malformed agent_type")
    if agent not in ARCHITECTS:
        return 0
    return readonly_guard(raw)


if __name__ == "__main__":
    sys.exit(main())
