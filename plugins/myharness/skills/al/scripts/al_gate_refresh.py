"""A planned edit to a rule file refreshes the gate manifest in place instead of a replan.

When every stale reason names a path the plan already covers (a planned package.json, CI file
or new manifest) or a rule file the manifest already sources (a unit's nested AGENTS.md reached
from a planned file), AL rediscovers the same planned paths itself, at every writer finish and
phase step and before `gates run` materialises (`settle`). Base runs, decisions and exceptions of
gates whose definition did not change carry over: the base checkout and the command are the same.
Only a change reaching outside the planned paths still needs the Architect."""
import copy
import json
import time
from pathlib import Path
import al_artifacts as A
import al_gate_coverage as Coverage
import al_gate_currency as Currency
import al_gate_discovery as D
import al_ledger as L

REFRESHED=('gate_manifests','gate_runs','gate_decisions','gate_refreshes','gate_recovery')
SAME=('category','applicability','argv','cwd','scope','env_names','sources','units','execution_kind','review_state')


def sourced(m):
    """Rule files the manifest already sources: its rules and every gate's own source."""
    return {r['path'] for r in m['rules']}|{g['source']['path'] for g in m['gates'] if g.get('source')}


NEW_RULE='new repository rule source: '
SUBJECT=('source rule changed: ','source rule missing: ',NEW_RULE)


EXECUTION='sourced execution requirements changed; rediscover repository gates'


def writer_widening(st,currency):
    """Paths to add when the stale rules were written by this run's own writers (#184), else None.

    A writer admitted for `pytest.ini` or `requirements.txt` that creates it outside the planned
    paths changes the task's check requirements. Supervisors then rediscovered over the planned
    paths plus the writers' declared files by hand. That is mechanical when every stale rule is
    one a writer of this run declared (or the plan already covers or sources) and the only other
    reasons are the requirement changes such a rule causes. The refresh is still kept only if it
    makes the manifest current (`_refresh`), so anything it cannot explain still needs a plan.
    Only those rule files are added to the planned paths, never the writers' other files.

    A planned rule file that did not exist yet (`requirements.txt` in the planned paths) is the
    same case with nothing outside the plan: when at least one new rule source is writer-declared
    and every rule outside the plan is too, the refresh proceeds and adds no path ([])."""
    if currency['current'] or not currency.get('paths') or not st.get('gate_manifests'):return None
    import al_parallel
    import al_store
    owned=sorted({p for w in st.get('writers',{}).values() for p in w.get('files') or ()})
    if not owned:return None
    m=A.read_json(st['gate_manifests'][-1])
    declared=Coverage.Coverage(m.get('paths',[]));known=sourced(m)
    new_rules=[p for p in currency['paths'] if NEW_RULE+p in currency['reasons']]
    if not any(al_parallel.overlaps([p],owned) for p in new_rules):return None
    outside=[p for p in currency['paths'] if not declared(p) and p not in known]
    if not all(al_parallel.overlaps([p],owned) for p in outside):return None
    other={r for r in currency['reasons'] if not r.startswith(SUBJECT)}
    if not other<={Currency.REQUIREMENTS,EXECUTION} or currency.get('removed_sourced_rules') is True:return None
    root=al_store.REPO_ROOT
    return sorted(p for p in outside if (root/p).exists())


def refreshable(st,currency):
    if currency['current'] or not currency.get('paths') or not st.get('gate_manifests'):return False
    m=A.read_json(st['gate_manifests'][-1])
    declared=Coverage.Coverage(m.get('paths',[]));known=sourced(m)
    # Rediscovering the planned paths is deterministic, so a changed or removed rule the plan
    # already sources refreshes too; only a new rule outside the planned paths needs a plan.
    if not all(declared(p) or p in known for p in currency['paths']):return writer_widening(st,currency) is not None
    if not currency.get('pathless') or currency.get('removed_sourced_rules') is True:return True
    # A planned rule file a writer of this run declared and created: rediscover the same paths.
    if writer_widening(st,currency) is not None:return True
    # An edited sourced rule outside the planned paths also joins the task's changed paths. When
    # that is the only other change, the refresh adds exactly those rule files to the planned paths.
    other=[r for r in currency['reasons'] if not r.startswith(SUBJECT)]
    widened=currency.get('widened_paths') or []
    return other==[Currency.REQUIREMENTS] and bool(widened) and all(p in known and p in currency['paths'] for p in widened)


def _keep_planned(old,new):
    """A gate the plan resolved by hand stays resolved; only its source hash is renewed."""
    olds={g['id']:g for g in old['gates']};kept=[]
    for index,g in enumerate(new['gates']):
        o=olds.get(g['id'])
        if o and o['applicability']=='APPLICABLE' and g['applicability']=='UNRESOLVED' and o['category']==g['category']:
            new['gates'][index]=dict(copy.deepcopy(o),source=g.get('source') or o.get('source'));kept.append(g['id'])
    return kept


def _candidates(st,old,widened=()):
    paths=sorted(set(old['paths'])|set(widened)) if widened else old['paths']
    fresh=D.discover(st,paths,old.get('ci_context'),bounded=old.get('discovery_mode')=='bounded')
    merged=copy.deepcopy(fresh);kept=_keep_planned(old,merged)
    out=[(merged,kept)] if kept else []
    return out+[(fresh,[])]


def refresh(st):
    """Current gate currency, after refreshing the manifest when only planned paths went stale.

    Currency, rediscovery and both validations ask about one unchanged worktree within
    this call, so identical inventory questions are answered once."""
    import al_gate_inventory as V
    with V.reuse_inventories():
        return _refresh(st)


def _refresh(st):
    currency=Currency.check(st)
    if not refreshable(st,currency):return currency
    old_ref=st['gate_manifests'][-1];old=A.read_json(old_ref)
    widened=currency.get('widened_paths',[]) if currency.get('pathless') else []
    added=writer_widening(st,currency)
    if added is not None:widened=sorted(set(widened or [])|set(added))
    for m,kept in _candidates(st,old,widened):
        try:D.validate_manifest(st,m)
        except SystemExit:continue
        m['id']=old.get('id','G1');m['revision']=len(st['gate_manifests'])+1
        ref=A.snapshot_bytes(st['session_id'],json.dumps(m,sort_keys=True).encode(),'gate-manifest','gate refresh')
        st['gate_manifests'].append(ref)
        after=Currency.check(st)
        if not after['current']:
            st['gate_manifests'].pop();continue
        carried=_carry(st,old,old_ref['sha256'],m,ref['sha256'])
        recovery=st.get('gate_recovery')
        if recovery and recovery.get('replacement_manifest')==old_ref['sha256']:recovery['replacement_manifest']=ref['sha256']
        st.setdefault('gate_refreshes',[]).append({'superseded':old_ref['sha256'],'manifest':ref['sha256'],'reasons':currency['reasons'],
                                                   'carried':carried,'kept_planned':kept,'at':time.time(),
                                                   **({'added_paths':widened} if widened else {})})
        return after
    return currency


def _same_verification_contract(old, new):
    # Discovery may enumerate new files inside a planned directory. Only the scope
    # of a mechanically inapplicable gate may expand; every executable gate is exact.
    ignored = {'paths', 'revision', 'id', 'gates', 'service_coverage'}
    def without(value, keys):
        return {k: v for k, v in value.items() if k not in keys}
    if without(old, ignored) != without(new, ignored):
        return False
    before, after = old['service_coverage'], new['service_coverage']
    if (before['bindings'] != after['bindings']
            or without(before['assessment'], {'projection_sha256'}) != without(after['assessment'], {'projection_sha256'})):
        return False
    earlier = {g['id']: g for g in old['gates']}
    if earlier.keys() != {g['id'] for g in new['gates']}:
        return False
    for gate in new['gates']:
        previous = earlier[gate['id']]
        if gate['applicability'] == 'UNRESOLVED':
            return False
        if gate == previous:
            continue
        if (gate['applicability'] != 'NOT_APPLICABLE' or without(previous, {'scope'}) != without(gate, {'scope'})
                or previous['scope'] != old['paths'] or gate['scope'] != new['paths']):
            return False
    return True


def refresh_verification_scope(st, currency):
    """Rediscover once under the verify lock. Commit only a current, independently validated contract."""
    import al_gate_inventory as V
    if currency.get('reasons') != [Currency.REQUIREMENTS] or not st.get('gate_manifests') or st.get('gate_recovery'):
        return currency
    previous = st['gate_manifests'][-1]
    old = A.read_json(previous)
    with V.reuse_inventories():
        new = D.discover(st, old['paths'], old.get('ci_context'), bounded=old.get('discovery_mode') == 'bounded')
        covered = Coverage.Coverage(old['paths'])
        if not all(covered(path) for path in new['paths']):
            return currency
        # The validator canonicalizes discovery defaults (including empty env_names and sources).
        D.validate_manifest(st, new)
        if not _same_verification_contract(old, new):
            return currency
        new.update(id=old['id'], revision=len(st['gate_manifests']) + 1)
        ref = A.snapshot_bytes(st['session_id'], json.dumps(new, sort_keys=True).encode(),
                               'gate-manifest', 'verification scope rediscovery')
        proposed = dict(st, gate_manifests=[*st['gate_manifests'], ref])
        after = Currency.check(proposed)
        if not after['current']:
            return currency
        st['gate_manifests'].append(ref)
        # Re-execute both stages. A new manifest grants no inherited pass, exception or decision.
        st.setdefault('gate_refreshes', []).append({'superseded': previous['sha256'], 'manifest': ref['sha256'],
            'reasons': currency['reasons'], 'carried': [], 'kept_planned': [], 'at': time.time(),
            'added_paths': sorted(set(new['paths']) - set(old['paths']))})
        return after


def _carry(st,old,old_sha,new,new_sha):
    olds={g['id']:g for g in old['gates']}
    same=[g['id'] for g in new['gates'] if g['id'] in olds and all(olds[g['id']].get(k)==g.get(k) for k in SAME)]
    for r in list(st.get('gate_runs',[])):
        if r['manifest']!=old_sha or r['stage']!='base' or r['gate'] not in same:continue
        e=L.find(st,r['evidence'])
        # Reused and associated executions are bound to their manifest; those gates simply rerun.
        if e and not e.get('reuse') and not e.get('execution_association'):
            st['gate_runs'].append(dict(r,manifest=new_sha,carried_from=r.get('carried_from',old_sha)))
    for gate,decision in st.get('gate_decisions',{}).items():
        if gate in same and decision.get('manifest')==old_sha:
            decision.update(manifest=new_sha,carried_from=decision.get('carried_from',old_sha))
    return same


def _matching_executions(old, new):
    """Eligible gate names across two admitted discovery manifests.

    Scope/inventory metadata may move. Governing rules, execution policy, the
    gate itself and its independently sourced obligations must still match.
    """
    changing = {'id', 'revision', 'paths', 'gates', 'service_coverage'}
    if {k: v for k, v in old.items() if k not in changing} != {k: v for k, v in new.items() if k not in changing}:
        return []
    before, after = old.get('service_coverage'), new.get('service_coverage')
    if not before or not after:
        return []
    if (any(before.get(k) != after.get(k) for k in ('schema_version', 'repository', 'adapter', 'policy_version'))
            or not before.get('capture', {}).get('stable') or not after.get('capture', {}).get('stable')
            or before['capture']['implementation_binding'] != after['capture']['implementation_binding']):
        return []

    def requirements(coverage, gate):
        bindings = [row for row in coverage['bindings'] if row['gate_id'] == gate['id']]
        ids = {row['obligation_id'] for row in bindings} | set(gate.get('obligation_ids', []))
        required = [row for row in coverage['assessment']['required_bindings']
                    if row['id'] in ids or (gate.get('execution_signature')
                                           and row.get('execution_signature') == gate['execution_signature'])]
        return bindings, required

    earlier = {g['id']: g for g in old['gates']}
    return [g['id'] for g in new['gates'] if g == earlier.get(g['id'])
            and g['applicability'] == 'APPLICABLE' and g['execution_kind'] == 'local'
            and not g.get('review_state') and requirements(before, g) == requirements(after, g)]


def revalidate_discovery(st, old_ref, new, new_sha, *, only_revalidated=False):
    """Associate only the latest original attempt. Its evidence and verdict are immutable."""
    old_sha = old_ref['sha256']
    runs = st.get('gate_runs', [])
    latest = {(r['stage'], r['gate']): r for r in runs if r['manifest'] == old_sha}
    if only_revalidated:
        latest = {destination: r for destination, r in latest.items() if 'revalidated_from' in r}
    if not latest:
        return
    # An interrupted retry may only have its reservation. An older PASS is no longer the latest attempt.
    for entry in st['evidence']['entries']:
        reserved = entry.get('gate_reservation') or {}
        if reserved.get('manifest') == old_sha:
            key = (reserved['stage'], reserved['gate'])
            if key in latest and int(entry['id'][1:]) > int(latest[key]['evidence'][1:]):
                del latest[key]
    eligible = set(_matching_executions(A.read_json(old_ref), new))
    for (stage, gate), run in latest.items():
        if gate not in eligible or gate in st.get('gate_decisions', {}):
            continue
        entry = L.find(st, run['evidence'])
        if (not entry or entry['status'] not in {'PASS', 'FAIL', 'INFRA'} or entry.get('interrupted')
                or any(entry.get(k) for k in ('execution_association', 'action_cache', 'reuse'))
                or run.get('carried_from')):
            continue
        origin = run.get('revalidated_from', old_sha)
        if entry.get('gate_manifest') == origin:
            runs.append(dict(run, manifest=new_sha, revalidated_from=origin))


def authentic_revalidation(st, manifest, run, entry):
    """Recheck the issuing manifest and original destination without issuing new proof."""
    from al_analysis_cache import CURRENT
    origin = run['revalidated_from']
    if (not entry or entry.get('gate_manifest') != origin or entry.get('run') != st['run_id']
            or entry.get('gate_reservation') != {'manifest': origin, 'stage': run['stage'], 'gate': run['gate']}
            or entry.get('gate_stage') != run['stage'] or not entry.get('log')
            or not Path(entry['log']).is_file() or L.file_sha(entry['log']) != entry.get('log_sha256')):
        return False
    original = {k: v for k, v in run.items() if k != 'revalidated_from'}
    original['manifest'] = origin
    if original not in st['gate_runs']:
        return False
    ref = next((r for r in st['gate_manifests'][:-1] if r['sha256'] == origin), None)
    if not ref:
        return False
    def matching():
        return _matching_executions(A.read_json(ref), manifest)
    context = CURRENT.get()
    matches = context.get_or_compute('revalidated-gates', [ref, run['manifest']], matching) if context else matching()
    return run['gate'] in matches


def _unsettled(st):
    """Why a refresh cannot run now, or None: rediscovery needs inputs no one is editing."""
    active=sorted(w['id'] for w in st.get('writers',{}).values() if w.get('state')=='ACTIVE')
    if active:return 'writer(s) still active: '+', '.join(active)
    running=sorted(e['id'] for e in st.get('evidence',{}).get('entries',[]) if e.get('status')=='RUNNING' and not e.get('reconciliation'))
    if running:return 'check(s) still running: '+', '.join(running)
    return None


def _stale(st,changed=()):
    """Sourced rule files whose bytes changed, plus rule files among `changed` the plan does not source yet."""
    import al_gates as G
    import al_store
    m=A.read_json(st['gate_manifests'][-1]);known=sourced(m)
    fresh=[p for p in changed if Currency.rule_source(p) and p not in known and (al_store.REPO_ROOT/p).is_file()]
    return sorted(set(G.stale_sources(m))|set(fresh))


def _writer_rules(st):
    """New rule sources discovery actually reads that a writer of this run declared (#184).

    A rule-like name is only a candidate: the gate currency check (its answer is recorded and
    reused while nothing changed) says whether discovery reads it as a new repository rule. A
    candidate never refuses anything by itself."""
    import al_store
    m=A.read_json(st['gate_manifests'][-1]);known=sourced(m)
    owned={p for w in st.get('writers',{}).values() for p in w.get('files') or ()}
    candidates=[p for p in owned if Currency.recognised_rule_file(p) and p not in known and (al_store.REPO_ROOT/p).is_file()]
    if not candidates:return []
    reasons=set(Currency.check(st).get('reasons') or [])
    return sorted(p for p in candidates if 'new repository rule source: '+p in reasons)


def settle(st,*,changed=()):
    """Refresh the gate manifest at a writer or phase step when a rule source changed (issue #32).

    Cheap when nothing changed: only the sourced rule files are hashed. The refresh runs on a
    copy and is kept only when it made the manifest current, so a refused or partial
    rediscovery never changes state. Returns {'stale': [...], 'refreshed': bool, 'blocked': why}."""
    if not st.get('gate_manifests'):return {'stale':[],'refreshed':False,'blocked':None}
    stale=_stale(st,changed);tentative=False
    if not stale:
        if _unsettled(st):return {'stale':[],'refreshed':False,'blocked':None}
        stale=_writer_rules(st);tentative=True
        if not stale:return {'stale':[],'refreshed':False,'blocked':None}
    blocked=_unsettled(st)
    if blocked:return {'stale':stale,'refreshed':False,'blocked':blocked}
    from al_repository_capture import CaptureDrift,CaptureUnavailable
    trial=copy.deepcopy(st);before=len(st.get('gate_refreshes',[]))
    try:currency=refresh(trial)
    except (SystemExit,CaptureDrift,CaptureUnavailable) as exc:
        return {'stale':stale,'refreshed':False,'blocked':'rediscovery refused: '+str(getattr(exc,'code',None) or exc)}
    if not currency.get('current') or len(trial.get('gate_refreshes',[]))==before:
        if tentative:
            # Not refreshable here: everything stays as it was before #184 (the currency check
            # at review still names what needs a plan).
            return {'stale':[],'refreshed':False,'blocked':None}
        return {'stale':stale,'refreshed':False,'blocked':'; '.join(currency.get('reasons') or ['gate obligations need a replacement plan'])}
    # Only the refresh's own records move over; callers keep their references to the rest of the state.
    for key in REFRESHED:
        if key in trial:st[key]=trial[key]
    print('AL · gates refreshed: rule source changed: '+', '.join(stale)+' · manifest revision '
          +str(len(st['gate_manifests']))+' (unchanged gates keep their base runs and decisions)',flush=True)
    return {'stale':stale,'refreshed':True,'blocked':None}


def recovery_message(st,sid,stale,blocked):
    """One refusal naming the changed rule sources and the exact commands that replan them."""
    import shlex
    import al_ledger
    m=A.read_json(st['gate_manifests'][-1])
    file=al_ledger.log_dir(sid)/'gate-refresh-paths.json'
    file.write_text(json.dumps(stale,indent=2)+'\n')
    discover=['gates','discover','--extend','current','--paths-file',str(file)]
    if m.get('discovery_mode')=='bounded':discover.append('--bounded')
    return ('gates run stopped before any gate: rule sources changed since the gate plan: '+', '.join(stale)
            +'\nAL could not refresh the gate manifest automatically ('+blocked+').'
            +'\nRecover (the paths file already lists the changed rule sources):'
            +'\n  '+shlex.join(discover)
            +'\n  gates plan --file <manifest>   (only when the discovered manifest needs resolving)'
            +'\nthen rerun gates run.')
