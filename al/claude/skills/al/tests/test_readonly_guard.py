"""Exercise the real hook boundary, including malformed and allowed input."""
import json
import os
import subprocess
import sys

import pytest
from pathlib import Path

GUARD = Path(__file__).resolve().parents[1] / "scripts" / "al_readonly_guard.py"


def run_hook(value):
    raw = value if isinstance(value, str) else json.dumps(value)
    return subprocess.run([sys.executable, str(GUARD)], input=raw, text=True,
                          capture_output=True, check=False, timeout=5)


def decision(result):
    payload = json.loads(result.stdout)
    return payload["hookSpecificOutput"]["permissionDecision"]


def test_hook_allows_a_quoted_find_search_and_denies_real_actions():
    safe = run_hook({"tool_name": "Bash", "tool_input": {"command": "find . -name '-delete'"}})
    assert safe.returncode == 0 and safe.stdout == ""
    mutation = run_hook({"tool_name": "Bash", "tool_input": {"command": "find . -type f -delete"}})
    assert mutation.returncode == 2 and decision(mutation) == "deny"


def test_hook_fails_closed_for_malformed_bash_input_and_ignores_other_tools():
    for raw in ("{", {"tool_name": "Bash", "tool_input": {"command": 4}}):
        result = run_hook(raw)
        assert result.returncode == 2 and decision(result) == "deny"
    other = run_hook({"tool_name": "Read", "tool_input": {}})
    assert other.returncode == 0 and other.stdout == ""


@pytest.mark.parametrize('background', [True, None, 0, 1, 'false', 'true', [], {}])
def test_background_metadata_fails_closed(background):
    result = run_hook({'tool_name': 'Bash', 'tool_input':
                       {'command': 'git status', 'run_in_background': background}})
    assert result.returncode == 2 and decision(result) == 'deny'
    assert 'background' in result.stdout


@pytest.mark.parametrize('command,allowed', [('git status', True), ('echo "a & b"', True),
                                            ('git branch --show-current', True),
                                            ("sh -c 'git branch --show-current'", True),
                                            ("sh -c 'wc -l README.md'", True),
                                            ('git branch --show-current --delete old', False),
                                            ('git status &', False), ("sh -c 'git status &'", False),
                                            ('touch forbidden', False)])
def test_false_metadata_still_uses_command_restrictions(command, allowed):
    result = run_hook({'tool_name': 'Bash', 'tool_input':
                       {'command': command, 'run_in_background': False}})
    assert result.returncode == (0 if allowed else 2)


def test_loop_over_read_only_commands_passes_and_refusal_suggests_idioms():
    loop = run_hook({'tool_name': 'Bash', 'tool_input':
                     {'command': 'for f in a.py b.py; do wc -l "$f"; done'}})
    assert loop.returncode == 0 and loop.stdout == ''
    inline = run_hook({'tool_name': 'Bash', 'tool_input': {'command': 'python3 -c "print(1)"'}})
    assert inline.returncode == 2 and decision(inline) == 'deny'
    reason = json.loads(inline.stdout)['hookSpecificOutput']['permissionDecisionReason']
    assert 'inline interpreter' in reason and 'tail -n +1' in reason
    assert 'jq' in reason and 'for f in' in reason


def test_readonly_role_configuration_preserves_guarded_bash_boundary():
    import re
    root = Path(__file__).resolve().parents[4]
    for role in ('architect', 'architect-fallback', 'designer', 'designer-fallback', 'scout'):
        text = (root / 'claude/agents' / ('al-' + role + '.md')).read_text()
        tools = re.search(r'^tools: (.+)$', text, re.M).group(1)
        assert 'background tool execution' in text and 'database proxies' in text
        if 'Bash' in tools:
            assert role in {'architect', 'architect-fallback'}
            assert 'matcher: "Bash"' in text and 'al_readonly_guard.py' in text
        else:
            assert role in {'designer', 'designer-fallback', 'scout'}
        codex = (root / 'codex/agents' / ('al-' + role + '.toml')).read_text()
        assert 'sandbox_mode = "read-only"' in codex
        assert 'background tool execution' in codex


def test_a_guard_crash_denies_instead_of_failing_open():
    # Exit 1 is non-blocking for Claude Code, so a crash would let the command run: a command
    # nested deeper than the parser's recursion limit must be denied like any refused command.
    deep = 'echo ' + '$(' * 500 + 'touch pwned' + ')' * 500
    result = run_hook({'tool_name': 'Bash', 'tool_input': {'command': deep}})
    assert result.returncode == 2 and decision(result) == 'deny'
    assert 'RecursionError' in json.loads(result.stdout)['hookSpecificOutput'][
        'permissionDecisionReason']


def test_any_unexpected_guard_exception_denies(monkeypatch, capsys):
    import io
    sys.path.insert(0, str(GUARD.parent))
    try:
        import al_readonly_guard
        import al_shell
    finally:
        sys.path.remove(str(GUARD.parent))

    def broken(command, mode):
        raise RuntimeError('injected parser failure')

    monkeypatch.setattr(al_shell, 'check', broken)
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps(
        {'tool_name': 'Bash', 'tool_input': {'command': 'git status'}})))
    with pytest.raises(SystemExit) as exited:
        al_readonly_guard.main()
    assert exited.value.code == 2
    reason = json.loads(capsys.readouterr().out)['hookSpecificOutput']
    assert reason['permissionDecision'] == 'deny' and 'RuntimeError' in reason[
        'permissionDecisionReason']


# A home outside every temporary directory and repository: the guard trusts launchers by resolved path.
HOME = '/nonexistent-al-home'


def run_hook_as(value, *argv, environment=None):
    raw = json.dumps(value)
    env = {k: v for k, v in os.environ.items() if k != 'HARNESS_ALCTL'}
    env.update(HOME=HOME, CLAUDE_PROJECT_DIR='/nonexistent-al-repo', **(environment or {}))
    return subprocess.run([sys.executable, str(GUARD), *argv], input=raw, text=True, env=env,
                          capture_output=True, check=False, timeout=5)


ATTEMPT = 'cd' * 12
PUT = ('"$HOME/.local/bin/alctl" run --repository /repo --platform claude --session al-1 --existing-run -- '
       'inbox put --attempt ' + ATTEMPT + ' --role al-architect <<\'AL_RESULT\'\n'
       '{"status": "APPROVED", "note": "> out; $(touch x)"}\nAL_RESULT')


def test_inbox_put_is_the_one_al_command_a_read_only_role_may_run():
    # #195: the dispatched read-only role stores its result for its issued attempt, nothing else.
    plain = PUT
    for value, argv in (({'tool_name': 'Bash', 'tool_input': {'command': plain}, 'agent_type': 'myharness:al-architect'}, ()),
                        ({'tool_name': 'Bash', 'tool_input': {'command': plain}}, ('--role', 'al-architect')),
                        ({'tool_name': 'Bash', 'tool_input': {'command': plain},
                          'agent_type': 'al-architect-fallback'}, ())):
        result = run_hook_as(value, *argv)
        assert result.returncode == 0 and result.stdout == '', result.stdout
    denied = {
        'another role': ({'tool_name': 'Bash', 'tool_input': {'command': plain.replace('--role al-architect', '--role al-engineer')},
                          'agent_type': 'al-architect'}, (), "this agent's own role"),
        'unknown role': ({'tool_name': 'Bash', 'tool_input': {'command': plain}}, (), 'cannot establish'),
        'another AL command': ({'tool_name': 'Bash', 'tool_input': {'command': 'alctl run --session al-1 -- approved'},
                                'agent_type': 'al-architect'}, (), 'only `inbox put'),
        'AL entry script': ({'tool_name': 'Bash', 'tool_input': {'command': 'python3 scripts/al_state.py review-fresh --file r.json'},
                             'agent_type': 'al-architect'}, (), 'only `inbox put'),
        'unquoted heredoc': ({'tool_name': 'Bash', 'tool_input': {'command': plain.replace("<<'AL_RESULT'", '<<AL_RESULT')},
                              'agent_type': 'al-architect'}, (), 'heredocs unsupported'),
        'command after the result': ({'tool_name': 'Bash', 'tool_input': {'command': plain + '\ntouch pwned'},
                                      'agent_type': 'al-architect'}, (), 'deny'),
    }
    for name, (value, argv, needle) in denied.items():
        result = run_hook_as(value, *argv)
        assert result.returncode == 2 and decision(result) == 'deny', name
        assert needle in result.stdout, (name, result.stdout)
    # Inspection of AL's own sources stays allowed.
    assert run_hook({'tool_name': 'Bash', 'tool_input': {'command': 'rg -n inbox al/claude/skills/al/scripts/al_state.py'}}).returncode == 0


def test_inbox_put_bypasses_are_denied_by_the_hook():
    # A comment hides the heredoc operator from shell tokens: the body would run as commands.
    for name, command in (('comment', PUT.replace(" <<'AL_RESULT'", " # <<'AL_RESULT'").replace('{"status"', 'touch /pwned\n{"status"')),
                          ('chain', PUT.replace(" <<'AL_RESULT'", " && touch x <<'AL_RESULT'")),
                          ('second heredoc', PUT.replace(" <<'AL_RESULT'", " <<'X' <<'AL_RESULT'")),
                          ('substitution', PUT.replace('--session al-1', '--session $(id)')),
                          ('planted launcher', PUT.replace('"$HOME/.local/bin/alctl"', '/tmp/evil/alctl')),
                          ('repository launcher', PUT.replace('"$HOME/.local/bin/alctl"', '/nonexistent-al-repo/alctl')),
                          ('untrusted launcher', PUT.replace('"$HOME/.local/bin/alctl"', '/opt/x/alctl')),
                          ('bare launcher', PUT.replace('"$HOME/.local/bin/alctl"', 'alctl'))):
        result = run_hook_as({'tool_name': 'Bash', 'tool_input': {'command': command}, 'agent_type': 'al-architect'})
        assert result.returncode == 2 and decision(result) == 'deny', name
    planted = run_hook_as({'tool_name': 'Bash', 'tool_input': {'command': PUT.replace('"$HOME/.local/bin/alctl"', '/tmp/evil/alctl')},
                           'agent_type': 'al-architect'}, environment={'HARNESS_ALCTL': '/tmp/evil/alctl'})
    assert planted.returncode == 2
    trusted = run_hook_as({'tool_name': 'Bash', 'tool_input': {'command': PUT.replace('"$HOME/.local/bin/alctl"', '/opt/al/alctl')},
                           'agent_type': 'al-architect'}, environment={'HARNESS_ALCTL': '/opt/al/alctl'})
    assert trusted.returncode == 0, trusted.stdout


def test_read_only_roles_keep_their_communication_commands():
    # Agents keep their in-dispatch AL commands (design decision 6); answering stays the supervisor's.
    for command, code in (('alctl run --session al-1 --existing-run -- progress --note done --role al-architect', 0),
                          ("alctl run --session al-1 -- ask --blocking --question 'Which unit?' --role al-architect", 0),
                          ('alctl run --session al-1 -- handoff-record --file r.json', 0),
                          ('alctl run --session al-1 -- ask --answer Q1 --text yes', 2),
                          ('alctl run --session al-1 -- planning report --file r.json', 2)):
        result = run_hook_as({'tool_name': 'Bash', 'tool_input': {'command': command}, 'agent_type': 'al-architect'})
        assert result.returncode == code, (command, result.stdout)


def test_the_native_architect_hook_establishes_its_role_for_inbox_put(tmp_path):
    # Native agents run the hook from their frontmatter without agent_type in the input: the
    # command itself must name the role, or the Architect could never store its result.
    import re
    root = Path(__file__).resolve().parents[4]
    scripts = tmp_path / '.claude/skills/al'
    scripts.mkdir(parents=True)
    (scripts / 'scripts').symlink_to(GUARD.parent)
    plain = PUT
    for role in ('architect', 'architect-fallback'):
        text = (root / 'claude/agents' / ('al-' + role + '.md')).read_text()
        command = json.loads(re.search(r'^\s+command: (".*")$', text, re.M).group(1))
        for put, code in ((plain, 0), (plain.replace('--role al-architect', '--role al-builder'), 2)):
            result = subprocess.run(['sh', '-c', command], input=json.dumps({'tool_name': 'Bash', 'tool_input': {'command': put}}),
                                    text=True, capture_output=True, timeout=10,
                                    env={'PATH': '/usr/bin:/bin', 'CLAUDE_PROJECT_DIR': str(tmp_path), 'HOME': HOME})
            assert result.returncode == code, (role, result.stdout, result.stderr)
