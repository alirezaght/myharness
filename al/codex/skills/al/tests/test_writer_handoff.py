"""Generated writer prompts at the public CLI boundary."""
import json
import shlex
import shutil
import sys
from pathlib import Path

import pytest
import al_artifacts as A
from hook_regression_helpers import invoke
from test_al_usability import pending, state


@pytest.fixture
def repo(tmp_path, repo, request):
    if "run_state" in request.fixturenames:
        return repo
    root = tmp_path / 'repository with spaces'
    shutil.copytree(repo, root, symlinks=True)
    return root


def ready(cli, tmp_path, repo):
    pending(cli, tmp_path, repo)
    invoke(cli, 'writer', 'start', '--id', 'worker', '--role', 'al-builder', '--files',
           'svc/app.py', '--degraded', '--reason', 'Track proof repair')
    for area in ('unit', 'other'):
        invoke(cli, 'evidence', 'plan', '--area', area, '--tier', 'focused', '--scope',
               'svc/app.py', '--kind', 'check', '--', sys.executable, '-c', 'raise Exception("must not run")')
    body = tmp_path / 'body with spaces.md'
    body.write_bytes(b'ORIGINAL SPEC: retain exactly.\r\nBuilder owns svc/app.py.\n')
    return body


def test_public_handoff_injects_evidence_without_manual_block(cli, tmp_path, repo):
    body = ready(cli, tmp_path, repo)
    before = state(cli)
    _, prompt, _ = invoke(cli, 'writer', 'handoff', '--id', 'worker', '--body-file', str(body))
    assert prompt.startswith(body.read_bytes().decode())
    assert 'admitted Architect planning report' not in prompt  # degraded pending writer
    assert 'EVIDENCE' in prompt and '<planned-area>' not in prompt
    commands = [shlex.split(line) for line in prompt.splitlines() if ' run --repository ' in line]
    assert [c[-1] for c in commands] == ['other', 'unit']
    for c in commands:
        assert c[c.index('--repository')+1] == str(repo)
        assert c[c.index('--session')+1] == before['session_id']
        assert c[c.index('--writer')+1] == 'worker'
        assert c[c.index('--platform')+1] in {'codex', 'claude'}
    after = state(cli)
    receipt = after['writers']['worker']['handoffs'][-1]
    assert A.read(receipt['artifact']).decode() == prompt
    assert receipt['areas'] == ['other', 'unit'] and len(receipt['plan_digest']) == 64
    context = receipt['knowledge_context']
    assert context['role'] == 'al-builder' and context['affected_paths'] == ['svc/app.py']
    assert any(item['reference'] == before['task_package']['stored_path'] for item in context['items'])
    assert context['observation'] == 'prepared; host delivery and model use unobserved'
    assert context['snapshot_id'] in prompt
    assert after['evidence'] == before['evidence']
    assert after['writers']['worker']['state'] == 'ACTIVE'


@pytest.mark.parametrize('registered_evidence', [False, True])
def test_issued_standard_writer_gets_admitted_plan_and_typed_context(run_state, cli, tmp_path, registered_evidence):
    import al_step
    run_state("implemented")
    invoke(cli, 'writer', 'start', '--id', 'worker', '--role', 'al-engineer', '--files', 'svc/app.py')
    if registered_evidence:
        invoke(cli, 'evidence', 'plan', '--area', 'unit', '--tier', 'focused', '--scope', 'svc/app.py',
               '--', sys.executable, '-m', 'pytest')
    current = state(cli)
    current['step'] = {'route': 'full', 'seq': 0, 'dispatches': []}
    writer = {'id': 'worker', 'role': 'al-engineer', 'files': ['svc/app.py'],
              'task': 'Implement the assigned service change.'}
    body = al_step._writer_body(None, current, current['session_id'], writer)
    dispatch = al_step.new_dispatch(current, current['session_id'], role=writer['role'],
                                    stage='writer', writer=writer['id'], body=body)
    prompt = Path(dispatch['prompt']).read_text()
    report = current['proof_admission']['report']
    assert 'Read the admitted Architect planning report before implementing the assignment:' in prompt
    assert report['stored_path'] in prompt and 'SHA-256: ' + report['sha256'] in prompt
    assert A.digest(Path(report['stored_path']).read_bytes()) == report['sha256']
    context = json.loads(prompt.split('KNOWLEDGE — bounded advisory context; preparation only:\n', 1)[1].splitlines()[0])
    assert context['stage'] == 'implementation' and context['role'] == writer['role']
    assert context['affected_paths'] == writer['files']
    assert context['objective'] == (current['task'] if registered_evidence else writer['task'])
    assert {'reference': report['stored_path'], 'revision': report['sha256'],
            'purpose': 'admitted engineering decisions and implementation plan'} in context['items']
    assert A.read(dispatch['context_preparation']['prompt']).decode() == prompt
    if registered_evidence:
        receipt = state(cli)['writers']['worker']['handoffs'][-1]
        assert receipt['knowledge_context'] == context
        assert A.read(receipt['artifact']).decode() in prompt
    else:
        assert not state(cli)['writers']['worker'].get('handoffs')


def test_control_inventories_bind_complete_combined_host_sources():
    from scripts.control_source_inventory import capture, report_for
    root = Path(__file__).resolve().parents[5]
    actual, expected, _ = capture(root)
    assert report_for(actual, expected) == {'ok': True, 'source_count': sum(map(len, actual.values())),
                                           'issues': [], 'additional_issues': 0}


def test_selection_repeat_generation_and_harness_route(cli, tmp_path, repo, state_file):
    body = ready(cli, tmp_path, repo)
    # Attach a valid local protocol fixture without starting services or checks.
    from al_events import initialise
    current = state(cli)
    initialise(current, {'execution_id': 'execution-test', 'task_id': 'task-test',
                         'approval': {'approval_id': 1, 'spec_version': 1,
                                      'content_hash': 'sha256:' + 'a' * 64,
                                      'revision': 'fixture', 'review_state_hash': 'sha256:' + 'b' * 64}}, body)
    from al_agent_exchange import refresh_analysis
    # This fixture attaches its authenticated protocol after standalone initialization.
    refresh_analysis(current)
    state_file().write_text(json.dumps(current))
    _, prompt, _ = invoke(cli, 'writer', 'handoff', '--id', 'worker', '--body-file', str(body),
                          '--area', 'unit', '--area', 'unit')
    assert 'al_command ["evidence", "run", "--area", "unit"]' in prompt
    assert 'controller binds' in prompt
    receipt = state(cli)['writers']['worker']['handoffs'][-1]
    assert receipt['areas'] == ['unit']
    invoke(cli, 'writer', 'handoff', '--id', 'worker', '--body-file', str(body), '--area', 'unit')
    receipts = state(cli)['writers']['worker']['handoffs']
    assert receipts[-1]['artifact']['sha256'] == receipts[-2]['artifact']['sha256']


@pytest.mark.parametrize('case', ['unknown', 'finished', 'unresolved', 'role', 'paused', 'completed',
                                'phase', 'empty-plan', 'unknown-area', 'missing-body', 'empty-body',
                                'invalid-utf8', 'managed-begin', 'managed-end'])
def test_invalid_handoff_publishes_neither_prompt_nor_receipt(cli, tmp_path, repo, state_file, case):
    body = ready(cli, tmp_path, repo)
    current = state(cli)
    extra = []
    if case == 'unknown': extra = ['--id', 'absent']
    if case in {'finished', 'unresolved'}: current['writers']['worker']['state'] = case.upper()
    if case == 'role': current['writers']['worker']['role'] = 'al-architect'
    if case in {'paused', 'completed'}: current['status'] = case.upper()
    if case == 'phase': current['writers']['worker']['phase'] = 'IMPLEMENTATION'
    if case == 'empty-plan': current['evidence']['plan'] = {}
    if case == 'unknown-area': extra = ['--area', 'absent']
    if case == 'missing-body': body.unlink()
    if case == 'empty-body': body.write_text(' \n')
    if case == 'invalid-utf8': body.write_bytes(b'\xff')
    if case.startswith('managed-'):
        body.write_text('<!-- AL MANAGED WRITER EVIDENCE ' + ('BEGIN' if case.endswith('begin') else 'END') + ' -->')
    state_file().write_text(json.dumps(current))
    before = state_file().read_bytes()
    code, out, err = invoke(cli, 'writer', 'handoff', '--id', 'worker', '--body-file', str(body), *extra, ok=False)
    assert code != 0 and 'alctl run ' not in out
    assert state_file().read_bytes() == before


def test_storage_failure_cannot_publish_success(cli, tmp_path, repo, monkeypatch):
    body = ready(cli, tmp_path, repo)
    import al_writer_handoff as H
    def fail(*args):
        raise OSError('storage unavailable')
    monkeypatch.setattr(H.al_store, 'save', fail)
    with pytest.raises(OSError, match='storage unavailable'):
        cli('writer', 'handoff', '--id', 'worker', '--body-file', str(body))


@pytest.mark.parametrize('platform', ['codex', 'claude'])
def test_permission_recovery_keeps_protected_command_and_host_scope(monkeypatch, tmp_path, platform):
    import al_writer_handoff as H
    import al_step

    monkeypatch.setattr(al_step, "_platform", lambda: platform)
    distribution = tmp_path / "plugin state"
    monkeypatch.setenv("AL_DISTRIBUTION_STATE", str(distribution / "registry"))
    st = {'identity': {'root': '/repository with spaces'}, 'run_id': 'ledger-id',
          'writers': {'worker': {'role': 'al-engineer', 'phase': 'IMPLEMENTATION', 'files': ['app.py']}},
          'evidence': {'plan': {'unit': {'tier': 'focused'}}}, 'integration': {}}
    block = H.evidence_block(st, 'launcher-session', 'worker', ['unit'])
    commands = [shlex.split(line) for line in block.splitlines() if ' run --repository ' in line]
    assert commands == [[str(distribution / 'bin/alctl'), 'run', '--repository', '/repository with spaces', '--platform',
                         platform, '--session', 'launcher-session', '--existing-run', '--',
                         'evidence', 'run', '--writer', 'worker', '--area', 'unit']]
    assert 'al_command ["evidence", "run", "--area", "unit"]' in block
    assert ('sandbox_permissions=require_escalated' in block) == (platform == 'codex')
    if platform == 'codex':
        assert 'Honor a rejected request' in block and 'owned-process settlement' in block
        assert 'user-level registry/run locks' in block
