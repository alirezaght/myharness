"""Terminal admission and closed timing cannot be reopened by stopping commands."""
import json
import time
import pytest
import al_store
from hook_regression_helpers import begin,approve_route,invoke,manifest_for
from launcher_context import admit_planning


def state(cli):return json.loads(cli('show')[1])


def requests(tmp):
    p=tmp/'stop.json';p.write_text(json.dumps({'reason':'Await explicit input','resume_instructions':'Revalidate before resuming','recipient':'al-builder','artifact':str(tmp/'missing-transfer')}))
    return [('interrupt','--file',str(p)),('waiting','--file',str(p)),('transfer','--file',str(p)),
            ('checkpoint','--reason','Record current progress','--resume-instructions','Continue safely'),
            ('stopped','--reason','Cannot proceed'),('agent-failed','al-engineer','--reason','Runner failed','--retry-safe','yes')]


def artifacts(st):
    root=al_store.RUNTIME_DIR/st['session_id']/'artifacts'
    return {str(p.relative_to(root)):(p.read_bytes(),p.stat().st_mode) for p in root.rglob('*') if p.is_file()}


def test_approved_done_refuses_every_stopping_command_before_effects(cli, repo, tmp_path, state_file, run_state):
    run_state("verified");assert approve_route(cli,tmp_path)[0]==0
    st=state(cli);assert st['status']=='APPROVED' and st['phase']=='DONE'
    before=state_file().read_bytes();members=artifacts(st)
    for command in requests(tmp_path):
        invoke(cli,*command,ok=False)
        assert state_file().read_bytes()==before and artifacts(st)==members


@pytest.mark.parametrize('stop',['waiting','interrupt','transfer'])
def test_running_stop_resumes_once_and_repeated_stop_preserves_checkpoint(cli,tmp_path,state_file,stop):
    invoke(cli,'start','--spec','Retain timing and checkpoint identity across an explicit stop.')
    artifact=tmp_path/'transfer';artifact.write_text('Owned handoff')
    p=tmp_path/'request.json';p.write_text(json.dumps({'reason':'Await input','resume_instructions':'Resume after checking','recipient':'al-builder','artifact':str(artifact)}))
    invoke(cli,stop,'--file',str(p));st=state(cli);closed=st['phase_occurrences'][-1].copy()
    before=state_file().read_bytes();members=artifacts(st)
    for command in requests(tmp_path):
        invoke(cli,*command,ok=False);assert state_file().read_bytes()==before and artifacts(st)==members
    time.sleep(.01);invoke(cli,'resume','--checkpoint',st['stopping_checkpoint']);after=state(cli)
    assert after['phase_occurrences'][0]==closed and len(after['phase_occurrences'])==2
    assert closed['completed'] is False and after['completed_phases']==[]
    active=after['phase_occurrences'][-1]
    assert active['phase']=='PLANNING' and active['ended'] is None and active['started']>closed['ended']
    assert after['phase_timings']['PLANNING']=={'started':active['started'],'ended':None}


def test_failed_agent_retry_keeps_closed_occurrence_without_completion(cli):
    invoke(cli,'start','--spec','Retry a transient agent failure without changing closed timing.')
    invoke(cli,'agent-failed','al-engineer','--reason','Transient failure','--retry-safe','yes');st=state(cli);closed=st['phase_occurrences'][-1].copy()
    time.sleep(.01);invoke(cli,'retry','al-engineer','--reason','Runner confirmed stopped');after=state(cli)
    assert after['phase_occurrences'][0]==closed and len(after['phase_occurrences'])==2
    assert closed['completed'] is False and after['completed_phases']==[] and after['retries']['al-engineer']==1


def test_failed_agent_can_terminalize_without_reconciliation_or_timing_rewrite(cli,repo,tmp_path,state_file):
    invoke(cli,'start','--spec','Preserve an unfinished writer when terminalizing failed work.')
    invoke(cli,'spec-gate','SPEC_READY');invoke(cli,'classify','SMALL','--designer','no','--implementers','al-engineer')
    p=tmp_path/'gates.json';p.write_text(json.dumps(manifest_for(state(cli),repo,anticipated_paths=['svc/app.py'])))
    invoke(cli,'gates','plan','--file',str(p));invoke(cli,'gates','run','--stage','base');admit_planning(cli);invoke(cli,'phase','IMPLEMENTATION')
    invoke(cli,'writer','start','--id','pending','--role','al-engineer','--files','svc/app.py')
    invoke(cli,'agent-failed','al-engineer','--reason','Cannot complete writer','--retry-safe','yes');st=state(cli)
    invoke(cli,'stopped','--reason','Stop this run');after=state(cli)
    assert after['status']=='STOPPED_WITH_BLOCKERS'
    for name in ['failure','checkpoints','writers','phase_occurrences','phase_timings','completed_phases']:
        assert after[name]==st[name]
    before=state_file().read_bytes();invoke(cli,'stopped','--reason','Again',ok=False)
    invoke(cli,'retry','al-engineer','--reason','Try again',ok=False)
    assert state_file().read_bytes()==before


def test_recovery_to_different_phase_does_not_complete_closed_verification(cli, repo, tmp_path, run_state):
    run_state("verified");p=tmp_path/'wait.json';p.write_text(json.dumps({'reason':'Await policy','resume_instructions':'Replan changed rules'}))
    invoke(cli,'waiting','--file',str(p));st=state(cli);closed=st['phase_occurrences'][-1].copy()
    (repo/'Makefile').write_text('all:\n\ttrue\n');invoke(cli,'resume','--checkpoint',st['stopping_checkpoint']);after=state(cli)
    assert after['phase']=='PLANNING' and after['phase_occurrences'][-2]==closed
    assert 'VERIFICATION' not in after['completed_phases'] and closed['completed'] is False


def test_set_phase_cannot_complete_an_already_closed_occurrence(cli,repo,tmp_path):
    invoke(cli,'start','--spec','Only open occurrences may complete when the phase advances.')
    invoke(cli,'spec-gate','SPEC_READY');invoke(cli,'classify','SMALL','--designer','no','--implementers','al-engineer')
    p=tmp_path/'gates.json';p.write_text(json.dumps(manifest_for(state(cli),repo,anticipated_paths=['svc/app.py'])))
    invoke(cli,'gates','plan','--file',str(p));invoke(cli,'gates','run','--stage','base');admit_planning(cli);invoke(cli,'phase','IMPLEMENTATION')
    p=tmp_path/'stop.json';p.write_text(json.dumps({'reason':'Pause unfinished work','resume_instructions':'Resume safely'}))
    invoke(cli,'interrupt','--file',str(p));st=state(cli);closed=st['phase_occurrences'][-1].copy()
    al_store.set_phase(st,'VERIFICATION')
    assert st['phase_occurrences'][-2]==closed and 'IMPLEMENTATION' not in st['completed_phases']


def test_corrupt_running_done_cannot_create_agent_failure_artifacts(cli, repo, tmp_path, state_file, run_state):
    run_state("verified");assert approve_route(cli,tmp_path)[0]==0
    st=state(cli);st['status']='RUNNING';state_file().write_text(json.dumps(st))
    before=state_file().read_bytes();members=artifacts(st)
    invoke(cli,'agent-failed','al-engineer','--reason','Must not reopen DONE','--retry-safe','yes',ok=False)
    assert state_file().read_bytes()==before and artifacts(st)==members


def test_approval_derives_the_notes_count_and_refuses_a_contradicting_one(cli, tmp_path, run_state):
    """`approved` without --with-notes records the comparison's non-blocking notes itself (#184);
    a supplied count that contradicts the review is still refused before any effect."""
    from hook_regression_helpers import finish_review
    run_state("verified")
    note={'id':'N-1','source':'AC-01','severity':'NON_BLOCKING','description':'A naming nit worth a follow-up.'}
    finish_review(cli,tmp_path,findings=[note])
    invoke(cli,'phase','FINAL_VERIFICATION')
    before=state(cli)
    refused=cli('approved','--with-notes','0')
    assert refused[0]!=0 and 'approval notes count differs' in str(refused)
    assert state(cli)['status']=='RUNNING' and state(cli)['phase']==before['phase']
    assert cli('approved')[0]==0
    st=state(cli)
    assert st['status']=='APPROVED' and st['approved_with_notes']==1


def test_review_reports_resubmitted_identically_are_noops_and_out_of_order_ones_name_the_next_step(cli, tmp_path, run_state):
    """Supervisors retried saved reports and skipped ahead in the #184 baseline: an identical
    resubmission now succeeds without effect; any other out-of-order call is refused with the
    review's stage and the command that comes next."""
    from hook_regression_helpers import fresh_review, save_report
    run_state("verified")
    fresh_review(cli,tmp_path,"fresh-one")
    before=state(cli)['review']
    again=cli('review-fresh','--file',str(tmp_path/'fresh-report.json'))
    assert again[0]==0 and 'already saved (identical resubmission)' in str(again)
    assert state(cli)['review']==before
    different=save_report(cli,tmp_path,'fresh','fresh-two')
    refused=cli('review-fresh','--file',str(different))
    assert refused[0]!=0 and 'report is not allowed at this review stage' in str(refused)
    assert 'stage fresh-saved; next: `review-compare-start --plan PLAN`' in str(refused)
    early=cli('review-result','--file',str(different))
    assert early[0]!=0 and 'next: `review-compare-start --plan PLAN`' in str(early)
    assert state(cli)['review']==before


def test_review_commands_confirm_and_next_never_suggests_approving_a_review_that_requires_changes(cli, tmp_path, run_state):
    """#186: after a comparison with blocking findings `next` points to the correction route, never
    to `approved`. #188: saving a report or starting the comparison is confirmed with the next
    command, so a silent success is not mistaken for a failure."""
    from hook_regression_helpers import fresh_review, save_report
    run_state("verified")
    fresh_review(cli,tmp_path,"fresh-one")
    after_fresh=cli('next')
    assert 'review-compare-start --plan PLAN' in str(after_fresh), after_fresh
    plan=tmp_path/'approved-plan.md';plan.write_text('Approved plan: verify the required candidate behavior and failure paths.\n')
    started=invoke(cli,'review-compare-start','--plan',str(plan))
    assert 'comparison for review R1 started; next: `review-packet --stage compare`' in str(started)
    invoke(cli,'review-packet','--stage','compare')
    blocker={'id':'F-1','source':'AC-01','severity':'BLOCKING','description':'A source defect must be corrected.'}
    saved=invoke(cli,'review-result','--file',str(save_report(cli,tmp_path,'compare','compare-one',findings=[blocker])))
    assert 'comparison review R1 saved (CHANGES_REQUIRED, 1 blocking' in str(saved)
    assert '`correction`' in str(saved)
    suggested=str(cli('next'))
    assert 'requires changes (1 blocking finding(s)): `correction`' in suggested and '`approved`' not in suggested


def test_fresh_review_save_is_confirmed_and_a_clean_review_suggests_approval(cli, tmp_path, run_state):
    from hook_regression_helpers import finish_review, invoke as run
    run_state("verified")
    run(cli,'review-start')
    run(cli,'review-packet','--stage','fresh')
    from hook_regression_helpers import save_report
    confirmed=run(cli,'review-fresh','--file',str(save_report(cli,tmp_path,'fresh','fresh-clean')))
    assert 'fresh review R1 saved; next: `review-compare-start --plan PLAN`' in str(confirmed)
    plan=tmp_path/'approved-plan.md';plan.write_text('Approved plan: verify the required candidate behavior and failure paths.\n')
    run(cli,'review-compare-start','--plan',str(plan))
    run(cli,'review-packet','--stage','compare')
    run(cli,'review-result','--file',str(save_report(cli,tmp_path,'compare','compare-clean')))
    assert 'next: `approved`' in str(cli('next'))


@pytest.mark.parametrize("state,expected,never", [
    ({'findings': {'blocking': 2}, 'review_status': 'CHANGES_REQUIRED', 'writers': {'w': {}}},
     'requires changes (2 blocking finding(s)): `correction`', ('`approved`', '`stopped')),
    ({'findings': {'blocking': 1}, 'review_status': 'CHANGES_REQUIRED', 'writers': {}},
     '`stopped --reason TEXT`', ('`approved`',)),
    ({'findings': {'blocking': 1}, 'review_status': 'CHANGES_REQUIRED', 'writers': {}, 'correction_iteration': 6},
     'correction budget is spent: `stopped --reason TEXT`', ('`correction`', '`approved`')),
    ({'findings': {'blocking': 0}, 'review_status': 'CHANGES_REQUIRED', 'writers': {'w': {}}},
     '`notes-triage --file TRIAGE`', ('`correction`', '`approved`')),
    ({'findings': {'blocking': 0, 'nonblocking': 2}, 'review_status': 'APPROVED', 'writers': {'w': {}}},
     '`approved`', ('`correction`',)),
    ({'findings': {'blocking': 0}, 'review_status': 'APPROVED', 'writers': {},
      'review_extra': {'behavior_gaps_at_start': ['missing current behavior scenario: p/q']}},
     '`behavior observe`', ('`approved`',)),
])
def test_review_next_names_the_command_the_runtime_will_accept(state, expected, never):
    """#186: the suggestion after a saved comparison matches what correction/approval accept."""
    import al_review
    st = {'phase': 'REVIEW', 'max_correction_iterations': 6, 'correction_iteration': 0, **state,
          'review': {'id': 'R1', 'stage': 'comparison-saved', **state.get('review_extra', {})}}
    suggestion = al_review.review_next(st)
    assert expected in suggestion, suggestion
    assert not any(word in suggestion for word in never), suggestion
