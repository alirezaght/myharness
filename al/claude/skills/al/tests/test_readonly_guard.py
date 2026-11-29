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
REPO = '/nonexistent-al-repo'
RUN = '$HOME/.local/bin/alctl run --repository ' + REPO + ' --platform claude --session al-1 --existing-run -- '
PUT = (RUN + 'inbox put --attempt ' + ATTEMPT + ' --role al-architect <<\'AL_RESULT\'\n'
       '{"status": "APPROVED", "note": "> out; $(touch x)"}\nAL_RESULT')


def architect(command, **kwargs):
    return run_hook_as({'tool_name': 'Bash', 'tool_input': {'command': command}, 'agent_type': 'al-architect'}, **kwargs)


def test_inbox_put_is_the_one_al_command_a_read_only_role_may_run():
    # #195: the dispatched read-only role stores its result for its issued attempt, nothing else.
    for value, argv in (({'tool_name': 'Bash', 'tool_input': {'command': PUT}, 'agent_type': 'myharness:al-architect'}, ()),
                        ({'tool_name': 'Bash', 'tool_input': {'command': PUT}}, ('--role', 'al-architect')),
                        ({'tool_name': 'Bash', 'tool_input': {'command': PUT}, 'agent_type': 'al-architect-fallback'}, ())):
        result = run_hook_as(value, *argv)
        assert result.returncode == 0 and result.stdout == '', result.stdout
    denied = {
        'another role': (PUT.replace('--role al-architect', '--role al-engineer'), "this agent's own role"),
        'another AL command': (RUN + 'approved', 'may run only inbox put'),
        'AL entry script': ('python3 scripts/al_state.py review-fresh --file r.json', 'only `inbox put'),
        'unquoted heredoc': (PUT.replace("<<'AL_RESULT'", '<<AL_RESULT'), 'deny'),
        'command after the result': (PUT + '\ntouch pwned', 'nothing may follow'),
    }
    for name, (command, needle) in denied.items():
        result = architect(command)
        assert result.returncode == 2 and decision(result) == 'deny', name
        assert needle in result.stdout, (name, result.stdout)
    unknown = run_hook_as({'tool_name': 'Bash', 'tool_input': {'command': PUT}})
    assert unknown.returncode == 2 and 'cannot establish' in unknown.stdout
    # Inspection of AL's own sources stays allowed.
    assert run_hook({'tool_name': 'Bash', 'tool_input': {'command': 'rg -n inbox al/claude/skills/al/scripts/al_state.py'}}).returncode == 0


def test_inbox_put_bypasses_are_denied_by_the_hook():
    # A comment hides the heredoc operator from shell tokens: the body would run as commands.
    for name, command in (('comment', PUT.replace(" <<'AL_RESULT'", " # <<'AL_RESULT'").replace('{"status"', 'touch /pwned\n{"status"')),
                          ('chain', PUT.replace(" <<'AL_RESULT'", " && touch x <<'AL_RESULT'")),
                          ('second heredoc', PUT.replace(" <<'AL_RESULT'", " <<'X' <<'AL_RESULT'")),
                          ('substitution', PUT.replace('--session al-1', '--session $(id)')),
                          ('planted launcher', PUT.replace('$HOME/.local/bin/alctl', '/tmp/evil/alctl')),
                          ('repository launcher', PUT.replace('$HOME/.local/bin/alctl', REPO + '/alctl')),
                          ('untrusted launcher', PUT.replace('$HOME/.local/bin/alctl', '/opt/x/alctl')),
                          ('bare launcher', PUT.replace('$HOME/.local/bin/alctl', 'alctl')),
                          # A quoted launcher runs a repository-relative `$HOME/...` path.
                          ('single-quoted launcher', PUT.replace('$HOME/.local/bin/alctl', "'$HOME/.local/bin/alctl'")),
                          ('double-quoted launcher', PUT.replace('$HOME/.local/bin/alctl', '"$HOME/.local/bin/alctl"')),
                          ('quoted tilde launcher', PUT.replace('$HOME/.local/bin/alctl', '"~/.local/bin/alctl"')),
                          ('braced home launcher', PUT.replace('$HOME/.local/bin/alctl', "'${HOME}/.local/bin/alctl'")),
                          # An operation smuggled before `--` is the one al_state runs.
                          ('operation before --', PUT.replace('--existing-run -- inbox', '--existing-run approved -- inbox')),
                          ('another repository', PUT.replace('--repository ' + REPO, '--repository /elsewhere')),
                          ('another platform', PUT.replace('--platform claude', '--platform codex'))):
        result = architect(command)
        assert result.returncode == 2 and decision(result) == 'deny', name
    assert architect(PUT.replace('$HOME/.local/bin/alctl', '/tmp/evil/alctl'),
                     environment={'HARNESS_ALCTL': '/tmp/evil/alctl'}).returncode == 2
    trusted = architect(PUT.replace('$HOME/.local/bin/alctl', '/opt/al/alctl'), environment={'HARNESS_ALCTL': '/opt/al/alctl'})
    assert trusted.returncode == 0, trusted.stdout
    assert architect(PUT.replace('$HOME/.local/bin/alctl', HOME + '/.local/state/myharness-plugin/0.1.87/bin/alctl')).returncode == 0


def test_read_only_roles_keep_only_their_exact_messaging_commands(tmp_path):
    # Agents keep their in-dispatch AL commands (design decision 6); answering stays the supervisor's.
    record = tmp_path / 'record.json'
    record.write_text(json.dumps({'role': 'al-architect', 'decisions': []}))
    other = tmp_path / 'other.json'
    other.write_text(json.dumps({'role': 'al-engineer'}))
    for command, code in ((RUN + 'progress --note done --role al-architect', 0),
                          (RUN + "ask --blocking --question 'Which unit?' --role al-architect", 0),
                          (RUN + 'handoff-record --file ' + str(record), 0),
                          (RUN + 'handoff-record --file ' + str(other), 2),
                          (RUN + 'handoff-record --file ' + str(record) + ' --writer w1', 2),
                          (RUN + 'progress --note done --role al-engineer', 2),
                          (RUN + "ask --blocking --question 'x' --agent someone", 2),
                          (RUN + 'ask --answer Q1 --text yes', 2),
                          (RUN + 'ask --blocking --answer=Q1 --text=yes', 2),
                          (RUN + 'ask --blocking --ans Q1 --te yes', 2),
                          (RUN + "ask --blocking --question 'x' --forw Q1", 2),
                          (RUN + 'planning report --file r.json', 2),
                          (RUN.replace(' -- ', ' approved -- ') + 'progress --note done', 2),
                          (RUN + 'progress --note done -- approved', 2),
                          (RUN + 'spec-gate SPEC_READY', 2),
                          (RUN.replace('$HOME/.local/bin/alctl', 'alctl') + 'progress --note done', 2)):
        result = architect(command)
        assert result.returncode == code, (command, result.stdout)


@pytest.mark.parametrize('command', [
    "ksh -c 'touch x'", "csh -c 'touch x'", 'python3 script.py', "sqlite3 db 'create table t(x)'",
    'curl -o out https://example.invalid', "osascript -e 'do shell script \"touch x\"'", "vim -c ':w x'",
    'ex file', 'make', 'tar -xf a.tar', 'rsync a b', 'ditto a b', 'unzip a.zip', 'npx thing', 'uniq in out',
    'split big part', 'diff --output=x a b', './anything', 'caffeinate alctl update --all', 'arch alctl update --all',
    'script log alctl update --all', 'awk \'{system("touch x")}\' f', "sed -n 'w out' f", "sed -i '' s/a/b/ f",
    'find . -exec cat {} +', 'sort -o out f', 'git config user.name x', 'git worktree add x', 'git checkout -- f',
    'git diff --output=x', 'rg --pre ./x pattern', '/tmp/x/cat f', 'cat f > /tmp/out', 'less f', 'xargs cat',
    'GIT_EXTERNAL_DIFF=x git diff', 'tee f', 'printf x | tee f', 'git config --list', 'git config --get user.name',
    'RIPGREP_CONFIG_PATH=/tmp/x rg foo', 'LESSOPEN="|x %s" cat f'])
def test_programs_off_the_read_only_allowlist_are_denied(command):
    result = architect(command)
    assert result.returncode == 2 and decision(result) == 'deny', command
    assert 'read-only allowlist' in result.stdout


@pytest.mark.parametrize('command', [
    'git status', 'git log --oneline -5', 'git diff HEAD~1 -- al', 'git show HEAD:al/README.md', 'git ls-files',
    'git branch --show-current', 'git blame -L 1,5 README.md', 'git rev-parse HEAD',
    'rg -n "def main" al', 'grep -rn alctl al', 'find al -name "*.py" -type f', "sed -n '1,80p' README.md",
    "sed -n '/^## /p' README.md", 'tail -n +1 a.md b.md', 'wc -l README.md', 'ls -la', 'cat README.md | head -n 5',
    'jq .version plugin.json', 'sort -u a | uniq -c', 'for f in a b; do wc -l "$f"; done',
    'git ls-files | while read -r f; do head -n 3 "$f"; done', 'diff a b', 'stat README.md', 'du -sh al',
    'tree -L 2', 'file README.md', 'cut -d: -f1 a', 'echo done', 'cat README.md 2>/dev/null'])
def test_read_only_inspection_stays_allowed(command):
    result = architect(command)
    assert result.returncode == 0, (command, result.stdout)


def test_the_native_architect_hook_establishes_its_role_for_inbox_put(tmp_path):
    # Native agents run the hook from their frontmatter without agent_type in the input: the
    # command itself must name the role, or the Architect could never store its result.
    import re
    root = Path(__file__).resolve().parents[4]
    scripts = tmp_path / '.claude/skills/al'
    scripts.mkdir(parents=True)
    (scripts / 'scripts').symlink_to(GUARD.parent)
    for role in ('architect', 'architect-fallback'):
        text = (root / 'claude/agents' / ('al-' + role + '.md')).read_text()
        command = json.loads(re.search(r'^\s+command: (".*")$', text, re.M).group(1))
        plain = PUT.replace(REPO, str(tmp_path))
        for put, code in ((plain, 0), (plain.replace('--role al-architect', '--role al-builder'), 2)):
            result = subprocess.run(['sh', '-c', command], input=json.dumps({'tool_name': 'Bash', 'tool_input': {'command': put}}),
                                    text=True, capture_output=True, timeout=10,
                                    env={'PATH': '/usr/bin:/bin', 'CLAUDE_PROJECT_DIR': str(tmp_path), 'HOME': HOME})
            assert result.returncode == code, (role, result.stdout, result.stderr)
