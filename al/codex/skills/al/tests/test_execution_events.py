import json

import pytest

import al_store
from execution_helpers import bound, report
from launcher_context import admit_planning


def test_capabilities_without_run_and_atomic_outbox(cli, tmp_path, repo, monkeypatch):
    code, out, _ = cli('integration', 'capabilities')
    assert code == 0 and json.loads(out)['protocol'] == 'al-execution-v1'
    controller, eid, sid = bound(cli, tmp_path, repo, monkeypatch)
    st = al_store.load(sid)
    assert [e['kind'] for e in st['integration']['outbox']] == ['run.started', 'phase.changed']
    assert not st['integration']['agents']  # planned phase roles are not actual invocations
    before = al_store.state_path(sid).read_bytes()
    original = al_store.os.replace
    def fail_replace(*args):
        raise OSError('fault before state replacement')
    monkeypatch.setattr(al_store.os, 'replace', fail_replace)
    st['spec_status'] = 'SPEC_READY'
    with pytest.raises(OSError):
        al_store.save(sid, st)
    assert al_store.state_path(sid).read_bytes() == before
    monkeypatch.setattr(al_store.os, 'replace', original)
    code, out, _ = cli('integration', 'events', '--after', '0', '--limit', '1')
    page = json.loads(out)
    assert code == 0 and page['has_more'] and len(page['events']) == 1
    controller.conn.close()


def test_reporting_cannot_manufacture_approval(cli, tmp_path, repo, monkeypatch):
    controller, _, sid = bound(cli, tmp_path, repo, monkeypatch)
    code, _, _ = report(cli, tmp_path, 'agent-update', {'id': 'fake', 'status': 'Completed', 'kind': 'implementation.result', 'approval': {}})
    assert code != 0
    assert al_store.load(sid)['status'] == 'RUNNING'
    controller.conn.close()


def test_target_harness_package_cannot_shadow_authority_bridge(cli,tmp_path,repo,monkeypatch):
    from execution_helpers import register_task
    controller,_,sid=bound(cli,tmp_path,repo,monkeypatch)
    assert cli('spec-gate', 'SPEC_READY')[0] == 0
    assert cli('classify', 'STANDARD', '--designer', 'no', '--implementers', 'al-engineer')[0] == 0
    assert register_task(cli,tmp_path,'A',['svc'])[0] == 0
    shadow=repo/'harness'; shadow.mkdir()
    (shadow/'__init__.py').write_text('')
    marker=tmp_path/'untrusted-authority-ran'
    (shadow/'execution_authority.py').write_text(f'from pathlib import Path\nPath({str(marker)!r}).write_text("untrusted target module ran")\nraise SystemExit("target module shadowed authority")\n')
    code,out,err=cli('integration','task-admit','--task','A')
    assert code == 0,(code,out,err)
    admitted = al_store.load(sid)
    task = admitted['integration']['tasks']['A']
    receipt = task['admission'].copy()
    observation = task['admission_observation'].copy()
    source = admitted['integration']['outbox'][observation['sequence'] - 1]
    assert source['kind'] == 'task.updated'
    assert source['payload']['admission_observation'] == observation
    assert source['payload']['admission'] == receipt == {'revision': 1, 'graph_revision': 1}
    assert report(cli, tmp_path, 'task-progress', {'id': 'A', 'activity': 'Continuing admitted work'})[0] == 0
    current = al_store.load(sid)
    assert current['integration']['tasks']['A']['admission_observation'] == observation
    assert current['integration']['tasks']['A']['admission'] == receipt
    assert not marker.exists(), 'target repository replaced the trusted authority bridge'
    controller.conn.close()


def test_admission_observation_uses_final_outbox_sequence(cli, tmp_path, repo, monkeypatch):
    import copy
    import al_events
    controller, _, sid = bound(cli, tmp_path, repo, monkeypatch)
    previous = al_store.load(sid)
    previous['status'] = 'WAITING_FOR_USER'
    proposed = copy.deepcopy(previous)
    proposed['status'] = 'RUNNING'
    row = {'id': 'A', 'status': 'Waiting', 'revision': 1,
           'admission': {'revision': 1, 'graph_revision': 1}}
    proposed['integration']['tasks']['A'] = row
    al_events.queue_admission(proposed, row)
    initial = proposed['integration']['sequence']
    result = al_events.prepare_commit(previous, proposed)
    resumed, admitted = result['integration']['outbox'][-2:]
    assert resumed['kind'] == 'run.started'
    assert admitted['sequence'] == initial + 2
    expected = {'sequence': admitted['sequence']}
    assert row['admission_observation'] == expected
    assert admitted['payload']['admission_observation'] == expected
    assert 'assign_admission_observation' not in admitted
    controller.conn.close()


def _planning_gate(cli, tmp_path, sid):
    from hook_regression_helpers import manifest_for
    assert cli('spec-gate', 'SPEC_READY')[0] == 0
    assert cli('classify', 'STANDARD', '--designer', 'no', '--implementers', 'al-engineer')[0] == 0
    # The approved spec store lives under docs/; anticipating it keeps the authority check observable.
    manifest = manifest_for(al_store.load(sid), al_store.REPO_ROOT, ['svc/app.py', 'docs'])
    path = tmp_path / 'bootstrap-gates.json'
    path.write_text(json.dumps(manifest))
    result = cli('gates', 'plan', '--file', str(path))
    assert result[0] == 0, result
    gate = next(g for g in manifest['gates'] if g['required'] and g['applicability'] == 'APPLICABLE')
    return gate


@pytest.mark.parametrize('bind_source', [False, True])
def test_pre_task_base_gate_is_real_but_candidate_and_label_spoof_are_refused(cli, tmp_path, repo, monkeypatch, bind_source):
    from execution_helpers import register_task
    controller, eid, sid = bound(cli, tmp_path, repo, monkeypatch, bind_source=bind_source)
    from harness.execution_store import get_execution
    assert bool(get_execution(controller.conn, eid)['al_run_id']) == bind_source
    gate = _planning_gate(cli, tmp_path, sid)
    state = al_store.load(sid)
    assert state['phase'] == 'PLANNING' and state['integration']['tasks'] == {}
    before = al_store.state_path(sid).read_bytes()
    assert cli('gates', 'run', '--stage', 'candidate')[0] != 0
    result = cli('evidence', 'run', '--area', 'gate-base-' + gate['id'], '--kind', 'check',
                 '--scope', ','.join(gate['scope']), '--', *gate['argv'])
    assert result[0] != 0, result
    assert al_store.state_path(sid).read_bytes() == before
    result = cli('gates', 'run', '--stage', 'base')
    assert result[0] == 0, result
    state = al_store.load(sid)
    assert state['integration']['tasks'] == {} and state['integration']['graph_revision'] == 0
    assert bool(get_execution(controller.conn, eid)['al_run_id']) == bind_source
    # A cached real gate result cannot be reused through a label-only public call.
    assert cli('evidence', 'run', '--area', 'gate-base-' + gate['id'], '--kind', 'check', '--scope', ','.join(gate['scope']), '--', *gate['argv'])[0] != 0
    assert state['gate_runs'] and all(e['status'] == 'PASS' and e['gate_stage'] == 'base' for e in state['evidence']['entries'])
    admit_planning(cli)
    admitted = al_store.load(sid)
    observation = admitted['planning_authorship']['contract_observation']
    from al_artifacts import read_json
    original_contract = read_json(observation)
    assert original_contract['context']['graph_revision'] == 0
    assert cli('phase', 'IMPLEMENTATION')[0] == 0
    # #298: base gates never verify a candidate, so they stay runnable after planning.
    result = cli('gates', 'run', '--stage', 'base')
    assert result[0] == 0, result
    assert register_task(cli, tmp_path, 'A', ['svc'])[0] == 0
    current = al_store.load(sid)
    assert current['integration']['graph_revision'] == 1
    assert current['planning_authorship']['contract_observation'] == observation
    assert read_json(observation) == original_contract
    assert current['agent_contracts']['implementation-plan:' + current['planning_authorship']['report']['id']] == original_contract
    assert cli('evidence', 'run', '--area', 'unmapped', '--kind', 'check', '--scope', 'docs', '--', 'python3', '-V')[0] != 0
    assert report(cli, tmp_path, 'blocker', {'id': 'design', 'kind': 'developer_engineering_decision', 'tasks': ['A'], 'question': 'Choose architecture', 'context': 'Explicit authority required', 'alternatives': ['one', 'two'], 'recommendation': 'one'})[0] == 0
    result = cli('gates', 'run', '--stage', 'base')  # a blocker on A does not hold back base
    assert result[0] == 0, result
    controller.conn.close()


@pytest.mark.parametrize('change', ['terminal', 'sealed-bytes'])
def test_pre_task_base_gate_rechecks_exact_harness_authority(cli, tmp_path, repo, monkeypatch, change):
    controller, eid, sid = bound(cli, tmp_path, repo, monkeypatch, bind_source=False)
    _planning_gate(cli, tmp_path, sid)
    from harness.execution_store import get_execution
    assert get_execution(controller.conn, eid)['status'] != 'Completed'
    if change == 'terminal':
        controller.conn.execute("UPDATE executions SET status='Completed' WHERE id=?", (eid,))
    else:
        from pathlib import Path
        approval = get_execution(controller.conn, eid)['binding']['approval_id']
        path = Path(controller.conn.execute('SELECT path FROM approvals WHERE id=?', (approval,)).fetchone()['path'])
        path.write_bytes(path.read_bytes() + b'\nUnapproved changed requirement.\n')
    before = al_store.state_path(sid).read_bytes()
    result = cli('gates', 'run', '--stage', 'base')
    assert result[0] != 0 and 'authority' in str(result), result
    assert al_store.state_path(sid).read_bytes() == before
    controller.conn.close()


def test_pre_worker_bootstrap_rejects_foreign_binding_and_dispatch_spec(cli, tmp_path, repo, monkeypatch):
    import copy
    import al_execution_tasks as tasks
    controller, _, sid = bound(cli, tmp_path, repo, monkeypatch, bind_source=False)
    gate = _planning_gate(cli, tmp_path, sid)
    state = al_store.load(sid)
    context = {'stage': 'base', 'manifest': state['gate_manifests'][-1]['sha256'], 'gate': gate['id']}
    spec = {'area': 'gate-base-' + gate['id'], 'kind': 'check', 'tier': 'focused', 'argv': gate['argv'],
            'cwd': gate['cwd'], 'scope': gate['scope'], 'env': gate['env_names'], 'sources': gate.get('sources', [])}
    before = al_store.state_path(sid).read_bytes()
    foreign = copy.deepcopy(state)
    foreign['integration']['binding']['approval_id'] += 1
    with pytest.raises(SystemExit, match='authority'):
        tasks.admit_check(foreign, spec, gate_context=context)
    for key, value in [('argv', ['python3', '-V']), ('scope', ['docs']), ('env', ['UNBOUND'])]:
        with pytest.raises(SystemExit, match='unmapped'):
            tasks.admit_check(state, dict(spec, **{key: value}), gate_context=context)
    for key, value in [('stage', 'candidate'), ('manifest', 'foreign')]:
        with pytest.raises(SystemExit, match='unmapped'):
            tasks.admit_check(state, spec, gate_context=dict(context, **{key: value}))
    # #298: after tasks are registered, the exactly bound base gate still needs no task owner
    # (its entry can never verify a candidate); a relabelled one still refuses.
    later = copy.deepcopy(state)
    later['integration']['graph_revision'] = 1
    later['integration']['tasks']['core'] = {'files': ['src'], 'dependencies': [], 'status': 'Waiting'}
    assert tasks.admit_check(later, spec, gate_context=context) is None
    with pytest.raises(SystemExit, match='unmapped'):
        tasks.admit_check(later, dict(spec, scope=['docs']), gate_context=dict(context, stage='candidate'))
    assert al_store.state_path(sid).read_bytes() == before
    controller.conn.close()


@pytest.mark.parametrize('tamper', ['report', 'companion', 'observation', 'context',
                                   'binding', 'terminal', 'approved-bytes', 'missing-observation', 'missing-companion'])
def test_pre_task_base_gate_is_real_but_candidate_and_label_spoof_are_refused_plan_tamper(
        cli, tmp_path, repo, monkeypatch, tamper):
    from pathlib import Path
    import al_artifacts as A
    from execution_helpers import register_task
    controller, eid, sid = bound(cli, tmp_path, repo, monkeypatch)
    _planning_gate(cli, tmp_path, sid)
    admit_planning(cli)
    assert cli('phase', 'IMPLEMENTATION')[0] == 0
    assert register_task(cli, tmp_path, 'A', ['svc'])[0] == 0
    st = al_store.load(sid)
    assert cli('integration', 'task-admit', '--task', 'A')[0] == 0
    st = al_store.load(sid)
    current = st['planning_authorship']
    key = 'implementation-plan:' + current['report']['id']
    if tamper in {'report', 'observation'}:
        ref = current['report' if tamper == 'report' else 'contract_observation']
        path = Path(ref['stored_path'])
        path.write_bytes(path.read_bytes() + b' altered immutable observation')
    elif tamper == 'companion':
        st['agent_contracts'][key]['acceptance_criteria'] = ['forged criteria']
        al_store.state_path(sid).write_text(json.dumps(st))
    elif tamper == 'context':
        value = st['agent_contracts'][key]
        value['context']['execution'] = 'foreign-execution'
        current['contract_observation'] = A.snapshot_bytes(
            sid, json.dumps(value).encode(), 'implementation-plan-contract-v1', 'negative fixture')
        al_store.state_path(sid).write_text(json.dumps(st))
    elif tamper == 'binding':
        st['integration']['binding']['approval_id'] += 1
        al_store.state_path(sid).write_text(json.dumps(st))
    elif tamper == 'missing-companion':
        del st['agent_contracts'][key]
        al_store.state_path(sid).write_text(json.dumps(st))
    elif tamper == 'missing-observation':
        del current['contract_observation']
        al_store.state_path(sid).write_text(json.dumps(st))
    elif tamper == 'terminal':
        controller.conn.execute("UPDATE executions SET status='Completed' WHERE id=?", (eid,))
    else:
        from harness.execution_store import get_execution
        approval = get_execution(controller.conn, eid)['binding']['approval_id']
        path = Path(controller.conn.execute('SELECT path FROM approvals WHERE id=?', (approval,)).fetchone()['path'])
        path.write_bytes(path.read_bytes() + b'\nUnapproved changed requirement.\n')
    before = al_store.state_path(sid).read_bytes()
    result = cli('integration', 'task-admit', '--task', 'A')
    assert result[0] != 0, result
    assert al_store.state_path(sid).read_bytes() == before
    controller.conn.close()
