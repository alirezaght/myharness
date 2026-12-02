"""Native hook inherits executable-wrapper validation without a workaround."""
import json
from pathlib import Path
import subprocess
import sys
# The read-only hook is an allowlist (#195 review): a command the shell policy admits still needs
# every node to be a read-only program, so a package runner or interpreter form is now denied.
import al_readonly_allow


def test_native_hook_uses_the_same_wrapper_grammar(repo):
    hook=Path(__file__).resolve().parents[1]/'scripts/al_readonly_guard.py'
    for command,allowed in [('uv run -- git reset --hard',False),('npm exec -- cp owned peer',False),
                            ("uv run -- rg 'git reset --hard' -- --write",True)]:
        proc=subprocess.run([sys.executable,str(hook)],input=json.dumps({'tool_name':'Bash','tool_input':{'command':'/usr/bin/false && '+command}}),cwd=repo,text=True,capture_output=True)
        assert (proc.returncode==0)==(allowed and not al_readonly_allow.check(command)),(command,proc.stdout,proc.stderr)
