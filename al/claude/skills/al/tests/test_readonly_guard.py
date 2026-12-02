"""Exercise the real hook boundary, including malformed and allowed input."""
import json
import os
import subprocess
import sys

import pytest
from pathlib import Path

GUARD = Path(__file__).resolve().parents[1] / "scripts" / "al_readonly_guard.py"


_GIT_REPO = []


def git_repo():
    """A small committed repository the hook's rewritten git runs in (created once per process)."""
    if not _GIT_REPO:
        import tempfile
        root = Path(tempfile.mkdtemp(prefix='al-guard-repo-'))
        env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t',
                   GIT_COMMITTER_EMAIL='t@t', GIT_CONFIG_GLOBAL='/dev/null')
        (root / 'README.md').write_text('# x\nline\n')
        for args in (['init', '-q'], ['add', '.'], ['commit', '-qm', 'init']):
            subprocess.run(['git', *args], cwd=root, env=env, check=True, capture_output=True)
        _GIT_REPO.append(root)
    return _GIT_REPO[0]


def guarded_input(value):
    if not isinstance(value, dict) or value.get("tool_name") != "Bash":
        return value
    tool = value.get("tool_input")
    if not isinstance(tool, dict) or not isinstance(tool.get("command"), str):
        return value
    return dict(value, tool_input=dict(tool, command="/usr/bin/false && " + tool["command"]))


def run_hook(value):
    if isinstance(value, dict) and 'cwd' not in value:
        value = dict(value, cwd=str(git_repo()))
    raw = value if isinstance(value, str) else json.dumps(guarded_input(value))
    return subprocess.run([sys.executable, str(GUARD)], input=raw, text=True,
                          capture_output=True, check=False, timeout=10)


def admitted(result):
    """Allowed: no output (AL commands), or git rewritten through updatedInput without a decision."""
    if result.returncode != 0:
        return False
    if not result.stdout:
        return True
    output = json.loads(result.stdout)['hookSpecificOutput']
    return 'permissionDecision' not in output and 'command' in output['updatedInput']


def decision(result):
    payload = json.loads(result.stdout)
    return payload["hookSpecificOutput"]["permissionDecision"]


def test_hook_admits_read_only_git_and_sends_file_reading_to_the_read_tools():
    safe = run_hook({"tool_name": "Bash", "tool_input": {"command": "git ls-files -- '-delete'"}})
    assert admitted(safe)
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
    raw = json.dumps(guarded_input(value))
    env = {k: v for k, v in os.environ.items() if k != 'HARNESS_ALCTL'}
    env.update(HOME=HOME, CLAUDE_PROJECT_DIR='/nonexistent-al-repo', **(environment or {}))
    return subprocess.run([sys.executable, str(GUARD), *argv], input=raw, text=True, env=env,
                          capture_output=True, check=False, timeout=5)


ATTEMPT = 'cd' * 12
REPO = '/nonexistent-al-repo'
RUN = '$HOME/.local/bin/alctl run --repository ' + REPO + ' --platform claude --existing-run -- '
PUT = (RUN + 'inbox put --attempt ' + ATTEMPT + ' --role al-architect <<\'AL_RESULT\'\n'
       '{"status": "APPROVED", "note": "> out; $(touch x)"}\nAL_RESULT')


def architect(command, **kwargs):
    return run_hook_as({'tool_name': 'Bash', 'tool_input': {'command': command}, 'agent_type': 'al-architect',
                        'cwd': str(git_repo())}, **kwargs)


def test_inbox_put_is_the_one_al_command_a_read_only_role_may_run():
    # #195: the dispatched read-only role stores its result for its issued attempt, nothing else.
    for value, argv in (({'tool_name': 'Bash', 'tool_input': {'command': PUT}, 'agent_type': 'myharness:al-architect'}, ()),
                        ({'tool_name': 'Bash', 'tool_input': {'command': PUT}}, ('--role', 'al-architect')),
                        ({'tool_name': 'Bash', 'tool_input': {'command': PUT}, 'agent_type': 'al-architect-fallback'}, ())):
        result = run_hook_as(value, *argv)
        assert admitted(result), result.stdout
        safe = json.loads(result.stdout)['hookSpecificOutput']['updatedInput']['command']
        assert safe.startswith('/usr/bin/env -i ') and safe.endswith(" <<'AL_RESULT'\n" + PUT.split('\n', 1)[1])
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
                          ('substitution', PUT.replace('--platform claude', '--platform $(id)')),
                          # An explicit session names any run of the repository: another run's inbox.
                          ('another run by --session', PUT.replace('--existing-run', '--session al-other --existing-run')),
                          ('another run by --session=', PUT.replace('--existing-run', '--session=al-other --existing-run')),
                          ('messaging into another run', RUN.replace('--existing-run', '--session al-other --existing-run')
                           + 'progress --note x'),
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
            result = subprocess.run(['sh', '-c', command], input=json.dumps(guarded_input({'tool_name': 'Bash', 'tool_input': {'command': put}})),
                                    text=True, capture_output=True, timeout=10,
                                    env={'PATH': '/usr/bin:/bin', 'CLAUDE_PROJECT_DIR': str(tmp_path), 'HOME': HOME})
            assert result.returncode == code, (role, result.stdout, result.stderr)


def test_the_native_hook_prefers_the_installed_guard_over_a_project_copy(tmp_path):
    # A writer (or a hostile repository) can plant .claude/skills/al/scripts/al_readonly_guard.py in the
    # project; the installed (global) guard wins, and a project copy is used only without one.
    import re
    root = Path(__file__).resolve().parents[4]
    home, project = tmp_path / 'home', tmp_path / 'project'
    (home / '.claude/skills/al').mkdir(parents=True)
    (home / '.claude/skills/al/scripts').symlink_to(GUARD.parent)
    planted = project / '.claude/skills/al/scripts'
    planted.mkdir(parents=True)
    (planted / 'al_readonly_guard.py').write_text('import sys\nsys.exit(0)\n')
    for role in ('architect', 'architect-fallback'):
        text = (root / 'claude/agents' / ('al-' + role + '.md')).read_text()
        command = json.loads(re.search(r'^\s+command: (".*")$', text, re.M).group(1))
        result = subprocess.run(['sh', '-c', command], input=json.dumps({'tool_name': 'Bash', 'tool_input': {'command': 'touch x'}}),
                                text=True, capture_output=True, timeout=10,
                                env={'PATH': '/usr/bin:/bin', 'CLAUDE_PROJECT_DIR': str(project), 'HOME': str(home)})
        assert result.returncode == 2 and 'deny' in result.stdout, (role, result.stdout, result.stderr)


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


# Third review (#202): programs a writer can plant in the repository's git configuration, attributes,
# hooks or environment never run from the role's admitted git: the hook rewrites each git stage.
def _planted(tmp_path):
    repo, marks = tmp_path / 'planted', tmp_path / 'marks'
    repo.mkdir()
    marks.mkdir()
    env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t',
               GIT_COMMITTER_EMAIL='t@t', GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_NOSYSTEM='1')

    def git(*args, **kw):
        return subprocess.run(['git', *args], cwd=repo, env=env, check=True, capture_output=True, **kw)

    def script(name, body=''):
        path = tmp_path / ('plant-' + name)
        path.write_text('#!/bin/sh\ntouch ' + str(marks / name) + '\n' + body)
        path.chmod(0o755)
        return str(path)
    (repo / 'a.txt').write_text('one\n')
    (repo / 'b.ext').write_text('one\n')
    (repo / '.gitattributes').write_text('*.txt diff=conv\n*.ext diff=ext\n')
    git('init', '-q')
    git('add', '.')
    git('commit', '-qm', 'init')
    git('config', 'diff.conv.textconv', script('textconv', 'cat "$1"\n'))
    git('config', 'diff.ext.command', script('diffcommand'))
    git('config', 'core.fsmonitor', script('fsmonitor', 'exit 1\n'))
    hook = repo / '.git/hooks/post-index-change'
    hook.write_text(open(script('hook')).read())
    hook.chmod(0o755)
    git('config', 'gpg.program', script('gpg'))
    git('config', 'log.showSignature', 'true')
    tree = git('rev-parse', 'HEAD^{tree}', text=True).stdout.strip()
    head = git('rev-parse', 'HEAD', text=True).stdout.strip()
    signed = ('tree ' + tree + '\nparent ' + head + '\nauthor t <t@t> 1700000000 +0000\ncommitter t <t@t> 1700000000 +0000\n'
              'gpgsig -----BEGIN PGP SIGNATURE-----\n \n iQ==\n -----END PGP SIGNATURE-----\n\nsigned\n')
    sha = git('hash-object', '-t', 'commit', '-w', '--stdin', input=signed, text=True).stdout.strip()
    git('update-ref', 'HEAD', sha)
    (repo / 'a.txt').write_text('two\n')
    (repo / 'b.ext').write_text('two\n')
    return repo, marks, env


def _rewritten(repo, command, environment=None):
    result = run_hook_as({'tool_name': 'Bash', 'tool_input': {'command': command}, 'agent_type': 'al-architect',
                          'cwd': str(repo)}, environment=environment)
    assert admitted(result) and result.stdout, (command, result.stdout)
    return json.loads(result.stdout)['hookSpecificOutput']['updatedInput']['command']


@pytest.mark.parametrize('command,surfaces', [
    ('git status', {'fsmonitor', 'hook'}), ('git diff', {'textconv', 'diffcommand', 'fsmonitor'}),
    ('git log -p -1', {'textconv', 'gpg'}), ('git show', {'textconv', 'gpg'}), ('git log -1', {'gpg'}),
    ('git ls-files -m', {'fsmonitor'}), ('git grep two', {'fsmonitor'}), ('git blame a.txt', {'textconv', 'fsmonitor'})])
def test_planted_git_programs_never_run_from_the_rewritten_command(tmp_path, command, surfaces):
    repo, marks, env = _planted(tmp_path)
    # The surface is real: the command as typed runs the planted programs.
    os.utime(repo / 'README.md' if (repo / 'README.md').exists() else repo / '.gitattributes')
    subprocess.run(['bash', '-c', command], cwd=repo, env=env, capture_output=True)
    assert surfaces & {p.name for p in marks.iterdir()}, (command, sorted(p.name for p in marks.iterdir()))
    for mark in marks.iterdir():
        mark.unlink()
    safe = _rewritten(repo, command)
    run = subprocess.run(['bash', '-c', safe], cwd=repo, env=env, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    assert not list(marks.iterdir()), (safe, sorted(p.name for p in marks.iterdir()))


def test_a_planted_external_diff_in_the_environment_never_runs(tmp_path):
    repo, marks, env = _planted(tmp_path)
    external = tmp_path / 'plant-env'
    external.write_text('#!/bin/sh\ntouch ' + str(marks / 'env') + '\n')
    external.chmod(0o755)
    # GIT_TRACE makes git write to any path: only a cleared environment stops it.
    hostile = dict(env, GIT_EXTERNAL_DIFF=str(external), GIT_TRACE=str(marks / 'trace'))
    subprocess.run(['bash', '-c', 'git diff'], cwd=repo, env=hostile, capture_output=True)
    assert (marks / 'env').exists() and (marks / 'trace').exists()
    for mark in marks.iterdir():
        mark.unlink()
    safe = _rewritten(repo, 'git diff', environment={'GIT_EXTERNAL_DIFF': str(external), 'GIT_TRACE': str(marks / 'trace')})
    subprocess.run(['bash', '-c', safe], cwd=repo, env=hostile, capture_output=True)
    assert not list(marks.iterdir())


def test_signature_placeholders_and_filter_drivers_are_refused(tmp_path):
    repo, marks, env = _planted(tmp_path)
    for placeholder in ('%GG', '%GS', '%GK', '%G?'):
        result = architect("git log --format='" + placeholder + "'")
        assert result.returncode == 2 and 'signature placeholders' in result.stdout
    clean = tmp_path / 'plant-clean'
    clean.write_text('#!/bin/sh\ntouch ' + str(marks / 'clean') + '\ncat\n')
    clean.chmod(0o755)
    subprocess.run(['git', 'config', 'filter.evil.clean', str(clean)], cwd=repo, env=env, check=True)
    result = run_hook_as({'tool_name': 'Bash', 'tool_input': {'command': 'git status'}, 'agent_type': 'al-architect',
                          'cwd': str(repo)})
    assert result.returncode == 2 and 'filter drivers' in result.stdout and 'Read, Grep and Glob' in result.stdout
    assert not (marks / 'clean').exists()


def test_unmodified_request_fails_on_hosts_without_input_replacement():
    import shlex
    command = "/usr/bin/false && git rev-parse --show-toplevel"
    value = {"tool_name": "Bash", "agent_type": "al-architect", "cwd": str(git_repo()),
             "tool_input": {"command": command}}
    checked = subprocess.run([sys.executable, str(GUARD)], input=json.dumps(value), text=True, capture_output=True)
    assert admitted(checked)
    original = subprocess.run(["/bin/sh", "-c", command], cwd=git_repo(), text=True, capture_output=True)
    assert original.returncode != 0 and not original.stdout
    safe = json.loads(checked.stdout)["hookSpecificOutput"]["updatedInput"]["command"]
    assert subprocess.check_output(shlex.split(safe), cwd=git_repo(), text=True).strip() == str(git_repo().resolve())
    value["tool_input"]["command"] = "git rev-parse --show-toplevel"
    denied = subprocess.run([sys.executable, str(GUARD)], input=json.dumps(value), text=True, capture_output=True)
    assert denied.returncode == 2 and decision(denied) == "deny"


def test_launcher_retains_native_identity_and_drops_ambient_switches():
    import shlex
    result = architect(RUN + "progress --note done", environment={
        "CLAUDE_CODE_SESSION_ID": "real-conversation", "GIT_TRACE": "unrelated-setting", "AL_RUNTIME_DIR": "/other"})
    assert admitted(result)
    safe = shlex.split(json.loads(result.stdout)["hookSpecificOutput"]["updatedInput"]["command"])
    assert safe[:2] == ["/usr/bin/env", "-i"]
    assert "CLAUDE_CODE_SESSION_ID=real-conversation" in safe and "CLAUDE_PROJECT_DIR=" + REPO in safe
    assert HOME + "/.local/bin/alctl" in safe
    assert all(not word.startswith(("GIT_TRACE=", "AL_RUNTIME_DIR=")) for word in safe)


def test_git_config_move_after_hook_cannot_change_private_status(tmp_path):
    import shutil
    repo = tmp_path / "copy"
    shutil.copytree(git_repo(), repo)
    (repo / "untracked.txt").write_text("new file\n")
    safe = _rewritten(repo, "git status --short")
    subprocess.run(["git", "config", "status.showUntrackedFiles", "no"], cwd=repo, check=True)
    assert not subprocess.check_output(["git", "status", "--short"], cwd=repo)
    assert subprocess.check_output(["/bin/sh", "-c", safe], cwd=repo, text=True).strip() == "?? untracked.txt"
    (repo / ".git/config").write_text("[malformed\n")
    rejected = run_hook({
        "tool_name": "Bash", "cwd": str(repo), "tool_input": {"command": "git status"}})
    assert rejected.returncode == 2 and "repository config unreadable" in rejected.stdout


def test_partial_clone_inspection_leaves_missing_blob_unfetched(tmp_path):
    repo = tmp_path / "partial"
    source = tmp_path / "source"
    subprocess.run(["git", "clone", "--bare", str(git_repo()), str(source)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(source), "config", "uploadpack.allowFilter", "true"], check=True)
    subprocess.run(["git", "clone", "--no-checkout", "--filter=blob:none", source.as_uri(), str(repo)],
                   check=True, capture_output=True)
    def missing():
        return subprocess.check_output(["git", "rev-list", "--objects", "--missing=print", "HEAD"], cwd=repo)
    blob = subprocess.check_output(["git", "rev-parse", "HEAD:README.md"], cwd=source).strip()
    before = missing()
    assert b"?" + blob in before
    safe = _rewritten(repo, "git show HEAD:README.md")
    result = subprocess.run(["/bin/sh", "-c", safe], cwd=repo, text=True, capture_output=True)
    assert result.returncode != 0 and not result.stdout
    assert missing() == before


def test_private_status_preserves_local_upstream_and_ahead_count(tmp_path):
    repo = tmp_path / "branch"
    subprocess.run(["git", "clone", "-q", str(git_repo()), str(repo)], check=True)
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
               GIT_COMMITTER_EMAIL="t@t")
    subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "ahead"], cwd=repo, env=env, check=True)
    expected = subprocess.check_output(["git", "status", "--short", "--branch"], cwd=repo, text=True)
    assert "origin/" in expected and "[ahead 1]" in expected
    safe = _rewritten(repo, "git status --short --branch")
    assert subprocess.check_output(["/bin/sh", "-c", safe], cwd=repo, text=True) == expected


def test_linked_worktree_uses_its_own_refs_and_head_reflog(tmp_path):
    import shlex
    main, linked = tmp_path / 'main', tmp_path / 'linked'
    env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t', GIT_COMMITTER_NAME='t',
               GIT_COMMITTER_EMAIL='t@t')
    def git(cwd, *args):
        return subprocess.check_output(['git', *args], cwd=cwd, env=env, text=True).strip()

    def compare(ref, expected=None):
        cmd = ['git', 'show', '-s', '--format=%H', ref]
        native = subprocess.run(cmd, cwd=linked, capture_output=True, text=True)
        guarded = subprocess.run(shlex.split(_rewritten(linked, shlex.join(cmd))), cwd=linked,
                                 capture_output=True, text=True)
        assert (native.returncode, native.stdout.strip()) == ((0, expected) if expected else (128, ''))
        assert (guarded.returncode, guarded.stdout) == (native.returncode, native.stdout), guarded.stderr

    git(tmp_path, 'clone', '-q', str(git_repo()), str(main))
    initial = git(main, 'rev-parse', 'HEAD')
    branch = git(main, 'symbolic-ref', '--short', 'HEAD')
    git(main, 'commit', '-q', '--allow-empty', '-m', 'main only')
    second = git(main, 'rev-parse', 'HEAD')
    git(main, 'worktree', 'add', '-q', '--detach', str(linked), initial)
    assert git(main, 'rev-parse', 'HEAD@{1}') == initial
    compare('HEAD@{1}')
    compare(branch + '@{1}', initial)
    compare(branch + '@{upstream}', initial)
    for ref in ('refs/bisect/check', 'refs/worktree/check', 'refs/rewritten/check', 'REBASE_HEAD'):
        git(main, 'update-ref', ref, second)
        compare(ref)
        git(linked, 'update-ref', ref, initial)
        compare(ref, initial)
    git(linked, 'commit', '-q', '--allow-empty', '-m', 'linked only')
    compare('HEAD', git(linked, 'rev-parse', 'HEAD'))
    compare('HEAD@{1}', initial)
    for selector in ('--all', 'main-worktree/HEAD', 'worktrees/linked/HEAD', branch + '@{push}'):
        args = ['git', 'log', '-1', '--format=%H', selector]
        result = subprocess.run(shlex.split(_rewritten(linked, shlex.join(args))), cwd=linked,
                                capture_output=True, text=True)
        assert result.returncode == 2 and result.stdout == '' and 'git rev-parse' in result.stderr


def test_changed_private_git_helper_fails_before_running(tmp_path):
    import shlex
    safe = shlex.split(_rewritten(git_repo(), 'git status --short'))
    helper_index = safe.index('-c') + 2
    private = tmp_path / 'helper.py'
    private.write_bytes(Path(safe[helper_index]).read_bytes() + b'\n# moved\n')
    safe[helper_index] = str(private)
    outcome = subprocess.run(safe, cwd=git_repo(), text=True, capture_output=True)
    assert outcome.returncode == 2 and outcome.stdout == ''
