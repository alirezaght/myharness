"""A Claude conversation drives pinned runs without a supervisor-chosen run id."""
import hashlib
import json
from pathlib import Path
import subprocess

from al.tests.runtime_run_helpers import invoke, launched, launched_state  # noqa: F401


def native_run(launched, platform, native, *arguments, existing=False):
    _, _, repo, launcher, env = launched
    environment = {k: v for k, v in env.items() if k not in {'CLAUDE_SESSION_ID', 'CLAUDE_CODE_SESSION_ID'}}
    if native:
        environment['CLAUDE_SESSION_ID'] = native
    flags = ['--existing-run'] if existing else []
    return invoke([launcher, 'run', '--repository', repo, '--platform', platform, *flags, '--', *arguments],
                  repo, environment)


def test_implicit_claude_start_mints_binds_and_resolves_the_conversation_run(launched):
    _, home, repo, _, _ = launched
    started = native_run(launched, 'claude', 'conversation-a', 'start', '--spec', 'Native conversation pinned run.')
    assert started.returncode == 0, started.stdout[-2000:] + started.stderr[-2000:]
    pointer = repo / '.claude/al-runtime/conversations' / (hashlib.sha256(b'conversation-a').hexdigest() + '.json')
    session = json.loads(pointer.read_bytes())['session_id']
    assert json.loads(pointer.read_bytes())['conversation_id'] == 'conversation-a'
    run = json.loads(next((home / 'installer/al-run-pins/runs').glob('*.json')).read_bytes())
    assert run['session_id'] == session and run['status'] == 'ACTIVE'
    state = json.loads((repo / '.claude/al-runtime' / (session + '.json')).read_bytes())
    assert state['native_conversation_id'] == 'conversation-a' and state['runtime_origin']['run_id'] == run['run_id']
    shown = native_run(launched, 'claude', 'conversation-a', 'show', '--line')
    assert shown.returncode == 0, shown.stderr[-2000:]
    other = native_run(launched, 'claude', 'conversation-b', 'show', '--line')
    assert other.returncode != 0 and 'no active AL run for this Claude conversation' in other.stdout + other.stderr

    result = native_run(launched, 'claude', 'conversation-a', 'inbox', 'put',
                        '--attempt', 'unissued-5a8b7ef9163c', '--role', 'al-architect', existing=True)
    assert result.returncode != 0 and 'issued attempt' in result.stdout + result.stderr
    other = native_run(launched, 'claude', 'conversation-b', 'inbox', 'put',
                       '--attempt', 'unissued-5a8b7ef9163c', '--role', 'al-architect', existing=True)
    assert other.returncode != 0 and 'no active AL run for this Claude conversation' in other.stdout + other.stderr


def test_implicit_run_id_is_refused_outside_a_claude_conversation(launched):
    for platform, native in (('codex', 'conversation-a'), ('claude', None)):
        result = native_run(launched, platform, native, 'start', '--spec', 'Explicit run id is required here.')
        assert result.returncode != 0 and 'requires --session outside a Claude conversation' in (result.stdout + result.stderr)


def issued_architect(launched):
    """Real native start and step dispatch, with no fabricated run state or attempt."""
    _, _, repo, launcher, env = launched
    env.pop('AL_DISTRIBUTION_STATE', None)
    env.update(HARNESS_ALCTL=str(launcher), CLAUDE_SESSION_ID='inbox-conversation')
    spec = 'Document the service entry point in artifact.md.'
    package = repo.parent / 'task.json'
    package.write_text(json.dumps({
        'original_request': spec, 'accepted_spec': spec,
        'acceptance': {'text': spec, 'source': 'owner'}, 'constraints': [],
        'ticket': {'present': False, 'reason': 'none'}, 'criteria': ['AC-01'], 'invariants': [],
    }))
    writers = repo.parent / 'writers.json'
    writers.write_text(json.dumps({'writers': [
        {'id': 'docs', 'role': 'al-builder', 'files': ['artifact.md'], 'task': spec}]}))
    for args in [
        ('start', '--package-file', str(package)),
        ('step', '--start', '--package-file', str(package), '--spec-status', 'SPEC_READY',
         '--route', 'full', '--classification', 'SMALL', '--reason', 'One documented entry point.',
         '--writer-plan', str(writers)),
    ]:
        result = invoke([launcher, 'run', '--repository', repo, '--platform', 'claude', '--', *args], repo, env)
        assert result.returncode == 0, result.stdout[-3000:] + result.stderr[-3000:]
    stop = json.loads(next(line[8:] for line in result.stdout.splitlines() if line.startswith('AL-STEP ')))
    assert stop['stop'] == 'DISPATCH', stop
    dispatch, = stop['dispatches']
    assert dispatch['role'] == 'al-architect' and dispatch['stage'] == 'planning', dispatch
    return dispatch


def test_exact_dispatched_architect_inbox_command_runs_through_managed_launcher(launched):
    dispatch = launched_state(launched, 'native-architect-inbox', issued_architect)
    _, home, repo, _, env = launched
    state_path = next((repo / '.claude/al-runtime').glob('al-*.json'))
    state_before = state_path.read_bytes()
    before = json.loads(state_before)
    binding = next((home / 'installer/al-run-pins/runs').glob('*.json'))
    protected = {path: path.read_bytes() for path in
                 (binding, Path(json.loads(binding.read_bytes())['initialization']['stored_path']))}
    raw = '{"report":"the exact agent bytes"}\n'
    command = dispatch['inbox'] + '\n' + raw + 'AL_RESULT\n'
    assert dispatch['inbox'] in Path(dispatch['prompt']).read_text()

    def execute(environment, issued=command):
        return subprocess.run(issued, shell=True, cwd=repo, env=environment,
                              capture_output=True, text=True, timeout=60)

    progress = next(line for line in Path(dispatch['prompt']).read_text().splitlines()
                    if ' -- progress --note ' in line)
    legacy = execute(env, progress.replace(' -- progress ', ' --existing-run -- progress '))
    assert legacy.returncode != 0 and 'requires explicit initialized session' in legacy.stdout + legacy.stderr
    assert state_path.read_bytes() == state_before
    foreign = execute(dict(env, CLAUDE_SESSION_ID='another-conversation'))
    assert foreign.returncode != 0 and 'no active AL run' in foreign.stdout + foreign.stderr
    assert state_path.read_bytes() == state_before
    milestone = execute(env, progress.replace('WHAT IS DONE', 'Reviewed the documented entry point'))
    assert milestone.returncode == 0, milestone.stdout + milestone.stderr
    assert 'Reviewed the documented entry point' in state_path.read_text()
    stored = execute(env)
    assert stored.returncode == 0, stored.stdout[-3000:] + stored.stderr[-3000:]
    after_bytes = state_path.read_bytes()
    after = json.loads(after_bytes)
    assert after['run_id'] == before['run_id'] and after['step'] == before['step']
    entry, = after['inbox'].values()
    assert entry['role'] == 'al-architect' and entry['stage'] == 'planning'
    assert Path(entry['artifact']['stored_path']).read_bytes() == raw.encode()
    duplicate = execute(env)
    assert duplicate.returncode != 0 and 'second put is refused' in duplicate.stdout + duplicate.stderr
    assert state_path.read_bytes() == after_bytes
    assert all(path.read_bytes() == content for path, content in protected.items())
