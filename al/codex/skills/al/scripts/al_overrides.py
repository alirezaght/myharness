"""Recorded developer overrides of named process gates, and the last-resort run exit (#298).

A process gate refuses because something it expects is not proven yet: a planned check is
missing, stale or failing; coverage or base-gate obligations are open; a behaviour scenario is
not observed; a review started before its observations; a check scope touches no task. When the
developer has looked and judges the refusal wrong, they can override that exact refusal with a
reason (`override grant`). The override binds the gate, the refusal's exact subject (its gap
text) and the facts behind it (the check's latest run, the gate manifest and runs, the behaviour
observations), so the same text over new facts is a new refusal. Every override stays in the run: `show`,
`override list`, the status line and the approval receipt carry it, and Harness receives it with
the result.

Safety refusals are not gates and cannot be overridden: ownership, evidence integrity, schema,
security, authority, epochs and in-flight operations. For a run stuck anywhere else,
`override close` is the last resort: it ends the run as CLOSED_BY_OVERRIDE, never APPROVED,
recording the reason and every check that was still unmet.
"""
import shlex
import time

import al_store
from al_schema import refuse

GATES = {
    'verification': 'a planned check is missing, stale or failing on the current tree',
    'coverage': 'repository coverage or base-gate obligations are not met',
    'behavior': 'a behaviour scenario is not observed',
    'review-order': 'the review started before every behaviour observation was recorded',
    'check-scope': 'a check scope intersects no execution task',
}
# Structural prerequisites other code reads; overriding them would leave the run inconsistent.
HARD = frozenset({'repository gate manifest missing'})
# A check's outcome a developer may judge for themselves. Never listed, so never overridable:
# evidence integrity (LOG_ALTERED, LOG_MISSING, OUTPUT_MISSING, RECIPE_UNVERIFIED, REUSE_INVALID,
# UNVERIFIABLE), in-flight or unowned runs (RUNNING, INTERRUPTED, UNCONFIRMED, PROVISIONAL) and an
# empty evidence plan: an allowlist, so a new verdict is never overridable by default.
PROCESS_VERDICTS = frozenset({'NOT_RUN', 'FAIL', 'STALE', 'PLAN_CHANGED', 'PREREQ_INVALID', 'EMPTY',
                              'INFRA', 'TORN', 'STILL_RED', 'MISSING_REPRO'})
# Coverage and behaviour gaps that guard the repository boundary or the integrity of what was
# observed, not the completeness of the work.
HARD_MARKERS = ('unsafe-boundary', 'symlink-boundary', 'required-rule-boundary', 'gitlink-boundary',
                'opaque-boundary', 'base-symlink', 'missing/current repository source', 'torn-capture',
                'torn-scan',
                # The Architect's proof admission as a whole; a single scenario stays overridable.
                'task-owned behavior obligations are not admitted',
                'invalid behavior observation registry', 'unknown behavior observation artifact kind',
                'corrupt behavior observation history')
CLOSED = 'CLOSED_BY_OVERRIDE'
MIN_REASON = 12


def subject(gap):
    """The exact text an override binds: a gap string, or `area: verdict` for a check."""
    if isinstance(gap, (tuple, list)):
        return ': '.join(str(part) for part in gap)
    return str(gap)


def overridable(gate, gap):
    """Whether a developer may override this gap at all (safety refusals never)."""
    text = subject(gap)
    if text in HARD or any(marker in text for marker in HARD_MARKERS):
        return False
    if gate == 'verification':
        return (isinstance(gap, (tuple, list)) and len(gap) == 2 and gap[0] != 'evidence plan'
                and gap[1] in PROCESS_VERDICTS)
    return gate in GATES


def situation(st, gate, gap):
    """What an override is bound to besides the gap text, so the same text over new facts is a
    new refusal: the check's latest run and its scope's current content, the gate manifest and
    the runs of the gates the gap names, the behaviour proof admission."""
    import hashlib
    import json

    def digest(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()
    text = subject(gap)
    if gate == 'verification':
        import al_ledger as L
        area = gap[0] if isinstance(gap, (tuple, list)) else text.rsplit(': ', 1)[0]
        spec = L.ledger(st)['plan'].get(area)
        entry = L.latest(st, area, spec) if spec else None
        if not entry:
            return None
        try:
            now = L.scope_fingerprint(entry['scope'], entry.get('env'), entry.get('sources', []),
                                      entry.get('cwd', '.'))
        except (SystemExit, Exception) as exc:  # unobservable: binds nothing that could match
            now = 'unobservable: ' + type(exc).__name__
        return digest([entry['id'], now])
    if gate == 'coverage':
        import re
        manifests = st.get('gate_manifests') or [{}]
        named = [r.get('evidence') for r in st.get('gate_runs', [])
                 if r.get('gate') and re.search(r'(^|\W)' + re.escape(str(r['gate'])) + r'($|\W)', text)]
        return digest([manifests[-1].get('sha256'), named])
    if gate == 'behavior':
        return digest(st.get('proof_admission'))
    return None


def in_force(st, record):
    """Whether a recorded, unrevoked override still matches the facts it was granted over."""
    if record.get('revoked') or record.get('superseded'):
        return False
    return record['gate'] == 'check-scope' or record.get('binding') == situation(st, record['gate'], record['subject'])


def active(st, gate, text):
    return next((o for o in st.get('overrides', []) if o['gate'] == gate and o['subject'] == text
                 and not o.get('revoked') and not o.get('superseded')), None)


def covers(st, gate, gap):
    record = active(st, gate, subject(gap))
    return bool(record) and overridable(gate, gap) and record.get('binding') == situation(st, gate, gap)


def waive(st, gate, gaps):
    """The gaps of `gate` that no current developer override covers."""
    if not st.get('overrides'):
        return gaps
    return [g for g in gaps if not covers(st, gate, g)]


def hint(gate, text):
    return ('\nIf the developer has checked this and judges the refusal wrong, they can override it'
            ' with a recorded reason: `override grant --gate ' + gate + ' --subject '
            + shlex.quote(text) + " --reason '<why>'`")


GAPS_HINT = ('\nIf the developer has checked a verification, coverage, behaviour or review-order gap'
             ' and judges it wrong, `override list` shows the overridable gaps with the exact'
             ' grant command; `override close` ends a run that cannot proceed.')


def check_scope_subject(scope):
    return ','.join(sorted(scope))


def offered(st):
    """{gate: [subject]} for every refusal a developer could override now (raw, before waivers)."""
    return {gate: sorted({subject(g) for g in gaps}) for gate, gaps in _raw(st).items()}


def _raw(st):
    """{gate: [gap]} of the overridable gaps now, before waivers."""
    import al_ledger as L
    from al_behavior_observations import raw_behavior_gaps
    from al_gates import raw_base_gaps
    from al_review import raw_started_without_observations
    from al_service_coverage import raw_admission_gaps

    def safely(fn):
        try:
            return list(fn())
        except (SystemExit, Exception):  # an unobservable producer offers nothing
            return []
    coverage = safely(lambda: raw_admission_gaps(st, current=True)) + safely(lambda: raw_base_gaps(st))
    found = {
        'verification': safely(lambda: L.raw_gaps(st, 'broad')),
        'coverage': coverage,
        'behavior': safely(lambda: raw_behavior_gaps(st)),
        'review-order': safely(lambda: raw_started_without_observations(st)),
    }
    return {gate: [g for g in values if overridable(gate, g)] for gate, values in found.items()}


def _checked_reason(reason):
    text = (reason or '').strip()
    if len(text) < MIN_REASON or text.lower() in {'override', 'n/a', 'none', 'because'}:
        refuse('an override needs the developer\'s substantive reason (--reason, at least '
               + str(MIN_REASON) + ' characters)')
    return text


def grant(st, gate, text, reason):
    if gate not in GATES:
        refuse('unknown override gate ' + repr(gate) + '; overridable gates: ' + ', '.join(sorted(GATES))
               + '. Safety refusals cannot be overridden; `override close` ends a stuck run')
    if st.get('status') != 'RUNNING':
        refuse('overrides apply to a running run; `override close` ends a stopped one')
    reason = _checked_reason(reason)
    text = (text or '').strip()
    if not text:
        refuse('override subject must be the exact refused gap; `override list` shows them')
    binding = None
    if gate == 'check-scope':
        from al_execution_tasks import tasks_touching
        scope = [p for p in text.split(',') if p]
        if 'integration' not in st or tasks_touching(st, scope):
            refuse('check-scope override subject must be a check scope that intersects no execution task')
    else:
        gap = next((g for g in _raw(st)[gate] if subject(g) == text), None)
        if gap is None:
            refuse('no current overridable ' + gate + ' refusal has that exact subject (safety refusals,'
                   ' such as altered or missing evidence, cannot be overridden); `override list`'
                   ' shows the overridable gaps')
        binding = situation(st, gate, gap)
    previous = active(st, gate, text)
    if previous and in_force(st, previous):
        refuse('an override for this exact refusal is already recorded and still applies')
    if previous:  # granted over earlier facts: the new grant replaces it, both stay in history
        previous['superseded'] = time.time()
    records = st.setdefault('overrides', [])
    record = {'id': 'OVR-' + str(len(records) + 1), 'gate': gate, 'subject': text, 'binding': binding,
              'reason': reason, 'phase': st.get('phase'), 'granted_at': time.time(),
              'requested_by': 'developer'}
    records.append(record)
    return record


def revoke(st, override_id):
    record = next((o for o in st.get('overrides', []) if o['id'] == override_id), None)
    if not record:
        refuse('unknown override ' + override_id)
    if record.get('revoked'):
        refuse('override ' + override_id + ' is already revoked')
    if st.get('status') != 'RUNNING':
        refuse('overrides of a finished run are history and cannot change')
    record['revoked'] = time.time()
    return record


def current(st):
    """The overrides still in force: what the status line counts and the approval receipt carries."""
    return [o for o in st.get('overrides', []) if in_force(st, o)]


def close(st, sid, reason):
    """End a run the developer cannot or will not take further, as CLOSED_BY_OVERRIDE."""
    if st.get('status') in {'APPROVED', CLOSED} or st.get('phase') == 'DONE':
        refuse('the run is already finished')
    reason = _checked_reason(reason)
    from al_writers import operation_gaps
    # In-flight writers and checks are recorded, not refused: they are what can strand a run.
    unmet = ['in flight at close: ' + gap for gap in operation_gaps(st)]
    try:
        from al_review import approval_gaps
        unmet += [subject(g) for g in approval_gaps(st)]
    except SystemExit as exc:
        unmet.append('approval readiness could not be assessed: ' + str(exc.code))
    except Exception as exc:  # record, never block the developer's exit
        unmet.append('approval readiness could not be assessed: ' + type(exc).__name__)
    st['override_close'] = {'reason': reason, 'closed_at': time.time(), 'phase': st.get('phase'),
                            'previous_status': st.get('status'), 'unmet': unmet,
                            'overrides': [o['id'] for o in current(st)]}
    st['status'] = CLOSED
    st['stop_reason'] = 'developer override: ' + reason
    import al_recovery
    al_recovery.close_occurrence(st)
    return st['override_close']


def render(st):
    lines = []
    for o in st.get('overrides', []):
        state = ('revoked' if o.get('revoked') else 'superseded' if o.get('superseded')
                 else 'active' if in_force(st, o) else 'stale: the facts changed since it was granted')
        lines.append(f"{o['id']} [{state}] {o['gate']}: {o['subject']}\n    reason: {o['reason']}")
    closed = st.get('override_close')
    if closed:
        lines.append('run closed by developer override: ' + closed['reason'])
        lines += ['    unmet: ' + gap for gap in closed['unmet']]
    return lines


def cmd_override(a, sid):
    st = al_store.load(sid)
    if a.action == 'list':
        for line in render(st) or ['no developer overrides recorded']:
            print(line)
        if st.get('status') == 'RUNNING':
            shown = set()
            for gate, gaps in _raw(st).items():
                for gap in gaps:
                    text = subject(gap)
                    if (gate, text) not in shown and not covers(st, gate, gap):
                        shown.add((gate, text))
                        print(f'overridable {gate}: {text}' + hint(gate, text).replace('\nIf', '\n    if', 1))
        return
    if a.action == 'grant':
        record = grant(st, a.gate, a.subject, a.reason)
        al_store.save(sid, st)
        print(f"{record['id']} recorded: {record['gate']} override of {record['subject']!r}"
              ' (shown at review and in the approval receipt)')
    elif a.action == 'revoke':
        record = revoke(st, a.id)
        al_store.save(sid, st)
        print(record['id'] + ' revoked')
    elif a.action == 'close':
        closed = close(st, sid, a.reason)
        al_store.save(sid, st)
        import al_snapshot
        al_snapshot.release(st['run_id'])
        print('AL │ ' + CLOSED + ' │ ' + closed['reason'] + ' │ ' + str(len(closed['unmet'])) + ' unmet check(s) recorded')


def register(sub):
    children = sub.add_parser(
        'override', help="the developer's recorded override of a process gate, or the run's last-resort exit"
    ).add_subparsers(dest='action', required=True)
    p = children.add_parser('list', help='recorded overrides and the refusals a developer could override now')
    p.set_defaults(fn=cmd_override)
    p = children.add_parser('grant', help="record the developer's override of one exact refusal")
    p.add_argument('--gate', required=True, choices=sorted(GATES))
    p.add_argument('--subject', required=True, help='the exact refused gap, as `override list` shows it')
    p.add_argument('--reason', required=True, help="the developer's reason, in their words")
    p.set_defaults(fn=cmd_override)
    p = children.add_parser('revoke', help='withdraw an override while the run is running')
    p.add_argument('--id', required=True)
    p.set_defaults(fn=cmd_override)
    p = children.add_parser('close', help='end a stuck run as CLOSED_BY_OVERRIDE (never APPROVED)')
    p.add_argument('--reason', required=True, help="the developer's reason, in their words")
    p.set_defaults(fn=cmd_override)
