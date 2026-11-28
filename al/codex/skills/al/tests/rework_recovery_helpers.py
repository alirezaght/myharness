"""Shared rework-recovery request builders (test_rework_recovery and the Codex-only rules file)."""
import json
import al_proof_json as J
from test_rework import fast


def exhaust(cli):
    for _ in range(2):
        assert cli('rework','--source','finalization',*fast(cli))[0]==0
        assert cli('phase','FINALIZATION')[0]==0
    assert cli('rework','--source','finalization',*fast(cli))[0]==10


def decision(cli,tmp_path,*,request_id='decision-1',decision='allow',basis='revised-diagnosis'):
    code,out,err=cli('rework-recovery','packet')
    assert code==0,(code,out,err)
    packet=json.loads(out);v=packet['content'];attempt=v['attempt']
    red=next(e for e in reversed(v['evidence']['entries']) if e['status']=='FAIL')
    d={'schema_version':1,'kind':'rework-recovery-decision-v1','request_id':request_id,
       'occurrence_id':v['occurrence_id'],'binding':v['binding'],'packet_hash':packet['packet']['sha256'],
       **{k:attempt[k] for k in ('attempt_id','model','effort','policy_digest')},'invocation_id':'architect-'+request_id,
       'decision':decision,'basis':basis,'rationale':'Inspect the recorded red command and isolate the remaining defect.',
       'next_action':'Implement source-backed repair '+request_id,'remaining_criteria':v['task_package']['criteria'],
       'inspected_artifacts':[packet['packet']['sha256'],J.digest(attempt)],
       'evidence':[{'id':red['id'],'entry_hash':J.digest(red),'claim':'historical-red'}]}
    path=tmp_path/(request_id+'.json');path.write_text(json.dumps(d));return path,d
