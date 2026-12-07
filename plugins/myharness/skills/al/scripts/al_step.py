"""`al step`: AL drives its own stages (#184).

One command runs every judgment-free action up to the next moment an agent or the owner is
genuinely needed, and stops with exactly one of:

* DISPATCH: which role (and host agent), the prompt file AL wrote, where the result goes and
  the exact `inbox put` command; several writers when the writer plan marks them parallel-safe;
* INPUT: a question only the owner can answer (`al step --answer TEXT`);
* DONE: approved, or stopped with the exact refusal and the fine-grained recovery command.

Every action is the fine-grained command itself, parsed by the same parser and dispatched under
the same lock and RUNNING rules (al_intent.dispatch), so every guard, refusal and recorded result
is that command's own. The step driver decides nothing that belongs to the owner or an agent:
spec status, classification, route and the writer plan come with `--start`; test commands and
behaviour observation drafts come with a writer's result; review verdicts are the Architect's.
It binds what is mechanical: a writer's named evidence area to that area's passing ledger runs,
the issued packets to their dispatches, and `approved` once every approval gap is closed.

A refusal stops the loop. It never retries blindly: a failing check goes back to its writer, an
operational refusal (an interrupted check, a dependency the checks need, an incomplete gate
discovery) to an AL-Builder dispatch, and anything else to DONE stopped with the refusal text and
its recovery command. A tooling question never becomes INPUT to the owner.

The fine-grained commands stay; `al step` resumes from whatever state they leave."""
import contextlib
import fcntl
import io
import json
import os
import re
import shlex
import sys
import time
from pathlib import Path

import al_artifacts as A
import al_inbox
import al_intent
import al_ledger as L
import al_store
from al_schema import refuse, valid_id

MARK = "AL-STEP "
MAX_ACTIONS = 80
PLAN_KIND = "al-writer-plan-v1"
RESULT_KIND = "al-writer-result-v1"
OPERATIONAL_KIND = "al-operational-result-v1"
WRITER_ROLES = ("al-engineer", "al-builder")
TIERS = ("focused", "broad")
KINDS = tuple(L.KINDS[:-1])
AREA = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}\Z")
DRAFT_FIELDS = {"obligation_id", "scenario_id", "evidence_area", "starting_state", "real_components",
                "simulated_dependencies", "exercised_transitions", "observed_outcomes", "operational_failures",
                "assertion_locations", "artifact_refs", "limitations"}
DRAFT_REQUIRED = DRAFT_FIELDS - {"artifact_refs", "limitations"}
WRITING = ("IMPLEMENTATION", "FINALIZATION", "REWORK", "CORRECTION")


# ---------------------------------------------------------------- the writer plan (session judgment)

def _ambiguous_writer_paths(files):
    # writer start transports the JSON entries as one comma-separated CLI argument.
    import al_parallel
    for path in files:
        if any(c in path for c in ",\n\r\x00"):
            return True
        canonical = Path(path).as_posix()
        if al_parallel.parse_paths(path) != [canonical] or al_parallel.parse_paths(canonical) != [canonical]:
            return True
    return False


def parse_plan(value, route, classification):
    """(plan, problems): the session's writer plan, validated against its route.

    {"writers": [{"id", "role", "files", "task", "group"?, "finalization"?}]}: writers sharing a
    `group` are parallel-safe and dispatched together (ownership is still checked by `writer
    start`); groups run in ascending order. `finalization` marks COMPLEX Builder finalization."""
    from al_writers import canonical_paths
    problems = []
    if not isinstance(value, dict) or not isinstance(value.get("writers"), list) or not value["writers"]:
        return None, ["the writer plan must be {\"writers\": [...]} with at least one writer"]
    extra = set(value) - {"schema_version", "kind", "writers"}
    if extra:
        problems.append("unknown writer plan field(s): " + ", ".join(sorted(extra)))
    writers, seen = [], set()
    for index, row in enumerate(value["writers"]):
        where = "writer " + str(index + 1)
        if not isinstance(row, dict):
            problems.append(where + " must be an object")
            continue
        unknown = set(row) - {"id", "role", "files", "task", "group", "finalization"}
        if unknown:
            problems.append(where + ": unknown field(s) " + ", ".join(sorted(unknown)))
        wid = row.get("id")
        if not valid_id(wid) or wid in seen:
            problems.append(where + ": id must be a unique letters/digits/-/_ identifier")
        seen.add(wid)
        if row.get("role") not in WRITER_ROLES:
            problems.append(where + ": role must be al-engineer or al-builder")
        files = row.get("files")
        if not isinstance(files, list) or not files or any(not isinstance(f, str) or not f.strip() for f in files):
            problems.append(where + ": files must be a nonempty list of repository paths it owns")
        elif _ambiguous_writer_paths(files):
            problems.append(where + ": paths must survive writer-start serialization as distinct literal entries")
        else:
            try:
                files = canonical_paths(files)
            except SystemExit as exc:
                problems.append(where + ": " + str(exc))
        if not isinstance(row.get("task"), str) or not row["task"].strip():
            problems.append(where + ": task must say what this writer implements")
        group = row.get("group", index + 1)
        if type(group) is not int or group < 1:
            problems.append(where + ": group must be a positive integer")
        final = row.get("finalization", False)
        if type(final) is not bool or (final and row.get("role") != "al-builder"):
            problems.append(where + ": finalization is a boolean for an al-builder writer")
        writers.append({"id": wid, "role": row.get("role"), "files": files, "task": row.get("task"),
                        "group": group, "finalization": bool(final)})
    if problems:
        return None, problems
    if route == "light":
        if len(writers) != 1 or writers[0]["finalization"]:
            problems.append("the light route admits exactly one writer and no finalization")
    elif classification == "COMPLEX":
        if not any(w["finalization"] for w in writers):
            problems.append("a COMPLEX run needs an al-builder writer with \"finalization\": true")
        if all(w["finalization"] for w in writers):
            problems.append("a COMPLEX run needs an implementation writer before finalization")
    elif any(w["finalization"] for w in writers):
        problems.append("finalization writers belong to the COMPLEX route")
    return ({"schema_version": 1, "kind": PLAN_KIND, "writers": writers} if not problems else None), problems


def plan_paths(plan):
    return sorted({p for w in plan["writers"] for p in w["files"]})


def implementers(plan):
    out = []
    for w in plan["writers"]:
        if w["role"] not in out:
            out.append(w["role"])
    return out


# ---------------------------------------------------------------- the writer result (agent judgment)

def _strings(value):
    return isinstance(value, list) and all(isinstance(v, str) and v.strip() for v in value)


def _evidence_areas(draft):
    value = draft["evidence_area"]
    return [value] if isinstance(value, str) else value


def validate_result(value, writer, *, needs_broad, scenarios):
    """Problems with a writer result (al-writer-result-v1); [] when it is complete.

    `scenarios` are the "<obligation>/<scenario>" ids the writer was given drafts for (full
    route); every draft must name one of them and an evidence area its tests plan or AL knows."""
    if not isinstance(value, dict):
        return ["the result must be one JSON object (al-writer-result-v1)"]
    problems = []
    allowed = {"schema_version", "kind", "dispatch", "writer", "files", "tests", "observations", "blockers", "summary"}
    extra = set(value) - allowed
    if extra:
        problems.append("unknown result field(s): " + ", ".join(sorted(extra)))
    if value.get("kind") != RESULT_KIND or value.get("schema_version") != 1:
        problems.append("kind must be " + RESULT_KIND + " with schema_version 1")
    if value.get("writer") != writer["id"]:
        problems.append("writer must be " + writer["id"])
    blockers = value.get("blockers", [])
    if not isinstance(blockers, list) or any(
            not isinstance(b, dict) or set(b) != {"kind", "text"} or b["kind"] not in {"question", "operational", "design"}
            or not isinstance(b["text"], str) or not b["text"].strip() for b in blockers):
        problems.append("blockers must be [{\"kind\": \"question\"|\"operational\"|\"design\", \"text\": ...}]")
        blockers = []
    files = value.get("files")
    if not isinstance(files, list) or any(not isinstance(f, str) for f in files):
        problems.append("files must list every file you changed")
        files = []
    owned = writer["files"]
    import al_parallel
    outside = [f for f in files if not al_parallel.overlaps([f], owned)]
    if outside:
        problems.append("changed file(s) outside your ownership " + json.dumps(owned) + ": " + ", ".join(outside))
    tests = value.get("tests", [])
    areas = set()
    if not isinstance(tests, list):
        problems.append("tests must be a list")
        tests = []
    for index, test in enumerate(tests):
        where = "tests[" + str(index) + "]"
        if not isinstance(test, dict) or not {"area", "tier", "scope", "argv"} <= set(test) or set(test) - {
                "area", "tier", "scope", "argv", "cwd", "kind"}:
            problems.append(where + " needs area, tier, scope and argv (and optionally kind and cwd)")
            continue
        if test.get("kind", "test") not in KINDS:
            problems.append(where + ".kind must be one of " + ", ".join(KINDS))
        if not isinstance(test["area"], str) or not AREA.match(test["area"]) or test["area"].startswith("gate-"):
            problems.append(where + ".area must be a short lowercase name (not gate-*)")
        if test["area"] in areas:
            problems.append(where + ".area repeats " + str(test["area"]))
        areas.add(test["area"])
        if test["tier"] not in TIERS:
            problems.append(where + ".tier must be focused or broad")
        if not _strings(test["scope"]):
            problems.append(where + ".scope must list the repository paths the check covers")
        if not _strings(test["argv"]):
            problems.append(where + ".argv must be the check command as a list of arguments")
        if "cwd" in test and (not isinstance(test["cwd"], str) or not test["cwd"].strip()):
            problems.append(where + ".cwd must be a repository-relative directory")
    if not blockers and needs_broad and not any(isinstance(t, dict) and t.get("tier") == "broad" for t in tests):
        problems.append("tests need at least one broad check covering the change (tier broad)")
    drafts = value.get("observations", [])
    if not isinstance(drafts, list):
        problems.append("observations must be a list of drafts")
        drafts = []
    seen = set()
    for index, draft in enumerate(drafts):
        where = "observations[" + str(index) + "]"
        if not isinstance(draft, dict):
            problems.append(where + " must be an object")
            continue
        missing = DRAFT_REQUIRED - set(draft)
        unknown = set(draft) - DRAFT_FIELDS
        if missing or unknown:
            problems.append(where + (": missing " + ", ".join(sorted(missing)) if missing else "")
                            + (": unknown " + ", ".join(sorted(unknown)) if unknown else ""))
            continue
        key = str(draft["obligation_id"]) + "/" + str(draft["scenario_id"])
        if key not in scenarios:
            problems.append(where + " names no scenario you were given: " + key)
        if key in seen:
            problems.append(where + " repeats scenario " + key)
        seen.add(key)
        areas_for_draft = _evidence_areas(draft)
        if not areas_for_draft or not _strings(areas_for_draft) or len(set(areas_for_draft)) != len(areas_for_draft):
            problems.append(where + ".evidence_area must name one area or a nonempty list of distinct evidence areas")
    if "summary" in value and not isinstance(value["summary"], str):
        problems.append("summary must be text")
    return problems


# ---------------------------------------------------------------- output

def _emit(stop):
    """Human-readable lines, then one machine-parseable `AL-STEP {json}` line."""
    kind = stop["stop"]
    if kind == "DISPATCH":
        for d in stop["dispatches"]:
            how = ("resume the warm agent " + d["resume"]) if d.get("resume") else ("a fresh " if d.get("fresh") else "an ") + "agent"
            print("AL · DISPATCH " + d["agent"] + " (" + d["stage"] + (" " + d["writer"] if d.get("writer") else "")
                  + ") · " + how + " · \"Your instructions are in " + d["prompt"] + "\" · result " + d["result"])
        print("AL · then: " + stop["then"])
    elif kind == "INPUT":
        print("AL · INPUT " + stop["question"])
        print("AL · then: " + stop["then"])
    else:
        print("AL · DONE " + stop["outcome"] + ": " + stop["summary"]
              + (" · recovery: " + stop["recovery"] if stop.get("recovery") else ""))
    print(MARK + json.dumps(stop, sort_keys=True))


def _done(outcome, summary, recovery=None):
    stop = {"stop": "DONE", "outcome": outcome, "summary": summary}
    if recovery:
        stop["recovery"] = recovery
    return stop


def _line(text):
    print("AL · step · " + text, flush=True)


# ---------------------------------------------------------------- running guarded commands

def _dir(sid):
    directory = al_store.RUNTIME_DIR / sid / "step"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return directory


def _log(sid, text):
    with open(_dir(sid) / "log.txt", "a", encoding="utf-8") as handle:
        handle.write(text if text.endswith("\n") else text + "\n")


def _parse(parent, argv):
    """Parse like the typed command line: everything after `--` is the check command, verbatim."""
    if "--" not in argv:
        return al_intent._parse(parent, argv)
    import al_evidence
    i = argv.index("--")
    a = al_evidence.parse_arguments(al_intent._PARSER, list(argv[:i]), list(argv[i + 1:]), command_separator=True)
    a.command_argv = list(argv[i + 1:])
    a.session = getattr(parent, "session", None)
    a.recovery_file = None
    return a


class _CheckNotStarted(str):
    """A refusal from the runner before it reserved a check."""


def run(parent, sid, argv, *, correction_origin=None):
    """(ok, output, refusal) of one fine-grained command, dispatched exactly as if typed."""
    from al_evidence import UnmetPrerequisites
    buffer, errors = io.StringIO(), io.StringIO()
    ok, refusal = True, ""
    try:
        with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(errors):
            args = _parse(parent, argv)
            if correction_origin is not None:
                args.step_correction_origin = correction_origin
            al_intent.dispatch(args, sid)
    except UnmetPrerequisites as exc:
        ok = False
        refusal = _CheckNotStarted("exit 15 (check did not start): " + " ".join(exc.reasons)[:2000])
    except SystemExit as exc:
        if exc.code not in (None, 0):
            ok, refusal = False, exc.code if isinstance(exc.code, str) else "exit " + str(exc.code)
    output = buffer.getvalue()
    if ok and argv[0] == "review-packet" and "--output" in argv:
        output = "Review packet written to " + argv[argv.index("--output") + 1] + "\n"
    _log(sid, "$ " + shlex.join(argv) + "\n" + output + (errors.getvalue() and "[stderr]\n" + errors.getvalue())
         + ("REFUSED: " + refusal + "\n" if not ok else ""))
    return ok, output, refusal


def _load(sid):
    with al_store.locked(sid):
        return al_store.load(sid)


@contextlib.contextmanager
def _edit(sid):
    with al_store.locked(sid):
        st = al_store.load(sid)
        yield st
        al_store.save(sid, st)


READ_ONLY = ("al-architect", "al-designer", "al-scout")
INDEPENDENT = ("review-fresh", "review-compare")


def _platform():
    """The host this AL copy serves (codex or claude)."""
    return Path(__file__).resolve().parents[3].name


def launcher_path():
    """The real launcher a dispatched agent runs: the plugin's private launcher in a plugin session
    (its registry is AL_DISTRIBUTION_STATE), else HARNESS_ALCTL, else the global one. These are the
    launchers the read-only guard trusts (al_readonly_inbox.trusted_launcher)."""
    pinned = sys.modules.get("_al_run_pin_context")
    if pinned is not None:
        storage = Path(pinned.storage)
        version_dir = storage.parent.parent
        if (storage == version_dir / "registry/al-run-pins"
                and version_dir.parent == Path.home() / ".local/state/myharness-plugin"
                and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version_dir.name)):
            return str(version_dir / "bin/alctl")
    state = os.environ.get("AL_DISTRIBUTION_STATE")
    if state and Path(state).name == "registry":
        return str(Path(state).parent / "bin" / "alctl")
    return os.environ.get("HARNESS_ALCTL") or str(Path.home() / ".local" / "bin" / "alctl")


def _launcher(st, sid):
    return [launcher_path(), "run", "--repository", st["identity"]["root"], "--platform", _platform(),
            "--session", sid, "--existing-run", "--"]


def _role_launcher(st, sid, role):
    """The launcher prefix a dispatched role runs. A read-only role names no session (its guard
    refuses one: it could name another run) and no --existing-run (the launcher requires an explicit
    session for that, #207): its command resolves the conversation's own run, as the supervisor's do."""
    argv = _launcher(st, sid)
    if role in READ_ONLY:
        for flag, width in (("--session", 2), ("--existing-run", 1)):
            i = argv.index(flag)
            del argv[i:i + width]
    return argv


def _role_command(st, sid, role, args):
    command = shlex.join(_role_launcher(st, sid, role) + args)
    if role in READ_ONLY and _platform() != "codex":
        from al_readonly_allow import INERT_PREFIX
        return INERT_PREFIX + command
    return command


def inbox_command(st, sid, attempt, role):
    return _role_command(st, sid, role, ["inbox", "put", "--attempt", attempt, "--role", role]) + " <<'AL_RESULT'"


def messaging_commands(st, sid, role):
    """The exact progress and blocking-question commands a dispatched role may run (design decision 6)."""
    return (_role_command(st, sid, role, ["progress", "--note", "WHAT IS DONE", "--role", role]),
            _role_command(st, sid, role, ["ask", "--blocking", "--question", "THE QUESTION", "--role", role]))


def _inbox_available(st):
    """A read-only Architect can `inbox put` only on Claude, into the conversation's own run."""
    return _platform() != "codex" and bool(st.get("native_conversation_id"))


def _plan(st):
    return A.read_json(st["step"]["plan"])


def _route(st):
    import al_light
    return "light" if al_light.active(st) else "full"


# ---------------------------------------------------------------- dispatch records

def _dispatches(st):
    return st["step"].setdefault("dispatches", [])


def issued(st):
    return [d for d in _dispatches(st) if d["status"] == "issued"]


def _find(st, dispatch_id):
    for d in _dispatches(st):
        if d["id"] == dispatch_id:
            return d
    return None


def _agent(st, role):
    """The host's agent name for the role's current slot (Codex `agent_type`, Claude `subagent`)."""
    import al_models
    slot = al_models.resolve(st, role)
    return slot["agent_type"] if "agent_type" in slot else slot["subagent"]


def _warm(st, role, writer=None):
    """The agent id to resume for `role` (and writer), or None."""
    for d in reversed(_dispatches(st)):
        if d["role"] == role and d.get("agent_id") and (writer is None or d.get("writer") == writer):
            return d["agent_id"]
    return None


def new_dispatch(st, sid, *, role, stage, body, writer=None, packet_attempt=None, fresh=False, resume=None,
                 parent=None, capture=None, cycle=None):
    """Record one issued dispatch and write its prompt file (passed by path, never pasted).

    Every dispatch carries its own inbox attempt, so a dispatch sent back with problems gets a new
    attempt while the first stored result stays immutable; a planning or review dispatch also
    names the issued packet attempt its report is bound to."""
    step = st["step"]
    step["seq"] = step.get("seq", 0) + 1
    did = "D" + str(step["seq"])
    attempt = al_inbox.new_attempt()
    if role in READ_ONLY and (role != "al-architect" or not _inbox_available(st)):
        # A Codex read-only role runs in a read-only sandbox, the Designer and Scout have no shell,
        # and a Claude Architect cannot name a run explicitly (the guard refuses --session), so in a
        # run not bound to the conversation the supervisor saves the agent's final JSON block verbatim.
        capture = "final-message"
    native_writer = (role == "al-engineer" and stage in {"writer", "observations"}
                     and (st.get("classification") == "STANDARD" or _route(st) == "light")
                     and _platform() == "codex"
                     and (capture == "native-final" or parent and _find(st, parent).get("delivery")))
    if native_writer:
        capture = "final-message"
    directory = _dir(sid)
    prompt, result = directory / (did + "-prompt.md"), directory / (did + "-result.json")
    command = inbox_command(st, sid, attempt, role)
    from al_task_risk import repair_proposal
    proposal = repair_proposal(st.get("classification_assessment") or {}) if stage in {"planning", "writer"} and not parent else ""
    if proposal:
        body += "\nSource-backed repair proposal:\n" + proposal
    context = None
    if stage in {"planning", "design", "operational", "repair-design", "observations"}:
        import al_knowledge_context as K
        owned = (st.get("writers", {}).get(writer) or {}).get("files", [])
        context = K.assemble(st, role=role, stage="recovery" if stage in {"operational", "repair-design"} else stage,
                             paths=owned, objective=st.get("task", ""))
        body += "\n\n" + K.render(context)
    lines = ["# AL dispatch " + did + " · " + role + " · " + stage + (" · writer " + writer if writer else ""), "",
             body.rstrip(), "", "## Delivering your result", ""]
    if capture == "final-message":
        lines += ["Return the complete result as one block in your final message (a JSON report as a single "
                  "JSON block); the supervisor saves it verbatim to " + str(result) + "."]
    else:
        lines += ["Store your complete result with this exact command (the result between the markers):", "",
                  command, "<your result>", "AL_RESULT", ""]
        progress, ask = messaging_commands(st, sid, role)
        lines += ["Report a milestone, or ask the owner a blocking question (keep working on what it does not affect), "
                  "with exactly these forms (replace the quoted text):", "", progress, ask, ""]
        if role in WRITER_ROLES:
            lines += ["You may instead write it to " + str(result) + "."]
    prompt.write_text("\n".join(lines) + "\n", encoding="utf-8")
    record = {"id": did, "role": role, "agent": _agent(st, role), "stage": stage, "attempt": attempt,
              "own_attempt": True, "route": _route(st), "prompt": str(prompt), "result": str(result),
              "inbox": None if capture == "final-message" else command,
              "status": "issued", "fresh": bool(fresh), "at": time.time(), "cycle": step.get("cycle", 0)
              if cycle is None else cycle}
    if context is not None:
        record["knowledge_context"] = context
    if context is not None or "KNOWLEDGE — bounded advisory context" in body:
        record["context_preparation"] = {
            "prompt": A.snapshot_bytes(sid, prompt.read_bytes(), "dispatch-context-prompt", str(prompt)),
            "observation": "prepared; host delivery and model use unobserved",
        }
    for key, value in (("writer", writer), ("resume", resume), ("parent", parent), ("capture", capture),
                       ("packet_attempt", packet_attempt)):
        if value:
            record[key] = value
    if native_writer:
        import al_native_delivery
        record["delivery"] = al_native_delivery.binding(st, record)
    if proposal:
        record["repair_proposal"] = proposal
    record["classification"] = st.get("classification")
    if stage == "writer" and st.get("classification") == "STANDARD" and writer:
        import al_parallel
        owned = st["writers"][writer]["files"]
        record["component_start_seq"] = st["evidence"].get("seq", 0)
        record["component_areas"] = [
            area for area, spec in st["evidence"]["plan"].items()
            if valid_id(area) and spec.get("tier") == "focused" and spec.get("scope")
            and "." not in owned and "." not in spec["scope"] and not spec.get("recipe") and not spec.get("recipe_context")
            and not al_parallel.shared_state_hits([shlex.join(spec["argv"])])
            and not al_parallel.overlaps(owned, spec["scope"])
        ]
    if stage == "planning" and st.get("classification") == "STANDARD":
        record["parallel_step"] = ["step", "--baseline-for", did]
    if stage == "writer" and st.get("phase") == "CORRECTION":
        # Only the single owner already recorded on this plan can take a bounded
        # STANDARD review correction automatically. Escalations retain supervision.
        original = _plan(st)["writers"] if st.get("classification") == "STANDARD" else []
        owned_retry = (
            len(original) == 1 and role == original[0]["role"] == "al-engineer"
            and resume and resume == _warm(st, role, original[0]["id"])
            and set(st["writers"][writer]["files"]) == set(original[0]["files"])
            and not st["step"].get("escalation")
            and 0 < st["correction_iteration"] <= st["max_correction_iterations"]
        )
        if not owned_retry:
            record["requires_supervision"] = True
    _dispatches(st).append(record)
    return record


def _dispatch_stop(records):
    out = []
    for d in records:
        out.append({key: d[key] for key in ("id", "role", "agent", "stage", "route", "prompt", "result", "inbox", "fresh")
                    if key in d} | {k: d[k] for k in ("writer", "resume", "resume_dispatch", "capture", "delivery",
                                          "classification", "requires_supervision", "parallel_step", "component_areas", "repair_proposal") if d.get(k)})
    names = " ".join(d["id"] for d in records)
    submit = ("submit `step --dispatch <id> --agent-id <host agent id>` for " + names
              + ": an agent that stored its result with `inbox put` needs no --result (step consumes the inbox); "
              "otherwise add `--result <result>`")
    if len(records) == 1 and records[0].get("parallel_step"):
        then = ("launch the Architect with the issued prompt, run `" + shlex.join(records[0]["parallel_step"])
                + "` on this same run while it drafts, join the baseline operation, then " + submit)
    else:
        then = 'run each agent in-session with "Your instructions are in <prompt>", then ' + submit
    if any(d.get("capture") for d in records):
        then += ("; for a `capture: final-message` dispatch, save the agent's final block verbatim to its result "
                 "path first")
    return {"stop": "DISPATCH", "dispatches": out, "then": then}


# ---------------------------------------------------------------- prompts

def _scenarios(st):
    """[(obligation id, scenario id, required item ids, scenario)] of the admitted obligations."""
    if "proof_admission" not in st or (st.get("proof_admission") or {}).get("status") != "admitted":
        return []
    import al_behavior_observations as Behavior
    _, _, obligations = Behavior.current(st)
    out = []
    for group in obligations["obligations"]:
        if group["applicability"]["status"] != "required":
            continue
        for scenario in group["scenarios"]:
            out.append((group["id"], scenario["id"], scenario))
    return out


def _draft_template(group, scenario):
    def rows(key, identifier, text=False):
        return [{identifier: name, **({"observation": "FILL: what the run showed for " + name} if text else {})}
                for name in scenario[key]]
    required = sorted(set().union(*(set(scenario[k]) for k in (
        "initial_state_ids", "transition_ids", "outcome_ids", "failure_case_ids", "real_component_ids"))))
    return {"obligation_id": group, "scenario_id": scenario["id"],
            "evidence_area": "FILL: one tests[].area or a list of areas whose runs exercise this scenario",
            "starting_state": rows("initial_state_ids", "state_id", True),
            "real_components": rows("real_component_ids", "component_id"),
            "simulated_dependencies": [{"component_id": name, "mechanism": "FILL", "limitations": "FILL"}
                                       for name in scenario["permitted_simulated_component_ids"]],
            "exercised_transitions": rows("transition_ids", "transition_id"),
            "observed_outcomes": rows("outcome_ids", "outcome_id", True),
            "operational_failures": rows("failure_case_ids", "failure_case_id", True),
            "assertion_locations": [{"scenario_item_id": name, "path": "FILL: test file asserting it", "line": 1}
                                    for name in required]}


def _contract(st, writer, scenarios):
    example = {"schema_version": 1, "kind": RESULT_KIND, "writer": writer["id"], "files": ["<each file you changed>"],
               "tests": [{"area": "unit", "tier": "focused", "scope": ["<paths it covers>"], "argv": ["<command>", "<args>"]},
                         {"area": "suite", "tier": "broad", "scope": ["<paths it covers>"], "argv": ["<command>"]}],
               "observations": [], "blockers": [], "summary": "<one paragraph>"}
    lines = ["## Your result contract (" + RESULT_KIND + ")", "",
             "Do not run `writer finish`: AL runs your checks, finishes the writer and records the evidence.",
             "- `files`: every file you changed (your ownership: " + json.dumps(writer["files"]) + ").",
             "- `tests`: the checks AL must run, as argument lists: a focused check for your change and at least one "
             "broad check covering it, each with its area name, tier and scope.",
             "- On first evidence of a coordination defect, return a design blocker before repair edits: "
             '[{"kind":"design","text":"observed failure, source paths and affected scope"}]. '
             "A read-only Architect compares the designs before work resumes. "
             "Keep an evidenced single-owner local repair with its writer.",
             "- `blockers`: [{\"kind\": \"question\", \"text\": ...}] only for a specification or scope question the "
             "owner must answer; [{\"kind\": \"operational\", \"text\": ...}] for missing tooling. Keep working on "
             "everything a blocker does not affect."]
    if scenarios:
        lines += ["- `observations`: one draft per behaviour scenario your tests exercise. AL attaches the passing "
                  "run ids of the named `evidence_area` and the run binding itself, then records it with "
                  "`behavior observe`. Templates (replace every FILL):", "",
                  "```json", json.dumps([_draft_template(g, s) for g, _, s in scenarios], indent=1), "```"]
    else:
        lines.append('- No behaviour scenarios are assigned. Return "observations": []. Put prose in "summary".')
    lines += ["", "Example:", "", "```json", json.dumps(example, indent=1), "```"]
    return "\n".join(lines)


def _writer_body(parent, st, sid, writer, *, extra=""):
    """The writer's handoff (AL's own `writer handoff` when evidence areas exist) plus its result contract."""
    scenarios = _scenarios(st) if _route(st) == "full" else []
    body = ("ROLE: " + writer["role"] + " · writer " + writer["id"] + "\nTASK: " + writer["task"] + "\n"
            + "SPECIFICATION:\n" + st["task"] + "\n" + (extra and ("\n" + extra + "\n")))
    handoff = ""
    if st["evidence"]["plan"] and st["writers"].get(writer["id"], {}).get("state") == "ACTIVE":
        path = _dir(sid) / (writer["id"] + "-handoff-body.md")
        path.write_text(body, encoding="utf-8")
        ok, out, why = run(parent, sid, ["writer", "handoff", "--id", writer["id"], "--body-file", str(path)])
        handoff = out if ok else ""
    if not handoff:
        import al_brief
        import al_knowledge_context as K
        from al_task_risk import REPAIR_GUIDANCE
        from al_writer_handoff import RECORD_UPDATE_GUIDANCE, admitted_plan
        handoff = body + admitted_plan(st) + "\n\n" + RECORD_UPDATE_GUIDANCE + "\n\n" + REPAIR_GUIDANCE + "\n\n" + al_brief.render(al_brief.brief(st, writer["files"]))
        knowledge = K.render(K.assemble(st, role=writer["role"], stage="implementation",
                                        paths=writer["files"], objective=writer["task"]))
        handoff += ("\n\n" + knowledge) if knowledge else ""
        if st.get("classification") == "STANDARD":
            from al_writer_handoff import restart_checkpoint
            handoff += "\n\n" + restart_checkpoint(st, sid, writer["files"])[0]
    return handoff + "\n\n" + _contract(st, writer, scenarios)


# ---------------------------------------------------------------- --start

def _read_writer_plan(filename, route, classification):
    try:
        raw = json.loads(Path(filename).read_bytes())
    except (OSError, ValueError) as exc:
        refuse("--writer-plan must be a readable JSON file: " + str(exc))
    plan, problems = parse_plan(raw, route, classification)
    if problems:
        refuse("writer plan: " + "; ".join(problems))
    return plan


def cmd_start(parent, sid, a):
    st = _load(sid)
    if st.get("step"):
        refuse("step --start is already recorded for this run; continue with `step`")
    missing = [flag for flag, value in (("--package-file", a.package_file), ("--spec-status", a.spec_status),
                                        ("--route", a.route), ("--writer-plan", a.writer_plan)) if not value]
    if missing:
        refuse("step --start needs " + ", ".join(missing))
    if A.digest(Path(a.package_file).read_bytes()) != st["task_package"]["sha256"]:
        refuse("--package-file is not this run's task package; start the run with `start --package-file "
               + a.package_file + "` first, then `step --start`")
    if a.route == "full" and not a.classification:
        refuse("the full route needs --classification SMALL|STANDARD|COMPLEX")
    if a.route == "light" and a.classification not in (None, "SMALL"):
        refuse("the light route is for small tasks; use --route full for " + str(a.classification))
    if not (a.reason or "").strip() and a.spec_status == "SPEC_READY":
        refuse("step --start needs --reason: why the classification and route fit this task")
    plan = _read_writer_plan(a.writer_plan, a.route, a.classification)
    if st.get("spec_status") != a.spec_status:
        ok, out, why = run(parent, sid, ["spec-gate", a.spec_status] + (["--reason", a.spec_reason] if a.spec_reason else []))
        # SPEC_BLOCKED records the verdict and exits 8; only the recorded verdict counts.
        if _load(sid).get("spec_status") != a.spec_status:
            refuse("spec-gate refused: " + (why or out))
    _line("spec-gate " + a.spec_status + " recorded")
    if a.spec_status == "SPEC_READY":
        _classify(parent, sid, a, plan)
    ref = A.snapshot_bytes(sid, json.dumps(plan, sort_keys=True).encode(), PLAN_KIND, a.writer_plan)
    with _edit(sid) as st:
        st["step"] = {"schema_version": 1, "kind": "al-step-v1", "route": a.route, "plan": ref, "dispatches": [],
                      "seq": 0, "cycle": 0, "results": {}, "started_at": time.time()}
    _line("writer plan recorded (" + ", ".join(w["id"] + "=" + w["role"] for w in plan["writers"]) + ")")


def amend_writer_plan(sid, a):
    """The owner may refine preliminary full-route ownership before writer admission."""
    if not a.owner or not (a.reason or "").strip():
        refuse("amending the writer plan requires --owner and --reason")
    with _edit(sid) as st:
        step = st.get("step")
        if (not step or _route(st) != "full" or st["status"] != "RUNNING"
                or st["phase"] not in ("PLANNING", "PSEUDOCODE", "IMPLEMENTATION")
                or st["writers"] or any(d["stage"] == "writer" for d in _dispatches(st))):
            refuse("writer plan can only be amended on a running full route before writer admission")
        plan = _read_writer_plan(a.writer_plan, "full", st["classification"])
        old = step["plan"]
        current = _plan(st)
        if plan == current:
            return
        added = sorted(set(plan_paths(plan)) - set(plan_paths(current)))
        ref = A.snapshot_bytes(sid, json.dumps(plan, sort_keys=True).encode(), PLAN_KIND, a.writer_plan)
        step.setdefault("plan_amendments", []).append({
            "previous": old, "replacement": ref, "reason": a.reason.strip(), "at": time.time(),
        })
        step["plan"] = ref
        if added:
            step["plan_gate_paths"] = sorted(set(step.get("plan_gate_paths", [])) | set(added))
    _line("writer scope amendment recorded")


def _classify(parent, sid, a, plan):
    import al_light
    st = _load(sid)
    assessment_file = getattr(a, "assessment_file", None)
    if a.route == "light":
        if assessment_file:
            refuse("an inspected assessment needs the full classified route")
        if al_light.active(st):
            _line("classification LIGHT already recorded")
            return
        argv = ["classify", "LIGHT", "--designer", "no", "--implementers", plan["writers"][0]["role"],
                "--reason", a.reason] + (["--owner"] if a.owner else [])
    else:
        if st.get("classification") and not al_light.active(st):
            if st["classification"] != a.classification:
                refuse("this run is already classified " + st["classification"] + ", not " + a.classification)
            if not assessment_file:
                _line("classification " + st["classification"] + " already recorded")
                return
        designer = a.designer or ("yes" if a.classification == "COMPLEX" else "no")
        argv = ["classify", a.classification, "--designer", designer, "--implementers", ",".join(implementers(plan)),
                "--reason", a.reason]
        if assessment_file:
            argv += ["--assessment-file", assessment_file]
        for part in a.hard_part or []:
            argv += ["--hard-part", part]
    ok, out, why = run(parent, sid, argv)
    if not ok:
        refuse("classify refused: " + why)
    from al_task_risk import repair_proposal
    if proposal := repair_proposal(_load(sid).get("classification_assessment") or {}):
        _line(proposal)
    _line("classification " + ("LIGHT" if a.route == "light" else a.classification) + " recorded")


# ---------------------------------------------------------------- consuming a result

def _target(st, a):
    pending = issued(st)
    if a.dispatch:
        d = _find(st, a.dispatch)
        if d is None or d["status"] != "issued":
            refuse("dispatch " + a.dispatch + " is not awaiting a result (awaiting: "
                   + (", ".join(x["id"] for x in pending) or "none") + ")")
        return d
    if len(pending) != 1:
        refuse("name the dispatch the result is for with --dispatch (awaiting: "
               + (", ".join(x["id"] for x in pending) or "none") + ")")
    return pending[0]


def _result_bytes(st, d, a):
    entry = al_inbox.stored(st, d["attempt"])
    if a.result:
        raw = Path(a.result).read_bytes()
        if entry and A.read(entry["artifact"]).strip() != raw.strip():
            refuse("conflicting results for " + d["id"] + ": the inbox already holds a different result for its "
                   "attempt; a stored result is never overridden. An agent that ran `inbox put` needs no --result: "
                   "run `step --dispatch " + d["id"] + " --agent-id ID`")
        if entry:  # the same result (up to surrounding whitespace): the stored bytes are the result
            return A.read(entry["artifact"]), entry["artifact"]["stored_path"]
        return raw, a.result
    if entry:
        return A.read(entry["artifact"]), entry["artifact"]["stored_path"]
    if Path(d["result"]).is_file():
        return Path(d["result"]).read_bytes(), d["result"]
    return None, None


def _record_agent(parent, sid, d, agent_id, purpose, fresh_reason=None):
    if not agent_id:
        return
    argv = ["agent", "record", "--role", d["role"], "--id", agent_id, "--purpose", purpose]
    if d.get("writer"):
        argv += ["--writer", d["writer"]]
    if fresh_reason:
        argv += ["--fresh-reason", fresh_reason]
    run(parent, sid, argv)


def _redispatch(parent, sid, d, problems, *, note="Your result was not accepted", warm=True, failed_check=False):
    """Send the dispatch back to the same warm agent with the exact problems (`warm=False`: a new agent)."""
    with _edit(sid) as st:
        old = _find(st, d["id"])
        old["status"] = "superseded"
        old["problems"] = problems
        body = (note + ". Fix exactly these problems and deliver a complete new result:\n"
                + "\n".join("- " + p for p in problems) + "\n\nYour original instructions remain in " + old["prompt"] + ".")
        if failed_check:
            from al_task_risk import REPAIR_GUIDANCE
            body = REPAIR_GUIDANCE + "\n\n" + body
        record = new_dispatch(st, sid, role=old["role"], stage=old["stage"], body=body, writer=old.get("writer"),
                              packet_attempt=old.get("packet_attempt"),
                              resume=(old.get("agent_id") or old.get("resume")) if warm else None, parent=old["id"],
                              capture=old.get("capture"), cycle=old.get("cycle"), fresh=old.get("fresh"))
    return _dispatch_stop([record])


def consume(parent, sid, a):
    """Validate and record the dispatched agent's result; a stop when it goes back to the agent."""
    st = _load(sid)
    d = _target(st, a)
    if d["stage"] in INDEPENDENT and not a.agent_id:
        refuse("a " + d["stage"] + " result needs --agent-id (the id the host returned) so AL can check the "
               "fresh and comparison reviews ran as separate agents")
    raw, source = _result_bytes(st, d, a)
    if raw is None:
        refuse("no result for " + d["id"] + ": pass --result FILE, or let the agent store it with `inbox put`")
    if d.get("delivery"):
        if not getattr(parent, "host_dispatch", False) or not a.agent_id:
            refuse("native writer delivery requires its authenticated owning host")
        import al_native_delivery
        al_native_delivery.verify(st, d, a.agent_id, raw)
    with _edit(sid) as st:
        _find(st, d["id"])["agent_id"] = a.agent_id or _find(st, d["id"]).get("resume")
    d = _find(_load(sid), d["id"])
    stage = d["stage"]
    if stage == "planning":
        return _consume_report(parent, sid, d, raw, source, a, ["planning", "report"], "planning")
    if stage in ("review-fresh", "review-compare", "review-light"):
        command = "review-fresh" if stage == "review-fresh" else "review-result"
        return _consume_report(parent, sid, d, raw, source, a, [command], stage)
    if stage == "design":
        if not raw.strip():
            return _redispatch(parent, sid, d, ["the pseudocode result is empty"])
        with _edit(sid) as st:
            st["step"]["pseudocode"] = A.snapshot_bytes(sid, raw, "approved-pseudocode", source)
            _find(st, d["id"])["status"] = "consumed"
        _record_agent(parent, sid, d, a.agent_id, "design")
        _line(d["id"] + " pseudocode recorded")
        return None
    if stage == "repair-design":
        return _consume_repair_design(parent, sid, d, raw, source)
    if stage == "operational":
        return _consume_operational(parent, sid, d, raw)
    if stage == "observations":
        return _consume_drafts(parent, sid, d, raw, source, a)
    return _consume_writer(parent, sid, d, raw, source, a)


def _consume_drafts(parent, sid, d, raw, source, a):
    """A finished writer's corrected observation drafts: validated and stored, nothing rerun."""
    st = _load(sid)
    writer = _writer_entry(st, d["writer"])
    try:
        value = json.loads(raw)
    except ValueError as exc:
        return _redispatch(parent, sid, d, ["the result is not JSON: " + str(exc)])
    scenarios = {g + "/" + s for g, s, _ in _scenarios(st)}
    problems = validate_result(value, writer, needs_broad=False, scenarios=scenarios)
    if value.get("blockers") if isinstance(value, dict) else False:
        problems.append("blockers are not accepted here: return the observation drafts")
    if problems:
        return _redispatch(parent, sid, d, problems)
    with _edit(sid) as st:
        st["step"].setdefault("results", {})[d["id"]] = {"writer": writer["id"], "cycle": d.get("cycle", 0),
                                                         "artifact": A.snapshot_bytes(sid, raw, RESULT_KIND, source)}
        _find(st, d["id"])["status"] = "consumed"
    _record_agent(parent, sid, d, a.agent_id, "observations " + writer["id"])
    _line(d["id"] + " observation drafts recorded")
    return None


def _consume_report(parent, sid, d, raw, source, a, command, stage):
    st = _load(sid)
    if stage == "review-compare" and a.agent_id:
        fresh = next((x for x in reversed(_dispatches(st)) if x["stage"] == "review-fresh" and x.get("agent_id")
                      and x["status"] == "consumed"), None)
        if fresh and fresh["agent_id"] == a.agent_id:
            return _redispatch(parent, sid, d, ["the comparison must be a separate invocation from the fresh review "
                                                "(agent " + a.agent_id + " ran the fresh review); dispatch a new agent"],
                               note="The comparison was refused", warm=False)
    path = Path(source)
    argv = command + ["--file", str(path)]
    if stage == "planning" and a.agent_id:
        argv += ["--invocation-id", a.agent_id]
    ok, out, why = run(parent, sid, argv)
    if not ok:
        return _redispatch(parent, sid, d, [why.replace("al_state: ", "")])
    with _edit(sid) as st:
        _find(st, d["id"])["status"] = "consumed"
    fresh = stage in ("review-fresh", "review-compare", "review-light")
    _record_agent(parent, sid, d, a.agent_id, stage, "independent " + stage + " review" if fresh else None)
    _line(d["id"] + " " + stage + " result recorded")
    return None


def _consume_repair_design(parent, sid, d, raw, source):
    from al_task_risk import repair_proposal
    try:
        value = json.loads(raw)
        if not isinstance(value, dict) or set(value) != {"repair_design", "scope_question"}:
            raise ValueError("return repair_design and scope_question")
        proposal = repair_proposal(value)
        question = value["scope_question"]
        if question is not None and (not isinstance(question, str) or not question.strip() or len(question) > 2000):
            raise ValueError("scope_question must be null or a concrete scope decision")
    except (ValueError, UnicodeError) as exc:
        return _redispatch(parent, sid, d, [str(exc)])
    st = _load(sid)
    writer = _find(st, d["parent"])
    while writer["stage"] == "repair-design":  # A corrected report keeps its original writer.
        writer = _find(st, writer["parent"])
    with _edit(sid) as current:
        record = _find(current, d["id"])
        record["outcome"] = A.snapshot_bytes(sid, raw, "repair-design", source)
        record["status"] = "consumed"
        _find(current, writer["id"])["repair_proposal"] = proposal
        if question:
            from al_comms import record_question
            record_question(current, question, blocking=True, role=writer["role"], agent=writer.get("agent_id"),
                            context="repair-design:" + writer["id"])
        import al_light
        if al_light.active(current):
            al_light.escalate(current, sid, "repair-design", "coordination repair requires Architect planning", command="step")
    _line(proposal)
    return None


def _consume_operational(parent, sid, d, raw):
    try:
        value = json.loads(raw)
    except ValueError:
        value = None
    if (not isinstance(value, dict) or value.get("kind") != OPERATIONAL_KIND or type(value.get("done")) is not bool
            or not isinstance(value.get("notes"), str)):
        return _redispatch(parent, sid, d, ["the result must be {\"kind\": \"" + OPERATIONAL_KIND
                                            + "\", \"done\": true|false, \"notes\": \"...\"}"])
    with _edit(sid) as st:
        record = _find(st, d["id"])
        record["status"] = "consumed"
        record["outcome"] = value
    if not value["done"]:
        return _done("stopped", "the operational task was not completed: " + value["notes"],
                     d.get("recovery") or "`recovery next`")
    _line(d["id"] + " operational task done: " + value["notes"][:120])
    return None


def _scope_problems(tests):
    """Problems the evidence plan would refuse, found before anything is recorded."""
    problems = []
    for test in tests:
        try:
            problems += ["tests " + test["area"] + ": " + p for p in
                         L.check_scope(L.norm_scope(",".join(test["scope"])), (), test.get("cwd") or ".",
                                       require_matches=False)]
        except (L.FingerprintError, SystemExit, ValueError) as exc:
            problems.append("tests " + test["area"] + ": " + str(getattr(exc, "code", None) or exc))
    return problems


def _consume_writer(parent, sid, d, raw, source, a):
    """Validate the whole result first; a rejected result records nothing (no plan, no drafts)."""
    st = _load(sid)
    writer = _writer_entry(st, d["writer"])
    try:
        value = json.loads(raw)
    except ValueError as exc:
        return _redispatch(parent, sid, d, ["the result is not JSON: " + str(exc)])
    needs_broad = not any(spec["tier"] == "broad" for spec in L.ledger(st)["plan"].values())
    scenarios = {g + "/" + s for g, s, _ in _scenarios(st)} if _route(st) == "full" else set()
    problems = validate_result(value, writer, needs_broad=needs_broad, scenarios=scenarios)
    if not problems:
        problems = _scope_problems(value.get("tests") or [])
    if problems:
        return _redispatch(parent, sid, d, problems)
    _record_agent(parent, sid, d, a.agent_id, "writer " + writer["id"])
    for blocker in value.get("blockers") or []:
        if blocker["kind"] == "design":
            from al_task_risk import REPAIR_FIELDS, REPAIR_GUIDANCE
            with _edit(sid) as current:
                _find(current, d["id"])["status"] = "blocked"
                body = (REPAIR_GUIDANCE + "\nRead-only repair comparison. Inspect: " + blocker["text"]
                        + "\nTask: " + st["task"] + "\nWriter assignment: " + writer["task"]
                        + "\nOwned paths: " + json.dumps(writer["files"])
                        + "\nOriginal instructions: " + d["prompt"]
                        + "\nReturn JSON with repair_design (fields: " + ", ".join(REPAIR_FIELDS)
                        + ") and scope_question (null unless owner authorization is needed). "
                        "Cite the inspected sources. Do not edit or expand the assignment.")
                record = new_dispatch(current, sid, role="al-architect", stage="repair-design", body=body,
                                      resume=_warm(current, "al-architect"), parent=d["id"])
            return _dispatch_stop([record])
        if blocker["kind"] == "question":
            ok, out, why = run(parent, sid, ["ask", "--blocking", "--question", blocker["text"], "--role", writer["role"]]
                               + (["--agent", a.agent_id] if a.agent_id else []))
            with _edit(sid) as st:
                _find(st, d["id"])["status"] = "blocked"
            _line(d["id"] + " raised a question for the owner")
            return None
        with _edit(sid) as st:
            _find(st, d["id"])["status"] = "blocked"
            body = ("OPERATIONAL TASK for the writer " + writer["id"] + ": " + blocker["text"]
                    + "\nDo the operational work only (no product code). Return " + json.dumps(
                        {"kind": OPERATIONAL_KIND, "done": True, "notes": "what you did"}) + ".")
            record = new_dispatch(st, sid, role="al-builder", stage="operational", body=body)
            record["blocked"] = d["id"]
        return _dispatch_stop([record])
    component_failures = []
    failures_by_area = {}
    for area in d.get("component_areas", []):
        entry = L.latest(st, area, st["evidence"]["plan"].get(area))
        if (entry and int(entry["id"][1:]) > d.get("component_start_seq", 0)
                and entry["status"] in {"FAIL", "TORN", "INFRA", "EMPTY"}):
            failures_by_area[area] = [entry["status"], entry.get("fp_after"), entry["argv"]]
            command = shlex.join(_launcher(st, sid) + ["evidence", "run", "--area", area])
            component_failures.append(f"{entry['id']} {area} {entry['status']} at "
                                      f"{entry.get('fp_after')}: {shlex.join(entry['argv'])}. Replay: {command}" + _entry_tail(entry))
    if component_failures:
        previous = _find(st, d.get("parent"))
        with _edit(sid) as current:
            _find(current, d["id"])["component_failures"] = failures_by_area
        if previous and previous.get("component_failures") == failures_by_area:
            with _edit(sid) as current:
                _find(current, d["id"])["requires_supervision"] = True
            return _done("stopped", "Repeated component failure on unchanged inputs: " + "; ".join(component_failures),
                         "Inspect the recorded check and resolve its scope or prerequisite before continuing.")
        return _redispatch(parent, sid, d, component_failures, failed_check=any(
                               row[0] == "FAIL" for row in failures_by_area.values()),
                           note="Component verification needs attention. Stay within your ownership; "
                                "report a question for an out-of-scope change")
    for test in value.get("tests") or []:
        argv = ["evidence", "plan", "--area", test["area"], "--tier", test["tier"], "--kind", test.get("kind", "test"),
                "--scope", ",".join(test["scope"])] + (["--cwd", test["cwd"]] if test.get("cwd") else []) + ["--"] + test["argv"]
        spec = L.ledger(_load(sid))["plan"].get(test["area"])
        if spec and spec.get("argv") == test["argv"] and spec.get("tier") == test["tier"] and \
                spec.get("kind") == test.get("kind", "test") and \
                spec.get("scope") == L.norm_scope(",".join(test["scope"])):
            continue
        ok, out, why = run(parent, sid, argv)
        if not ok:
            return _redispatch(parent, sid, d, ["evidence plan refused for " + test["area"] + ": " + why.replace("al_state: ", "")])
        _line("evidence planned · " + test["area"] + " (" + test["tier"] + ")")
    failed = []
    check_failed = False
    for test in value.get("tests") or []:
        prior_seq = _load(sid)["evidence"].get("seq", 0)
        ok, out, why = run(parent, sid, ["evidence", "run", "--writer", writer["id"], "--area", test["area"]])
        if not ok:
            if isinstance(why, _CheckNotStarted):
                failed.append(test["area"] + ": " + why)
                continue
            ledger = _load(sid)["evidence"]
            current = [entry for entry in ledger["entries"] if entry["area"] == test["area"]
                       and int(entry["id"][1:]) > prior_seq]
            check_failed |= any(entry["status"] == "FAIL" for entry in current)
            detail = _entry_tail(current[-1]) if current else ""
            failed.append(test["area"] + ": " + (why.replace("al_state: ", "") or "failed") + detail)
    if failed:
        return _redispatch(parent, sid, d, failed, failed_check=check_failed, note="Your checks did not pass")
    # Accepted: its observation drafts count from here on.
    with _edit(sid) as st:
        ref = A.snapshot_bytes(sid, raw, RESULT_KIND, source)
        st["step"].setdefault("results", {})[d["id"]] = {"writer": writer["id"], "artifact": ref,
                                                         "cycle": d.get("cycle", 0)}
    ok, out, why = run(parent, sid, ["writer", "finish", "--id", writer["id"], "--outcome", "success", "--evidence", "auto"])
    with _edit(sid) as st:
        _find(st, d["id"])["status"] = "consumed"
    if not ok:
        _line("writer " + writer["id"] + " finished; evidence did not pass")
        return _fix_writer(parent, sid, writer, [why.replace("al_state: ", "")], d)
    _line("writer " + writer["id"] + " finished · evidence passed")
    return None


def _tail(sid, area):
    return _entry_tail(L.latest(_load(sid), area))


def _entry_tail(entry):
    if not entry or not entry.get("log"):
        return ""
    try:
        text = Path(entry["log"]).read_text(errors="replace").splitlines()[-15:]
    except OSError:
        return ""
    return " (" + entry["id"] + " " + entry["status"] + "; log tail: " + " | ".join(text) + ")"


def _writer_entry(st, writer_id):
    """The plan entry for `writer_id`, or the correction/fix writer's own record."""
    for w in [*_plan(st)["writers"], *st["step"].get("extra_writers", [])]:
        if w["id"] == writer_id:
            if _ambiguous_writer_paths(w["files"]):
                refuse("ambiguous serialized writer ownership in stored plan")
            admitted = st["writers"].get(writer_id)
            return dict(w, files=admitted["files"]) if admitted else w
    refuse("unknown step writer " + str(writer_id))


def _fix_writer(parent, sid, writer, problems, d=None, *, base=None, task=None):
    """Start a new writer with the same role and files and dispatch it to the warm agent."""
    st = _load(sid)
    extra = st["step"].get("extra_writers", [])
    root = base or writer["id"].split("-fix")[0]
    wid = root + "-fix" + str(sum(1 for w in extra if w["id"].startswith(root + "-fix")) + 1)
    entry = {"id": wid, "role": writer["role"], "files": writer["files"],
             "task": task or ("Fix the failures of writer " + writer["id"] + "."), "group": 0, "finalization": False}
    with _edit(sid) as st:
        st["step"].setdefault("extra_writers", []).append(entry)
    stop = _start_writers(parent, sid, [entry], extra="\n".join("- " + p for p in problems),
                          resume=_warm(_load(sid), writer["role"]))
    return stop


# ---------------------------------------------------------------- the loop

def _start_writers(parent, sid, writers, *, extra="", resume=None, correction=None):
    """`writer start` each writer (the guarded admission), then one DISPATCH naming them all."""
    if any(_ambiguous_writer_paths(w["files"]) for w in writers):
        refuse("ambiguous serialized writer ownership in stored plan")
    records = []
    for w in writers:
        origin = None
        owner = None
        if correction is not None:
            st = _load(sid)
            origin = _correction_origin(st, correction)
            owner = st["writers"].get(w["id"])
        if owner is None:
            argv = ["writer", "start", "--id", w["id"], "--role", w["role"], "--files", ",".join(w["files"])]
            ok, out, why = run(parent, sid, argv, **({"correction_origin": origin} if origin else {}))
            if not ok:
                if records:
                    break  # the started ones are dispatched; the refused one waits for the next step
                return _refusal(parent, sid, ["writer", "start", "--id", w["id"]], why)
            _line("writer " + w["id"] + " started (" + w["role"] + ")")
        elif not _owns_correction(st, w["id"], correction):
            refuse("existing writer does not own this step correction")
        st = _load(sid)
        body = _writer_body(parent, st, sid, w, extra=("PROBLEMS TO FIX:\n" + extra) if extra else "")
        with _edit(sid) as st:
            if correction is not None:
                # The assignment and the dispatch are one durable step. A refused start keeps
                # its exact findings queued for a warm retry.
                if (st["step"].get("corrections", [])[:1] != [correction]
                        or not _owns_correction(st, w["id"], correction)):
                    refuse("correction ownership changed before dispatch")
                st["step"].setdefault("extra_writers", []).append(w)
                st["step"]["corrections"].pop(0)
            records.append(new_dispatch(st, sid, role=w["role"], stage="writer", body=body, writer=w["id"],
                                        resume=resume or _warm(st, w["role"], w["id"]),
                                        capture="native-final" if getattr(parent, "host_dispatch", False) else None))
    return _dispatch_stop(records)


def _writers_done(st, writers):
    return all(st["writers"].get(w["id"], {}).get("state") in ("FINISHED", "RECONCILED") for w in writers)


def _pending_writers(st):
    """The next group of plan writers to dispatch, or [] when every plan writer started."""
    plan = _plan(st)
    started = set(st["writers"])
    phase = st["phase"]
    complex_route = st.get("classification") == "COMPLEX"
    candidates = [w for w in plan["writers"] if w["id"] not in started and (not complex_route or not w["finalization"])]
    if not candidates and complex_route:
        if not _writers_done(st, [w for w in plan["writers"] if not w["finalization"]]):
            return []
        candidates = [w for w in plan["writers"] if w["id"] not in started and w["finalization"]]
        if candidates and phase != "FINALIZATION":
            return [{"phase": "FINALIZATION"}]
    if not candidates:
        return []
    group = min(w["group"] for w in candidates)
    if any(st["writers"][w]["state"] == "ACTIVE" for w in st["writers"]):
        return []
    return [w for w in candidates if w["group"] == group]


def decide(st):
    """The run's next action: ('run', argv) | ('call', name) | ('stop', stop). It only reads."""
    status = st["status"]
    if status == "APPROVED":
        return "stop", _done("approved", _summary(st))
    if status == "SPEC_BLOCKED":
        return "stop", _done("stopped", "the specification is blocked: " + str(st.get("stop_reason") or st.get("spec_reason") or ""),
                             "clarify the specification with the owner, then start a new run")
    if status != "RUNNING":
        return "stop", _done("stopped", "the run is " + status + (": " + st["stop_reason"] if st.get("stop_reason") else ""),
                             "`recovery next`")
    step = st.get("step")
    if not step:
        return "stop", _done("stopped", "this run has no step record", "`step --start ...`")
    import al_comms
    questions = [q for q in al_comms.open_questions(st) if q["kind"] == "blocking"]
    if questions:
        q = questions[0]
        stop = {"stop": "INPUT", "question": q["question"], "question_id": q["id"],
                "then": "ask the owner, then `step --answer TEXT`"}
        if _repair_answer(q, st):
            stop["repair_proposal"] = _find(st, q["context"].removeprefix("repair-design:"))["repair_proposal"]
        return "stop", stop
    pending = issued(st)
    if pending and any(not _repair_answer(q, st) for q in al_comms.unforwarded(st)):
        return "call", "forward"
    if pending:
        return "call", "reissue"
    if any(d["status"] == "blocked" for d in _dispatches(st)):
        return "call", "unblock"
    import al_light
    if al_light.escalated(st) and not step.get("escalation"):
        return "call", "escalated"
    # Draft before discovery. Admission below still waits for the current plan's base evidence.
    if (_route(st) == "full" and st.get("classification") == "STANDARD" and st["phase"] == "PLANNING"
            and (st.get("proof_admission") or {}).get("status") == "pending"
            and not st.get("review") and not (st.get("planning_authorship") or {}).get("report")):
        return "call", "planning-packet"
    if step.get("plan_gate_paths"):
        return "call", "discover-amended-scope"
    if not st.get("gate_manifests"):
        return "call", "discover"
    import al_gates as G
    base = G.gate_gaps(st, "base")
    if base and not any("manifest missing" in g for g in base):
        if any(_unresolved(g) for g in base):
            return "call", "gates-operational"
        return "run", ["gates", "run", "--stage", "base", "--resume"]
    route = _route(st)
    phase = st["phase"]
    review = st.get("review")
    if route == "full" and (st.get("proof_admission") or {}).get("status") == "pending" and not review:
        authorship = st.get("planning_authorship") or {}
        if authorship.get("report") and authorship.get("obligations"):
            return "run", ["planning", "admit", "--file", authorship["obligations"]["stored_path"]]
        if authorship and not authorship.get("report") and _issued_attempt(st, "planning"):
            return "call", "dispatch-planning"
        return "call", "planning-packet"
    if review is None or phase in WRITING + ("PLANNING", "PSEUDOCODE"):
        if st.get("designer_required") and phase in ("PLANNING", "PSEUDOCODE") and not step.get("pseudocode"):
            if phase == "PLANNING":
                return "run", ["phase", "PSEUDOCODE"]
            return "call", "dispatch-designer"
        nxt = _pending_writers(st)
        if nxt and "phase" in nxt[0]:
            return "run", ["phase", nxt[0]["phase"]]
        if nxt:
            return "call", "dispatch-writers"
        if step.get("corrections"):
            route = step["corrections"][0]
            if _owns_correction(st, _correction_id(st, route), route):
                return "call", "dispatch-correction"
        if any(w["state"] == "ACTIVE" for w in st["writers"].values()):
            return "stop", _done("stopped", "a writer is ACTIVE without a pending dispatch",
                                 "`writer finish --id <id> --outcome success --evidence auto`, then `step`")
        if step.get("corrections"):
            return "call", "dispatch-correction"
        if route == "full" and _behavior_gaps(st):
            return "call", "observe"
        if phase in WRITING + ("PLANNING", "PSEUDOCODE", "VERIFICATION"):
            return "run", ["verify"]
    if phase == "VERIFICATION" and not review:
        return "run", ["verify"]
    if phase == "FINAL_VERIFICATION":
        return "run", ["approved"]
    if phase == "REVIEW" and review:
        return _review_action(st, review)
    return "stop", _done("stopped", "no step-driver route from phase " + str(phase), "`next`")


def _unresolved(gap):
    return "UNRESOLVED" in gap or "unresolved" in gap or "coverage" in gap


def _issued_attempt(st, stage):
    return any(v["stage"] == stage for v in al_inbox.issued(st).values())


def _behavior_gaps(st):
    import al_behavior_observations as Behavior
    return Behavior.behavior_gaps(st)


def _review_action(st, r):
    stage = r.get("stage")
    if r.get("route") == "light":
        if stage == "light":
            return "call", "dispatch-review"
        return _saved_review(st, r)
    if stage in ("fresh", "comparison"):
        return "call", "dispatch-review"
    if stage == "fresh-saved":
        argv = ["review-compare-start", "--plan", st["proof_admission"]["report"]["stored_path"],
                "--approval-source", "the admitted Architect planning report"]
        if st.get("designer_required"):
            argv += ["--pseudocode", st["step"]["pseudocode"]["stored_path"]]
        return "run", argv
    if stage == "comparison-saved":
        return _saved_review(st, r)
    return "stop", _done("stopped", "review " + str(r.get("id")) + " is at stage " + str(stage), "`next`")


def _saved_review(st, r):
    blocking = (st.get("findings") or {}).get("blocking", 0)
    if blocking > 0:
        if st.get("correction_iteration", 0) >= st.get("max_correction_iterations", 0):
            return "stop", _done("stopped", "the review requires changes (" + str(blocking)
                                 + " blocking finding(s)) and the correction budget is spent",
                                 "`stopped --reason TEXT` with the findings")
        return "call", "correction"
    if st.get("review_status") == "CHANGES_REQUIRED":
        return "stop", _done("stopped", "the review requires changes in non-blocking notes only",
                             "`notes-triage --file TRIAGE` (fix, defer or dispute each note), then `step`")
    return "run", ["approved"]


def _summary(st):
    approval = st.get("approval") or {}
    return ("run " + st["run_id"] + " approved on the " + ("light" if approval.get("route") == "light" else "full")
            + " route (review " + str(approval.get("review")) + ", " + str(len(approval.get("evidence") or []))
            + " evidence run(s), " + str(st.get("approved_with_notes", 0)) + " note(s))")


# ---------------------------------------------------------------- internal actions

def _discover(parent, sid, st):
    path = _dir(sid) / "gate-paths.json"
    path.write_text(json.dumps(plan_paths(_plan(st))))
    manifest = _dir(sid) / "gate-manifest.json"
    ok, out, why = run(parent, sid, ["gates", "discover", "--paths-file", str(path), "--output", str(manifest)])
    if not ok:
        return False, ["gates", "discover"], why
    if not _load(sid).get("gate_manifests"):
        ok, out, why = run(parent, sid, ["gates", "plan", "--file", str(manifest)])
        if not ok:
            return False, ["gates", "plan"], why
    _line("gates discovered over " + str(len(plan_paths(_plan(st)))) + " planned path(s)")
    return True, [], ""


def _call(parent, sid, name):
    st = _load(sid)
    if name == "reissue":
        return _reissue(parent, sid, st)
    if name == "unblock":
        return _unblock(parent, sid, st)
    if name == "discover":
        ok, argv, why = _discover(parent, sid, st)
        return None if ok else _refusal(parent, sid, argv, why)
    if name == "discover-amended-scope":
        pending = st["step"]["plan_gate_paths"]
        revision = st["step"]["plan"]["sha256"]
        path = _dir(sid) / ("writer-scope-" + revision + ".json")
        manifests = st.get("gate_manifests", [])
        if not manifests or manifests[-1].get("source") != str(path):
            path.write_text(json.dumps(pending if manifests else plan_paths(_plan(st))))
            argv = ["gates", "discover", "--paths-file", str(path)]
            if manifests:
                argv += ["--extend", "current"]
            ok, _, why = run(parent, sid, argv)
            if not ok:
                return _refusal(parent, sid, argv, why)
        with _edit(sid) as st:
            if st["step"]["plan"]["sha256"] == revision and st.get("gate_manifests", [])[-1].get("source") == str(path):
                st["step"].pop("plan_gate_paths", None)
        _line("gate discovery extended to the amended writer scope")
        return None
    if name == "gates-operational":
        import al_gates as G
        gaps = G.gate_gaps(st, "base")
        return _operational(parent, sid, "the gate plan is not ready: " + "; ".join(gaps),
                            "Resolve the named gates with `gates status`; extend discovery with `gates discover --extend "
                            "current --paths-file <json>` and plan the resolved manifest with `gates plan --file "
                            "<manifest>`.", "`gates status`")
    if name == "planning-packet":
        ok, out, why = run(parent, sid, ["planning", "packet"])
        if not ok:
            return _refusal(parent, sid, ["planning", "packet"], why)
        _line("planning packet issued")
        return _dispatch_planning(parent, sid, out)
    if name == "dispatch-planning":
        ok, out, why = run(parent, sid, ["planning", "packet"])
        if not ok:
            return _refusal(parent, sid, ["planning", "packet"], why)
        return _dispatch_planning(parent, sid, out)
    if name == "dispatch-designer":
        report = st["proof_admission"]["report"]["stored_path"]
        body = ("MODE: DESIGN\nTranslate the admitted plan into implementation-ready pseudocode for the hard part.\n"
                "The admitted Architect planning report: " + report + "\nSPECIFICATION:\n" + st["task"])
        with _edit(sid) as st:
            record = new_dispatch(st, sid, role="al-designer", stage="design", body=body, capture="final-message")
        return _dispatch_stop([record])
    if name == "dispatch-writers":
        return _start_writers(parent, sid, _pending_writers(st))
    if name == "dispatch-correction":
        return _correction_writer(parent, sid, st)
    if name == "observe":
        return _observe(parent, sid, st)
    if name == "correction":
        r = st["review"]
        saved = r.get("light") or r.get("comparison")
        findings = [f for f in A.read_json(saved)["findings"] if f.get("severity") == "BLOCKING"]
        routes = correction_routes(_plan(st), findings, light=_route(st) == "light")
        ok, out, why = run(parent, sid, ["correction", "--route", ",".join(r_["role"] for r_ in routes)])
        if not ok:
            return _refusal(parent, sid, ["correction"], why)
        with _edit(sid) as st:
            st["step"]["cycle"] = st["step"].get("cycle", 0) + 1
            st["step"]["corrections"] = routes
        _line("correction " + str(_load(sid)["correction_iteration"]) + " recorded ("
              + ", ".join(r_["role"] + ": " + ",".join(f["id"] for f in r_["findings"]) for r_ in routes) + ")")
        return None
    if name == "escalated":
        # The light run rerouted to the full route (recorded by `escalate`): a new cycle, and when it
        # landed in CORRECTION the carried blocking findings go to their writers after planning.
        import al_light
        record = st["light"]["escalation"]
        carried = al_light.carried_findings(st)
        with _edit(sid) as st:
            st["step"]["cycle"] = st["step"].get("cycle", 0) + 1
            st["step"]["escalation"] = {"trigger": record["trigger"], "to_phase": record["to_phase"]}
            if record["to_phase"] == "CORRECTION" and carried:
                st["step"]["corrections"] = correction_routes(_plan(st), carried, light=False)
        _line("light route escalated to STANDARD (" + record["trigger"] + "); " + str(len(carried))
              + " carried finding(s)")
        return None
    if name == "forward":
        return _forward(parent, sid, st)
    if name == "dispatch-review":
        return _dispatch_review(parent, sid, st)
    refuse("unknown step action " + name)


def _dispatch_planning(parent, sid, output):
    st = _load(sid)
    import al_proof_json as J
    attempt = J.read(st["planning_authorship"]["attempt"])["attempt_id"]
    existing = [d for d in issued(st) if d.get("packet_attempt") == attempt]
    if existing:
        return _dispatch_stop(existing)
    packet = _dir(sid) / ("planning-" + attempt + ".json")
    packet.write_text(output, encoding="utf-8")
    # Only the native STANDARD route uses the smaller presentation. Canonical output is retained.
    if getattr(parent, "host_dispatch", False) and st.get("classification") == "STANDARD":
        import al_planning_presenter
        reference = A.snapshot_bytes(sid, output.encode(), "canonical-planning-response", str(packet))
        presented = al_planning_presenter.compact(json.loads(output), reference)
        packet = _dir(sid) / ("planning-authoring-" + attempt + ".json")
        packet.write_text(json.dumps(presented, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    body = ("MODE: PLAN\nAL-Architect planning for this run. Your planning packet is " + str(packet)
            + " (the issued packet, its content, authoring view and `report_template`). Read it in full, inspect the "
            "repository, and author the complete architect-planning-report-v1 from the template. "
            "If authoring_instructions are present, follow them; canonical_response retains the original response.")
    with _edit(sid) as st:
        record = new_dispatch(st, sid, role="al-architect", stage="planning", body=body, packet_attempt=attempt,
                              capture="final-message" if getattr(parent, "host_dispatch", False) else None)
    return _dispatch_stop([record])


def _dispatch_review(parent, sid, st):
    r = st["review"]
    stage = {"light": "light", "fresh": "fresh", "comparison": "compare"}[r["stage"]]
    name = "review-" + stage
    for d in issued(st):
        if d["stage"] == name:
            return _dispatch_stop([d])
    packet = _dir(sid) / (r["id"] + "-" + stage + "-packet.json")
    ok, out, why = run(parent, sid, ["review-packet", "--stage", stage, "--output", str(packet)])
    if not ok:
        return _refusal(parent, sid, ["review-packet", "--stage", stage], why)
    _line(stage + " review packet issued for " + r["id"])
    st = _load(sid)
    attempt = A.read_json(st["review"]["attempts"][stage])["attempt_id"]
    # The packet is the whole prompt: a fresh review never sees the plan or earlier findings.
    mode = {"light": "MODE: REVIEW (light: one review that itemises the specification's requirements itself)",
            "fresh": "MODE: REVIEW (fresh: an independent review of the candidate against the specification)",
            "compare": "MODE: REVIEW (comparison: a separate invocation from the fresh review)"}[stage]
    body = (mode + "\nYour review packet is " + str(packet) + ". Inspect only that packet, the artifacts it references and "
            "the repository, and return the complete report its stage requires.")
    packet_hash = st["review"]["packets"][stage]["sha256"]
    if stage != "light":
        body += f" Use {packet_hash} as packet_hash."
    if stage == "compare":
        import al_review_behavior as Behavior
        if Behavior.enabled(st):
            required, optional = Behavior.report_fields(stage)
            body += (" Closed v2 report. Required fields: " + ", ".join(sorted(required))
                     + ". Optional fields: " + ", ".join(sorted(optional)) + ". Omit all other fields.")
    if stage == "light":
        body += (f" Follow the packet's report_contract and use {packet_hash} as packet_hash. "
                 "Return only the fields listed in that contract.")
        body += "\n\n" + _light_guide(st)
    with _edit(sid) as st:
        record = new_dispatch(
            st, sid, role="al-architect", stage=name, body=body, packet_attempt=attempt, fresh=True,
            capture="final-message" if getattr(parent, "host_dispatch", False) else None,
        )
    return _dispatch_stop([record])


def _light_guide(st):
    """The light report's pre-filled skeleton, accepted values and rules (al_light_review.guide)."""
    import al_light_review
    g = al_light_review.guide(st)
    lines = ["## Your report (light-review-authored-v1)", "",
             "Use the issued packet hash. Record hashes only for artifacts you actually inspected. Replace each FILL and add one "
             "requirement row per requirement of the specification.", "",
             "```json", json.dumps(g["skeleton"], indent=1), "```", "",
             "Accepted values:",
             "- criteria (`criterion` of a requirement, `source` of a finding): "
             + (", ".join(g["criterion_ids"]) + " or the full text of:" if g["criterion_ids"] else "the full text of:")]
    lines += ["  - " + c for c in g["criteria"]]
    lines += ["- invariants (finding `source`): " + (", ".join(g["invariants"]) or "none"),
              "- requirement ids: your own (R-01, R-02, ...); a finding's `source` may be one of them",
              "- evidence (passing ledger ids): " + (", ".join(g["passing_evidence"]) or "none yet"),
              "- earlier open blocking findings needing a `prior_resolutions` entry: "
              + (", ".join(g["prior_findings"]) or "none ([])"), "", "Rules:"]
    lines += ["- " + rule for rule in g["rules"]]
    return "\n".join(lines)


def _test_path():
    import al_light
    return al_light.TEST_PATH


def finding_label(finding):
    """`tests` or `core`: the finding's own label when it has one, else its locations; unlabeled is core."""
    labels = finding.get("labels") or finding.get("label") or []
    labels = [labels] if isinstance(labels, str) else list(labels)
    if "tests" in labels and "core" not in labels:
        return "tests"
    if labels:
        return "core"
    paths = [str(loc).rsplit(":", 1)[0] for loc in finding.get("locations") or [] if isinstance(loc, str)]
    return "tests" if paths and all(_test_path().search(p) for p in paths) else "core"


def correction_routes(plan, findings, *, light):
    """[{'role', 'files', 'findings'}]: core findings to the Engineer, tests findings to the Builder.

    The roles and files come from the writer plan: a label whose role the plan lacks goes to the
    plan's other writer role; the light route has its one writer. Engineer first."""
    roles = {}
    for w in plan["writers"]:
        roles.setdefault(w["role"], []).extend(f for f in w["files"] if f not in roles.get(w["role"], []))
    first = plan["writers"][0]["role"]
    groups = {}
    for finding in findings:
        role = first if light else ("al-builder" if finding_label(finding) == "tests" else "al-engineer")
        if role not in roles:
            role = next(r for r in ("al-engineer", "al-builder") if r in roles)
        groups.setdefault(role, []).append({k: finding[k] for k in ("id", "source", "description", "locations")
                                            if k in finding})
    if not groups:
        groups[first] = []
    return [{"role": role, "files": roles[role], "findings": groups[role]}
            for role in ("al-engineer", "al-builder") if role in groups]


def _correction_id(st, route):
    return "corr" + str(st["correction_iteration"]) + "-" + route["role"].split("-", 1)[1]


def _correction_origin(st, route):
    return {"iteration": st["correction_iteration"], "cycle": st["step"].get("cycle", 0),
            "route_sha256": A.digest(json.dumps(route, sort_keys=True).encode())}


def _owns_correction(st, wid, route):
    """Only the protected start of this exact correction can resume without a second admission."""
    import al_parallel
    owner = st["writers"].get(wid, {})
    return (st.get("status") == "RUNNING" and st.get("phase") == "CORRECTION"
            and owner.get("state") == "ACTIVE" and owner.get("phase") == "CORRECTION"
            and owner.get("role") == route["role"]
            and owner.get("files") == al_parallel.parse_paths(",".join(route["files"]))
            and owner.get("step_correction_origin") == _correction_origin(st, route))


def _finding_line(finding):
    # Report locations may be repository paths or a complete evidence reference with an explanation.
    locations = [loc if isinstance(loc, str) else json.dumps(loc, sort_keys=True, ensure_ascii=False)
                 for loc in finding.get("locations", [])]
    line = "- " + finding["id"] + ": " + finding["description"]
    return line + (" (" + ", ".join(locations) + ")" if locations else "")


def _correction_writer(parent, sid, st):
    """The next correction route: a writer with the plan's files for that role, given its findings."""
    route = st["step"]["corrections"][0]
    wid = _correction_id(st, route)
    entry = {"id": wid, "role": route["role"], "files": route["files"],
             "task": "Fix the blocking review findings routed to you.", "group": 0, "finalization": False}
    text = "BLOCKING REVIEW FINDINGS to fix:\n" + "\n".join(_finding_line(f) for f in route["findings"])
    return _start_writers(parent, sid, [entry], extra=text, resume=_warm(st, route["role"]), correction=route)


def _observe(parent, sid, st):
    """Bind each writer draft of this cycle to its evidence area's passing runs and record it."""
    import al_behavior_observations as Behavior
    cycle = st["step"].get("cycle", 0)
    drafts, last = {}, None
    for did, entry in sorted(st["step"].get("results", {}).items(), key=lambda kv: int(kv[0][1:])):
        if entry.get("cycle", 0) != cycle:
            continue
        last = did
        for draft in A.read_json(entry["artifact"]).get("observations") or []:
            drafts[draft["obligation_id"] + "/" + draft["scenario_id"]] = draft
    packet = Behavior.behavior_packet(st)
    missing = [g.split(": ", 1)[1] for g in packet["gaps"] if g.startswith("missing current behavior scenario: ")]
    if not missing:
        return _done("stopped", "behaviour observations cannot be recorded: " + "; ".join(packet["gaps"]),
                     "`behavior packet`, then `recovery next`")
    absent = [key for key in missing if key not in drafts]
    if absent:
        return _missing_drafts(parent, sid, st, last, ["no observation draft for scenario " + key for key in absent])
    plan = L.ledger(st)["plan"]
    for area in sorted({area for k in missing for area in _evidence_areas(drafts[k])}):
        if area not in plan:
            return _missing_drafts(parent, sid, st, last, ["evidence_area " + area + " is not a planned check"])
        if L.planned_verdict(st, area, plan[area])[1] != "VALID":
            ok, out, why = run(parent, sid, ["evidence", "run", "--area", area])
            if not ok:
                return _missing_drafts(parent, sid, _load(sid), last, ["the evidence area " + area + " did not pass: "
                                                                       + why.replace("al_state: ", "")])
    st = _load(sid)
    packet = Behavior.behavior_packet(st)
    plan = L.ledger(st)["plan"]
    artifact = packet["obligations"]
    batch = []
    for key in missing:
        draft = {k: v for k, v in drafts[key].items() if k != "evidence_area"}
        evidence_ids = []
        for area in _evidence_areas(drafts[key]):
            if area not in plan:
                return _missing_drafts(parent, sid, st, last, ["the evidence area " + area + " was retired"])
            entry, verdict, _ = L.planned_verdict(st, area, plan[area])
            if verdict != "VALID":
                return _missing_drafts(parent, sid, st, last, ["the evidence area " + area + " is no longer current"])
            evidence_ids.append(entry["id"])
        batch.append({**draft, "schema_version": 1, "kind": "behavior-observation-v1",
                      "obligation_revision": {"artifact": artifact["artifact"], "revision": artifact["content"]["revision"]},
                      "evidence_ids": evidence_ids,
                      "binding": {"repository_identity": st["identity"], "session_id": st["session_id"],
                                  "run_id": st["run_id"], "verification_authority_hash": packet["verification_authority"]["hash"],
                                  "document_hash": packet["document_hash"], "candidate_fingerprint": packet["candidate_fingerprint"],
                                  "input_bindings": [packet["verification_authority"]["artifact"], artifact["artifact"]]},
                      "artifact_refs": draft.get("artifact_refs", []), "limitations": draft.get("limitations", [])})
    path = _dir(sid) / ("observations-cycle" + str(cycle) + ".json")
    path.write_text(json.dumps({"observations": batch}))
    ok, out, why = run(parent, sid, ["behavior", "observe", "--file", str(path)])
    if not ok:
        return _missing_drafts(parent, sid, _load(sid), last, ["behavior observe refused the drafts: " + why.replace("al_state: ", "")])
    _line(str(len(batch)) + " behaviour observation(s) recorded with their passing evidence")
    return None


def _missing_drafts(parent, sid, st, last, problems):
    if last is None:
        # A new cycle with no result yet (an escalated light run): the latest writer drafts them.
        results = sorted(st["step"].get("results", {}), key=lambda k: int(k[1:]))
        last = results[-1] if results else None
    if last is None:
        return _done("stopped", "behaviour observations are missing and no writer result supplies drafts: "
                     + "; ".join(problems), "`behavior packet`, then `behavior observe --file FILE`")
    d = _find(st, last)
    templates = [_draft_template(g, sc) for g, _, sc in _scenarios(st)]
    with _edit(sid) as st:
        old = _find(st, d["id"])
        body = ("Your result is recorded, but AL cannot record the behaviour observations:\n"
                + "\n".join("- " + p for p in problems)
                + "\nReturn a complete " + RESULT_KIND + " for writer " + old["writer"] + " whose `observations` cover "
                "these scenarios (files and tests as before; do not change files now). Your original instructions "
                "are in " + old["prompt"] + ". Observation templates (replace every FILL):\n```json\n"
                + json.dumps(templates, indent=1) + "\n```")
        record = new_dispatch(st, sid, role=old["role"], stage="observations", body=body, writer=old["writer"],
                              resume=old.get("agent_id"), parent=old["id"])
    return _dispatch_stop([record])


def _repair_answer(question, st):
    context = question.get("context") or ""
    if not context.startswith("repair-design:"):
        return False
    writer = _find(st, context.removeprefix("repair-design:"))
    return bool(writer and writer.get("repair_proposal"))


def _forward(parent, sid, st):
    """An owner answer goes back to the agent still working on its dispatch (warm), never to a new one."""
    import al_comms
    answered = [q for q in al_comms.unforwarded(st) if not _repair_answer(q, st)]
    pending = issued(st)
    records = []
    for q in answered:
        target = next((d for d in pending if d["role"] == q.get("role")), pending[0])
        if any(r.get("parent") == target["id"] for r in records):
            continue
        with _edit(sid) as st2:
            old = _find(st2, target["id"])
            old["status"] = "superseded"
            texts = "; ".join(x["question"] + " -> " + x["answer"] for x in answered
                              if x.get("role") in (None, old["role"]))
            record = new_dispatch(st2, sid, role=old["role"], stage=old["stage"], writer=old.get("writer"),
                                  body="The owner answered: " + texts + "\nContinue the same work and deliver your "
                                  "complete result. Your original instructions remain in " + old["prompt"] + ".",
                                  packet_attempt=old.get("packet_attempt"), resume=q.get("agent") or old.get("agent_id") or old.get("resume"),
                                  parent=old["id"], cycle=old.get("cycle"), fresh=old.get("fresh"))
            record["resume_dispatch"] = old["id"]
        records.append(record)
    for q in answered:
        run(parent, sid, ["ask", "--forwarded", q["id"]])
    return _dispatch_stop(records)


def _reissue(parent, sid, st):
    """Pending dispatches: consume a result an agent stored in the inbox, else re-emit them."""
    pending = issued(st)
    # A fresh or comparison result waits for `step --dispatch ID --agent-id ID`: independence is checked.
    stored = [d for d in pending if al_inbox.stored(st, d["attempt"]) and d["stage"] not in INDEPENDENT]
    if stored and not getattr(parent, "host_dispatch", False):
        return "consume", stored[0]["id"]
    stop = _dispatch_stop(pending)
    if getattr(parent, "host_dispatch", False):
        for dispatch in stop["dispatches"]:
            if any(d["id"] == dispatch["id"] for d in stored):
                if not dispatch.get("requires_supervision"):
                    dispatch["stored_inbox"] = True
                dispatch["requires_supervision"] = True
    return stop


def _unblock(parent, sid, st):
    """A blocked writer dispatch continues once its question is answered or its operational task is done."""
    for d in _dispatches(st):
        if d["status"] != "blocked":
            continue
        with _edit(sid) as st2:
            old = _find(st2, d["id"])
            old["status"] = "superseded"
            answered = [q for q in st2.get("agent_questions", []) if q["state"] == "answered" and not q.get("forwarded")]
            answered = [q for q in answered if not _repair_answer(q, st2) or q["context"] == "repair-design:" + old["id"]]
            body = "Continue your work and deliver a complete new result."
            if old.get("repair_proposal"):
                body = (old["repair_proposal"] + "\nUse the reviewed decision within existing scope and owned paths. "
                        "An outstanding change to scope or ownership requires the usual authorization.\n" + body)
            if answered:
                body = ("The owner answered: " + "; ".join(q["question"] + " -> " + q["answer"] for q in answered)
                        + "\n" + body)
            record = new_dispatch(st2, sid, role=old["role"], stage=old["stage"], body=body + "\nYour original "
                                  "instructions remain in " + old["prompt"] + ".", writer=old.get("writer"),
                                  resume=old.get("agent_id"), parent=old["id"], cycle=old.get("cycle"))
            if old.get("repair_proposal"):
                record["repair_proposal"] = old["repair_proposal"]
        for q in answered:
            run(parent, sid, ["ask", "--forwarded", q["id"]])
        return _dispatch_stop([record])
    return None


def _operational(parent, sid, problem, task, recovery):
    """An operational refusal goes to an AL-Builder dispatch; never an owner question."""
    with _edit(sid) as st:
        for d in issued(st):
            if d["stage"] == "operational":
                return _dispatch_stop([d])
        body = ("OPERATIONAL TASK (no product code): " + problem + "\n" + task + "\nRun the AL commands you need "
                "through the launcher command below. Return " + json.dumps({"kind": OPERATIONAL_KIND, "done": True,
                                                                             "notes": "what you did"})
                + "; done false when it cannot be done here, with why.")
        record = new_dispatch(st, sid, role="al-builder", stage="operational", body=body)
        record["recovery"] = recovery
    return _dispatch_stop([record])


OPERATIONAL = (
    (("reconcile interrupted check", "is unresolved", "check-reconcile"),
     "Reconcile the interrupted check: inspect it, then `check-reconcile --id <id> --reason TEXT --artifact PATH`."),
    (("No module named", "command not found", "ModuleNotFoundError", "INFRA", "not installed"),
     "Install the locked dependencies the checks need (the lockfile's frozen install), without changing the lockfile."),
    (("coverage", "gates discover --extend", "new touched unit", "UNRESOLVED"),
     "Extend gate discovery for the change: `gates discover --extend current --paths-file <json>`, then "
     "`gates plan --file <manifest>` with each unresolved gate resolved from its sourced rule."),
)


def _refusal(parent, sid, argv, why):
    """Map a refusal to a writer fix, a Builder operational dispatch, or DONE stopped (never a blind retry)."""
    text = why.replace("al_state: ", "")
    resolve = None
    if "\nresolve with: " in text:
        text, resolve = text.split("\nresolve with: ", 1)
    st = _load(sid)
    head = argv[0] if argv else ""
    if argv[:2] == ["gates", "run"] and "--stage" in argv and why == "exit 1":
        import al_gates
        stage = argv[argv.index("--stage") + 1]
        requested = argv[argv.index("--id") + 1] if "--id" in argv else None
        handbacks = [gap for gap in al_gates.gate_gaps(st, stage) if " requires setup qualification (" in gap
                     and (requested is None or gap.startswith(f"{stage} gate {requested} requires setup qualification ("))]
        if handbacks:
            return _done("stopped", handbacks[0], "`gates status` lists all blocked gates and their evidence")
    if "shared-state check overlap " in text or "wait for active check " in text:
        return _done("stopped", text, resolve or "Wait for the competing check to finish, then rerun `step`.")
    if head == "verify" and " requires setup qualification (" in text:
        return _done("stopped", text, resolve or "`gates status`")
    if head == "verify" and "evidence did not pass" in text and "affected-by" not in text.lower():
        failing = re.findall(r"evidence did not pass: (.*)", text)
        areas = [a.strip() for a in (failing[0] if failing else "").split(",") if a.strip()]
        writer = _owner_of(st, areas)
        if writer:
            return _fix_writer(parent, sid, writer, [text] + [a + _tail(sid, a) for a in areas])
    if head == "verify" and "candidate gates not ready" in text and "coverage" not in text and "manifest" not in text:
        writer = _owner_of(st, [])
        if writer:
            return _fix_writer(parent, sid, writer, [text])
    for needles, task in OPERATIONAL:
        if any(n in text for n in needles):
            return _operational(parent, sid, text, task, resolve or "`recovery next`")
    return _done("stopped", "`" + shlex.join(argv) + "` refused: " + text, resolve or "`recovery next`")


def _owner_of(st, areas):
    """The step writer whose result planned one of `areas` (or the last writer), for a fix dispatch."""
    owner = None
    for did, entry in sorted(st["step"].get("results", {}).items(), key=lambda kv: int(kv[0][1:])):
        value = A.read_json(entry["artifact"])
        planned = {t["area"] for t in value.get("tests") or []}
        if not areas or planned & set(areas):
            owner = entry["writer"]
    if owner is None:
        return None
    return _writer_entry(st, owner)


# ---------------------------------------------------------------- the command

def advance(parent, sid):
    last = None
    for _ in range(MAX_ACTIONS):
        st = _load(sid)
        kind, value = decide(st)
        if kind == "stop":
            return value
        if kind == "run":
            if value == last:
                return _done("stopped", "`" + shlex.join(value) + "` made no progress", "`next`")
            last = value
            ok, out, why = run(parent, sid, value)
            if not ok:
                if value[0] == "approved":
                    return _done("stopped", "approval refused: " + why.replace("al_state: ", ""), "`recovery next`")
                stop = _refusal(parent, sid, value, why)
                if stop:
                    return stop
                continue
            _line(_summary_line(value, out))
            continue
        result = _call(parent, sid, value)
        if isinstance(result, tuple) and result[0] == "consume":
            stop = consume(parent, sid, _Args(dispatch=result[1]))
            if stop:
                return stop
            continue
        if result:
            return result
        last = None
    return _done("stopped", "the step driver reached its action bound without a stop", "`next`")


def _summary_line(argv, out):
    text = " ".join(argv[:2]) if argv[0] in {"gates", "planning", "phase", "evidence"} else argv[0]
    first = next((line for line in out.splitlines() if line.startswith("AL · ")), "")
    return text + " done" + (" · " + first[5:][:120] if first else "")


class _Args:
    def __init__(self, dispatch=None, result=None, agent_id=None):
        self.dispatch, self.result, self.agent_id = dispatch, result, agent_id


def answer(parent, sid, text):
    import al_comms
    st = _load(sid)
    questions = [q for q in al_comms.open_questions(st) if q["kind"] == "blocking"]
    if not questions:
        refuse("no owner question is open; `step` shows the current stop")
    ok, out, why = run(parent, sid, ["ask", "--answer", questions[0]["id"], "--text", text])
    if not ok:
        refuse(why.replace("al_state: ", ""))
    _line("answer to " + questions[0]["id"] + " recorded")


def _resume_writer(parent, sid, identifier):
    """Refresh prerequisites on the protected run before a new host resumes an issued writer."""
    from al_writer_handoff import restart_checkpoint
    st = _load(sid)
    dispatch = _find(st, identifier) if st.get("step") else None
    if (st["status"] != "RUNNING" or st.get("classification") != "STANDARD" or not dispatch
            or dispatch["stage"] != "writer" or dispatch["status"] != "issued"):
        refuse("resume requires the issued STANDARD writer dispatch")
    writer = st["writers"][dispatch["writer"]]
    if writer["state"] != "ACTIVE":
        refuse("resume requires active writer ownership")
    text, gate = restart_checkpoint(st, sid, writer["files"])
    print(text)
    if gate is None:
        refuse("no current verified setup is available; inspect protected gate status before resume")
    before = {row["evidence"] for row in st["gate_runs"]}
    ok, _, reason = run(parent, sid, ["gates", "run", "--stage", "base", "--id", gate, "--no-cache", "--writer-checkpoint", identifier])
    if not ok:
        refuse("restart smoke failed: " + reason)
    # Other protected commands can finish a writer or change its scope while
    # the isolated smoke runs. Take a consistent final ownership/evidence view.
    with al_store.locked(sid):
        current = al_store.load(sid)
        active = current.get("writers", {}).get(dispatch["writer"])
        pending = _find(current, identifier) if current.get("step") else None
        if (current["run_id"] != st["run_id"] or current["status"] != "RUNNING"
                or current["phase"] != st["phase"] or pending != dispatch
                or current["task_package"] != st["task_package"]
                or not active or active["state"] != "ACTIVE"
                or active["role"] != writer["role"] or active["files"] != writer["files"]):
            refuse("writer ownership or dispatch changed during smoke verification")
        from al_gates import manifest
        from al_writer_handoff import checkpoint_rules
        checkpoint_rules(current, identifier, manifest(current))
        refreshed, checked = restart_checkpoint(current, sid, active["files"])
        ran = any(row["stage"] == "base" and row["gate"] == gate and row["evidence"] not in before
                  for row in current.get("gate_runs", []))
        if not ran or checked != gate:
            refuse("restart inputs changed during smoke verification")
        print(refreshed)


def _baseline_for(parent, sid, dispatch_id):
    """Run only base verification; the regular step driver owns planning and any recovery."""
    st = _load(sid)
    pending = issued(st) if st.get("step") else []
    if (st["status"] != "RUNNING" or st.get("classification") != "STANDARD"
            or (st.get("proof_admission") or {}).get("status") != "pending"
            or not any(d["id"] == dispatch_id and d["stage"] == "planning"
                       and d.get("parallel_step") == ["step", "--baseline-for", dispatch_id]
                       for d in pending)):
        refuse("baseline operation requires its outstanding STANDARD planning dispatch")
    if not st.get("gate_manifests"):
        ok, argv, why = _discover(parent, sid, st)
        if not ok:
            refuse(shlex.join(argv) + " refused: " + why)
    argv = ["gates", "run", "--stage", "base", "--resume"]
    ok, output, why = run(parent, sid, argv)
    # This is the original gate report, including unverified and blocked obligations.
    print(output.rstrip())
    if not ok:
        refuse("baseline verification incomplete: " + why)


def cmd_step(a, sid):
    # The per-command state locks are intentionally released during a check. Serialize
    # step drivers separately so two hosts cannot both discover and replace a manifest.
    path = _dir(sid) / "driver.lock"
    fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            refuse("another step operation is running; join it and retry this step")
        from al_repository_capture import CaptureDrift
        try:
            _step_locked(a, sid)
        except CaptureDrift as exc:
            retry = "resume this run with step"
            if getattr(a, "resume_writer", None) or getattr(a, "baseline_for", None):
                retry = "retry this operation with the same arguments"
            elif a.start and not _load(sid).get("step"):
                retry = "retry step --start with the original arguments"
            _emit(_done("stopped", str(exc), "Wait for concurrent source writes to finish, then " + retry + "."))


def _step_locked(a, sid):
    if getattr(a, "resume_writer", None):
        if a.start or a.baseline_for or a.answer is not None or a.result or a.dispatch or a.agent_id or a.writer_plan:
            refuse("--resume-writer runs separately from launch, answers and delivery")
        _resume_writer(a, sid, a.resume_writer)
        return
    if a.baseline_for:
        if a.start or a.answer is not None or a.result or a.dispatch or a.agent_id or a.writer_plan:
            refuse("--baseline-for runs independently of start, answers, results and plan changes")
        _baseline_for(a, sid, a.baseline_for)
        return
    if a.start:
        cmd_start(a, sid, a)
    else:
        if a.writer_plan:
            amend_writer_plan(sid, a)
        if a.answer is not None:
            answer(a, sid, a.answer)
        elif a.result or a.dispatch or a.agent_id:
            st = _load(sid)
            if not st.get("step"):
                refuse("this run has no step record; `step --start ...` first")
            if getattr(a, "host_dispatch", False) and a.dispatch and a.agent_id and not a.result:
                import al_comms
                target = _target(st, a)
                if (target["stage"] == "writer" and not target.get("delivery")
                        and not al_inbox.stored(st, target["attempt"])
                        and any(q["kind"] == "blocking" for q in al_comms.open_questions(st))):
                    with _edit(sid) as current:
                        _find(current, target["id"])["agent_id"] = a.agent_id
                    _emit(advance(a, sid))
                    return
            stop = consume(a, sid, a)
            if stop:
                _emit(stop)
                return
        elif not _load(sid).get("step"):
            refuse("this run has no step record; `step --start --package-file F --spec-status S --route light|full "
                   "--writer-plan PLAN --reason TEXT` first")
    _emit(advance(a, sid))


def register(sub):
    p = sub.add_parser("step", help="advance the run through every judgment-free action to the next DISPATCH, INPUT "
                                    "or DONE stop (the default loop for direct /al runs)")
    p.add_argument("--start", action="store_true", help="record the session's judgments once: package, spec status, "
                                                         "classification, route and writer plan")
    p.add_argument("--package-file")
    p.add_argument("--spec-status", choices=["SPEC_READY", "SPEC_BLOCKED"])
    p.add_argument("--spec-reason", default="")
    p.add_argument("--route", choices=["light", "full"])
    p.add_argument("--classification", choices=["SMALL", "STANDARD", "COMPLEX"])
    p.add_argument("--hard-part", action="append")
    p.add_argument("--designer", choices=["yes", "no"])
    p.add_argument("--reason")
    p.add_argument("--owner", action="store_true")
    p.add_argument("--writer-plan")
    p.add_argument("--assessment-file", help="source-bound risk assessment for step --start")
    p.add_argument("--result", help="the dispatched agent's result file")
    p.add_argument("--dispatch", help="the dispatch the result is for (several may be pending)")
    p.add_argument("--agent-id", help="the agent id the host returned for the dispatch")
    p.add_argument("--answer", help="the owner's answer to the open INPUT question")
    p.add_argument("--resume-writer", metavar="DISPATCH", help="refresh the active writer checkpoint and recheck its verified base setup")
    p.add_argument("--baseline-for", metavar="DISPATCH", help="run resumable base checks alongside this STANDARD planning dispatch")
    p.add_argument("--host-dispatch", action="store_true",
                   help="require an explicit native delivery for pending inbox results")
    p.set_defaults(fn=cmd_step)
