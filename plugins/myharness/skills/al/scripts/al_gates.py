"""Base/candidate gate manifests and nonwaivable isolated executions."""
import hashlib
import shutil
import contextlib
import uuid
import json
import subprocess
import time
from pathlib import Path
import al_artifacts as A
import al_process_observation
import al_checkouts
import al_gate_reuse as R
import al_action_cache as Cache
import al_gate_continuation as Continuation
from al_gate_process import Owner,stop,gate_environment
from al_package_output import InspectionError,inspect_call,write_metadata
import al_evidence as E
import al_gate_discovery as D
import al_gate_inventory as V
import al_gitlinks as G
import al_ledger as L
import al_scope as S
import al_review_state as ReviewState
import al_baseline_exceptions as Exceptions
import al_gate_signature as Signature
import al_store
import al_sources as Sources
from al_schema import refuse

class CandidateChanged(al_checkouts.MaterializationError):pass

_VALIDATED=set()


def base_loc_argv(root,g):
    """A LOC gate lists the task's directories; at base each becomes its nearest existing ancestor."""
    if g['category']!='loc' or g['argv'][:2]!=['python3','scripts/check-loc.py']:return g['argv']
    import al_discovery_inputs as I
    return g['argv'][:2]+[str(p) for p in I.loc_directories(Path(root),g['argv'][2:])]


def stale_sources(m, root=None, only=None):
    """Sourced rules and gate sources whose current bytes differ from the plan; checked at every launch."""
    out=[]
    for source in m['rules']+[g['source'] for g in m['gates'] if g.get('source')]:
        if only is not None and source['path'] not in only:continue
        p=(root or al_store.REPO_ROOT)/S.safe_path(source['path'])
        if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest()!=source['sha256']:out.append(source['path'])
    return sorted(set(out))


@S.decision
def _validate_retained_manifest(st, manifest):
    D.validate_manifest(st, manifest, check_sources=False)


def manifest(st):
    refs=st.get('gate_manifests',[])
    if not refs: return None
    # Full inventory validation runs at gates plan and review start, not on every read; the
    # structural validation of one exact manifest is done once per process.
    m=A.read_json(refs[-1]);key=(refs[-1]['sha256'],st['identity']['merge_base'])
    if key not in _VALIDATED:
        _validate_retained_manifest(st, m)
        _VALIDATED.add(key)
    return m

def touched_units(st,m):
    """Units the candidate actually changes."""
    opaque={row['path'] for row in S.source_rows() if G.opaque(row)}
    semantic=m.get('service_coverage',{}).get('semantic_requirements')
    return {V.classify_unit(p,opaque,semantic) for p in S.changed_paths(st['identity']['merge_base'])}


def environment_gap(e):
    """Only recorded setup/launch infrastructure is an environment gap.

    Check output is untrusted and cannot turn an executed code failure into INFRA.
    """
    return bool(e and e.get('status') == 'INFRA' and (
        e.get('execution_stage') == 'setup' or e.get('exit') in {126,127}))


def current_fix(st,m,g,e):
    decision=st.get('gate_decisions',{}).get(g['id']) or {}
    return bool(e and decision.get('action')=='fix'
                and decision.get('manifest')==st['gate_manifests'][-1]['sha256']
                and decision.get('base_oid')==m['base_oid'] and decision.get('evidence')==e['id'])


def accepted_failure(st,m,g,stage,e,r,fp,environment_current=True):
    """Why a current non-passing gate run is reported instead of blocking, or None.

    A tool missing from AL's disposable checkout is AL's environment gap, whatever the repository's
    toolchain: it is reported as unverified and never blocks. A candidate failure in a gate whose
    services the change does not touch, and which also failed at base, is pre-existing. A check that
    ran and failed in a touched service blocks only when it reports something new: a candidate
    failure identical to the base failure (same command, same violation set or, without parseable
    violations, the same exit code and normalised output; see al_gate_signature) is pre-existing,
    like a baseline exception, and a recorded exception covers that identical candidate failure."""
    if not e or not r or r.get('fingerprint')!=fp or not environment_current:return None
    if stage=='base':return baseline_failure(st,g,e,r)
    base=[x for x in st.get('gate_runs',[]) if x['gate']==g['id'] and x['stage']=='base' and x['manifest']==r['manifest']]
    prior=L.find(st,base[-1]['evidence']) if base else None
    if stage!='candidate' or e['status']!='FAIL' or not prior or prior['status']!='FAIL':return None
    # A base `fix` decision commits this change to repairing the failure, so the candidate must pass.
    if gate_result(st,m,g,'base',m['base_oid']) not in {'accepted-base-decision','accepted-existing-failure'}:return None
    if current_fix(st,m,g,prior):return None
    if not set(g['units'])&touched_units(st,m):
        return 'pre-existing failure: it also fails at base and the change does not touch '+', '.join(g['units'])
    match=Signature.pre_existing(prior,e)
    if not match:return None
    exception=Exceptions.current(st,m,g) if m else None
    covered=' and baseline exception '+exception['binding']['evidence']+' covers it' if exception else ''
    if match=='violations':
        return 'pre-existing failure: every failure the candidate reports also fails at base (see '+prior['id']+')'+covered
    return 'pre-existing failure: the candidate fails exactly as the base does (same exit code and output, see '+prior['id']+')'+covered


def baseline_failure(st,g,e,r):
    """Why a base failure is the baseline rather than a blocker, or None (#13, #38).

    The base revision is the comparison point, not the change: a check that ran this run's
    exact command and failed there records what already fails before the change. It never
    needs a decision and never blocks; the candidate stage blocks only on a new failure."""
    if e.get('status')!='FAIL' or not st.get('run_id') or e.get('run')!=st['run_id']:return None
    if not (e.get('argv')==g.get('argv') and e.get('cwd')==g.get('cwd') and e.get('scope')==g.get('scope')
            and e.get('sources',[])==g.get('sources',[]) and r.get('sources',[])==g.get('sources',[])
            and r.get('execution_kind')==g.get('execution_kind')):return None
    if not (e.get('log') and Path(e['log']).is_file() and L.file_sha(e['log'])==e.get('log_sha256')):return None
    if L.entry_verdict(st,e)[0]!='FAIL':return None
    return ('baseline failure: it already fails at base ('+e['id']+'); the candidate stage blocks only on a '
            'failure the base does not have')


def is_advisory(g):
    """An informational gate: its sourced CI step never fails the pipeline (al_ci_advisory)."""
    return g.get('required') is False and g.get('applicability')=='APPLICABLE' and bool(g.get('advisory'))


ACCEPTED={'valid','not-required','unverified','accepted-base-decision','accepted-existing-failure','advisory'}


def latest_gate_run(st,gate,stage):
    manifest_sha = st['gate_manifests'][-1]['sha256']
    return next((row for row in reversed(st.get('gate_runs', []))
                 if row['gate'] == gate['id'] and row['stage'] == stage and row['manifest'] == manifest_sha), None)


def gate_result(st,m,g,stage,fp):
    """Typed execution result shared by admission, continuation and presentation."""
    if g['applicability']=='NOT_APPLICABLE':return 'not-required'
    if g['applicability']=='UNRESOLVED':return 'unverified'
    e, r = Continuation._attempt(st, stage, g)
    if e is not None and r is None:
        # A newer reservation supersedes earlier proof even if its verifier died
        # before finalization could publish a gate_runs association.
        if e['status'] == 'RUNNING' or (e.get('interrupted') and not e.get('reconciliation')):
            return 'unresolved'
        return 'advisory' if is_advisory(g) else 'missing'
    issuing_manifest = r['manifest'] if r else None
    if r and 'revalidated_from' in r:
        from al_gate_refresh import authentic_revalidation
        if not authentic_revalidation(st,m,r,e):return 'stale'
        issuing_manifest = r['revalidated_from']
    valid=e and e['status']=='PASS' and e.get('log') and Path(e['log']).is_file() and L.file_sha(e['log'])==e.get('log_sha256') and r['fingerprint']==fp
    environment_current=bool(e and e.get('env',[])==sorted(g['env_names']) and r.get('env_fingerprint')==L.scope_fingerprint([],g['env_names']))
    valid=valid and environment_current and e.get('sources',[])==g.get('sources',[]) and r.get('sources',[])==g.get('sources',[])
    if valid and 'reuse' in e:valid=not R.reuse_gaps(st,e)
    if valid and 'execution_association' in e:
        import al_execution_receipts as Receipts
        valid=not Receipts.validate_association(st,e)
    if valid:valid=not ReviewState.gaps(st,g,e,fp)
    if valid:
        import al_pytest_policy as PytestPolicy
        requirements=PytestPolicy.gate_requirements(m,g)
        valid=not PytestPolicy.result_gaps(requirements,e)
        if valid and requirements:
            context=PytestPolicy.launch_context(st,issuing_manifest,g,stage,m['base_oid'],e['pytest_guard_context']['candidate'],e.get('invocation',''))
            valid=e['pytest_guard_context']==context and (stage!='candidate' or context['candidate']==fp)
    if valid and g.get('execution_kind')=='remote':
        from al_remote_github import result_gaps
        valid=not result_gaps(g,e)
    if valid and g.get('package_script'):
        import al_package_checks
        valid=not al_package_checks.result_gaps(g['package_script'],e)
    if valid and stage=='candidate':
        valid=(e.get('kind')=='check' and e.get('gate_stage')=='candidate' and e.get('gate_manifest')==issuing_manifest
               and e['argv']==g['argv'] and e['cwd']==g['cwd'] and e['scope']==g['scope']
               and r.get('execution_kind')==g['execution_kind'] and e['area']=='gate-candidate-'+g['id']
               and L.entry_verdict(st,e)[0]=='VALID')
    # A check the sourced CI runs only as an advisory step is informational: its result is a note.
    advisory=is_advisory(g)
    if e is None:return 'advisory' if advisory else 'missing'
    cleanup=e.get('cleanup') or {}
    if e['status']=='RUNNING' or cleanup.get('unresolved') or cleanup.get('errors') or (e.get('interrupted') and not e.get('reconciliation')):return 'unresolved'
    if valid and e.get('setup'):
        import al_check_setup
        valid=not al_check_setup.current_gaps(e['setup'])
    if valid:return 'valid'
    if advisory:return 'advisory'
    if stage=='base' and environment_current and e['status']=='FAIL' and e.get('log') and Path(e['log']).is_file() and L.file_sha(e['log'])==e.get('log_sha256') and r['fingerprint']==fp:
        if current_fix(st,m,g,e):return 'accepted-base-decision'
        if Exceptions.current(st,m,g):return 'accepted-base-decision'
    reason=accepted_failure(st,m,g,stage,e,r,fp,environment_current)
    if reason:return 'accepted-existing-failure'
    same=bool(r and r.get('fingerprint')==fp and environment_current and e.get('run')==st['run_id']
              and e.get('argv')==g['argv'] and e.get('cwd')==g['cwd'] and e.get('scope')==g['scope']
              and e.get('sources',[])==g.get('sources',[]) and r.get('sources',[])==g.get('sources',[])
              and r.get('execution_kind')==g['execution_kind'])
    if same and e['status']=='FAIL' and L.entry_verdict(st,e)[0]=='FAIL':return 'failed'
    if same and e['status']=='INFRA' and str(e.get('note','')).startswith(__import__('al_check_setup').UNQUALIFIED_NOTE):
        import al_check_setup
        if e.get('setup_policy_inputs')==al_check_setup.policy_inputs(al_store.REPO_ROOT,al_check_setup.setup_unit(g))[0]:
            return 'unverified'
        return 'stale'
    if same and e['status']=='INFRA' and e.get('setup_blocked_candidate'):
        import al_check_setup
        candidate = fp if stage == 'candidate' else S.candidate_fingerprint(st)
        if (e['setup_blocked_candidate'] == candidate
                and e.get('setup_policy_inputs') == al_check_setup.policy_inputs(al_store.REPO_ROOT, al_check_setup.setup_unit(g))[0]
                and e.get('log') and Path(e['log']).is_file() and L.file_sha(e['log']) == e.get('log_sha256')):
            return 'setup-qualification-required'
        return 'stale'
    if same and e['status'] in {'INFRA','EMPTY','TORN'}:return 'blocked'
    return 'stale'


@S.decision
def gate_gaps(st,stage):
    m=manifest(st)
    if not m:return ['repository gate manifest missing']
    from al_service_coverage import admission_gaps
    out=admission_gaps(st)
    fp=S.candidate_fingerprint(st) if stage=='candidate' else m['base_oid']
    for g in m['gates']:
        result = gate_result(st,m,g,stage,fp)
        if result == 'setup-qualification-required':
            entry = L.find(st,latest_gate_run(st,g,stage)['evidence'])
            out.append(f"{stage} gate {g['id']} requires setup qualification ({entry['id']}): {entry['note']}")
        elif result not in ACCEPTED:
            message = stage+' gate '+g['id']+' requires passing evidence'
            if result == 'failed' and g['category'] == 'pre-commit':
                entry = L.find(st,latest_gate_run(st,g,stage)['evidence'])
                limit = ReviewState.review_input_limit(Path(entry['log']),entry.get('exit'))
                if limit:
                    message += (f" ({entry['id']}: {limit}). See reference/gates.md, Oversized repository review input. "
                                f"After correcting the hook input, retry gates run --stage {stage} --resume --id {g['id']}")
            out.append(message)
    return out

def unverified(st):
    """Known individual checks and accepted failures; incomplete discovery is a separate blocker."""
    m=manifest(st)
    if not m:return []
    out=[{'gate':g['id'],'category':g['category'],'reason':g.get('reason',''),
          'verified_by':'not verified'}
         for g in m['gates'] if g['applicability']=='UNRESOLVED' and g['id'] != 'ci'
         and not str((g.get('source') or {}).get('job','')).startswith('<unresolved-')]
    # Pipeline-verified CI jobs and services: recorded remote results, verbatim-recipe mappings (#17).
    import al_ci_evidence as CIEvidence
    candidate=S.candidate_fingerprint(st)
    notes=CIEvidence.rows(st,m,candidate)
    noted={row['gate'] for row in notes if row['gate']}
    out=[row for row in out if row['gate'] not in noted]+notes
    sha=st['gate_manifests'][-1]['sha256']
    for stage in ('base','candidate'):
        fp=candidate if stage=='candidate' else m['base_oid']
        for g in m['gates']:
            if g['applicability']!='APPLICABLE':continue
            runs=[x for x in st.get('gate_runs',[]) if x['gate']==g['id'] and x['stage']==stage and x['manifest']==sha]
            e=L.find(st,runs[-1]['evidence']) if runs else None
            if is_advisory(g):
                if gate_result(st,m,g,stage,fp)=='advisory':
                    out.append({'gate':g['id'],'category':g['category'],'stage':stage,'evidence':e['id'] if e else None,
                                'reason':'advisory, does not block: '+g['advisory']+(' (run '+e['status']+')' if e else ' (not run)'),
                                'verified_by':'not verified','advisory':True})
                continue
            if e is not None and e['status']=='INFRA' and gate_result(st,m,g,stage,fp)=='unverified':
                out.append({'gate':g['id'],'category':g['category'],'stage':stage,'evidence':e['id'],
                            'reason':e.get('note',''),'verified_by':'not verified'})
                continue
            # A base failure is the baseline; the candidate row reports it when it persists.
            reason=accepted_failure(st,m,g,stage,e,runs[-1] if runs else None,fp) if stage=='candidate' else None
            if reason:out.append({'gate':g['id'],'category':g['category'],'stage':stage,'evidence':e['id'],'reason':reason,'verified_by':'not verified'})
    return out

def base_gaps(st):
    """raw_base_gaps less the ones a developer override covers (al_overrides, #298)."""
    from al_overrides import waive
    return waive(st,'coverage',raw_base_gaps(st))


def raw_base_gaps(st): return gate_gaps(st,'base')


@S.decision
def status(st):
    """Every status section within one worktree observation instead of one per section."""
    from al_recovery_guidance import descriptors
    runs = []
    for run in st.get('gate_runs', []):
        entry = L.find(st, run['evidence'])
        if entry:
            runs.append({'gate': run['gate'], 'stage': run['stage'], 'evidence': entry['id'],
                         'status': entry['status'], 'reason': entry.get('note', ''), 'log': entry.get('log'),
                         **({'manifest':run['manifest'], 'revalidated_from':run['revalidated_from']}
                            if 'revalidated_from' in run else {}),
                         **({'package_script_result':entry['package_script_result']} if entry.get('package_script_result') else {})})
    return {'base':base_gaps(st),'candidate':candidate_gaps(st),'recovery':descriptors(st),'evidence':runs,
            'baseline_exceptions':Exceptions.view(st,manifest(st)),'unverified':unverified(st),
            'coverage_blockers':__import__('al_service_coverage').admission_gaps(st),
            'coverage_notes':__import__('al_service_coverage').coverage_notes(st),
            'coverage_resolution':'Complete repository, consumer and required-check discovery before admission'}
@S.decision
def candidate_gaps(st):
    m=manifest(st)
    if m:
        from al_task_attribution import classify_changes
        changed=classify_changes(st)['discovery_paths'] if st.get('review_mode') != 'whole-mr' else S.changed_paths(st['identity']['merge_base'])
        opaque={row['path'] for row in S.source_rows() if G.opaque(row)}
        for raw in changed:
            p=raw; units=m.get('units',[])
            unit=V.classify_unit(p,opaque,m.get('service_coverage',{}).get('semantic_requirements'))
            if unit not in units: return ['new touched unit requires extended base/candidate gates: '+unit]
    return gate_gaps(st,'candidate')

def _discovery_state(st):
    """Run state that discovery reads directly; any other change is checked through its inputs."""
    from al_repository_facts import digest
    return digest({k:st.get(k) for k in ('identity','gate_manifests','review_mode','inherited_lineage','task_attribution','status')})


def _rerun_command(a,base=None):
    import shlex
    words=['gates','discover']
    if a.extend:words+=['--extend',a.extend]
    words+=['--paths-file',a.paths_file]
    base=base or a.base
    if base:words+=['--base',base]
    if a.bounded:words.append('--bounded')
    if getattr(a,'output',None):words+=['--output',a.output]
    return shlex.join(words)


def _check_base(a,st):
    """`--base` must name the run's pinned merge base; a moved ref names the fix."""
    if not a.base or a.base=='pinned-base':return
    pinned=st['identity']['merge_base']
    try:resolved=S.git_bytes('rev-parse','--verify','--quiet',a.base+'^{commit}').decode().strip()
    except (SystemExit,OSError,ValueError,subprocess.CalledProcessError):resolved=None
    if resolved==pinned:return
    found=('resolves to '+resolved) if resolved else 'does not resolve to a commit'
    refuse('--base '+a.base+' '+found+', but this run is pinned to merge base '+pinned
           +' (the ref may have moved since the run started). Re-run: '+_rerun_command(a,pinned))


def _emit_manifest(m,output):
    """Print the manifest, or write it atomically to --output and print a one-line summary."""
    raw=json.dumps(m,indent=2)
    if not output:
        print(raw);return
    import os
    import tempfile
    target=Path(output)
    data=(raw+'\n').encode()
    fd,tmp=tempfile.mkstemp(dir=str(target.parent) if str(target.parent) else '.',prefix='.'+target.name+'.',suffix='.tmp')
    try:
        with os.fdopen(fd,'wb') as handle:
            handle.write(data);handle.flush();os.fsync(handle.fileno())
        os.replace(tmp,target)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)
    print('gate manifest '+str(target)+' sha256='+hashlib.sha256(data).hexdigest()+' gates='+str(len(m.get('gates',[])))+' paths='+str(len(m.get('paths',[]))))


def _discover_requested_paths(a,st):
    paths=json.loads(Path(a.paths_file).read_text())
    if not isinstance(paths,list) or any(not isinstance(p,str) for p in paths):refuse('--paths-file must hold a JSON list of repository paths')
    if not a.extend:return paths,None
    if a.extend=='current':
        if not st.get('gate_manifests'):refuse('--extend current requires an admitted gate manifest')
        base=A.read_json(st['gate_manifests'][-1])
    else:
        ref=next((r for r in st.get('gate_manifests',[]) if a.extend in {r.get('stored_path'),r.get('sha256')}),None)
        if ref is None:
            try:base=json.loads(Path(a.extend).read_bytes())
            except (OSError,ValueError) as exc:refuse('--extend names no readable gate manifest: '+str(exc))
        else:base=A.read_json(ref)
    if not isinstance(base,dict) or not isinstance(base.get('paths'),list):refuse('--extend manifest has no path list')
    return sorted(set(base['paths'])|set(paths)),base


def _sibling_writer_drift(a,sid,st):
    """Name the active writers behind a moving discovery input instead of a raw capture drift."""
    from al_writers import sibling_drift
    def current():
        with al_store.locked(sid):return al_store.load(sid)
    return sibling_drift('gates discover',st,current=current,rerun=_rerun_command(a))


@S.decision
def _discover_window(st,paths,bounded):
    """Discovery and the validation of its manifest, from one stability-checked observation
    of the working copy (#25): the run-state inputs, membership listing and capture are read once."""
    m=D.discover(st,paths,bounded=bounded)
    D.validate_manifest(st,m)
    return m,V.last_inputs_key()



def _discovery_active_writers(st):
    """Normal authoring may overlap observation, never manifest admission."""
    from al_writers import operation_gaps
    from al_gate_continuation import _uncertain
    active = sorted(w['id'] for w in st.get('writers', {}).values() if w['state'] == 'ACTIVE')
    allowed = {'writer ' + name + ' is ACTIVE' for name in active}
    missing = [gap for gap in operation_gaps(st) if gap not in allowed]
    missing += ['owned cleanup unresolved: ' + entry['id']
                for entry in st['evidence']['entries'] if _uncertain(entry)]
    if missing:
        refuse('gates discover blocked: ' + '; '.join(missing)
               + '. Run `recovery next` for the supported reconciliation command.')
    return active


def _discover(a,sid):
    """Analyse outside the run admission lock; lock only to read and to save.

    The state discovery depended on is re-checked under the saving lock: an unchanged
    run state, or unchanged inventory inputs, admits the result; otherwise discovery
    refuses with the exact command to re-run. Writers and amendments proceed meanwhile."""
    with al_store.locked(sid):
        st=al_store.load(sid)
        if st['status']!='RUNNING':refuse('run is not running; explicit resume required')
        _discovery_active_writers(st)
    # `pinned-base` (as the docs write it) names the run's pinned merge base.
    _check_base(a,st)
    paths,extended=_discover_requested_paths(a,st)
    observed=_discovery_state(st)
    with V.reuse_inventories():
        with _sibling_writer_drift(a,sid,st):
            m,validated=_discover_window(st,paths,a.bounded)
        with al_store.locked(sid):
            current=al_store.load(sid)
            if _discovery_state(current)!=observed:
                inputs=V.inventory_inputs(current,m.get('paths',[]),m.get('ci_context'),bounded=m.get('discovery_mode')=='bounded')
                if current['status']!='RUNNING' or V.inputs_key(inputs)!=validated:
                    refuse('run state changed while gates discover was analysing (base, planned paths, task changes or CI context); '
                           'nothing was saved. Re-run: '+_rerun_command(a))
            active = _discovery_active_writers(current)
            if not active:
                from al_gate_recovery import planning
                planning(current,sid,m.get('paths',[]))
                _save_manifest(current,sid,m,a.paths_file,revalidation='extend' if a.extend=='current' else None)
    _emit_manifest(m,a.output)
    if active:
        import sys
        import shlex
        destination = str(a.output) if a.output else '<saved-manifest.json>'
        print('gates discover: observation only while writer(s) ' + ', '.join(active)
              + ' remain ACTIVE; manifest not admitted. After writers settle, use gates plan --file '
              + shlex.quote(destination) + '. Gates plan revalidates before admission.', file=sys.stderr)


def _save_manifest(st,sid,m,source,*,revalidation=None):
    m.setdefault('id','G'+str(len(st.get('gate_manifests',[]))+1))
    m['revision']=len(st.get('gate_manifests',[]))+1
    st.setdefault('gate_manifests',[]).append(A.snapshot_bytes(sid,json.dumps(m,sort_keys=True).encode(),'gate-manifest',source))
    if revalidation and len(st['gate_manifests']) > 1:
        from al_gate_refresh import revalidate_discovery
        revalidate_discovery(st,st['gate_manifests'][-2],m,st['gate_manifests'][-1]['sha256'],
                             only_revalidated=revalidation=='plan')
    if st.get('gate_recovery'):st['gate_recovery']['replacement_manifest']=st['gate_manifests'][-1]['sha256']
    al_store.save(sid,st)


def cmd_gates(a,sid):
    if a.action=='discover':
        return _discover(a,sid)
    st=al_store.load(sid)
    if a.action=='plan':
        from al_gate_recovery import planning
        m=json.loads(Path(a.file).read_bytes())
        with V.reuse_inventories():
            D.validate_manifest(st,m)
            planning(st,sid,m.get('paths',[]))
        _save_manifest(st,sid,m,a.file,revalidation='plan')
        import sys
        import al_gate_currency as Currency
        for gate,path in Currency.foreign_gate_sources(m):
            print('warning: gate '+str(gate)+' cites '+path+', which is not a repository rule file; '
                  'review admission keeps it only while that file is unchanged',file=sys.stderr)
        _emit_manifest(m,getattr(a,'output',None)); return
    if a.action=='decision':
        m=manifest(st)
        if not m or a.id not in [g['id'] for g in m['gates']]: refuse('unknown gate ID')
        if not a.reason or not a.source: refuse('decision requires explicit user source and reason')
        if a.decision=='exception':
            row=Exceptions.record(st,sid,m,next(g for g in m['gates'] if g['id']==a.id),a.source,a.reason)
            al_store.save(sid,st);print(json.dumps({'baseline_exception':row,'evidence_status':'FAIL'},indent=2));return
        runs=[r for r in st.get('gate_runs',[]) if r['gate']==a.id and r['stage']=='base' and r['manifest']==st['gate_manifests'][-1]['sha256']]
        failed=L.find(st,runs[-1]['evidence']) if runs else None
        gate=next(g for g in m['gates'] if g['id']==a.id)
        if runs and runs[-1].get('env_fingerprint')!=L.scope_fingerprint([],gate['env_names']):refuse('baseline decision environment changed')
        if not failed or failed['status']!='FAIL' or not failed.get('log') or not Path(failed['log']).is_file() or L.file_sha(failed['log'])!=failed.get('log_sha256'):refuse('baseline decision requires current manifest failed base evidence')
        st.setdefault('gate_decisions',{})[a.id]={'action':a.decision,'source':a.source,'reason':a.reason,'at':time.time(),
                                               'manifest':st['gate_manifests'][-1]['sha256'],'base_oid':m['base_oid'],'evidence':failed['id']}
        if a.decision in {'stop','defer'}:
            from al_recovery import checkpoint,close_occurrence
            reason='user '+a.decision+' for gate '+a.id
            binding={'kind':'gate-decision-stop','gate':a.id,'decision':dict(st['gate_decisions'][a.id])}
            ref=checkpoint(st,sid,reason,'Resume this gate decision with the bound stopping checkpoint',gate_decision=binding)
            st['gate_decisions'][a.id]['checkpoint']=ref['id']
            st.update(status='STOPPED_WITH_BLOCKERS',stop_reason=reason,stopping_checkpoint=ref['id'])
            close_occurrence(st)
            print('Run stopped by '+a.decision+'; checkpoint '+ref['id']+'. Resume with: resume --checkpoint '+ref['id'])
            print('Base failures ordinarily are the baseline and need no defer/stop decision.')
        al_store.save(sid,st); return
    if a.action=='status':
        print(json.dumps(status(st),indent=2)); return
    if a.action=='ci-evidence':
        import al_ci_evidence as CIEvidence
        print(json.dumps(CIEvidence.record(st,sid,manifest(st),a),indent=2,sort_keys=True)); return
    refuse('gate run must use unlocked dispatcher')

def _accepted(sid,m,g,stage,pinned):
    """'advisory' or 'accepted-existing-failure' when a finished non-passing gate does not block."""
    if is_advisory(g):return 'advisory'
    if stage=='base':pinned=m['base_oid']
    if pinned is None:return None
    try:state=gate_result(al_store.load(sid),m,g,stage,pinned)
    except (Exception,SystemExit):return None
    return state if state=='accepted-existing-failure' or (stage=='base' and state=='accepted-base-decision') else None


def _replay(sid,st,entry,g,stage,ref,fp,env_fingerprint,log,invocation,cache,hit):
    """Record an action-cache hit as this gate's run: the original log and result, bound to
    the current manifest, fingerprint and environment like an execution (issue #26)."""
    try:
        sha=Cache.restore_log(hit,log)
        status,code,note=hit['status'],hit['exit'],hit['note'] or ''
        entry.update({k:v for k,v in (hit.get('extra') or {}).items() if k in Cache.GATE_EXTRA_FIELDS})
        entry['counts']=hit.get('counts') or {}
    except (OSError,KeyError) as exc:
        log.write_text('cached result unavailable: '+str(exc)+'\n');sha=L.file_sha(log)
        status,code,note='INFRA',126,'cached result unavailable'
    entry['action_cache']=Cache.provenance(cache,hit)
    note=(note+'; ' if note else '')+Cache.reused_text(entry)
    entry['invocation']=invocation
    entry['fp_after']=E._fingerprint(entry)
    if entry['fp_after']!=entry['fp_before'] and status=='PASS':status,note='TORN','the scope changed while the cached result was recorded'
    if env_fingerprint!=L.scope_fingerprint([],g['env_names']):status,note='TORN','environment changed before finalization'
    entry.update(status=status,exit=code,ended_at=time.time(),log=str(log),log_sha256=sha,note=note,gate_stage=stage,gate_manifest=ref)
    with al_store.locked(sid):
        current=al_store.load(sid)
        previous=next((e for e in current['evidence']['entries'] if e['id']==entry['id']),None)
        if current['run_id']!=entry['run'] or not previous or previous.get('reservation')!=entry.get('reservation'):refuse('gate reservation changed before finalization')
        if entry['status']=='PASS' and current['gate_manifests'][-1]['sha256']!=ref:entry.update(status='INFRA',exit=126,note='gate manifest changed before finalization')
        current['evidence']['entries']=[entry if e['id']==entry['id'] else e for e in current['evidence']['entries']]
        runs=current.setdefault('gate_runs',[])
        runs[:]=[r for r in runs if r['evidence']!=entry['id']]
        runs.append({'gate':g['id'],'stage':stage,'manifest':ref,'fingerprint':fp,'evidence':entry['id'],'execution_kind':g['execution_kind'],'env_fingerprint':env_fingerprint,'sources':g.get('sources',[])})
        al_store.save(sid,current)


def cmd_run(a,sid):
    with al_store.locked(sid):
        st=al_store.load(sid); m=manifest(st)
        if not m: refuse('gate manifest missing')
        # A changed sourced rule would make every gate INFRA at launch ('source rule changed
        # before launch'): refresh it here, or stop once with the recovery commands (issue #32).
        from al_gate_refresh import settle, recovery_message
        checkpoint = getattr(a, 'writer_checkpoint', None)
        if checkpoint:
            from al_writer_handoff import checkpoint_rules, restart_checkpoint
            if (a.stage != 'base' or not a.id or not a.no_cache or a.resume or a.retry_failed):
                refuse('writer checkpoint requires a single uncached base smoke')
            writer = checkpoint_rules(st, checkpoint, m)
            if restart_checkpoint(st, sid, writer['files'])[1] != a.id:
                refuse('writer checkpoint requires the previously verified smoke')
            # Keep the original manifest. Only the pinned base is executed. Writer
            # finish and candidate verification still settle the live rules.
            settled = {'refreshed': False, 'stale': []}
        else:
            settled=settle(st)
        if settled['refreshed']:
            al_store.save(sid,st);m=manifest(st)
        elif settled['stale']:
            refuse(recovery_message(st,sid,settled['stale'],settled['blocked']))
        resume = getattr(a,'resume',False)
        retry_failed = getattr(a,'retry_failed',False)
        if retry_failed and not resume and not a.id:
            refuse('--retry-failed requires --resume or an explicit --id; use gates run --stage '
                   + a.stage + ' --id <gate> --retry-failed, or gates run --stage ' + a.stage + ' --resume --retry-failed')
        if retry_failed and a.id: resume = True
        selected = Continuation.select_continuation(st,m,a.stage,a.id,retry_failed) if resume else [g for g in m['gates'] if not a.id or g['id']==a.id]
        if not selected and not resume: refuse('unknown gate ID')
        if a.id and selected and all(g['applicability']=='UNRESOLVED' for g in selected): refuse('gate '+a.id+' is unverified: AL cannot execute it locally')
        selected=[g for g in selected if g['applicability']!='UNRESOLVED']
        ref=st['gate_manifests'][-1]['sha256']
    hook_deadline = a.timeout if a.timeout is not None else 1200
    check_deadline = a.timeout if a.timeout is not None else 300
    if any(g['category'] == 'pre-commit' and g['applicability'] == 'APPLICABLE' for g in selected):
        print(f"AL · {a.stage} pre-commit deadline: {hook_deadline:g} s per hook", flush=True)
    invocation=uuid.uuid4().hex;checkout=None;pinned=None
    selected_ids=[g['id'] for g in selected];results=[]
    def report():
        current=al_store.load(sid)
        value=Continuation.stage_report(current,a.stage,results,selected_ids)
        print(json.dumps(value,sort_keys=True))
        return value['stage_ready']
    def conclude(g,entry,pinned):
        status=entry['status']
        reused=Cache.reused_text(entry)
        print(L.row(entry,status)+(' · '+reused if reused else ''))
        results.append({'gate':g['id'],'evidence':entry['id'],'status':status})
        if reused:results[-1]['reused_from']=entry['action_cache']['origin']
        # An advisory gate's result and a pre-existing candidate failure are reported, not blocking.
        accepted=_accepted(sid,m,g,a.stage,pinned) if status not in {'PASS','TORN'} else None
        if accepted:
            results[-1]['accepted']=accepted
            print('AL · '+g['id']+' '+status+' does not block: '+('advisory in CI' if accepted=='advisory' else
                  'baseline failure, the candidate stage compares against it' if a.stage=='base' else 'pre-existing failure, identical at base'))
        # Every selected gate runs and all failures are listed at once (issue #33): a base failure
        # is the baseline (#38), and a blocking candidate failure still fails the stage after the
        # remaining gates have run. Only a torn run stops at once: the scope moved under the stage.
        if status=='TORN':
            if resume:report()
            raise SystemExit(1)
    with contextlib.ExitStack() as stack:
        for g in selected:
            if g['applicability']=='NOT_APPLICABLE': continue
            timeout = hook_deadline if g['category']=='pre-commit' else check_deadline
            env_fingerprint=L.scope_fingerprint([],g['env_names'])
            context={'stage':a.stage,'manifest':ref,'gate':g['id']}
            if resume:context.update(resume=True,explicit=bool(a.id),retry_failed=retry_failed)
            try:
                entry=E._create(sid,st['run_id'],area='gate-'+a.stage+'-'+g['id'],kind='check',tier='focused',argv=g['argv'],cwd=g['cwd'],scope=g['scope'],env_names=g['env_names'],sources=g.get('sources',[]),gate_context=context)
            except Continuation.DestinationSettled:
                continue
            log=L.log_dir(sid)/(entry['id']+'-gate.log')
            cache,_=Cache.gate_plan(st,m,g,a.stage,no_cache=getattr(a,'no_cache',False))
            # An explicit retry (--retry-failed, or --resume naming a gate) asks for a new execution.
            retry=retry_failed or (resume and bool(a.id))
            hit=None if retry else Cache.lookup(cache)
            if hit:
                if a.stage=='candidate' and pinned is None:pinned=S.candidate_fingerprint(st)
                fp=pinned if a.stage=='candidate' else m['base_oid']
                _replay(sid,st,entry,g,a.stage,ref,fp,env_fingerprint,log,invocation,cache,hit)
                conclude(g,entry,pinned)
                continue
            status='INFRA'; code=127; fp=None
            note='isolated '+a.stage+' gate';dirty=None
            preparation=projection=receipt=None
            entry['invocation']=invocation
            import al_pytest_policy as PytestPolicy
            pytest_requirements=PytestPolicy.gate_requirements(m,g)
            if g.get('package_script'):
                from al_package_output import PrivateOwner, Capture
                owner_type=PrivateOwner;private_output=Capture()
            else:owner_type=Owner;private_output=None
            with owner_type(log) as owner:
                owner.entry=entry
                if entry.get('gate_launch_phase') == 'reserved':
                    def record_launch():
                        entry['gate_launch_phase'] = 'launch-attempted'
                        children = entry['process_observation']['children']
                        entry['gate_launch_count'] = len(children) + 1 if isinstance(children, list) else None
                        E._commit(sid, entry)
                        if entry.get('rejected'):
                            refuse('gate reservation lost before launch')
                    owner.before_spawn = record_launch
                try:
                    package_preflight=None
                    if g.get('package_script'):
                        import al_package_checks
                        if g.get('review_state'):raise al_checkouts.MaterializationError('package review-state capture is unsupported')
                        package_preflight=al_package_checks.preflight(al_store.REPO_ROOT,g['package_script'])
                        entry['package_environment']=package_preflight['metadata']
                    current=al_store.load(sid)
                    if current['run_id']!=st['run_id'] or current['gate_manifests'][-1]['sha256']!=ref:
                        raise al_checkouts.MaterializationError('run or manifest changed before execution')
                    if pinned is not None and S.candidate_fingerprint(st)!=pinned:
                        raise CandidateChanged('source candidate changed between gates')
                    if checkout is None:
                        checkout=stack.enter_context(al_checkouts.materialize(st,a.stage,base=m['base_oid']))
                        if a.stage=='candidate':
                            pinned=checkout['capture']['fingerprint'] if pinned is None else pinned
                            if checkout['capture']['fingerprint']!=pinned:
                                raise CandidateChanged('source candidate changed during rebuild')
                        initial=R.scratch_state(checkout['root'])
                    current=al_store.load(sid)
                    if current['run_id']!=st['run_id'] or current['gate_manifests'][-1]['sha256']!=ref or manifest(current)!=m:
                        raise al_checkouts.MaterializationError('run or manifest changed before launch')
                    stale=stale_sources(m)
                    if checkpoint:
                        checkpoint_rules(current, checkpoint, m)
                        stale=stale_sources(m, checkout['root'], only=stale)
                    if stale:raise al_checkouts.MaterializationError('source rule changed before launch: '+', '.join(stale))
                    root=checkout['root']
                    before_state=R.scratch_state(root,initial)
                    if R.drift(initial,before_state,root):raise al_checkouts.MaterializationError('scratch changed between gates')
                    gaps=L.check_scope(g['scope'],g.get('sources',[]),g['cwd'],require_matches=False)
                    gaps+=Sources.capability_gaps(g['scope'],g.get('sources',[]),S.source_rows(root),g['cwd'],root=root)
                    if gaps:raise al_checkouts.MaterializationError('; '.join(gaps))
                    if env_fingerprint!=L.scope_fingerprint([],g['env_names']):raise CandidateChanged('declared environment changed before execution')
                    if (g['category']=='pre-commit' or g.get('package_script')) and g['execution_kind']=='local':
                        import al_check_setup
                        entry['execution_stage']='setup'
                        entry['hook_status']='NOT_RUN'
                        entry['setup']=[]
                        try:
                            if g.get('package_script'):
                                import al_package_checks
                                al_package_checks.prepare_setup(root,g['package_script'])
                            al_check_setup.execute(root,g['cwd'],owner,log,timeout,entry['setup'],argv=g['argv'],
                                **({'package_root':g['package_script']['manager']['cwd'],'private_output':private_output} if g.get('package_script') else {}))
                        finally:E._commit(sid,entry)
                        # Setup output belongs to the disposable checkout; hooks are checked
                        # against this prepared state, with source/locks already verified.
                        initial=R.scratch_state(root)
                        before_state=initial
                    if g.get('package_script'):
                        import al_package_checks
                        entry['package_runtime_tools']=al_package_checks.probe_runtime(root,g['package_script'],owner,private_output,log)
                    entry['execution_stage']='check'
                    cwd=al_checkouts.gate_cwd(root,g['cwd'])
                    fp=checkout['capture']['fingerprint'] if a.stage=='candidate' else m['base_oid']
                    key=R.execution_key(st,m,ref,g,a.stage,checkout['capture'],env_fingerprint,timeout)
                    entry['execution_key']=key
                    # Declared review-hook state is produced fresh by each execution, never by a receipt.
                    if 'task_attribution' in current and g['execution_kind']=='local' and not g.get('review_state') and not g.get('package_script'):
                        import al_execution_receipts as Receipts
                        import al_verification_prepare as Preparation
                        try:
                            preparation=Preparation.prepare(current,gate=g['id'],stage=a.stage)
                            projection=Receipts.project_execution(current,preparation['spec'],checkout,preparation,timeout)
                        except ValueError:
                            preparation=projection=None
                        if projection is not None:
                            entry['execution_projection_digest']=Receipts.execution_identity(projection)
                            E._commit(sid,entry)
                            receipt=Receipts.reuse_candidate(al_store.load(sid),projection,exclude_reservation=entry['reservation'])
                    # Every new run captures task attribution, so reuse is only through
                    # verified execution receipts; legacy key-cache reuse no longer exists.
                    if pytest_requirements:receipt=None  # Guard proof requires this owned source-bound execution.
                    if receipt:
                        log.write_text('Associated immutable execution receipt '+json.dumps(receipt,sort_keys=True)+'\n')
                        status='PASS';code=0
                    elif g['execution_kind']=='remote':
                        from al_remote_gates import execute_remote
                        status,code,provenance=execute_remote(st,g,a.stage,log,timeout,sid,entry,owner)
                        entry['remote_provenance']=provenance
                    elif g.get('package_script'):
                        import al_package_checks
                        proc=owner.spawn(g['argv'],cwd=cwd,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
                        entry['pid']=proc.pid;E._commit(sid,entry)
                        code,raw,output=inspect_call(owner,log,'capture',private_output.run,proc,timeout)
                        result=inspect_call(owner,log,'parse',al_package_checks.observed_result,g['package_script'],code,raw,output);del raw
                        entry['package_script_result']=result;entry['counts']=result['counts']
                        tools_after=inspect_call(owner,log,'recheck',al_package_checks.runtime_tools,root,g['package_script'])
                        tools_before={k:v for k,v in entry['package_runtime_tools'].items() if k not in {'node_version','manager_version'}}
                        if result['semantic_verdict']=='VERIFIED' and (entry['package_runtime_tools']['qualification_reasons'] or tools_before!=tools_after or not al_package_checks.preflight_current(package_preflight)):
                            result['semantic_verdict']='UNVERIFIED';result['reasons']=['runtime/configuration qualification is unavailable or changed']
                        entry['package_script_result']=result;entry['counts']=result['counts']
                        verdict=result['semantic_verdict'];status='PASS' if verdict=='VERIFIED' else verdict if verdict in {'FAIL','EMPTY','INFRA'} else 'INFRA'
                        note='package execution '+result['execution']+'; semantic coverage '+verdict
                        write_metadata(log,'RESULT',result)
                    else:
                        state_top=ReviewState.prepare(root,g['review_state']) if g.get('review_state') else None
                        try:
                            argv=base_loc_argv(root,g) if a.stage=='base' else g['argv']
                            with log.open('ab') as out:
                                out.write(('argv: '+json.dumps(g['argv'])+'\ncwd: '+str(cwd)+'\nexecution_sha256: '+R.key_digest(key)+'\ninvocation: '+invocation+'\n').encode())
                                if argv!=g['argv']:out.write(('executed at base: '+json.dumps(argv)+'\n').encode())
                                # Undeclared ambient installation switches (UV_NO_SYNC, PIP_NO_INDEX, ...) never reach the checkout.
                                hook_env,scrubbed=gate_environment(g['env_names'])
                                if scrubbed:out.write(('environment scrubbed: '+' '.join(scrubbed)+'\n').encode())
                                out.flush()
                                if g['category']=='pre-commit':
                                    hook_env.pop('NODE_PATH',None)
                                    bins=[]
                                    for setup in entry.get('setup',[]):
                                        directory=root/setup['cwd']
                                        bins.append(str(directory/('.venv/bin' if setup['manager']=='uv' else 'node_modules/.bin')))
                                        if setup['manager']=='uv':hook_env['VIRTUAL_ENV']=str(directory/'.venv')
                                    hook_env['PATH']=__import__('os').pathsep.join(bins+[hook_env.get('PATH','')])
                                if pytest_requirements:
                                    entry['pytest_guard_context']=PytestPolicy.launch_context(current,ref,g,a.stage,m['base_oid'],checkout['capture']['fingerprint'],invocation)
                                    hook_env[PytestPolicy.CONTEXT_ENV]=json.dumps(entry['pytest_guard_context'],sort_keys=True)
                                proc=owner.spawn(argv,cwd=cwd,env=hook_env,stdout=out,stderr=subprocess.STDOUT)
                                entry['pid']=proc.pid
                                if g['category']=='pre-commit':
                                    entry['hook_status']='RUNNING'
                                    print(f"AL · running repository hook {g['id']} ({timeout:g} s deadline); live output: {log}", flush=True)
                                E._commit(sid,entry)
                                try: code=proc.wait(timeout=timeout)
                                except subprocess.TimeoutExpired:
                                    code=stop(proc); status='INFRA'; note=f'timeout after {timeout:g} s'
                                    out.write(('\nAL: '+note+'\n').encode());out.flush()
                                else:
                                    status='PASS' if code==0 else ('INFRA' if code in {126,127} else 'FAIL')
                                    stop(proc)  # Reap surviving group members before inspecting reusable state.
                        except OSError as exc:
                            note='process failure: '+str(exc);log.write_text(note+'\n'); status='INFRA'
                        if state_top is not None:
                            # The declared location is removed even when its capture is refused.
                            try:captured=ReviewState.capture(root,g['review_state'])
                            finally:ReviewState.remove(state_top)
                            entry['review_state']=ReviewState.seal(st,sid,g,a.stage,fp,invocation,captured,entry,ref)
                    after_state=R.scratch_state(root,before_state,post_execution=True)
                    dirty=R.drift(before_state,after_state,root)
                    # Only an undeclared gate gets this; a declared review_state names its one location exactly.
                    inferred=R.hook_state(before_state,after_state) if dirty=='FAIL' and status=='PASS' and not g.get('review_state') and not g.get('package_script') else None
                    if inferred:
                        # A hook's own new `.git/<name>` state is removed and noted, like a declared review state.
                        target=root/'.git'/inferred
                        if target.is_symlink():raise al_checkouts.MaterializationError('hook state symlink refused')
                        shutil.rmtree(target) if target.is_dir() else target.unlink()
                        after_state=R.scratch_state(root,before_state,post_execution=True)
                        dirty=R.drift(before_state,after_state,root)
                        if dirty!='FAIL':
                            note=(note+'; ' if note else '')+'hook state .git/'+inferred+' removed'
                            log.write_bytes(log.read_bytes()+('\nhook state .git/'+inferred+' removed after execution\n').encode())
                    if dirty=='FAIL' and status=='PASS':
                        report='package checkout drift; raw path details suppressed' if g.get('package_script') else '\n'.join(R.drift_report(before_state,after_state))
                        status='FAIL';log.write_bytes(log.read_bytes()+('\nGenerated/checkout metadata drift detected\n'+report+'\n').encode())
                    if a.stage=='candidate' and S.candidate_fingerprint(st)!=checkout['capture']['fingerprint']:
                        status='TORN';note='source candidate changed during gate execution'
                except InspectionError as exc:
                    entry['package_failure']=exc.metadata
                    entry['cleanup']=dict(exc.metadata['cleanup'])
                    if Continuation._uncertain(entry):entry['interrupted']=True
                    observed=entry.get('package_script_result')
                    negative=observed and observed.get('semantic_verdict') in {'FAIL','EMPTY'}
                    status=observed['semantic_verdict'] if negative else 'INFRA'
                    code=observed['exit'] if negative else 126
                    note=('package observed '+status+'; ' if negative else '')+exc.metadata['reason']
                    if observed:
                        if observed['semantic_verdict']=='VERIFIED':
                            observed['semantic_verdict']='UNVERIFIED';observed['reasons']=[exc.metadata['reason']]
                        write_metadata(log,'RESULT',observed)
                except CandidateChanged as exc:
                    status='TORN';code=126;note=str(exc);log.write_text(str(exc)+'\n')
                except al_checkouts.MaterializationError as exc:
                    import al_check_setup
                    introduced=[]
                    if al_check_setup.unqualified(exc):
                        inputs,present=al_check_setup.policy_inputs(al_store.REPO_ROOT,al_check_setup.setup_unit(g))
                        # Setup files the change edits are the change's own: their refusal keeps blocking.
                        introduced=sorted(present&set(S.changed_paths(st['identity']['merge_base'])))
                    if al_check_setup.unqualified(exc) and not introduced:
                        # AL's own setup qualification cannot model this repository's setup, so the check
                        # never ran: it stays unverified and listed for review, never blocking (#157). The
                        # stage fingerprint and the setup-input digest bind the result: a changed candidate,
                        # setup file or package-manager environment asks for a new attempt.
                        status='INFRA';code=126;note=al_check_setup.UNQUALIFIED_NOTE+str(exc)
                        entry['setup_policy_inputs']=inputs
                        fp=m['base_oid'] if a.stage=='base' else pinned if pinned is not None else S.candidate_fingerprint(st)
                    elif introduced:
                        status='INFRA';code=126;fp=None
                        note='setup the change edits is not qualified by AL ('+', '.join(introduced)+'): '+str(exc)
                        if str(exc).startswith('unqualified authored install lifecycle'):
                            current_candidate = S.candidate_fingerprint(st)
                            fp = m['base_oid'] if a.stage == 'base' else current_candidate
                            entry['setup_blocked_candidate'] = current_candidate
                            entry['setup_policy_inputs'] = inputs
                            note += ('; this runtime cannot qualify this authored lifecycle or import a standalone install as proof. '
                                     'Retain the normal installation evidence and use a runtime that qualifies the lifecycle. '
                                     f'To retry this gate explicitly: gates run --stage {a.stage} --resume --id {g["id"]}')
                    else:
                        status='INFRA';code=126;fp=None;note=('dependency setup failed; hook NOT_RUN: '+str(exc)) if entry.get('execution_stage')=='setup' else 'rejected '+a.stage+' materialization'
                    with log.open('a') as out:out.write('Disposable materialization rejected during setup: '+str(exc)+'\n')
                except (L.FingerprintError, Sources.SourceError, SystemExit) as exc:
                    status='INFRA';code=126;fp=None;note='source capture/capability unavailable'
                    log.write_text(str(exc)+'\n')
                except KeyboardInterrupt:
                    owner.cancel()
                    if owner.proc is not None:entry['pid']=owner.proc.pid
                entry['fp_after']=E._fingerprint(entry)
                if entry.get('fingerprint_error') and status=='PASS':status='INFRA'
                if entry['fp_after']!=entry['fp_before'] and status=='PASS':status='TORN'
                if env_fingerprint!=L.scope_fingerprint([],g['env_names']):status='TORN'
                def persist(reason):
                    if reason:
                        entry['interrupted']=True
                        result_status,result_code,result_note='INFRA',130,'gate cancelled: '+reason
                    else:result_status,result_code,result_note=status,code,note
                    if entry.get('hook_status')=='RUNNING':entry['hook_status']=result_status
                    entry.update(status=result_status,exit=result_code,ended_at=time.time(),log=str(log),log_sha256=L.file_sha(log),note=result_note,gate_stage=a.stage,gate_manifest=ref)
                    current=al_store.load(sid)
                    previous=next((e for e in current['evidence']['entries'] if e['id']==entry['id']),None)
                    if entry['status']=='PASS' and current['gate_manifests'][-1]['sha256']!=ref:entry.update(status='INFRA',exit=126,note='gate manifest changed before finalization')
                    if current['run_id']!=entry['run'] or not previous or previous.get('reservation')!=entry.get('reservation'):refuse('gate reservation changed before finalization')
                    observation = entry.get('process_observation') or {}
                    if (reason and 'gate_launch_phase' in entry and not owner.spawn_attempted and entry.get('pid') is None
                            and al_process_observation.same_owner(entry)
                            and observation.get('children') == [] and 'reconciliation' not in entry):
                        proof = {'schema_version': 1, 'kind': 'gate-prelaunch-settlement-v1',
                                 'run': entry['run'], 'entry': entry['id'], 'reservation': entry['reservation'],
                                 'owner': observation['owner'], 'log_sha256': entry['log_sha256'], 'reason': reason}
                        settlement = A.snapshot_bytes(
                            sid, json.dumps(proof, sort_keys=True).encode(), 'check-reconciliation', 'gate owner')
                        original = {'schema_version': 1, 'entry': entry, 'contract': None}
                        saved_observation = A.snapshot_bytes(
                            sid, json.dumps(original, sort_keys=True).encode(), 'check-observation-v1', 'gate owner')
                        entry['reconciliation'] = {
                            'schema_version': 1, 'reason': 'the original gate owner cancelled before launching a check',
                            'artifact': settlement, 'observation': saved_observation,
                        }
                    if reason and 'reconciliation' in entry:
                        entry['note'] = 'interrupted check explicitly reconciled'
                    if entry['status']=='PASS':
                        try:A.read(current['gate_manifests'][-1])
                        except (OSError,ValueError,SystemExit):entry.update(status='INFRA',exit=126,note='gate manifest artifact unavailable at finalization')
                    if entry['status']=='PASS' and pytest_requirements:
                        entry['pytest_guard_completion']=owner.completion()
                        gaps=PytestPolicy.result_gaps(pytest_requirements,entry)
                        if gaps:entry.update(status='INFRA',exit=126,note='; '.join(gaps))
                    if entry['status']=='PASS' and projection is not None:
                        try:
                            fresh=Preparation.prepare(current,gate=g['id'],stage=a.stage)
                            if not Preparation.preparation_equivalent(current,preparation,fresh):raise ValueError('execution preparation changed before finalization')
                            if receipt:
                                associated_projection=Receipts.Versions.enable(current,projection) if projection['schema_version']==2 else projection
                                entry['execution_association']=Receipts.associate(current,fresh['destination'],receipt,entry['reservation'],
                                                                                {'projection':associated_projection,'preparation':fresh})
                            elif dirty is None:
                                completion=owner.completion()
                                if completion['complete']:
                                    entry['execution_completion']=completion
                                    entry['execution_receipt']=Receipts.seal_execution(current,entry,projection,completion)
                        except ValueError as exc:
                            entry.update(status='INFRA',exit=126,note=str(exc))
                    current['evidence']['entries']=[entry if e['id']==entry['id'] else e for e in current['evidence']['entries']]
                    runs=current.setdefault('gate_runs',[])
                    runs[:]=[r for r in runs if r['evidence']!=entry['id']]
                    runs.append({'gate':g['id'],'stage':a.stage,'manifest':ref,'fingerprint':fp,'evidence':entry['id'],'execution_kind':g['execution_kind'],'env_fingerprint':env_fingerprint,'sources':g.get('sources',[])})
                    if entry.get('reuse') and entry['status']=='PASS' and R.reuse_gaps(current,entry):
                        entry.update(status='INFRA',exit=126,note='reuse provenance invalid at finalization')
                    if a.stage=='candidate' and entry['status']=='PASS' and S.candidate_fingerprint(st)!=pinned:
                        entry.update(status='TORN',note='source candidate changed before finalization')
                    if entry['status']=='PASS' and env_fingerprint!=L.scope_fingerprint([],g['env_names']):
                        entry.update(status='TORN',note='environment changed before finalization')
                    al_store.save(sid,current)
                with al_store.locked(sid):
                    owner.finish(persist)
            # A run that changed its own checkout is AL's verdict on that change, not a result of
            # the check's inputs: it is never stored for reuse (nor is a REBUILD).
            if cache is not None and dirty is None:
                Cache.save(cache,entry,log,Cache.origin(st,sid,entry),Cache.GATE_EXTRA_FIELDS,replace=retry)
            if dirty in ('REBUILD','FAIL'):
                # Every selected gate runs (#33): the next one never inherits a changed checkout.
                stack.close();checkout=None
            conclude(g,entry,pinned)
    failed=[r for r in results if r['status']!='PASS' and not r.get('accepted')]
    if failed:
        print('AL · '+str(len(failed))+' gate(s) did not pass: '+', '.join(r['gate']+' '+r['status']+' ('+r['evidence']+')' for r in failed))
    if resume and not a.id:
        if not report():raise SystemExit(1)
    elif failed:
        if resume:report()
        raise SystemExit(1)
    elif resume and not report():raise SystemExit(1)

def register(sub):
    children=sub.add_parser('gates').add_subparsers(dest='action',required=True)
    p=children.add_parser('discover'); p.add_argument('--paths-file',required=True); p.add_argument('--base')
    p.add_argument('--extend',metavar='MANIFEST',help='extend an existing manifest ("current", its stored path or sha256, or a manifest file) with the paths in --paths-file')
    p.add_argument('--bounded',action='store_true',help='units reached only through dependency edges inherit their checks from the unit directory instead of a per-file analysis')
    p.add_argument('--output',metavar='FILE',help='write the manifest JSON atomically to FILE and print a one-line summary instead')
    p.set_defaults(fn=cmd_gates)
    p=children.add_parser('plan'); p.add_argument('--file',required=True)
    p.add_argument('--output',metavar='FILE',help='write the accepted manifest JSON atomically to FILE and print a one-line summary instead')
    p.set_defaults(fn=cmd_gates)
    p=children.add_parser('run'); p.add_argument('--stage',choices=['base','candidate'],required=True); p.add_argument('--id'); p.add_argument('--resume',action='store_true'); p.add_argument('--retry-failed',action='store_true'); p.add_argument('--writer-checkpoint', help='issued STANDARD writer for a pinned base smoke'); p.add_argument('--no-cache',action='store_true',help='neither reuse nor record action-cache results for these gates'); p.add_argument('--timeout',type=float,help='seconds per gate (default: 1200 for pre-commit, 300 otherwise)'); p.add_argument('--recovery-file',dest='operation_recovery_file'); p.set_defaults(fn=cmd_run)
    p=children.add_parser('decision'); p.add_argument('--id',required=True); p.add_argument('--action',dest='decision',choices=['fix','stop','defer','exception'],required=True); p.add_argument('--source',required=True); p.add_argument('--reason',required=True); p.set_defaults(fn=cmd_gates)
    children.add_parser('status').set_defaults(fn=cmd_gates)
    __import__('al_ci_evidence').register(children,cmd_gates)
