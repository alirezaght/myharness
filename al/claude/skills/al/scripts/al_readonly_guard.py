#!/usr/bin/env python3
"""Read-only shell hook, backed by AL's restricted command parser.

The one AL command a read-only role may run is `inbox put` (#195), with its own role and its
result in a quoted heredoc (al_readonly_inbox); every other AL invocation is refused. The role is
the hook input's `agent_type` (plugin agents) or `--role ROLE` given to this hook (native agent
frontmatter); without either, `inbox put` is refused too."""
import json
import sys
import al_shell
import al_readonly_inbox

# Inline interpreters (python3 -c, node -e) run arbitrary code and stay refused; these pass.
IDIOMS=('Read-only inspection idioms that pass: rg/grep, find (no -delete/-exec writes), '
        'cat/head/tail (tail -n +1 FILE... prints several files with headers), sed -n, wc, jq, '
        'git status/diff/log/show/ls-files, and simple for/while loops whose bodies use only these '
        '(for f in a b; do wc -l "$f"; done). Inline interpreters such as python3 -c are refused; '
        'use jq or the Read/Grep tools instead.')

def deny(reason):
    print(json.dumps({'hookSpecificOutput':{'hookEventName':'PreToolUse','permissionDecision':'deny','permissionDecisionReason':'AL read-only agent: '+reason}}))
    raise SystemExit(2)

def guard_role(data,argv):
    """This agent's AL role: the hook's --role argument, else the input's agent_type; None when unknown."""
    if len(argv)==2 and argv[0]=='--role':return al_readonly_inbox.own_role(argv[1])
    if argv:return None
    return al_readonly_inbox.own_role(data.get('agent_type'))

def main(argv=None):
    argv=sys.argv[1:] if argv is None else argv
    try:
        data=json.loads(sys.stdin.read())
        if not isinstance(data,dict) or not isinstance(data.get('tool_name'),str): deny('malformed hook input')
        if data['tool_name']!='Bash': return
        tool=data.get('tool_input')
        if not isinstance(tool,dict) or not isinstance(tool.get('command'),str): deny('malformed Bash input')
        if 'run_in_background' in tool:
            if type(tool['run_in_background']) is not bool: deny('malformed background metadata')
            if tool['run_in_background']: deny('background execution is prohibited')
        put=al_readonly_inbox.inbox_put(tool['command'])
        if put is not None:
            role=guard_role(data,argv)
            if role is None: deny('inbox put needs the dispatched role, which this hook cannot establish')
            if al_readonly_inbox.own_role(put['role'])!=role: deny('inbox put --role must be this agent\'s own role ('+role+')')
            return
        hits=al_shell.check(tool['command'],'readonly')+al_readonly_inbox.invocations(tool['command'])
        if hits: deny('; '.join(hits)+'. '+IDIOMS)
    except (ValueError,TypeError): deny('malformed hook JSON/input')
    except SystemExit: raise
    except Exception as exc:  # any crash (e.g. RecursionError on deep nesting) must deny, never allow
        deny('the read-only guard could not check this command ('+type(exc).__name__+')')

if __name__=='__main__': main()
