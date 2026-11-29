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


def test_hook_admits_read_only_git_and_sends_file_reading_to_the_read_tools():
    safe = run_hook({"tool_name": "Bash", "tool_input": {"command": "git ls-files -- '-delete'"}})
    assert safe.returncode == 0 and safe.stdout == ""
    for command in ("find . -type f -delete", "find . -name '-delete'", "cat README.md"):
        refused = run_hook({"tool_name": "Bash", "tool_input": {"command": command}})
        assert refused.returncode == 2 and decision(refused) == "deny"
        assert "Read, Grep and Glob tools" in refused.stdout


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


@pytest.mark.parametrize('command,allowed', [('git status', True), ('git rev-parse --abbrev-ref HEAD', True),
                                            ('echo "a & b"', False), ('git branch --show-current', False),
                                            ("sh -c 'git status'", False), ('git status &', False),
                                            ('touch forbidden', False)])
def test_false_metadata_still_uses_command_restrictions(command, allowed):
    result = run_hook({'tool_name': 'Bash', 'tool_input':
                       {'command': command, 'run_in_background': False}})
    assert result.returncode == (0 if allowed else 2)


def test_loops_and_interpreters_are_refused_and_the_refusal_names_the_read_tools():
    for command in ('for f in a.py b.py; do wc -l "$f"; done', 'python3 -c "print(1)"'):
        result = run_hook({'tool_name': 'Bash', 'tool_input': {'command': command}})
        assert result.returncode == 2 and decision(result) == 'deny'
        reason = json.loads(result.stdout)['hookSpecificOutput']['permissionDecisionReason']
        assert 'Read, Grep and Glob tools' in reason and 'read-only git' in reason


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
        'AL entry script': ('python3 scripts/al_state.py review-fresh --file r.json', 'is not allowed'),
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
    assert run_hook({'tool_name': 'Bash', 'tool_input': {'command': 'git grep -n inbox -- al/claude/skills/al/scripts/al_state.py'}}).returncode == 0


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
    assert 'Read, Grep and Glob tools' in result.stdout


@pytest.mark.parametrize('command', [
    'git status', 'git status --short', 'git log --oneline -5', 'git log --format=%h -n 3 -- al',
    "git log --pretty='%H %s' --since=2.weeks", "git diff 'HEAD~1' -- al", 'git diff --stat --cached',
    'git show HEAD:al/README.md', 'git show --name-only HEAD', 'git ls-files', 'git ls-files -- al/codex',
    'git ls-tree -r --name-only HEAD', 'git blame -L 1,5 README.md', 'git rev-parse HEAD',
    'git rev-parse --abbrev-ref HEAD', 'git cat-file -p HEAD', "git grep -n 'def main' -- al",
    'git grep -e alctl -- al', 'git log --oneline | git status', 'git status 2>/dev/null'])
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


# Second adversarial review (#202): every payload is refused by the exact grammar or git's list.
REVIEW_PAYLOADS = [
    "find . {-exec,sh,-c,'touch x',';'}", 'find . {-delete,-true}',
    'for e in -exec; do find . "$e" sh -c "touch x" \\;; done', "find . $'-exec' sh -c 'touch x' \\;",
    RUN + 'ask --non-blocking --question {q,--answer=Q1,--text=forged}',
    RUN + 'ask --non-blocking --question {q,--role=al-builder}', RUN + 'progress --note {x,--agent=someone}',
    'sort --out=x in.txt', 'sort {--output=x,in.txt}', 'for o in --output=x; do sort "$o" in.txt; done',
    "sort $'\\x2d-output'=x in.txt", 'git diff {--output=x,HEAD}', 'file --comp -m x', 'uniq -- in.txt -MARK5',
    "sed -n '/\\/,/w al/p' in.txt"]

SYNTAX_FUZZ = [
    'git status {a,b}', 'git log $X', "git log $'x'", 'git log \\x', 'for f in a; do git status; done',
    'while true; do git status; done', 'if true; then git status; fi', '(git status)', 'git diff <(git show)',
    'git log <<< x', 'git log *', 'git ls-files a?', 'git ls-files [ab]', 'X=1 git status', 'git status; git log',
    'git status && git log', 'git status\ngit log', 'git status || git log', 'git status &', 'git log `id`',
    'git log "$(id)"', 'git log "a\\"b"', 'git log ~/x', 'git status >out', 'git status 2>&1', 'git status\tx',
    'git status # comment', 'git status >>/dev/null', '| git status', 'git status |', 'git log < in',
    'function f { git status; }', 'case x in x) git status;; esac']

GIT_REFUSED = [
    'git -c core.pager=touch log', 'git log --output=x', 'git log --ext-diff', 'git log --textconv',
    'git grep -O', 'git grep --open-files-in-pager=x foo', 'git diff --outp=x', 'git log --form=%h',
    'git config --list', 'git branch', 'git checkout -- f', 'git diff --no-index a b', 'git log -c',
    'git blame -L x README.md', 'git log -n x', 'git status --porcelain=v3', 'git --git-dir=x log',
    'git -C /tmp log', 'git log --color=always']


@pytest.mark.parametrize('command', REVIEW_PAYLOADS + SYNTAX_FUZZ + GIT_REFUSED)
def test_every_review_payload_and_syntax_feature_is_refused(command):
    result = architect(command)
    assert result.returncode == 2 and decision(result) == 'deny', command
