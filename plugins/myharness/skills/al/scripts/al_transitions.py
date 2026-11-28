"""Command-specific workflow edges, checked before any state write."""
from al_schema import refuse
import al_scope as S

WRITING = {'IMPLEMENTATION', 'FINALIZATION', 'REWORK', 'CORRECTION'}
BARRIERS = {'VERIFICATION', 'REVIEW', 'FINAL_VERIFICATION', 'DONE'}

COMPLETION_EDGES = {
    'PLANNING': {'PSEUDOCODE','IMPLEMENTATION'}, 'PSEUDOCODE': {'IMPLEMENTATION'},
    'IMPLEMENTATION': {'FINALIZATION','VERIFICATION'}, 'FINALIZATION': {'VERIFICATION'},
    'CORRECTION': {'FINALIZATION','VERIFICATION'}, 'REWORK': {'FINALIZATION','VERIFICATION'},
    'VERIFICATION': {'REVIEW'}, 'REVIEW': {'FINAL_VERIFICATION','CORRECTION'},
    'FINAL_VERIFICATION': {'DONE'},
}

def structural_gaps(st):
    out=[]
    if st.get('spec_status')!='SPEC_READY': out.append('SPEC_READY planning verdict missing')
    if st.get('classification') not in {'SMALL','STANDARD','COMPLEX'}: out.append('classification missing')
    if type(st.get('designer_required')) is not bool or (st.get('classification')=='COMPLEX' and not st.get('designer_required')):out.append('classification design obligation missing')
    required=['PLANNING','IMPLEMENTATION']
    if st.get('designer_required'): required.append('PSEUDOCODE')
    if st.get('classification')=='COMPLEX': required.append('FINALIZATION')
    occurrences=st.get('phase_occurrences',[])
    cycle=max((i for i,o in enumerate(occurrences) if o['phase']=='PLANNING'),default=0)
    latest={o['phase']:o for o in occurrences[cycle:]}
    for phase in required:
        if phase not in st.get('completed_phases',[]) or latest.get(phase,{}).get('completed') is not True:
            out.append('required actual phase completion missing: '+phase)
    writes=[o for o in occurrences[cycle:] if o['phase'] in WRITING]
    if writes and writes[-1].get('completed') is not True: out.append('latest writing occurrence is incomplete')
    conflicts=[i for i,o in enumerate(occurrences) if i>=cycle and o['phase']=='PLAN_CONFLICT']
    if conflicts:
        from al_conflicts import require_resolution
        require_resolution(st)
    return out


@S.decision
def workflow_gaps(st):
    from al_gates import base_gaps
    from al_execution_tasks import completion_gaps
    from al_task_attribution import classify_changes
    ambiguous = classify_changes(st)['ambiguous'] if 'task_attribution' in st else []
    return structural_gaps(st)+base_gaps(st)+completion_gaps(st)+['unreconciled task attribution overlap: '+p for p in ambiguous]


def verification_only_route(st, src):
    """The phase sequence for a run whose implementation already exists in the worktree."""
    if src not in {'PLANNING', 'PSEUDOCODE'}:
        return ''
    route = ['PLANNING'] + (['PSEUDOCODE'] if st.get('designer_required') else []) + ['IMPLEMENTATION']
    route += (['FINALIZATION'] if st.get('classification') == 'COMPLEX' else []) + ['VERIFICATION']
    steps = ' → '.join(route[route.index(src):])
    return ('. A verification-only run (implementation already in the worktree) walks ' + steps
            + ': record each edge with `phase <NEXT>`; no writer is needed for changes that already exist; then `review-start`')


def observed_rereview(st):
    """A completed review that started without behavior observations can never approve (#190);
    once every observation is recorded, a new review may start from it so one that sees them can."""
    review = st.get('review') or {}
    if not review.get('behavior_gaps_at_start') or review.get('stage') != 'comparison-saved':
        return False
    from al_behavior_observations import behavior_gaps
    return not behavior_gaps(st)


def _transition_preflight(st, command, destination, implementation_edge):
    """Reject impossible edges before collecting repository-wide verification debt."""
    src = st['phase']
    if st['status'] != 'RUNNING':
        refuse('run is ' + st['status'] + '; use explicit recovery')
    if command == 'phase':
        if destination in {'REVIEW','CORRECTION','REWORK','DONE'}:
            refuse('use the specialized command for ' + destination)
        edges = {'PLANNING': {'PSEUDOCODE'} if st.get('designer_required') else {'IMPLEMENTATION'},
                 'PSEUDOCODE': {'PLAN_CONFLICT','IMPLEMENTATION'},
                 'PLAN_CONFLICT': {'PSEUDOCODE'},
                 'IMPLEMENTATION': {'FINALIZATION','VERIFICATION'},
                 'FINALIZATION': {'VERIFICATION'},
                 'REWORK': {'FINALIZATION','VERIFICATION'},
                 'CORRECTION': {'FINALIZATION','VERIFICATION'},
                 'REVIEW': {'FINAL_VERIFICATION'}}
        if destination not in edges.get(src, set()):
            allowed = ', '.join(sorted(edges.get(src, set()))) or 'none (use the specialized command)'
            refuse(f'illegal phase edge {src} → {destination}; allowed from {src}: {allowed}' + verification_only_route(st, src))
        if src == 'PLANNING':
            if st.get('spec_status') != 'SPEC_READY' or not st.get('classification'):
                refuse('planning requires SPEC_READY and classification')
        if destination == 'VERIFICATION' and st.get('classification') == 'COMPLEX' and src == 'IMPLEMENTATION':
            refuse('COMPLEX requires finalization')
    else:
        allowed = {'review-start': {'VERIFICATION'}, 'correction': {'REVIEW'},
                   'rework': {'FINALIZATION','VERIFICATION'}, 'approved': {'FINAL_VERIFICATION'}}
        if command == 'review-start' and src in {'REVIEW','FINAL_VERIFICATION'} and observed_rereview(st):
            pass
        elif src not in allowed.get(command, set()):
            if command == 'rework':
                refuse(f'rework is not allowed from {src}; it is a pre-review return after FINALIZATION or VERIFICATION. '
                       'Continue already-authorized scoped implementation through the writer workflow '
                       '(degraded tracking when proof is pending); do not manufacture a phase advance.')
            refuse(f'{command} is not allowed from {src}')
    if implementation_edge and (st.get('spec_status') != 'SPEC_READY'
            or st.get('classification') not in {'SMALL', 'STANDARD', 'COMPLEX'}):
        refuse('implementation requires running SPEC_READY and classification')
    if destination in BARRIERS or src in BARRIERS or (command=='phase' and src!=destination):
        from al_writers import operation_gaps
        missing = operation_gaps(st)
        if missing: refuse('; '.join(missing))
    return src


def require_transition(st, command, destination, *, record_continuation=True):
    from al_rework_recovery_contract import guard
    from al_new_origin import require_admitted, require_implementation_ready
    # Every phase step refreshes gates whose sourced rule files changed (issue #32), whatever the edge.
    from al_gate_refresh import settle
    settle(st)
    implementation_edge = destination in WRITING or command == 'phase' and destination in {'VERIFICATION', 'PSEUDOCODE', 'PLAN_CONFLICT'}
    # Recovery may legitimately restore defined implementation; preserve it before preflight.
    guard(st,implementation=implementation_edge)
    src = _transition_preflight(st, command, destination, implementation_edge)
    if implementation_edge:
        require_implementation_ready(st)
    elif destination in BARRIERS or command in {'review-start', 'approved'}:
        require_admitted(st)
    guarded=False
    if command == 'phase':
        from al_gate_recovery import ready,RETAINED
        if src in RETAINED:
            if not implementation_edge: ready(st);guarded=True
        if src == 'PLAN_CONFLICT':
            from al_conflicts import require_resolution
            require_resolution(st)
        if destination == 'FINAL_VERIFICATION':
            from al_review import review_gaps
            missing = review_gaps(st)
            if missing: refuse('; '.join(missing))
    if st.get('gate_recovery') and not guarded and not implementation_edge:
        from al_gate_recovery import ready
        ready(st);guarded=True
    if command in {'review-start','approved'} or destination=='FINAL_VERIFICATION':
        gaps=workflow_gaps(st)
        if gaps: refuse('; '.join(gaps))

    if implementation_edge and st.get('gate_recovery') and record_continuation:
        from al_gate_recovery import continue_phase
        continue_phase(st, destination, command)

    if guarded and st.get('gate_recovery'):
        from al_gate_recovery import complete
        complete(st)


def require_delivery_correction(st):
    if st['status'] != 'APPROVED' or st['phase'] != 'DONE':
        refuse('delivery correction requires terminal approved run')
    if 'integration' not in st:
        refuse('delivery correction requires Harness authority')
    from al_writers import operation_gaps
    gaps = operation_gaps(st)
    if gaps:
        refuse('delivery correction has unresolved operations: ' + str(gaps))
