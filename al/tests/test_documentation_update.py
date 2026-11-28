"""Bounded documentation updates retain activity and immutable runtime bytes.

One genuine enrollment per policy is built once per module and restored per test.
Refusals that stop before any publication step share one restored enrollment and
run through the public operation one by one; each is undone before the next and
the batch ends with an accepted control. The barrier decisions are checked
directly on the live guard at the exact state of a real update, and one public
failure per barrier keeps its wiring honest.
"""
import contextlib
import json
import shutil

import pytest

from al.installer import operations as O
from al.installer.documentation_update import DocumentationGuard
from al.installer.guards import ActiveRuns, scan_activity
from al.installer.manifest import build_manifest
from al.installer.registry import digest, load_record, read_json, write_json
from al.installer.source import resolve_release
from al.installer.targets import package_path, resolve_target
from al.tests import update_templates
from al.tests.conftest import installer_workspace
from al.tests.test_manifest import git_test
from al.tests.test_policy import session

DOC = 'claude/skills/al/SKILL.md'


def tagged(workspace, changes=None, version='1.0.1'):
    source = workspace['source']
    path = source / 'al' / DOC
    path.write_text(path.read_text() + '\nReviewed documentation correction.\n')
    if changes:
        changes(source / 'al')
    git_test(source, 'add', '.')
    git_test(source, 'commit', '-qm', 'documentation correction')
    git_test(source, 'tag', 'v' + version)
    return build_manifest(resolve_release(str(source), version=version))


def tagged_from_base(workspace, version, changes=None):
    """Another documentation release cut from v1.0.0, as a fresh workspace would cut it."""
    git_test(workspace['source'], 'reset', '-q', '--hard', 'v1.0.0')
    return tagged(workspace, changes, version)


def review(workspace, old, new):
    proof = workspace['root'] / 'reviewed-instructions.txt'
    proof.write_text('Inspected exact instruction correction; operator authorized global update.')
    provenance = {'path': str(proof), 'sha256': digest(proof.read_bytes())}
    return {'documentation_update': {
        'schema_version': 1, 'reviewed': True, 'reason': 'Exact correction restores existing contract',
        'old_release_digest': old['digest'], 'new_release_digest': new['digest'],
        'resources': {name: {'before': old['files'][name]['sha256'], 'after': item['sha256']}
                      for name, item in new['files'].items()
                      if name in old['files'] and old['files'][name] != item},
        'instruction_review': provenance, 'user_authorization': provenance}}


def _enroll(root, monkeypatch, policy):
    w = installer_workspace.__wrapped__(root, monkeypatch)
    target = resolve_target(home=w['home'])
    O.run_operation({'kind': 'install', 'target': target, 'source': str(w['source']),
                     'version': '1.0.0', 'policy': policy, 'invoking': str(w['root'])}, w['state'])
    runtime = w['root'] / 'runtime'
    runtime.mkdir()
    session(runtime / 'retained.json', status='RUNNING', phase='PLANNING')
    session(runtime / 'stopped.json', status='STOPPED_WITH_BLOCKERS', phase='REVIEW')
    # A protected pin directory is never modified by an installer update.
    pin = w['state'] / 'al-run-pins' / 'fixture-pin'
    pin.parent.mkdir(exist_ok=True)
    pin.write_bytes(b'immutable existing pin')
    row = load_record(w['state'], target['target_id'])
    return w, target, row, runtime, pin, tagged(w)


@pytest.fixture(scope='module')
def _prefix_cache():
    return {}


def _restored(policy, tmp_path_factory, monkeypatch, cache):
    monkeypatch.delenv('AL_RUNTIME_DIR', raising=False)
    monkeypatch.delenv('AL_DISTRIBUTION_STATE', raising=False)
    if policy not in cache:
        container = tmp_path_factory.mktemp('documentation-update-' + policy)
        cache[policy] = update_templates.build(container, lambda root: _enroll(root, monkeypatch, policy))
    return update_templates.restore(cache[policy])


@pytest.fixture
def pinned(tmp_path_factory, monkeypatch, _prefix_cache):
    return _restored('pinned', tmp_path_factory, monkeypatch, _prefix_cache)


@pytest.fixture
def follow(tmp_path_factory, monkeypatch, _prefix_cache):
    return _restored('follow', tmp_path_factory, monkeypatch, _prefix_cache)


def request(enrolled, new):
    w, target, row, runtime, pin = enrolled[:5]
    return {'kind': 'update', 'target': target, 'version': new['version'],
            'documentation_only': True, 'reviews': review(w, row['current']['release'], new),
            'runtime_roots': [str(runtime)], 'invoking': str(w['root'])}


def protected(runtime, pin):
    return {p: p.read_bytes() for p in (runtime / 'retained.json', runtime / 'stopped.json', pin)}


@contextlib.contextmanager
def case(label):
    try:
        yield
    except BaseException as exc:
        raise AssertionError(f'case {label!r}: {exc}') from exc


def refused(enrolled, req, error, match):
    w, target, row = enrolled[:3]
    with pytest.raises(error, match=match):
        O.run_operation(req, w['state'])
    assert load_record(w['state'], target['target_id']) == row


def accepted_until_execution(enrolled, req, monkeypatch):
    """Control: every check before execution accepts the request and builds the guard."""
    w, target, row = enrolled[:3]
    seen = []

    class Stop(Exception):
        pass

    def stop(*args, **kwargs):
        seen.append(kwargs['documentation_guard'])
        raise Stop
    with monkeypatch.context() as patch:
        patch.setattr(O, '_execute', stop)
        with pytest.raises(Stop):
            O.run_operation(req, w['state'])
    assert type(seen[0]) is DocumentationGuard
    assert seen[0].receipt['resources'] == req['reviews']['documentation_update']['resources']
    assert load_record(w['state'], target['target_id']) == row


def published(enrolled, req, result):
    """The truthful published state every successful documentation update must leave."""
    w, target, old, runtime, pin, new = enrolled
    assert result['version'] == '1.0.1'
    assert result['activity']['blockers'][0]['category'] == 'terminal-workflow'
    row = load_record(w['state'], target['target_id'])
    assert row['policy'] == old['policy']
    assert row['previous'] == old['current']
    O.check_current(row, w['state'])
    assert O.check_snapshot(old['current'], w['state']) == old['current']['release']
    # Ordinary default numeric release selection now chooses the installed release.
    assert resolve_release(str(w['source']))['version'] == row['current']['release']['version']
    receipt = read_json(row['current']['journal'])['documentation_compatibility']
    assert receipt['new_release']['digest'] == new['digest']
    assert receipt['resources'] == req['reviews']['documentation_update']['resources']
    assert scan_activity([runtime])['blockers']


def failed_pending(enrolled, req, before):
    w, target, row, runtime, pin = enrolled[:5]
    pending = load_record(w['state'], target['target_id'])
    assert pending['pending'] and pending['current'] == row['current']
    assert read_json(w['state'] / 'installer/operations' / pending['pending'] / 'journal.json')['status'] == 'FAILED'
    assert protected(runtime, pin) == before
    with pytest.raises(ValueError, match='unresolved'):
        O.run_operation(req, w['state'])


def test_pinned_update_retains_activity_after_barrier_decisions(pinned, monkeypatch):
    """Real in-process journey; each barrier decision is checked on its live guard."""
    w, target, old, runtime, pin, new = pinned
    req = request(pinned, new)
    before = protected(runtime, pin)
    with pytest.raises(ActiveRuns):
        O.run_operation(dict(req, documentation_only=False), w['state'])
    original_execute, original_smoke = O._execute, O.smoke_installation
    guards, checked = [], []

    def execute(*args, **kwargs):
        guard, config = kwargs['documentation_guard'], args[3]['configs']['codex']
        guards.append(guard)
        guard.revalidate()
        raw, config['raw'] = config['raw'], b'changed prepared configuration'
        try:
            with pytest.raises(ValueError, match='prepared plan changed'):
                guard.revalidate()
        finally:
            config['raw'] = raw
        guard.revalidate()
        checked.append('prepared')
        return original_execute(*args, **kwargs)

    def smoke(*args, **kwargs):
        checks = original_smoke(*args, **kwargs)
        guard, proof = guards[0], w['root'] / 'reviewed-instructions.txt'
        guard.revalidate(installed=True)
        raw = proof.read_bytes()
        proof.write_text('post-apply mutation')
        try:
            with pytest.raises(ValueError, match='review provenance changed'):
                guard.revalidate(installed=True)
        finally:
            proof.write_bytes(raw)
        index = pin.parent / 'runs'
        index.mkdir()
        (index / 'bad.json').write_text('{invalid')
        try:
            with pytest.raises(ValueError, match='runtime pin storage'):
                guard.revalidate(installed=True)
        finally:
            shutil.rmtree(index)
        guard.revalidate(installed=True)
        checked.append('installed')
        return checks
    monkeypatch.setattr(O, '_execute', execute)
    monkeypatch.setattr(O, 'smoke_installation', smoke)
    result = O.run_operation(req, w['state'])
    assert checked == ['prepared', 'installed']
    assert protected(runtime, pin) == before
    published(pinned, req, result)


def test_public_cli_requires_global_and_keeps_follow_policy(follow):
    from al.tests.conftest import run_alctl
    w, target, old, runtime, pin, new = follow
    assert old['policy'] == 'follow'
    req = request(follow, new)
    before = protected(runtime, pin)
    path = w['root'] / 'reviews.json'
    write_json(path, req['reviews'])
    args = ['update', '--documentation-only', '--home', w['home'], '--state-root', w['state'],
            '--version', '1.0.1', '--reviews', path, '--runtime-root', runtime]
    refused_cli = run_alctl(*args, cwd=w['root'])
    assert refused_cli.returncode == 1 and 'requires --global' in refused_cli.data['error']
    assert load_record(w['state'], target['target_id']) == old
    result = run_alctl(*args, '--global', cwd=w['root'])
    assert result.returncode == 0, result.stdout
    assert protected(runtime, pin) == before
    published(follow, req, result.data)


def test_change_after_preparation_fails_before_apply_and_blocks_retry(pinned, monkeypatch):
    w, target, row, runtime, pin, new = pinned
    req = request(pinned, new)
    before = protected(runtime, pin)
    original = O._execute

    def mutate(*args, **kwargs):
        package_path(target, 'claude').joinpath('SKILL.md').write_text('changed after plan')
        return original(*args, **kwargs)
    monkeypatch.setattr(O, '_execute', mutate)
    with pytest.raises(ValueError, match='changed after preparation'):
        O.run_operation(req, w['state'])
    failed_pending(pinned, req, before)


def test_changed_prepared_plan_fails_before_apply_and_blocks_retry(pinned, monkeypatch):
    """The public update revalidates the prepared plan before apply (not only the live guard)."""
    w, target, row, runtime, pin, new = pinned
    req = request(pinned, new)
    before = protected(runtime, pin)
    original = O._execute

    def mutate(*args, **kwargs):
        args[3]['configs']['codex']['raw'] = b'changed prepared configuration'
        return original(*args, **kwargs)
    monkeypatch.setattr(O, '_execute', mutate)
    with pytest.raises(ValueError, match='documentation-only prepared plan changed'):
        O.run_operation(req, w['state'])
    failed_pending(pinned, req, before)


def test_installed_postimage_change_fails_publication_and_blocks_retry(pinned, monkeypatch):
    w, target, row, runtime, pin, new = pinned
    req = request(pinned, new)
    before = protected(runtime, pin)
    original = O.smoke_installation

    def mutate(*args, **kwargs):
        checks = original(*args, **kwargs)
        package_path(target, 'claude').joinpath('SKILL.md').write_text('post-apply mutation')
        return checks
    monkeypatch.setattr(O, 'smoke_installation', mutate)
    with pytest.raises(ValueError, match='installed postimage changed: ' + DOC):
        O.run_operation(req, w['state'])
    failed_pending(pinned, req, before)


def _append(name, data=b'\n'):
    return lambda root: (root / name).write_bytes((root / name).read_bytes() + data)


NON_DOCUMENTATION = [
    ('script', _append('codex/skills/al/scripts/al_state.py'),
     'unreviewable documentation-only resource: codex/skills/al/scripts/al_state.py'),
    ('schema', _append('codex/skills/al/reference/schemas/task-package.json'),
     'unreviewable documentation-only resource: codex/skills/al/reference/schemas/task-package.json'),
    ('claude role', _append('claude/agents/al-engineer.md'),
     'unreviewable documentation-only resource: claude/agents/al-engineer.md'),
    ('codex role', _append('codex/agents/al-engineer.toml'),
     'unreviewable documentation-only resource: codex/agents/al-engineer.toml'),
    ('addition', lambda root: (root / 'codex/skills/al/reference/unknown.md').write_text('addition'),
     'resource membership changed'),
    ('removal', lambda root: (root / 'codex/skills/al/reference/performance.md').unlink(),
     'resource membership changed'),
    ('mode', lambda root: (root / DOC).chmod(0o755),
     'kind/platform/mode changed: ' + DOC),
    ('unrelated reference', lambda root: (root / 'codex/skills/al/reference/performance.md').write_text('unrelated'),
     'unreviewable documentation-only resource: codex/skills/al/reference/performance.md'),
    ('parity', lambda root: (root / 'codex/skills/al/reference/parity-manifest.json').write_text('{}'),
     'parity schema is unsupported'),
]


def test_non_documentation_delta_refused(pinned, monkeypatch):
    w = pinned[0]
    for number, (label, mutation, match) in enumerate(NON_DOCUMENTATION, start=2):
        with case(label):
            new = tagged_from_base(w, f'1.0.{number}', mutation)
            refused(pinned, request(pinned, new), ValueError, match)
    accepted_until_execution(pinned, request(pinned, pinned[5]), monkeypatch)


def test_scope_activity_and_existing_refusals_remain(pinned, monkeypatch):
    w, target, row, runtime, pin, new = pinned
    req = request(pinned, new)
    explicit = 'documentation-only requires an enrolled global update and explicit numeric version'
    configuration = 'documentation-only cannot change policy/configuration or use adoption/--all'
    for overrides, match in [
        ({'kind': 'install'}, explicit), ({'kind': 'rollback'}, explicit),
        ({'version': None}, explicit), ({'version': 'latest'}, explicit),
        ({'policy': 'follow'}, configuration), ({'adoption': {'reviewed': True}}, configuration),
        ({'status_line': True}, configuration), ({'all': True}, configuration),
    ]:
        with case(overrides):
            refused(pinned, dict(req, **overrides), ValueError, match)

    retained = runtime / 'retained.json'
    skill = package_path(target, 'claude') / 'SKILL.md'
    cached = w['state'] / 'installer/cache' / row['current']['release']['digest'] / 'payload' / DOC
    proof = w['root'] / 'reviewed-instructions.txt'
    other = w['root'] / 'other-source'
    tag = git_test(w['source'], 'rev-parse', 'refs/tags/v1.0.0')
    record = O.record_path(w['state'], target['target_id'])

    def malformed():
        state = json.loads(retained.read_bytes())
        state['status'] = 'INVENTED'
        retained.write_text(json.dumps(state))

    def index():
        (pin.parent / 'runs').mkdir()
        (pin.parent / 'runs/bad.json').write_text('{invalid')

    def other_source():
        other.mkdir()
        git_test(other, 'init', '-q')

    def unmanaged():
        collision = tagged_from_base(w, '1.0.2', lambda root: (root / 'codex/skills/al/reference/unmanaged.md').write_text('unmanaged'))
        (package_path(target, 'codex') / 'reference/unmanaged.md').write_text('unmanaged')
        return {'version': '1.0.2', 'reviews': review(w, row['current']['release'], collision)}

    def keep(path):
        raw = path.read_bytes()
        return lambda: path.write_bytes(raw)

    cases = [
        ('not documentation-only', None, None, {'documentation_only': False}, ActiveRuns, 'active/unknown AL runtime state'),
        ('malformed activity', malformed, keep(retained), {}, ActiveRuns, 'malformed/unresolved runtime activity: .*retained.json'),
        ('writer', lambda: session(runtime / 'writer.json', writers={'w': {'id': 'w', 'state': 'RUNNING'}}),
         lambda: (runtime / 'writer.json').unlink(), {}, ActiveRuns, 'malformed/unresolved runtime activity: .*writer.json'),
        ('index', index, lambda: shutil.rmtree(pin.parent / 'runs'), {}, ValueError, 'runtime pin storage'),
        ('journal', lambda: write_json(record, dict(row, pending='incomplete')), keep(record), {},
         ValueError, 'unresolved installer operation: incomplete'),
        ('drift', lambda: skill.write_text('drift'), keep(skill), {}, ValueError, 'managed resource drift'),
        ('cache', lambda: cached.write_text('corrupt'), keep(cached), {}, ValueError, 'cached release resource corrupt'),
        ('source', other_source, lambda: shutil.rmtree(other), {'source': str(other)},
         ValueError, 'source identity/subdirectory cannot change'),
        ('subdir', None, None, {'source_subdir': 'other'}, ValueError, 'source identity/subdirectory cannot change'),
        ('tag', lambda: git_test(w['source'], 'tag', '-f', 'v1.0.0'),
         lambda: git_test(w['source'], 'update-ref', 'refs/tags/v1.0.0', tag), {},
         ValueError, 'previously observed tag moved or disappeared: v1.0.0'),
        ('review', lambda: proof.write_text('changed provenance'), keep(proof), {},
         ValueError, 'review provenance changed'),
        ('collision', unmanaged, lambda: (package_path(target, 'codex') / 'reference/unmanaged.md').unlink(), None,
         ValueError, 'unmanaged resource collision'),
    ]
    # keep() captured each pristine byte image above, before any setup ran.
    for label, setup, undo, overrides, error, match in cases:
        with case(label):
            result = setup() if setup else None
            try:
                with pytest.raises(error, match=match):
                    O.run_operation(dict(req, **(overrides if overrides is not None else result)), w['state'])
                assert load_record(w['state'], target['target_id'])['current'] == row['current']
            finally:
                if undo:
                    undo()
            assert load_record(w['state'], target['target_id']) == row
    accepted_until_execution(pinned, req, monkeypatch)


def test_parity_proof_has_only_the_inspected_rationale_field():
    import copy
    from al.installer.documentation_update import _parity
    old = {'schema_version': 1, 'shared_files': ['runtime.py'],
           'platform_adapters': {'reference_rationales': {'handoffs.md': 'old'}}}
    new = copy.deepcopy(old)
    new['platform_adapters']['reference_rationales']['handoffs.md'] = 'reviewed correction'
    changed = {'codex/skills/al/reference/handoffs.md': {}}
    _parity(old, new, changed)
    with pytest.raises(ValueError):
        _parity(old, new, {})
    for key, value in [('schema_version', 2), ('shared_files', ['different.py']), ('new_hash_fields', {})]:
        altered = dict(new, **{key: value})
        with pytest.raises(ValueError):
            _parity(old, altered, changed)


def test_batch_api_cannot_select_documentation_exception(tmp_path):
    with pytest.raises(ValueError, match='batch updates are forbidden'):
        O.update_registered(None, tmp_path, documentation_only=True)
