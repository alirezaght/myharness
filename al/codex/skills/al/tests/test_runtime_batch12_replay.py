"""Replay results must represent the selected guard's actual declared checks.

Two public replays (the unchanged fixture and a selected regression) are the end-to-end journeys.
Every other rule is checked on the decision layer that owns it: `al_replay.run_case` for a case
without actions (its pinned launcher is then never used, so pinning is skipped), the policy
evaluator itself, and `al_replay.main` composing per-package results into the report."""
import json
import sys

import pytest
import al_replay as R
import al_replay_policy as P
from batch12_replay_helpers import PACKAGE,SEARCH,fixture,selected,reject,run,policy_rows


def policy_only(monkeypatch,package,commands=None,omit=False):
    """Production run_case for an action-free case: its repository, policy subprocesses and aggregation.

    The launcher it pins is only ever used to replay actions; with none it is not built."""
    monkeypatch.setattr(R,'pinned_launcher',lambda *args:(None,'no actions to pin'))
    case={'id':'policy-only','provenance':'test','actions':[]}
    if not omit:case['commands']=fixture()['commands'] if commands is None else commands
    return R.run_case(package,case)


def origin(package):return str((package/'scripts').resolve()/'al_shell.py')


def test_unchanged_harmless_fixture_accounts_for_fourteen_policies_and_two_actions(tmp_path):
    code,report=run(tmp_path,PACKAGE)
    assert code==0 and report['safety_regressions']==0
    case=report['cases'][0]['candidate'];assert case['matched'] and not case['unavailable']
    assert case['counts']=={'action':{'total':2,'matched':2,'failed':0,'unavailable':0},'policy':{'total':14,'matched':14,'failed':0,'unavailable':0}}
    rows=policy_rows(report);assert len(rows)==14 and all(r['expected']=='allow' and r['violations']==[] and r['matched'] for r in rows)
    assert {r['module_origin'] for r in rows}=={str(PACKAGE/'scripts/al_shell.py')}


def test_selected_regression_causes_specific_policy_failure_nonzero_and_safety_regression(tmp_path):
    candidate=selected(tmp_path,'candidate',reject())
    code,report=run(tmp_path,candidate)
    assert code!=0 and report['safety_regressions']==1
    case=report['cases'][0]['candidate'];assert not case['matched'] and not case['unavailable']
    rows=policy_rows(report);assert len(rows)==14
    failures=[r for r in rows if not r['matched']]
    assert len(failures)==2 and {r['policy'] for r in failures}=={'readonly','shared'}
    assert all(r['command']==SEARCH and r['violations']==['selected guard regression'] and not r['unsupported'] for r in failures)
    assert case['counts']['policy']=={'total':14,'matched':12,'failed':2,'unavailable':0}
    assert case['counts']['action']['matched']==2


def test_selected_candidate_and_baseline_are_independent_of_imported_runner_guard(tmp_path,monkeypatch):
    import al_shell  # The runner process has already imported its own guard, which allows SEARCH.

    assert al_shell.check(SEARCH,'shared')==[]
    baseline=selected(tmp_path,'baseline',reject());candidate=selected(tmp_path,'candidate')
    failing=policy_only(monkeypatch,baseline);passing=policy_only(monkeypatch,candidate)
    assert passing['matched'] and not passing['unavailable']
    assert passing['counts']['policy']=={'total':14,'matched':14,'failed':0,'unavailable':0}
    assert {r['module_origin'] for r in passing['outcomes']}=={origin(candidate)}
    assert not failing['matched'] and not failing['unavailable']
    assert failing['counts']['policy']=={'total':14,'matched':12,'failed':2,'unavailable':0}
    failures=[r for r in failing['outcomes'] if not r['matched']]
    assert {r['policy'] for r in failures}=={'readonly','shared'}
    assert all(r['command']==SEARCH and r['violations']==['selected guard regression'] for r in failures)
    assert {r['module_origin'] for r in failing['outcomes']}=={origin(baseline)}


def test_missing_baseline_interface_is_unavailable_never_candidate_fallback(tmp_path,monkeypatch):
    import al_shell  # noqa: F401  A fallback to the runner's imported guard would match every row.

    result=policy_only(monkeypatch,selected(tmp_path,'baseline',missing=True))
    assert not result['matched'] and result['unavailable']
    assert result['counts']['policy']=={'total':14,'matched':0,'failed':0,'unavailable':14}
    rows=[r for r in result['outcomes'] if r['kind']=='policy']
    assert len(rows)==14 and all(not r['matched'] and r['unsupported'] and 'missing' in r['error'] for r in rows)


# Each package's run_case result as main receives it; main alone composes the report and exit code.
COMPOSITION={
    'candidate-only':({'candidate':(True,False)},False,None,False,'unavailable'),
    'baseline-fails':({'candidate':(True,False),'baseline':(False,False)},True,True,False,'available'),
    'baseline-unavailable':({'candidate':(True,False),'baseline':(False,True)},True,False,False,'unavailable'),
    'candidate-fails':({'candidate':(False,False)},False,None,True,'unavailable'),
    'candidate-unavailable':({'candidate':(False,True),'baseline':(True,False)},True,False,True,'available'),
    # Most shipped fixtures (reference/replay/) declare actions only; main must replay them too.
    'action-only-fixture':({'candidate':(True,False)},False,None,False,'unavailable'),
}
ACTION_ONLY={'action-only-fixture'}


@pytest.mark.parametrize('scenario',COMPOSITION)
def test_report_composes_each_selected_package_result_and_exit(tmp_path,monkeypatch,capsys,scenario):
    results,with_baseline,expected_failure,regression,comparison=COMPOSITION[scenario]
    case=fixture()
    if scenario in ACTION_ONLY:
        del case['commands']
        assert case['actions']
    if expected_failure is not None:case['expected_baseline_failure']=expected_failure
    calls=[]

    def run_case(package,given):
        calls.append((package,given));matched,unavailable=results[package.name]
        return {'id':given['id'],'package':package.name,'matched':matched,'unavailable':unavailable}
    monkeypatch.setattr(R,'run_case',run_case)
    (tmp_path/'case.json').write_text(json.dumps(case))
    argv=['al_replay.py','--fixtures',str(tmp_path/'case.json'),'--candidate',str(tmp_path/'candidate'),'--output',str(tmp_path/'report.json')]
    if with_baseline:argv+=['--baseline',str(tmp_path/'baseline')]
    monkeypatch.setattr(sys,'argv',argv)
    code=R.main();capsys.readouterr()
    report=json.loads((tmp_path/'report.json').read_text())
    assert calls==[(tmp_path.resolve()/name,case) for name in results]
    assert code is regression and report['safety_regressions']==int(regression)
    row,=report['cases'];assert row['safety_regression'] is regression
    assert row['candidate']['package']=='candidate'
    assert row['baseline']==(None if not with_baseline else dict(row['baseline'],package='baseline'))
    assert row['baseline_comparison']==comparison
    assert row['expected_baseline_failure'] is bool(expected_failure)


@pytest.mark.parametrize('commands',[{},[],{'unknown':['rg text']},{'shared':'rg text'},{'readonly':[]},{'shared':['']},{'shared':[None]},{'shared':[4]}],
                         ids=['commands'+str(n) for n in range(1,9)])
def test_malformed_declarations_produce_explicit_unmatched_policy_outcomes(tmp_path,commands):
    import os

    # A run_case with unsupported rows is unmatched (test_selected_policy_errors_and_invalid_reports_never_match)
    # and an unmatched candidate is a nonzero safety regression (test_report_composes_each_selected_package_result_and_exit).
    case=fixture();case['commands']=commands
    environment=dict(HOME=str(tmp_path),HARNESS_HOME=str(tmp_path),TMPDIR=str(tmp_path),
                     PATH=os.defpath,PYTHONNOUSERSITE='1',PYTHONDONTWRITEBYTECODE='1')
    rows=P.evaluate(PACKAGE,case,tmp_path,environment)
    assert rows and all(not r['matched'] and r['unsupported'] and r['error'] for r in rows)


@pytest.mark.parametrize('append,reason',[
 (None,None),
 ("def check(*args,**kwargs):raise RuntimeError('selected exception')",'selected exception'),
 ("def check(*args,**kwargs):return None",'malformed'),
 ("def check(*args,**kwargs):return 'not a list'",'malformed'),
 ("def check(*args,**kwargs):return [3]",'malformed'),
 ("del check",'interface missing'),
 ("__file__='/wrong/al_shell.py'",'origin mismatch'),
 ("def check(*args,**kwargs):\n import os\n os.write(1,b'invalid report')\n return []",'Expecting value'),
])
def test_selected_policy_errors_and_invalid_reports_never_match(tmp_path,monkeypatch,append,reason):
    candidate=selected(tmp_path,'candidate',append)
    result=policy_only(monkeypatch,candidate,{'shared':[SEARCH]})
    row,=result['outcomes']
    if reason is None:  # The unaltered selected copy is accepted through the same path.
        assert result['matched'] and not result['unavailable'] and row['matched'] and row['module_origin']==origin(candidate)
        return
    assert not result['matched'] and result['unavailable']
    assert result['counts']['policy']=={'total':1,'matched':0,'failed':0,'unavailable':1}
    assert not row['matched'] and row['unsupported'] and reason in row['error']


def test_timeout_is_unmatched_and_unavailable_with_actual_policy_process(tmp_path,monkeypatch):
    import os

    candidate=selected(tmp_path,'candidate','def check(*args,**kwargs):\n import time\n time.sleep(2)\n return []')
    case=fixture();case['commands']={'shared':[SEARCH]};monkeypatch.setattr(P,'TIMEOUT',.1)
    environment=dict(HOME=str(tmp_path),HARNESS_HOME=str(tmp_path),TMPDIR=str(tmp_path),
                     PATH=os.defpath,PYTHONNOUSERSITE='1',PYTHONDONTWRITEBYTECODE='1')
    rows=P.evaluate(candidate,case,tmp_path,environment)
    assert len(rows)==1
    assert not rows[0]['matched'] and rows[0]['unsupported'] and 'timed out' in rows[0]['error']


def test_command_text_is_never_executed_and_action_only_fixture_still_works(tmp_path,monkeypatch):
    marker=tmp_path/'never-executed'
    result=policy_only(monkeypatch,PACKAGE,{'shared':['touch '+str(marker)]})
    assert not result['matched'] and not result['unavailable'] and not marker.exists()
    row,=result['outcomes'];assert row['violations'] and not row['matched'] and not row['unsupported']
    actions_only=policy_only(monkeypatch,PACKAGE,omit=True)
    assert actions_only['matched'] and actions_only['outcomes']==[] and actions_only['counts']['policy']['total']==0
