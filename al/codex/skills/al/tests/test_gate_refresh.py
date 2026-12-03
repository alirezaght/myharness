"""A planned edit to a rule file refreshes the gate manifest instead of demanding a replan."""
import json
from hook_regression_helpers import invoke
from batch5_helpers import state
from launcher_context import admit_planning


def implementing(cli,tmp,paths):
    invoke(cli,'start','--spec','Edit the planned project file without replanning.')
    invoke(cli,'spec-gate','SPEC_READY')
    invoke(cli,'classify','SMALL','--designer','no','--implementers','al-engineer')
    file=tmp/'paths.json';file.write_text(json.dumps(paths))
    invoke(cli,'gates','discover','--paths-file',str(file))
    invoke(cli,'gates','run','--stage','base')
    admit_planning(cli);invoke(cli,'phase','IMPLEMENTATION')
    invoke(cli,'writer','start','--id','first','--role','al-engineer','--files',','.join(paths))


def test_planned_rule_file_edit_refreshes_and_keeps_base_runs(cli,tmp_path,repo):
    implementing(cli,tmp_path,['svc/app.py','pyproject.toml'])
    before=state(cli);old=before['gate_manifests'][-1]['sha256']
    base={r['gate']:r['evidence'] for r in before.get('gate_runs',[]) if r['stage']=='base' and r['manifest']==old}
    (repo/'pyproject.toml').write_text((repo/'pyproject.toml').read_text()+'# planned edit\n')
    # Writer finish refreshes the planned rule edit once no writer is editing (issue #32).
    invoke(cli,'writer','finish','--id','first','--outcome','success')
    invoke(cli,'writer','start','--id','second','--role','al-engineer','--files','svc/app.py')
    s=state(cli)
    assert s['writers']['second']['state']=='ACTIVE'
    assert 'source rule changed: pyproject.toml' not in s['implementation_readiness']['obligations']
    new=s['gate_manifests'][-1]['sha256']
    assert new!=old and 'gate_recovery' not in s
    refresh=s['gate_refreshes'][-1]
    assert refresh['superseded']==old and refresh['manifest']==new
    assert any('pyproject.toml' in reason for reason in refresh['reasons'])
    carried={r['gate']:r['evidence'] for r in s['gate_runs'] if r['stage']=='base' and r['manifest']==new}
    assert carried and all(base[g]==e for g,e in carried.items())
    import al_gates
    assert not al_gates.base_gaps(s)


def test_unplanned_rule_source_still_needs_a_replan(cli,tmp_path,repo,state_file):
    implementing(cli,tmp_path,['svc/app.py'])
    invoke(cli,'writer','finish','--id','first','--outcome','success')
    (repo/'AGENTS.md').write_text('New repository instructions.\n')
    invoke(cli,'writer','start','--id','second','--role','al-engineer','--files','svc/app.py')
    current=state(cli)
    assert 'new repository rule source: AGENTS.md' in current['implementation_readiness']['obligations']
    assert 'gate_refreshes' not in current
    invoke(cli,'writer','finish','--id','second','--outcome','success')
    invoke(cli,'phase','VERIFICATION')
    before=state_file().read_bytes()
    out=invoke(cli,'review-start',ok=False)
    assert 'new repository rule source: AGENTS.md' in ''.join(out)
    assert state_file().read_bytes()==before and 'gate_refreshes' not in state(cli)


def test_gate_plan_warns_about_a_source_that_is_not_a_rule_file(cli,tmp_path,repo):
    """A hand-planned gate citing an ordinary file is admitted with a warning naming it (#24)."""
    import sys
    from hook_regression_helpers import begin
    from test_hook_batch6 import _manifest,_source
    begin(cli,tmp_path,repo)
    argv=[sys.executable,'-c','print("ok")']
    file=tmp_path/'foreign.json'
    file.write_text(json.dumps(_manifest(state(cli),source=_source(repo,'svc/app.py'),active='loc',argv=argv)))
    _,_,err=invoke(cli,'gates','plan','--file',str(file))
    assert ('warning: gate loc cites svc/app.py, which is not a repository rule file; '
            'review admission keeps it only while that file is unchanged') in err
    assert err.count('warning: gate ')==1
    (repo/'Makefile').write_text('loc:\n\ttrue\n')
    file.write_text(json.dumps(_manifest(state(cli),rule=_source(repo,'Makefile'),active='loc',argv=argv)))
    _,_,err=invoke(cli,'gates','plan','--file',str(file))
    assert 'warning: gate ' not in err


def test_recognised_rule_files():
    import al_gate_currency as C
    for path in ('AGENTS.md','svc/CLAUDE.md','pyproject.toml','svc/go.mod','Makefile','.gitlab-ci.yml',
                 '.github/workflows/quality.yml','.pre-commit-config.yaml','tox.ini','Jenkinsfile'):
        assert C.recognised_rule_file(path),path
    for path in ('svc/app.py','README.md','docs/guide.md'):
        assert not C.recognised_rule_file(path),path
    manifest={'gates':[{'id':'a','source':{'path':'svc/app.py','sha256':'1'*64}},
                       {'id':'b','source':{'path':'Makefile','sha256':'1'*64}},
                       {'id':'c','source':{'path':'.gitlab-ci.yml','sha256':'0'*64}},{'id':'d','source':None}]}
    assert C.foreign_gate_sources(manifest)==[('a','svc/app.py')]


def test_rediscovery_revalidates_unchanged_gate_without_reexecuting(cli, repo, tmp_path, run_state):
    import al_gates as Gates
    from al_gate_continuation import stage_report

    run_state('verified')
    hook = repo / '.githooks/pre-commit'
    hook.parent.mkdir(exist_ok=True)
    hook.write_text('echo checked\n')
    paths = tmp_path / 'paths.json'
    paths.write_text(json.dumps(['.githooks/pre-commit', 'svc/app.py']))
    invoke(cli, 'gates', 'discover', '--paths-file', str(paths))
    invoke(cli, 'gates', 'run', '--stage', 'candidate', '--id', 'hook', '--no-cache')
    before = cli.state()
    origin = before['gate_manifests'][-1]['sha256']
    original = next(row for row in before['gate_runs'] if row['gate'] == 'hook' and row['manifest'] == origin)
    entries = before['evidence']['entries']

    paths.write_text(json.dumps(['.gitignore']))
    invoke(cli, 'gates', 'discover', '--extend', 'current', '--paths-file', str(paths))
    current = cli.state()
    assert Gates.manifest(current)['paths'] != Gates.manifest(before)['paths']
    assert current['evidence']['entries'] == entries
    current_runs = [row for row in current['gate_runs'] if row['manifest'] == current['gate_manifests'][-1]['sha256']]
    assert any(row['gate'] == 'hook' and row['evidence'] == original['evidence']
               and row['revalidated_from'] == origin for row in current_runs)
    assert 'hook' in stage_report(current, 'candidate')['retained_valid']

    # Historical interruption after a retry reservation but before its gate-run record.
    import al_gate_refresh as Refresh
    reservation = {'manifest': origin, 'stage': 'candidate', 'gate': 'hook'}
    interrupted = {'id': 'E' + str(1 + max(int(e['id'][1:]) for e in entries)),
                   'gate_reservation': reservation, 'status': 'INFRA', 'interrupted': True}
    retry = dict(before, gate_runs=list(before['gate_runs']),
                 evidence=dict(before['evidence'], entries=[*entries, interrupted]))
    Refresh.revalidate_discovery(retry, before['gate_manifests'][-1], Gates.manifest(current),
                                 current['gate_manifests'][-1]['sha256'])
    assert retry['gate_runs'] == before['gate_runs']

    plan = tmp_path / 'resolved-manifest.json'
    plan.write_text(json.dumps(Gates.manifest(current)))
    invoke(cli, 'gates', 'plan', '--file', str(plan))
    current = cli.state()
    assert 'hook' in stage_report(current, 'candidate')['retained_valid']
    assert current['evidence']['entries'] == entries
    # A row referencing a missing issuing destination supplies no evidence.
    without_origin = dict(current, gate_runs=[r for r in current['gate_runs'] if r != original])
    assert 'hook' in stage_report(without_origin, 'candidate')['unexecuted']

    (repo / 'svc/app.py').write_text('value = "changed after verification"\n')
    assert 'hook' in stage_report(cli.state(), 'candidate')['unexecuted']
    hook.write_text('echo altered check\n')
    invoke(cli, 'gates', 'discover', '--extend', 'current', '--paths-file', str(paths))
    replaced = cli.state()
    assert not any(row['manifest'] == replaced['gate_manifests'][-1]['sha256'] and row['gate'] == 'hook'
                   for row in replaced['gate_runs'])
    assert replaced['evidence']['entries'] == entries


def test_verify_reports_unplanned_rule_before_starting_a_gate_sweep(cli, repo, run_state):
    run_state('verified')
    before = cli.state()['gate_runs']
    (repo / 'AGENTS.md').write_text('Check the service using its repository commands.\n')
    code, out, err = invoke(cli, 'verify', ok=False)
    assert 'replanning before the gate sweep' in str(code) + out + err
    assert 'new repository rule source: AGENTS.md' in str(code) + out + err
    assert 'gates discover --extend current --paths-file' in str(code) + out + err
    assert cli.state()['gate_runs'] == before


def test_verify_rechecks_writer_ownership_after_running_broad_evidence(cli, run_state, monkeypatch):
    import sys
    import al_intent as Intent

    run_state('implemented')
    invoke(cli, 'evidence', 'plan', '--area', 'suite', '--tier', 'broad', '--kind', 'check',
           '--scope', 'svc/app.py', '--', sys.executable, '-c', "print('verified')")
    run_areas = Intent.run_areas

    def start_writer_after_checks(*args):
        result = run_areas(*args)
        invoke(cli, 'writer', 'start', '--id', 'joined', '--role', 'al-engineer', '--files', 'svc/app.py')
        return result

    monkeypatch.setattr(Intent, 'run_areas', start_writer_after_checks)
    before = cli.state()['gate_manifests']
    code, out, err = invoke(cli, 'verify', ok=False)
    assert 'verify blocked: writer joined is ACTIVE' in str(code) + out + err
    assert cli.state()['gate_manifests'] == before


def test_verify_rediscovers_new_planned_directory_without_carrying_pass(cli, repo, tmp_path, run_state):
    import al_gate_currency as currency
    import al_gate_refresh as refresh
    import al_artifacts

    run_state('planned')
    # A stable CI command with repository-wide scope, like the public benchmark.
    # The fixture's package-specific architecture gate would change executable scope.
    (repo / 'pyproject.toml').write_text('[project]\nname="al-fixture"\ndependencies=[]\n')
    (repo / '.gitlab-ci.yml').write_text('unit:\n  script:\n    - python3 -m pytest\n')
    paths = tmp_path / 'planned-paths.json'
    paths.write_text(json.dumps(['svc/app.py', 'pyproject.toml', '.gitlab-ci.yml', 'tests']))
    invoke(cli, 'gates', 'discover', '--paths-file', str(paths))
    (repo / 'tests').mkdir(exist_ok=True)
    (repo / 'tests/test_service.py').write_text('def test_service():\n    assert 1 + 1 == 2\n')
    st = cli.state()
    refusal = currency.check(st)
    assert refusal['reasons'] == [currency.REQUIREMENTS]
    previous = st['gate_manifests'][-1]
    assert refresh.refresh_verification_scope(dict(st, gate_recovery={'replacement_manifest': previous['sha256']}), refusal) == refusal
    assert refresh.refresh_verification_scope(st, refusal)['current']
    replacement = st['gate_manifests'][-1]
    assert previous != replacement and 'tests/test_service.py' in al_artifacts.read_json(replacement)['paths']
    # The same paths do not suffice if an executable gate or its coverage obligation changes.
    import copy
    old = al_artifacts.read_json(previous)
    for change in ('gate', 'binding'):
        changed = copy.deepcopy(al_artifacts.read_json(replacement))
        if change == 'gate':
            executable = next(g for g in changed['gates'] if g['applicability'] == 'APPLICABLE')
            executable['scope'] = ['tests/test_service.py']
        else:
            binding = changed['service_coverage']['assessment']['required_bindings'][0]
            binding['required_scope'] = ['tests/test_service.py']
        assert not refresh._same_verification_contract(old, changed)
    assert st['gate_refreshes'][-1]['superseded'] == previous['sha256']
    assert not any(run['manifest'] == replacement['sha256'] for run in st.get('gate_runs', []))
    (repo / 'unplanned.py').write_text('x = 1\n')
    drift = currency.check(st)
    assert not refresh.refresh_verification_scope(st, drift)['current']
    assert st['gate_manifests'][-1] == replacement
