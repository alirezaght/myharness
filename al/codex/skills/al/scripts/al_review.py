"""Fresh and comparison Architect reports bound to immutable packets."""
import json
import time
from pathlib import Path
import al_artifacts as A
import al_assessments
import al_ledger as L
import al_scope as S
import al_store
import al_task
import al_traceability as T
from al_schema import refuse
from al_transitions import require_transition
from al_writers import operation_gaps
from al_gates import candidate_gaps
from al_transitions import workflow_gaps
import al_comparison
import al_review_history
import al_review_attempts as B
from al_render import render_line
from al_behavior_observations import behavior_gaps
import al_review_behavior as Behavior

NO_FINDINGS={'blocking':0,'nonblocking':0,'core':0,'tests':0,'both':0}

def review_gaps(st, *, issuer_policy=None):
    import al_light
    if al_light.active(st):
        import al_light_review
        return al_light_review.gaps(st)
    r=st.get('review')
    if not r or r.get('stage')!='comparison-saved': return ['latest Architect fresh/comparison review incomplete']
    if r['candidate']['fingerprint']!=S.candidate_fingerprint(st): return ['review candidate changed']
    try:
        Behavior.validate_review_lineage(st,r)
        fresh=A.read_json(r['fresh']); comparison=A.read_json(r['comparison'])
        if Behavior.enabled(st) and any(row['result']=='blocked' for row in fresh['counterexample_search']):return ['independent fresh counterexample assessment remains blocked']
        validate_report(st,fresh,'fresh',issuer_policy=issuer_policy)
        blocking,_=validate_report(st,comparison,'compare',issuer_policy=issuer_policy)
        al_assessments.validate(comparison,r['candidate'])
        if blocking: return ['latest review has blocking findings']
    except (OSError,ValueError,KeyError,SystemExit) as exc: return ['review artifact invalid: '+str(exc)]
    return []

def review_only(st):
    """A verification-only run: no AL writer ever changed the candidate (whole-MR review or a
    pre-existing change)."""
    return not st.get('writers')


def started_without_observations(st):
    """raw_started_without_observations less a developer override of it (al_overrides, #298)."""
    from al_overrides import waive
    return waive(st,'review-order',raw_started_without_observations(st))


def raw_started_without_observations(st):
    """The current review began while behavior observations were missing: it cannot approve."""
    review=st.get('review') or {}
    if not review.get('behavior_gaps_at_start'):return []
    return ['review '+str(review.get('id'))+' started without behavior observations '+str(review['behavior_gaps_at_start'])
            +'; record them (`behavior observe`) and start a new review (`review-start`, allowed once this review is complete and every observation is recorded)']


@S.decision
def approval_gaps(st, *, issuer_policy=None):
    from al_service_coverage import admission_gaps
    from al_acceptance import completion_gaps
    import al_light
    if al_light.active(st):
        # The light route (#184): the shared guards, then the light review, authority and limits
        # in place of behaviour observations and the fresh/comparison review.
        return completion_gaps(st)+admission_gaps(st,current=True)+S.unresolved_index_gaps(S.capture_candidate(st))+S.child_content_gaps(S.capture_candidate(st))+operation_gaps(st)+workflow_gaps(st)+L.gaps(st,'broad')+candidate_gaps(st)+al_light.approval_gaps(st)
    return completion_gaps(st)+admission_gaps(st,current=True)+S.unresolved_index_gaps(S.capture_candidate(st))+S.child_content_gaps(S.capture_candidate(st))+operation_gaps(st)+workflow_gaps(st)+L.gaps(st,'broad')+candidate_gaps(st)+behavior_gaps(st)+review_gaps(st,issuer_policy=issuer_policy)+started_without_observations(st)

def prior_findings(st):
    return al_review_history.findings(st)


def fresh_history_compatible(st,findings,saved=False):
    prior=prior_findings(st)
    try:
        T.obligations(prior,findings,fresh=True)
    except SystemExit:
        sources={finding['id']:finding['source'] for finding in prior}
        conflict=next((f['id'] for f in findings if f['id'] in sources and sources[f['id']]!=f['source']),None)
        if conflict is not None:
            if saved:
                refuse('saved fresh finding ID '+conflict+' conflicts with historical source identity; comparison inputs were not captured; immutable saved reports and old pinned runs are not repaired by this check')
            refuse('fresh finding ID '+conflict+' conflicts with historical source identity; change the new report local finding ID and resubmit the unsaved fresh report using the same issued attempt')
        raise


@S.decision
def _review_inputs(st):
    """The review's read-only completeness checks and its candidate, from one stability-checked
    observation of the working copy (each check re-reading the candidate costs a full capture)."""
    # A verification-only run reviews a change AL did not write; its own tests not demonstrating a
    # scenario is a finding for the review, not a reason it cannot start (#190). Approval still
    # needs every observation (approval_gaps).
    unobserved=behavior_gaps(st)
    behavior=[] if review_only(st) else unobserved
    missing=S.unresolved_index_gaps(S.capture_candidate(st))+S.child_content_gaps(S.capture_candidate(st))+workflow_gaps(st)+L.gaps(st,'broad')+candidate_gaps(st)+behavior
    if st.get('gate_manifests'):
        # The one full inventory between planning and approval: the candidate's obligations must
        # still match the planned manifest.
        import al_gate_inventory as V
        from al_overrides import waive  # the same coverage overrides approval honours (#298)
        missing+=waive(st,'coverage',V.gaps(st,A.read_json(st['gate_manifests'][-1])))
    if missing:return missing,None,unobserved
    candidate=S.capture_candidate(st)
    candidate['changed_paths']=S.changed_paths(candidate['base'])
    return missing,review_candidate(st, st["session_id"], candidate),unobserved


@S.decision
def _admitted_inputs(st):
    """The review-start transition checks and the review inputs, from one stability-checked
    observation of the working copy (#35): admission (gate currency, coverage readiness,
    workflow gaps) and the review's completeness checks each opened their own window, and
    every window re-verified the recorded inventory against a new listing.

    The transition runs on a copy of the run state, so a window that has to be evaluated
    again (the working copy moved) starts from the state as loaded."""
    import copy
    work=copy.deepcopy(st)
    require_transition(work,'review-start','REVIEW')
    missing,candidate,unobserved=_review_inputs(work)
    return work,missing,candidate,unobserved


def observation_todo(st,missing):
    """For missing behavior observations, the ready-to-fill templates and the one command that
    records them (#184). Written outside the run's state, so the refusal changes nothing; when
    the templates cannot be built the refusal stays as it was."""
    if not any(str(m).startswith('missing current behavior scenario') for m in missing):return ''
    try:
        import tempfile
        import al_behavior_observations as Observations
        import al_planning_template as Template
        templates=Template.observation_templates(st,Observations.behavior_packet(st))
        if not templates:return ''
        handle,path=tempfile.mkstemp(prefix='al-'+st['session_id']+'-observations-',suffix='.json')
        with open(handle,'w') as out:json.dump(templates,out,indent=2,sort_keys=True)
    except (Exception,SystemExit):
        # A diagnostic never replaces the refusal it accompanies.
        return ''
    return ('. '+str(len(templates))+' ready-to-fill observation template(s) for exactly these scenarios: '+path+
            ' (replace every FILL: value from the passing runs: evidence ids, assertion locations, what each run showed), '
            'then record them all at once with `behavior observe --file '+path+'`')


def review_candidate(st, sid, candidate):
    """Retain the complete capture and give the reviewer bounded, attributable content."""
    limit = 24 * 1024
    file_inventory = json.dumps(candidate["files"], sort_keys=True).encode()
    if (len(file_inventory) <= 1024 * 1024 and len(candidate["diff"].encode())
            + sum(len(v["content"]) for v in candidate["untracked"].values()) <= limit):
        return candidate
    import base64
    import al_assessments
    compact = dict(candidate)
    compact["rollout_triggered"] = al_assessments.triggers(candidate)[0]
    compact["diff_artifact"] = A.snapshot_bytes(sid, candidate["diff"].encode(), "candidate-diff", "repository")
    selected = set(candidate["changed_paths"])
    if st.get("writers") and st.get("review_mode") != "whole-mr":
        from al_task_attribution import classify_changes
        selected.difference_update(classify_changes(st)["unchanged_preexisting"])
    compact["review_paths"] = sorted(selected)
    if len(file_inventory) > limit:
        compact["file_inventory_artifact"] = A.snapshot_bytes(sid, file_inventory, "candidate-file-inventory", "repository")
        compact["files"] = [row for row in candidate["files"] if row["path"] in selected]
        if len(json.dumps(compact["files"]).encode()) > limit:
            compact["files"] = []
    import al_light
    if al_light.active(st):
        compact["light_size"] = al_light.measure(st, candidate)
    # Scope only the presentation. Keep the complete file identities and full candidate digest.
    diff = candidate["diff"]
    if selected != set(candidate["changed_paths"]):
        diff = S.git_bytes("diff", "--binary", candidate["base"], "--", *sorted(selected)).decode(errors="replace") if selected else ""
    compact["diff"] = diff if len(diff.encode()) <= limit else ""
    if not compact["diff"] and diff:
        compact["review_diff_artifact"] = A.snapshot_bytes(sid, diff.encode(), "review-scope-diff", "repository")
    remaining = limit - len(compact["diff"].encode())
    compact["untracked"] = {}
    refs = {}
    for path, item in candidate["untracked"].items():
        if path in selected and len(item["content"]) <= remaining:
            compact["untracked"][path] = item
            remaining -= len(item["content"])
        else:
            refs[path] = A.snapshot_bytes(sid, base64.b64decode(item["content"]), "candidate-file", path)
    encoded_refs = json.dumps(refs, sort_keys=True, indent=2).encode()
    if len(encoded_refs) > limit:
        compact["untracked_manifest"] = A.snapshot_bytes(sid, encoded_refs, "candidate-file-references", "repository")
    else:
        compact["untracked_artifacts"] = refs
    return compact


def cmd_review_start(a,sid):
    import al_light
    current=al_store.load(sid)
    if al_light.active(current) and current['phase']=='VERIFICATION':
        # A light change beyond the limits or creating a new unit escalates before any review (#184).
        if al_light.escalate_if_exceeded(current,sid,'review-start'):return
    st,missing,candidate,unobserved=_admitted_inputs(al_store.load(sid))
    if missing:
        from al_overrides import GAPS_HINT
        refuse('review evidence incomplete: '+str(missing)+observation_todo(st,missing)+GAPS_HINT)
    if al_light.active(st):
        import al_light_review
        return al_light_review.start(st,sid,candidate)
    st['review_iteration']+=1
    import al_review_delta as Delta
    previous=st.get('review')
    mode,reasons,detail=Delta.plan(st,previous,candidate,getattr(a,'mode',None) or 'auto')
    st['review']={'id':'R'+str(st['review_iteration']),'stage':'fresh','candidate':candidate,'task_hash':al_task.task_hash(st),'packets':{},'correction_consumed':False,
                  'mode':mode,'plan_basis':Delta.plan_basis(st),'snapshot':Delta.snapshot(st,sid,candidate),'started_at':time.time()}
    if detail:st['review']['delta']=Delta.record(sid,detail)
    elif previous and getattr(a,'mode',None)!='full':st['review']['full_reasons']=reasons
    if review_only(st) and unobserved:
        st['review']['behavior_gaps_at_start']=unobserved
        print('AL · review-start · reviewing without behavior observations for '+str(len(unobserved))+' scenario(s); '
              'the reviewer judges them from the change itself (the packet lists them); approval needs them recorded and a new review')
    Behavior.initialize(st,st['review'])
    st['findings']=dict(NO_FINDINGS); st['review_status']='checking'
    al_store.set_phase(st,'REVIEW'); al_store.save(sid,st); print(render_line(st))
    if mode=='delta':
        print('AL · delta review against '+detail['base_review']+': '+str(len(detail['paths']))+' changed path(s), '+str(len(detail['prior_findings']))+' earlier finding(s); resume the same Architect agent with the delta packet')
        import al_agents
        line=al_agents.instruction(st,'al-architect')
        if line:print(line)
    elif previous and getattr(a,'mode',None)!='full':print('AL · full review: '+'; '.join(reasons))
    from al_service_coverage import coverage_notes
    notes=coverage_notes(st)
    if notes:print('AL · '+str(len(notes))+" coverage gap(s) recorded as verification notes, not blockers (`gates status` coverage_notes)")

def _render_packet(ref,data):
    value={'packet':ref,'content':data}
    if data.get('review_mode')=='delta':
        return json.dumps(value,sort_keys=True,separators=(',',':'))
    return json.dumps(value,indent=2)

def cmd_packet(a,sid):
    st=al_store.load(sid); r=st.get('review')
    if not r or st['phase']!='REVIEW': refuse('review not started')
    if (r.get('route')=='light')!=(a.stage=='light'):
        refuse(('a light review has one packet: `review-packet --stage light`' if r.get('route')=='light'
                else 'the light packet needs a light review')+stage_hint(r))
    if r.get('route')=='light' and r.get('light') and getattr(a,'replace_unavailable_attempt',False):
        refuse('only an issued unsaved attempt may be replaced')
    if r['candidate']['fingerprint']!=S.candidate_fingerprint(st): refuse('review candidate changed')
    if a.stage=='compare' and r['stage'] not in {'comparison','comparison-saved'}: refuse('comparison unavailable until independent fresh report saved and compare started'+stage_hint(r))
    binding,new=B.issue(st,sid,a.stage,getattr(a,'replace_unavailable_attempt',False))
    if not new:
        ref=r['packets'][a.stage];raw=A.read(ref);data=json.loads(raw)
        if a.output:Path(a.output).write_bytes(raw)
        print(_render_packet(ref,data));return
    if r.get('route')=='light':
        import al_light_review
        return al_light_review.issue_packet(st,sid,r,binding,a.output,_render_packet)
    data={'attempt':binding,'schema_version':1,'review_id':r['id'],'stage':a.stage,'candidate_hash':r['candidate']['fingerprint'],'task_hash':r['task_hash'],
          'task_package':A.read_json(st['task_package']),'amendments':st['amendments'],'candidate':r['candidate'],
          'evidence':st['evidence'],'gates':st.get('gate_manifests',[]),'escapes':st.get('escapes',[])}
    # Checks AL did not verify (pipeline-verified CI jobs and services, recorded remote CI
    # results, pre-existing and advisory failures): the reviewer weighs them, they never block.
    from al_gates import unverified
    data['unverified']=unverified(st)
    # Results reused from the action cache, each with the run where it originally executed.
    from al_action_cache import annotate_packet
    data=annotate_packet(st,data)
    if a.stage=='fresh':
        data['reserved_finding_ids']=sorted({finding['id'] for finding in prior_findings(st)})
    if a.stage=='compare':
        data.update(fresh=A.read_json(r['fresh']),prior_findings=prior_findings(st),comparison_artifacts=st.get('comparison_artifacts',[]),approved_inputs=al_comparison.packet(st))
        data['comparison_contents'] = [{'artifact':ref,'content':A.read(ref).decode(errors='replace')} for ref in data['comparison_artifacts']]
    from al_rework_recovery_contract import lineage
    data["rework_recovery_lineage"]=lineage(st)
    data=Behavior.packet(st,data)
    import al_review_rules
    data['repository_review_rules']=al_review_rules.capture(st,sid)
    if r.get('mode')=='delta':
        import al_review_delta as Delta
        data=Delta.slim(st,data,r)
    import al_knowledge_context as K
    import al_light
    context = K.packet_context(data)
    data['knowledge'] = al_light.knowledge_slot(context['items'])
    data['knowledge_metadata'] = K.packet_metadata(context, delta=data.get('review_mode') == 'delta')
    raw=(json.dumps(data,sort_keys=True,separators=(',',':')) if data.get('review_mode')=='delta' else json.dumps(data,sort_keys=True,indent=2 if "diff_artifact" in data["candidate"] else None)).encode()
    ref=A.snapshot_bytes(sid,raw,'review-packet-'+a.stage+('-v2' if Behavior.enabled(st) else ''),'runtime')
    r['packets'][a.stage]=ref; al_store.save(sid,st)
    if a.output: Path(a.output).write_bytes(raw)
    print(_render_packet(ref,data))

@S.decision
def validate_report(st,report,stage, *, issuer_policy=None):
    r=st['review']; packet=r['packets'].get(stage)
    if not packet: refuse('review packet must be captured before report')
    packet_value=A.read_json(packet)
    from al_rework_recovery_contract import lineage,required_hashes
    if packet_value.get("rework_recovery_lineage")!=lineage(st):refuse("review recovery lineage changed")
    inspected = report.get('inspected_artifacts', [])
    if not isinstance(inspected, list) or not all(isinstance(item, str) for item in inspected):
        refuse('inspected_artifacts must be an array of SHA-256 strings for inspected artifacts')
    if not required_hashes(st)<=set(inspected):refuse("review did not inspect recovery decisions/receipts")
    Behavior.validate_report(st,report,stage,packet_value)
    if report.get('schema_version')!=(2 if Behavior.enabled(st) else 1) or report.get('stage')!=stage or report.get('review_id')!=r['id'] or report.get('reviewer_role')!='al-architect': refuse('review report schema/identity/role mismatch')
    if report.get('candidate_hash')!=r['candidate']['fingerprint'] or report.get('task_hash')!=(packet_value['task_hash'] if Behavior.enabled(st) else r['task_hash']) or report.get('packet_hash')!=packet['sha256']: refuse('report hashes do not match packet')
    B.validate(st,report,stage,packet,issuer_policy=issuer_policy)
    if not report.get('invocation_id') or not report.get('model') or packet['sha256'] not in report.get('inspected_artifacts',[]): refuse('report requires invocation/model and inspected packet provenance')
    if stage=='compare':
        fresh=A.read_json(r['fresh'])
        if report['invocation_id']==fresh['invocation_id']: refuse('fresh/comparison require separate invocations')
        required=set(al_comparison.required(st))
        if not required.issubset(set(report.get('inspected_artifacts',[]))):refuse('comparison did not inspect required approved input hashes')
        if not isinstance(report.get('plan_defects'),list): refuse('comparison must explicitly assess plan defects')
    counts=T.validate(st,report,() if stage=='fresh' else T.obligations(prior_findings(st),A.read_json(r['fresh'])['findings'],fresh=True))
    if stage=='fresh':fresh_history_compatible(st,report['findings'])
    return counts

NEXT={'fresh':'`review-packet --stage fresh`, then `review-fresh --file REPORT`',
      'fresh-saved':'`review-compare-start --plan PLAN`',
      'comparison':'`review-packet --stage compare`, then `review-result --file REPORT`',
      'comparison-saved':'the review result is saved; continue with the approval or the correction it requires',
      'light':'`review-packet --stage light`, then `review-result --file REPORT`',
      'light-saved':'the light review result is saved; continue with the approval or the correction it requires'}


def review_next(st):
    """The review's own next step (#186, #188): never `approved` for a review that requires changes."""
    review = st.get('review') or {}
    if review.get('route') == 'light':
        import al_light_review
        return al_light_review.next_step(st)
    if review.get('stage') != 'comparison-saved':
        return NEXT.get(review.get('stage'), '`recovery next`')
    blocking = (st.get('findings') or {}).get('blocking', 0)
    if blocking > 0:
        if st.get('correction_iteration', 0) >= st.get('max_correction_iterations', 0):
            return ('the review requires changes and the correction budget is spent: '
                    '`stopped --reason TEXT` with the findings')
        fix = ('`correction`, then fix them with the writer, `verify`, and a new review')
        if review_only(st):
            # A review-only run may be one that must not change the code under review (#186).
            fix += '; or, when this run must not change the code, `stopped --reason TEXT` with the findings'
        return 'the review requires changes (' + str(blocking) + ' blocking finding(s)): ' + fix
    if st.get('review_status') == 'CHANGES_REQUIRED':
        # Changes asked for only in non-blocking notes: correction needs a blocker, so triage them.
        return ('the review requires changes in non-blocking notes: `notes-triage --file TRIAGE` '
                '(fix, defer or dispute each note)')
    if started_without_observations(st):
        return 'record the missing behavior observations (`behavior observe`), then `review-start` for a review that sees them'
    return '`approved`'


def stage_hint(r):
    """Where the review is and the command that comes next (#184), for every out-of-order refusal."""
    if not r:return ' (no review started; next: `review-start`)'
    return ' (review '+str(r.get('id'))+' is at stage '+str(r.get('stage'))+'; next: '+NEXT.get(r.get('stage'),'`next`')+')'


def cmd_report(a,sid):
    st=al_store.load(sid); r=st.get('review')
    import al_inbox
    al_inbox.from_inbox_file(a,st,al_inbox.review_stage(st,a.cmd))  # --from-inbox (#195)
    if r and r.get('route')=='light':
        import al_light_review
        return al_light_review.save(a,sid,st)
    stage='fresh' if a.cmd=='review-fresh' else 'compare'
    if not a.file: refuse('count-only review results cannot approve; provide structured --file')
    if r and st['phase']=='REVIEW' and a.file and r.get('fresh' if stage=='fresh' else 'comparison'):
        # Resubmitting the exact report that was saved is a no-op, not a refusal (#184).
        saved=r['fresh' if stage=='fresh' else 'comparison']
        try:same=Path(a.file).read_bytes()==A.read(saved)
        except OSError:same=False
        if same and r['candidate']['fingerprint']==S.candidate_fingerprint(st):
            print('AL · '+('fresh' if stage=='fresh' else 'comparison')+' report already saved (identical resubmission)'+stage_hint(r))
            return
    if not r or st['phase']!='REVIEW' or r['stage']!=('fresh' if stage=='fresh' else 'comparison'): refuse('report is not allowed at this review stage'+stage_hint(r))
    if r['candidate']['fingerprint']!=S.candidate_fingerprint(st): refuse('candidate changed during review')
    raw=Path(a.file).read_bytes()
    if Behavior.enabled(st):
        import al_proof_json as J
        data=J.loads(raw)
    else:data=json.loads(raw)
    blocking,notes=validate_report(st,data,stage)
    binding=B.validate(st,data,stage,r['packets'][stage])
    if binding['model'] in st.get('unavailable_models',[]):refuse('issued attempt unavailable; replace the unsaved stage explicitly')
    if stage=='compare': al_assessments.validate(data,r['candidate'])
    ref=A.snapshot_bytes(sid,raw,'architect-'+stage+('-v2' if Behavior.enabled(st) else ''),a.file)
    if Behavior.enabled(st):Behavior.retain_lineage(st,sid,ref,stage)
    r['fresh' if stage=='fresh' else 'comparison']=ref; r['stage']='fresh-saved' if stage=='fresh' else 'comparison-saved'
    from al_incident_sources import review_accepted
    review_accepted(st, ref, stage)
    if stage=='compare':
        st['review_status']=data['status']; st['findings']=dict(NO_FINDINGS,blocking=blocking,nonblocking=notes)
        entry={'review':st['review_iteration'],'status':data['status'],'blocking':blocking,'nonblocking':notes,'fresh':r['fresh'],'comparison':ref,'resolution_validation':al_review_history.receipt(st,sid,r['fresh'],ref),'at':time.time()}
        ui=al_assessments.unverified_ui(data)
        if ui:
            # Reported with the review, never passed and never silent (#64).
            entry['ui_unverified']=ui
            print('AL · UI check unverified (host limitation): '+ui['host_limitation'])
        st['review_history'].append(entry)
    al_store.save(sid,st)
    # A saved report is confirmed with the next step: a silent success read as a failure (#188).
    if stage=='fresh':print('AL · fresh review '+str(r['id'])+' saved; next: '+NEXT['fresh-saved'])
    else:print('AL · comparison review '+str(r['id'])+' saved ('+str(data.get('status'))+', '+str(blocking)+' blocking, '+str(notes)+' note(s)); next: '+review_next(st))

def cmd_compare(a,sid):
    st=al_store.load(sid); r=st.get('review')
    if not r or r['stage']!='fresh-saved': refuse('save independent fresh review first'+stage_hint(r))
    if r['candidate']['fingerprint']!=S.candidate_fingerprint(st): refuse('candidate changed')
    A.read(r['fresh'])
    Behavior.validate_review_lineage(st,r,A.read_json(r['packets']['fresh']))
    fresh_history_compatible(st,A.read_json(r['fresh'])['findings'],saved=True)
    if r.get('mode')=='delta':
        import al_review_delta as Delta
        Delta.compare_inputs(st,a)
    inputs=al_comparison.capture(st,sid,a)
    supplemental=[A.snapshot_artifact(sid,Path(f),'comparison-input') for f in (a.artifact or [])]
    r['comparison_inputs']=inputs; r['stage']='comparison'; st['comparison_artifacts']=supplemental
    al_store.save(sid,st)
    print('AL · comparison for review '+str(r['id'])+' started; next: '+NEXT['comparison'])

def cmd_correction(a,sid):
    st=al_store.load(sid); require_transition(st,'correction','CORRECTION'); r=st.get('review')
    saved='light-saved' if r and r.get('route')=='light' else 'comparison-saved'
    if not r or r['stage']!=saved or r['correction_consumed'] or st['findings']['blocking']<=0: refuse('one correction requires a completed blocking review')
    if st['correction_iteration']>=st['max_correction_iterations']: refuse('correction budget exhausted; record stopping state')
    r['correction_consumed']=True; st['correction_iteration']+=1
    route=(a.route or 'al-engineer').split(',')
    if any(x not in {'al-engineer','al-builder'} for x in route): refuse('invalid correction route')
    if saved=='light-saved' and len(route)!=1: refuse('the light route admits one writer')
    al_store.set_phase(st,'CORRECTION',route,a.mode); al_store.save(sid,st)
    if saved=='light-saved':
        print('AL · correction '+str(st['correction_iteration'])+' for light review '+r['id']+'; next: `writer start --id ID --role '
              +route[0]+' --files PATHS`, fix the blocking finding(s), `writer finish --id ID --outcome success --evidence auto`, then `verify`')

def cmd_notes(a,sid):
    st=al_store.load(sid)
    if st.get('notes_triage'): refuse('notes triage already used')
    if review_gaps(st): refuse('notes require completed zero-blocker review')
    data=json.loads(Path(a.file).read_bytes()); notes=A.read_json(st['review']['light' if st['review'].get('route')=='light' else 'comparison'])['findings']
    ids={f['id'] for f in notes if f['severity']=='NON_BLOCKING'}
    if not isinstance(data,list) or {x.get('id') for x in data}!=ids: refuse('triage must cover every note')
    for x in data:
        if x.get('action') not in {'fix','defer','dispute'} or not x.get('rationale'): refuse('triage requires action/rationale')
        if x['action']=='fix' and (not x.get('concrete_defect') or not x.get('criterion') or x['criterion'] not in A.read_json(st['task_package'])['criteria']): refuse('notes fix requires concrete in-scope defect')
    st['notes_triage']=A.snapshot_artifact(sid,Path(a.file),'notes-triage')
    if any(x['action']=='fix' for x in data): al_store.set_phase(st,'CORRECTION',['al-engineer']); st['review_status']=None
    al_store.save(sid,st)

def cmd_oscillation(a,sid):
    st=al_store.load(sid); st['oscillations'].append({'detail':a.detail,'at':time.time()}); al_store.save(sid,st)

def register(sub):
    p=sub.add_parser('review-start'); p.add_argument('--mode',choices=['auto','delta','full'],default='auto',help='auto: delta after a correction when eligible, else full'); p.set_defaults(fn=cmd_review_start)
    p=sub.add_parser('review-packet'); p.add_argument('--stage',choices=['fresh','compare','light'],required=True); p.add_argument('--output'); p.add_argument('--replace-unavailable-attempt',action='store_true'); p.add_argument('--recovery-file',dest='operation_recovery_file'); p.set_defaults(fn=cmd_packet)
    p=sub.add_parser('review-compare-start'); p.add_argument('--plan'); p.add_argument('--pseudocode'); p.add_argument('--approval-source'); p.add_argument('--artifact',action='append'); p.set_defaults(fn=cmd_compare)
    for name in ('review-fresh','review-result'):
        p=sub.add_parser(name); p.add_argument('--file'); p.add_argument('result',nargs='?',choices=['APPROVED','CHANGES_REQUIRED'])
        p.add_argument('--from-inbox',action='store_true',help="consume the Architect's result stored with `inbox put` for the issued attempt (#195)")
        for key in ('blocking','nonblocking','core','tests','both'): p.add_argument('--'+key,type=int,default=0)
        p.set_defaults(fn=cmd_report)
    p=sub.add_parser('correction'); p.add_argument('--route'); p.add_argument('--mode',choices=['parallel','sequential']); p.add_argument('--labels'); p.add_argument('--reason'); p.set_defaults(fn=cmd_correction)
    p=sub.add_parser('notes-triage'); p.add_argument('--file',required=True); p.set_defaults(fn=cmd_notes)
    p=sub.add_parser('oscillation'); p.add_argument('--detail',required=True); p.set_defaults(fn=cmd_oscillation)

cmd_review_result=cmd_report
