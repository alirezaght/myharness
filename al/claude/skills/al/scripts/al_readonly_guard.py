#!/usr/bin/env python3
"""Read-only shell hook: a tiny exact grammar of read-only git and the AL commands a read-only role keeps.

The raw text must be plain words, quotes and pipes (al_readonly_allow.words), and every command
read-only git with its exact option list; files are read with the Read, Grep and Glob tools.
Admitted git is rewritten through `updatedInput` (al_readonly_allow.rewrite) so that no program
planted in the repository's git configuration, hooks or environment runs. The only AL commands admitted are `inbox put` for the agent's issued
attempt and its `progress`, `ask` and `handoff-record`, parsed with AL's own grammar from a
trusted launcher (al_readonly_inbox). The role is the hook input's `agent_type` (plugin agents) or
`--role ROLE` given to this hook (native agent frontmatter)."""
import json
import os
import shlex
import sys
import al_shell
import al_readonly_allow
import al_readonly_inbox

IDIOMS=al_readonly_allow.HINT+(' AL commands: `inbox put --attempt ID --role ROLE` with its result in a quoted '
                               'heredoc, and `progress`, `ask --blocking|--non-blocking` and `handoff-record`, each '
                               'from the trusted launcher with --repository set to this project.')

def deny(reason):
    print(json.dumps({'hookSpecificOutput':{'hookEventName':'PreToolUse','permissionDecision':'deny','permissionDecisionReason':'AL read-only agent: '+reason}}))
    raise SystemExit(2)

def guard_role(data,argv):
    """This agent's AL role: the hook's --role argument, else the input's agent_type; None when unknown."""
    if len(argv)==2 and argv[0]=='--role':return al_readonly_inbox.own_role(argv[1])
    if argv:return None
    return al_readonly_inbox.own_role(data.get('agent_type'))

def launcher_command(command):
    """Keep the conversation binding and discard ambient launcher, Git and shell overrides."""
    typed, remainder = command.split(' ', 1)
    home = os.environ.get('HOME') or os.path.expanduser('~')
    launcher = typed
    for prefix in ('$HOME/', '~/'):
        if typed.startswith(prefix):
            launcher = os.path.join(home, typed[len(prefix):])
            break
    environment = ['/usr/bin/env', '-i', 'HOME=' + home, 'PATH=/usr/bin:/bin', 'LC_ALL=C']
    for key in ('CLAUDE_PROJECT_DIR', 'CLAUDE_SESSION_ID', 'CLAUDE_CODE_SESSION_ID'):
        if os.environ.get(key):
            environment.append(key + '=' + os.environ[key])
    return shlex.join([*environment, launcher]) + ' ' + remainder

def main(argv=None):
    argv=sys.argv[1:] if argv is None else argv
    try:
        data=json.loads(sys.stdin.read())
        if not isinstance(data,dict) or not isinstance(data.get('tool_name'),str): deny('malformed hook input')
        if data['tool_name']!='Bash': return
        tool=data.get('tool_input')
        if not isinstance(tool,dict) or not isinstance(tool.get('command'),str): deny('malformed Bash input')
        if tool.get('dangerouslyDisableSandbox', False) is not False: deny('the host sandbox must stay enabled')
        if 'run_in_background' in tool:
            if type(tool['run_in_background']) is not bool: deny('malformed background metadata')
            if tool['run_in_background']: deny('background execution is prohibited')
        command=tool['command']
        guarded = command.startswith(al_readonly_allow.INERT_PREFIX)
        command = command.removeprefix(al_readonly_allow.INERT_PREFIX)
        if al_readonly_inbox.attempted(command):
            ok,value=al_readonly_inbox.al_invocation(command,role=guard_role(data,argv))
            if not ok: deny(value+'. '+IDIOMS)
            safe=launcher_command(command)
        else:
            hits=al_shell.check(command,'readonly')+al_readonly_allow.check(command)
            if hits: deny('; '.join(dict.fromkeys(hits))+'. '+IDIOMS)
            cwd=data.get('cwd') if isinstance(data.get('cwd'),str) else (os.environ.get('CLAUDE'+'_PROJECT_DIR') or os.getcwd())
            safe,why=al_readonly_allow.rewrite(command,cwd=cwd,home=os.environ.get('HOME') or '/nonexistent')
            if safe is None: deny(why+'. '+IDIOMS)
        if not guarded: deny('prefix this command with '+repr(al_readonly_allow.INERT_PREFIX)+' so a host that ignores updatedInput exits safely')
        # Preserve normal host permission checks on the rewritten command.
        print(json.dumps({'hookSpecificOutput':{'hookEventName':'PreToolUse','updatedInput':dict(tool,command=safe)}}))
    except (ValueError,TypeError): deny('malformed hook JSON/input')
    except SystemExit: raise
    except Exception as exc:  # any crash (e.g. RecursionError on deep nesting) must deny, never allow
        deny('the read-only guard could not check this command ('+type(exc).__name__+')')

if __name__=='__main__': main()
