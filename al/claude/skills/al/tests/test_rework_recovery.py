"""Bounded recovery credits through each host's own runtime: the two acceptance journeys and the
Architect model policy (al_models differs per host), run in both suites.

The host-neutral rules of the same subject (replay, refusals, append-only state, retained-byte
integrity, recovery boundaries) run once, in the Codex suite's test_rework_recovery_rules.py (#36).
"""
import json
from pathlib import Path
import al_proof_json as J
import al_rework_recovery_contract as C
from test_rework import fast,load,started  # noqa: F401 - imported from here by sibling rework modules
from rework_recovery_helpers import decision,exhaust  # noqa: F401


def test_six_returns_two_automatic_grants_then_precise_cap(cli, state_file, tmp_path, run_state):
    run_state("exhausted")
    first=load(state_file);assert first['rework']['total']==2
    for i in (1,2):
        path,_=decision(cli,tmp_path,request_id='decision-'+str(i))
        assert cli('rework-recovery','decide','--file',str(path))[0]==0
        current=load(state_file)
        assert current['rework']['total']==2*i+1
        assert current['rework']['history'][:2]==first['rework']['history']
        assert cli('phase','FINALIZATION')[0]==0
        assert cli('rework','--source','finalization',*fast(cli))[0]==0
        assert cli('phase','FINALIZATION')[0]==0
        assert cli('rework','--source','finalization',*fast(cli))[0]==10
    st=load(state_file)
    assert st['status']=='STOPPED_WITH_BLOCKERS' and st['rework']['total']==6
    assert st['rework_recovery']['automatic_authorizations']==2
    assert st['rework_recovery']['stop']['kind']=='cap'
    assert cli('resume','--checkpoint',st['stopping_checkpoint'])[0]!=0


def test_unavailable_attempt_requires_explicit_recorded_fallback_replacement(cli, state_file, tmp_path, run_state):
    run_state("exhausted");path,old=decision(cli,tmp_path)
    assert cli('model-unavailable',old['model'],'--reason','model is not supported by this provider')[0]==0
    before=state_file().read_bytes()
    assert 'unavailable' in cli('rework-recovery','decide','--file',str(path))[0]
    assert state_file().read_bytes()==before
    code,out,err=cli('rework-recovery','packet','--replace-unavailable-attempt')
    assert code==0,(code,out,err)
    packet=json.loads(out);new=packet['content']['attempt']
    assert new['attempt_id']!=old['attempt_id'] and new['fallback_event_reference']
    assert len(load(state_file)['rework_recovery']['occurrences'][0]['packets'])==2
    assert cli('rework-recovery','decide','--file',str(path))[0]!=0
    path,current=decision(cli,tmp_path,request_id='fallback')
    assert current['model']==new['model']
    assert cli('rework-recovery','decide','--file',str(path))[0]==0


def real_correction(cli,state_file,tmp_path,repo):
    """Exercise actual evidence, independent review and the separate correction cap."""
    from evidence_helpers import plan_and_run_broad,complete_review
    from test_rework import REPRO
    (repo/'svc/fixed').write_text('fixed')
    assert cli('evidence','run','--area','repro','--tier','focused','--scope','svc','--',*REPRO)[0]==0
    assert cli('phase','VERIFICATION')[0]==0
    assert plan_and_run_broad(cli)==0
    def inspected_call(*args):
        if args[:1]==('review-start',):
            # complete_review changes the candidate after a prior rejection; rerun the actual repro on that source.
            assert cli('evidence','run','--area','repro','--tier','focused','--scope','svc','--',*REPRO)[0]==0
        if args and args[0] in {'review-fresh','review-result'} and '--file' in args:
            path=Path(args[args.index('--file')+1]);report=json.loads(path.read_bytes())
            hashes=C.required_hashes(load(state_file))
            # The actual reports explicitly record inspection of every retained decision and receipt.
            for ref in load(state_file)['rework_recovery']['decisions']:
                J.read(ref['report']);J.read(ref['receipt'])
            report['inspected_artifacts']=sorted(set(report['inspected_artifacts'])|hashes)
            path.write_text(json.dumps(report))
        return cli(*args)
    inspected_call.state=cli.state
    complete_review(inspected_call,tmp_path)
    before=load(state_file)['rework']
    assert cli('correction','--route','al-engineer')[0]==0
    assert load(state_file)['rework']==before
    assert cli('phase','FINALIZATION')[0]==0
    (repo/'svc/fixed').unlink()
    assert cli('evidence','run','--area','repro','--tier','focused','--scope','svc','--',*REPRO)[0]==1


def test_genuine_corrections_between_recovered_batches_never_create_credit(cli, state_file, tmp_path, repo, run_state):
    run_state("finalizing")
    for batch in range(3):
        if batch:
            path,_=decision(cli,tmp_path,request_id='recovered-'+str(batch))
            assert cli('rework-recovery','decide','--file',str(path))[0]==0
            assert cli('phase','FINALIZATION')[0]==0
        else:
            assert cli('rework','--source','finalization',*fast(cli))[0]==0
            assert cli('phase','FINALIZATION')[0]==0
        assert cli('rework','--source','finalization',*fast(cli))[0]==0
        assert cli('phase','FINALIZATION')[0]==0
        consumed=load(state_file)['rework']['total']
        real_correction(cli,state_file,tmp_path,repo)
        assert load(state_file)['rework']['total']==consumed==2*(batch+1)
        assert cli('rework','--source','finalization',*fast(cli))[0]==10
    st=load(state_file)
    assert st['correction_iteration']==3 and st['rework']['total']==6
    assert st['rework_recovery']['automatic_authorizations']==2
    assert st['status']=='STOPPED_WITH_BLOCKERS'


def test_no_approved_model_stops_with_precise_checkpoint_and_no_budget_authority(cli,state_file,tmp_path, run_state):
    import al_models as Models
    run_state("exhausted");decision(cli,tmp_path)
    primary=Models.POLICY['al-architect']['primary']['model']
    fallback=Models.POLICY['al-architect']['fallback']['model']
    assert cli('model-unavailable',primary,'--reason','provider does not support this model')[0]==0
    assert cli('rework-recovery','packet','--replace-unavailable-attempt')[0]==0
    assert cli('model-unavailable',fallback,'--reason','provider does not support this model')[0]==4
    st=load(state_file);r=st['rework_recovery']
    assert st['status']=='STOPPED_WITH_BLOCKERS' and r['pending'] is None
    assert r['stop']['kind']=='model' and r['stop']['checkpoint_id']==st['stopping_checkpoint']
    assert r['automatic_authorizations']==0 and st['rework']['total']==2
    assert J.read(st['checkpoints'][-1])['reason']==st['stop_reason']
    from al_recovery_subjects import issues
    guidance=issues(st)
    assert guidance[0]['code']=='REWORK_MODEL_BLOCKED'
    assert guidance[0]['recovery']['required_input']['kind']=='approved-model-availability'
