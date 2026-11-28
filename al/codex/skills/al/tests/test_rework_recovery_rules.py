"""Host-neutral rework-recovery rules: exact replay, refusals that never consume or mutate,
append-only authority, retained-byte integrity and the current-run recovery boundary.

These exercise only shared scripts through the host-adapter fixtures, so they run once, in the
Codex suite (#36). The acceptance journeys and the Architect model-policy cases, which depend on
each host's al_models, stay in test_rework_recovery.py in both suites.
"""
import copy
import json
from pathlib import Path
import pytest
import al_proof_json as J
import al_rework_recovery_contract as C
from test_rework import fast,load
from rework_recovery_helpers import decision,exhaust


def test_decision_replay_is_nonmutating_and_changed_request_refuses(cli, state_file, tmp_path, run_state):
    run_state("exhausted");path,data=decision(cli,tmp_path)
    code,out,_=cli('rework-recovery','decide','--file',str(path));assert code==0
    before=state_file().read_bytes()
    assert cli('rework-recovery','decide','--file',str(path))[:2]==(0,out)
    assert state_file().read_bytes()==before
    data['next_action']='changed';path.write_text(json.dumps(data))
    assert 'altered content' in cli('rework-recovery','decide','--file',str(path))[0]
    assert state_file().read_bytes()==before


INVALID_DECISIONS={
    'no-progress':(lambda d:d.update(basis='try-again'),'no-progress recovery refused'),
    'foreign':(lambda d:d['evidence'][0].update(entry_hash='f'*64),'foreign/stale recovery evidence'),
    'stale':(lambda d:d['binding'].update(candidate_hash='f'*64),'decision occurrence/packet mismatch'),
    'attempt':(lambda d:d.update(attempt_id='foreign'),'decision attempt provenance mismatch'),
    'empty':(lambda d:d.update(next_action=''),'missing bounded next action'),
}


def test_invalid_authorization_never_consumes_or_mutates(cli, state_file, tmp_path, run_state):
    # Each refusal leaves the run byte-identical, so the cases share one exhausted run; the
    # unmutated decision is then accepted on that same run, so the harness cannot pass vacuously.
    run_state("exhausted");path,data=decision(cli,tmp_path)
    before=state_file().read_bytes()
    for name,(mutate,reason) in INVALID_DECISIONS.items():
        changed=copy.deepcopy(data);mutate(changed)
        case=tmp_path/(name+'.json');case.write_text(json.dumps(changed))
        assert cli('rework-recovery','decide','--file',str(case))[0]=='al_state: '+reason,name
        assert state_file().read_bytes()==before,name
    assert cli('rework-recovery','decide','--file',str(path))[0]==0
    assert load(state_file)['rework']['total']==3


def test_active_writer_never_consumes_recovery_credit(cli, state_file, tmp_path, run_state):
    run_state("exhausted");path,data=decision(cli,tmp_path)
    # Ordinary writing continues, but an active writer cannot consume bounded credits.
    assert cli('writer','start','--id','ordinary-repair','--role','al-engineer','--files','svc/app.py')[0]==0
    before=state_file().read_bytes()
    assert cli('rework-recovery','decide','--file',str(path))[0]!=0
    assert state_file().read_bytes()==before


def test_decline_and_explicit_two_credit_continuation_are_idempotent(cli, state_file, tmp_path, run_state):
    run_state("exhausted")
    path,_=decision(cli,tmp_path,decision='decline',basis='no-useful-next-step')
    assert cli('rework-recovery','decide','--file',str(path))[0]==0
    st=load(state_file);assert st['status']=='STOPPED_WITH_BLOCKERS'
    bound=C.binding(st)
    auth={'schema_version':1,'kind':'explicit-user-continuation-v1','request_id':'user-1','binding':bound,
          'message':'Continue with one bounded two-return batch.','provenance':'Explicit user message, test conversation turn 1.'}
    authfile=tmp_path/'user-message.json';authfile.write_text(json.dumps(auth))
    code,out,_=cli('artifact','record','--file',str(authfile),'--kind','user-authorization')
    assert code==0,(code,out)
    ref=json.loads(out)
    # artifact record may wrap its immutable reference in an envelope.
    if 'artifact' in ref:ref=ref['artifact']
    request={'schema_version':1,'kind':'rework-recovery-continuation-v1','request_id':'user-1',
             'checkpoint_id':st['stopping_checkpoint'],'binding':bound,'user_authorization':ref,
             'next_action':'Repair the diagnosed in-scope defect.','grant_size':2}
    path=tmp_path/'continue.json';path.write_text(json.dumps(request))
    code,out,err=cli('rework-recovery','continue','--file',str(path));assert code==0,(code,out,err)
    current=load(state_file);assert current['rework']['total']==2 and current['rework']['used']==0
    assert current['rework_recovery']['automatic_authorizations']==0
    before=state_file().read_bytes()
    assert cli('rework-recovery','continue','--file',str(path))[:2]==(0,out)
    assert state_file().read_bytes()==before


AUTHORITY_REWRITES={
    'rollback':(lambda st:st['rework'].update(total=0),'recovery consumption counters mismatch'),
    'grant':(lambda st:st['rework_recovery']['grants'][0].update(limit=3),'recovery history is append-only'),
    'boolean':(lambda st:st['rework_recovery'].update(automatic_authorizations=False),'invalid recovery automatic count'),
    'remove':(lambda st:st.pop('rework_recovery'),'recovery capability cannot be removed'),
    'history':(lambda st:st['rework']['history'][0].update(label='rewritten'),'rework consumption is immutable'),
}


def test_append_only_state_refuses_authority_rewrites(cli, state_file, tmp_path, run_state):
    run_state("finalizing")
    assert cli('rework','--source','finalization',*fast(cli))[0]==0
    before=load(state_file)
    C.prepare_save(copy.deepcopy(before),before)  # the unchanged save is accepted
    for name,(mutate,reason) in AUTHORITY_REWRITES.items():
        after=copy.deepcopy(before);mutate(after)
        with pytest.raises(SystemExit) as refused:C.prepare_save(after,before)
        assert str(refused.value)=='al_state: '+reason,name


@pytest.mark.parametrize('point',['before-replace','after-replace'])
def test_interrupted_decision_commit_has_no_partial_credit_and_replays(cli,state_file,tmp_path,monkeypatch,point, run_state):
    import al_rework_recovery as Recovery
    run_state("exhausted");path,_=decision(cli,tmp_path)
    before=state_file().read_bytes();real=Recovery.Store.save
    def interrupted(sid,st):
        if point=='after-replace':real(sid,st)
        raise SystemExit('simulated lost response')
    with monkeypatch.context() as patch:
        patch.setattr(Recovery.Store,'save',interrupted)
        assert cli('rework-recovery','decide','--file',str(path))[0]=='simulated lost response'
    if point=='before-replace':assert state_file().read_bytes()==before
    else:
        st=load(state_file)
        assert st['rework']['total']==3 and len(st['rework_recovery']['decisions'])==1
    assert cli('rework-recovery','decide','--file',str(path))[0]==0
    st=load(state_file)
    assert st['rework']['total']==3 and st['rework_recovery']['automatic_authorizations']==1
    assert len(st['rework_recovery']['decisions'])==1


@pytest.mark.parametrize('operation',['packet','decide'])
def test_unresolved_operations_refuse_recovery_without_mutation(cli,state_file,tmp_path,monkeypatch,operation, run_state):
    import al_rework_recovery as Recovery
    run_state("exhausted");path,_=decision(cli,tmp_path)
    before=state_file().read_bytes()
    monkeypatch.setattr(Recovery,'operation_gaps',lambda st:['unresolved recorded check E1'])
    args=['rework-recovery',operation]
    if operation=='decide':args+=['--file',str(path)]
    assert 'reconciled operations' in cli(*args)[0]
    assert state_file().read_bytes()==before


def test_factual_review_packet_rejects_missing_changed_or_extra_lineage(cli,state_file,tmp_path,repo,run_state):
    import al_review_behavior as Behavior
    import al_rework_recovery_contract as Contract
    from evidence_helpers import plan_and_run_broad
    from launcher_context import observe_behavior
    from test_rework import REPRO
    # A real fresh review packet issued through the public commands (complete_review's prefix).
    run_state("finalizing")
    (repo/'svc/fixed').write_text('fixed')
    assert cli('evidence','run','--area','repro','--tier','focused','--scope','svc','--',*REPRO)[0]==0
    assert cli('phase','VERIFICATION')[0]==0
    assert plan_and_run_broad(cli)==0
    assert cli('gates','run','--stage','candidate')[0]==0
    observe_behavior(cli,directory=tmp_path)
    assert cli('review-start')[0]==0
    assert cli('review-packet','--stage','fresh')[0]==0
    st=load(state_file);packet=J.read(st['review']['packets']['fresh'])
    assert packet['rework_recovery_lineage']==Contract.lineage(st)
    def producer_input():
        # Exactly the producer's pre-Behavior.packet input, without snapshotting a forged packet.
        data={k:copy.deepcopy(packet[k]) for k in ('attempt','schema_version','review_id','stage','candidate_hash','task_hash','task_package','amendments','candidate','evidence','gates','rework_recovery_lineage')}
        data['amendments']=st['amendments'];data['escapes']=[]
        # The fresh producer also passes the reserved finding ids and the unverified checks.
        data.update({k:copy.deepcopy(packet[k]) for k in ('reserved_finding_ids','unverified') if k in packet})
        return data
    before=state_file().read_bytes()
    assert Behavior.packet(st,producer_input())['rework_recovery_lineage']==Contract.lineage(st)
    missing=producer_input();missing.pop('rework_recovery_lineage')
    changed=producer_input();changed['rework_recovery_lineage']['automatic_authorizations']=99
    extra=producer_input();extra['implementer_summary']='unrelated input must remain forbidden'
    for name,data,reason in (('missing',missing,'recovery lineage missing or changed'),
                             ('changed',changed,'recovery lineage missing or changed'),
                             ('extra',extra,'fresh review context contains unsupported inputs')):
        with pytest.raises(SystemExit,match=reason):Behavior.packet(st,data)
    assert state_file().read_bytes()==before


def test_corrupt_retained_bytes_refuse_without_grant(cli, state_file, tmp_path, run_state):
    # Each retained artifact is corrupted alone and restored, so every refusal names its own
    # artifact and the restored run reads cleanly again (the unmutated control).
    run_state("exhausted");path,_=decision(cli,tmp_path)
    def refused(ref,kind):
        stored=Path(ref['stored_path']);raw=stored.read_bytes();stored.write_bytes(b'corrupt')
        before=state_file().read_bytes()
        assert cli('show')[0]=='al_state: immutable artifact was altered: '+kind
        assert state_file().read_bytes()==before
        stored.write_bytes(raw)
        assert cli('show')[0]==0
    o=load(state_file)['rework_recovery']['occurrences'][0]
    refused(o['packets'][0]['packet'],'rework-recovery-packet')
    refused(o['checkpoint'],'checkpoint')
    assert cli('rework-recovery','decide','--file',str(path))[0]==0
    row=load(state_file)['rework_recovery']['decisions'][0]
    refused(row['receipt'],'rework-recovery-receipt')
    refused(row['report'],'rework-recovery-decision')


def test_current_success_requires_current_prerequisite_currency(cli,state_file,tmp_path,repo, run_state):
    from test_rework import REPRO
    run_state("finalizing")
    assert cli('evidence','plan','--area','support','--tier','focused','--scope','web','--',__import__('sys').executable,'-c',"print('1 passed')")[0]==0
    assert cli('evidence','run','--area','support')[0]==0
    assert cli('evidence','run','--area','green','--tier','focused','--scope','svc','--needs','support','--',__import__('sys').executable,'-c',"print('1 passed')")[0]==0
    exhaust(cli);path,data=decision(cli,tmp_path)
    st=load(state_file);green=next(e for e in st['evidence']['entries'] if e['area']=='green')
    data['evidence']=[{'id':green['id'],'entry_hash':J.digest(green),'claim':'current-success'}]
    (repo/'web/app.js').write_text('changed prerequisite')
    # Candidate drift also refuses; bind the unit seam to prove the stricter prerequisite check independently.
    import al_rework_recovery as Recovery
    with pytest.raises(SystemExit,match='VALID PASS'):Recovery.evidence(st,data['evidence'])


@pytest.mark.parametrize('mutation',['extra','version','counter','pending','disposition'])
def test_nested_state_contract_fails_closed(cli, state_file, tmp_path, mutation, run_state):
    run_state("exhausted");st=load(state_file)
    if mutation=='extra':st['rework_recovery']['grants'][0]['extra']=True
    elif mutation=='version':st['rework_recovery']['schema_version']=True
    elif mutation=='counter':st['rework']['history'][0]['n']=True
    elif mutation=='pending':st['rework_recovery']['pending']='foreign'
    else:st['rework_recovery']['occurrences'][0]['dispositions']=[{'kind':'cap'}]
    with pytest.raises(SystemExit):C.validate(st)


def test_an_unchanged_approach_requires_new_supporting_evidence(cli, state_file, tmp_path, run_state):
    run_state("exhausted");path,first=decision(cli,tmp_path,request_id='first')
    assert cli('rework-recovery','decide','--file',str(path))[0]==0
    assert cli('phase','FINALIZATION')[0]==0
    assert cli('rework','--source','finalization',*fast(cli))[0]==0
    assert cli('phase','FINALIZATION')[0]==0
    assert cli('rework','--source','finalization',*fast(cli))[0]==10
    path,second=decision(cli,tmp_path,request_id='second')
    second['next_action']=first['next_action'];path.write_text(json.dumps(second));before=state_file().read_bytes()
    assert 'without new evidence' in cli('rework-recovery','decide','--file',str(path))[0]
    assert state_file().read_bytes()==before


def test_pending_request_replay_is_exact_and_candidate_drift_refuses(cli, state_file, tmp_path, repo, run_state):
    run_state("exhausted");before=state_file().read_bytes()
    assert cli('rework','--source','finalization',*fast(cli))[0]==10
    assert state_file().read_bytes()==before
    (repo/'svc/app.py').write_text('changed source')
    assert 'stale recovery' in cli('rework','--source','finalization',*fast(cli))[0]
    assert state_file().read_bytes()==before


def test_boolean_attempt_schema_cannot_authorize(cli,state_file,tmp_path, run_state):
    import al_rework_recovery_attempts as Attempts
    run_state("exhausted");decision(cli,tmp_path)
    st=load(state_file);o=st['rework_recovery']['occurrences'][0]
    value=J.read(o['packets'][0]['attempt']);value['schema_version']=True
    ref=J.snapshot(st['session_id'],value,'malformed-recovery-attempt')
    with pytest.raises(SystemExit):Attempts.validate(st,ref,o['binding'])


def test_save_cannot_forge_a_repro_resolution_without_recorded_red(cli,state_file,tmp_path, run_state):
    from test_rework import flags
    run_state("finalizing")
    assert cli('rework','--source','finalization',*flags(cli,cause_demonstrated='no',repro=''))[0]==12
    before=load(state_file);after=copy.deepcopy(before)
    ref=J.snapshot(before['session_id'],{'explanation':'supporting resolution bytes'},'rework-resolution')
    after['rework']['history'][0].update(repro='E99999',resolution={'reason':'diagnosed','artifact':ref})
    with pytest.raises(SystemExit,match='recorded red evidence'):C.prepare_save(after,before)


@pytest.mark.parametrize('command',[('show',),('rework','--source','finalization')])
def test_current_managed_load_refuses_deleted_capability_without_mutation(cli,state_file,tmp_path,command, run_state):
    from test_rework import without_repro
    run_state("finalizing");st=load(state_file);st.pop('rework_recovery')
    raw=json.dumps(st).encode();state_file().write_bytes(raw)
    arguments=list(command)
    if command[0]=='rework':arguments+=without_repro()
    result=cli(*arguments)[0]
    assert result!=0 and 'recovery' in str(result)
    assert state_file().read_bytes()==raw


@pytest.mark.parametrize('field',['session_id','run_id','runtime_origin','identity'])
def test_current_recovery_boundary_refuses_foreign_protected_identity(cli,state_file,tmp_path,monkeypatch,field, run_state):
    from types import SimpleNamespace
    import al_new_origin as Origin
    run_state("finalizing");st=load(state_file)
    protected={key:st['runtime_origin'][key] for key in ('kind','schema_version','run_id','publication_transaction','pin','initialization')}
    if protected['schema_version']==2:
        protected.update({key:st['runtime_origin'][key] for key in ('runtime_layout','runtime_directory')})
    protected.update(session_id=st['session_id'],repository_identity={key:st['identity'][key] for key in ('root','git_dir','common_dir')})
    foreign=copy.deepcopy(st)
    if field in {'session_id','run_id'}:foreign[field]='foreign'
    elif field=='runtime_origin':foreign[field]['publication_transaction']='f'*64
    else:foreign[field]['root']='/foreign'
    monkeypatch.setattr(Origin,'context',lambda:SimpleNamespace(transaction=protected))
    before=state_file().read_bytes()
    with pytest.raises(SystemExit,match='protected issuer'):C.require_current(foreign)
    assert state_file().read_bytes()==before


def test_schema_only_historical_inspection_does_not_require_current_capability(cli,state_file,tmp_path, run_state):
    from al_schema import validate_state
    run_state("finalizing");st=load(state_file);st.pop('rework_recovery')
    # This is the generic historical validation seam, not a claim that a deleted current run is old.
    validate_state(st)
    assert 'rework_recovery' not in st


def test_scoped_readonly_legacy_inspection_never_grants_recovery(monkeypatch,tmp_path):
    import sys
    from types import SimpleNamespace
    st={'identity':{'root':str(tmp_path)},'session_id':'old-session','run_id':'old-run'}
    descriptor={'repository':str(tmp_path),'session_id':'old-session','run_id':'old-run'}
    validator=SimpleNamespace(legacy_readonly=descriptor,readonly=SimpleNamespace(enabled=True))
    monkeypatch.delitem(sys.modules,'_al_run_pin_context',raising=False)
    monkeypatch.setitem(sys.modules,'_al_validator_context',validator)
    assert C.require_current(st) is None
    with pytest.raises(SystemExit,match='lacks rework recovery capability'):C.require(st)
    for altered in (dict(st,run_id='foreign'),dict(st,proof_admission={})):
        with pytest.raises(SystemExit,match='protected managed'):C.require_current(altered)
    validator.readonly.enabled=False
    with pytest.raises(SystemExit,match='protected managed'):C.require_current(st)
