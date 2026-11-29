"""Coverage proof cannot substitute for current requirements or passing gates."""
from copy import deepcopy
import json
import pytest
import al_gate_currency as Currency
from al_repository_facts import digest
from conftest import _git
from hook_regression_helpers import invoke
from test_service_coverage import seed,start,discover,plan,put,unit,reports_uncertain_dependents
from launcher_context import admit_planning


def seeded_started(cli,repo,run_state):
    """The coverage fixture (seed) with a started SMALL run, built once per process."""
    def build():
        seed(repo);start(cli)
    run_state('coverage-seeded-started',build)


def refusals(st,manifests):
    """Which forged manifests the `gates plan` validation refuses (one inventory for all)."""
    import al_gate_discovery as Discovery
    import al_gate_inventory as Inventory
    refused={}
    with Inventory.reuse_inventories():
        for name,manifest in manifests.items():
            try:Discovery.validate_manifest(st,manifest);refused[name]=False
            except SystemExit:refused[name]=True
    return refused


TAMPERING=['argv','selector','cwd','required','scope','env','source','selected','potential','complete','adapter','signature']


def tampered(m,mutation):
    m=deepcopy(m);gate=next(g for g in m['gates'] if g.get('obligation_ids'))
    if mutation=='argv':gate['argv']=['true']
    elif mutation=='selector':gate['argv'][-1]='services/b'
    elif mutation=='cwd':gate['cwd']='services/a'
    elif mutation=='required':gate['required']=False
    elif mutation=='scope':gate['scope']=['services/a/src/app.py']
    elif mutation=='env':gate['env_names']=['NOT_A_REQUIRED_ENV'] # extra names are conservative, valid
    elif mutation=='source':gate['source']=m['rules'][-1]
    elif mutation=='selected':m['service_coverage']['assessment']['selected_services']=[]
    elif mutation=='potential':m['service_coverage']['assessment']['potential_services']=[]
    elif mutation=='complete':m['service_coverage']['assessment']['outcome']='exhaustive'
    elif mutation=='adapter':m['service_coverage']['adapter']['version']=999
    elif mutation=='signature':gate['execution_signature']='0'*64
    return m


def test_manifest_tampering_refuses_without_state_mutation(cli,repo,tmp_path,state_file,run_state):
    seeded_started(cli,repo,run_state)
    st,m=discover(cli,tmp_path,['services/a/src/app.py'])
    # Every forged field is refused by the plan validation; the discovered manifest and an extra
    # (conservative) env name are accepted.
    forged={mutation:tampered(m,mutation) for mutation in TAMPERING};forged['unchanged']=m
    assert refusals(st,forged)=={name:name not in {'env','unchanged'} for name in forged}
    # The public command refuses a forged manifest without touching run state.
    p=tmp_path/'forged.json';p.write_text(json.dumps(tampered(m,'signature')));before=state_file().read_bytes()
    invoke(cli,'gates','plan','--file',str(p),ok=False)
    assert state_file().read_bytes()==before


def test_unestablished_checks_are_unverified_notes_in_and_outside_the_change_reach(cli,repo,tmp_path,state_file):
    # services/a literally imports the changed module (in scope); services/b is selected only
    # through dependency uncertainty, so its missing check is a verification note (#15).
    seed(repo);unit(repo,'services/a','import common\n',check=False);unit(repo,'services/b',check=False)
    put(repo,'packages/shared/src/common.py','__import__(unknown_name)\n');start(cli)
    _,m=discover(cli,tmp_path,['packages/shared/src/common.py']);a=m['service_coverage']['assessment']
    assert a['outcome']=='incomplete' and a['enumeration']['status']=='complete'
    assert {g['unit'] for g in a['gaps']}=={'services/a'}
    assert 'services/b' in {g['unit'] for g in a['coverage_notes']}
    plan(cli,repo,tmp_path,['packages/shared/src/common.py'])
    # A check AL cannot establish is unverified (#157): the plan is admitted without debt.
    from launcher_context import _reports
    packet=json.loads(invoke(cli,'planning','packet')[1])
    report=tmp_path/'planning.json';report.write_text(json.dumps(_reports().report_for(packet)))
    response=json.loads(invoke(cli,'planning','report','--file',str(report))[1])
    invoke(cli,'planning','admit','--file',response['materialized_obligations']['stored_path'])
    st=json.loads(cli('show')[1])
    assert st['proof_admission']['status']=='admitted' and st['phase']=='PLANNING'
    obligations=st.get('implementation_readiness',{}).get('obligations',[])
    assert not any(o.startswith('coverage incomplete') for o in obligations)
    # The admitted plan leaves the run where an ordinary scoped writer starts directly:
    # writer start records the documented PLANNING -> IMPLEMENTATION edge itself.
    code,out,err=invoke(cli,'writer','start','--id','scoped','--role','al-engineer','--files','packages/shared/src/common.py')
    assert 'IMPLEMENTATION entered by writer start' in out
    st=json.loads(cli('show')[1])
    assert st['phase']=='IMPLEMENTATION' and st['writers']['scoped']['state']=='ACTIVE'
    assert not any(o.startswith('coverage incomplete:') for o in st.get('implementation_readiness',{}).get('obligations',[]))
    invoke(cli,'writer','finish','--id','scoped','--outcome','success')
    invoke(cli,'phase','VERIFICATION')
    code,out,err=invoke(cli,'review-start',ok=False)
    # Final proof no longer refuses for a check AL cannot establish; other proof still applies.
    assert 'coverage incomplete' not in str(code)+out+err
    status=json.loads(cli('gates','status')[1])
    assert not status['coverage_blockers']
    notes=status['coverage_notes']
    assert any(n.startswith('coverage unverified') and 'missing-check: services/a' in n for n in notes),notes
    assert any(n.startswith('coverage note (outside') and 'services/b' in n for n in notes),notes


def test_designer_route_writer_refusal_names_the_next_phase_command(cli,repo,tmp_path,state_file):
    seed(repo)
    invoke(cli,'start','--spec','Implement the scoped change and prove service coverage before verified completion.')
    writer=('writer','start','--id','w','--role','al-engineer','--files','services/a/src/app.py')
    code,out,err=invoke(cli,*writer,ok=False)
    assert '`spec-gate SPEC_READY`' in str(code)+out+err
    invoke(cli,'spec-gate','SPEC_READY')
    invoke(cli,'classify','COMPLEX','--designer','yes','--implementers','al-engineer','--reason','Coupled state invariant needs pseudocode.','--hard-part','invariant: coupled coverage state')
    before=state_file().read_bytes()
    code,out,err=invoke(cli,*writer,ok=False)
    assert '`phase PSEUDOCODE`' in str(code)+out+err and state_file().read_bytes()==before
    invoke(cli,'phase','PSEUDOCODE')
    invoke(cli,*writer)
    assert json.loads(cli('show')[1])['phase']=='IMPLEMENTATION'


def _facts_with_unit_gaps(repo,paths):
    import al_repository_facts as Facts
    facts=Facts.collect(repo,base_oid=None,paths=paths,opaque=[])
    for owner in ('services/a','services/b'):
        facts['checks']['gaps'].append({'code':'package-execution-pending','path':owner+'/package.json','unit':owner,
                                        'category':'ci','reason':'package script execution is not supported'})
    return facts


def test_untouched_unit_check_gaps_are_not_task_obligations(repo):
    import al_service_coverage as Coverage
    seed(repo)
    # A change inside services/b leaves services/a's own check gap deferred (still a
    # visible global diagnostic); a shared-package change widens through its consumers.
    assessment=Coverage.assess(_facts_with_unit_gaps(repo,['services/b/src/app.py']))
    assert assessment['selected_services']==['services/b']
    assert {g['unit'] for g in assessment['gaps'] if g['code']=='package-execution-pending'}=={'services/b'}
    assert assessment['global_inventory']['status']=='incomplete'
    widened=Coverage.assess(_facts_with_unit_gaps(repo,['packages/shared/src/common.py']))
    assert widened['selected_services']==['services/a']
    assert {g['unit'] for g in widened['gaps'] if g['code']=='package-execution-pending'}=={'services/a'}


def _structure_gaps(repo,paths):
    """Repository-wide structure a large monorepo carries regardless of the change (#15)."""
    facts=_facts_with_unit_gaps(repo,paths)
    facts['enumeration']['gaps']+=[
        {'code':'symlink-boundary','path':'tools/skills/linked','reason':'symlinked directory','unit':None},
        {'code':'unclassified-unit','path':'tools/pkg','reason':'unit directory has no supported language/manifest','unit':'tools/pkg'},
        {'code':'unknown-ci-inventory','path':'.gitlab-ci.yml','reason':'CI definition-world limit','unit':None}]
    facts['unsupported_boundaries'].append({'code':'opaque-boundary','path':'vendor/child','reason':'opaque child content cannot be enumerated','unit':None})
    return facts


def test_structure_gaps_outside_the_change_reach_are_notes_not_obligations(repo):
    import al_service_coverage as Coverage
    seed(repo);put(repo,'packages/shared/src/common.py','__import__(unknown_name)\n')
    facts=_structure_gaps(repo,['packages/shared/src/common.py'])
    # Dependency uncertainty selects every potential service for checks to run ...
    assert facts['dependencies']['uncertainties']
    assessment=Coverage.assess(facts)
    assert set(assessment['selected_services'])>={'services/a','services/b'}
    # ... but only the literally reached unit's gap blocks; the rest are verification notes.
    blocking={(g['code'],g.get('unit') or g['path']) for g in assessment['gaps']}
    notes={(g['code'],g.get('unit') or g['path']) for g in assessment['coverage_notes']}
    assert ('package-execution-pending','services/a') in blocking
    assert {('package-execution-pending','services/b'),('symlink-boundary','tools/skills/linked'),
            ('unclassified-unit','tools/pkg'),('unknown-ci-inventory','.gitlab-ci.yml'),
            ('opaque-boundary','vendor/child')}<=notes
    assert not blocking&notes
    assert assessment['global_inventory']['status']=='incomplete'
    rendered=Coverage.notes({'assessment':assessment})
    outside=[n for n in rendered if n.startswith('coverage note (outside the change')]
    assert outside and len(outside)==len(assessment['coverage_notes'])
    # The reached unit's package gap is a check AL cannot establish: unverified, not blocking (#157).
    assert any(n.startswith('coverage unverified') and 'services/a' in n for n in rendered)


def test_structure_gaps_the_change_reaches_still_block(repo):
    import al_service_coverage as Coverage
    seed(repo)
    # A changed path inside an unclassified directory, a CI file the change edits, and a link a
    # reached unit literally consumes are in scope.
    facts=_structure_gaps(repo,['services/a/src/app.py','tools/pkg/run.sh','.gitlab-ci.yml'])
    facts['dependencies'].setdefault('boundary_consumers',{})['vendor/child']=['services/a/src/app.py']
    blocking={(g['code'],g.get('unit') or g['path']) for g in Coverage.assess(facts)['gaps']}
    assert {('unclassified-unit','tools/pkg'),('unknown-ci-inventory','.gitlab-ci.yml'),
            ('opaque-boundary','vendor/child'),('package-execution-pending','services/a')}<=blocking
    assert ('symlink-boundary','tools/skills/linked') not in blocking
    assert ('package-execution-pending','services/b') not in blocking
    guidance=Coverage.coverage_guidance([g for g in Coverage.assess(facts)['gaps'] if g['code']=='opaque-boundary'],{'discovery_mode':'bounded'})
    assert 'opaque-boundary at path vendor/child' in guidance and 'run AL rooted in its target' in guidance
    assert 'gates discover --extend current --paths-file <file containing []> --bounded' in guidance


def test_outside_layout_consumers_block_only_when_they_reach_the_change(repo):
    """#15: helper scripts that merely share a name with a changed file are notes."""
    import al_repository_facts as Facts
    import al_service_coverage as Coverage
    seed(repo)
    put(repo,'docs/prompt.json','{"prompt": "x"}\n')
    put(repo,'tooling/report.js','const PROMPT = "docs/prompt.json";\n')   # names the changed path
    put(repo,'tooling/other.js','const NOTE = "prompt.json";\n')           # shares only the file name
    # Unowned dependents that are not consumers themselves defeat the leaf proof for both.
    put(repo,'scripts/run_report.js','require("../tooling/report.js");\n')
    put(repo,'scripts/run_other.js','require("../tooling/other.js");\n')
    _git(repo,'add','.');_git(repo,'commit','-qm','outside-layout consumers with dependents')
    facts=Facts.collect(repo,base_oid=None,paths=['docs/prompt.json'],opaque=[])
    reach=facts['dependencies']['runtime_consumer_reach']
    assert reach['tooling/report.js'] is True and reach['tooling/other.js'] is False
    assessment=Coverage.assess(facts)
    blocking={g['path'] for g in assessment['gaps'] if g['code']=='unclassified-runtime-consumer'}
    notes={g['path'] for g in assessment['coverage_notes'] if g['code']=='unclassified-runtime-consumer'}
    assert 'tooling/report.js' in blocking and 'tooling/other.js' in notes
    assert 'tooling/other.js' not in blocking
    # Editing the unrelated script itself puts it in scope.
    facts=Facts.collect(repo,base_oid=None,paths=['docs/prompt.json','tooling/other.js'],opaque=[])
    assert 'tooling/other.js' in {g['path'] for g in Coverage.assess(facts)['gaps'] if g['code']=='unclassified-runtime-consumer'}


def test_unknown_root_ci_definition_limit_is_a_note_unless_edited(cli,repo,tmp_path,monkeypatch):
    """#15: the root CI's definition-world limit names the CI file, not '.', so it is scoped."""
    import al_ci_inventory as CI
    monkeypatch.setattr(CI.Inventory,'MAX_WORLDS',0)
    seed(repo);put(repo,'.gitlab-ci.yml','verify:\n  script: python3 -m pytest\n')
    _git(repo,'add','.');_git(repo,'commit','-qm','ci fixture');start(cli)
    _,m=discover(cli,tmp_path,['services/a/src/app.py']);a=m['service_coverage']['assessment']
    limit=[g for g in a['coverage_notes'] if g['code']=='unknown-ci-inventory']
    assert limit and all(g['path']=='.gitlab-ci.yml' and 'definition-world limit' in g['reason'] for g in limit)
    assert not any(g['code']=='unknown-ci-inventory' for g in a['gaps'])
    _,m=discover(cli,tmp_path,['services/a/src/app.py','.gitlab-ci.yml'])
    assert any(g['code']=='unknown-ci-inventory' for g in m['service_coverage']['assessment']['gaps'])


def test_runtime_consumer_outside_unit_layout_does_not_widen_coverage(repo):
    import al_repository_facts as Facts
    import al_service_coverage as Coverage
    seed(repo)
    put(repo,'docs/prompt.json','{"prompt": "x"}\n')
    put(repo,'tooling/report.js','const PROMPT = "docs/prompt.json";\n')
    put(repo,'tooling/other.js','const NOTE = "prompt.json";\n')
    _git(repo,'add','.');_git(repo,'commit','-qm','outside-layout consumers')
    facts=Facts.collect(repo,base_oid=None,paths=['docs/prompt.json'],opaque=[])
    assert any(g['code']=='unclassified-runtime-consumer' and g['path']=='tooling/report.js' for g in facts['enumeration']['gaps'])
    assessment=Coverage.assess(facts)
    # Leaf scripts outside every unit add no service-wide uncertainty and no task gap.
    assert not assessment['dependency_uncertainties'] and assessment['selected_services']==[]
    assert not any(g['code']=='unclassified-runtime-consumer' for g in assessment['gaps'])
    assert assessment['global_inventory']['status']=='incomplete'
    # A unit that literally references the outside consumer is selected through it.
    put(repo,'services/b/src/run.py','SCRIPT = "tooling/report.js"\n')
    facts=Facts.collect(repo,base_oid=None,paths=['docs/prompt.json'],opaque=[])
    assessment=Coverage.assess(facts)
    assert 'services/b' in assessment['selected_services'] and not assessment['dependency_uncertainties']
    # Touching the outside consumer itself makes its gap a task obligation.
    facts=Facts.collect(repo,base_oid=None,paths=['docs/prompt.json','tooling/report.js'],opaque=[])
    assert any(g['code']=='unclassified-runtime-consumer' and g['path']=='tooling/report.js' for g in Coverage.assess(facts)['gaps'])


def test_relevant_uncertainty_selects_all_potential_services(repo):
    import al_repository_facts as Facts
    import al_service_coverage as Coverage
    seed(repo);put(repo,'packages/shared/src/common.py','__import__(unknown_name)\n')
    a=Coverage.assess(Facts.collect(repo,base_oid=None,paths=['packages/shared/src/common.py'],opaque=[]))
    assert a['outcome']=='exhaustive'
    assert a['selected_services']==a['potential_services']==['services/a','services/b']


def test_exhaustive_can_admit_and_body_only_edit_keeps_plan_but_stales_evidence(cli,repo,tmp_path):
    from al_gate_coverage import writer_ready
    seed(repo);put(repo,'services/a/src/app.py','def load(name):\n    return __import__(name)\n');start(cli)
    # Unknown imports in a service select every potential service; the exhaustive plan is admitted.
    m=plan(cli,repo,tmp_path,['packages/shared/src/common.py']);assert reports_uncertain_dependents(m['service_coverage']['assessment'])
    st=json.loads(cli('show')[1]);assert st['proof_admission']['status']=='admitted'
    assert Currency.check(st)['current']
    # A body-only edit keeps the plan current; a new unit stales it, and a writer then records debt.
    put(repo,'packages/shared/src/common.py','VALUE=2\n');assert Currency.check(st)['current']
    unit(repo,'services/new');assert not Currency.check(st)['current']
    writing=deepcopy(st);writer_ready(writing,['packages/shared/src/common.py'])
    assert writing['implementation_readiness']['obligations']


def test_real_architecture_failure_remains_fail_and_prevents_review_and_approval(cli,repo,tmp_path,state_file,run_state):
    seeded_started(cli,repo,run_state);m=plan(cli,repo,tmp_path,['services/a/src/app.py'])
    # The admitted plan lets the writer start (it records PLANNING -> IMPLEMENTATION itself).
    invoke(cli,'writer','start','--id','owned','--role','al-engineer','--files','services/a/src/app.py')
    put(repo,'services/a/src/app.py','import forbidden_dependency\n');invoke(cli,'writer','finish','--id','owned','--outcome','success')
    # New import changes semantic requirements, requiring replacement planning.
    plan(cli,repo,tmp_path,['services/a/src/app.py']);invoke(cli,'gates','run','--stage','base')
    invoke(cli,'phase','VERIFICATION')
    invoke(cli,'gates','run','--stage','candidate',ok=False)
    state=json.loads(cli('show')[1]);entry=state['evidence']['entries'][-1]
    assert entry['status']=='FAIL'
    from pathlib import Path
    assert 'forbidden import forbidden_dependency' in Path(entry['log']).read_text()
    import al_gates as Gates
    import al_artifacts as Artifacts
    current_manifest=Artifacts.read_json(state['gate_manifests'][-1])
    failed_gate=next(g for g in current_manifest['gates'] if g.get('obligation_ids'))
    assert any(f"candidate gate {failed_gate['id']} requires passing evidence" in gap
               for gap in Gates.candidate_gaps(state))
    assert json.loads(cli('gates','status')[1])['candidate']
    before=state_file().read_bytes();code,out,err=invoke(cli,'review-start',ok=False);assert state_file().read_bytes()==before
    assert f"candidate gate {failed_gate['id']} requires passing evidence" in str(code)+out+err
    invoke(cli,'approved',ok=False)


def test_body_only_currency_and_byte_sensitive_candidate_evidence(cli,repo,tmp_path,run_state):
    seeded_started(cli,repo,run_state);plan(cli,repo,tmp_path,['services/a/src/app.py'])
    invoke(cli,'gates','run','--stage','base');invoke(cli,'gates','run','--stage','candidate')
    st=json.loads(cli('show')[1]);assert not json.loads(cli('gates','status')[1])['candidate']
    put(repo,'services/a/src/app.py','import common\nVALUE=2\n')
    assert Currency.check(st)['current']
    assert json.loads(cli('gates','status')[1])['candidate']


def test_required_contract_environment_cannot_be_removed(cli,repo,tmp_path,state_file):
    from test_repo_adapters import contract
    contract(repo);start(cli);_,m=discover(cli,tmp_path,['services/a-service/src/app.py'])
    gate=next(g for g in m['gates'] if g.get('obligation_ids'));assert 'PATH' in gate['env_names']
    gate['env_names']=[];file=tmp_path/'narrow-env.json';file.write_text(json.dumps(m));before=state_file().read_bytes()
    invoke(cli,'gates','plan','--file',str(file),ok=False);assert state_file().read_bytes()==before


def test_generic_required_ci_can_cover_service_without_architecture_policy(cli,repo,tmp_path,state_file):
    seed(repo);unit(repo,'services/a',check=False)
    put(repo,'.gitlab-ci.yml','syntax-check:\n  script: python3 -m compileall -q services/a/src\n  rules:\n    - changes: [services/a/**/*]\n')
    start(cli);_,m=discover(cli,tmp_path,['services/a/src/app.py'])
    assert m['service_coverage']['assessment']['outcome']=='identified'
    gate=next(g for g in m['gates'] if g.get('obligation_ids'))
    assert gate['category']=='ci' and 'verification-services-a' in gate['obligation_ids']
    gate['argv']=['true'];file=tmp_path/'fake-ci.json';file.write_text(json.dumps(m));before=state_file().read_bytes()
    invoke(cli,'gates','plan','--file',str(file),ok=False);assert state_file().read_bytes()==before


def test_unknown_import_can_use_exhaustive_generic_ci_checks_through_admission(cli,repo,tmp_path):
    seed(repo);unit(repo,'services/a',check=False);unit(repo,'services/b',check=False)
    put(repo,'packages/shared/src/common.py','def load(name):\n    return __import__(name)\n')
    put(repo,'.gitlab-ci.yml',(
        'verify-a:\n  script: python3 -m compileall -q services/a/src\n'
        '  rules:\n    - changes: [services/a/**/*]\n'
        'verify-b:\n  script: python3 -m compileall -q services/b/src\n'
        '  rules:\n    - changes: [services/b/**/*]\n'
    ))
    put(repo,'.gitignore','__pycache__/\n')
    _git(repo,'add','.')
    _git(repo,'commit','-qm','commit real syntax checks and bytecode ignore')
    start(cli);manifest=plan(cli,repo,tmp_path,['packages/shared/src/common.py'])
    assessment=manifest['service_coverage']['assessment']
    assert reports_uncertain_dependents(assessment)
    assert assessment['check_discovery']['status']=='complete'
    selected=set(assessment['selected_services'])
    assert selected<={'services/a','services/b'}
    assert {gate['source']['job'] for gate in manifest['gates'] if gate.get('obligation_ids')}=={'verify-'+s.split('/')[1] for s in selected}
    # The exhaustive plan is admitted and the sourced CI checks of every selected service pass.
    assert json.loads(cli('show')[1])['proof_admission']['status']=='admitted'
    invoke(cli,'gates','run','--stage','candidate')
    entries=json.loads(cli('show')[1])['evidence']['entries']
    assert {e['area'] for e in entries if e.get('gate_stage')=='candidate' and e['status']=='PASS'}>={
        'gate-candidate-'+gate['id'] for gate in manifest['gates'] if gate.get('obligation_ids')}


def test_current_source_import_change_and_new_module_stale_admission(cli,repo,tmp_path,run_state):
    seeded_started(cli,repo,run_state);plan(cli,repo,tmp_path,['services/a/src'])
    st=json.loads(cli('show')[1]);assert Currency.check(st)['current']
    # A new module inside a planned unit and path is an ordinary edit; the review-start
    # inventory checks the candidate's obligations against the plan.
    put(repo,'services/a/src/new_leaf.py','VALUE=1\n');assert not Currency.check(st)['current']
    invoke(cli,'phase','IMPLEMENTATION')
    assert json.loads(cli('show')[1])['implementation_readiness']['obligations']
    plan(cli,repo,tmp_path,['services/a/src'])
    admit_planning(cli)
    state=json.loads(cli('show')[1])
    assert state['phase']=='IMPLEMENTATION' and state['proof_admission']['status']=='admitted'


@pytest.mark.parametrize('header',['image: python:3.13\n','variables:\n  MODE: ignored\n','default:\n  before_script: echo setup\n'])
def test_ci_global_environment_is_bound_or_explicitly_unavailable(cli,repo,tmp_path,header):
    seed(repo);unit(repo,'services/a',check=False)
    put(repo,'.gitlab-ci.yml',header+'syntax-check:\n  script: python3 -m compileall -q services/a/src\n')
    start(cli);_,m=discover(cli,tmp_path,['services/a/src/app.py'])
    a=m['service_coverage']['assessment']
    if 'before_script' in header:
        assert a['outcome']=='identified'
        assert any('echo setup' in g['argv'][-1] for g in m['gates'] if g.get('obligation_ids'))
    else:
        # A job AL cannot run locally is pipeline-verified (#17): an unverified obligation,
        # never a certified check and never a coverage gap that blocks review.
        assert a['outcome']=='identified' and not any(b.get('conventional_verification') for b in a['required_bindings'])
        delegated=m['service_coverage']['semantic_requirements']['checks']['pipeline_verified']
        assert [(d['unit'],[j['job'] for j in d['jobs']]) for d in delegated]==[('services/a',['syntax-check'])]
        assert any(g['category']=='ci' and g['applicability']=='UNRESOLVED'
                   and g['source'].get('job')=='syntax-check' for g in m['gates'])


def test_ci_script_bytes_are_check_policy_not_implementation_currency(cli,repo,tmp_path):
    seed(repo);unit(repo,'services/a',check=False)
    put(repo,'services/a/src/verify.py','import ast\nfrom pathlib import Path\nast.parse(Path("services/a/src/app.py").read_text())\n')
    put(repo,'.gitlab-ci.yml','syntax-check:\n  script:\n    - python3 -m compileall -q services/a/src\n    - python3 services/a/src/verify.py\n')
    # Currency is the decision under test: the plan is not admitted (cli.raw).
    start(cli);plan(cli.raw,repo,tmp_path,['services/a/src/app.py'])
    st=json.loads(cli('show')[1]);assert Currency.check(st)['current']
    put(repo,'services/a/src/verify.py','import ast\nfrom pathlib import Path\nraise SystemExit(0)\n')
    assert not Currency.check(st)['current']


# One service per CI recipe that must not certify it; `certified` is the control that does, so a
# repository-wide gap cannot hide a recipe that wrongly certifies its service.
UNCERTIFYING_RECIPES={
    'echo':['echo verify'],
    'print':['python3 -c \'print("verified")\''],
    'other-target':['python3 -m compileall -q services/b/src'],
    'exit':['exit 0','python3 -m compileall -q services/exit/src'],
    'set-e':['set +e','python3 -m compileall -q services/set-e/src'],
    'if-false':['if false','then','python3 -m compileall -q services/if-false/src','fi'],
    'custom-tool':['./tools/pytest'],
}
PRINT_ONLY={'echo','print','other-target'}


def test_print_only_control_flow_and_custom_tool_ci_cannot_certify_service_checks(cli,repo,tmp_path):
    seed(repo)
    recipes={**UNCERTIFYING_RECIPES,'certified':['python3 -m compileall -q services/certified/src']}
    for name in recipes:unit(repo,'services/'+name,check=False)
    put(repo,'tools/pytest','#!/bin/sh\necho fake\nexit 0\n')
    put(repo,'.gitlab-ci.yml',''.join('verify-'+name+':\n  script:\n'+''.join('    - '+line+'\n' for line in lines)
                                      +'  rules:\n    - changes: [services/'+name+'/**/*]\n' for name,lines in recipes.items()))
    start(cli);_,m=discover(cli,tmp_path,['services/'+name+'/src/app.py' for name in recipes])
    a=m['service_coverage']['assessment']
    certified={o for b in a['required_bindings'] if b.get('conventional_verification',{}).get('satisfied') for o in b['obligation_ids']}
    assert 'verification-services-certified' in certified
    delegated={d['unit']:[j['job'] for j in d['jobs']] for d in m['service_coverage']['semantic_requirements']['checks'].get('pipeline_verified',[])}
    missing={g['unit'] for g in a['gaps'] if g['code']=='missing-verification-check'}
    assert a['outcome']=='incomplete'
    for name in UNCERTIFYING_RECIPES:
        service='services/'+name
        # Nothing certifies the service: a job AL can map stays a coverage gap; one it cannot
        # run locally is left to the pipeline as an unverified obligation (#17).
        assert 'verification-services-'+name not in certified,name
        if service in delegated:
            assert name not in PRINT_ONLY and delegated[service]==['verify-'+name],name
            assert any(g['category']=='ci' and g['applicability']=='UNRESOLVED' and g['source'].get('job')=='verify-'+name for g in m['gates']),name
        else:
            assert service in missing,name


def test_changed_directory_ci_recipe_cannot_certify_verification(cli,repo,tmp_path):
    # A recipe that changes directory first runs for every unit, so it is checked on its own.
    seed(repo);unit(repo,'services/a',check=False)
    put(repo,'.gitlab-ci.yml','verify:\n  script:\n    - cd services/b\n    - python3 -m compileall -q ../a/src\n  rules:\n    - changes: [services/a/**/*]\n')
    start(cli);_,m=discover(cli,tmp_path,['services/a/src/app.py'])
    a=m['service_coverage']['assessment']
    assert not any(b.get('conventional_verification') for b in a['required_bindings'])
    delegated=m['service_coverage']['semantic_requirements']['checks'].get('pipeline_verified',[])
    if delegated:
        assert a['outcome']=='identified' and [d['unit'] for d in delegated]==['services/a']
        assert any(g['category']=='ci' and g['applicability']=='UNRESOLVED' and g['source'].get('job')=='verify' for g in m['gates'])
    else:
        assert a['outcome']=='incomplete' and any(g['code']=='missing-verification-check' for g in a['gaps'])


def test_unestablished_check_keeps_proof_guards_but_records_no_coverage_debt(cli,repo,tmp_path,state_file,run_state):
    seeded_started(cli,repo,run_state);plan(cli,repo,tmp_path,['packages/shared/src/common.py'])
    assert json.loads(cli('show')[1])['proof_admission']['status']=='admitted'
    unit(repo,'services/b',check=False);put(repo,'packages/shared/src/common.py','__import__(unknown)\n')
    _,m=discover(cli,tmp_path,['packages/shared/src/common.py'])
    assert m['service_coverage']['assessment']['outcome']=='incomplete'
    st=json.loads(cli('show')[1]);before=deepcopy(st);disk=state_file().read_bytes()
    from al_new_origin import prepare_save
    from al_gate_coverage import writer_ready
    from al_transitions import require_transition
    from al_review import approval_gaps
    from al_gates import gate_gaps
    import al_service_coverage as Coverage
    # services/b has no check AL can establish: unverified and listed, never coverage debt (#157).
    writing=deepcopy(st)
    writer_ready(writing,['packages/shared/src/common.py'])
    assert not any(o.startswith('coverage incomplete') for o in writing.get('implementation_readiness',{}).get('obligations',[]))
    assert not Coverage.admission_gaps(st)
    assert not any('coverage incomplete' in g for g in gate_gaps(st,'candidate'))
    assert not any('coverage incomplete' in g for g in approval_gaps(st))
    assert any(n.startswith('coverage unverified') for n in Coverage.coverage_notes(st))
    # Proof guards that are not coverage still refuse, without mutating state.
    for command,destination,diagnostic in [
        ('review-start','REVIEW','review-start is not allowed from PLANNING'),
        ('approved','DONE','approved is not allowed from PLANNING'),
    ]:
        with pytest.raises(SystemExit,match=diagnostic):require_transition(st,command,destination)
    previous=deepcopy(st);previous['proof_admission']['status']='pending'
    admitted=deepcopy(st);prepare_save(admitted,previous)
    assert not any(o.startswith('coverage incomplete') for o in admitted.get('implementation_readiness',{}).get('obligations',[]))
    assert st==before and state_file().read_bytes()==disk


def test_known_extra_unverified_job_does_not_hide_unknown_job_inventory(cli,repo,tmp_path,state_file):
    seed(repo)
    put(repo,'.gitlab-ci.yml','known:\n  script: echo unsupported-extra\n  image: python:3.13\n')
    start(cli);_,m=discover(cli,tmp_path,['services/a/src/app.py'])
    assert m['service_coverage']['assessment']['outcome']=='identified'
    assert any(g['category']=='ci' and g['applicability']=='UNRESOLVED' for g in m['gates'])
    put(repo,'.gitlab-ci.yml','include:\n  - remote: https://example.invalid/jobs.yml\n')
    _,m=discover(cli,tmp_path,['services/a/src/app.py'])
    assert any(g['code']=='unknown-ci-inventory' for g in m['service_coverage']['assessment']['gaps'])
    invoke(cli,'phase','IMPLEMENTATION')
    assert json.loads(cli('show')[1])['implementation_readiness']['obligations']


def test_unsupported_ci_provider_is_a_note_unless_the_change_edits_it(cli,repo,tmp_path):
    # An unenumerable CI job universe is an unverified check: a verification note for a
    # change elsewhere (#15), a blocking gap for a change to the CI definition itself.
    seed(repo);put(repo,'Jenkinsfile','pipeline {}\n');start(cli)
    _,m=discover(cli,tmp_path,['docs/readme.md']);a=m['service_coverage']['assessment']
    assert not any(g['code']=='unsupported-ci-provider' for g in a['gaps'])
    assert any(g['code']=='unsupported-ci-provider' for g in a['coverage_notes'])
    _,m=discover(cli,tmp_path,['docs/readme.md','Jenkinsfile'])
    assert any(g['code']=='unsupported-ci-provider' for g in m['service_coverage']['assessment']['gaps'])


def scoped_docs_fixture(repo):
    import subprocess
    seed(repo)
    unit(repo, 'services/b', check=False)
    put(repo, 'docs/policy.json', '{"valid": true}\n')
    put(repo, '.gitlab-ci.yml', "include:\n  - local: ci/unused.yml\n    rules:\n      - if: '$OPTIONAL_PIPELINE'\nverify-documents:\n  script: python3 -m json.tool docs/policy.json\n  rules:\n    - changes: [docs/**/*]\n")
    put(repo, 'ci/unused.yml', 'b:fast_check:\n  image: python:3.13\n  script: unsupported-check\n  rules:\n    - changes: [services/b/**/*]\n')
    (repo / '.codex').mkdir(exist_ok=True)
    put(repo, 'tooling/shared-skills/sentinel.md', 'Contained fixture target; discovery must not follow the link.\n')
    (repo / '.codex/skills').symlink_to('../tooling/shared-skills', target_is_directory=True)
    (repo / 'vendor.wiki').mkdir()
    oid = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=repo, text=True).strip()
    _git(repo, 'add', '.')
    _git(repo, 'update-index', '--add', '--cacheinfo', '160000', oid, 'vendor.wiki')
    _git(repo, 'commit', '-qm', 'task-scoped boundary and generated CI fixture')


def docs_admitted(cli, repo, tmp_path, run_state):
    """A docs-only change planned, base-run and admitted on the scoped docs fixture (built once)."""
    def build():
        raw = cli.raw
        scoped_docs_fixture(repo)
        start(raw)
        put(repo, 'docs/readme.md', 'Updated narrative\n')
        manifest = plan(raw, repo, tmp_path, ['docs/readme.md'])
        invoke(raw, 'gates', 'run', '--stage', 'base')
        admit_planning(raw)
        return manifest
    return run_state('docs-admitted', build)


def test_docs_only_public_admission_currency_and_writer_keep_global_diagnostics(cli, repo, tmp_path, state_file, run_state):
    manifest = docs_admitted(cli, repo, tmp_path, run_state)
    cli=cli.raw
    coverage = manifest['service_coverage']
    assert coverage['schema_version'] == 2
    assert coverage['assessment']['selected_services'] == []
    assert coverage['assessment']['outcome'] == 'identified'
    assert coverage['global_inventory']['status'] == 'incomplete'
    records = coverage['projection']['records']
    assert any(r['record']['path'] == 'vendor.wiki' for r in records)
    assert any(r['record']['path'] == '.codex/skills' for r in records)
    assert any(r['record'].get('unit') == 'services/b' for r in records)
    assert [g['source']['job'] for g in manifest['gates'] if g['category'] == 'ci' and g['applicability'] != 'NOT_APPLICABLE'] == ['verify-documents']
    assert any(row['record'].get('job') == 'b:fast_check' and not row['relevant'] for row in coverage['projection']['ci_records'])
    state = json.loads(cli('show')[1])
    assert state['proof_admission']['status'] == 'admitted'
    assert Currency.check(state)['current']
    invoke(cli, 'phase', 'IMPLEMENTATION')
    invoke(cli, 'writer', 'start', '--id', 'docs', '--role', 'al-engineer', '--files', 'docs/readme.md')
    invoke(cli, 'writer', 'finish', '--id', 'docs', '--outcome', 'success')
    from al_gate_coverage import prospective_gaps
    state=json.loads(cli('show')[1])
    debt=prospective_gaps(state,['services/b/src/app.py'])
    assert any('not anticipated' in reason for reason in debt)
    assert any('unplanned unit' in reason for reason in debt)
    before = state_file().read_bytes()
    invoke(cli,'writer','start','--id','unsafe','--role','al-engineer','--files','../outside.py',ok=False)
    assert state_file().read_bytes() == before
    invoke(cli,'writer','start','--id','unplanned','--role','al-engineer','--files','services/b/src/app.py')
    admitted=json.loads(cli('show')[1])
    assert set(debt)<=set(admitted['implementation_readiness']['obligations'])
    put(repo,'services/b/src/app.py','VALUE = 2\n')
    invoke(cli,'writer','finish','--id','unplanned','--outcome','success')
    invoke(cli,'phase','VERIFICATION')
    before=state_file().read_bytes()
    code,out,err=invoke(cli,'review-start',ok=False)
    assert 'replanning' in str(code)+out+err or 'coverage' in str(code)+out+err
    assert state_file().read_bytes()==before


def test_formerly_unrelated_consumer_invalidates_currency_and_admission(cli, repo, tmp_path, state_file, run_state):
    docs_admitted(cli, repo, tmp_path, run_state)
    cli=cli.raw
    previous = json.loads(cli('show')[1])
    assert Currency.check(previous)['current']
    put(repo, 'services/b/src/prompt.py', 'PROMPT = "docs/readme.md"\n')
    currency = Currency.check(previous)
    assert not currency['current'] and currency['pathless']
    _, manifest = discover(cli, tmp_path, ['docs/readme.md'])
    assert 'services/b' in manifest['service_coverage']['assessment']['selected_services']
    assessment=manifest['service_coverage']['assessment']
    assert assessment['outcome'] == 'identified' and assessment['gaps']==[]
    assert assessment['global_inventory']['status']=='incomplete'
    assert assessment['coverage_notes']==[]
    import al_service_coverage as Coverage
    with pytest.raises(SystemExit,match='coverage'):Coverage.require_ready(previous,current=True)
    assert json.loads(cli('show')[1])['proof_admission']['status']=='admitted'
    # Prior authored admission stays historical; a distinct disposable public
    # session proves current pending-proof admission on both host protocols.
    previous_cli=cli
    session='consumer-current'
    cli=lambda *args: previous_cli('--session',session,*args)
    start(cli)
    plan(cli, repo, tmp_path, ['docs/readme.md'])
    from launcher_context import _reports
    packet = json.loads(invoke(cli, 'planning', 'packet')[1])
    report = tmp_path / 'consumer-planning.json'
    report.write_text(json.dumps(_reports().report_for(packet)))
    response = json.loads(invoke(cli, 'planning', 'report', '--file', str(report))[1])
    invoke(cli, 'planning', 'admit', '--file', response['materialized_obligations']['stored_path'])
    current = json.loads(cli('show')[1])
    assert current['proof_admission']['status'] == 'admitted'
    assert not any(o.startswith('coverage incomplete') for o in current['implementation_readiness']['obligations'])
    Coverage.require_ready(current, current=True)


def test_v1_document_fallback_stays_v1_and_requires_v2_replanning(cli, repo, tmp_path, monkeypatch, state_file):
    import al_service_coverage as Coverage
    import al_repository_facts as Facts
    import al_artifacts as Artifacts
    import al_gate_refresh as Refresh
    seed(repo)
    put(repo, 'packages/shared/guide.md', '# Guide\n')
    start(cli)
    _, current = discover(cli, tmp_path, ['packages/shared/guide.md'])
    facts = Facts.collect(repo, base_oid=None, paths=['packages/shared/guide.md'], opaque=[])
    facts = deepcopy(facts)
    facts.update(schema_version=1, policy_version=1)
    facts['dependencies']['uncertainties'] = [{'code':'uncertain-artifact-consumer','unit':None,
        'path':'packages/shared/guide.md','location':None,'target':None,
        'reason':'documentation has no literal consumer reference; all enumerated services require verification'}]
    assessment = Coverage.assess(facts)
    assert assessment['schema_version'] == 1 and assessment['outcome'] == 'exhaustive'
    assert assessment['selected_services'] == ['services/a', 'services/b']
    # The retained V1 model remains independently reconstructible. Its unbound
    # checks are not falsely made executable in this structural fixture.
    facts['checks'] = {'obligations':[], 'bindings':[], 'gaps':[]}
    assessment = Coverage.assess(facts)
    legacy = Coverage.declaration(facts, assessment, [])
    Coverage.validate_declaration(legacy, [])
    assert legacy['schema_version'] == 1 and legacy['policy_version'] == 1
    hybrid = deepcopy(legacy)
    hybrid['schema_version'] = 2
    with pytest.raises(ValueError):Coverage.validate_declaration(hybrid, [])
    manifest = deepcopy(current)
    manifest['service_coverage'] = legacy
    manifest['gates'] = [{**g} for g in manifest['gates'] if not g.get('obligation_ids')]
    # Currency rejects a retained policy transition before any automatic refresh.
    saved = Artifacts.read_json
    monkeypatch.setattr(Artifacts, 'read_json', lambda ref: manifest if ref == 'retained-v1' else saved(ref))
    state = json.loads(cli('show')[1])
    state['gate_manifests'] = ['retained-v1']
    result = Currency.check(state)
    assert not result['current'] and result['pathless']
    assert not Refresh.refreshable(state, result)


def projection_tampered(manifest,mutation):
    manifest=deepcopy(manifest);value=manifest['service_coverage']
    if mutation=='deferred':value['projection']['deferred']=[]
    elif mutation=='relevant':value['projection']['relevant_ci_ids']=[]
    elif mutation=='global':value['global_inventory']['status']='complete'
    elif mutation=='mixed':value['policy_version']=1
    return manifest


def test_v2_projection_tampering_refuses_without_state_mutation(cli,repo,tmp_path,state_file,run_state):
    docs_admitted(cli,repo,tmp_path,run_state)
    st,manifest=discover(cli,tmp_path,['docs/readme.md'])
    value=manifest['service_coverage']
    assert value['projection']['deferred'] and value['projection']['relevant_ci_ids']
    assert value['global_inventory']['status']=='incomplete' and value['policy_version']!=1
    mutations=['deferred','relevant','global','mixed']
    forged={mutation:projection_tampered(manifest,mutation) for mutation in mutations+['unchanged']}
    assert refusals(st,forged)=={name:name!='unchanged' for name in forged}
    path=tmp_path/'forged-projection.json'
    path.write_text(json.dumps(forged['deferred']))
    before=state_file().read_bytes()
    invoke(cli,'gates','plan','--file',str(path),ok=False)
    assert state_file().read_bytes()==before


def test_self_consistent_removed_obligation_is_not_current_source_authority(cli,repo,tmp_path,state_file):
    import al_gate_inventory as Inventory
    import al_service_coverage as Coverage
    seed(repo)
    unit(repo,'services/b',check=False)
    start(cli)
    _,manifest=discover(cli,tmp_path,['services/b/src/app.py'])
    state=json.loads(cli('show')[1])
    inventory=Inventory.inventory(state,['services/b/src/app.py'])
    facts=deepcopy(inventory['repository_facts'])
    facts['checks']['gaps']=[]
    facts['checks']['obligations']=[]
    facts['checks']['bindings']=[]
    assessment=Coverage.assess(facts)
    assert assessment['outcome']=='identified'
    forged=deepcopy(manifest)
    forged['gates']=[g for g in forged['gates'] if not g.get('obligation_ids')]
    forged['service_coverage']=Coverage.declaration(facts,assessment,forged['gates'])
    Coverage.validate_declaration(forged['service_coverage'],forged['gates'])
    path=tmp_path/'forged-source-model.json';path.write_text(json.dumps(forged))
    before=state_file().read_bytes()
    invoke(cli,'gates','plan','--file',str(path),ok=False)
    assert state_file().read_bytes()==before


def test_changed_unmapped_ci_semantics_is_pathless_even_on_a_planned_path(cli,repo,tmp_path):
    import al_gate_refresh as Refresh
    seed(repo)
    put(repo,'.gitlab-ci.yml','extra:\n  image: python:3.13\n  script: unsupported-check\n')
    start(cli)
    # Currency is the decision under test: the plan is not admitted (cli.raw).
    plan(cli.raw,repo,tmp_path,['services/a/src/app.py','.gitlab-ci.yml'])
    state=json.loads(cli('show')[1])
    assert Currency.check(state)['current']
    put(repo,'.gitlab-ci.yml','extra:\n  image: different/runtime:1\n  script: different-check\n')
    result=Currency.check(state)
    assert not result['current'] and result['pathless']
    assert not Refresh.refreshable(state,result)


def docs_verifying(cli,repo,tmp_path,run_state):
    """The scoped docs change implemented by an owned writer, its real checks run, in VERIFICATION."""
    def build():
        import sys
        raw=cli.raw
        scoped_docs_fixture(repo)
        start(raw)
        manifest=plan(raw,repo,tmp_path,['docs/readme.md'])
        pending=json.loads(raw('show')[1])['proof_admission']['status']
        invoke(raw,'gates','run','--stage','base')
        admit_planning(raw)
        invoke(raw,'phase','IMPLEMENTATION')
        invoke(raw,'writer','start','--id','docs','--role','al-engineer','--files','docs/readme.md')
        put(repo,'docs/readme.md','Actual owned narrative edit\n')
        invoke(raw,'writer','finish','--id','docs','--outcome','success')
        invoke(raw,'gates','run','--stage','candidate')
        invoke(raw,'phase','VERIFICATION')
        invoke(raw,'evidence','plan','--area','document-policy','--tier','broad','--kind','check',
               '--scope','docs','--',sys.executable,'-m','json.tool','docs/policy.json')
        invoke(raw,'evidence','run','--area','document-policy')
        return {'outcome':manifest['service_coverage']['assessment']['outcome'],'admission_after_plan':pending}
    return run_state('docs-verifying',build)


@pytest.mark.parametrize('compact',[False,True])
def test_docs_scope_real_checks_and_bound_behavior_unlock_review(cli,repo,tmp_path,state_file,run_state,compact):
    from launcher_context import observe_behavior
    from al_behavior_observations import behavior_gaps
    built=docs_verifying(cli,repo,tmp_path,run_state)
    cli=cli.raw
    assert built=={'outcome':'identified','admission_after_plan':'pending'}
    before=state_file().read_bytes()
    code,out,err=invoke(cli,'review-start',ok=False)
    assert 'missing current behavior scenario' in str(code)+out+err
    assert state_file().read_bytes()==before
    directory=tmp_path/'behavior';directory.mkdir()
    published=observe_behavior(cli,path='docs/policy.json',directory=directory,compact=compact)
    state=json.loads(cli('show')[1])
    assert not behavior_gaps(state)
    if compact:
        # One file, every scenario; AL derived the source hashes and per-item evidence itself.
        import hashlib
        assert len(published['artifacts'])==len(state['behavior_observations'])>=1
        stored=json.loads(open(state['behavior_observations'][0]['stored_path']).read())
        digest_=hashlib.sha256((repo/'docs/policy.json').read_bytes()).hexdigest()
        assert {row['source_sha256'] for row in stored['assertion_locations']}=={digest_}
        assert all(row['evidence_ids']==stored['evidence_ids'] for row in stored['observed_outcomes'])
    assert state['proof_admission']['status']=='admitted'
    assert Currency.check(state)['current']
    invoke(cli,'review-start')
    state=json.loads(cli('show')[1])
    assert state['phase']=='REVIEW' and state['review']['stage']=='fresh'
    assert state['status']=='RUNNING' and not state.get('approval')


def test_missing_projection_requires_rediscovery_even_without_service_units(cli,repo,tmp_path,state_file):
    import al_service_coverage as Coverage
    import al_repository_facts as Facts
    (repo/'pyproject.toml').unlink()
    (repo/'svc/app.py').unlink()
    (repo/'web/app.js').unlink()
    start(cli)
    _,manifest=discover(cli,tmp_path,['docs/readme.md'])
    assert manifest['service_coverage']['assessment']['selected_services']==[]
    legacy=deepcopy(manifest);legacy.pop('service_coverage')
    facts=Facts.collect(repo,base_oid=None,paths=['docs/readme.md'],opaque=[])
    assert Coverage.current_gaps(facts,Coverage.assess(facts),legacy)
    path=tmp_path/'missing-projection.json';path.write_text(json.dumps(legacy))
    before=state_file().read_bytes()
    invoke(cli,'gates','plan','--file',str(path),ok=False)
    assert state_file().read_bytes()==before


@pytest.mark.parametrize('quality',['architecture','ci'])
def test_versioned_schema_accepts_actual_v2_summary_and_retained_v1(cli,repo,tmp_path,quality):
    from pathlib import Path
    from jsonschema import Draft202012Validator
    from referencing import Registry,Resource
    import al_gate_inventory as Inventory
    import al_service_coverage as Coverage
    seed(repo)
    if quality=='ci':
        unit(repo,'services/a',check=False)
        put(repo,'.gitlab-ci.yml','verify-a:\n  script: python3 -m compileall -q services/a/src\n')
    start(cli)
    _,manifest=discover(cli,tmp_path,['services/a/src/app.py'])
    schemas=Path(__file__).resolve().parents[1]/'reference/schemas'
    registry=Registry().with_resources((path.name,Resource.from_contents(json.loads(path.read_text())))
                                       for path in schemas.glob('*.json'))
    outer=Draft202012Validator(json.loads((schemas/'gate-manifest.json').read_text()),registry=registry)
    errors=[(list(error.absolute_path),error.validator) for error in outer.iter_errors(manifest)]
    assert errors==[]
    assert manifest['schema_version']==1 and manifest['service_coverage']['schema_version']==2
    assert isinstance(manifest['service_coverage']['provenance']['scan_inputs'],dict)
    state=json.loads(cli('show')[1])
    facts=deepcopy(Inventory.inventory(state,['services/a/src/app.py'])['repository_facts'])
    facts_validator=Draft202012Validator(json.loads((schemas/'repository-facts.json').read_text()),registry=registry)
    errors=[(list(error.absolute_path),error.validator) for error in facts_validator.iter_errors(facts)]
    assert errors==[]
    assert isinstance(facts['scan_inputs'],list)
    import al_repository_facts as Facts
    standalone=Facts.collect(repo,base_oid=None,paths=['services/a/src/app.py'],opaque=[])
    assert not list(facts_validator.iter_errors(standalone))
    for field in ('capture','question'):
        missing=deepcopy(facts);missing.pop(field)
        assert list(facts_validator.iter_errors(missing))
    facts.update(schema_version=1,policy_version=1)
    assert not list(facts_validator.iter_errors(facts))
    hybrid_facts=deepcopy(facts);hybrid_facts['policy_version']=2
    assert list(facts_validator.iter_errors(hybrid_facts))
    legacy=Coverage.declaration(facts,Coverage.assess(facts),manifest['gates'])
    Coverage.validate_declaration(legacy,manifest['gates'])
    validator=Draft202012Validator(json.loads((schemas/'service-coverage.json').read_text()),registry=registry)
    errors=[(list(error.absolute_path),error.validator) for error in validator.iter_errors(legacy)]
    assert errors==[]
    hybrid=deepcopy(legacy);hybrid['schema_version']=2
    assert list(validator.iter_errors(hybrid))



def manifestless_started(cli,repo,run_state):
    from test_repo_adapters import manifestless_root
    def build():
        manifestless_root(repo)
        put(repo,'tests/test_pkg.py','from tools.pkg import VALUE\n\ndef test_real_fixture():\n    assert VALUE==1\n')
        _git(repo,'add','.');_git(repo,'commit','-qm','manifestless source fixture')
        start(cli)
    run_state('manifestless-owned-source',build)


def manifestless_planned(cli,repo,tmp_path,run_state):
    """The manifestless root started, a literal pytest CI job added, and `tools` planned (built once)."""
    from test_repo_adapters import manifestless_root
    def build():
        manifestless_root(repo)
        put(repo,'tests/test_pkg.py','from tools.pkg import VALUE\n\ndef test_real_fixture():\n    assert VALUE==1\n')
        _git(repo,'add','.');_git(repo,'commit','-qm','manifestless source fixture')
        start(cli)
        put(repo,'.gitlab-ci.yml','verify:\n  script: python3 -m pytest\n')
        plan(cli,repo,tmp_path,['tools'])
    run_state('manifestless-pytest-planned',build)


def test_literal_pytest_ci_binds_manifestless_root_through_public_planning(
        cli,repo,tmp_path,run_state):
    import al_service_coverage as Coverage
    manifestless_started(cli,repo,run_state)
    put(repo,'.gitlab-ci.yml','verify:\n  script: python3 -m pytest\n')
    _,discovered=discover(cli,tmp_path,['tools/pkg.py'])
    assessment=discovered['service_coverage']['assessment']
    assert assessment['outcome']=='identified' and assessment['selected_services']==['.']
    sourced=next(g for g in discovered['gates'] if 'verification-root' in g.get('obligation_ids',[]))
    assert sourced['source']['path']=='.gitlab-ci.yml' and sourced['source']['job']=='verify'
    assert sourced['execution_signature']
    binding=next(b for b in assessment['required_bindings']
                 if b['id']==sourced['id'] and b['execution_signature']==sourced['execution_signature'])
    assert binding['conventional_verification']['satisfied']
    planned=plan(cli,repo,tmp_path,['tools/pkg.py'])
    assert planned['service_coverage']['assessment']['outcome']=='identified'
    invoke(cli,'gates','run','--stage','base')
    admit_planning(cli)
    state=json.loads(cli('show')[1])
    assert Currency.check(state)['current']
    Coverage.require_ready(state,current=True)
    assert not any('coverage incomplete' in item for item in state['implementation_readiness']['obligations'])


@pytest.mark.parametrize('change',['new-module','ci-recipe'])
def test_manifestless_source_membership_and_ci_recipe_stale_public_inventory(
        cli,repo,tmp_path,run_state,change):
    manifestless_planned(cli,repo,tmp_path,run_state)
    state=json.loads(cli('show')[1])
    assert Currency.check(state)['current']
    if change=='new-module': put(repo,'tools/new_module.py','VALUE=2\n')
    else: put(repo,'.gitlab-ci.yml','verify:\n  script: python3 -m compileall -q .\n')
    assert not Currency.check(state)['current']
    invoke(cli,'phase','IMPLEMENTATION')
    assert json.loads(cli('show')[1])['implementation_readiness']['obligations']
    invoke(cli,'review-start',ok=False)


@pytest.mark.parametrize('kind',['missing','unknown','manual'])
def test_manifestless_checks_need_source_authority_after_admission(
        cli,repo,tmp_path,run_state,state_file,kind):
    import sys
    from hook_regression_helpers import manifest_for
    manifestless_started(cli,repo,run_state)
    if kind=='unknown':
        put(repo,'.gitlab-ci.yml','verify:\n  script: python3 tools/pkg.py\n')
    if kind=='manual':
        state=json.loads(cli('show')[1])
        manifest=manifest_for(state,repo,['tools/pkg.py'],category='ci',
            argv=[sys.executable,'-I','-c',"print('manual command passed')"])
        file=tmp_path/'manual-check.json';file.write_text(json.dumps(manifest))
        invoke(cli,'gates','plan','--file',str(file))
        invoke(cli,'gates','run','--stage','base','--id','ci')
        entries=json.loads(cli('show')[1])['evidence']['entries']
        assert any(e['area']=='gate-base-ci' and e['status']=='PASS' for e in entries)
    else: manifest=plan(cli,repo,tmp_path,['tools/pkg.py'])
    assessment=manifest['service_coverage']['assessment']
    assert assessment['outcome']=='incomplete'
    assert any(g['code'] in {'missing-verification-check','missing-check'} and g['unit']=='.'
               for g in assessment['gaps'])
    assert not any('verification-root' in g.get('obligation_ids',[]) for g in manifest['gates'])
    admit_planning(cli,expect_coverage_debt=True)
    state=json.loads(cli('show')[1])
    assert state['proof_admission']['status']=='admitted'
    invoke(cli,'writer','start','--id','root-source','--role','al-engineer','--files','tools/pkg.py')
    invoke(cli,'writer','finish','--id','root-source','--outcome','success')
    invoke(cli,'phase','VERIFICATION')
    code,out,err=invoke(cli,'review-start',ok=False)
    # The root check AL cannot source is unverified and listed, not a coverage refusal (#157).
    assert 'coverage incomplete' not in str(code)+out+err
    notes=json.loads(cli('gates','status')[1])['coverage_notes']
    assert any(n.startswith('coverage unverified') and 'verification-root' in n for n in notes),notes



def test_deleted_manifestless_source_keeps_semantic_plan_without_candidate_pass(
        cli,repo,tmp_path,run_state,state_file):
    import al_gate_inventory as Inventory
    import al_gates as Gates
    import al_review as Review
    manifestless_planned(cli,repo,tmp_path,run_state)
    state=json.loads(cli('show')[1])
    before=Inventory.inventory(state,['tools'])['repository_facts']
    root_before=next(u for u in before['units'] if u['id']=='.')
    base_witness=next(row for row in root_before['source_witnesses']
                      if row['snapshot']=='base' and row['path']=='tools/pkg.py')
    assert any(row['snapshot']=='current' and row['path']=='tools/pkg.py'
               for row in root_before['source_witnesses'])
    before_binding=next(b for b in Inventory.inventory(state,['tools'])['service_coverage']['required_bindings']
                        if 'verification-root' in b['obligation_ids'])
    (repo/'tools/pkg.py').unlink()
    current=Inventory.inventory(state,['tools'])
    after=current['repository_facts']
    root_after=next(u for u in after['units'] if u['id']=='.')
    assert after['capture']['observations_digest'] != before['capture']['observations_digest']
    assert base_witness in root_after['source_witnesses']
    assert not any(row['snapshot']=='current' and row['path']=='tools/pkg.py'
                   for row in root_after['source_witnesses'])
    membership=after['dependencies']['source_membership']
    assert any(row[:3]==['base','tools/pkg.py','.'] for row in membership)
    assert not any(row[:2]==['current','tools/pkg.py'] for row in membership)
    assert Currency.check(state)['current']
    binding=next(b for b in current['service_coverage']['required_bindings']
                 if 'verification-root' in b['obligation_ids'])
    assert binding['id']==before_binding['id']
    assert binding['execution_signature']==before_binding['execution_signature']
    assert binding['source_chain']==before_binding['source_chain']
    assert binding['conventional_verification']['satisfied']
    # A still-current requirement is no passing execution of this candidate.
    assert not any(e.get('gate_stage')=='candidate' for e in state['evidence']['entries'])
    missing=f"candidate gate {binding['id']} requires passing evidence"
    status=json.loads(cli('gates','status')[1])
    assert missing in status['candidate'] and missing in Gates.candidate_gaps(state)
    assert missing in Review.approval_gaps(state)
    unchanged=state_file().read_bytes()
    invoke(cli,'approved',ok=False)
    assert state_file().read_bytes()==unchanged


def test_missing_observations_refusal_hands_over_templates_for_exactly_those_scenarios(cli,repo,tmp_path,state_file,run_state):
    """#184: the refusal names a file of ready-to-fill templates for the missing scenarios and the
    single command that records them; it changes no state, and unfilled templates are refused."""
    import re
    docs_verifying(cli,repo,tmp_path,run_state)
    cli=cli.raw
    before=state_file().read_bytes()
    code,out,err=invoke(cli,'review-start',ok=False)
    text=str(code)+out+err
    missing=sorted(set(re.findall(r"missing current behavior scenario: ([\w./-]+/[\w.-]+)",text)))
    found=re.search(r"template\(s\) for exactly these scenarios: (\S+) .*`behavior observe --file (\S+)`",text)
    assert missing and found and found.group(1)==found.group(2)
    from pathlib import Path
    templates=json.loads(Path(found.group(1)).read_text())
    assert sorted(t['obligation_id']+'/'+t['scenario_id'] for t in templates)==missing
    assert all(t['kind']=='behavior-observation-v1' for t in templates)
    assert state_file().read_bytes()==before
    refused=invoke(cli,'behavior','observe','--file',found.group(1),ok=False)
    assert 'FILL:' in str(refused) and state_file().read_bytes()==before


def docs_review_only(cli,repo,tmp_path,run_state):
    """The same docs change as docs_verifying, but present without any AL writer: a
    verification-only run (whole-MR or pre-existing change) with its real checks run."""
    def build():
        import sys
        raw=cli.raw
        scoped_docs_fixture(repo)
        start(raw)
        plan(raw,repo,tmp_path,['docs/readme.md'])
        invoke(raw,'gates','run','--stage','base')
        admit_planning(raw)
        invoke(raw,'phase','IMPLEMENTATION')
        put(repo,'docs/readme.md','Actual narrative edit under review\n')
        invoke(raw,'gates','run','--stage','candidate')
        invoke(raw,'phase','VERIFICATION')
        invoke(raw,'evidence','plan','--area','document-policy','--tier','broad','--kind','check',
               '--scope','docs','--',sys.executable,'-m','json.tool','docs/policy.json')
        invoke(raw,'evidence','run','--area','document-policy')
    return run_state('docs-review-only',build)


def test_a_review_only_run_reviews_without_observations_but_cannot_approve_on_that_review(cli,repo,tmp_path,run_state):
    """#184/#190: in a verification-only run the change's own tests may not demonstrate every
    scenario, which is exactly what the review must judge. Review starts and the reviewer sees the
    gaps; approval still needs every observation, and a review that started without them cannot
    approve (a new review must see them)."""
    from al_behavior_observations import behavior_gaps
    docs_review_only(cli,repo,tmp_path,run_state)
    protocol,cli=cli,cli.raw
    state=json.loads(cli('show')[1])
    gaps=behavior_gaps(state)
    assert gaps and not state['writers']
    started=invoke(cli,'review-start')
    assert 'without behavior observations' in str(started)
    review=json.loads(cli('show')[1])['review']
    assert review['behavior_gaps_at_start']==gaps
    import al_review
    reviewing=json.loads(cli('show')[1])
    assert reviewing['phase']=='REVIEW' and reviewing['review']['stage']=='fresh'
    # The approval decision on this run's real state: the review that began without observations
    # can never approve, even with nothing else missing.
    blocked=[g for g in al_review.approval_gaps(reviewing) if 'started without behavior observations' in g]
    assert len(blocked)==1 and 'start a new review' in blocked[0]


def test_a_review_begun_without_observations_never_approves_and_reopens_only_once_they_exist(monkeypatch):
    """Decisions behind #190, on the run state alone: the approval blocker is fixed by the review
    that began with gaps (recording observations later does not lift it); a new review may start
    from that review only once it is complete and every observation exists; and only that case
    widens where review-start is allowed."""
    import al_behavior_observations as Observations
    import al_review
    import al_transitions as T
    gaps=['missing current behavior scenario: p/q']
    done={'id':'R1','stage':'comparison-saved','behavior_gaps_at_start':gaps}
    st={'phase':'REVIEW','status':'RUNNING','writers':{},'evidence':{'entries':[],'plan':{}},'review':dict(done)}
    monkeypatch.setattr(Observations,'behavior_gaps',lambda state:[])  # every observation recorded since
    blocked=al_review.started_without_observations(st)
    assert len(blocked)==1 and 'R1' in blocked[0]
    assert al_review.started_without_observations({'review':{'id':'R2','stage':'fresh'}})==[]
    assert T.observed_rereview(st)
    assert not T.observed_rereview({**st,'review':dict(done,stage='fresh')})              # review unfinished
    assert not T.observed_rereview({**st,'review':{'id':'R1','stage':'comparison-saved'}})  # began observed
    monkeypatch.setattr(Observations,'behavior_gaps',lambda state:gaps)
    assert not T.observed_rereview(st)                                                       # still missing
    monkeypatch.setattr(T,'observed_rereview',lambda state:True)
    assert T._transition_preflight(st,'review-start','REVIEW',False)=='REVIEW'
    assert T._transition_preflight({**st,'phase':'FINAL_VERIFICATION'},'review-start','REVIEW',False)=='FINAL_VERIFICATION'
    monkeypatch.setattr(T,'observed_rereview',lambda state:False)
    with pytest.raises(SystemExit,match='review-start is not allowed from REVIEW'):
        T._transition_preflight(st,'review-start','REVIEW',False)


def test_review_packets_carry_what_reviewers_judge_without_runtime_bookkeeping(cli,repo,tmp_path,run_state):
    """#184: the review view keeps every obligation, criterion and observed fact, and drops only
    what the runtime validated before inclusion (observation bindings, revisions, source hashes);
    the comparison sees notes and verdicts but not the ledger's storage/process bookkeeping, and
    the isolated fresh stage still sees no notes."""
    import al_behavior_observations as Observations
    import al_review_behavior as Review
    import al_ledger as L
    from launcher_context import observe_behavior
    docs_verifying(cli,repo,tmp_path,run_state)
    raw=cli.raw
    directory=tmp_path/'behavior';directory.mkdir()
    observe_behavior(raw,path='docs/policy.json',directory=directory)
    state=json.loads(raw('show')[1])
    full=Observations.behavior_packet(state)
    view=Review.review_view(full)
    assert view['obligations']['content']['obligations']==full['obligations']['content']['obligations']
    assert view['obligations']['content']['criteria_registry']==full['obligations']['content']['criteria_registry']
    assert 'binding' not in view['obligations']['content'] and 'authorship' not in view['obligations']['content']
    assert len(view['observations'])==len(full['observations'])>=1
    for kept,source in zip(view['observations'],full['observations']):
        assert kept['artifact']==source['artifact']   # complete, citable references
        for field in ('obligation_id','scenario_id','evidence_ids','observed_outcomes','exercised_transitions','starting_state'):
            assert kept['content'][field]==source['content'][field], field
        assert 'binding' not in kept['content'] and 'obligation_revision' not in kept['content']
        assert [{k:v for k,v in r.items() if k!='source_sha256'} for r in source['content']['assertion_locations']]==kept['content']['assertion_locations']
    assert len(json.dumps(view))<len(json.dumps(full))
    entries=L.ledger(state)['entries']
    assert entries and any(k.startswith('storage') for e in entries for k in e)
    compared=Review.comparison_evidence(state)
    assert [e['id'] for e in compared['entries']]==[e['id'] for e in entries]
    bookkeeping=lambda k: k.startswith(('storage','recipe_assignment')) or k in {'cleanup','process','pid','owner_pid','reservation'}
    for row,entry in zip(compared['entries'],entries):
        # Every judged field survives (notes included); only the runtime's bookkeeping goes.
        assert set(row)-{'validity'}=={k for k in entry if not bookkeeping(k)}, sorted(set(entry)^set(row))
        assert row['validity']['verdict']==L.entry_verdict(state,entry)[0]
    assert any('note' in row for row in compared['entries'])
    assert {k:v for k,v in compared.items() if k!='entries'}=={k:v for k,v in L.ledger(state).items() if k!='entries'}
    # Wired into the real packets: the issued fresh packet carries the view, and the comparison
    # stage of the packet builder carries the comparison evidence.
    invoke(raw,'review-start')
    invoke(raw,'review-packet','--stage','fresh')
    reviewing=json.loads(raw('show')[1])
    issued=json.loads(open(reviewing['review']['packets']['fresh']['stored_path']).read())
    assert issued['behavior']['observations']
    assert issued['evidence'] and not any('note' in row for row in issued['evidence'])   # fresh stays isolated
    assert all('binding' not in o['content'] for o in issued['behavior']['observations'])
    from al_rework_recovery_contract import lineage
    built=Review.packet(reviewing,{'stage':'compare','rework_recovery_lineage':lineage(reviewing)})
    assert built['evidence']==Review.comparison_evidence(reviewing)
