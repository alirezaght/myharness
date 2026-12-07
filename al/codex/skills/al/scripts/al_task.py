"""Frozen accepted task packages and explicit user amendments."""
import json
import re
import time
from pathlib import Path
import al_artifacts as A
import al_proof_json as J
import al_store
from al_schema import refuse, valid_id

def substantive(text):
    return isinstance(text,str) and len(text.strip()) >= 20 and not re.fullmatch(r'(yes|ok|okay|approve|approved|do that)[.! ]*',text.strip(),re.I)

def package(sid,a):
    if a.package_file:
        raw=Path(a.package_file).read_bytes(); data=json.loads(raw)
        required=('original_request','accepted_spec','acceptance','constraints','ticket','criteria','invariants')
        if any(k not in data for k in required): refuse('task package lacks required provenance fields')
        if not substantive(data['accepted_spec']) or not isinstance(data['original_request'],str) or not data['original_request'].strip(): refuse('materially missing accepted task package')
        if not isinstance(data['acceptance'],dict) or not data['acceptance'].get('source') or not data['acceptance'].get('text'): refuse('acceptance requires text and source')
        if not isinstance(data['constraints'],list) or any(not isinstance(x,str) for x in data['constraints']): refuse('constraints must be supplied text entries')
        if not isinstance(data['ticket'],dict) or type(data['ticket'].get('present')) is not bool: refuse('ticket must explicitly record presence/absence')
        if data['ticket']['present'] and not data['ticket'].get('content'): refuse('present ticket needs supplied content: set ticket.content to the ticket text '
                                                                                                     '(see reference/schemas/task-package.json)')
        source=a.package_file
    else:
        text=Path(a.spec_file).read_text() if a.spec_file else a.spec
        if not substantive(text): refuse('assent alone needs --package-file with the accepted proposal')
        ids=re.findall(r'\bAC-\d+\b',text)
        data={'original_request':text,'accepted_spec':text,'acceptance':{'text':'substantive legacy specification','source':'CLI --spec-file' if a.spec_file else 'CLI --spec'},
              'constraints':[],'ticket':{'present':False,'reason':'not supplied'},'criteria':list(dict.fromkeys(ids)) or ['AC-01'],'invariants':[]}
        raw=json.dumps(data,sort_keys=True).encode(); source=a.spec_file or 'CLI --spec'
    for key in ('criteria','invariants'):
        if not isinstance(data[key],list) or any(not isinstance(i,str) or not i for i in data[key]) or len(data[key])!=len(set(data[key])): refuse('invalid '+key+' IDs')
    if not data['criteria']: refuse('task package needs stable criteria IDs')
    return data,A.snapshot_bytes(sid,raw,'task-package',source)

def revision_hashes(st):
    # require_analysis reads and authenticates the task package even for a legacy run.
    from al_agent_exchange import require_analysis
    require_analysis(st)
    amendments=[];hashes=[]
    def current():return A.digest(json.dumps({'original':st['task_package']['sha256'],'amendments':amendments},sort_keys=True).encode())
    hashes.append(current())
    for amendment in st['amendments']:
        data=A.read_json(amendment['artifact'])
        if not isinstance(data,dict) or any(data.get(k)!=amendment.get(k) for k in ('id','text','source','affected_criteria')):refuse('amendment artifact provenance mismatch')
        if amendment.get('scoped') and any(data.get(k) != amendment.get(k) for k in ('scoped','affected_tasks','base_revision','delivery_hash','registry')): refuse('scoped amendment provenance mismatch')
        amendments.append(amendment['artifact']['sha256']);hashes.append(current())
    return hashes


def task_hash(st):
    if "proof_admission" in st:
        from al_verification_authority import document_binding
        return document_binding(st)["hash"]
    return revision_hashes(st)[-1]

def cmd_amend(a,sid):
    st=al_store.load(sid)
    if st['status']!='RUNNING': refuse('resume before amendment')
    if 'integration' in st: refuse('harness-bound amendments require an acknowledged scoped developer decision')
    raw=Path(a.file).read_bytes();data=J.loads(raw)
    if not isinstance(data,dict):refuse('amendment must be an object')
    if not valid_id(data.get('id')) or any(x['id']==data['id'] for x in st['amendments']): refuse('invalid/duplicate amendment ID')
    if not substantive(data.get('text')) or not data.get('source'): refuse('amendment needs substantive user text and source')
    from al_requirement_bindings import registry,criterion_additions
    criteria=[entry['id'] for entry in registry(st,'criteria')]
    criterion_additions(data,criteria)
    affected=data.get('affected_criteria')
    if affected is not None and (not isinstance(affected,list) or any(x not in criteria for x in affected)): refuse('unknown affected criterion')
    from al_gate_recovery import amendment_binding,amend
    recovery=amendment_binding(st) if 'gate_recovery' in st else None
    data.update(at=time.time(),artifact=A.snapshot_bytes(sid,raw,'user-amendment',a.file))
    st['amendments'].append(data)
    from al_agent_exchange import refresh_analysis
    refresh_analysis(st)
    st['review']=None; st['review_status']=None
    st['evidence']['invalidated_at']=time.time()
    al_store.set_phase(st,'PLANNING'); st['spec_status']=None
    if recovery:amend(st,sid,data,recovery)
    al_store.save(sid,st)
    print('AL · amendment recorded: '+data['id'])
    print('Specification gate reset; rerun spec-gate SPEC_READY after checking the amendment.')
    print('Classification is retained. Planning proof and verification must be revalidated for this revision.')

def cmd_conflict(a,sid):
    st=al_store.load(sid)
    if st['phase']!='PLAN_CONFLICT' or not a.reason.strip(): refuse('resolution requires PLAN_CONFLICT and Architect rationale')
    if not Path(a.file).read_bytes().strip():refuse('conflict resolution artifact must be nonempty')
    st['conflict_resolution']={'role':'al-architect','reason':a.reason,'artifact':A.snapshot_artifact(sid,Path(a.file),'conflict-resolution'),'occurrence':len(st['phase_occurrences'])-1}
    al_store.save(sid,st)

def register(sub):
    children=sub.add_parser('task').add_subparsers(dest='action',required=True)
    p=children.add_parser('amend')
    p.add_argument('--file',required=True); p.set_defaults(fn=cmd_amend)
    from al_task_editorial import cmd_editorial
    p=children.add_parser('editorial'); p.add_argument('--file',required=True); p.set_defaults(fn=cmd_editorial)
    from al_task_reconciliation import cmd_reconcile
    p=children.add_parser('reconcile-attribution'); p.add_argument('--file',required=True); p.set_defaults(fn=cmd_reconcile)
    p=sub.add_parser('conflict-resolved'); p.add_argument('--file',required=True); p.add_argument('--reason',required=True); p.set_defaults(fn=cmd_conflict)
