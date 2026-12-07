"""Task-scoped admission layered on existing AL writer/evidence guards."""
import copy
import json
import secrets
import subprocess
import sys
import time
from pathlib import Path

import al_events as E
import al_store as S
from al_execution_contract import BOOTSTRAP, canonical, digest, identity, loads, progress, text
from al_schema import refuse


def integration(st):
    if 'integration' not in st:
        refuse('this operation requires a harness-bound run')
    return st['integration']


def scope_revision(st, task_id):
    i = integration(st)
    task = i['tasks'].get(task_id)
    if not task:
        refuse('unknown authority task scope')
    from al_inherited_lineage import scoped_amendments
    return digest({'task':task_id,'revision':task['revision'],'graph_revision':i['graph_revision'],'amendments':[a['artifact']['sha256'] for a in scoped_amendments(st,task_id)]})


def authority(st, operation, task=None, delivery=None):
    i = integration(st)
    nonce = secrets.token_hex(16)
    origin = sys.modules.get('_al_run_pin_context')
    prepared = getattr(origin, 'prepared_start', None)
    if prepared is not None:
        if (operation != 'start' or task is not None or delivery is not None
                or i['binding'] != prepared['authorized_start_binding']):
            refuse('prepared successor has no product operation authority')
        return {'allowed': True, 'nonce': nonce, 'operation': operation, 'binding': i['binding'],
                'task': None, 'delivery': None, 'scope_revision': None}
    # Executable/module are fixed here; envelope data cannot select a program.
    argv = [sys.executable, '-I', '-c', BOOTSTRAP, 'harness.execution_authority', '--handoff', i['handoff'], '--operation', operation, '--nonce', nonce, '--binding', canonical(i['binding'])]
    revision = scope_revision(st, task) if task else None
    if task:
        argv += ['--task', task, '--scope-revision', revision]
    if delivery:
        argv += ['--delivery', delivery]
    errors = b''
    try:
        import os
        environment = dict(os.environ)
        trusted_root = Path(i['handoff']).resolve(strict=True).parent / 'trusted'
        if not (trusted_root / 'manifest.json').is_file():
            raise ValueError('sealed Harness authority snapshot unavailable')
        environment['HARNESS_AUTHORITY_ROOT'] = str(trusted_root)
        with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=environment) as proc:
            try:
                import selectors
                import os
                chunks, size, deadline = [], 0, time.monotonic() + 10
                with selectors.DefaultSelector() as selector:
                    selector.register(proc.stdout, selectors.EVENT_READ)
                    selector.register(proc.stderr, selectors.EVENT_READ)
                    while selector.get_map():
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            raise subprocess.TimeoutExpired(argv, 10)
                        for key, _ in selector.select(min(remaining, 0.2)):
                            chunk = os.read(key.fd, 4096)
                            if not chunk:
                                selector.unregister(key.fileobj)
                            elif key.fileobj is proc.stderr:
                                # Keep only the tail: it names the refusal (#298).
                                errors = (errors + chunk)[-4096:]
                            else:
                                size += len(chunk)
                                if size > 65536:
                                    raise ValueError('authority response exceeds limit')
                                chunks.append(chunk)
                output = b''.join(chunks)
                proc.wait(timeout=max(0.01, deadline - time.monotonic()))
            except BaseException:
                proc.kill()
                proc.wait()
                raise
        reply = loads(output)
        expected = {'allowed': True, 'nonce': nonce, 'operation': operation, 'binding': i['binding'], 'task': task, 'delivery': delivery, 'scope_revision': revision}
        if not isinstance(reply, dict):
            raise ValueError('authority response mismatch')
        if operation == 'decision':
            receipt = reply.get('delivery_receipt')
            if (not isinstance(receipt, dict) or set(receipt) != {'schema_version', 'sha256'}
                    or type(receipt['schema_version']) is not int or receipt['schema_version'] != 1
                    or not isinstance(receipt['sha256'], str) or len(receipt['sha256']) != 64
                    or any(c not in '0123456789abcdef' for c in receipt['sha256'])):
                raise ValueError('authenticated decision receipt unavailable')
            expected['delivery_receipt'] = receipt
        if len(output) > 65536 or proc.returncode != 0 or reply != expected:
            raise ValueError('authority response mismatch')
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        reason = _authority_reason(errors)
        # The authority's own reason; the exception only names its kind (its text may be parse
        # noise or the child's argv).
        refuse('execution authority unavailable: '
               + (f'{reason} ({type(exc).__name__})' if reason else str(exc)))
    return reply


def _authority_reason(errors):
    """The authority's own last error line (an uncaught Harness refusal), not its parse noise."""
    lines = [line.strip() for line in errors.decode('utf-8', 'replace').splitlines() if line.strip()]
    return lines[-1][:500] if lines else ''


def affected_tasks(st, task_ids):
    tasks = integration(st)['tasks']
    affected = set(task_ids)
    if not affected <= tasks.keys():
        refuse('unknown affected task')
    while True:
        expanded = affected | {t for t, row in tasks.items() if set(row['dependencies']) & affected}
        if expanded == affected:
            return affected
        affected = expanded


def _overlap(a, b):
    return a == '.' or b == '.' or a == b or a.startswith(b + '/') or b.startswith(a + '/')


def scope_tasks(st, scope):
    """The tasks a check verifies: those whose files its scope intersects (#298).

    Scope paths no task owns are read-only inputs (a shared library, a lockfile, root rule
    files): writers are refused outside their task's files, and any change to such an input
    still stales the entry through its scope fingerprint, so they need no owner."""
    found = tasks_touching(st, scope)
    if not found:
        import al_overrides as O
        text = O.check_scope_subject(scope)
        if O.active(st, 'check-scope', text):
            # The developer's recorded override: the check runs and credits no task, under the
            # run's current execution authority like any check.
            authority(st, 'start')
            return found
        refuse('unmapped execution check scope: it intersects no execution task; include a path a'
               ' registered task owns, or register the task that owns the files it verifies'
               + O.hint('check-scope', text))
    return found


def tasks_touching(st, scope):
    tasks = integration(st)['tasks']
    return {tid for tid, task in tasks.items() if any(_overlap(a, b) for a in scope for b in task['files'])}


def require_task_admission(st, task_id, *, files=(), check_scope=(), verify_authority=True,
                           dependencies=True):
    from al_rework_recovery_contract import guard
    guard(st,implementation=True)
    i = integration(st)
    task = i['tasks'].get(task_id)
    if not task:
        refuse('unknown execution task')
    if st['status'] != 'RUNNING' or task['status'] in {'Completed', 'Failed'}:
        refuse('task is terminal or run is not running')
    from al_execution_outputs import current
    if dependencies and any(not current(st, dep) for dep in task['dependencies']):
        refuse('task dependencies have no current authored output or verified completion')
    for blocker in i['blockers'].values():
        if blocker['state'] != 'Resolved' and task_id in affected_tasks(st, blocker['tasks']):
            from al_agent_exchange import consume_escalation
            consume_escalation(st, blocker['id'], blocker, historical=True)
            refuse('task is blocked by ' + blocker['id'])
    for obligation in i['revalidations'].values():
        if task_id in obligation['tasks']:
            if obligation['state'] != 'Validated' or obligation['graph_revision'] != i['graph_revision']:
                refuse('task requires current scoped Architect revalidation')
            import al_artifacts as A
            report = A.read_json(obligation['artifact'])
            if report.get('packet_hash') != obligation['packet_hash'] or report.get('id') != obligation['id']:
                refuse('scoped revalidation artifact provenance changed')
    if files and any(not any(a == b or a.startswith(b + '/') for b in task['files']) for a in files):
        refuse('writer exceeds task ownership')
    if check_scope and task_id not in scope_tasks(st, check_scope):
        refuse('check does not intersect execution task')
    if verify_authority:
        authority(st, 'admit', task_id)
    return task


def _base_check(st, spec, gate_context):
    # A base gate runs in a disposable checkout of the pinned base, and its entry can never
    # verify a candidate (al_ledger.assess), so no execution task owns it, before or after
    # tasks are registered (#298). The exact dispatcher binding below and Harness's start
    # authority still apply.
    if not gate_context or st['status'] != 'RUNNING':
        return False
    # Only the gate dispatcher supplies this context; public evidence labels do not.
    refs = st.get('gate_manifests', [])
    if not refs or gate_context != {'stage': 'base', 'manifest': refs[-1]['sha256'], 'gate': gate_context.get('gate')}:
        return False
    from al_gates import manifest
    current = manifest(st)
    gate = next((g for g in current['gates'] if g['id'] == gate_context['gate']), None)
    if not gate or not (gate['required'] or gate.get('advisory')) or gate['applicability'] != 'APPLICABLE':
        return False
    expected = {'area': 'gate-base-' + gate['id'], 'kind': 'check', 'tier': 'focused',
                'argv': gate['argv'], 'cwd': gate['cwd'], 'scope': gate['scope'],
                'env': gate['env_names'], 'sources': gate.get('sources', [])}
    if any(spec.get(key) != value for key, value in expected.items()):
        return False
    # Base verification may precede worker ingestion; start is the read-only
    # authority query that also validates an unbound original launch reservation.
    authority(st, 'start')
    return True


def admit_check(st, spec, *, gate_context=None):
    if 'integration' not in st:
        return
    if _base_check(st, spec, gate_context):
        return
    if spec.get('kind') == 'preflight' and not spec.get('scope'):
        # Tool availability touches no repository path, so no execution task owns it.
        authority(st, 'start')
        return
    for tid in sorted(scope_tasks(st, spec['scope'])):
        task = integration(st)['tasks'][tid]
        # Completed tasks remain eligible for verification, subject to blockers.
        saved = task['status']
        if saved == 'Completed':
            task['status'] = 'Waiting'
        try:
            # A check only reads (#298): its result credits a task only at `task-finish`,
            # which requires current dependencies again, so a check may run before a
            # dependency is done. Blockers, revalidation and authority still apply.
            require_task_admission(st, tid, check_scope=spec['scope'], dependencies=False)
        finally:
            task['status'] = saved


def completion_gaps(st):
    if 'integration' not in st:
        return []
    from al_execution_outputs import verified_current
    i = integration(st)
    out = ['execution has no registered tasks'] if not i['tasks'] else []
    for tid, task in i['tasks'].items():
        if task['status'] != 'Completed' or not verified_current(st, tid):
            out.append('task ' + tid + ' has no current verified completion')
    out += ['blocker ' + key + ' unresolved' for key, v in i['blockers'].items() if v['state'] != 'Resolved']
    out += ['issue ' + key + ' unresolved' for key, v in st.get('operational_issues', {}).items() if v['state'] != 'Resolved']
    out += ['amendment ' + key + ' awaiting revalidation' for key, v in i['revalidations'].items() if v['state'] != 'Validated']
    return out


def _strings(value, label):
    if not isinstance(value, list) or any(not isinstance(v, str) or not v for v in value) or len(set(value)) != len(value):
        refuse('invalid ' + label)
    return value


def _input(action, data):
    fields = {
        'task-register': ({'id','title','files','criteria'}, {'dependencies'}),
        'agent-register': ({'id','name','role'}, {'task','replaces','release_reason'}),
        'blocker': ({'id','tasks','question','context','alternatives','recommendation'}, {'kind'}),
        'graph-update': ({'id'}, {'files','dependencies'}),
        'agent-update': ({'id','status'}, {'activity','progress','latest_output'}),
        'task-progress': ({'id','activity'}, {'progress'}),
        'handoff': ({'from','to'}, {'text','contract_ref'}),
    }
    required, optional = fields[action]
    if action == 'handoff' and isinstance(data, dict):
        from al_agent_contracts import ContractError
        if 'contract_ref' in data and set(data) != {'from', 'to', 'contract_ref'}:
            raise ContractError('/required_inputs', kind='task-assignment')
        if {'from','to'} <= data.keys() and ('text' in data) == ('contract_ref' in data):
            raise ContractError('/required_inputs', kind='task-assignment')
    missing = sorted(required-set(data)) if isinstance(data,dict) else sorted(required)
    extra = sorted(set(data)-required-optional) if isinstance(data,dict) else []
    if not isinstance(data,dict) or missing or extra:
        refuse(canonical({'error':'input_schema','operation':'integration '+action,
                          'missing':missing,'unexpected':extra,
                          'schema':'reference/schemas/blocker.json' if action=='blocker' else 'reference/execution-integration.md',
                          'recovery':'Supply --file with one object containing the required fields; read references through harness:skill/ when using Harness. No reporting state was saved.'}))


def _task(st, data):
    from al_writers import canonical_paths
    import al_artifacts as A
    i = integration(st)
    tid = identity(data['id'])
    if tid in i['tasks']:
        if i['tasks'][tid].get('registration') == digest(data):
            return
        refuse('task identity already registered')
    dependencies = _strings(data.get('dependencies', []), 'dependencies')
    if tid in dependencies or not set(dependencies) <= i['tasks'].keys():
        refuse('dangling/cyclic task dependency')
    files = canonical_paths(data['files'])
    if any(_overlap(a, b) for row in i['tasks'].values() for a in files for b in row['files']):
        refuse('ambiguous task ownership')
    criteria = _strings(data['criteria'], 'criteria')
    if not criteria or not set(criteria) <= set(A.read_json(st['task_package'])['criteria']):
        refuse('unknown task criteria')
    if i['tasks']:
        from al_execution_outputs import _settled
        _settled(st, set(i['tasks']))
    row = {'id': tid, 'title': text(data['title'], 'title'), 'status': 'Idle', 'dependencies': dependencies, 'files': files, 'criteria': criteria, 'revision': 1, 'progress': None, 'registration': digest(data)}
    from al_inherited_lineage import map_scope
    if 'inherited_lineage' in st:
        row['inherited_scopes'] = map_scope(st,row)
    i['tasks'][tid] = row
    i['graph_revision'] += 1
    E.queue(st, 'task.registered', row)


def _agent(st, data):
    i = integration(st)
    aid = identity(data['id'])
    old = i['agents'].get(aid)
    if old:
        if old.get('registration') == digest(data):
            return
        refuse('agent invocation identity already registered')
    if ('replaces' in data) != ('release_reason' in data):
        refuse('replacement requires predecessor and explicit capability release reason')
    if 'replaces' in data:
        identity(data['replaces']);text(data['release_reason'],'capability release reason')
    role = data['role']
    import al_models
    if role not in al_models.ALL_POLICY:
        refuse('unknown actual agent role')
    task = data.get('task')
    if task is not None and task not in i['tasks']:
        refuse('unknown agent task')
    row = {'id': aid, 'name': text(data['name'], 'agent name'), 'role': role, 'task': task, 'status': 'Idle', 'activity': '', 'progress': None, 'started_at': time.time(), 'registration': digest(data)}
    i['agents'][aid] = row
    E.queue(st, 'agent.registered', row)


def _blocker(st, data):
    i = integration(st)
    _input('blocker', data)
    bid = identity(data['id'])
    if bid in i['blockers']:
        from al_agent_exchange import consume_escalation
        consume_escalation(st, bid, i['blockers'][bid])
        for task_id in i['blockers'][bid]['tasks']:
            authority(st, 'revalidate', task_id)
        if i['blockers'][bid].get('registration') == digest(data):
            return
        refuse('blocker identity already registered')
    if data.get('kind') not in {'specification', 'developer_engineering_decision'}:
        refuse('new blockers require typed specification or developer engineering decision; report tooling through issue-update')
    tasks = _strings(data['tasks'], 'blocker tasks')
    if not tasks:
        refuse('blocker requires affected tasks')
    affected = affected_tasks(st, tasks)
    row = {key: copy.deepcopy(data[key]) for key in ('id', 'tasks', 'question', 'context', 'alternatives', 'recommendation')}
    for key in ('question', 'context', 'recommendation'):
        text(row[key], key)
    _strings(row['alternatives'], 'alternatives')
    row.update(kind=data['kind'], revision=1, state='Open', affected=sorted(affected), registration=digest(data))
    i['blockers'][bid] = row
    from al_agent_exchange import record_escalation
    record_escalation(st, st['session_id'], bid)
    for tid in affected:
        task = i['tasks'][tid]
        task.pop('admission', None)
        if task['status'] != 'Completed':
            task['status'] = 'Blocked'
            E.queue(st, 'task.updated', task)
    for agent in i['agents'].values():
        if agent['task'] in affected and agent['status'] == 'Running':
            agent.update(status='Blocked', yield_required=True)
            E.queue(st, 'agent.updated', agent)
    E.queue(st, 'blocker.raised', row)


def _graph(st, data):
    from al_writers import canonical_paths
    i = integration(st)
    tid = data['id']
    task = i['tasks'].get(tid)
    if not task:
        refuse('unknown graph task')
    dependencies = _strings(data.get('dependencies', task['dependencies']), 'dependencies')
    files = canonical_paths(data.get('files', task['files']))
    if not set(task['dependencies']) <= set(dependencies) or not set(task['files']) <= set(files):
        refuse('graph updates cannot remove approved dependencies or ownership')
    if not set(dependencies) <= i['tasks'].keys() or tid in dependencies:
        refuse('dangling/cyclic dependency')
    graph = {key: list(row['dependencies']) for key, row in i['tasks'].items()}
    graph[tid] = dependencies
    def visit(node, stack):
        if node in stack:
            refuse('cyclic task graph')
        for child in graph[node]:
            visit(child, stack | {node})
    for node in graph:
        visit(node, set())
    if any(_overlap(a, b) for other, row in i['tasks'].items() if other != tid for a in files for b in row['files']):
        refuse('ambiguous task ownership')
    affected = affected_tasks(st, [tid])
    if any(w.get('task') in affected and w['state'] in {'ACTIVE','UNRESOLVED'} for w in st['writers'].values()):
        refuse('settle affected writer before graph mutation')
    if any((e['status']=='RUNNING' or (e.get('interrupted') and not e.get('reconciliation'))) and any(_overlap(a,b) for a in e['scope'] for t in affected for b in i['tasks'][t]['files']) for e in st['evidence']['entries']):
        refuse('settle affected check before graph mutation')
    authority(st, 'admit', tid)
    if task['dependencies'] == dependencies and task['files'] == files:
        return
    from al_execution_outputs import invalidate, _settled
    _settled(st, set(i['tasks']))
    invalidate(st, tid, 'task graph changed')
    for key, kind, value in (('dependencies','dependency.changed',dependencies),('files','ownership.changed',files)):
        if task[key] != value:
            task[key] = value
            E.queue(st, kind, {'task':tid,key:value})
    if 'inherited_lineage' in st:
        from al_inherited_lineage import map_scope
        task['inherited_scopes'] = map_scope(st,task)
    i['graph_revision'] += 1
    for row in i['tasks'].values():
        row.pop('admission',None)
        old_output = row.pop('authored_output',None)
        if old_output:
            row.setdefault('authored_history', []).append(old_output)
            E.queue(st, 'output.invalidated', {'task_id': row['id'], 'reason': 'graph revision changed'})
    for item in affected:
        row = i['tasks'][item]
        if row['status'] == 'Completed':
            row['revision'] += 1
            row.update(status='Waiting',progress=None)
            E.queue(st,'task.updated',row)
    for obligation in i['revalidations'].values():
        if obligation['state'] != 'Validated':
            refuse('settle scoped revalidation before changing the graph')
        from al_ledger import scope_fingerprint
        previous = obligation.pop('artifact')
        obligation.setdefault('history', []).append(previous)
        obligation.update(state='Required', graph_revision=i['graph_revision'])
        scope = sorted({p for t in obligation['tasks'] for p in i['tasks'][t]['files']})
        obligation['candidate'] = scope_fingerprint(scope, [])
        obligation.pop('packet_hash', None)
        obligation['packet_hash'] = digest(obligation)


def cmd_integration(a, sid):
    if a.action == 'capabilities':
        print(canonical({'schema_version': 1, 'protocol': 'al-execution-v1', 'semantic_outbox': True, 'scoped_decisions': True, 'implementation_continuity': 1}))
        return
    st = S.load(sid)
    if a.action == 'events':
        print(canonical(E.events_after(st, a.after, a.limit)))
        return
    i = integration(st)
    if a.action == 'delivery-correction':
        from al_execution_corrections import apply_correction
        data = loads(Path(a.file).read_bytes(), max_bytes=4194304)
        apply_correction(st, sid, data)
        S.save(sid, st)
        print(canonical({'ok': True, 'sequence': i['sequence']}))
        return
    from al_rework_recovery_contract import guard
    guard(st,implementation=True)
    if st['status'] != 'RUNNING':
        refuse('execution reporting requires a running run')
    data = loads(Path(a.file).read_bytes()) if getattr(a, 'file', None) else None
    if a.action in {'graph-update','task-register','agent-register','blocker','agent-update','task-progress','handoff'}:
        _input(a.action, data)
    if a.action == 'issue-update':
        from al_operational_issues import update
        update(st, data)
    elif a.action == 'task-authored':
        from al_execution_outputs import authored
        authored(st, a.task, data)
    elif a.action == 'graph-update':
        _graph(st, data)
    elif a.action == 'task-register':
        _task(st, data)
    elif a.action == 'agent-register':
        _agent(st, data)
    elif a.action == 'blocker':
        _blocker(st, data)
    elif a.action == 'agent-update':
        row = i['agents'].get(data['id'])
        if not row:
            refuse('unknown agent invocation')
        status = data['status']
        allowed = {'Idle': {'Idle', 'Running', 'Waiting', 'Failed'}, 'Running': {'Running', 'Waiting', 'Blocked', 'Failed', 'Completed'}, 'Waiting': {'Waiting', 'Running', 'Blocked', 'Failed', 'Completed'}, 'Blocked': {'Blocked', 'Waiting', 'Running', 'Failed'}, 'Failed': {'Failed'}, 'Completed': {'Completed'}}
        if status not in allowed[row['status']]:
            refuse('invalid actual agent lifecycle transition')
        if status == 'Running' and row['task']:
            require_task_admission(st, row['task'])
        progress(data.get('progress'))
        for key in ('status', 'activity', 'progress', 'latest_output'):
            if key in data:
                row[key] = data[key]
        if status in {'Completed', 'Failed'}:
            row['ended_at'] = time.time()
        E.queue(st, 'agent.updated', row)
    elif a.action == 'task-progress':
        row = require_task_admission(st, data['id'])
        progress(data.get('progress'))
        row['progress'] = data.get('progress')
        row['activity'] = text(data['activity'], 'activity')
        E.queue(st, 'task.updated', row)
    elif a.action in {'task-admit', 'task-start'}:
        from al_execution_outputs import reopen_stale_completion
        reopened = reopen_stale_completion(st, a.task)
        row = require_task_admission(st, a.task, verify_authority=not reopened)
        from al_new_origin import require_implementation_ready
        require_implementation_ready(st, task_id=a.task, paths=row['files'])
        if a.action == 'task-start' and not any(v['task'] == a.task and v['status'] == 'Running' for v in i['agents'].values()):
            refuse('task start requires actual running assigned agent: start the writer agent,'
                   ' report it with `integration agent-register` (with this --task) and'
                   ' `integration agent-update` status Running, then start the task')
        row['admission'] = {'revision': row['revision'], 'graph_revision': i['graph_revision']}
        row['status'] = 'Running' if a.action == 'task-start' else 'Waiting'
        E.queue_admission(st, row)
    elif a.action == 'task-finish':
        from al_new_origin import require_admitted
        require_admitted(st)
        row = require_task_admission(st, a.task)
        writers = [w for w in st['writers'].values() if w.get('task') == a.task]
        if not writers or any(w['state'] != 'FINISHED' or w.get('outcome') != 'success' for w in writers):
            refuse('task completion needs successful resolved writers')
        from al_ledger import entry_verdict
        relevant = [e for e in st['evidence']['entries'] if any(_overlap(p, q) for p in e['scope'] for q in row['files'])]
        plans = [p for p in st['evidence']['plan'].values() if any(_overlap(pth, q) for pth in p['scope'] for q in row['files'])]
        if not plans or any(not any(e['area'] == p['area'] and entry_verdict(st, e)[0] == 'VALID' and e['status'] == 'PASS' for e in relevant) for p in plans):
            refuse('task completion requires current planned evidence')
        if any(e['status'] == 'RUNNING' or (e.get('interrupted') and not e.get('reconciliation')) for e in relevant):
            refuse('task has unresolved check')
        from al_execution_outputs import completion_binding
        row['completion_binding'] = completion_binding(st, a.task)
        row.update(status='Completed', progress={'completed': 1, 'total': 1, 'unit': 'task'}, completed_at=time.time())
        E.queue(st, 'task.updated', row)
    elif a.action == 'handoff':
        if data['from'] not in i['tasks'] or data['to'] not in i['tasks']:
            refuse('handoff references unknown task')
        if 'contract_ref' in data:
            import al_artifacts as A
            from al_agent_contracts import reference, ref, validate, fingerprint, ContractError
            from al_agent_exchange import specification, reader
            reference(data['contract_ref'])
            output = next((r for r in st.get('agent_outputs', {}).values()
                           if ref(r['artifact']) == data['contract_ref']), None)
            if not output or not output.get('contract'):
                raise ContractError('/required_inputs')
            value = output['contract']
            validate(value, specification=specification(st), resolve=reader(st))
            producer = i['agents'].get(value['context']['producer'])
            if (not producer or producer.get('task') != data['from']
                    or value['context']['subtask'] != data['from']
                    or value['context']['graph_revision'] != i['graph_revision']
                    or value['payload']['record_digest'] != fingerprint(A.read(output['artifact']).decode('utf-8'))):
                raise ContractError('/context', kind=value['kind'])
            data = dict(data, text='Typed authored exchange; independent task admission remains required.')
        else:
            text(data['text'], 'handoff')
        E.queue(st, 'handoff.created', data)
    elif a.action in {'decision', 'revalidate'}:
        import al_execution_decisions as D
        (D.apply_delivery if a.action == 'decision' else D.revalidate)(st, sid, data)
    S.save(sid, st)
    print(canonical({'ok': True, 'sequence': i['sequence']}))


def register(sub):
    p = sub.add_parser('integration').add_subparsers(dest='action', required=True)
    p.add_parser('capabilities').set_defaults(fn=cmd_integration)
    s = p.add_parser('events'); s.add_argument('--after', type=int, default=0); s.add_argument('--limit', type=int, default=100); s.set_defaults(fn=cmd_integration)
    for action in ('task-register', 'agent-register', 'agent-update', 'blocker', 'handoff', 'decision', 'revalidate', 'task-progress', 'graph-update', 'delivery-correction', 'issue-update'):
        s = p.add_parser(action); s.add_argument('--file', required=True); s.set_defaults(fn=cmd_integration)
    for action in ('task-admit', 'task-start', 'task-finish'):
        s = p.add_parser(action); s.add_argument('--task', required=True); s.set_defaults(fn=cmd_integration)

    s = p.add_parser('task-authored'); s.add_argument('--task', required=True); s.add_argument('--file', required=True); s.set_defaults(fn=cmd_integration)
