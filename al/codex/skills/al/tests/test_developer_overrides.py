"""Developer overrides of process gates and the last-resort run exit (#298).

A refusal of a named process gate names the exact command that records the developer's
override; the override binds that exact refusal, is never hidden, and travels with the approval.
`override close` ends a stuck run as CLOSED_BY_OVERRIDE, which is never an approval.
"""
import json
import sys

from evidence_helpers import complete_review

REASON = 'The owner reran extra-suite by hand on this tree; it passes.'


def state(state_file):
    return json.loads(state_file().read_bytes())


def plan_unrun_check(cli):
    result = cli('evidence', 'plan', '--area', 'extra-suite', '--tier', 'broad', '--scope', 'svc',
                 '--kind', 'check', '--', sys.executable, '-c', 'print("1 passed")')
    assert result[0] == 0, result


def test_a_checked_verification_gap_is_overridden_once_recorded_and_travels_with_the_approval(
        cli, run_state, tmp_path, state_file):
    run_state('verified')
    complete_review(cli, tmp_path, blocking=False)
    plan_unrun_check(cli)  # a planned broad check nobody ran: approval refuses

    refused = cli('approved')
    assert refused[0] != 0 and "('extra-suite', 'NOT_RUN')" in str(refused[0])
    assert '`override list`' in str(refused[0])  # the refusal names its remedy
    listed = cli('override', 'list')[1]
    assert 'overridable verification: extra-suite: NOT_RUN' in listed
    assert "override grant --gate verification --subject 'extra-suite: NOT_RUN'" in listed

    before = state_file().read_bytes()
    weak = cli('override', 'grant', '--gate', 'verification', '--subject', 'extra-suite: NOT_RUN', '--reason', 'ok')
    assert 'substantive reason' in str(weak[0]) and state_file().read_bytes() == before
    wrong = cli('override', 'grant', '--gate', 'verification', '--subject', 'extra-suite: FAIL', '--reason', REASON)
    assert 'no current overridable verification refusal has that exact subject' in str(wrong[0])
    assert state_file().read_bytes() == before  # only a refusal that exists now can be overridden

    assert cli('override', 'grant', '--gate', 'verification', '--subject', 'extra-suite: NOT_RUN',
               '--reason', REASON)[0] == 0
    assert '1 developer override(s)' in cli('show', '--line')[1]
    assert cli('override', 'revoke', '--id', 'OVR-1')[0] == 0
    assert cli('approved')[0] != 0  # a revoked override waives nothing
    assert cli('override', 'grant', '--gate', 'verification', '--subject', 'extra-suite: NOT_RUN',
               '--reason', REASON)[0] == 0

    approved = cli('approved')
    assert approved[0] == 0, approved
    final = state(state_file)
    assert final['status'] == 'APPROVED'
    [kept] = final['approval']['overrides']
    assert (kept['id'], kept['gate'], kept['subject'], kept['reason']) == (
        'OVR-2', 'verification', 'extra-suite: NOT_RUN', REASON)
    assert [o['id'] for o in final['overrides']] == ['OVR-1', 'OVR-2']  # the revoked one stays in history
    panel = cli('show', '--panel')[1]
    assert 'Developer overrides' in panel and 'OVR-1 [revoked]' in panel and 'OVR-2 [active]' in panel
    assert 'override' in cli('override', 'revoke', '--id', 'OVR-2')[0]  # history of a finished run is fixed


def test_safety_refusals_and_unknown_gates_cannot_be_overridden(cli, run_state, state_file):
    run_state('implemented')
    before = state_file().read_bytes()
    hard = cli('override', 'grant', '--gate', 'coverage', '--subject', 'repository gate manifest missing',
               '--reason', REASON)
    assert hard[0] != 0 and state_file().read_bytes() == before
    unknown = cli('override', 'grant', '--gate', 'ownership', '--subject', 'svc/app.py', '--reason', REASON)
    assert unknown[0] != 0 and state_file().read_bytes() == before


def test_close_ends_a_stuck_run_as_closed_by_override_never_approved(cli, run_state, tmp_path, state_file):
    run_state('verified')
    plan_unrun_check(cli)
    assert 'substantive reason' in str(cli('override', 'close', '--reason', 'stuck')[0])

    closed = cli('override', 'close', '--reason', 'The owner finishes this change by hand; AL is stuck.')
    assert closed[0] == 0, closed
    assert 'CLOSED_BY_OVERRIDE' in closed[1]
    st = state(state_file)
    assert st['status'] == 'CLOSED_BY_OVERRIDE' and st['phase'] != 'DONE' and 'approval' not in st
    record = st['override_close']
    assert record['reason'] == 'The owner finishes this change by hand; AL is stuck.'
    assert any('extra-suite' in gap for gap in record['unmet'])  # what was still unmet is recorded
    assert 'CLOSED_BY_OVERRIDE' in cli('show', '--line')[1]

    after = state_file().read_bytes()
    assert cli('approved')[0] != 0  # a closed run can never approve
    assert 'already finished' in str(cli('override', 'close', '--reason', REASON)[0])
    assert cli('override', 'grant', '--gate', 'verification', '--subject', 'extra-suite: NOT_RUN',
               '--reason', REASON)[0] != 0
    assert state_file().read_bytes() == after


def test_close_reaches_a_stopped_run_that_no_other_command_accepts(cli, run_state, state_file):
    run_state('implemented')
    assert cli('stopped', '--reason', 'blocked on a guard bug')[0] == 0
    assert 'not running' in str(cli('phase', 'VERIFICATION')[0])  # the ordinary route is shut
    closed = cli('override', 'close', '--reason', 'The owner takes this change over; the run is stuck.')
    assert closed[0] == 0, closed
    st = state(state_file)
    assert st['status'] == 'CLOSED_BY_OVERRIDE'
    assert st['override_close']['previous_status'] == 'STOPPED_WITH_BLOCKERS'


def test_a_bound_check_scope_override_runs_the_check_and_close_tells_harness(
        cli, tmp_path, repo, monkeypatch):
    from execution_helpers import bound, register_task
    import al_store as S
    controller, _, sid = bound(cli, tmp_path, repo, monkeypatch)
    assert cli('spec-gate', 'SPEC_READY')[0] == 0
    assert cli('classify', 'STANDARD', '--designer', 'no', '--implementers', 'al-engineer')[0] == 0
    assert register_task(cli, tmp_path, 'core', ['svc'])[0] == 0
    assert cli('phase', 'IMPLEMENTATION')[0] == 0
    (repo / 'uv.lock').write_text('# lock\n')
    check = ('evidence', 'run', '--area', 'lockfile', '--kind', 'check', '--scope', 'uv.lock', '--',
             sys.executable, '-c', 'print("ok")')
    refused = cli(*check)
    assert 'intersects no execution task' in str(refused[0])
    assert "override grant --gate check-scope --subject uv.lock" in str(refused[0])  # names its remedy
    assert cli('override', 'grant', '--gate', 'check-scope', '--subject', 'svc',
               '--reason', REASON)[0] != 0  # a scope that touches a task is no refusal to override
    assert cli('override', 'grant', '--gate', 'check-scope', '--subject', 'uv.lock', '--reason', REASON)[0] == 0
    assert cli(*check)[0] == 0

    assert cli('override', 'close', '--reason', 'The owner finishes this by hand after the review.')[0] == 0
    ended = [e for e in S.load(sid)['integration']['outbox'] if e['kind'] == 'run.ended']
    assert ended[-1]['payload'] == {'status': 'CLOSED_BY_OVERRIDE',
                                    'reason': 'developer override: The owner finishes this by hand after the review.'}
    assert not [e for e in S.load(sid)['integration']['outbox'] if e['kind'] == 'implementation.result']
    controller.conn.close()


def test_altered_evidence_is_a_safety_refusal_no_override_reaches(cli, run_state, tmp_path, state_file):
    from pathlib import Path
    run_state('verified')
    complete_review(cli, tmp_path, blocking=False)
    st = state(state_file)
    passing = next(e for e in reversed(st['evidence']['entries'])
                   if e['status'] == 'PASS' and e['area'] in st['evidence']['plan'] and e.get('log'))
    with Path(passing['log']).open('a') as log:
        log.write('tampered\n')
    subject = passing['area'] + ': LOG_ALTERED'
    refused = cli('approved')
    assert refused[0] != 0 and 'LOG_ALTERED' in str(refused[0])
    assert subject not in cli('override', 'list')[1]
    granted = cli('override', 'grant', '--gate', 'verification', '--subject', subject, '--reason', REASON)
    assert 'cannot be overridden' in str(granted[0])
    assert cli('approved')[0] != 0 and state(state_file)['status'] == 'RUNNING'


def test_an_override_binds_the_run_it_was_granted_for_not_a_later_one_with_the_same_text(
        cli, run_state, state_file):
    run_state('verified')
    failing = ('--', sys.executable, '-c', 'import sys; print("1 failed"); sys.exit(1)')
    assert cli('evidence', 'plan', '--area', 'flaky', '--tier', 'broad', '--scope', 'svc', '--kind', 'check',
               *failing)[0] == 0
    first = cli('evidence', 'run', '--area', 'flaky')
    assert "('flaky', 'FAIL')" in str(cli('review-start')[0]), first
    assert cli('override', 'grant', '--gate', 'verification', '--subject', 'flaky: FAIL',
               '--reason', 'The owner knows flaky fails on this host only; CI passes.')[0] == 0
    assert "flaky" not in str(cli('override', 'list')[1].split('overridable')[1:])  # covered now
    cli('evidence', 'run', '--area', 'flaky')  # a new failing run: new facts behind the same text
    again = cli('review-start')
    assert again[0] != 0 and "('flaky', 'FAIL')" in str(again[0])
    assert 'overridable verification: flaky: FAIL' in cli('override', 'list')[1]


def test_retry_never_reopens_a_closed_run(cli, run_state, state_file):
    import al_store
    run_state('implemented')
    assert cli('override', 'close', '--reason', 'The owner takes this change over by hand.')[0] == 0
    st = state(state_file)
    st['retries'] = {'al-engineer': 1}  # an exhausted budget used to reopen the run as STOPPED
    al_store.save(st['session_id'], st)
    before = state_file().read_bytes()
    refused = cli('retry', 'al-engineer', '--reason', 'try again')
    assert 'pending agent failure' in str(refused[0])
    assert state_file().read_bytes() == before and state(state_file)['status'] == 'CLOSED_BY_OVERRIDE'


def test_an_override_granted_over_earlier_facts_stops_counting_and_can_be_granted_again(
        cli, run_state, repo, state_file):
    run_state('verified')
    (repo / 'svc/app.py').write_text('x = 99\n')  # the passing broad check is now stale
    listed = cli('override', 'list')[1]
    stale = next(line.split('overridable verification: ', 1)[1] for line in listed.splitlines()
                 if line.startswith('overridable verification: ') and line.endswith(': STALE'))
    assert cli('override', 'grant', '--gate', 'verification', '--subject', stale, '--reason', REASON)[0] == 0
    assert '1 developer override(s)' in cli('show', '--line')[1]
    (repo / 'svc/app.py').write_text('x = 100\n')  # a later edit: the override no longer applies
    line = cli('show', '--line')[1]
    assert 'developer override' not in line  # a stale override is not counted as in force
    assert 'stale: the facts changed' in cli('override', 'list')[1]
    assert cli('override', 'grant', '--gate', 'verification', '--subject', stale, '--reason', REASON)[0] == 0
    records = state(state_file)['overrides']
    assert [bool(o.get('superseded')) for o in records] == [True, False]  # history kept
