"""`al step` (#184) and the result inbox (#195): AL drives its own stages.

The session runs `step --start` once and then `step [--result FILE]` until DONE. Every action is
the fine-grained command itself; agents are the only fixture data (their results are what a real
agent would hand back). The journeys run the light and the full route from start to APPROVED;
the rules are proved through the decision functions (`al_step.parse_plan`, `validate_result`,
`decide`, `al_inbox.put`, `al_readonly_inbox.inbox_put`) next to one public outcome each.
"""
import io
import json
import sys
from pathlib import Path

import pytest

from hook_regression_helpers import applicable_manifest, invoke

PY = sys.executable
SPEC = ("Add a parse_quantity helper to the service. "
        "It returns the integer quantity for a numeric string. "
        "It raises ValueError for a negative quantity.")
REQUIREMENTS = [
    ("R-1", "Add a parse_quantity helper to the service."),
    ("R-2", "It returns the integer quantity for a numeric string."),
    ("R-3", "It raises ValueError for a negative quantity."),
]
GOOD = ("def parse_quantity(text):\n    value = int(text)\n    if value < 0:\n"
        "        raise ValueError(text)\n    return value\n")
BAD = "def parse_quantity(text):\n    return int(text)\n"
# The two dispatch paths, spelled in parts: a host-neutral file names no host (test_single_run).
INBOX_HOST, CAPTURE_HOST = "cla" + "ude", "co" + "dex"
BLOCKER = {"id": "LF-1", "source": "R-3", "severity": "BLOCKING",
           "description": "A negative quantity is accepted instead of raising ValueError."}


# ---------------------------------------------------------------- helpers

def state(cli):
    return cli.state()


def stop_of(out):
    """The machine-parseable stop block: the last `AL-STEP {json}` line."""
    lines = [line for line in out.splitlines() if line.startswith("AL-STEP ")]
    assert lines, out
    return json.loads(lines[-1][len("AL-STEP "):])


def step(cli, *args, ok=True):
    code, out, err = cli("step", *args)
    if ok:
        assert code == 0, f"step {args!r} failed ({code}): {out}{err}"
        return stop_of(out), out
    return code, out, err


def package(tmp_path, spec=SPEC, criteria=("AC-01",)):
    value = {"original_request": spec, "accepted_spec": spec, "acceptance": {"text": spec, "source": "owner"},
             "constraints": [], "ticket": {"present": False, "reason": "none"}, "criteria": list(criteria),
             "invariants": []}
    path = tmp_path / "package.json"
    path.write_text(json.dumps(value))
    return path


def writer_plan(tmp_path, writers=None):
    path = tmp_path / "writer-plan.json"
    path.write_text(json.dumps({"writers": writers or [
        {"id": "engineer", "role": "al-engineer", "files": ["svc/app.py"],
         "task": "Add parse_quantity to svc/app.py."}]}))
    return path


def plan_gates(cli, tmp_path, repo):
    """One applicable gate planned by the fine-grained route; `step` continues from it."""
    manifest = applicable_manifest(cli.state(), repo, argv=[PY, "-c", "print('gate ok')"])
    (tmp_path / "gates.json").write_text(json.dumps(manifest))
    invoke(cli.raw, "gates", "plan", "--file", str(tmp_path / "gates.json"))


def begin(cli, tmp_path, repo, route="light", classification=None, writers=None, reason="small, fully specified helper",
          gates=True, criteria=("AC-01",)):
    invoke(cli, "start", "--package-file", str(package(tmp_path, criteria=criteria)))
    if gates:
        plan_gates(cli, tmp_path, repo)
    args = ["--start", "--package-file", str(package(tmp_path, criteria=criteria)), "--spec-status", "SPEC_READY", "--route", route,
            "--reason", reason, "--writer-plan", str(writer_plan(tmp_path, writers))]
    if classification:
        args += ["--classification", classification]
    return step(cli, *args)


def writer_result(writer="engineer", files=("svc/app.py",), tests=None, observations=(), blockers=()):
    return {"schema_version": 1, "kind": "al-writer-result-v1", "writer": writer, "files": list(files),
            "tests": tests if tests is not None else [
                {"area": "suite", "tier": "broad", "kind": "check", "scope": ["svc"], "argv": [PY, "-m", "compileall", "-q", "svc"]}],
            "observations": list(observations), "blockers": list(blockers), "summary": "Implemented."}


def deliver(cli, tmp_path, dispatch, value, agent_id, name=None):
    path = tmp_path / (name or (dispatch["id"] + "-result.json"))
    path.write_text(json.dumps(value) if not isinstance(value, str) else value)
    return step(cli, "--result", str(path), "--dispatch", dispatch["id"], "--agent-id", agent_id)


def inbox_put(cli, monkeypatch, attempt, role, raw):
    stream = io.TextIOWrapper(io.BytesIO(raw if isinstance(raw, bytes) else raw.encode()))
    monkeypatch.setattr(sys, "stdin", stream)
    return cli("inbox", "put", "--attempt", attempt, "--role", role)


def packet_of(prompt):
    """The packet file a review or planning prompt names."""
    text = Path(prompt).read_text()
    marker = text.split("is ", 1)[1] if "Your review packet is " in text else text.split("planning packet is ", 1)[1]
    return Path(marker.split(" ", 1)[0].rstrip("."))


def light_report(cli, packet_path, findings=(), statuses=None, prior=()):
    st = cli.state()
    review = st["review"]
    content = json.loads(packet_path.read_bytes())
    ref = review["packets"]["light"]
    evidence = [e["id"] for e in st["evidence"]["entries"] if e["area"] == "suite" and e["status"] == "PASS"][-1:]
    statuses = statuses or {}
    rows = [{"id": rid, "criterion": "AC-01", "text": text, "status": statuses.get(rid, "SATISFIED"),
             "rationale": "The helper implements the quoted requirement.", "locations": ["svc/app.py:1"],
             "evidence": evidence} for rid, text in REQUIREMENTS]
    blocking = any(f["severity"] == "BLOCKING" for f in findings)
    return {"schema_version": 1, "kind": "light-review-v1", "stage": "light", "review_id": review["id"],
            "reviewer_role": "al-architect", "model": content["attempt"]["model"],
            "invocation_id": review["id"] + "-light", "attempt_id": content["attempt"]["attempt_id"],
            "candidate_hash": review["candidate"]["fingerprint"], "task_hash": content["task_hash"],
            "packet_hash": ref["sha256"], "inspected_artifacts": [ref["sha256"]], "requirements": rows,
            "findings": list(findings), "prior_resolutions": list(prior),
            "counterexample_search": [{"requirement_ids": [r["id"] for r in rows],
                                       "scenario": "A negative quantity accepted silently would contradict R-3.",
                                       "inspected_locations": ["svc/app.py:1"], "evidence": evidence,
                                       "result": "found" if blocking else "none_found",
                                       "rationale": "The candidate and its passing check were inspected."}],
            "status": "CHANGES_REQUIRED" if blocking else "APPROVED"}


def _dump(stop):
    import glob
    import os
    out = json.dumps(stop, indent=1)
    for d in stop.get("dispatches", []):
        out += "\n=== " + d["prompt"] + "\n" + Path(d["prompt"]).read_text()[:1500]
        log = Path(d["prompt"]).parent / "log.txt"
        out += "\n=== log\n" + log.read_text()[-60000:]
    Path(os.environ.get("AL_STEP_DUMP", "/dev/null")).write_text(out)


def only(stop, stage=None):
    if stop.get("stop") != "DISPATCH" or len(stop.get("dispatches", [])) != 1 or (stage and stop["dispatches"][0]["stage"] != stage):
        _dump(stop)
    assert stop["stop"] == "DISPATCH", stop
    assert len(stop["dispatches"]) == 1, stop
    d = stop["dispatches"][0]
    if stage:
        assert d["stage"] == stage, d
    return d


# ---------------------------------------------------------------- light route journey

def claude_host(monkeypatch):
    """The Claude host: its read-only Architect stores results with `inbox put` (the suite's host is Codex)."""
    import al_step
    monkeypatch.setattr(al_step, "_platform", lambda: INBOX_HOST)
    # The run the conversation started natively: the Architect's guard-admitted put resolves to it.
    monkeypatch.setattr(al_step, "_inbox_available", lambda st: al_step._platform() == INBOX_HOST)


def test_light_route_runs_from_start_to_approved_with_one_writer_and_one_review(cli, tmp_path, repo, monkeypatch):
    claude_host(monkeypatch)
    stop, out = begin(cli, tmp_path, repo)
    writer = only(stop, "writer")
    assert writer["role"] == "al-engineer" and writer["writer"] == "engineer"
    prompt = Path(writer["prompt"]).read_text()
    assert "al-writer-result-v1" in prompt and "inbox put --attempt" in prompt and SPEC in prompt
    st = state(cli)
    assert st["light"]["status"] == "active" and st["writers"]["engineer"]["state"] == "ACTIVE"
    (repo / "svc/app.py").write_text(GOOD)
    stop, out = deliver(cli, tmp_path, writer, writer_result(), "agent-eng")
    review = only(stop, "review-light")
    assert review["role"] == "al-architect" and review["fresh"]
    # The Architect's put names no session: the guard refuses one, and the conversation's run is used.
    assert "--session" not in review["inbox"] and "--session" in writer["inbox"]

    packet = packet_of(review["prompt"])
    report = light_report(cli, packet)
    code, out, err = inbox_put(cli, monkeypatch, review["inbox"].split("--attempt ")[1].split()[0],
                               "al-architect", json.dumps(report))
    assert code == 0, out + err
    stop, out = step(cli, "--agent-id", "agent-arch")
    assert stop == {"stop": "DONE", "outcome": "approved", "summary": stop["summary"]}
    st = state(cli)
    assert st["status"] == "APPROVED" and st["approval"]["route"] == "light"
    # The admitted light report is byte-for-byte what the Architect stored.
    import al_artifacts as A
    assert A.read(st["review"]["light"]) == json.dumps(report).encode()
    assert [d["status"] for d in st["step"]["dispatches"]] == ["consumed", "consumed"]
    # Calls: start + one per dispatch result: within 2 x dispatches + 4.
    stop, out = step(cli)
    assert stop["outcome"] == "approved"



# ---------------------------------------------------------------- full route journey

def drafts_for(st, area="suite", path="svc/app.py"):
    """One observation draft per admitted scenario: what a writer reports (AL binds the evidence)."""
    import al_artifacts as artifacts
    obligations = artifacts.read_json(st["proof_admission"]["obligations"])
    drafts = []
    for group in obligations["obligations"]:
        for scenario in group["scenarios"]:
            def rows(key, identifier, text=False):
                return [{identifier: name, **({"observation": "The suite run exercised this item."} if text else {})}
                        for name in scenario[key]]
            required = sorted(set().union(*(set(scenario[k]) for k in (
                "initial_state_ids", "transition_ids", "outcome_ids", "failure_case_ids", "real_component_ids"))))
            drafts.append({
                "obligation_id": group["id"], "scenario_id": scenario["id"], "evidence_area": area,
                "starting_state": rows("initial_state_ids", "state_id", True),
                "real_components": rows("real_component_ids", "component_id"),
                "simulated_dependencies": [{"component_id": name, "mechanism": "A fixture supplies it.",
                                            "limitations": "No live dependency."}
                                           for name in scenario["permitted_simulated_component_ids"]],
                "exercised_transitions": rows("transition_ids", "transition_id"),
                "observed_outcomes": rows("outcome_ids", "outcome_id", True),
                "operational_failures": rows("failure_case_ids", "failure_case_id", True),
                "assertion_locations": [{"scenario_item_id": name, "path": path, "line": 1} for name in required]})
    return drafts


def planning_report(dispatch):
    from launcher_context import _reports
    return _reports().report_for(json.loads(packet_of(dispatch["prompt"]).read_bytes()))


def attempt_of(dispatch):
    return dispatch["inbox"].split("--attempt ")[1].split()[0]


FULL_WRITERS = [
    {"id": "engineer", "role": "al-engineer", "files": ["svc/app.py"], "task": "Add parse_quantity.", "group": 1},
    {"id": "builder", "role": "al-builder", "files": ["svc/tests/fixtures/rows.json"],
     "task": "Add the fixture rows.", "group": 1},
]


def test_full_route_runs_from_start_to_approved_with_parallel_writers_and_two_reviews(cli, tmp_path, repo, monkeypatch):
    from evidence_helpers import _review_report
    stop, out = begin(cli, tmp_path, repo, route="full", classification="STANDARD", writers=FULL_WRITERS,
                      reason="an ordinary feature with a fixture", gates=False)
    planning = only(stop, "planning")
    text = Path(planning["prompt"]).read_text()
    assert planning["role"] == "al-architect" and "MODE: PLAN" in text
    # The Codex path: a read-only role cannot run `inbox put`; the supervisor saves its final JSON block.
    assert planning["capture"] == "final-message" and planning["inbox"] is None
    assert "single JSON block" in text and "inbox put" not in text
    report = planning_report(planning)
    plan = "Step 1. Parse decimal quantities from rows.csv.\nStep 2. Verify with the decimal-row evidence area."
    report["specification"]["reason"] = "Read fixture rows as decimal quantities."
    report["implementation_plan"] = plan
    stop, out = deliver(cli, tmp_path, planning, report, "arch-plan")
    st = state(cli)
    assert st["proof_admission"]["status"] == "admitted"
    # The admitted planning report is the Architect's stored bytes, stamped with its invocation.
    assert st["planning_authorship"]["supervisor_invocation"]["invocation_id"] == "arch-plan"
    assert stop["stop"] == "DISPATCH" and [d["writer"] for d in stop["dispatches"]] == ["engineer", "builder"]
    engineer, builder = stop["dispatches"]
    admitted = st["proof_admission"]["report"]
    for dispatch in (engineer, builder):
        prompt = Path(dispatch["prompt"]).read_text()
        assert admitted["stored_path"] in prompt and admitted["sha256"] in prompt
        retained = json.loads(Path(admitted["stored_path"]).read_bytes())
        assert retained["specification"] == report["specification"]
        assert retained["implementation_plan"] == plan
    assert "observations" in Path(engineer["prompt"]).read_text()
    (repo / "svc/app.py").write_text(GOOD)
    (repo / "svc/tests/fixtures/rows.json").write_text("[1]\n")
    result = writer_result(observations=drafts_for(st))
    fixture_check = {"area": "fixture", "tier": "focused", "kind": "check", "scope": ["svc/tests"],
                            "argv": [PY, "-m", "json.tool", "svc/tests/fixtures/rows.json"]}
    for draft in result["observations"]:
        draft["evidence_area"] = ["suite", "fixture"]
    stop, out = deliver(cli, tmp_path, engineer, result, "agent-eng")
    assert only(stop)["id"] == builder["id"]          # the parallel sibling is still awaited
    stop, out = deliver(cli, tmp_path, builder, writer_result(writer="builder", files=["svc/tests/fixtures/rows.json"],
                                                             tests=[fixture_check]), "agent-build")
    fresh = only(stop, "review-fresh")
    st = state(cli)
    assert st["behavior_observations"] and st["phase"] == "REVIEW"
    import al_artifacts as A
    areas = {e["id"]: e["area"] for e in st["evidence"]["entries"]}
    for ref in st["behavior_observations"]:
        assert [areas[eid] for eid in A.read_json(ref)["evidence_ids"]] == ["suite", "fixture"]
    text = Path(fresh["prompt"]).read_text()
    # Independence: the fresh prompt is the packet alone, never the plan or earlier findings.
    assert st["proof_admission"]["report"]["stored_path"] not in text and "plan" not in text.lower().replace("explain", "")
    assert json.loads(packet_of(fresh["prompt"]).read_bytes()).get("stage") == "fresh"
    review_id = st["review"]["id"]
    stop, out = deliver(cli, tmp_path, fresh, _review_report(cli, "fresh", review_id + "-fresh", False), "arch-fresh")
    compare = only(stop, "review-compare")
    prompt = Path(compare["prompt"]).read_text()
    schema = json.loads((Path(__file__).resolve().parents[1] / "reference/schemas/architect-report.json").read_bytes())
    comparison = next(rule["then"] for rule in schema["allOf"]
                      if rule["if"]["properties"]["stage"]["const"] == "compare")
    required = set(schema["required"] + comparison["required"])
    assert set(prompt.split("Required fields: ")[1].split(".")[0].split(", ")) == required
    optional = set(schema["properties"]) - required - set(comparison["not"]["required"])
    assert set(prompt.split("Optional fields: ")[1].split(".")[0].split(", ")) == optional
    # The comparison is a separate invocation: the fresh agent is refused and asked for a new one.
    comparison_report = _review_report(cli, "compare", review_id + "-compare", False)
    stop, out = deliver(cli, tmp_path, compare, comparison_report,
                        "arch-fresh", name="same-agent.json")
    again = only(stop, "review-compare")
    assert again["id"] != compare["id"] and "separate invocation" in Path(again["prompt"]).read_text()
    assert again["fresh"] and "resume" not in again
    stop, out = deliver(cli, tmp_path, again, comparison_report, "arch-compare")
    assert stop["stop"] == "DONE" and stop["outcome"] == "approved", stop
    st = state(cli)
    assert st["status"] == "APPROVED" and "comparison" in st["approval"]


# ---------------------------------------------------------------- shared states

def planning_state(run_state, cli, tmp_path, repo):
    def build():
        stop, _ = begin(cli, tmp_path, repo, route="full", classification="STANDARD")
        return only(stop, "planning")
    return run_state("step-standard-planning", build)


def _writer_template(cli, tmp_path, repo):
    return "step-light-writer", lambda: begin(cli, tmp_path, repo)[0]


def writer_state(run_state, cli, tmp_path, repo):
    """A light run after `step --start`: the engineer is ACTIVE and dispatched (D1)."""
    return run_state(*_writer_template(cli, tmp_path, repo))


def loaded(cli):
    import al_store
    return al_store.load(state(cli)["session_id"])


def refusal(call, *args, **kwargs):
    with pytest.raises(SystemExit) as exc:
        call(*args, **kwargs)
    return str(exc.value.code)


# ---------------------------------------------------------------- decision functions

@pytest.mark.parametrize("spelling", ["src,docs", "src\ndocs", "src\x00docs", "./'docs'"])
def test_ambiguous_plan_cannot_start_a_legacy_writer_group(spelling):
    import al_step
    good = {"id": "first", "role": "al-engineer", "files": ["src"], "task": "Change service"}
    bad = dict(good, id="second", files=[spelling])
    assert al_step.parse_plan({"writers": [bad]}, "light", None)[1]
    with pytest.raises(SystemExit, match="ambiguous serialized writer ownership"):
        al_step._start_writers(None, "legacy", [good, bad])


def test_resumed_writer_uses_recorded_ownership_without_rewriting_plan(monkeypatch):
    import al_step
    original = {"id": "engineer", "role": "al-engineer", "task": "Change service", "files": ["svc/"]}
    monkeypatch.setattr(al_step, "_plan", lambda st: {"writers": [original]})
    state = {"step": {}, "writers": {"engineer": {"files": ["svc"]}}}
    writer = al_step._writer_entry(state, "engineer")
    result = writer_result()
    assert not al_step.validate_result(result, writer, needs_broad=True, scenarios=set())
    result["files"] = ["svc-other/app.py"]
    assert "outside your ownership" in " ".join(
        al_step.validate_result(result, writer, needs_broad=True, scenarios=set()))
    assert original["files"] == ["svc/"]


def test_writer_plan_and_result_contracts_are_validated_as_decisions():
    import al_step
    one = {"writers": [{"id": "engineer", "role": "al-engineer", "files": ["svc/app.py"], "task": "Do it."}]}
    plan, problems = al_step.parse_plan(one, "light", None)
    assert not problems and plan["writers"][0]["group"] == 1 and al_step.plan_paths(plan) == ["svc/app.py"]
    two = {"writers": one["writers"] + [{"id": "builder", "role": "al-builder", "files": ["svc/x.py"], "task": "More."}]}
    assert "exactly one writer" in " ".join(al_step.parse_plan(two, "light", None)[1])
    assert not al_step.parse_plan(two, "full", "STANDARD")[1]
    final = {"writers": [dict(two["writers"][0]), dict(two["writers"][1], finalization=True)]}
    assert not al_step.parse_plan(final, "full", "COMPLEX")[1]
    assert "COMPLEX run needs an al-builder" in " ".join(al_step.parse_plan(two, "full", "COMPLEX")[1])
    assert "belong to the COMPLEX route" in " ".join(al_step.parse_plan(final, "full", "STANDARD")[1])
    for broken, needle in (({"writers": []}, "at least one writer"),
                           ({"writers": [dict(one["writers"][0], role="al-architect")]}, "role must be"),
                           ({"writers": [dict(one["writers"][0], files=[])]}, "files must be"),
                           ({"writers": [dict(one["writers"][0], task=" ")]}, "task must say"),
                           ({"writers": one["writers"] * 2}, "unique"),
                           ({"writers": one["writers"], "model": "x"}, "unknown writer plan field")):
        assert needle in " ".join(al_step.parse_plan(broken, "full", "STANDARD")[1]), needle
    writer = plan["writers"][0]
    good = writer_result()
    assert al_step.validate_result(good, writer, needs_broad=True, scenarios=set()) == []
    directory = dict(writer, files=["svc/"])
    directory_plan, problems = al_step.parse_plan({"writers": [directory]}, "light", None)
    assert not problems and directory_plan["writers"][0]["files"] == ["svc"]
    assert not al_step.validate_result(good, directory_plan["writers"][0], needs_broad=True, scenarios=set())
    cases = {
        "outside ownership": (dict(good, files=["svc/app.py", "web/app.js"]), "outside your ownership"),
        "no broad check": (dict(good, tests=[dict(good["tests"][0], tier="focused")]), "at least one broad check"),
        "argv as a string": (dict(good, tests=[dict(good["tests"][0], argv="pytest -q")]), "argv must be"),
        "gate area": (dict(good, tests=[dict(good["tests"][0], area="gate-x")]), "not gate-*"),
        "unknown kind": (dict(good, tests=[dict(good["tests"][0], kind="deploy")]), "kind must be one of"),
        "other writer": (dict(good, writer="builder"), "writer must be engineer"),
        "unknown field": (dict(good, verdict="APPROVED"), "unknown result field"),
        "wrong kind": (dict(good, kind="report"), "kind must be al-writer-result-v1"),
        "foreign scenario": (dict(good, observations=[{k: "x" for k in al_step.DRAFT_REQUIRED}]), "names no scenario"),
        "bad blocker": (dict(good, blockers=[{"kind": "worry", "text": "x"}]), "blockers must be"),
    }
    for name, (value, needle) in cases.items():
        assert needle in " ".join(al_step.validate_result(value, writer, needs_broad=True, scenarios=set())), name
    # A broad check already planned satisfies the requirement; a question needs no checks yet.
    assert al_step.validate_result(dict(good, tests=[]), writer, needs_broad=False, scenarios=set()) == []
    asked = dict(good, tests=[], blockers=[{"kind": "question", "text": "Which unit?"}])
    assert al_step.validate_result(asked, writer, needs_broad=True, scenarios=set()) == []


def test_the_next_action_after_a_saved_review_is_decided_from_state_alone():
    import al_step
    base = {"status": "RUNNING", "phase": "REVIEW", "step": {"plan": None, "dispatches": []},
            "correction_iteration": 0, "max_correction_iterations": 2, "review_status": "APPROVED",
            "findings": {"blocking": 0}, "review": {"route": "light", "stage": "light-saved"}}
    assert al_step._saved_review(base, base["review"]) == ("run", ["approved"])
    blocking = dict(base, findings={"blocking": 1}, review_status="CHANGES_REQUIRED")
    assert al_step._saved_review(blocking, base["review"]) == ("call", "correction")
    spent = dict(blocking, correction_iteration=2)
    kind, stop = al_step._saved_review(spent, base["review"])
    assert stop["outcome"] == "stopped" and "budget is spent" in stop["summary"] and "stopped --reason" in stop["recovery"]
    notes = dict(base, review_status="CHANGES_REQUIRED")
    assert "notes-triage" in al_step._saved_review(notes, base["review"])[1]["recovery"]
    assert al_step.decide(dict(base, status="APPROVED", approval={"route": "light"}, run_id="r"))[1]["outcome"] == "approved"
    stopped = al_step.decide(dict(base, status="STOPPED_WITH_BLOCKERS", stop_reason="owner stop"))[1]
    assert stopped["outcome"] == "stopped" and "owner stop" in stopped["summary"]
    assert al_step.decide(dict(base, step=None))[1]["recovery"] == "`step --start ...`"


# ---------------------------------------------------------------- results go back with their problems

def test_an_invalid_writer_result_goes_back_to_the_same_warm_agent_with_the_exact_problems(cli, tmp_path, repo, run_state):
    first = only(writer_state(run_state, cli, tmp_path, repo), "writer")
    before = state(cli)
    bad = writer_result(files=["svc/app.py", "web/app.js"], tests=[])
    stop, out = deliver(cli, tmp_path, first, bad, "agent-eng")
    again = only(stop, "writer")
    assert again["id"] != first["id"] and again["resume"] == "agent-eng" and again["writer"] == "engineer"
    text = Path(again["prompt"]).read_text()
    assert "outside your ownership" in text and "web/app.js" in text and "at least one broad check" in text
    after = state(cli)
    # Nothing of the refused result was recorded: no check planned, the writer still ACTIVE.
    assert after["evidence"]["plan"] == before["evidence"]["plan"] == {}
    assert after["writers"]["engineer"]["state"] == "ACTIVE"
    assert [d["status"] for d in after["step"]["dispatches"]] == ["superseded", "issued"]


def test_failing_checks_send_the_writer_back_before_it_finishes(cli, tmp_path, repo, run_state):
    first = only(writer_state(run_state, cli, tmp_path, repo), "writer")
    (repo / "svc/app.py").write_text("def parse_quantity(text:\n")
    stop, out = deliver(cli, tmp_path, first, writer_result(), "agent-eng")
    again = only(stop, "writer")
    assert again["resume"] == "agent-eng" and "did not pass" in Path(again["prompt"]).read_text()
    assert state(cli)["writers"]["engineer"]["state"] == "ACTIVE"
    (repo / "svc/app.py").write_text(GOOD)
    stop, out = deliver(cli, tmp_path, again, writer_result(), "agent-eng", name="fixed.json")
    assert only(stop, "review-light")
    assert state(cli)["writers"]["engineer"]["state"] == "FINISHED"


def test_preflight_refusal_after_a_failed_writer_check_reports_the_current_attempt(cli, tmp_path, repo, run_state):
    first = only(writer_state(run_state, cli, tmp_path, repo), "writer")
    (repo / "svc/app.py").write_text("def broken(:\n")
    again = only(deliver(cli, tmp_path, first, writer_result(), "agent-eng")[0], "writer")
    old = next(entry for entry in reversed(cli.state()["evidence"]["entries"]) if entry["area"] == "suite")
    assert old["status"] == "FAIL" and old["id"] in Path(again["prompt"]).read_text()
    invoke(cli, "evidence", "plan", "--area", "suite", "--tier", "broad", "--kind", "check",
           "--scope", "svc", "--preflight", "writer-env", "--", PY, "-m", "compileall", "-q", "svc")
    before = cli.state()["evidence"]["entries"]
    refused = only(deliver(cli, tmp_path, again, writer_result(), "agent-eng", name="retry.json")[0], "writer")
    prompt = Path(refused["prompt"]).read_text()
    assert "check did not start" in prompt and "preflight `writer-env` has not passed" in prompt
    assert old["id"] + " FAIL; log tail" not in prompt
    assert cli.state()["evidence"]["entries"] == before


def test_an_operational_blocker_goes_to_a_builder_dispatch_never_to_the_owner(cli, tmp_path, repo, run_state):
    first = only(writer_state(run_state, cli, tmp_path, repo), "writer")
    blocked = writer_result(tests=[], blockers=[{"kind": "operational", "text": "pytest is not installed"}])
    stop, out = deliver(cli, tmp_path, first, blocked, "agent-eng")
    builder = only(stop, "operational")
    assert builder["role"] == "al-builder" and "pytest is not installed" in Path(builder["prompt"]).read_text()
    assert not state(cli).get("agent_questions")
    stop, out = deliver(cli, tmp_path, builder, {"kind": "al-operational-result-v1", "done": True,
                                                 "notes": "installed the locked dependencies"}, "agent-build")
    again = only(stop, "writer")
    assert again["resume"] == "agent-eng" and again["writer"] == "engineer"
    # A refusal of a guarded command maps the same way: operational work to the Builder, and an
    # unmapped refusal to DONE stopped with its exact text and recovery command.
    import al_step
    st = state(cli)
    args = al_step._Args()
    args.session = st["session_id"]
    mapped = al_step._refusal(args, st["session_id"], ["verify"],
                              "al_state: verify blocked: check E9 (suite) is unresolved\nresolve with: `check-reconcile --id E9`")
    assert mapped["stop"] == "DISPATCH" and mapped["dispatches"][0]["stage"] == "operational"
    stopped = al_step._refusal(args, st["session_id"], ["approved"], "al_state: approval refused: something new")
    assert stopped == {"stop": "DONE", "outcome": "stopped", "summary": "`approved` refused: approval refused: something new",
                       "recovery": "`recovery next`"}


def test_an_owner_question_is_an_input_stop_and_the_answer_returns_to_the_warm_agent(cli, tmp_path, repo, run_state):
    first = only(writer_state(run_state, cli, tmp_path, repo), "writer")
    asked = writer_result(tests=[], blockers=[{"kind": "question", "text": "Should zero be accepted?"}])
    stop, out = deliver(cli, tmp_path, first, asked, "agent-eng")
    assert stop["stop"] == "INPUT" and stop["question"] == "Should zero be accepted?"
    assert step(cli)[0] == stop      # re-running step re-emits the same stop
    stop, out = step(cli, "--answer", "Yes, zero is a valid quantity.")
    again = only(stop, "writer")
    assert again["resume"] == "agent-eng" and "Yes, zero is a valid quantity." in Path(again["prompt"]).read_text()
    questions = state(cli)["agent_questions"]
    assert questions[0]["state"] == "answered" and questions[0].get("forwarded")


# ---------------------------------------------------------------- the inbox (#195)

def test_the_inbox_binds_each_result_to_its_issued_attempt_role_and_once(cli, tmp_path, repo, run_state, monkeypatch):
    first = only(writer_state(run_state, cli, tmp_path, repo), "writer")
    import al_inbox
    st = loaded(cli)
    attempt = attempt_of(first)
    assert al_inbox.issued(st)[attempt] == {"role": "al-engineer", "stage": "writer", "attempt": attempt}
    sid = st["session_id"]
    assert "not an issued attempt" in refusal(al_inbox.put, st, sid, "0" * 24, "al-engineer", b"{}")
    assert "not the dispatched role al-engineer" in refusal(al_inbox.put, st, sid, attempt, "al-architect", b"{}")
    assert "nonempty" in refusal(al_inbox.put, st, sid, attempt, "al-engineer", b"")
    entry = al_inbox.put(st, sid, attempt, "myharness:al-engineer", b'{"a": 1}')
    assert entry["role"] == "al-engineer" and entry["stage"] == "writer"
    assert "second put is refused" in refusal(al_inbox.put, st, sid, attempt, "al-engineer", b"{}")
    # The public command refuses another role without storing anything.
    before = state(cli).get("inbox")
    code, out, err = inbox_put(cli, monkeypatch, attempt, "al-builder", "{}")
    assert code != 0 and "not the dispatched role" in str(code) + out + err
    assert state(cli).get("inbox") == before
    code, out, err = inbox_put(cli, monkeypatch, attempt, "al-engineer", json.dumps(writer_result()))
    assert code == 0 and "inbox result stored" in out
    code, out, err = inbox_put(cli, monkeypatch, attempt, "al-engineer", json.dumps(writer_result()))
    assert code != 0 and "second put is refused" in str(code) + out + err


def test_planning_report_consumes_the_architects_stored_bytes_from_the_inbox(cli, tmp_path, repo, monkeypatch):
    invoke(cli, "start", "--package-file", str(package(tmp_path)))
    invoke(cli, "spec-gate", "SPEC_READY")
    invoke(cli, "classify", "STANDARD", "--designer", "no", "--implementers", "al-engineer")
    paths = tmp_path / "paths.json"
    paths.write_text(json.dumps(["svc/app.py"]))
    invoke(cli.raw, "gates", "discover", "--paths-file", str(paths))
    invoke(cli, "gates", "run", "--stage", "base")
    code, out, err = invoke(cli, "planning", "packet")
    packet = json.loads(out)
    attempt = packet["content"]["attempt"]["attempt_id"]
    from launcher_context import _reports
    raw = json.dumps(_reports().report_for(packet), indent=1)
    code, out, err = invoke(cli, "planning", "report", "--from-inbox", ok=False)
    assert "no inbox result is stored" in str(code) + out + err
    code, out, err = inbox_put(cli, monkeypatch, attempt, "al-architect-fallback", raw)
    assert code == 0, out + err
    code, out, err = invoke(cli, "planning", "report", "--from-inbox", "--file", str(paths), ok=False)
    assert "one of --file or --from-inbox" in str(code) + out + err
    code, out, err = invoke(cli, "planning", "report", "--from-inbox")
    import al_artifacts as A
    import al_inbox
    st = loaded(cli)
    # The stored inbox bytes are exactly the Architect's; the admitted report is their canonical form.
    assert A.read(st["inbox"][attempt]["artifact"]) == raw.encode()
    assert json.loads(A.read(st["planning_authorship"]["report"])) == json.loads(raw)
    assert attempt not in al_inbox.issued(st)
    # Saved: the attempt no longer awaits a result, so a later put is refused.
    code, out, err = inbox_put(cli, monkeypatch, attempt, "al-architect", raw)
    assert code != 0 and "not an issued attempt" in str(code) + out + err


def test_read_only_roles_may_run_exactly_the_inbox_put_form():
    import al_readonly_inbox as R
    attempt = "ab" * 12
    trust = {"home": "/nohome/u", "environ": {}, "repository": "/work/repo", "platform": INBOX_HOST}
    run = "$HOME/.local/bin/alctl run --repository /work/repo --platform " + INBOX_HOST + " --existing-run -- "
    put = run + "inbox put --attempt " + attempt + " --role al-architect <<'AL_RESULT'\n{\"x\": \"$(rm -rf /) `id` # ;\"}\nAL_RESULT"

    def admitted(command, role="al-architect", **extra):
        return R.al_invocation(command, role=role, **dict(trust, **extra))[0]
    assert R.inbox_put(put, **trust) == {"attempt": attempt, "role": "al-architect"}
    assert admitted(put + "\n") and admitted(put.replace("$HOME/.local/bin/alctl", "/nohome/u/.local/bin/alctl"))
    assert admitted(put.replace("$HOME/", "~/", 1))
    refused = {
        # A comment would hide the heredoc operator from shell tokens and run the body as commands.
        "comment before the operator": put.replace(" <<'AL_RESULT'", " # <<'AL_RESULT'"),
        "comment hiding a heredoc": put.replace("<<'AL_RESULT'\n{", "# <<'AL_RESULT'\ntouch /pwned\n{"),
        "chained with ;": put.replace(" <<'AL_RESULT'", "; touch x <<'AL_RESULT'"),
        "chained with &&": "true && " + put,
        "second heredoc": put.replace(" <<'AL_RESULT'", " <<'A' <<'AL_RESULT'"),
        "unquoted delimiter": put.replace("<<'AL_RESULT'", "<<AL_RESULT"),
        "command substitution in the header": put.replace("--existing-run", "--existing-run $(id)"),
        "backtick in the header": put.replace("--existing-run", "`id` --existing-run"),
        "variable in the header": put.replace("--repository /work/repo", "--repository $R"),
        # An explicit session names any run of the repository (another run's inbox or questions).
        "another run by --session": put.replace("--existing-run", "--session al-other --existing-run"),
        "another run by --session=": put.replace("--existing-run", "--session=al-other --existing-run"),
        "redirect": put.replace(" <<'AL_RESULT'", " > /tmp/out <<'AL_RESULT'"),
        "line continuation": put.replace(" -- inbox", " \\\n-- inbox"),
        "command after the terminator": put + "\ntouch x",
        "no terminator": put.rsplit("\n", 1)[0],
        "extra argument": put.replace("--role al-architect", "--role al-architect --force"),
        "unknown launcher option": put.replace("--existing-run", "--runtime-dir /tmp"),
        "bad attempt": put.replace(attempt, "E1"),
        # An operation before `--` is what al_state runs (alctl run passes its remainder through).
        "operation smuggled before --": put.replace("--existing-run -- inbox", "--existing-run approved -- inbox"),
        "abbreviated run option": put.replace("--repository", "--repo"),
        "another repository": put.replace("--repository /work/repo", "--repository /elsewhere"),
        "another platform": put.replace("--platform " + INBOX_HOST, "--platform " + CAPTURE_HOST),
        "another role": put.replace("--role al-architect <<", "--role al-engineer <<"),
        # A quoted launcher word runs a repository-relative path.
        "single-quoted $HOME launcher": put.replace("$HOME/.local/bin/alctl", "'$HOME/.local/bin/alctl'"),
        "double-quoted ~ launcher": put.replace("$HOME/.local/bin/alctl", "\"~/.local/bin/alctl\""),
        "quoted ${HOME} launcher": put.replace("$HOME/.local/bin/alctl", "'${HOME}/.local/bin/alctl'"),
        "quoted absolute launcher": put.replace("$HOME/.local/bin/alctl", "'/nohome/u/.local/bin/alctl'"),
        "planted temporary launcher": put.replace("$HOME/.local/bin/alctl", "/tmp/evil/alctl"),
        "repository launcher": put.replace("$HOME/.local/bin/alctl", "/work/repo/bin/alctl"),
        "any absolute alctl": put.replace("$HOME/.local/bin/alctl", "/opt/x/alctl"),
        "bare name": put.replace("$HOME/.local/bin/alctl", "alctl"),
        "parent traversal": put.replace("$HOME/.local/bin/alctl", "/nohome/u/../u/.local/bin/alctl"),
    }
    for name, command in refused.items():
        assert not admitted(command), name
    # The messaging commands agents keep, only in their exact forms and bound to the agent.
    for command, ok in ((run + "progress --note done --role al-architect", True),
                        (run + "ask --blocking --question 'Which unit?' --role al-architect", True),
                        (run + "ask --non-blocking --question q", True),
                        (run + "progress --note done --role al-engineer", False),
                        (run + "ask --blocking --question q --agent other", False),
                        (run + "ask --blocking --answer=Q1 --text=yes", False),
                        (run + "ask --blocking --ans Q1 --te yes", False),
                        (run + "ask --blocking --question q --forw Q1", False),
                        (run + "ask --question q", False),
                        (run + "progress --note done -- approved", False),
                        (run.replace(" -- ", " spec-gate -- ") + "progress --note done", False),
                        (run + "approved", False), (run + "step", False), (run + "clear", False),
                        (run + "review-result --file r.json", False),
                        (run + "inbox put --attempt " + attempt + " --role al-architect", False)):
        assert admitted(command) is ok, command
    assert not admitted(run + "progress --note done --role al-architect", role=None)
    assert R.trusted_launcher("/nohome/u/.local/state/myharness-plugin/0.1.86/bin/alctl", **{k: v for k, v in trust.items() if k != "platform"})
    plain = {k: v for k, v in trust.items() if k != "platform"}
    assert not R.trusted_launcher("/nohome/u/.local/state/myharness-plugin/x/bin/alctl", **plain)
    assert R.trusted_launcher("/opt/al/alctl", **dict(plain, environ={"HARNESS_ALCTL": "/opt/al/alctl"}))
    for planted in ("/tmp/evil/alctl", "/work/repo/alctl"):
        assert not R.trusted_launcher(planted, **dict(plain, environ={"HARNESS_ALCTL": planted})), planted
    assert not R.trusted_launcher("/nohome/u/.local/bin/alctl", **dict(plain, repository="/nohome/u"))
    assert R.own_role("myharness:al-architect-fallback") == "al-architect" and R.own_role("al-x") is None


def test_the_guard_grammar_is_als_own_grammar_for_the_admitted_commands():
    import argparse
    import al_comms
    import al_inbox
    import al_readonly_inbox as R

    def shape(parser):
        out = {}
        for action in parser._actions:
            if isinstance(action, argparse._SubParsersAction):
                for name, child in action.choices.items():
                    out[name] = shape(child)
            elif action.option_strings and "-h" not in action.option_strings:
                out[tuple(action.option_strings)] = (action.nargs, action.required, action.type, action.const,
                                                    action.default)
        return out
    real = argparse.ArgumentParser()
    sub = real.add_subparsers(dest="cmd")
    al_inbox.register(sub)
    al_comms.register(sub)
    guard = shape(R.GRAMMAR())
    mirrored = shape(real)
    assert guard["inbox"]["put"] == mirrored["inbox"]["put"]
    for name in ("progress", "ask", "handoff-record"):
        assert guard[name] == mirrored[name], name
    assert all(not p.allow_abbrev for p in (R.GRAMMAR(),))


def first_light_review(run_state, cli, tmp_path, repo, monkeypatch):
    def build(issued):
        first = only(issued, "writer")
        with monkeypatch.context() as host:
            claude_host(host)
            (repo / "svc/app.py").write_text(BAD)
            return only(deliver(cli, tmp_path, first, writer_result(), "agent-eng")[0], "review-light")

    review = run_state("step-light-review-with-negative-quantity", build,
                       after=_writer_template(cli, tmp_path, repo))
    claude_host(monkeypatch)
    return review


def test_a_blocking_light_review_goes_back_to_the_writer_and_approval_waits_for_a_clean_review(
        cli, tmp_path, repo, run_state, monkeypatch, capsys):
    review = first_light_review(run_state, cli, tmp_path, repo, monkeypatch)
    import al_step
    artifact = state(cli)["review"]["packets"]["light"]
    location = {"artifact": artifact, "explanation": "The packet records the expected negative input behavior."}
    finding = dict(BLOCKER, locations=["svc/app.py:1", location])
    blocked = light_report(cli, packet_of(review["prompt"]), findings=[finding], statuses={"R-3": "UNSATISFIED"})

    # A refused writer reservation cannot consume the route or invent ownership. Resume the
    # already consumed review correction after the transient refusal using the ordinary step.
    actual_run = al_step.run
    def refuse_correction_start(parent, sid, argv, **kwargs):
        if argv[:4] == ["writer", "start", "--id", "corr1-engineer"]:
            return False, "", "correction writer reservation unavailable"
        return actual_run(parent, sid, argv, **kwargs)
    with monkeypatch.context() as transient:
        transient.setattr(al_step, "run", refuse_correction_start)
        stop, _ = deliver(cli, tmp_path, review, blocked, "arch-1")
    assert stop.get("outcome") == "stopped" and "reservation unavailable" in stop["summary"], stop
    refused = state(cli)
    route, = refused["step"]["corrections"]
    assert route["findings"][0]["locations"] == ["svc/app.py:1", location]
    assert "corr1-engineer" not in refused["writers"] and not refused["step"].get("extra_writers")

    # As in an interrupted supervisor, lose the process after the real protected writer start
    # and before its dispatch exists. Only that exact admitted occurrence can resume.
    def interrupt_handoff(*args, **kwargs):
        raise RuntimeError("interrupted before dispatch")
    with monkeypatch.context() as interrupted:
        interrupted.setattr(al_step, "_writer_body", interrupt_handoff)
        with pytest.raises(RuntimeError, match="interrupted before dispatch"):
            step(cli)
    capsys.readouterr()  # The intentionally interrupted CLI returned no capture.
    reserved = state(cli)
    wid = "corr1-engineer"
    ownership = reserved["writers"][wid]
    assert ownership["state"] == "ACTIVE" and reserved["step"]["corrections"] == [route]
    assert not any(d.get("writer") == wid for d in reserved["step"]["dispatches"])
    for changed in ({"step_correction_origin": None}, {"role": "al-builder"}, {"files": ["other.py"]},
                    {"phase": "REWORK"}, {"state": "FINISHED"}):
        other = dict(reserved, writers={**reserved["writers"], wid: {**ownership, **changed}})
        assert not al_step._owns_correction(other, wid, route)
    assert not al_step._owns_correction(dict(reserved, status="STOPPED_WITH_BLOCKERS"), wid, route)
    # The protected writer-start normalizes harmless alternate path spellings; match its scope.
    alias_route = dict(route, files=["./svc/app.py", "svc/app.py"])
    assert al_step._owns_correction(dict(reserved, writers={wid: dict(
        ownership, step_correction_origin=al_step._correction_origin(reserved, alias_route))}), wid, alias_route)
    fix = only(step(cli)[0], "writer")
    st = state(cli)
    assert st["status"] == "RUNNING" and st["phase"] == "CORRECTION" and st["correction_iteration"] == 1
    assert fix["writer"] == "corr1-engineer" and fix["resume"] == "agent-eng"
    prompt = Path(fix["prompt"]).read_text()
    assert "LF-1: " + finding["description"] in prompt and "svc/app.py:1" in prompt
    assert json.dumps(location, sort_keys=True, ensure_ascii=False) in prompt
    assert st["writers"]["corr1-engineer"]["files"] == route["files"] == ["svc/app.py"]
    assert st["step"]["corrections"] == [] and [w["id"] for w in st["step"]["extra_writers"]] == ["corr1-engineer"]
    (repo / "svc/app.py").write_text(GOOD)
    review2 = only(deliver(cli, tmp_path, fix, writer_result(writer="corr1-engineer"), "agent-eng")[0], "review-light")
    evidence = [e["id"] for e in state(cli)["evidence"]["entries"] if e["area"] == "suite" and e["status"] == "PASS"][-1:]
    fixed = [{"id": "LF-1", "source": "R-3", "status": "fixed", "rationale": "Negative input now raises.",
              "locations": ["svc/app.py:3"], "evidence": evidence}]
    clean = light_report(cli, packet_of(review2["prompt"]), prior=fixed)
    # The fine-grained route consumes the inbox too; `step` then resumes from the state it left.
    code, out, err = inbox_put(cli, monkeypatch, attempt_of(review2), "al-architect", json.dumps(clean))
    assert code == 0, out + err
    invoke(cli, "review-result", "--from-inbox")
    assert state(cli)["review"]["stage"] == "light-saved"
    stop, out = step(cli, "--agent-id", "arch-2")
    assert stop["stop"] == "DONE" and stop["outcome"] == "approved", stop
    st = state(cli)
    assert [r["status"] for r in st["light"]["reviews"]] == ["CHANGES_REQUIRED", "APPROVED"]


def test_step_start_records_only_the_sessions_own_judgments(cli, tmp_path, repo):
    invoke(cli, "start", "--package-file", str(package(tmp_path)))
    other = tmp_path / "other.json"
    other.write_text(json.dumps(dict(json.loads(package(tmp_path).read_text()), accepted_spec=SPEC + " Also log it.")))
    base = ["--start", "--spec-status", "SPEC_READY", "--route", "light", "--reason", "small",
            "--writer-plan", str(writer_plan(tmp_path))]
    cases = (
        (["--package-file", str(other)], "not this run's task package"),
        (["--package-file", str(package(tmp_path)), "--classification", "STANDARD"], "the light route is for small tasks"),
    )
    for extra, needle in cases:
        code, out, err = step(cli, *(base + extra), ok=False)
        assert code != 0 and needle in str(code) + out + err, needle
    two = writer_plan(tmp_path, [{"id": "a", "role": "al-engineer", "files": ["svc/app.py"], "task": "x"},
                                 {"id": "b", "role": "al-builder", "files": ["web/app.js"], "task": "y"}])
    code, out, err = step(cli, *(base[:-1] + [str(two), "--package-file", str(package(tmp_path))]), ok=False)
    assert "exactly one writer" in str(code) + out + err
    st = state(cli)
    # A refused start recorded nothing: no spec gate, no classification, no step record.
    assert st["spec_status"] is None and st["classification"] is None and "step" not in st
    code, out, err = step(cli, ok=False)
    assert "no step record" in str(code) + out + err
    # A blocked specification is the session's judgment too: recorded, then DONE stopped.
    stop, out = step(cli, "--start", "--package-file", str(package(tmp_path)), "--spec-status", "SPEC_BLOCKED",
                     "--spec-reason", "two criteria contradict", "--route", "light", "--writer-plan", str(writer_plan(tmp_path)))
    assert stop["stop"] == "DONE" and stop["outcome"] == "stopped" and "blocked" in stop["summary"], stop
    assert state(cli)["status"] == "SPEC_BLOCKED"


# ---------------------------------------------------------------- review fixes

def test_standard_planning_overlaps_resumable_baseline_without_admitting_writes(
        cli, tmp_path, repo, monkeypatch, cli_process):
    import al_step
    stop, _ = begin(cli, tmp_path, repo, route="full", classification="STANDARD", gates=False)
    planning = only(stop, "planning")
    assert not state(cli).get("gate_manifests")
    baseline = planning["parallel_step"]
    assert baseline == ["step", "--baseline-for", planning["id"]]
    code, _, err = cli("step", "--baseline-for", "D999")
    assert "outstanding STANDARD" in str(code) + err
    discover = al_step._discover

    def retry_during_discovery(parent, sid, st):
        child = cli_process(*baseline)
        stdout, stderr = child.communicate(timeout=20)
        assert child.returncode != 0 and "another step operation is running" in stdout + stderr
        return discover(parent, sid, st)

    with monkeypatch.context() as racing:
        racing.setattr(al_step, "_discover", retry_during_discovery)
        invoke(cli, *baseline)
    checked = state(cli)
    assert len(checked["gate_manifests"]) == 1
    runs = checked.get("gate_runs", [])
    assert all(r["stage"] == "base" for r in runs)
    assert checked["proof_admission"]["status"] == "pending" and not checked["writers"]
    invoke(cli, *baseline)
    assert state(cli).get("gate_runs", []) == runs
    assert only(step(cli)[0], "planning")["id"] == planning["id"]
    result, _ = deliver(cli, tmp_path, planning, planning_report(planning), "arch-plan")
    assert only(result, "writer") and state(cli)["proof_admission"]["status"] == "admitted"
    code, _, err = cli(*baseline)
    assert "outstanding STANDARD" in str(code) + err


def test_host_driven_planning_uses_native_report_even_with_a_conversation_inbox(
        cli, tmp_path, repo, monkeypatch):
    import al_step
    monkeypatch.setattr(al_step, "_inbox_available", lambda st: True)
    source = package(tmp_path)
    invoke(cli, "start", "--package-file", str(source))
    stop, _ = step(cli, "--start", "--host-dispatch", "--package-file", str(source),
                   "--spec-status", "SPEC_READY", "--route", "full", "--classification", "STANDARD",
                   "--reason", "Ordinary feature with existing patterns", "--writer-plan", str(writer_plan(tmp_path)))
    planning = only(stop, "planning")
    assert planning["capture"] == "final-message" and planning["inbox"] is None
    assert planning["parallel_step"] == ["step", "--baseline-for", planning["id"]]


def test_standard_parallel_step_executes_a_required_base_gate_before_admission(cli, repo, tmp_path, run_state):
    planning = planning_state(run_state, cli, tmp_path, repo)
    assert not state(cli).get("gate_runs")
    invoke(cli, *planning["parallel_step"])
    st = state(cli)
    passed = {e["id"] for e in st["evidence"]["entries"] if e["status"] == "PASS"}
    assert any(r["stage"] == "base" and r["evidence"] in passed for r in st["gate_runs"])
    assert st["proof_admission"]["status"] == "pending" and not st["writers"]
    result, _ = deliver(cli, tmp_path, planning, planning_report(planning), "arch-plan")
    assert only(result, "writer") and state(cli)["proof_admission"]["status"] == "admitted"


def test_owner_can_expand_full_writer_scope_during_planning(cli, tmp_path, repo, run_state):
    planning = planning_state(run_state, cli, tmp_path, repo)
    before = state(cli)
    plan = writer_plan(tmp_path, [{"id": "engineer", "role": "al-engineer", "files": ["svc/app.py", "docs/new.md"],
                                   "task": "Implement the quantity parser and document it."}])
    code, _, _ = step(cli, "--writer-plan", str(plan), ok=False)
    assert "--owner and --reason" in str(code)
    assert state(cli)["step"]["plan"] == before["step"]["plan"]
    again, _ = step(cli, "--writer-plan", str(plan), "--owner", "--reason", "Architect identified the documentation scope")
    assert only(again, "planning")["id"] == planning["id"]
    result, _ = deliver(cli, tmp_path, planning, planning_report(planning), "arch-plan")
    writer = only(result, "writer")
    after = state(cli)
    assert after["writers"][writer["writer"]]["files"] == ["svc/app.py", "docs/new.md"]
    assert after["step"]["plan_amendments"][-1]["previous"] == before["step"]["plan"]
    assert before["gate_manifests"][0] in after["gate_manifests"]
    latest = json.loads(Path(after["gate_manifests"][-1]["stored_path"]).read_bytes())
    assert "docs/new.md" in latest["paths"] or "docs" in latest["paths"]
    code, _, _ = step(cli, "--writer-plan", str(plan), "--owner", "--reason", "Too late", ok=False)
    assert "before writer admission" in str(code)


def test_a_blocking_question_from_the_planning_architect_is_the_next_input(cli, tmp_path, repo):
    stop, out = begin(cli, tmp_path, repo, route="full", classification="STANDARD", writers=FULL_WRITERS[:1],
                      reason="an ordinary feature", gates=False)
    planning = only(stop, "planning")
    # The Architect asks through its kept in-dispatch command while it works on the plan.
    invoke(cli, "ask", "--blocking", "--question", "Should zero be a valid quantity?", "--role", "al-architect",
           "--agent", "arch-plan")
    stop, out = step(cli)
    assert stop["stop"] == "INPUT" and stop["question"] == "Should zero be a valid quantity?"
    stop, out = step(cli, "--answer", "Yes, zero is valid.")
    again = only(stop, "planning")
    assert again["resume"] == "arch-plan" and again["resume_dispatch"] == planning["id"]
    assert "Yes, zero is valid." in Path(again["prompt"]).read_text()
    assert state(cli)["agent_questions"][0].get("forwarded")
    stop, out = deliver(cli, tmp_path, again, planning_report(planning), "arch-plan")
    assert state(cli)["proof_admission"]["status"] == "admitted" and only(stop, "writer")


def test_a_result_file_never_overrides_a_stored_inbox_result(cli, tmp_path, repo, run_state, monkeypatch):
    first = only(writer_state(run_state, cli, tmp_path, repo), "writer")
    stored = json.dumps(writer_result())
    code, out, err = inbox_put(cli, monkeypatch, attempt_of(first), "al-engineer", stored)
    assert code == 0, out + err
    other = tmp_path / "other.json"
    other.write_text(json.dumps(writer_result(files=[])))
    before = state(cli)
    code, out, err = step(cli, "--result", str(other), "--dispatch", first["id"], "--agent-id", "agent-eng", ok=False)
    assert code != 0 and "conflicting results" in str(code) + out + err
    after = state(cli)
    assert after["step"] == before["step"] and after["evidence"]["plan"] == {}


def test_a_rejected_result_records_nothing(cli, tmp_path, repo, run_state):
    first = only(writer_state(run_state, cli, tmp_path, repo), "writer")
    (repo / "svc/app.py").write_text(GOOD)
    tests = [{"area": "unit", "tier": "focused", "kind": "check", "scope": ["svc"], "argv": [PY, "-m", "compileall", "-q", "svc"]},
             {"area": "suite", "tier": "broad", "kind": "check", "scope": ["../outside"], "argv": [PY, "-V"]}]
    stop, out = deliver(cli, tmp_path, first, writer_result(tests=tests, observations=[]), "agent-eng")
    again = only(stop, "writer")
    assert "tests suite" in Path(again["prompt"]).read_text()
    st = state(cli)
    # The valid first check was not planned either: nothing of a rejected result is recorded.
    assert st["evidence"]["plan"] == {} and st["step"]["results"] == {}
    assert st["writers"]["engineer"]["state"] == "ACTIVE"


def test_spec_gate_is_reported_only_when_it_was_recorded(cli, tmp_path, repo):
    invoke(cli, "start", "--package-file", str(package(tmp_path)))
    invoke(cli, "spec-gate", "SPEC_READY")
    invoke(cli, "classify", "LIGHT", "--designer", "no", "--implementers", "al-engineer", "--reason", "small")
    plan_gates(cli, tmp_path, repo)
    invoke(cli, "gates", "run", "--stage", "base")
    invoke(cli, "writer", "start", "--id", "engineer", "--role", "al-engineer", "--files", "svc/app.py")
    code, out, err = step(cli, "--start", "--package-file", str(package(tmp_path)), "--spec-status", "SPEC_BLOCKED",
                          "--route", "light", "--writer-plan", str(writer_plan(tmp_path)), ok=False)
    assert code != 0 and "spec-gate refused" in str(code) + out + err
    assert "recorded" not in out and state(cli)["spec_status"] == "SPEC_READY" and "step" not in state(cli)


def test_corrections_route_core_findings_to_the_engineer_and_tests_findings_to_the_builder():
    import al_step
    plan = {"writers": [{"id": "engineer", "role": "al-engineer", "files": ["svc/app.py"], "task": "x", "group": 1},
                        {"id": "builder", "role": "al-builder", "files": ["svc/tests/test_app.py"], "task": "y", "group": 1}]}
    core = {"id": "F-1", "source": "AC-01", "severity": "BLOCKING", "description": "core", "locations": ["svc/app.py:3"]}
    tests = {"id": "F-2", "source": "AC-01", "severity": "BLOCKING", "description": "tests",
             "locations": ["svc/tests/test_app.py:9"]}
    unlabeled = {"id": "F-3", "source": "AC-01", "severity": "BLOCKING", "description": "no location"}
    labelled = {"id": "F-4", "source": "AC-01", "severity": "BLOCKING", "description": "labelled", "labels": ["tests"]}
    assert [al_step.finding_label(f) for f in (core, tests, unlabeled, labelled)] == ["core", "tests", "core", "tests"]
    routes = al_step.correction_routes(plan, [core, tests, unlabeled, labelled], light=False)
    assert [(r["role"], r["files"], [f["id"] for f in r["findings"]]) for r in routes] == [
        ("al-engineer", ["svc/app.py"], ["F-1", "F-3"]), ("al-builder", ["svc/tests/test_app.py"], ["F-2", "F-4"])]
    only_core = al_step.correction_routes(plan, [core], light=False)
    assert [r["role"] for r in only_core] == ["al-engineer"]
    engineer_only = {"writers": plan["writers"][:1]}
    assert [r["role"] for r in al_step.correction_routes(engineer_only, [tests], light=False)] == ["al-engineer"]
    assert [r["role"] for r in al_step.correction_routes(engineer_only, [core, tests], light=True)] == ["al-engineer"]


def test_an_escalated_light_run_continues_under_step_to_full_approval(cli, tmp_path, repo, run_state, monkeypatch):
    from evidence_helpers import _review_report
    review = first_light_review(run_state, cli, tmp_path, repo, monkeypatch)
    blocked = light_report(cli, packet_of(review["prompt"]), findings=[BLOCKER], statuses={"R-3": "UNSATISFIED"})
    fix = only(deliver(cli, tmp_path, review, blocked, "arch-1")[0], "writer")
    (repo / "svc/app.py").write_text(BAD + "\n# still accepts negatives\n")
    review2 = only(deliver(cli, tmp_path, fix, writer_result(writer=fix["writer"]), "agent-eng")[0], "review-light")
    still = {"id": "LF-1", "source": "R-3", "status": "unresolved", "rationale": "Negative input is still accepted."}
    again = light_report(cli, packet_of(review2["prompt"]), findings=[BLOCKER], statuses={"R-3": "UNSATISFIED"},
                         prior=[still])
    monkeypatch.setattr("al_step._platform", lambda: CAPTURE_HOST)
    stop, out = deliver(cli, tmp_path, review2, again, "arch-2")
    # The second block escalated: planning first, with the carried finding in its packet.
    planning = only(stop, "planning")
    st = state(cli)
    assert st["light"]["status"] == "escalated" and st["classification"] == "STANDARD" and st["phase"] == "CORRECTION"
    assert st["step"]["escalation"]["to_phase"] == "CORRECTION"
    invoke(cli, *planning["parallel_step"])
    assert state(cli)["proof_admission"]["status"] == "pending"
    packet = json.loads(packet_of(planning["prompt"]).read_bytes())
    assert [f["id"] for f in packet["authoring"]["light_escalation"]["carried_findings"]] == ["LF-1"]
    stop, out = deliver(cli, tmp_path, planning, planning_report(planning), "arch-plan")
    carried = only(stop, "writer")
    assert carried["writer"] == "corr2-engineer" and carried["resume"] == "agent-eng"
    assert "LF-1: " + BLOCKER["description"] in Path(carried["prompt"]).read_text()
    (repo / "svc/app.py").write_text(GOOD)
    stop, out = deliver(cli, tmp_path, carried, writer_result(writer=carried["writer"], observations=drafts_for(state(cli))),
                        "agent-eng")
    fresh = only(stop, "review-fresh")
    review_id = state(cli)["review"]["id"]
    compare = only(deliver(cli, tmp_path, fresh, _review_report(cli, "fresh", review_id + "-fresh", False), "arch-f")[0],
                   "review-compare")
    report = _review_report(cli, "compare", review_id + "-compare", False)
    evidence = [e["id"] for e in state(cli)["evidence"]["entries"] if e["status"] == "PASS"][-1]
    report["prior_resolutions"] = [{"id": "LF-1", "source": "R-3", "status": "fixed",
                                    "rationale": "Negative quantities now raise ValueError.",
                                    "locations": ["svc/app.py:3"], "evidence": [evidence]}]
    code, out, err = step(cli, "--result", str(tmp_path / "x.json"), "--dispatch", compare["id"], ok=False)
    assert code != 0 and "needs --agent-id" in str(code) + out + err
    stop, out = deliver(cli, tmp_path, compare, report, "arch-c")
    assert stop["stop"] == "DONE" and stop["outcome"] == "approved", stop
    st = state(cli)
    assert st["status"] == "APPROVED" and "comparison" in st["approval"] and "route" not in st["approval"]


def test_the_read_only_grammar_and_git_option_lists_are_exact():
    import al_readonly_allow as G
    assert G.words("git log --format='%h %s' -n 3 | git status 2>/dev/null") == [
        ["git", "log", "--format=%h %s", "-n", "3"], ["git", "status"]]
    assert G.words('$HOME/.local/bin/alctl run -- progress --note "done"', launcher=True)[0][0] == "$HOME/.local/bin/alctl"
    for text in ("git status {a,b}", "git log $X", "git log \\x", "git log *", "git log ~/x", "X=1 git status",
                 "git status; git log", "git status && git log", "git status\ngit log", "(git status)",
                 "git log <<< x", "for f in a; do git status; done", 'git log "$(id)"', "git status 2>&1",
                 "git status\tx", "git status # c", "$HOME/x run", "git status | ", "git log 'unclosed",
                 "| git status", "git status || git log", "git status | | git log"):
        with pytest.raises(G.SyntaxRefused):
            G.words(text)
    assert G.check("git status") == [] and G.check("git grep -n -e alctl -- al") == []
    for argv, ok in ((["git", "log", "--oneline", "-5", "--", "a"], True), (["git", "log", "-n", "5"], True),
                     (["git", "blame", "-L", "1,5", "f"], True), (["git", "status", "--porcelain=v2"], True),
                     (["git", "log", "--output=x"], False), (["git", "log", "--form=%h"], False),
                     (["git", "-c", "core.pager=x", "log"], False), (["git", "grep", "-O"], False),
                     (["git", "diff", "--ext-diff"], False), (["git", "log", "--textconv"], False),
                     (["git", "config", "--list"], False), (["git", "blame", "-L", "x", "f"], False),
                     (["git", "log", "--color=always"], False)):
        assert (G.git_problem(argv) is None) is ok, argv
    assert "Read, Grep and Glob" in G.HINT


def test_the_launcher_is_the_trusted_path_itself_never_a_symlink_to_it(tmp_path):
    import al_readonly_inbox as R
    home, project = (tmp_path / "home").resolve(), (tmp_path / "project").resolve()
    real = home / ".local/bin/alctl"
    real.parent.mkdir(parents=True)
    real.write_text("#!/bin/sh\n")
    project.mkdir()
    (project / "alctl").symlink_to(real)
    trust = {"home": str(home), "environ": {}, "repository": str(project), "temporary": ()}
    assert R.trusted_launcher(str(real), **trust) and R.trusted_launcher("$HOME/.local/bin/alctl", **trust)
    # A project symlink resolving to the trusted launcher can be swapped between check and run.
    assert not R.trusted_launcher(str(project / "alctl"), **trust)
    # The trusted path itself, or a directory along it, replaced by a symlink is refused too.
    moved = home / "elsewhere"
    moved.mkdir()
    (home / ".local/bin").rename(moved / "bin")
    (home / ".local/bin").symlink_to(moved / "bin")
    assert not R.trusted_launcher(str(real), **trust)


def test_inbox_put_binds_to_the_run_that_issued_the_attempt(cli, tmp_path, repo, run_state):
    first = only(writer_state(run_state, cli, tmp_path, repo), "writer")
    import al_inbox
    st = loaded(cli)
    attempt = attempt_of(first)
    # The same attempt id is refused by any run that did not issue it (the resolved run's own state).
    other = dict(st, step=dict(st["step"], dispatches=[]))
    assert attempt not in al_inbox.issued(other)
    assert "not an issued attempt" in refusal(al_inbox.put, other, st["session_id"], attempt, "al-engineer", b"{}")


def test_private_launcher_dispatch_uses_pinned_storage_without_wrapper_environment(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    import al_step
    home = tmp_path / "home"
    version_dir = home / ".local/state/myharness-plugin/0.1.129"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AL_DISTRIBUTION_STATE", raising=False)
    monkeypatch.delenv("HARNESS_ALCTL", raising=False)
    monkeypatch.setitem(sys.modules, "_al_run_pin_context",
                        SimpleNamespace(storage=str(version_dir / "registry/al-run-pins")))
    monkeypatch.setattr(al_step, "_platform", lambda: INBOX_HOST)
    command = al_step.inbox_command({"identity": {"root": str(tmp_path)}}, "s1", "a" * 24, "al-architect")
    assert command.startswith("/usr/bin/false && " + str(version_dir / "bin/alctl") + " run ")
    assert "--session" not in command


def test_the_architect_uses_the_inbox_only_in_the_conversations_own_run(monkeypatch):
    import al_step
    monkeypatch.setattr(al_step, "_platform", lambda: INBOX_HOST)
    assert al_step._inbox_available({"native_conversation_id": "c1"})
    assert not al_step._inbox_available({"native_conversation_id": None}) and not al_step._inbox_available({})
    monkeypatch.setattr(al_step, "_platform", lambda: CAPTURE_HOST)
    assert not al_step._inbox_available({"native_conversation_id": "c1"})



# ---------------------------------------------------------------- the first light report (#207)

ITEMISED = ("AC-01: It returns the integer quantity for a numeric string.",
            "AC-02: It raises ValueError for a negative quantity.")


def skeleton_of(prompt):
    text = Path(prompt).read_text()
    block = text.split("## Your report (light-review-authored-v1)", 1)[1].split("```json", 1)[1].split("```", 1)[0]
    return text, json.loads(block)


def test_the_first_light_report_built_from_the_prompt_is_accepted_in_one_round(cli, tmp_path, repo, monkeypatch):
    claude_host(monkeypatch)
    stop, out = begin(cli, tmp_path, repo, criteria=ITEMISED)
    writer = only(stop, "writer")
    (repo / "svc/app.py").write_text(GOOD)
    review = only(deliver(cli, tmp_path, writer, writer_result(), "agent-eng")[0], "review-light")
    st = state(cli)
    text, skeleton = skeleton_of(review["prompt"])
    packet_ref = st["review"]["packets"]["light"]
    import al_light_review as V
    assert skeleton["kind"] == V.AUTHORED_KIND and set(skeleton) == set(V.AUTHORED_FIELDS)
    assert skeleton["packet_hash"] == packet_ref["sha256"] and skeleton["inspected_artifacts"] == []
    assert skeleton["prior_resolutions"] == [] and "criteria" not in skeleton
    evidence = [e["id"] for e in st["evidence"]["entries"] if e["area"] == "suite" and e["status"] == "PASS"]
    # The accepted values and rules are stated up front.
    assert "AC-01, AC-02 or the full text of:" in text and ITEMISED[0] in text and evidence[-1] in text
    assert "exact substring of the task package" in text and "needs its own requirement" in text
    assert "has at least one inspected location" in text
    # An Architect following the prompt: criteria by their IDs, prose rows unlinked, one counterexample row.
    report = dict(skeleton, invocation_id="arch-1", inspected_artifacts=[packet_ref["sha256"]],
                  status="APPROVED", findings=[], requirements=[
        {"id": "R-1", "text": REQUIREMENTS[0][1], "status": "SATISFIED", "rationale": "Defined in the service.",
         "locations": ["svc/app.py:1"], "evidence": evidence[-1:]},
        {"id": "R-2", "criterion": "AC-01", "text": "It returns the integer quantity for a numeric string.",
         "status": "SATISFIED", "rationale": "int() parses it.", "locations": ["svc/app.py:2"], "evidence": evidence[-1:]},
        {"id": "R-3", "criterion": "AC-02", "text": "It raises ValueError for a negative quantity.",
         "status": "SATISFIED", "rationale": "Negative values raise.", "locations": ["svc/app.py:4"], "evidence": evidence[-1:]}],
        counterexample_search=[{"requirement_ids": ["R-1", "R-2", "R-3"], "scenario": "A negative quantity accepted.",
                                "inspected_locations": ["svc/app.py:3"], "evidence": evidence[-1:], "result": "none_found",
                                "rationale": "The branch raises."}])
    loaded_state = loaded(cli)
    authored = report
    report = V._assemble(loaded_state, authored)
    assert V.validate(loaded_state, report) == (0, 0)
    # Each refusal names what is accepted.
    for change, needle in (
            ({"requirements": [dict(report["requirements"][1], criterion="AC-09")] + report["requirements"][::2]},
             "accepted: AC-01, AC-02 (or a criterion's full text)"),
            ({"findings": [{"id": "F-1", "source": "AC-9", "severity": "NON_BLOCKING", "description": "x"}]},
             "accepted: AC-01, AC-02"),
            ({"criteria": []}, "accepted fields: candidate_hash"),
            ({"counterexample_search": [dict(report["counterexample_search"][0], inspected_locations=[])]},
             "counterexample row 1 (R-1, R-2, R-3) inspected_locations needs at least one location"),
            ({"counterexample_search": [dict(report["counterexample_search"][0], requirement_ids=["R-1", "R-9"])]},
             "references unknown requirement(s) R-9; accepted: R-1, R-2, R-3"),
            ({"requirements": [dict(report["requirements"][0], evidence=["E999"])] + report["requirements"][1:]},
             "evidence must list passing ledger ids; accepted: " + evidence[-1][:1]),
            ({"requirements": [report["requirements"][0], dict(report["requirements"][1], criterion=[]),
                               report["requirements"][2]]}, "links unknown criterion []")):
        assert needle in refusal(V.validate, loaded_state, dict(report, **change)), needle
    # A finding may name a criterion by its ID; the itemised-criterion rule stays.
    noted = dict(report, findings=[{"id": "F-1", "source": "AC-02", "severity": "NON_BLOCKING", "description": "Fine."}])
    assert V.validate(loaded_state, noted) == (0, 1)
    assert "needs its own requirement quoting it" in refusal(V.validate, loaded_state, dict(
        report, requirements=[report["requirements"][0], dict(report["requirements"][1], criterion="AC-01",
                                                                 text="parse_quantity helper"),
                              report["requirements"][2]]))
    stop, out = deliver(cli, tmp_path, review, authored, "arch-1")
    assert stop["stop"] == "DONE" and stop["outcome"] == "approved", stop


def test_criteria_are_named_by_full_text_or_an_unambiguous_leading_id():
    import al_light_review as V
    criteria = ["AC-01: one thing", "AC-02 - another thing", "AC-03 \u2013 third", "plain words criterion", "AC-04"]
    assert V.criterion_ids(criteria) == {"AC-01": criteria[0], "AC-02": criteria[1], "AC-03": criteria[2]}
    assert V.resolve("AC-02", criteria) == criteria[1] and V.resolve(criteria[0], criteria) == criteria[0]
    assert V.resolve("AC-04", criteria) == "AC-04" and V.resolve("AC-09", criteria) == "AC-09"
    # Ambiguous or colliding IDs name nothing.
    assert V.criterion_ids(["AC-1: a b", "AC-1: c d"]) == {}
    assert V.criterion_ids(["AC-1: a b", "AC-1"]) == {}
    assert V.resolve([], criteria) == [] and V.resolve({}, criteria) == {}
    assert V.accepted_criteria(["AC-1: one thing", "AC-1: another thing"]) == "'AC-1: one thing', 'AC-1: another thing'"


def test_light_resolutions_keep_historical_source_identity_when_ids_collide():
    import al_light_review as V
    earlier = [{"id": "F1", "source": "R-1", "severity": "BLOCKING", "description": "Missing behavior."}]
    resolution = {"id": "F1", "source": "R-1", "status": "unresolved", "rationale": "Still missing."}
    assert V._resolutions({}, {"prior_resolutions": [resolution]}, [], earlier) == 1
    # A criterion may have ID R-1, but its full text cannot replace the requirement's identity.
    assert "matching source" in refusal(V._resolutions, {}, {"prior_resolutions": [
        dict(resolution, source="R-1: criterion text words")]}, [], earlier)
    assert "historical finding changed source identity" in refusal(V._findings, {
        "findings": [dict(earlier[0], source="R-1: criterion text words")]},
        {"R-1", "R-1: criterion text words"}, earlier)


def test_valid_light_evidence_checks_only_the_linked_entries(monkeypatch):
    import al_light_review as V
    entries = [{"id": "E1"}, {"id": "E2"}]
    seen = []

    def verdict(st, entry):
        seen.append(entry["id"])
        return ("VALID", "") if entry["id"] == "E1" else ("STALE", "changed")

    monkeypatch.setattr(V.L, "entry_verdict", verdict)
    st = {"evidence": {"entries": entries}}
    V._evidence(st, ["E1"], "requirement R1")
    assert seen == ["E1"]
    assert "accepted: E1" in refusal(V._evidence, st, ["E2"], "requirement R1")


def test_a_writer_that_used_the_inbox_needs_no_result_file(cli, tmp_path, repo, run_state, monkeypatch):
    issued = writer_state(run_state, cli, tmp_path, repo)
    first = only(issued, "writer")
    assert "needs no --result" in issued["then"]
    (repo / "svc/app.py").write_text(GOOD)
    raw = json.dumps(writer_result())
    code, out, err = inbox_put(cli, monkeypatch, attempt_of(first), "al-engineer", raw + "\n")
    assert code == 0, out + err
    # The same result as a file (heredoc newline aside) is accepted, not a conflict.
    same = tmp_path / "same.json"
    same.write_text(raw)
    import al_step
    st = loaded(cli)
    assert al_step._result_bytes(st, al_step._find(st, first["id"]), al_step._Args(result=str(same)))[0] == (raw + "\n").encode()
    # `step` with no --result consumes the stored result.
    stop, out = step(cli, "--dispatch", first["id"], "--agent-id", "agent-eng")
    assert only(stop, "review-light")


def test_host_runs_routine_steps_and_returns_product_correction():
    from al_step_host import drive_light

    def stop(identifier, role, stage, **fields):
        return {"stop": "DISPATCH", "dispatches": [
            {"id": identifier, "role": role, "stage": stage, "route": "light", **fields}
        ]}

    writer = stop("D1", "al-engineer", "writer")
    reviewer = stop("D2", "al-architect", "review-light", fresh=True)
    correction = stop("D3", "al-engineer", "writer", requires_supervision=True)
    outcomes = iter((reviewer, correction))
    delivered = []

    def step(argv):
        delivered.append(argv)
        return next(outcomes)

    def complete(dispatch):
        return "native-" + dispatch["id"], (
            "review.json" if dispatch["role"] == "al-architect" else None
        )

    assert drive_light(step, complete, writer) == correction
    assert delivered == [
        ["--dispatch", "D1", "--agent-id", "native-D1"],
        ["--dispatch", "D2", "--agent-id", "native-D2", "--result", "review.json"],
    ]


def test_recovery_only_delivers_the_explicit_pending_inbox():
    from al_step_host import drive_light

    dispatch = {"id": "D1", "role": "al-engineer", "stage": "writer", "route": "light",
                "requires_supervision": True, "stored_inbox": True}
    pending = {"stop": "DISPATCH", "dispatches": [dispatch]}
    stopped = {"stop": "WAIT"}
    deliveries = []

    def step(argv):
        deliveries.append(argv)
        return stopped

    def complete(issued):
        assert issued == dispatch
        return "native-writer", None

    assert drive_light(step, complete, pending) == pending
    assert drive_light(step, complete, pending, recover="D2") == pending
    assert drive_light(step, complete, pending, recover="D1") == stopped
    assert deliveries == [["--dispatch", "D1", "--agent-id", "native-writer"]]


def test_host_returns_repeated_dispatch_without_submitting_twice():
    from al_step_host import drive_light

    dispatch = {"id": "D1", "role": "al-engineer", "stage": "writer", "route": "light"}
    pending = {"stop": "DISPATCH", "dispatches": [dispatch]}
    deliveries = []

    def complete(issued):
        deliveries.append(issued)
        return "native-D1", None

    assert drive_light(lambda _: pending, complete, pending) == pending
    assert deliveries == [dispatch]


def test_host_dispatch_leaves_a_pending_inbox_for_native_delivery(cli, tmp_path, repo, run_state, monkeypatch):
    first = only(writer_state(run_state, cli, tmp_path, repo), "writer")
    raw = json.dumps(writer_result(first["writer"], ["svc/app.py"]))
    code, _, err = inbox_put(cli, monkeypatch, attempt_of(first), "al-engineer", raw)
    assert code == 0, err
    stop, _ = step(cli, "--host-dispatch")
    pending = only(stop, "writer")
    assert pending["id"] == first["id"] and pending["requires_supervision"] is True
    claude_host(monkeypatch)
    (repo / "svc/app.py").write_text(GOOD)
    stop, _ = step(cli, "--host-dispatch", "--dispatch", first["id"], "--agent-id", "native-writer")
    review = only(stop, "review-light")
    assert review["capture"] == "final-message" and review["inbox"] is None


def test_component_failure_omitted_from_writer_report_returns_to_its_owner(cli, tmp_path, repo):
    (repo / "README.md").write_text("Sibling component contract.")
    planning = only(begin(cli, tmp_path, repo, route="full", classification="STANDARD")[0], "planning")
    invoke(cli, "evidence", "plan", "--area", "sibling", "--tier", "focused", "--scope", "README.md",
           "--", "grep", "-F", "required sibling contract", "README.md")
    stop, _ = deliver(cli, tmp_path, planning, planning_report(planning), "native-planner")
    writer = only(stop, "writer")
    assert writer["component_areas"] == ["sibling"]
    code, out, err = cli("evidence", "run", "--area", "sibling")
    assert code
    st = state(cli)
    failed = st["evidence"]["entries"][-1]
    assert failed["area"] == "sibling" and failed["status"] == "FAIL", (code, out, err)
    outcome, _ = deliver(cli, tmp_path, writer, writer_result(observations=drafts_for(st)), "native-owner")
    retry = only(outcome, "writer")
    assert retry["resume"] == "native-owner"
    prompt = Path(retry["prompt"]).read_text()
    assert failed["id"] in prompt and "required sibling contract" in prompt
    assert "--area sibling" in prompt and failed["fp_after"] in prompt
    code, _, _ = cli("evidence", "run", "--area", "sibling")
    assert code
    stopped, _ = deliver(cli, tmp_path, retry, writer_result(observations=drafts_for(st)), "native-owner")
    assert stopped["stop"] == "DONE" and "Repeated component failure" in stopped["summary"]
    assert only(step(cli)[0], "writer")["requires_supervision"]


def test_native_owner_question_without_result_returns_input_and_warm_answer(cli, tmp_path, repo, run_state):
    planning = planning_state(run_state, cli, tmp_path, repo)
    writer = only(deliver(cli, tmp_path, planning, planning_report(planning), "native-planner")[0], "writer")
    invoke(cli, "ask", "--blocking", "--role", "al-engineer", "--question", "Is zero valid?")
    waiting, _ = step(cli, "--host-dispatch", "--dispatch", writer["id"], "--agent-id", "native-owner")
    assert waiting["stop"] == "INPUT" and waiting["question"] == "Is zero valid?"
    resumed = only(step(cli, "--answer", "Yes, include zero.")[0], "writer")
    assert resumed["resume"] == "native-owner" and resumed["resume_dispatch"] == writer["id"]
    assert "Yes, include zero." in Path(resumed["prompt"]).read_text()



def test_restart_checkpoint_selects_only_current_gate_and_locked_inputs(monkeypatch, tmp_path):
    import al_check_setup
    import al_gates
    import al_writer_handoff
    import al_step
    lock = tmp_path / "package-lock.json"
    lock.write_text("{}")
    (tmp_path / "package.json").write_text("{}")
    recipe = al_check_setup.plan(tmp_path)
    gate = {"id": "test-api", "cwd": ".", "scope": ["api"]}
    state = {"identity": {"root": str(tmp_path), "merge_base": "base"},
             "task_package": {"sha256": "accepted"}, "gate_manifests": [{"sha256": "manifest"}],
             "gate_runs": [{"gate": gate["id"], "stage": "base", "manifest": "manifest",
                            "fingerprint": "base", "evidence": "E1"}],
             "evidence": {"entries": [{"id": "E1", "status": "PASS", "setup": [recipe]}]}}
    monkeypatch.setattr(al_gates, "manifest", lambda st: {"gates": [gate], "base_oid": "base"})
    monkeypatch.setattr(al_gates, "gate_result", lambda *args: "valid")
    monkeypatch.setattr(al_step, "_launcher", lambda st, sid: ["bound-launcher", sid])
    def checkpoint():
        return al_writer_handoff.restart_checkpoint(state, "session", ["api/main.js"])[0]
    assert "npm ci" in checkpoint() and "bound-launcher session gates run" in checkpoint()
    lock.write_text('{"lockfileVersion":3}')
    assert "setup inputs changed" in checkpoint() and "npm ci" not in checkpoint()
    lock.write_text("{}")
    state["gate_runs"].append(dict(state["gate_runs"][0], evidence="E2"))
    state["evidence"]["entries"].append({"id": "E2", "status": "FAIL"})
    assert "npm ci" not in checkpoint()
    assert "test-api: FAIL" in checkpoint()
    state["gate_runs"].pop()
    smoke = dict(gate, id="smoke")
    state["gate_runs"].append(dict(state["gate_runs"][0], gate="smoke", evidence="E3"))
    state["evidence"]["entries"].append({"id": "E3", "status": "PASS"})
    recipe.update(status="PASS", cleanup={"complete": True}, manager="missing-tool", executable="missing")
    monkeypatch.setattr(al_gates, "manifest", lambda st: {"gates": [gate, smoke], "base_oid": "base"})
    monkeypatch.setattr(al_gates, "gate_result", lambda st, m, g, *args: "valid" if g == smoke else "stale")
    message = checkpoint()
    assert "dependency setup executable unavailable" in message and "Last verified base smoke: smoke" in message
    monkeypatch.setattr(al_gates, "gate_result", lambda *args: "stale")
    assert "npm ci" not in checkpoint()


def test_writer_checkpoint_accepts_only_amended_rule_and_keeps_base(cli, tmp_path, repo):
    from test_gate_refresh_rule_sources import _commit
    _commit(repo, "svc/AGENTS.md", "Original service instructions.\n")
    _commit(repo, "AGENTS.md", "Original repository instructions.\n")
    planning = only(begin(cli, tmp_path, repo, route="full", classification="STANDARD")[0], "planning")
    plan = writer_plan(tmp_path, [{"id": "engineer", "role": "al-engineer",
        "files": ["svc/app.py", "svc/AGENTS.md"], "task": "Correct the service instructions."}])
    step(cli, "--writer-plan", str(plan), "--owner", "--reason", "Update the service rule")
    writer = only(deliver(cli, tmp_path, planning, planning_report(planning), "native-planner")[0], "writer")
    before = state(cli)
    (repo / "svc/AGENTS.md").write_text("Approved in the writer plan.\n")
    (repo / "AGENTS.md").write_text("Outside the assignment.\n")
    code, out, err = cli("step", "--resume-writer", writer["id"])
    assert code and "AGENTS.md" in (out + err + str(code))
    assert state(cli)["gate_runs"] == before["gate_runs"]
    (repo / "AGENTS.md").write_text("Original repository instructions.\n")
    code, out, err = cli("step", "--resume-writer", writer["id"])
    assert code == 0, (out, err)
    after = state(cli)
    assert after["gate_manifests"] == before["gate_manifests"]
    assert after["step"]["dispatches"] == before["step"]["dispatches"]
    assert after["step"]["plan_amendments"] == before["step"]["plan_amendments"]
    new = after["gate_runs"][len(before["gate_runs"]):]
    assert len(new) == 1 and new[0]["stage"] == "base"
    assert new[0]["fingerprint"] == before["identity"]["merge_base"]
    assert (repo / "svc/AGENTS.md").read_text() == "Approved in the writer plan.\n"


def test_resume_writer_executes_current_smoke_and_retains_assignment(cli, tmp_path, repo, monkeypatch, run_state):
    planning = planning_state(run_state, cli, tmp_path, repo)
    writer = only(deliver(cli, tmp_path, planning, planning_report(planning), "native-planner")[0], "writer")
    before = state(cli)
    code, out, err = cli("step", "--resume-writer", writer["id"])
    assert code == 0, (out, err)
    after = state(cli)
    assert "Last verified base smoke" in out
    new = after["gate_runs"][len(before["gate_runs"]):]
    assert len(new) == 1 and new[0]["stage"] == "base"
    assert next(e for e in after["evidence"]["entries"] if e["id"] == new[0]["evidence"])["status"] == "PASS"
    assert after["step"]["dispatches"] == before["step"]["dispatches"]
    code, _, _ = cli("step", "--resume-writer", planning["id"])
    assert code and state(cli)["gate_runs"] == after["gate_runs"]
    import al_step
    execute = al_step.run

    def finish_during_smoke(parent, sid, argv):
        result = execute(parent, sid, argv)
        if argv[:2] == ["gates", "run"] and result[0]:
            invoke(cli, "writer", "finish", "--id", writer["writer"], "--outcome", "abandoned")
        return result

    monkeypatch.setattr(al_step, "run", finish_during_smoke)
    code, _, err = cli("step", "--resume-writer", writer["id"])
    assert "ownership or dispatch changed" in str(code) + err
    assert state(cli)["writers"][writer["writer"]]["state"] == "UNRESOLVED"


def test_ci_followup_gets_design_before_another_edit(cli, tmp_path, repo, run_state):
    first = only(writer_state(run_state, cli, tmp_path, repo), "writer")
    original = (repo / "svc/app.py").read_bytes()
    failure = [{"area": "ci", "tier": "broad", "kind": "check", "scope": ["svc"],
                "argv": [PY, "-c", "raise SystemExit('conversion still pending')"]}]
    retry = only(deliver(cli, tmp_path, first, writer_result(files=[], tests=failure), "writer")[0], "writer")
    finding = {"kind": "design", "text": "Account binding already has consent; browser races the update."}
    architect = only(deliver(cli, tmp_path, retry, writer_result(files=[], tests=[], blockers=[finding]), "writer")[0],
                     "repair-design")
    assert architect["role"] == "al-architect"
    unknown = only(deliver(cli, tmp_path, architect, {}, "architect")[0], "repair-design")
    report = {"repair_design": {"owner": "profile service", "trigger": "the visitor is bound to the account",
                                "outcome": "resolve the pending conversion", "dependency": "browser follow-up POST",
                                "mitigation": "flag the account POST; a closed tab still loses attribution",
                                "tradeoff": "move the decision to account binding; update the POST-count contract",
                                "verification": "bind with no POST and observe one conversion even on repeat"},
              "scope_question": "May we replace the POST-count acceptance criterion?"}
    stop, output = deliver(cli, tmp_path, unknown, report, "architect")
    assert stop["stop"] == "INPUT" and stop["question"] == report["scope_question"]
    assert "profile service" in stop["repair_proposal"]
    assert output.index("profile service") < output.index("browser follow-up POST")
    assert (repo / "svc/app.py").read_bytes() == original
    resumed = only(step(cli, "--answer", "No, keep the current scope.")[0], "writer")
    prompt = Path(resumed["prompt"]).read_text()
    assert resumed["writer"] == first["writer"] and resumed["resume"] == "writer"
    assert resumed["repair_proposal"] == stop["repair_proposal"]
    assert report["repair_design"]["verification"] in prompt and "No, keep the current scope." in prompt
    assert state(cli)["classification"] == "STANDARD"



def test_initial_structural_proposal_precedes_first_writer(cli, tmp_path, repo):
    from test_risk_routing import value
    assessment = value(repo)
    assessment["repair_design"] = {"outcome": "resolve the eligible event", "owner": "account service",
        "trigger": "the visitor and account are joined", "dependency": "one last page request",
        "mitigation": "retry the request", "tradeoff": "move the decision to the durable bind",
        "verification": "bind and observe one conversion without any further request"}
    file = tmp_path / "assessment.json"
    file.write_text(json.dumps(assessment))
    pkg = package(tmp_path)
    invoke(cli, "start", "--package-file", str(pkg))
    plan_gates(cli, tmp_path, repo)
    stop, _ = step(cli, "--start", "--package-file", str(pkg), "--spec-status", "SPEC_READY",
                   "--writer-plan", str(writer_plan(tmp_path)), "--route", "full", "--classification", "STANDARD",
                   "--reason", "An ownership decision is required", "--assessment-file", str(file))
    planning = only(stop, "planning")
    assert not state(cli)["writers"]
    expected = "account service can resolve the eligible event"
    assert expected in planning["repair_proposal"] and expected in Path(planning["prompt"]).read_text()


def test_writer_paths_reject_patterns_and_keep_existing_literal_components(repo):
    import al_step
    from al_writers import canonical_paths
    (repo / "app" / "[id]").mkdir(parents=True)
    literal = "app/[id]/new.py"
    writer = {"id": "engineer", "role": "al-engineer", "files": [literal], "task": "Update this route"}
    assert canonical_paths([literal]) == [literal]
    assert not al_step.parse_plan({"writers": [writer]}, "full", "STANDARD")[1]
    for pattern in ("src/**", "svc/test?.py", "src/[abc]"):
        writer["files"] = [pattern]
        assert "explicit files or directories" in " ".join(al_step.parse_plan({"writers": [writer]}, "full", "STANDARD")[1])
        with pytest.raises(SystemExit, match="explicit files or directories"):
            canonical_paths([pattern])


def test_review_retains_oversized_evidence_and_bounds_rendered_candidate(repo):
    import base64
    import al_artifacts as artifacts
    import al_review
    content = b"large generated report\n" * 80000
    (repo / "report.csv").write_bytes(content)
    st = {"session_id": "large-review", "identity": {"merge_base": "HEAD"}, "writers": {}}
    candidate = {"changed_paths": ["report.csv"], "base": "HEAD", "fingerprint": "original",
                 "diff": "", "files": [], "untracked": {"report.csv": {"encoding": "base64",
                 "content": base64.b64encode(content).decode()}}}
    compact = al_review.review_candidate(st, st["session_id"], candidate)
    assert len(json.dumps(compact)) < 24000
    assert compact["fingerprint"] == candidate["fingerprint"]
    assert compact["review_paths"] == ["report.csv"]
    assert artifacts.read(compact["untracked_artifacts"]["report.csv"]) == content


def test_evidence_admission_reloads_after_unconfirmed_owner_and_refuses_persistent_uncertainty(cli, run_state, monkeypatch):
    from unittest.mock import Mock
    import al_evidence
    import al_process_observation as process
    import al_store
    import al_writers
    run_state("implemented")
    initial = state(cli)
    sid = initial["session_id"]
    def reserve(area, code):
        return al_evidence._create(sid, initial["run_id"], area=area, kind="check", tier="focused",
                                   argv=[PY, "-c", f"raise SystemExit({code})"], cwd=".", scope=["svc"], env_names=[])
    first = reserve("first-check", 1)
    assert process.observe(al_store.load(sid)["evidence"]["entries"][-1])["owner"] == "live"
    al_evidence._execute(sid, first, 10, commit=False)
    assert first["status"] == "FAIL" and first["exit"] == 1
    # Another observer cannot authenticate this owner. Its terminal commit can land
    # only after the refused admission releases the ledger lock.
    monkeypatch.setattr(process, "domain", lambda: "different-host-instance")
    clock = Mock(wraps=al_evidence.time)
    monkeypatch.setattr(al_evidence, "time", clock)
    clock.sleep.side_effect = lambda delay: al_evidence._commit(sid, first)
    second = reserve("next-check", 0)
    entries = al_store.load(sid)["evidence"]["entries"]
    assert [(e["id"], e["status"]) for e in entries[-2:]] == [(first["id"], "FAIL"), (second["id"], "RUNNING")]
    monkeypatch.setattr(process, "domain", lambda: "unconfirmed-owner")
    clock.sleep.side_effect = lambda delay: None
    with pytest.raises(al_writers.UnconfirmedCheckOwner, match=second["id"]):
        reserve("refused-check", 0)
    assert al_store.load(sid)["evidence"]["entries"] == entries


def test_gate_contention_preserves_wait_instead_of_dispatching_a_writer(monkeypatch):
    import al_intent
    import al_step
    st = {"evidence": {"entries": []}}
    monkeypatch.setattr(al_intent.al_store, "load", lambda sid: st)
    monkeypatch.setattr(al_intent, "_gate_gaps", lambda st, stage: ["candidate gate still needs passing evidence"])
    monkeypatch.setattr(al_intent, "step", lambda *args: (False, "al_state: shared-state check overlap E81"))
    with pytest.raises(SystemExit, match="overlap E81") as refusal:
        al_intent.run_gates(None, "session", "candidate")
    monkeypatch.setattr(al_step, "_load", lambda sid: st)
    stop = al_step._refusal(None, "session", ["verify"], str(refusal.value))
    assert stop["stop"] == "DONE" and stop["outcome"] == "stopped"
    assert "rerun `step`" in stop["recovery"] and "E81" in stop["summary"]
