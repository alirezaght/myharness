"""Public failed-batch continuation retains failure and owned destination identity."""
import copy
import json
import sys
import time
from pathlib import Path
import pytest
import al_gate_continuation as Resume
import al_agent_exchange as Exchange
import al_gates as Gates
from batch13_helpers import start, manifest
from hook_regression_helpers import invoke
from evidence_helpers import wait_running
from launcher_context import admit_planning


def prepare(cli, repo, tmp_path, slow=False):
    start(cli, repo)
    markers = [tmp_path/name for name in ('first', 'middle', 'last')]
    release = tmp_path/'release'
    def command(marker, middle=False):
        body = 'from pathlib import Path; import sys,time; p=Path('+repr(str(marker))+'); p.write_text(p.read_text()+"x" if p.exists() else "x"); '
        if middle:
            body += ('\nwhile not Path('+repr(str(release))+').exists(): time.sleep(0.02)\n' if slow else 'sys.exit(0 if Path('+repr(str(release))+').exists() else 1)')
        return [sys.executable, '-c', body]
    manifest(cli, tmp_path, command(markers[0]))
    state = cli.state(); value = Gates.manifest(state)
    first = next(g for g in value['gates'] if g['id'] == 'boundary')
    for name, marker in zip(('middle', 'last'), markers[1:]):
        gate = copy.deepcopy(first)
        gate.update(id=name, argv=command(marker, name=='middle'))
        value['gates'].append(gate)
    path = tmp_path/'chain.json'; path.write_text(json.dumps(value))
    invoke(cli, 'gates', 'plan', '--file', str(path))
    return markers, release


def report(output):
    for line in reversed(output.splitlines()):
        if line.startswith('{'):
            value = json.loads(line)
            if value.get('kind') == 'continuation-report-v1':return value
    raise AssertionError(output[-2000:])


@pytest.mark.parametrize(("extra", "timeout"), [([], 1200), (["--timeout", "450"], 450)])
def test_ready_baseline_retains_unqualified_hook_without_a_refusal(cli, repo, tmp_path, monkeypatch, extra, timeout):
    import al_check_setup

    hook = repo / ".husky/pre-commit"
    hook.parent.mkdir()
    hook.write_text("pnpm lint\n")
    start(cli, repo)
    manifest(cli, tmp_path, [sys.executable, "-c", "print('passed')"])
    seen = []

    def unqualified(root, cwd, owner, log, deadline, records, argv=None, **kwargs):
        seen.append(deadline)
        raise al_check_setup.SetupError("unqualified authored install lifecycle")

    monkeypatch.setattr(al_check_setup, "execute", unqualified)
    _, output, _ = invoke(cli, "gates", "run", "--stage", "base", "--resume", *extra)
    result = report(output)
    deadline_message = f"AL · base pre-commit deadline: {timeout} s per hook"
    assert output.index(deadline_message) < output.index("E1 ")
    assert "running repository hook" not in output  # setup refused before hook execution
    assert seen == [timeout] and result["stage_ready"]
    assert result["unverified"] == ["hook"] and not result["blocked"]
    entries = [e for e in cli.state()["evidence"]["entries"] if e["area"] == "gate-base-hook"]
    assert len(entries) == 1 and entries[0]["status"] == "INFRA"
    assert entries[0]["hook_status"] == "NOT_RUN"


@pytest.mark.parametrize(("stage", "at_intent"), [("base", False), ("candidate", False), ("candidate", True)])
def test_cancel_before_check_launch_retains_failure_and_allows_resume(cli, repo, tmp_path, monkeypatch, stage, at_intent):
    import al_checkouts
    import al_evidence
    from al_writers import operation_gaps
    from al_ledger import entry_verdict

    start(cli, repo)
    manifest(cli, tmp_path, [sys.executable, "-c", "print('resumed gate')"])
    def cancel_before_launch(*args, **kwargs):
        raise KeyboardInterrupt

    with monkeypatch.context() as interrupted:
        if at_intent:
            commit = al_evidence._commit

            def cancel_after_intent(sid, entry):
                commit(sid, entry)
                if entry.get("gate_launch_phase") == "launch-attempted":
                    raise KeyboardInterrupt

            interrupted.setattr(al_evidence, "_commit", cancel_after_intent)
        else:
            interrupted.setattr(al_checkouts, "materialize", cancel_before_launch)
        with pytest.raises(KeyboardInterrupt):
            cli("gates", "run", "--stage", stage, "--id", "boundary", "--no-cache")
    state = cli.state()
    entry, = [e for e in state["evidence"]["entries"] if e["area"] == "gate-" + stage + "-boundary"]
    assert entry["status"] == "INFRA" and entry["exit"] == 130 and entry["interrupted"]
    assert entry["pid"] is None and entry["process_observation"]["children"] == []
    receipt = json.loads(Path(entry["reconciliation"]["artifact"]["stored_path"]).read_bytes())
    assert receipt["reservation"] == entry["reservation"] and receipt["log_sha256"] == entry["log_sha256"]
    assert not operation_gaps(state)
    assert entry_verdict(state, entry)[0] == "INFRA"
    _, output, _ = invoke(cli, "gates", "run", "--stage", stage, "--resume", "--no-cache")
    assert report(output)["stage_ready"]
    attempts = [e for e in cli.state()["evidence"]["entries"] if e["area"] == "gate-" + stage + "-boundary"]
    assert [e["status"] for e in attempts] == ["INFRA", "PASS"]


@pytest.mark.parametrize("point", ["reserved", "launch-attempted"])
def test_crash_before_pid_publication_only_recovers_before_first_launch(cli, repo, tmp_path, monkeypatch, point):
    import al_action_cache
    import al_gate_owned_process
    import al_process_observation as process
    import al_writers

    start(cli, repo)
    manifest(cli, tmp_path, [sys.executable, "-c", "print('gate executed')"])
    invoke(cli, "gates", "run", "--stage", "candidate", "--id", "boundary", "--no-cache")
    assert cli.state()["evidence"]["entries"][-1]["status"] == "PASS"

    class OwnerLost(BaseException):
        pass

    def crash(*args, **kwargs):
        raise OwnerLost()

    with monkeypatch.context() as interrupted:
        if point == "reserved":
            interrupted.setattr(al_action_cache, "gate_plan", crash)
        else:
            # First spawn has crossed the write-ahead barrier but published no PID.
            interrupted.setattr(al_gate_owned_process.OwnedGateProcess, "spawn", crash)
        with pytest.raises(OwnerLost):
            cli("gates", "run", "--stage", "candidate", "--id", "boundary", "--no-cache")
    state = cli.state()
    first, entry = [e for e in state["evidence"]["entries"] if e["area"] == "gate-candidate-boundary"]
    assert first["status"] == "PASS"
    assert entry["status"] == "RUNNING" and entry["pid"] is None
    assert "boundary" in Resume.stage_report(state, "candidate")["unresolved"]
    from installer import activity_profiles

    assert entry in activity_profiles._ledger(state, modern=True)
    damaged = copy.deepcopy(state)
    damaged["evidence"]["entries"][-1]["gate_launch_count"] = -1
    with pytest.raises(ValueError, match="launch journal"):
        activity_profiles._ledger(damaged, modern=True)
    proof = tmp_path / "interruption.txt"
    proof.write_text("Owner interrupted while running this gate.")
    args = ("check-reconcile", "--id", entry["id"], "--reason", "Observed interruption", "--artifact", str(proof))
    assert "living" in str(cli(*args))
    # Only the kernel liveness query is replaced: stale PID and foreign-boot rejection
    # are separately exercised by the process-observation suite.
    monkeypatch.setattr(process, "identity", lambda pid: None)
    if point == "launch-attempted":
        assert "unconfirmed" in str(cli(*args))
        second_launch = copy.deepcopy(entry)
        second_launch["process_observation"]["children"] = [entry["process_observation"]["owner"]]
        second_launch["gate_launch_count"] = 2
        monkeypatch.setattr(process, "_local_state", lambda record, **kwargs: "settled")
        assert process.observe(second_launch) == {"owner": "settled", "checks": "unknown"}
        del second_launch["gate_launch_phase"], second_launch["gate_launch_count"]
        assert process.observe(second_launch) == {"owner": "settled", "checks": "unknown"}
        assert cli.state()["evidence"]["entries"][-1] == entry
        return
    invoke(cli, *args)
    result = cli.state()["evidence"]["entries"][-1]
    assert result["status"] == "INFRA" and not al_writers.operation_gaps(cli.state())
    assert "boundary" in Resume.stage_report(cli.state(), "candidate")["unexecuted"]
    retained = json.loads(Path(result["reconciliation"]["observation"]["stored_path"]).read_bytes())
    assert retained["entry"] == entry


def test_historical_prelaunch_cancellation_requires_authenticated_terminal_observation(cli, repo, tmp_path, monkeypatch):
    import al_checkouts
    import al_evidence as evidence
    import al_process_observation as process
    import al_writers

    start(cli, repo)
    manifest(cli, tmp_path, [sys.executable, "-c", "print('legacy gate')"])
    create = evidence._create

    def legacy_reservation(sid, *args, **kwargs):
        entry = create(sid, *args, **kwargs)
        del entry["gate_launch_phase"]  # Historical gate had no write-ahead marker.
        evidence._commit(sid, entry)
        return entry

    def cancel(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(evidence, "_create", legacy_reservation)
    monkeypatch.setattr(al_checkouts, "materialize", cancel)
    with pytest.raises(KeyboardInterrupt):
        cli("gates", "run", "--stage", "base", "--id", "boundary", "--no-cache")
    state = cli.state()
    original = state["evidence"]["entries"][-1]
    assert original["status"] == "INFRA" and "reconciliation" not in original
    monkeypatch.setattr(process, "identity", lambda pid: None)
    assert process.observe(original) == {"owner": "settled", "checks": "unknown"}
    assert process.reconciliation_state(state, original)["checks"] == "settled"
    assert process.reconciliation_state(state, dict(original, status="RUNNING"))["checks"] == "unknown"
    assert process.reconciliation_state(state, dict(original, execution_stage="setup"))["checks"] == "unknown"
    for contracts in ({}, {"verification-result:" + original["id"]: None}, {"verification-result:" + original["id"]: {}}):
        assert process.reconciliation_state(dict(state, agent_contracts=contracts), original)["checks"] == "unknown"
    proof = tmp_path / "operator-note.txt"
    proof.write_text("Reviewed original cancellation.")
    args = ("check-reconcile", "--id", original["id"], "--artifact", str(proof), "--reason", "Checked cancellation")
    log = Path(original["log"])
    raw = log.read_bytes()
    log.write_bytes(b"altered")
    assert cli(*args)[0] != 0 and cli.state()["evidence"]["entries"][-1] == original
    log.write_bytes(raw)
    invoke(cli, *args)
    result = cli.state()["evidence"]["entries"][-1]
    assert result["status"] == "INFRA" and not al_writers.operation_gaps(cli.state())
    retained = json.loads(Path(result["reconciliation"]["observation"]["stored_path"]).read_bytes())
    assert retained["entry"] == original and retained["contract"] == state["agent_contracts"]["verification-result:" + original["id"]]


def test_failed_middle_resumes_only_missing_and_requires_explicit_failed_retry(cli, repo, tmp_path):
    markers, release = prepare(cli, repo, tmp_path)
    # A blocking failure fails the stage but the remaining gates still run (issue #33).
    invoke(cli, 'gates', 'run', '--stage', 'candidate', ok=False)
    assert [p.read_text() if p.exists() else '' for p in markers] == ['x', 'x', 'x']
    _, output, _ = invoke(cli, 'gates', 'run', '--stage', 'candidate', '--resume', ok=False)
    result = report(output)
    assert result['selected'] == [] and result['retained_failed'] == ['middle']
    assert not result['stage_ready'] and result['unexecuted'] == []
    assert [p.read_text() for p in markers] == ['x', 'x', 'x']
    release.write_text('retry explicitly authorized by the test')
    _, output, _ = invoke(cli, 'gates', 'run', '--stage', 'candidate', '--resume', '--retry-failed')
    result = report(output)
    assert result['selected'] == ['middle'] and result['stage_ready']
    assert [p.read_text() for p in markers] == ['x', 'xx', 'x']
    state = cli.state()
    failures = [e for e in state['evidence']['entries'] if e['area'] == 'gate-candidate-middle' and e['status'] == 'FAIL']
    assert len(failures) == 1 and Path(failures[0]['log']).is_file()
    seq = state['evidence']['seq']
    _, output, _ = invoke(cli, 'gates', 'run', '--stage', 'candidate', '--resume')
    assert report(output)['selected'] == [] and cli.state()['evidence']['seq'] == seq


def test_explicit_id_can_retry_failure_but_does_not_claim_unexecuted_stage(cli, repo, tmp_path):
    markers, release = prepare(cli, repo, tmp_path)
    invoke(cli, 'gates', 'run', '--stage', 'candidate', '--id', 'boundary')
    invoke(cli, 'gates', 'run', '--stage', 'candidate', '--id', 'middle', ok=False)
    release.write_text('explicit retry')
    _, output, _ = invoke(cli, 'gates', 'run', '--stage', 'candidate', '--resume', '--id', 'middle', ok=False)
    result = report(output)
    assert result['selected'] == ['middle'] and 'last' in result['unexecuted'] and 'middle' not in result['unexecuted']
    assert not result['stage_ready'] and not result['retained_failed']
    assert markers[1].read_text() == 'xx' and not markers[2].exists()


def test_baseline_fix_decision_is_preserved_without_synthesizing_pass(cli, repo, tmp_path):
    markers, _ = prepare(cli, repo, tmp_path)
    invoke(cli, 'gates', 'run', '--stage', 'base')
    invoke(cli, 'gates', 'decision', '--id', 'middle', '--action', 'fix',
           '--reason', 'The developer explicitly includes repairing this demonstrated baseline failure.',
           '--source', 'Synthetic developer baseline-fix decision')
    # Every base gate already ran in the first pass, so the resume has nothing left to execute.
    assert markers[2].read_text() == 'x'
    _, output, _ = invoke(cli, 'gates', 'run', '--stage', 'base', '--resume')
    result = report(output)
    assert result['selected'] == [] and result['stage_ready']
    assert result['base_decisions']['middle']['action'] == 'fix'
    state = cli.state()
    attempts = [e for e in state['evidence']['entries'] if e['area'] == 'gate-base-middle']
    assert len(attempts) == 1 and attempts[0]['status'] == 'FAIL' and markers[1].read_text() == 'x'


@pytest.mark.parametrize(("stage", "expected"), [("base", "PASS"), ("candidate", "TORN")])
def test_candidate_edit_during_isolated_gate_only_tears_candidate(cli, repo, tmp_path, state_file, cli_process,
                                                                    stage, expected):
    markers, release = prepare(cli, repo, tmp_path, slow=True)
    area = "gate-" + stage + "-middle"
    process = cli_process("gates", "run", "--stage", stage, "--id", "middle")
    try:
        wait_running(state_file, area, process=process)
        deadline = time.monotonic() + 5
        while not markers[1].exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert markers[1].read_text() == "x"
        changed = repo / "svc/app.py"
        changed.write_text(changed.read_text() + "\n# Candidate-owned edit\n")
    finally:
        release.write_text("fixture can exit")
        process.communicate(timeout=10)
    entry, = [e for e in cli.state()["evidence"]["entries"] if e["area"] == area]
    assert entry["status"] == expected
    assert (process.returncode == 0) == (expected == "PASS")
    if stage == "base":
        import al_ledger
        assert entry["fp_before"] == entry["fp_after"]
        assert al_ledger.entry_verdict(cli.state(), entry)[0] == "STALE"
        legacy = {key: value for key, value in entry.items() if key != "base_input"}
        legacy["fp_before"] = legacy["fp_after"] = al_ledger.scope_fingerprint(
            legacy["scope"], legacy["env"], legacy["sources"], legacy["cwd"])
        assert al_ledger.assess(legacy)[0] == "STALE"
    assert "Candidate-owned edit" in changed.read_text()


def test_atomic_recheck_rejects_running_destination_without_new_reservation(cli, repo, tmp_path, state_file, cli_process):
    markers, release = prepare(cli, repo, tmp_path, slow=True)
    # Complete the actual independently sourced architecture gate first.
    value = Gates.manifest(cli.state())
    architecture = [g['id'] for g in value['gates'] if g['category'] == 'lint-imports' and g['applicability'] == 'APPLICABLE']
    for gate in architecture:invoke(cli, 'gates', 'run', '--stage', 'candidate', '--id', gate)
    process = cli_process('gates', 'run', '--stage', 'candidate', '--resume', '--id', 'middle')
    try:
        wait_running(state_file, 'gate-candidate-middle', process=process)
        before = state_file().read_bytes()
        code, output, err = invoke(cli, 'gates', 'run', '--stage', 'candidate', '--resume', '--id', 'middle', ok=False)
        assert 'unresolved' in str(code)+output+err
        assert state_file().read_bytes() == before
        deadline=time.monotonic()+5
        while not markers[1].exists() and time.monotonic()<deadline:time.sleep(0.01)
        assert markers[1].read_text() == 'x'
    finally:
        release.write_text('release owned test operation')
        stdout, stderr = process.communicate(timeout=30)
    assert process.returncode == 1, stdout[-1000:]+stderr[-1000:]
    state = cli.state()
    attempts = [e for e in state['evidence']['entries'] if e['area'] == 'gate-candidate-middle']
    assert len(attempts) == 1 and attempts[0]['status'] == 'PASS'


def test_selection_is_rechecked_after_another_invocation_finishes(cli, repo, tmp_path):
    markers, release = prepare(cli, repo, tmp_path)
    release.write_text('success')
    state = cli.state(); value = Gates.manifest(state)
    selected = Resume.select_continuation(state, value, 'candidate')
    assert 'boundary' in [g['id'] for g in selected]
    invoke(cli, 'gates', 'run', '--stage', 'candidate')
    state = cli.state()
    context = {'stage':'candidate','gate':'boundary','manifest':state['gate_manifests'][-1]['sha256'],'resume':True,'explicit':False,'retry_failed':False}
    with pytest.raises(Resume.DestinationSettled):Resume.admit_destination(state, context)
    assert [p.read_text() for p in markers] == ['x', 'x', 'x']


def test_cleanup_uncertainty_remains_blocking_even_after_reconciliation(cli, repo, tmp_path):
    _, release = prepare(cli, repo, tmp_path)
    release.write_text('success')
    invoke(cli, 'gates', 'run', '--stage', 'candidate')
    state = cli.state(); entry = next(e for e in reversed(state['evidence']['entries']) if e['area'] == 'gate-candidate-middle')
    # Record the row as execution does when owned cleanup is uncertain (INFRA, interrupted), add a
    # reconciliation, and republish its typed observation as if the row had first been observed in
    # this form (state save publishes a terminal row's observation once).
    entry.update(status='INFRA', interrupted=True, cleanup={'errors':['signal denied'], 'unresolved':True},
                 reconciliation={'note':'does not prove cleanup'})
    Exchange.produce(state, 'verification-result', entry['id'], entry, status='observed')
    value = Gates.manifest(state)
    assert 'middle' not in [g['id'] for g in Resume.select_continuation(state, value, 'candidate', retry_failed=True)]
    assert 'middle' in Resume.stage_report(state, 'candidate')['unresolved']
    context = {'stage':'candidate','gate':'middle','manifest':state['gate_manifests'][-1]['sha256']}
    with pytest.raises(SystemExit, match='unresolved'):Resume.admit_destination(state, context)


def test_retry_failed_requires_explicit_continuation_and_unknown_id_refuses_atomically(cli, repo, tmp_path, state_file):
    prepare(cli, repo, tmp_path)
    for args in (('--retry-failed',), ('--resume','--id','unknown')):
        before = state_file().read_bytes()
        invoke(cli, 'gates', 'run', '--stage', 'candidate', *args, ok=False)
        assert state_file().read_bytes() == before


def test_other_destination_cannot_launch_past_unresolved_owned_cleanup(cli, repo, tmp_path):
    _, release = prepare(cli, repo, tmp_path)
    release.write_text('success')
    invoke(cli, 'gates', 'run', '--stage', 'candidate')
    state = cli.state()
    entry = next(e for e in state['evidence']['entries'] if e['area'] == 'gate-candidate-middle')
    entry.update(status='INFRA', cleanup={'errors':['signal denied'], 'unresolved':True},
                 reconciliation={'note':'historical reconciliation cannot attest descendant cleanup'})
    context = {'stage':'candidate','gate':'last','manifest':state['gate_manifests'][-1]['sha256'],
               'resume':True,'explicit':True,'retry_failed':False}
    with pytest.raises(SystemExit, match='owned.*cleanup'):
        Resume.admit_destination(state, context)
    result = Resume.stage_report(state, 'candidate')
    assert not result['stage_ready'] and 'middle' in result['unresolved']


def test_resume_other_checks_never_approves_around_actual_architecture_failure(cli, repo, tmp_path, state_file):
    (repo/'svc/app.py').write_text('import forbidden_dependency\n')
    start(cli, repo)
    marker=tmp_path/'independent-check'
    argv=[sys.executable,'-c','from pathlib import Path; Path('+repr(str(marker))+').write_text("verified")']
    manifest(cli, tmp_path, argv)
    value=Gates.manifest(cli.state())
    architecture=next(g['id'] for g in value['gates'] if g['category']=='lint-imports' and g['applicability']=='APPLICABLE')
    invoke(cli, 'gates', 'run', '--stage', 'base')
    invoke(cli, 'gates', 'decision', '--id', architecture, '--action', 'fix',
           '--reason', 'The developer explicitly includes the demonstrated forbidden dependency repair.',
           '--source', 'Synthetic developer baseline-fix decision')
    invoke(cli, 'gates', 'run', '--stage', 'base', '--resume')
    invoke(cli, 'spec-gate', 'SPEC_READY')
    invoke(cli, 'classify', 'SMALL', '--designer', 'no', '--implementers', 'al-engineer')
    admit_planning(cli)
    invoke(cli, 'phase', 'IMPLEMENTATION')
    invoke(cli, 'phase', 'VERIFICATION')
    from evidence_helpers import plan_and_run_broad
    assert plan_and_run_broad(cli) == 0
    invoke(cli, 'gates', 'run', '--stage', 'candidate', ok=False)
    assert marker.read_text()=='verified'  # the other gates ran past the blocking failure (issue #33)
    _, output, _=invoke(cli, 'gates', 'run', '--stage', 'candidate', '--resume', ok=False)
    result=report(output)
    assert result['selected']==[] and result['retained_failed']==[architecture]
    assert not result['stage_ready']
    state=cli.state()
    failed=next(e for e in reversed(state['evidence']['entries']) if e['area']=='gate-candidate-'+architecture)
    assert failed['status']=='FAIL' and 'forbidden_dependency' in Path(failed['log']).read_text()
    before=state_file().read_bytes()
    code, out, err=invoke(cli, 'review-start', ok=False)
    assert 'candidate gate '+architecture+' requires passing evidence' in str(code)+out+err
    assert state_file().read_bytes()==before
    invoke(cli, 'approved', ok=False)


def test_stale_fix_after_public_replan_and_base_rerun_has_no_authority(cli, repo, tmp_path):
    prepare(cli, repo, tmp_path)
    (repo/'svc/app.py').write_text('x = 2\n')
    invoke(cli, 'gates', 'run', '--stage', 'base')
    invoke(cli, 'gates', 'decision', '--id', 'middle', '--action', 'fix',
           '--source', 'Explicit fixture developer instruction', '--reason', 'Fix this exact failure')
    invoke(cli, 'gates', 'run', '--stage', 'candidate', ok=False)
    prior = cli.state()
    gate=next(g for g in Gates.manifest(prior)['gates'] if g['id']=='middle')
    candidate_run=next(r for r in reversed(prior['gate_runs']) if r['gate']=='middle' and r['stage']=='candidate')
    assert Gates.gate_result(prior,Gates.manifest(prior),gate,'candidate',candidate_run['fingerprint'])=='failed'
    for field in ('manifest','base_oid','evidence'):
        stale=copy.deepcopy(prior);stale['gate_decisions']['middle'][field]='stale'
        assert Gates.gate_result(stale,Gates.manifest(stale),gate,'candidate',candidate_run['fingerprint'])=='accepted-existing-failure'
    stale_environment=copy.deepcopy(prior)
    next(r for r in reversed(stale_environment['gate_runs']) if r['gate']=='middle' and r['stage']=='base')['env_fingerprint']='changed'
    assert Gates.gate_result(stale_environment,Gates.manifest(stale_environment),gate,'candidate',candidate_run['fingerprint'])=='failed'
    new_failure=copy.deepcopy(prior);new_failure['gate_decisions']['middle']['manifest']='stale'
    failed=next(e for e in reversed(new_failure['evidence']['entries']) if e['area']=='gate-candidate-middle')
    log=tmp_path/'new-candidate-failure.log';log.write_text('new.py:1: error newly introduced violation\n')
    failed.update(log=str(log),log_sha256=Gates.L.file_sha(log))
    # This alternative history observed the new failure: publish its row as state save does.
    Exchange.produce(new_failure,'verification-result',failed['id'],failed,status='observed')
    assert Gates.gate_result(new_failure,Gates.manifest(new_failure),gate,'candidate',candidate_run['fingerprint'])=='failed'
    decision = copy.deepcopy(prior['gate_decisions']['middle'])
    replacement = Gates.manifest(prior)
    path = tmp_path/'replanned.json';path.write_text(json.dumps(replacement))
    invoke(cli, 'gates', 'plan', '--file', str(path))
    invoke(cli, 'gates', 'run', '--stage', 'base')
    current = cli.state()
    assert current['gate_decisions']['middle'] == decision
    assert current['gate_manifests'][-1]['sha256'] != decision['manifest']
    base = [e for e in current['evidence']['entries'] if e['area']=='gate-base-middle']
    assert len(base)==2 and all(e['status']=='FAIL' for e in base)
    assert base[-1]['id'] != decision['evidence']
    invoke(cli, 'gates', 'run', '--stage', 'candidate')
    assert cli.state()['gate_decisions']['middle'] == decision
    assert not Gates.candidate_gaps(cli.state())
