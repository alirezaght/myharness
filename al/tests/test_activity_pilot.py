"""Read-only diagnostics are not acknowledgement or deployment authority."""
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from al import activity_pilot as P
from al.installer import activity_sessions
from al.tests.activity_helpers import SESSION, scenario, write_state


def prepare(tmp_path, monkeypatch, *, process_command="/usr/bin/python3 unrelated.py"):
    case = scenario(tmp_path, monkeypatch)
    value = json.loads(case['current_path'].read_text())
    value.update(status='RUNNING', phase='IMPLEMENTATION')
    write_state(case['runtime'], value)
    monkeypatch.setattr(P, 'SOURCE', Path(case['invoking']['repository']['root']))
    # Only the OS process table is external to these two fixture repositories.
    # Exercise the real session parser, inventory, locks and pilot decision.
    def ps(argv, **kwargs):
        assert argv == ['/bin/ps', '-axo', 'pid=,lstart=,command=']
        row = f'42 Mon Dec  7 00:01:02 2026 {process_command}\n'
        return subprocess.CompletedProcess(argv, 0, row.encode(), b'')
    monkeypatch.setattr(activity_sessions, 'subprocess', SimpleNamespace(run=ps))
    return case


def snapshot(case):
    return {str(p): (p.read_bytes(), p.stat().st_mode) for root in case['roots']
            for p in Path(root['runtime_root']).rglob('*') if p.is_file()}


def test_public_pilot_preserves_runtime_and_indexes_without_acknowledgements(tmp_path, monkeypatch):
    case = prepare(tmp_path, monkeypatch)
    before = snapshot(case)
    report = tmp_path / 'report.json'
    history = case['request']['history']
    result = P.main(['--scope-file', history['scope']['path'], '--states-file', history['states']['path'],
                     '--nonstate-file', history['nonstate']['path'], '--session', SESSION,
                     '--expect-run', 'actual-test-run', '--report', str(report)])
    value = json.loads(report.read_text())
    assert result == 0 and value['status'] == 'PASS'
    assert value['records'] == value['sessions'] == 2 and value['unknown'] == 0
    assert value['expected_current_run_blocker']
    assert not any(value[key] for key in ('eligibility_granted', 'acknowledgements_published', 'runtime_mutations_authorized'))
    assert value['indexes_before'] == value['indexes_after']
    assert before == snapshot(case)
    assert not Path(case['request']['directory']).exists()


@pytest.mark.parametrize('mutation', ['write', 'mkdir', 'remove'])
def test_pilot_audit_refuses_runtime_mutations(tmp_path, mutation):
    root = tmp_path / 'runtime';root.mkdir()
    path = root / 'state.json';path.write_bytes(b'unchanged')
    with P.readonly([root]), pytest.raises(PermissionError, match='read-only activity pilot'):
        if mutation == 'write':path.write_bytes(b'changed')
        elif mutation == 'mkdir':(root / 'new').mkdir()
        else:path.unlink()
    assert path.read_bytes() == b'unchanged' and sorted(root.iterdir()) == [path]


def test_pilot_rejects_changed_history_and_cannot_attest_terminal_eligibility(tmp_path, monkeypatch):
    case = prepare(tmp_path, monkeypatch)
    history = case['request']['history']
    value = json.loads(case['old_path'].read_text());value['task'] += ' changed'
    write_state(case['old_runtime'], value)
    result = P.inspect_history(history['scope'], history, session=SESSION, run='actual-test-run')
    assert result['status'] == 'FAIL' and any('historical' in error for error in result['errors'])
    assert not result['eligibility_granted']


def test_pilot_does_not_ignore_noncurrent_pending_ownership(tmp_path, monkeypatch):
    case = prepare(tmp_path, monkeypatch)
    original = P.observe_activity
    def pending(*args, **kwargs):
        value = original(*args, **kwargs)
        value['operations'][1].update(result='unknown', reason='uncommitted execution outbox operations')
        return value
    monkeypatch.setattr(P, 'observe_activity', pending)
    history = case['request']['history']
    result = P.inspect_history(history['scope'], history, session=SESSION, run='actual-test-run')
    assert result['status'] == 'FAIL' and result['historical_operation_blockers']
    assert not result['eligibility_granted']


def test_pilot_refuses_ambiguous_al_process_without_granting_eligibility(tmp_path, monkeypatch):
    case = prepare(tmp_path, monkeypatch, process_command="python al_state.py --session 'unfinished")
    history = case['request']['history']
    before = snapshot(case)
    result = P.inspect_history(history['scope'], history, session=SESSION, run='actual-test-run')
    assert result['status'] == 'FAIL' and 'ambiguous AL process command' in result['errors']
    assert not result['eligibility_granted'] and before == snapshot(case)
