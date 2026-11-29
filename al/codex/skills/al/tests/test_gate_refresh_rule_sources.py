"""Issue #32: a writer's edit to a sourced rule file refreshes the gates instead of making them INFRA.

A writer documents a unit's new behaviour in the unit's nested AGENTS.md. After `writer finish`
and the phase steps, gates run against a refreshed manifest; none ends INFRA with 'source rule
changed before launch'. When a refresh cannot run, `gates run` stops before any gate with one
message naming the changed sources and the recovery commands."""
import json
import subprocess
from hook_regression_helpers import invoke
from batch5_helpers import state
from launcher_context import admit_planning


def _commit(repo, rel, text):
    (repo/rel).write_text(text)
    for args in (('add', rel), ('-c', 'user.name=t', '-c', 'user.email=t@t', 'commit', '-qm', 'nested rules')):
        subprocess.run(['git', *args], cwd=repo, check=True, capture_output=True)


def _implementing(cli, tmp, repo, paths):
    _commit(repo, 'svc/AGENTS.md', 'Service instructions.\n')
    invoke(cli, 'start', '--spec', 'Change the service and document it in its AGENTS.md.')
    invoke(cli, 'spec-gate', 'SPEC_READY')
    invoke(cli, 'classify', 'SMALL', '--designer', 'no', '--implementers', 'al-engineer')
    file = tmp/'paths.json'; file.write_text(json.dumps(paths))
    invoke(cli, 'gates', 'discover', '--paths-file', str(file))
    invoke(cli, 'gates', 'run', '--stage', 'base')
    admit_planning(cli); invoke(cli, 'phase', 'IMPLEMENTATION')
    invoke(cli, 'writer', 'start', '--id', 'w1', '--role', 'al-engineer', '--files', ','.join(paths))


def _sourced(st):
    import al_artifacts as A
    return {r['path'] for r in A.read_json(st['gate_manifests'][-1])['rules']}


def _no_infra(out):
    text = ''.join(out[1:])
    assert 'source rule changed before launch' not in text
    assert 'INFRA' not in text


def test_nested_instruction_edit_refreshes_at_writer_finish_and_gates_run(cli, tmp_path, repo):
    _implementing(cli, tmp_path, repo, ['svc/app.py', 'svc/AGENTS.md'])
    before = state(cli); old = before['gate_manifests'][-1]['sha256']
    assert 'svc/AGENTS.md' in _sourced(before)
    (repo/'svc/app.py').write_text('x = 2\n')
    (repo/'svc/AGENTS.md').write_text('Service instructions.\nThe service now returns 2.\n')
    invoke(cli, 'writer', 'finish', '--id', 'w1', '--outcome', 'success')
    after = state(cli)
    assert after['gate_manifests'][-1]['sha256'] != old
    assert any('svc/AGENTS.md' in r for r in after['gate_refreshes'][-1]['reasons'])
    invoke(cli, 'phase', 'FINALIZATION'); invoke(cli, 'phase', 'VERIFICATION')
    _no_infra(invoke(cli, 'gates', 'run', '--stage', 'base'))
    _no_infra(invoke(cli, 'gates', 'run', '--stage', 'candidate'))


def test_sourced_rule_outside_planned_file_entries_refreshes_at_phase_step(cli, tmp_path, repo):
    # The plan names only the code file; the unit's AGENTS.md is sourced by discovery, not planned.
    _implementing(cli, tmp_path, repo, ['svc/app.py'])
    before = state(cli); old = before['gate_manifests'][-1]['sha256']
    assert 'svc/AGENTS.md' in _sourced(before)
    invoke(cli, 'writer', 'finish', '--id', 'w1', '--outcome', 'success')
    # Edited outside any writer: the next phase step refreshes it.
    (repo/'svc/AGENTS.md').write_text('Service instructions, revised.\n')
    invoke(cli, 'phase', 'FINALIZATION')
    assert state(cli)['gate_manifests'][-1]['sha256'] != old
    invoke(cli, 'phase', 'VERIFICATION')
    _no_infra(invoke(cli, 'gates', 'run', '--stage', 'candidate'))


def test_gates_run_refreshes_itself_before_materialising(cli, tmp_path, repo):
    _implementing(cli, tmp_path, repo, ['svc/app.py', 'svc/AGENTS.md'])
    invoke(cli, 'writer', 'finish', '--id', 'w1', '--outcome', 'success')
    invoke(cli, 'phase', 'FINALIZATION'); invoke(cli, 'phase', 'VERIFICATION')
    old = state(cli)['gate_manifests'][-1]['sha256']
    (repo/'svc/AGENTS.md').write_text('Edited after the last step.\n')
    out = invoke(cli, 'gates', 'run', '--stage', 'candidate')
    _no_infra(out)
    assert 'gates refreshed' in ''.join(out[1:])
    assert state(cli)['gate_manifests'][-1]['sha256'] != old


def test_gates_run_refuses_once_with_recovery_when_refresh_cannot_run(cli, tmp_path, repo, monkeypatch):
    _implementing(cli, tmp_path, repo, ['svc/app.py', 'svc/AGENTS.md'])
    invoke(cli, 'writer', 'finish', '--id', 'w1', '--outcome', 'success')
    invoke(cli, 'phase', 'FINALIZATION'); invoke(cli, 'phase', 'VERIFICATION')
    before = state(cli)
    import al_gate_refresh
    monkeypatch.setattr(al_gate_refresh, 'refresh', lambda st: {'current': False, 'reasons': ['blocked'], 'paths': []})
    (repo/'svc/AGENTS.md').write_text('Edited after the last step.\n')
    out = ''.join(map(str, invoke(cli, 'gates', 'run', '--stage', 'candidate', ok=False)))
    assert 'svc/AGENTS.md' in out
    assert 'gates discover --extend current --paths-file' in out and 'gates plan' in out
    assert 'INFRA' not in out and out.count('source rule changed') <= 1
    after = state(cli)
    assert after['gate_manifests'] == before['gate_manifests']
    assert len(after['evidence']['entries']) == len(before['evidence']['entries'])


def _removed_case():
    import al_coverage_relevance as R
    import al_gate_currency as C
    uncertainty={'code':'uncertain-artifact-classification','unit':None,'path':'.','target':None}
    projection={'schema_version':2,'selected_services':['.'],'relevant_uncertainty_ids':[],
                'relevant_gap_ids':[],'relevant_obligation_ids':['g'],'required_binding_ids':['g'],
                'task_inventory':{},'relevant_ci_ids':[],'dependency_semantic_sha256':'deps',
                'ci_requirements_sha256':'ci','question':{'changed_paths':['Makefile','svc/app.py'],
                'governing_source_refs':[{'path':'Makefile'}]}}
    binding={'id':'g','argv':['check'],'cwd':'.','env_names':[],'required_scope':['.','Makefile'],
             'source_chain':[{'sha256':'source'}],'runner_resource':{'sha256':'runner'},
             'obligation_ids':['g'],'execution_signature':'old'}
    import copy
    manifest={'rules':[{'path':'Makefile'}],'gates':[],
              'service_coverage':{'projection':projection,'assessment':{'required_bindings':[binding]}}}
    current={'paths':['Makefile','svc/app.py'],'repository_facts':{'enumeration':{'absent_paths':['Makefile']},'dependencies':{
             'unclassified_artifact_paths':['Makefile'],'uncertainties':[uncertainty]}},
             'service_coverage':{'gaps':[],'required_bindings':[copy.deepcopy(binding)]},
             'relevance_projection':copy.deepcopy(projection)}
    current['relevance_projection']['question']['governing_source_refs']=[]
    current['relevance_projection']['relevant_uncertainty_ids']=[R.record_id(uncertainty)]
    current['service_coverage']['required_bindings'][0].update(required_scope=['.'],execution_signature='new')
    return manifest,current,['source rule missing: Makefile',C.REQUIREMENTS,
                            'sourced execution requirements changed; rediscover repository gates']


def test_removed_rule_requires_complete_causal_witness():
    import copy
    import al_gate_currency as C
    m,n,reasons=_removed_case()
    assert C._removed_rules(m,n,reasons)
    for value in (None,[],['Makefile','data.bin'],['.'],[None],'Makefile'):
        changed=copy.deepcopy(n);changed['repository_facts']['dependencies']['unclassified_artifact_paths']=value
        assert not C._removed_rules(m,changed,reasons)
    for key,value in [('argv',['other']),('cwd','svc'),('env_names',['TOKEN']),
                      ('source_chain',[{'sha256':'changed'}]),('runner_resource',{'sha256':'changed'}),
                      ('obligation_ids',['other']),('required_scope',[])]:
        changed=copy.deepcopy(n);changed['service_coverage']['required_bindings'][0][key]=value
        assert not C._removed_rules(m,changed,reasons),key
    for key,value in [('selected_services',['svc']),('dependency_semantic_sha256','new'),
                      ('ci_requirements_sha256','new'),('relevant_gap_ids',['gap'])]:
        changed=copy.deepcopy(n);changed['relevance_projection'][key]=value
        assert not C._removed_rules(m,changed,reasons),key
    changed=copy.deepcopy(n);changed['repository_facts']['enumeration']['absent_paths']=[]
    assert not C._removed_rules(m,changed,reasons)
    assert not C._removed_rules(m,n,reasons+['coverage implementation policy changed; rediscover repository gates'])


def test_artifact_provenance_collects_all_contributors():
    from types import SimpleNamespace
    import al_python_imports as P
    scan=SimpleNamespace(paths=['a.unknown','b.unknown','c.csv'],files={'a.unknown':b'', 'b.unknown':b''},
                         base={},members=[],rules={})
    paths=set();rows,unknown=P.artifact_consumers(scan,{}, {},unclassified_paths=paths)
    assert unknown and not rows and paths=={'a.unknown','b.unknown','c.csv'}
    assert P.artifact_consumers(scan,{}, {})==(rows,unknown)


def test_removed_rule_failures_do_not_publish_partial_state(monkeypatch):
    import copy
    import al_gate_refresh as R
    m,n,reasons=_removed_case()
    st={'session_id':'test','gate_manifests':[{'sha256':'old'}]}
    currency={'current':False,'pathless':True,'paths':['Makefile'],
              'reasons':reasons,'removed_sourced_rules':True}
    monkeypatch.setattr(R,'_stale',lambda *a:['Makefile'])
    monkeypatch.setattr(R,'_unsettled',lambda *a:None)
    monkeypatch.setattr(R.Currency,'check',lambda *a:currency)
    monkeypatch.setattr(R.A,'read_json',lambda *a:m)
    m['paths']=['svc/app.py'];m['gates']=[]
    before=copy.deepcopy(st)
    def refused(*a,**kw):raise SystemExit('rediscovery refused')
    monkeypatch.setattr(R.D,'discover',refused)
    assert R.settle(st)['blocked'] and st==before
    monkeypatch.setattr(R.D,'discover',lambda *a,**kw:copy.deepcopy(m))
    monkeypatch.setattr(R.D,'validate_manifest',refused)
    assert R.settle(st)['blocked'] and st==before


def test_scope_change_carries_no_old_base_or_decision():
    import copy
    import al_gate_refresh as R
    gate={'id':'g','scope':['svc','Makefile']}
    old={'gates':[gate]};new=copy.deepcopy(old);new['gates'][0]['scope']=['svc']
    st={'gate_runs':[{'manifest':'old','stage':'base','gate':'g','evidence':'E1'}],
        'gate_decisions':{'g':{'manifest':'old','action':'fix'}}}
    before=copy.deepcopy(st)
    assert R._carry(st,old,'old',new,'new')==[] and st==before


def test_mixed_python_go_facts_forward_provenance(repo):
    import subprocess
    import al_repository_facts as F
    (repo/'backend').mkdir()
    (repo/'backend/go.mod').write_text('module example.invalid/app\n\ngo 1.22\n')
    (repo/'backend/main.go').write_text('package main\nfunc main() {}\n')
    base=subprocess.check_output(['git','rev-parse','HEAD'],cwd=repo,text=True).strip()
    facts=F.collect(repo,base_oid=base,paths=['svc/app.py','backend/main.go','missing.bin'],opaque=set())
    deps=facts['dependencies']
    assert deps['unclassified_artifact_paths']==['missing.bin']
    assert any('go' in u['languages'] for u in facts['units'])
    assert any('python' in u['languages'] for u in facts['units'])
    assert any(u['code']=='uncertain-artifact-classification' for u in deps['uncertainties'])
    assert F.semantic_requirements(facts)['dependencies']['unclassified_artifact_paths']==['missing.bin']



def test_tracked_rule_question_addition_is_exact():
    import copy
    import al_gate_currency as C
    m,n,reasons=_removed_case()
    m['service_coverage']['projection']['question']['changed_paths']=['svc/app.py']
    assert C._removed_rules(m,n,reasons)
    for paths in (['Makefile','svc/app.py','other.py'],['Makefile'],['svc/app.py','existing-rule'],
                  ['svc/app.py','unsourced-rule'],['svc/app.py','absent.bin']):
        changed=copy.deepcopy(n);changed['relevance_projection']['question']['changed_paths']=paths
        assert not C._removed_rules(m,changed,reasons),paths
    for key,value in [('affected_source_paths',['other.py']),('anticipated_paths',['other.py']),
                      ('directory_paths',['svc']),('selected_service_ids',['svc']),
                      ('ci_context_binding','new'),('comparison_bindings',['new']),('kind','comparison')]:
        changed=copy.deepcopy(n);changed['relevance_projection']['question'][key]=value
        assert not C._removed_rules(m,changed,reasons),key
    for defect in ('existing','unsourced','unrecognized'):
        old=copy.deepcopy(m);changed=copy.deepcopy(n)
        if defect=='existing':changed['repository_facts']['enumeration']['absent_paths']=[]
        elif defect=='unsourced':old['rules']=[]
        else:
            old['rules']=[{'path':'absent.bin'}]
            assert not C._removed_rules(old,changed,['source rule missing: absent.bin',*reasons[1:]])
            continue
        assert not C._removed_rules(old,changed,reasons)



def test_removed_rule_witness_does_not_read_facts_without_missing_source():
    import al_gate_currency as C
    class Unused(dict):
        def __getitem__(self,key):raise AssertionError('irrelevant witness input read: '+key)
    manifest,current=Unused(),Unused()
    for reasons in ([],[C.REQUIREMENTS]):
        assert C._removed_rules(manifest,current,reasons) is False
    assert manifest=={} and current=={}


def _writer_adds_rule_file(cli, repo, run_state, declare_rule):
    """A writer that creates pytest.ini (and a new module) outside the planned gate paths."""
    import json as _json
    run_state("implemented")
    files = "svc/app.py,svc/extra.py" + (",pytest.ini" if declare_rule else "")
    assert cli("writer", "start", "--id", "eng", "--role", "al-engineer", "--files", files)[0] == 0
    (repo / "svc/extra.py").write_text("Y = 2\n")
    (repo / "svc/app.py").write_text("x = 2\n")
    if declare_rule:
        (repo / "pytest.ini").write_text("[pytest]\naddopts = -q\n")
    assert cli("writer", "finish", "--id", "eng", "--outcome", "success")[0] == 0
    if not declare_rule:
        (repo / "pytest.ini").write_text("[pytest]\naddopts = -q\n")   # nobody admitted to write it
    return _json.loads(cli("show")[1])


def test_rule_files_a_writer_declared_refresh_the_gates_without_replanning(cli, repo, run_state):
    """#184: the gates follow a rule file this run's writer was admitted to create: at writer
    finish AL rediscovers over the planned paths plus the writer's declared files, and the
    refreshed manifest is current, so review needs no manual replanning."""
    import al_artifacts as A
    import al_gate_currency as Currency
    import al_store
    state = _writer_adds_rule_file(cli, repo, run_state, declare_rule=True)
    refreshed = state["gate_refreshes"][-1]
    assert "new repository rule source: pytest.ini" in refreshed["reasons"]
    assert refreshed["added_paths"] == ["pytest.ini"]   # the rule file only, not the writer's code
    planned = A.read_json(state["gate_manifests"][-2])["paths"]
    after = set(A.read_json(state["gate_manifests"][-1])["paths"])
    assert set(planned) | {"pytest.ini"} <= after   # planned coverage kept; discovery adds the change's own files
    assert Currency.check(al_store.load(state["session_id"]))["current"]
    # The same decision on the state before the refresh: it widens only for the requirement
    # changes such a rule causes, never for anything else that needs a plan.
    import al_gate_refresh as Refresh
    before = dict(al_store.load(state["session_id"]), gate_manifests=state["gate_manifests"][:-1])
    stale = {"current": False, "paths": ["pytest.ini"], "pathless": True,
             "reasons": ["new repository rule source: pytest.ini", Currency.REQUIREMENTS, Refresh.EXECUTION]}
    assert Refresh.writer_widening(before, stale) == ["pytest.ini"]
    assert Refresh.writer_widening(before, dict(stale, paths=["svc/app.py"])) is None          # every stale rule planned
    assert Refresh.writer_widening(before, dict(stale, removed_sourced_rules=True)) is None
    assert Refresh.writer_widening(before, dict(stale, reasons=stale["reasons"] + ["new touched unit requires replanning: web"])) is None
    assert Refresh.writer_widening(before, dict(stale, paths=["pytest.ini", "tox.ini"])) is None


def test_a_rule_file_no_writer_declared_still_needs_a_plan(cli, repo, run_state):
    import al_gate_currency as Currency
    import al_gate_refresh as Refresh
    import al_store
    state = _writer_adds_rule_file(cli, repo, run_state, declare_rule=False)
    st = al_store.load(state["session_id"])
    stale = Currency.check(st)
    assert not stale["current"] and "new repository rule source: pytest.ini" in stale["reasons"]
    assert Refresh.writer_widening(st, stale) is None and not Refresh.refreshable(st, stale)
    assert not Refresh.settle(st)["refreshed"]
    assert not Currency.check(st)["current"]


def test_a_rule_like_file_discovery_does_not_read_never_blocks_gates(cli, repo, run_state):
    """Review of #184: a writer-declared file with a rule-like name that discovery does not read
    as a rule (docs/requirements.txt) is only a candidate; it never refuses gates or phases."""
    import json as _json
    import al_gate_refresh as Refresh
    import al_store
    run_state("implemented")
    assert cli("writer", "start", "--id", "eng", "--role", "al-engineer", "--files", "svc/app.py,docs/requirements.txt")[0] == 0
    (repo / "docs").mkdir(exist_ok=True)
    (repo / "docs/requirements.txt").write_text("sphinx\n")
    (repo / "svc/app.py").write_text("x = 3\n")
    assert cli("writer", "finish", "--id", "eng", "--outcome", "success")[0] == 0
    st = al_store.load(_json.loads(cli("show")[1])["session_id"])
    assert Refresh._writer_rules(st) == []
    assert Refresh.settle(st) == {"stale": [], "refreshed": False, "blocked": None}
    # Even a writer rule discovery does read never blocks when its refresh cannot make the
    # manifest current: the state stays as before #184 and review names what needs a plan.
    real = Refresh._writer_rules
    Refresh._writer_rules = lambda state: ["pytest.ini"]
    original = Refresh.refresh
    Refresh.refresh = lambda state: {"current": False, "reasons": ["new touched unit requires replanning: web"]}
    try:
        assert Refresh.settle(st) == {"stale": [], "refreshed": False, "blocked": None}
    finally:
        Refresh._writer_rules, Refresh.refresh = real, original
    assert cli("phase", "VERIFICATION")[0] == 0


def test_a_planned_rule_file_a_writer_declares_and_creates_refreshes_without_replanning(cli, tmp_path, repo):
    """A rule file inside the planned paths that does not exist yet (requirements.txt) and that the
    run's writer declares and creates: gate currency names it as a new repository rule source plus
    the requirement changes it causes. That is the writer's own admitted change, so AL refreshes the
    gates over the same planned paths (nothing outside the plan is added) and nothing needs a plan."""
    import al_gate_currency as Currency
    import al_gate_refresh as Refresh
    import al_store
    _implementing(cli, tmp_path, repo, ['svc/app.py', 'requirements.txt'])
    before = state(cli)
    assert not (repo/'requirements.txt').exists()
    (repo/'svc/app.py').write_text('x = 2\n')
    (repo/'requirements.txt').write_text('requests==2.31.0\n')
    st = al_store.load(before['session_id'])
    stale = Currency.check(st)
    assert 'new repository rule source: requirements.txt' in stale['reasons'] and stale['pathless']
    assert Refresh.writer_widening(st, stale) == []      # in-plan: no path is added
    assert Refresh.refreshable(st, stale)
    out = invoke(cli, 'writer', 'finish', '--id', 'w1', '--outcome', 'success')
    assert 'replanning' not in ''.join(out[1:])
    after = state(cli)
    refreshed = after['gate_refreshes'][-1]
    assert 'new repository rule source: requirements.txt' in refreshed['reasons'] and 'added_paths' not in refreshed
    assert A_paths(after, -1) == A_paths(before, -1)
    assert Currency.check(al_store.load(after['session_id']))['current']
    invoke(cli, 'phase', 'FINALIZATION'); invoke(cli, 'phase', 'VERIFICATION')
    _no_infra(invoke(cli, 'gates', 'run', '--stage', 'candidate'))


def test_a_planned_rule_file_no_writer_declared_still_needs_a_plan(cli, tmp_path, repo):
    import al_gate_currency as Currency
    import al_gate_refresh as Refresh
    import al_store
    _commit(repo, 'svc/AGENTS.md', 'Service instructions.\n')
    invoke(cli, 'start', '--spec', 'Change the service and document it in its AGENTS.md.')
    invoke(cli, 'spec-gate', 'SPEC_READY')
    invoke(cli, 'classify', 'SMALL', '--designer', 'no', '--implementers', 'al-engineer')
    file = tmp_path/'paths.json'; file.write_text(json.dumps(['svc/app.py', 'requirements.txt']))
    invoke(cli, 'gates', 'discover', '--paths-file', str(file))
    invoke(cli, 'gates', 'run', '--stage', 'base')
    admit_planning(cli); invoke(cli, 'phase', 'IMPLEMENTATION')
    # The writer is admitted for the code file only; the planned rule file appears unowned.
    invoke(cli, 'writer', 'start', '--id', 'w1', '--role', 'al-engineer', '--files', 'svc/app.py')
    (repo/'requirements.txt').write_text('requests==2.31.0\n')
    st = al_store.load(state(cli)['session_id'])
    stale = Currency.check(st)
    assert 'new repository rule source: requirements.txt' in stale['reasons']
    assert Refresh.writer_widening(st, stale) is None and not Refresh.refreshable(st, stale)
    # A declared rule plus an undeclared one outside the plan, or another reason, still needs a plan.
    owned = dict(st, writers={'w1': dict(st['writers']['w1'], files=['svc/app.py', 'requirements.txt'])})
    assert Refresh.writer_widening(owned, stale) == []
    assert Refresh.writer_widening(owned, dict(stale, paths=stale['paths'] + ['tox.ini'],
                                               reasons=stale['reasons'] + ['new repository rule source: tox.ini'])) is None
    assert Refresh.writer_widening(owned, dict(stale, reasons=stale['reasons'] + ['new touched unit requires replanning: web'])) is None
    assert Refresh.writer_widening(owned, dict(stale, removed_sourced_rules=True)) is None


def A_paths(st, index):
    import al_artifacts as A
    return A.read_json(st['gate_manifests'][index])['paths']
