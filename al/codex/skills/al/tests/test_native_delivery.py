"""Native-final transport uses real transcript validation, with deterministic host records."""

import copy
import hashlib
import json
import os
import shlex
import time
from pathlib import Path
from uuid import uuid4

import pytest

import al_codex_native as N
import al_inbox
import al_native_delivery as delivery
import al_step


def native_records(tmp_path, monkeypatch, st, d, raw):
    root = Path(st['identity']['root'])
    home = tmp_path / 'native-home'
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    monkeypatch.setenv('CODEX_HOME', str(home))
    sessions = home / 'sessions/2026/12/03'
    sessions.mkdir(parents=True)
    parent, child = str(uuid4()), str(uuid4())
    skill = home / 'plugin/SKILL.md'
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text('name: al\n$al <task>\n')
    role_path = skill.with_name('al-engineer.toml')
    role_path.write_text('model="gpt-6.2-sol"\nmodel_reasoning_effort="medium"\nsandbox_mode="workspace-write"\n')
    prompt = Path(d['prompt'])
    text = prompt.read_text()
    command = 'cat ' + shlex.quote(str(prompt))
    def write(identifier, rows):
        path = sessions / ('rollout-' + identifier + '.jsonl')
        path.write_text(''.join(json.dumps({'type': kind, 'payload': value}) + '\n' for kind, value in rows))
        # These newly generated host events follow issuance. Linux may timestamp
        # their first write at the previous filesystem clock tick.
        deadline = time.monotonic() + 2
        while path.stat().st_mtime < d['at']:
            if time.monotonic() >= deadline:
                pytest.fail('filesystem clock did not reach dispatch time')
            time.sleep(0.01)
            path.touch()
        return path
    write(parent, [
        ('session_meta', {'id': parent, 'session_id': parent, 'source': 'exec', 'cwd': str(root)}),
        ('turn_context', {'turn_id': 'parent-turn'}),
        ('response_item', {'type': 'custom_tool_call', 'name': 'exec', 'call_id': 'skill',
                           'input': N.expected_al_skill_read(skill)}),
        ('response_item', {'type': 'custom_tool_call_output', 'call_id': 'skill',
                          'output': [{'text': json.dumps({'exit_code': 0, 'output': skill.read_text()})}]}),
        ('response_item', {'type': 'function_call', 'namespace': 'collaboration', 'name': 'spawn_agent',
                          'arguments': json.dumps({'agent_type': 'al-engineer', 'fork_turns': 'none'})}),
        ('event_msg', {'type': 'task_complete', 'turn_id': 'parent-turn'}),
    ])
    child_path = write(child, [
        ('session_meta', {'id': child, 'session_id': parent, 'cwd': str(root), 'parent_thread_id': parent,
                         'agent_role': 'al-engineer', 'source': {'subagent': {'thread_spawn': {
                             'parent_thread_id': parent, 'agent_role': 'al-engineer', 'depth': 1}}}}),
        ('turn_context', {'turn_id': 'T1', 'model': 'gpt-6.2-sol', 'effort': 'medium',
                          'sandbox_policy': {'type': 'workspace-write'}}),
        ('response_item', {'type': 'custom_tool_call', 'name': 'exec', 'call_id': 'read',
                          'input': 'text(await tools.exec_command({cmd:' + json.dumps(command) + '}))'}),
        ('event_msg', {'type': 'item_completed', 'thread_id': child, 'turn_id': 'T1', 'item': {
            'type': 'CommandExecution', 'id': 'read-item', 'command': ['/bin/zsh', '-lc', command],
            'cwd': root.as_uri(), 'parsed_cmd': [{'type': 'read', 'cmd': command,
                'name': prompt.name, 'path': str(prompt)}], 'source': 'unified_exec_startup',
            'status': 'completed', 'exit_code': 0, 'aggregated_output': text}}),
        ('response_item', {'type': 'custom_tool_call_output', 'call_id': 'read',
                          'output': json.dumps({'exit_code': 0, 'output': text})}),
        ('event_msg', {'type': 'task_complete', 'turn_id': 'T1', 'last_agent_message': raw.decode()}),
    ])
    prefix = prompt.parent / d['id']
    journal = {'dispatch': d['id'], 'delivery': d['delivery'], 'offset': 0, 'target': None,
               'skill_path': str(skill), 'role_profile_path': str(role_path)}
    receipt = {'agent_id': child, 'parent_id': parent, 'delivery': d['delivery'],
               'result_sha256': hashlib.sha256(raw).hexdigest()}
    prefix.with_name(prefix.name + '-codex-launch.json').write_text(json.dumps(journal))
    prefix.with_name(prefix.name + '-codex-result.json').write_text(json.dumps(receipt))
    prefix.with_name(prefix.name + '-codex-launch.exit').write_text('0\n')
    return child, child_path


def issued(tmp_path, monkeypatch, run_state, *, light=False):
    import al_store
    home = tmp_path / 'native-home'
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    monkeypatch.setenv('CODEX_HOME', str(home))
    skill = home / 'plugin/SKILL.md'
    skill.parent.mkdir(parents=True, exist_ok=True)
    skill.write_text('name: al\n$al <task>\n')
    role_path = skill.with_name('al-engineer.toml')
    role_path.write_text('model="gpt-6.2-sol"\nmodel_reasoning_effort="medium"\nsandbox_mode="workspace-write"\n')
    monkeypatch.setattr(delivery, 'policy_paths', lambda: (skill, role_path))
    run_state('implemented')
    st = al_store.load(al_store.session_id(None))
    st['step'] = {'route': 'full', 'dispatches': []}
    if light:
        st['classification'] = 'SMALL'
        st['light'] = {'status': 'active'}
        st['step']['route'] = 'light'
    st['writers']['owner'] = {'files': ['svc/app.py']}
    monkeypatch.setattr(al_step, '_platform', lambda: 'codex')
    d = al_step.new_dispatch(st, st['session_id'], role='al-engineer', stage='writer', body='Implement exact task.',
                             writer='owner', capture='native-final')
    return st, d


@pytest.mark.parametrize('fault', [None, 'agent', 'result', 'prompt', 'writer', 'attempt', 'mode', 'failed', 'role', 'home', 'policy', 'target', 'forged-result', 'parent-missing', 'parent-failed', 'stale-transcript'])
@pytest.mark.parametrize("light", [False, True], ids=["standard", "light"])
def test_native_writer_accepts_only_observed_bound_completion(tmp_path, monkeypatch, run_state, fault, light):
    st, d = issued(tmp_path, monkeypatch, run_state, light=light)
    raw = b'{"kind":"al-writer-result-v1","writer":"owner"}'
    child, transcript = native_records(tmp_path, monkeypatch, st, d, raw)
    delivery.verify(st, d, child, raw)
    before = copy.deepcopy(st)
    if fault == 'agent':
        child = str(uuid4())
    elif fault == 'result':
        raw = raw.replace(b'owner', b'other')
    elif fault == 'prompt':
        Path(d['prompt']).write_text('changed issued instructions')
    elif fault in {'writer', 'attempt', 'mode'}:
        d['delivery'][fault] = 'foreign'
    elif fault == 'failed':
        Path(d['prompt']).with_name(d['id'] + '-codex-launch.exit').write_text('1')
    elif fault == 'home':
        monkeypatch.setenv('CODEX_HOME', str(tmp_path / 'other-native-home'))
    elif fault == 'policy':
        Path(d['delivery']['role_profile_path']).write_text('changed issued role policy')
    elif fault == 'target':
        path = Path(d['prompt']).with_name(d['id'] + '-codex-launch.json')
        journal = json.loads(path.read_bytes())
        journal['target'] = '/root/foreign-writer'
        path.write_text(json.dumps(journal))
    elif fault == 'forged-result':
        raw = raw.replace(b'owner', b'other')
        path = Path(d['prompt']).with_name(d['id'] + '-codex-result.json')
        receipt = json.loads(path.read_bytes())
        receipt['result_sha256'] = hashlib.sha256(raw).hexdigest()
        path.write_text(json.dumps(receipt))
    elif fault in {'parent-missing', 'parent-failed'}:
        receipt = json.loads(Path(d['prompt']).with_name(d['id'] + '-codex-result.json').read_bytes())
        path = next(transcript.parent.glob('*-' + receipt['parent_id'] + '.jsonl'))
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        if fault == 'parent-missing':
            rows = [row for row in rows if row.get('payload', {}).get('type') != 'task_complete']
        else:
            rows[-1]['payload']['type'] = 'turn_aborted'
        path.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    elif fault == 'stale-transcript':
        prior = int(d['at']) - 1
        os.utime(transcript, (prior, prior))
    elif fault == 'role':
        transcript.write_text(transcript.read_text().replace('al-engineer', 'al-architect'))
    if fault:
        reason = 'transcript predates this dispatch' if fault == 'stale-transcript' else 'native writer delivery refused'
        with pytest.raises(SystemExit, match=reason):
            delivery.verify(st, d, child, raw)
        # Authentication never records acceptance, closes the writer, or changes the other dispatch.
        assert st.get('inbox') == before.get('inbox')
        assert st['writers'] == before['writers']
    else:
        assert d['capture'] == 'final-message' and d['inbox'] is None
        assert 'inbox put' not in Path(d['prompt']).read_text()
        with pytest.raises(SystemExit, match='issued for authenticated native'):
            al_inbox.put(st, st['session_id'], d['attempt'], 'al-engineer', raw)


def test_fresh_selection_does_not_change_old_or_other_dispatches(tmp_path, monkeypatch, run_state):
    st, native = issued(tmp_path, monkeypatch, run_state)
    old = al_step.new_dispatch(st, st['session_id'], role='al-engineer', stage='writer',
                               body='old inbox instructions', writer='owner')
    saved = copy.deepcopy(old)
    entry = al_inbox.put(st, st['session_id'], old['attempt'], 'al-engineer', b'original result')
    assert al_inbox.consume(st, old['attempt']) == b'original result'
    with pytest.raises(SystemExit, match='immutable'):
        al_inbox.put(st, st['session_id'], old['attempt'], 'al-engineer', b'replacement')
    assert old == saved and st['inbox'][old['attempt']] == entry
    assert native['delivery']['attempt'] != old['attempt']


def test_warm_native_writer_uses_same_identity_and_current_prompt_turn(tmp_path, monkeypatch, run_state):
    st, d = issued(tmp_path, monkeypatch, run_state)
    raw = b'{"kind":"al-writer-result-v1","writer":"owner"}'
    child, transcript = native_records(tmp_path, monkeypatch, st, d, raw)
    d['resume'] = child
    journal_path = Path(d['prompt']).with_name(d['id'] + '-codex-launch.json')
    journal = json.loads(journal_path.read_bytes())
    receipt_path = Path(d['prompt']).with_name(d['id'] + '-codex-result.json')
    receipt = json.loads(receipt_path.read_bytes())
    parent_file = next(transcript.parent.glob('*-' + receipt['parent_id'] + '.jsonl'))
    rows = [json.loads(line) for line in parent_file.read_text().splitlines()]
    offset = len(rows)
    rows.append({'type': 'turn_context', 'payload': {'turn_id': 'warm-parent'}})
    rows.append({'type': 'response_item', 'payload': {'type': 'function_call', 'namespace': 'collaboration',
        'name': 'followup_task', 'arguments': json.dumps({'target': '/root/owner'})}})
    rows.append({'type': 'event_msg', 'payload': {'type': 'task_complete', 'turn_id': 'warm-parent'}})
    parent_file.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    parent_rows = copy.deepcopy(rows)
    journal.update(offset=offset, target='/root/owner')
    journal_path.write_text(json.dumps(journal))
    rows = [json.loads(line) for line in transcript.read_text().splitlines()]
    rows[0]['payload']['source']['subagent']['thread_spawn']['agent_path'] = '/root/owner'
    # Earlier completed work stays in the same native child; only the current issued prompt binds delivery.
    rows.insert(1, {'type': 'turn_context', 'payload': {'turn_id': 'earlier', 'model': 'gpt-6.2-sol',
        'effort': 'medium', 'sandbox_policy': {'type': 'workspace-write'}}})
    rows.insert(2, {'type': 'event_msg', 'payload': {'type': 'task_complete', 'turn_id': 'earlier',
        'last_agent_message': '{"writer":"earlier-result"}'}})
    transcript.write_text(''.join(json.dumps(row) + '\n' for row in rows))
    delivery.verify(st, d, child, raw)
    # Earlier launcher success cannot authenticate a still-pending or failed warm turn.
    for suffix in ([], [{'type': 'event_msg', 'payload': {'type': 'turn_failed', 'turn_id': 'warm-parent'}}]):
        parent_file.write_text(''.join(json.dumps(row) + '\n' for row in parent_rows[:-1] + suffix))
        with pytest.raises(SystemExit, match='native launcher current turn'):
            delivery.verify(st, d, child, raw)
    parent_file.write_text(''.join(json.dumps(row) + '\n' for row in parent_rows))
    journal['target'] = '/root/other-owner'
    journal_path.write_text(json.dumps(journal))
    with pytest.raises(SystemExit, match='native writer delivery refused'):
        delivery.verify(st, d, child, raw)


def test_native_blocking_question_shortcut_cannot_record_an_unobserved_identity(tmp_path, monkeypatch, run_state):
    from types import SimpleNamespace
    import al_comms
    st, d = issued(tmp_path, monkeypatch, run_state)
    before = copy.deepcopy(st)
    monkeypatch.setattr(al_step, '_load', lambda sid: st)
    monkeypatch.setattr(al_comms, 'open_questions', lambda state: [{'kind': 'blocking'}])
    args = SimpleNamespace(baseline_for=None, start=False, writer_plan=None, answer=None,
                           result=None, dispatch=d['id'], agent_id='unobserved-writer', host_dispatch=True)
    with pytest.raises(SystemExit, match='no result for'):
        al_step._step_locked(args, st['session_id'])
    assert st == before and 'agent_id' not in d


def test_policy_files_must_match_each_verified_pin_resource_at_issue_and_admission(tmp_path, monkeypatch, run_state):
    import sys
    import shutil
    from types import SimpleNamespace
    import installer.runtime_pin as pin
    from installer.validator_origin import capture

    real_paths = delivery.policy_paths
    st, d = issued(tmp_path, monkeypatch, run_state)
    origin, pin_root = tmp_path / 'immutable-origin', tmp_path / 'pins/pinned'
    manifest = {'distribution_identity': {'source_root': str(origin)},
                'resource_map': {}, 'complete_file_manifest': {}}
    for resource, name, source in [
        ('SKILL.md', 'codex/skills/al/SKILL.md', d['delivery']['skill_path']),
        ('roles/al-engineer.toml', 'codex/agents/al-engineer.toml', d['delivery']['role_profile_path']),
    ]:
        for path in (origin / name, pin_root / 'payload' / name):
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, path)
        _, state = capture(origin / name)
        manifest['resource_map'][resource] = name
        manifest['complete_file_manifest'][name] = dict(state, kind='file')
    monkeypatch.setitem(sys.modules, '_al_run_pin_context', SimpleNamespace(storage=tmp_path,
                        transaction={'pin': {'pin_identity': 'pinned'}}))
    monkeypatch.setattr(pin, 'verified_manifest', lambda *args, **kwargs: (pin_root, manifest))
    monkeypatch.setattr(delivery, 'policy_paths', real_paths)
    d['delivery'] = delivery.binding(st, d)
    before = copy.deepcopy(d['delivery'])
    for location in ('origin', 'payload'):
        path = (origin if location == 'origin' else pin_root / 'payload') / 'codex/skills/al/SKILL.md'
        original = path.read_bytes()
        path.write_bytes(original + b'changed trusted skill')
        with pytest.raises(N.CodexDeliveryError, match='verified pin resource'):
            delivery.binding(st, d)
        with pytest.raises(SystemExit, match='verified pin resource'):
            delivery.verify(st, d, str(uuid4()), b'forged result')
        assert d['delivery'] == before
        path.write_bytes(original)
    assert delivery.binding(st, d) == before
