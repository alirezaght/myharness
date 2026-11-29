"""State-bound complete writer prompts; generation is not dispatch or evidence."""
import json
import shlex
import sys
from pathlib import Path

import al_store
from al_artifacts import digest, snapshot_bytes
from al_schema import refuse

BEGIN = '<!-- AL MANAGED WRITER EVIDENCE BEGIN -->'
END = '<!-- AL MANAGED WRITER EVIDENCE END -->'


def evidence_block(st, sid, writer_id, areas):
    writer = st['writers'][writer_id]
    platform = Path(__file__).resolve().parents[3].name
    prefix = ['alctl', 'run', '--repository', st['identity']['root'], '--platform',
              platform, '--session', sid, '--existing-run', '--']
    lines = [BEGIN, 'EVIDENCE — authoritative writer bindings',
             'Writer: ' + writer_id + ' · role: ' + writer['role'] + ' · phase: ' + writer['phase'],
             'Ownership: ' + json.dumps(writer['files']),
             'Repository: ' + st['identity']['root'], 'Platform: ' + platform, 'AL session: ' + sid, 'AL run: ' + st['run_id'],
             'Run every reported check through the ledger; never run bare checks and claim evidence.',
             'Native launcher commands (run from the repository root):']
    for area in areas:
        spec = st['evidence']['plan'][area]
        if spec.get('recipe_context'):
            lines += ['Supervisor-only prepared check: ' + area + '; request the Supervisor to run this broad default.']
            continue
        if spec.get('recipe'):
            lines += ['Named managed recipe: ' + spec['recipe']['name'] + ' (independent partition evidence; CI obligations unchanged)']
        lines += ['Area ' + area + ': tier=' + spec['tier'] + '; preflight=' +
                  str(spec.get('preflight') or 'none') + '; needs=' + json.dumps(spec.get('needs') or []),
                  shlex.join(prefix + ['evidence', 'run', '--writer', writer_id, '--area', area])]
    if platform == 'codex':
        lines += [
            'Codex permission recovery: the protected launcher writes user-level registry/run locks as well as checkout files.',
            'If the host denies access before a check starts, retain this exact command, session, writer and runtime pin. '
            'Where available, request exec_command sandbox_permissions=require_escalated through normal host approval review.',
            'Honor a rejected request; do not change the runtime or bypass the guard. '
            'Keep any INFRA result and establish owned-process settlement before retrying. '
            'This is host permission recovery, not a new specification approval.',
        ]
    if 'integration' in st:
        lines += ['Harness tool route: use al_command; the controller binds the worker to its own writer.']
        lines += ['al_command ' + json.dumps(['evidence', 'run', '--area', area]) for area in areas if not st['evidence']['plan'][area].get('recipe_context')]
    lines += ['Report the ledger\'s actual E<n> · area → PASS | FAIL | EMPTY | INFRA and counts, or NOT RUN with a reason.',
              'Register any additional evidence area before regenerating this handoff. Generation runs no checks.',
              'This receipt records generation, not host delivery. Regenerate after relevant plan, writer, or phase changes.', END]
    return '\n'.join(lines)


def cmd_handoff(a, sid):
    st = al_store.load(sid)
    writer = st['writers'].get(a.id)
    if st['status'] != 'RUNNING': refuse('handoff requires a running run')
    if not writer or writer['state'] != 'ACTIVE' or writer['role'] not in {'al-engineer', 'al-builder'}:
        refuse('handoff requires an active Engineer or Builder writer')
    if writer['phase'] != st['phase']: refuse('handoff writer phase does not match current phase')
    try:
        body = Path(a.body_file).read_bytes().decode('utf-8')
    except (OSError, UnicodeError):
        refuse('handoff body must be a readable UTF-8 file')
    if not body.strip(): refuse('handoff body must be nonempty')
    if BEGIN in body or END in body: refuse('handoff body contains a managed evidence block')
    plan = st['evidence']['plan']
    areas = sorted(set(a.area if a.area is not None else plan))
    if not areas:
        # Name the registration that unblocks it, with this writer's own files as the scope (#184).
        scope=','.join(writer.get('files') or ['<paths>'])
        refuse('handoff requires registered evidence areas; register the check this writer must pass first: '
               '`evidence plan --area <name> --tier broad --scope '+scope+' -- <test command>`'
               ' (paths the writer will create are accepted), then generate the handoff again')
    if any(area not in plan for area in areas): refuse('handoff names an unknown evidence area')
    # Repository brief (#30): reached units, consumers, gates and gaps, so the writer does not
    # rediscover them by hand. It never refuses; missing facts are named.
    import al_brief
    brief = al_brief.render(al_brief.brief(st, writer.get('files') or None))
    import al_comms
    records = al_comms.render_records(al_comms.records_since(st, exclude_writer=a.id))
    import al_light
    knowledge = al_light.knowledge_block(st)  # the light route's reserved knowledge slot (#184, #57)
    prompt = body + '\n\n' + brief + ('\n\n' + records if records else '') + ('\n\n' + knowledge if knowledge else '') + '\n\n' + evidence_block(st, sid, a.id, areas) + '\n'
    raw = prompt.encode('utf-8')
    plan_digest = digest(json.dumps({area: plan[area] for area in areas}, sort_keys=True,
                                  separators=(',', ':')).encode('utf-8'))
    artifact = snapshot_bytes(sid, raw, 'writer-handoff', a.body_file)
    receipt = {'artifact': artifact, 'areas': areas, 'plan_digest': plan_digest}
    from al_agent_exchange import produce
    import al_agent_contracts as C
    dependency_inputs = []
    for dep, record in C.dependency_records(st, writer.get('task')).items():
        reference = snapshot_bytes(sid, json.dumps(record, sort_keys=True, separators=(',', ':')).encode(),
                                   'dependency-receipt-v1', 'admitted dependency ' + dep)
        st.setdefault('recorded_artifacts', []).append(reference)
        dependency_inputs.append({'reference': C.ref(reference), 'purpose': 'dependency:' + dep, 'required': True})
    receipt['contract'] = produce(st, 'task-assignment', a.id, receipt, producer=writer.get('agent') or a.id,
                                  task=writer.get('task'), refs=[{'reference': C.ref(artifact), 'purpose': 'current assignment prompt', 'required': True}, *dependency_inputs], outputs=[{'name': 'implementation-result', 'kind': 'implementation-result'}])
    writer.setdefault('handoffs', []).append(receipt)
    import al_agents
    if getattr(a, 'agent_id', None):
        al_agents.record(st, writer['role'], a.agent_id, writer=a.id, purpose='handoff', fresh_reason=getattr(a, 'fresh_reason', None))
    al_store.save(sid, st)
    sys.stdout.write(prompt)
    # Warm by default (#30): a follow-up for this role goes to the recorded agent instance.
    al_agents.note(st, writer['role'])
