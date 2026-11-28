"""Final-batch safety proofs and complete successful public routes."""
import json
import copy
import subprocess
import sys
from pathlib import Path
import pytest
import al_artifacts as A
import al_gates as G
import al_parallel
import al_review_history as H
import al_shell
import al_traceability as T
from hook_regression_helpers import invoke,report_data
from batch5_helpers import state,comparison
from batch6_helpers import pause,replanned_approval,conflict,ruled as ruled_from_seed
from batch6_states import derived_state,ruled_after_begin,gated_after_begin,compare_issued_after_begin


def ruled(cli,repo,tmp_path,run_state):
    """`batch6_helpers.ruled` from the prebuilt `verified` run."""
    return derived_state(run_state,'b6-ruled','verified',lambda:ruled_after_begin(cli,tmp_path,repo))


def gated(cli,repo,tmp_path,run_state):
    """`batch6_helpers.gated` from the prebuilt `verified` run."""
    argv=[sys.executable,'-c',"print('gate passed')"]
    return derived_state(run_state,'b6-gated','verified',lambda:gated_after_begin(cli,tmp_path,repo,argv))


@pytest.mark.parametrize('route',['retry'])
def test_changed_rules_replan_then_complete_fresh_approval(cli,repo,tmp_path,state_file,route,run_state):
    ruled(cli,repo,tmp_path,run_state);old=state(cli)['gate_manifests'][-1]
    if route=='resume':checkpoint=pause(cli,tmp_path)
    else:invoke(cli,'agent-failed','al-engineer','--reason','transient','--retry-safe','yes')
    # A new rule source outside the planned paths needs the Architect's replacement plan.
    (repo/'AGENTS.md').write_text('Revised repository instructions.\n')
    if route=='resume':invoke(cli,'resume','--checkpoint',checkpoint)
    else:invoke(cli,'retry','al-engineer','--reason','reconcile changed rules')
    s=state(cli);assert s['recovery_replans'][-1]['superseded']==old and old in s['gate_manifests']
    assert s['evidence']['invalidated_at'] and not s['phase_occurrences'][-1]['completed']
    replanned_approval(cli,tmp_path,repo);assert state(cli)['status']=='APPROVED'


def test_new_unplanned_units_require_planning(cli,repo,tmp_path,run_state):
    ruled(cli,repo,tmp_path,run_state);checkpoint=pause(cli,tmp_path)
    (repo/'apps/new').mkdir(parents=True);(repo/'apps/new/a.ts').write_text('server data')
    invoke(cli,'resume','--checkpoint',checkpoint)
    assert state(cli)['phase']=='PLANNING' and state(cli)['recovery_replans'][-1]['reasons']


@pytest.mark.parametrize('tracked',[True])
def test_removed_planned_rule_refreshes_without_replanning(cli,repo,tmp_path,run_state,tracked):
    def setup():
        if tracked:
            (repo/'Makefile').write_text('lint-imports:\n\ttrue\n')
            for args in [('add','Makefile'),('-c','user.name=t','-c','user.email=t@t','commit','-qm','rule')]:
                subprocess.run(['git',*args],cwd=repo,check=True,capture_output=True)
        ruled_from_seed(cli,tmp_path,repo)
    run_state('tracked-rule' if tracked else 'ruled',setup);checkpoint=pause(cli,tmp_path)
    (repo/'Makefile').unlink()
    import al_gate_currency as Currency
    import al_gate_inventory as Inventory
    import al_coverage_relevance as Relevance
    prior=state(cli);manifest=A.read_json(prior['gate_manifests'][-1])
    observed=Inventory.inventory(prior,manifest['paths'])
    planned=Relevance.semantic_projection(manifest['service_coverage']['projection'])
    current=Relevance.semantic_projection(observed['relevance_projection'])
    diagnostic={'currency':Currency.check(prior), 'planned_question':planned['question'],
                'current_question':current['question'],
                'projection_deltas':{k:[planned.get(k),current.get(k)] for k in set(planned)|set(current) if planned.get(k)!=current.get(k)},
                'planned_bindings':manifest['service_coverage']['assessment']['required_bindings'],
                'current_bindings':observed['service_coverage']['required_bindings']}
    invoke(cli,'resume','--checkpoint',checkpoint)
    s=state(cli)
    assert s.get('gate_refreshes'), json.dumps(diagnostic,sort_keys=True)
    assert 'source rule missing: Makefile' in s['gate_refreshes'][-1]['reasons'] and not s.get('recovery_replans')
    assert Currency.check(s)['current']


@pytest.mark.parametrize('artifact',['manifest'])
def test_corrupt_recovery_artifact_refuses_without_state_write(cli,repo,tmp_path,state_file,artifact,run_state):
    ruled(cli,repo,tmp_path,run_state);checkpoint=pause(cli,tmp_path);s=state(cli)
    ref=s['gate_manifests'][-1] if artifact=='manifest' else s['checkpoints'][-1]
    Path(ref['stored_path']).write_bytes(b'corrupt artifact')
    (repo/'Makefile').write_text('changed rule\n');before=state_file().read_bytes()
    invoke(cli,'resume','--checkpoint',checkpoint,ok=False);assert state_file().read_bytes()==before


def test_manifest_corrupt_metadata_is_not_ordinary_rule_drift(cli,repo,tmp_path,state_file,run_state):
    ruled(cli,repo,tmp_path,run_state);checkpoint=pause(cli,tmp_path);s=state(cli)
    data=A.read_json(s['gate_manifests'][-1]);data['rules'][0]['sha256']='not-a-hash'
    s['gate_manifests'][-1]=A.snapshot_bytes(s['session_id'],json.dumps(data).encode(),'gate-manifest','corrupt metadata')
    state_file().write_text(json.dumps(s));(repo/'Makefile').write_text('changed\n');before=state_file().read_bytes()
    invoke(cli,'resume','--checkpoint',checkpoint,ok=False);assert state_file().read_bytes()==before


def _candidate_row(s):
    return next(e for e in reversed(s['evidence']['entries']) if e['area']=='gate-candidate-loc')


def _refusal(result):
    code,out,err=result;return str(code)+out+err


def test_candidate_gate_log_fault_reruns_and_linked_unsatisfied_review_approves(cli,repo,tmp_path,state_file,run_state):
    """External-log fault: review refuses, a replacement PASS keeps the historical row, and the run
    approves through a fresh review whose UNSATISFIED criterion is linked to one blocker that the
    comparison explicitly fixes."""
    gated(cli,repo,tmp_path,run_state);s=state(cli)
    entry=_candidate_row(s);original=copy.deepcopy(entry)
    contract=copy.deepcopy(s['agent_contracts']['verification-result:'+entry['id']])
    Path(entry['log']).write_text('altered log')
    before=state_file().read_bytes()
    assert G.candidate_gaps(state(cli))
    invoke(cli,'review-start',ok=False)
    assert state_file().read_bytes()==before
    invoke(cli,'gates','run','--stage','candidate','--id','loc')
    current=state(cli);run=next(r for r in reversed(current['gate_runs']) if r['gate']=='loc' and r['stage']=='candidate')
    replacement=next(e for e in current['evidence']['entries'] if e['id']==run['evidence'])
    assert replacement['id']!=entry['id'] and replacement['status']=='PASS'
    assert next(e for e in current['evidence']['entries'] if e['id']==entry['id'])==original
    assert current['agent_contracts']['verification-result:'+entry['id']]==contract
    # An UNSATISFIED criterion linked to a same-report blocker is accepted as one blocker, and an
    # explicit comparison fix clears it.
    invoke(cli,'review-start');invoke(cli,'review-packet','--stage','fresh')
    finding={'id':'F-unsat','source':'AC-01','severity':'BLOCKING','description':'Criterion requires explicit comparison fix.'}
    data=report_data(cli,'fresh','linked',findings=[finding]);data['criteria'][0]['status']='UNSATISFIED';data['blocking']=1
    file=tmp_path/'fresh.json';file.write_text(json.dumps(data));invoke(cli,'review-fresh','--file',str(file))
    resolution={'id':'F-unsat','source':'AC-01','status':'fixed','rationale':'Verified explicit correction.',
                'locations':['svc/app.py:1'],'evidence':[state(cli)['evidence']['entries'][-1]['id']]}
    compare=comparison(cli,tmp_path,'linked-compare',[resolution]);invoke(cli,'review-result','--file',str(compare))
    invoke(cli,'phase','FINAL_VERIFICATION');invoke(cli,'approved');assert state(cli)['status']=='APPROVED'


def test_review_needs_full_ledger_identity_and_fresh_reports_carry_no_resolutions(cli,repo,tmp_path,state_file,run_state):
    """One gated run, every refusal without a state write and each followed by its accepted control."""
    gated(cli,repo,tmp_path,run_state)
    # Unmet evidence needs refuse before the command executes.
    marker=tmp_path/'unmet-needs-executed'
    before=state_file().read_bytes()
    code,out,err=cli('evidence','run','--area','unmet-needs','--scope','svc',
                     '--needs','missing-prerequisite','--',sys.executable,'-c',
                     'from pathlib import Path; Path('+repr(str(marker))+').write_text("ran")')
    assert code==15 and 'missing-prerequisite' in str(out)+str(err)
    assert not marker.exists() and state_file().read_bytes()==before
    # A replacement PASS (--no-cache records a new row) does not authenticate a corrupted historical row.
    st=state(cli);old_id=_candidate_row(st)['id'];typed=copy.deepcopy(st['agent_contracts']['verification-result:'+old_id])
    invoke(cli,'gates','run','--stage','candidate','--id','loc','--no-cache')
    current=state(cli);run=next(r for r in reversed(current['gate_runs']) if r['gate']=='loc' and r['stage']=='candidate')
    newest=next(e for e in current['evidence']['entries'] if e['id']==run['evidence'])
    assert newest['id']!=old_id and newest['status']=='PASS'
    newest_row=copy.deepcopy(newest)
    invoke(cli,'review-start')
    pristine=state_file().read_bytes()
    current=state(cli);next(e for e in current['evidence']['entries'] if e['id']==old_id)['needs']=['not-verified']
    state_file().write_text(json.dumps(current))
    corrupted=copy.deepcopy(next(e for e in state(cli)['evidence']['entries'] if e['id']==old_id))
    before=state_file().read_bytes()
    assert '/payload' in _refusal(invoke(cli,'review-packet','--stage','fresh',ok=False)) and state_file().read_bytes()==before
    invoke(cli,'approved',ok=False)
    assert state_file().read_bytes()==before
    current=state(cli)
    assert next(e for e in current['evidence']['entries'] if e['id']==old_id)==corrupted
    assert current['agent_contracts']['verification-result:'+old_id]==typed
    assert next(e for e in current['evidence']['entries'] if e['id']==newest_row['id'])==newest_row
    state_file().write_bytes(pristine)
    # Typed metadata mutations of the current candidate row are observed through a real review packet.
    for defect in ('prerequisite','execution'):
        s=state(cli);entry=_candidate_row(s)
        contract=copy.deepcopy(s['agent_contracts']['verification-result:'+entry['id']])
        if defect=='prerequisite':entry['needs']=['not-verified']
        else:entry['gate_stage']='base'
        state_file().write_text(json.dumps(s))
        before=state_file().read_bytes()
        if defect=='prerequisite':
            from al_agent_contracts import ContractError
            with pytest.raises(ContractError) as refused:
                G.candidate_gaps(state(cli))
            assert refused.value.feedback['field_pointer']=='/payload'
        else:
            assert 'candidate gate loc requires passing evidence' in G.candidate_gaps(state(cli))
        assert state_file().read_bytes()==before
        corrupted=copy.deepcopy(next(e for e in state(cli)['evidence']['entries'] if e['id']==entry['id']))
        assert 'checks cannot start in this state' in _refusal(cli('gates','run','--stage','candidate','--id','loc','--no-cache'))
        assert state_file().read_bytes()==before
        refusal=_refusal(invoke(cli,'review-packet','--stage','fresh',ok=False))
        assert defect!='prerequisite' or '/payload' in refusal
        assert state_file().read_bytes()==before
        invoke(cli,'approved',ok=False)
        assert state_file().read_bytes()==before
        current=state(cli)
        assert next(e for e in current['evidence']['entries'] if e['id']==entry['id'])==corrupted
        assert current['agent_contracts']['verification-result:'+entry['id']]==contract
        state_file().write_bytes(pristine)
    # Control: the unmutated ledger has no candidate gap and issues the fresh packet.
    assert not G.candidate_gaps(state(cli))
    invoke(cli,'review-packet','--stage','fresh')
    # A fresh report cannot supply a finding resolution, a prior resolution, or a `fixed` link for an
    # UNSATISFIED criterion; the unmutated report is accepted.
    evidence=state(cli)['evidence']['entries'][-1]['id']
    claimed={'id':'F','source':'AC-01','status':'fixed','rationale':'claim','locations':['svc/app.py:1'],'evidence':['E1']}
    def unsatisfied_fixed(data):
        data['criteria'][0]['status']='UNSATISFIED';data['status']='CHANGES_REQUIRED'
        data['findings']=[{'id':'F-unsat','source':'AC-01','severity':'BLOCKING','description':'Unresolved criterion',
            'resolution':{'status':'fixed','rationale':'claimed','locations':['svc/app.py:1'],'evidence':[evidence]}}]
    def unsatisfied_unlinked(data):
        data['criteria'][0]['status']='UNSATISFIED';data['status']='CHANGES_REQUIRED';data['findings']=[]
    def finding(data):data['findings']=[{'id':'F','source':'AC-01','severity':'NON_BLOCKING','description':'claim','resolution':None}]
    def prior(data):data['prior_resolutions']=[claimed]
    file=tmp_path/'fresh.json'
    resolution_keys='fresh report cannot contain any resolution keys'
    for name,mutate,reason in (('unsatisfied',unsatisfied_fixed,resolution_keys),
                               ('unsatisfied-unlinked',unsatisfied_unlinked,'UNSATISFIED criterion requires linked blocking finding'),
                               ('finding',finding,resolution_keys),
                               ('prior',prior,"extra=['prior_resolutions']")):
        data=report_data(cli,'fresh',name);mutate(data);file.write_text(json.dumps(data));before=state_file().read_bytes()
        refusal=_refusal(invoke(cli,'review-fresh','--file',str(file),ok=False))
        assert reason in refusal,(name,refusal)
        assert state_file().read_bytes()==before
    file.write_text(json.dumps(report_data(cli,'fresh','control')));invoke(cli,'review-fresh','--file',str(file))
    assert state(cli)['review']['stage']=='fresh-saved'


@pytest.mark.parametrize('defect',['new','tampered','occurrence','role','empty'])
def test_conflict_transition_and_workflow_share_current_proof(cli,repo,tmp_path,state_file,defect,run_state):
    file=run_state('conflict',lambda:conflict(cli,tmp_path,repo));s=state(cli)
    if defect=='new':invoke(cli,'phase','PSEUDOCODE');invoke(cli,'phase','PLAN_CONFLICT')
    elif defect=='tampered':Path(s['conflict_resolution']['artifact']['stored_path']).write_text('tampered')
    else:
        if defect=='occurrence':s['conflict_resolution']['occurrence']-=1
        elif defect=='role':s['conflict_resolution']['role']='al-designer'
        else:s['conflict_resolution']['artifact']=A.snapshot_bytes(s['session_id'],b'','conflict-resolution','empty')
        state_file().write_text(json.dumps(s))
    before=state_file().read_bytes();invoke(cli,'phase','PSEUDOCODE',ok=False);assert state_file().read_bytes()==before
    file.write_text('Architect supplies a new intact resolution.\n')
    invoke(cli,'conflict-resolved','--file',str(file),'--reason','current occurrence resolved');invoke(cli,'phase','PSEUDOCODE')
    if defect=='new':assert state(cli)['conflict_resolution_history']


BAD_GIT=["git -cdiff.external='touch marker; :' diff a b",'git --config-env=diff.external=SECRET diff',
         'git --config-env diff.external=SECRET diff','git diff --ext-diff','git show --textconv',
         'git -c core.pager=touch log','git -c alias.show=touch show','git -c core.fsmonitor=touch status',
         'git -c filter.x.clean=touch diff','git -c credential.helper=touch log','git -c include.path=file status',
         'git --exec-path=/tmp diff','git --paginate log','GIT_EXTERNAL_DIFF=touch git diff',
         'env GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=diff.external GIT_CONFIG_VALUE_0=touch git diff',
         'env GIT_DIFF_OPTS=--ext-diff git diff','PAGER=touch git log','env GIT_PAGER=touch sh -c "git log"',
         'env GIT_EXTERNAL_DIFF=touch pnpm exec git diff','git -c unknown.key=value status']
INERT_GIT=["git -c user.name=test -cuser.email=test@example.invalid status",'git -c color.ui=never --no-pager log',
         'git -c core.quotePath=false diff',"git log --grep='--ext-diff -c diff.external=touch'",
         "git log --format='--textconv'",'git grep -e --ext-diff','git diff -- --config-env=SECRET',
         'git diff -- --output=file','env NOTE=GIT_EXTERNAL_DIFF git log','git -c log.decorate=short log',
         "git log --format='%an,%s'","rg 'cp, mv'"]


def _ownership_decision(declared):
    """What `ownership --engineer-commands` decides: the parsed command list and its shared-state hits."""
    commands=al_parallel.parse_commands(declared)
    return commands,[raw for raw,_ in al_parallel.shared_state_hits(commands)]


def _missing_program(repo,quote):
    return quote+str(repo/'missing Git program')+quote


@pytest.mark.parametrize('command',BAD_GIT)
def test_explicit_git_execution_is_denied_by_policies_and_ownership(command):
    for policy in ('readonly','shared'):assert al_shell.check(command,policy)
    assert _ownership_decision(command)==([command],[command])


@pytest.mark.parametrize('command',INERT_GIT)
def test_inert_git_config_and_option_looking_operands_remain_harmless(command):
    for policy in ('readonly','shared'):assert not al_shell.check(command,policy)
    assert _ownership_decision(command)==([command],[])


@pytest.mark.parametrize('quote',["'",'"'])
def test_whole_quoted_nonexistent_executable_is_not_unquoted_into_commands(repo,quote):
    missing=repo/'missing Git program';command=_missing_program(repo,quote)
    with pytest.raises(FileNotFoundError):subprocess.run([str(missing)],cwd=repo)
    for policy in ('readonly','shared'):assert al_shell.check(command,policy)
    assert _ownership_decision(command)==([command],[command])


def _ownership_start(cli):
    invoke(cli,'start','--spec','Check Git operands in ownership admission.')


def _ownership(cli,commands,ok):
    code,out,err=invoke(cli,'ownership','--engineer','svc/app.py','--builder','docs/notes.md','--engineer-commands',','.join(commands),ok=ok)
    s=state(cli);return code,out,err,s['write_ownership'][s.get('phase') or 'UNKNOWN']


def test_public_ownership_refuses_each_declared_git_execution(cli,repo,run_state):
    run_state('ownership-start',lambda:_ownership_start(cli))
    commands=BAD_GIT+[_missing_program(repo,quote) for quote in ("'",'"')]
    code,out,err,record=_ownership(cli,commands,ok=False)
    assert code==5 and 'run this phase SEQUENTIALLY' in err
    for command in commands:assert 'shared tree state · al-engineer: `'+command+'`' in err,command
    assert record['commands']['al-engineer']==commands and record['conflicts']==[]
    assert [hit[0] for hit in record['shared_state']['al-engineer']]==commands


def test_public_ownership_admits_inert_git_operands_without_splitting_quoted_commas(cli,run_state):
    run_state('ownership-start',lambda:_ownership_start(cli))
    code,out,err,record=_ownership(cli,INERT_GIT,ok=True)
    assert 'parallel execution allowed' in out
    assert record['commands']['al-engineer']==INERT_GIT and record['shared_state']=={}


def _compare_issued(cli,repo,tmp_path,run_state):
    """Round two of a review whose fresh blocker was left unresolved, with the comparison packet issued."""
    return derived_state(run_state,'b6-compare-issued','verified',lambda:compare_issued_after_begin(cli,tmp_path,repo))


def test_comparison_fix_must_be_explicit_and_receipts_keep_their_stage(cli,repo,tmp_path,state_file,run_state):
    resolution=_compare_issued(cli,repo,tmp_path,run_state)
    # An old fresh report's resolution is material, never comparison clearance.
    s=state(cli);item=s['review_history'][0];fresh=A.read_json(item['fresh'])
    fresh['findings'][0]['resolution']=resolution;item['fresh']=A.snapshot_bytes(s['session_id'],json.dumps(fresh).encode(),'architect-fresh','legacy')
    data={'schema_version':1,'fresh_sha256':item['fresh']['sha256'],'comparison_sha256':item['comparison']['sha256'],
          'validated_fixes':[{'stage':'fresh','kind':'finding','id':'F-fresh','source':'AC-01','resolution':resolution}]}
    item['resolution_validation']=A.snapshot_bytes(s['session_id'],json.dumps(data).encode(),'review-resolution-validation','legacy')
    assert H.findings(s)[0].get('resolution',{}).get('status')!='fixed'
    assert A.read_json(item['fresh'])['findings'][0]['resolution']['status']=='fixed'
    # Neither an embedded fix nor a fixed finding used as an UNSATISFIED link clears the inherited blocker.
    def embedded():
        data=report_data(cli,'compare','embedded')
        data['findings']=[{'id':'F-fresh','source':'AC-01','severity':'BLOCKING','description':'Claimed fix','resolution':resolution}]
        return data
    def invalid_link():
        data=report_data(cli,'compare','invalid-link',prior_resolutions=[resolution])
        data['criteria'][0]['status']='UNSATISFIED';data['status']='CHANGES_REQUIRED'
        data['findings']=[{'id':'F-fresh','source':'AC-01','severity':'BLOCKING','description':'Fixed assertion','resolution':resolution}]
        return data
    file=tmp_path/'compare-report.json'
    for build,reason in ((embedded,'unresolved prior blocking finding F-fresh requires explicit comparison prior resolution'),
                         (invalid_link,'UNSATISFIED criterion requires linked blocking finding: AC-01')):
        file.write_text(json.dumps(build()));before=state_file().read_bytes()
        refusal=_refusal(invoke(cli,'review-result','--file',str(file),ok=False))
        assert reason in refusal,(build.__name__,refusal[:300]);assert state_file().read_bytes()==before
    # Control: the explicit prior resolution is accepted; its receipt's stage cannot be forged.
    file.write_text(json.dumps(report_data(cli,'compare','fixed',prior_resolutions=[resolution])))
    invoke(cli,'review-result','--file',str(file))
    s=state(cli);assert s['findings']['blocking']==0
    item=s['review_history'][-1];data=A.read_json(item['resolution_validation']);data['stage']='fresh'
    item['resolution_validation']=A.snapshot_bytes(s['session_id'],json.dumps(data).encode(),'review-resolution-validation','forged')
    with pytest.raises(SystemExit):H.findings(s)


def test_repeated_finding_id_cannot_change_source_identity():
    old={'id':'F','source':'AC-01','severity':'BLOCKING','description':'unresolved'}
    with pytest.raises(SystemExit):T.obligations([old],[dict(old,source='AC-02')],fresh=True)


@pytest.mark.parametrize('disposition',['unresolved','deferred','disputed'])
def test_comparison_disposition_never_clears_inherited_blocker(cli,repo,tmp_path,state_file,disposition,run_state):
    resolution=_compare_issued(cli,repo,tmp_path,run_state);resolution['status']=disposition
    data=report_data(cli,'compare','disposition',prior_resolutions=[resolution]);data['status']='CHANGES_REQUIRED'
    file=tmp_path/'compare-report.json';file.write_text(json.dumps(data))
    invoke(cli,'review-result','--file',str(file));assert state(cli)['findings']['blocking']==1
    before=state_file().read_bytes();invoke(cli,'phase','FINAL_VERIFICATION',ok=False);assert state_file().read_bytes()==before
