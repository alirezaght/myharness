"""State-bound complete writer prompts; generation is not dispatch or evidence."""
import json
import shlex
import sys
from pathlib import Path

import al_store
from al_artifacts import digest, snapshot_bytes
from al_schema import refuse

BEGIN = '<!-- AL MANAGED WRITER EVIDENCE BEGIN -->'
END = '<!-- AL MANAGED WRITER EVIDENCE END -->'


def admitted_plan(st):
    """Point writers at the current admitted artifact, never the mutable report input."""
    admission = st.get('proof_admission') or {}
    if admission.get('status') != 'admitted':
        return ''
    report = admission['report']
    return ('\n\nRead the admitted Architect planning report before implementing the assignment: '
            + report['stored_path'] + '\nSHA-256: ' + report['sha256']
            + '\nFollow its implementation_plan when present, including the assigned steps and checks.')


def checkpoint_rules(st, identifier, manifest):
    """Authorize only the issued writer's explicit edits to existing instruction files."""
    from al_gate_currency import check
    from al_gates import stale_sources
    from al_schema import refuse
    from al_step import _find, _plan
    dispatch = _find(st, identifier) if st.get("step") else None
    if (st.get("classification") != "STANDARD" or st["status"] != "RUNNING" or not dispatch
            or dispatch["stage"] != "writer" or dispatch["status"] != "issued"):
        refuse("writer checkpoint requires the issued STANDARD writer")
    writer = st["writers"][dispatch["writer"]]
    if writer["state"] != "ACTIVE":
        refuse("writer checkpoint requires active ownership")
    planned = next((w["files"] for w in _plan(st)["writers"] if w["id"] == writer["id"]), [])
    owned = set(planned).intersection(writer["files"])
    root = Path(st["identity"]["root"])
    stale = set(stale_sources(manifest))
    currency = check(st)
    if any(reason.startswith("coverage capture unavailable") for reason in currency["reasons"]):
        refuse("writer checkpoint rule inventory unavailable")
    changed = set(currency["paths"])
    blocked = sorted(p for p in stale | changed if p not in owned or p not in stale
                     or Path(p).name not in {"AGENTS.md", "CLAUDE.md"}
                     or (root/p).resolve() != root/p or not (root/p).is_file())
    if blocked:
        refuse("writer checkpoint cannot admit changed rule sources: " + ", ".join(blocked))
    return writer


def restart_checkpoint(st, sid, files):
    """Render one applicable, previously exercised setup and smoke test from pinned receipts."""
    from al_gates import gate_result, manifest
    from al_parallel import overlaps
    from al_step import _launcher
    from al_ledger import find
    from al_check_setup import current_gaps, plan

    lines = ["Writer checkpoint · accepted package " + st["task_package"]["sha256"]
             + " · base " + st["identity"]["merge_base"]]
    import al_comms
    latest = al_comms.latest_progress(st)
    if latest:
        lines.append("Last recorded milestone: " + al_comms.render_progress(latest))
    for question in st.get("agent_questions", []):
        if question.get("state") == "answered":
            lines.append("Owner decision " + question["id"] + ": " + question["question"]
                         + " -> " + question["answer"])
    current = manifest(st)
    if not current:
        return "\n".join(lines + ["No gate manifest is available for a setup or smoke check."]), None
    gates = {gate["id"]: gate for gate in current["gates"]}
    ref = st["gate_manifests"][-1]["sha256"]
    root = Path(st["identity"]["root"])
    seen = set()
    smoke = None
    unavailable = []
    for run in reversed(st.get("gate_runs", [])):
        gate = gates.get(run["gate"])
        if (run["manifest"] != ref or not gate or run["stage"] != "base"
                or run["fingerprint"] != current["base_oid"]
                or run["gate"] in seen or ("." not in gate["scope"] and not overlaps(files, gate["scope"]))):
            continue
        seen.add(run["gate"])
        entry = find(st, run["evidence"])
        if gate.get("execution_kind") == "remote":
            continue
        if not entry or entry["status"] != "PASS":
            status = entry["status"] if entry else "missing evidence"
            unavailable.append(f"{gate['id']}: {status}")
            continue
        verdict = gate_result(st, current, gate, "base", current["base_oid"])
        if verdict != "valid":
            details = current_gaps(entry.get("setup") or [])
            unavailable.append(f"{gate['id']}: " + (", ".join(details) or verdict))
            continue
        if not entry.get("setup"):
            if smoke is None:
                smoke = (gate["id"], entry["id"])
            continue
        for row in entry["setup"]:
            try:
                if gate.get("package_script"):
                    from al_package_checks import prepare_setup
                    recipe = prepare_setup(root, gate["package_script"])
                else:
                    recipe = plan(root, gate["cwd"], package_root=row["cwd"])
            except (OSError, ValueError):
                unavailable.append(f"{gate['id']}: setup inputs unavailable")
                continue
            if not recipe or any(recipe[key] != row.get(key) for key in ("inputs", "argv", "cwd")):
                unavailable.append(f"{gate['id']}: setup inputs changed")
                continue
            check = _launcher(st, sid) + ["gates", "run", "--stage", "base", "--id", gate["id"], "--no-cache"]
            lines += ["Last verified on base: " + entry["id"] + " · " + gate["id"],
                      "Recorded locked setup in " + row["cwd"] + ": " + shlex.join(row["argv"]),
                      "To recheck setup and smoke in a managed checkout: " + shlex.join(check),
                      "Candidate approval requires current candidate evidence."]
            return "\n".join(lines), gate["id"]
    lines.extend(dict.fromkeys(unavailable))
    if smoke:
        gate_id, evidence = smoke
        lines.append("Last verified base smoke: " + gate_id + " · " + evidence
                     + ". This check has no recorded dependency setup.")
        return "\n".join(lines), gate_id
    return "\n".join(lines + ["No matching verified setup for these paths and current lock inputs."]), None


RECORD_UPDATE_GUIDANCE = (
    'Implement the assigned behavior and regression tests in the listed paths. For an update by ID, '
    'exercise a non-first record and read back both the selected and unselected records. '
    'When one operation updates several IDs, vary each target independently from its usual fixture ID '
    'and verify the persisted effect on each target and an untouched peer.'
)


def evidence_block(st, sid, writer_id, areas):
    writer = st['writers'][writer_id]
    from al_step import _launcher, _platform

    platform = _platform()
    prefix = _launcher(st, sid)
    lines = [BEGIN, 'EVIDENCE — authoritative writer bindings',
             'Writer: ' + writer_id + ' · role: ' + writer['role'] + ' · phase: ' + writer['phase'],
             'Ownership: ' + json.dumps(writer['files']),
             RECORD_UPDATE_GUIDANCE,
             'Repository: ' + st['identity']['root'], 'Platform: ' + platform, 'AL session: ' + sid, 'AL run: ' + st['run_id'],
             'Run every reported check through the ledger; never run bare checks and claim evidence.',
             'Native launcher commands (run from the repository root):']
    for area in areas:
        spec = st['evidence']['plan'][area]
        if spec.get('recipe_context'):
            lines += ['Supervisor-only prepared check: ' + area + '; request the Supervisor to run this broad default.']
            continue
        if spec.get('recipe'):
            lines += ['Named managed recipe: ' + spec['recipe']['name'] + ' (independent partition evidence; CI obligations unchanged)']
        lines += ['Area ' + area + ': tier=' + spec['tier'] + '; preflight=' +
                  str(spec.get('preflight') or 'none') + '; needs=' + json.dumps(spec.get('needs') or []),
                  shlex.join(prefix + ['evidence', 'run', '--writer', writer_id, '--area', area])]
    if platform == 'codex':
        lines += [
            'Codex permission recovery: the protected launcher writes user-level registry/run locks as well as checkout files.',
            'If the host denies access before a check starts, retain this exact command, session, writer and runtime pin. '
            'Where available, request exec_command sandbox_permissions=require_escalated through normal host approval review.',
            'Honor a rejected request; do not change the runtime or bypass the guard. '
            'Keep any INFRA result and establish owned-process settlement before retrying. '
            'This is host permission recovery, not a new specification approval.',
        ]
    if 'integration' in st:
        lines += ['Harness tool route: use al_command; the controller binds the worker to its own writer.']
        lines += ['al_command ' + json.dumps(['evidence', 'run', '--area', area]) for area in areas if not st['evidence']['plan'][area].get('recipe_context')]
    lines += ['Report the ledger\'s actual E<n> · area → PASS | FAIL | EMPTY | INFRA and counts, or NOT RUN with a reason.',
              'Register any additional evidence area before regenerating this handoff. Generation runs no checks.',
              'This receipt records generation, not host delivery. Regenerate after relevant plan, writer, or phase changes.', END]
    return '\n'.join(lines)


def cmd_handoff(a, sid):
    st = al_store.load(sid)
    writer = st['writers'].get(a.id)
    if st['status'] != 'RUNNING': refuse('handoff requires a running run')
    if not writer or writer['state'] != 'ACTIVE' or writer['role'] not in {'al-engineer', 'al-builder'}:
        refuse('handoff requires an active Engineer or Builder writer')
    if writer['phase'] != st['phase']: refuse('handoff writer phase does not match current phase')
    try:
        body = Path(a.body_file).read_bytes().decode('utf-8')
    except (OSError, UnicodeError):
        refuse('handoff body must be a readable UTF-8 file')
    if not body.strip(): refuse('handoff body must be nonempty')
    if BEGIN in body or END in body: refuse('handoff body contains a managed evidence block')
    plan = st['evidence']['plan']
    areas = sorted(set(a.area if a.area is not None else plan))
    if not areas:
        # Name the registration that unblocks it, with this writer's own files as the scope (#184).
        scope=','.join(writer.get('files') or ['<paths>'])
        refuse('handoff requires registered evidence areas; register the check this writer must pass first: '
               '`evidence plan --area <name> --tier broad --scope '+scope+' -- <test command>`'
               ' (paths the writer will create are accepted), then generate the handoff again')
    if any(area not in plan for area in areas): refuse('handoff names an unknown evidence area')
    # Repository brief (#30): reached units, consumers, gates and gaps, so the writer does not
    # rediscover them by hand. It never refuses; missing facts are named.
    import al_brief
    brief = al_brief.render(al_brief.brief(st, writer.get('files') or None))
    import al_comms
    records = al_comms.render_records(al_comms.records_since(st, exclude_writer=a.id))
    import al_knowledge_context as K
    context = K.assemble(st, role=writer['role'], stage='implementation',
                         paths=writer['files'], objective=writer.get('task') or st.get('task', ''))
    knowledge = K.render(context)
    from al_task_risk import REPAIR_GUIDANCE
    body += admitted_plan(st) + '\n\n' + REPAIR_GUIDANCE
    prompt = body + '\n\n' + brief + ('\n\n' + records if records else '') + ('\n\n' + knowledge if knowledge else '') + '\n\n' + evidence_block(st, sid, a.id, areas) + '\n'
    if st.get('classification') == 'STANDARD':
        prompt += restart_checkpoint(st, sid, writer['files'])[0] + '\n'
    raw = prompt.encode('utf-8')
    plan_digest = digest(json.dumps({area: plan[area] for area in areas}, sort_keys=True,
                                  separators=(',', ':')).encode('utf-8'))
    artifact = snapshot_bytes(sid, raw, 'writer-handoff', a.body_file)
    receipt = {'artifact': artifact, 'areas': areas, 'plan_digest': plan_digest,
               'knowledge_context': context}
    from al_agent_exchange import produce
    import al_agent_contracts as C
    dependency_inputs = []
    for dep, record in C.dependency_records(st, writer.get('task')).items():
        reference = snapshot_bytes(sid, json.dumps(record, sort_keys=True, separators=(',', ':')).encode(),
                                   'dependency-receipt-v1', 'admitted dependency ' + dep)
        st.setdefault('recorded_artifacts', []).append(reference)
        dependency_inputs.append({'reference': C.ref(reference), 'purpose': 'dependency:' + dep, 'required': True})
    receipt['contract'] = produce(st, 'task-assignment', a.id, receipt, producer=writer.get('agent') or a.id,
                                  task=writer.get('task'), refs=[{'reference': C.ref(artifact), 'purpose': 'current assignment prompt', 'required': True}, *dependency_inputs], outputs=[{'name': 'implementation-result', 'kind': 'implementation-result'}])
    writer.setdefault('handoffs', []).append(receipt)
    import al_agents
    if getattr(a, 'agent_id', None):
        al_agents.record(st, writer['role'], a.agent_id, writer=a.id, purpose='handoff', fresh_reason=getattr(a, 'fresh_reason', None))
    al_store.save(sid, st)
    sys.stdout.write(prompt)
    # Warm by default (#30): a follow-up for this role goes to the recorded agent instance.
    al_agents.note(st, writer['role'])
