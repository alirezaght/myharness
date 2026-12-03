"""The AL light route (#184): small, fully specified tasks on a runtime-enforced route.

A light run keeps the spec gate, task package, repository gates, one writer, a broad evidence check
and ONE AL-Architect light review that itemises the specification itself and can block. It skips
planning admission, behaviour obligations and the comparison stage, and escalates (recorded) to the
full STANDARD route on a second block, a change beyond the size limits, a new unit or the owner's
request. The full route is unchanged.

Rules are proved through the decision functions (`al_light`, `al_light_review`) against a genuine
issued light run, with one public journey per outcome.
"""
import json
import sys
from pathlib import Path

import pytest

from hook_regression_helpers import applicable_manifest, invoke

SPEC = ("Add a parse_quantity helper to the service. "
        "It returns the integer quantity for a numeric string. "
        "It raises ValueError for a negative quantity.")
REQUIREMENTS = [
    ("R-1", "Add a parse_quantity helper to the service."),
    ("R-2", "It returns the integer quantity for a numeric string."),
    ("R-3", "It raises ValueError for a negative quantity."),
]


def state(cli):
    return json.loads(cli("show")[1])


def light_run(cli, tmp_path, repo, spec=SPEC, owner=False, paths=("svc/app.py",)):
    """start -> spec-gate -> classify LIGHT -> gates plan/base -> evidence plan (no planning)."""
    invoke(cli, "start", "--spec", spec)
    invoke(cli, "spec-gate", "SPEC_READY")
    args = ["classify", "LIGHT", "--designer", "no", "--implementers", "al-engineer",
            "--reason", "small and fully specified helper"]
    code, out, err = invoke(cli, *(args + (["--owner"] if owner else [])))
    # One applicable gate, so approval needs real base and candidate gate runs.
    manifest = applicable_manifest(state(cli), repo, argv=[sys.executable, "-c", "print('gate ok')"],
                                   anticipated_paths=tuple(p for p in paths if p != "svc/app.py"))
    gates = tmp_path / "gates.json"
    gates.write_text(json.dumps(manifest))
    # cli.raw: the suite's legacy wrapper would try to admit planning after `gates plan`.
    invoke(cli.raw, "gates", "plan", "--file", str(gates))
    invoke(cli, "gates", "run", "--stage", "base")
    invoke(cli, "evidence", "plan", "--area", "suite", "--tier", "broad", "--kind", "check", "--scope", "svc",
           "--", sys.executable, "-m", "compileall", "-q", "svc")
    return out


def implement(cli, repo, files=("svc/app.py",), content=None, writer="engineer"):
    invoke(cli, "writer", "start", "--id", writer, "--role", "al-engineer", "--files", ",".join(files))
    for name in files:
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content or ("def parse_quantity(text):\n    value = int(text)\n"
                                    "    if value < 0:\n        raise ValueError(text)\n    return value\n"))
    invoke(cli, "writer", "finish", "--id", writer, "--outcome", "success")


def light_report(cli, findings=(), statuses=None, prior_resolutions=(), requirements=None, **overrides):
    st = state(cli)
    review = st["review"]
    packet_ref = review["packets"]["light"]
    content = json.loads(Path(packet_ref["stored_path"]).read_bytes())
    attempt = content["attempt"]
    evidence = [e["id"] for e in st["evidence"]["entries"] if e["area"] == "suite" and e["status"] == "PASS"][-1:]
    statuses = statuses or {}
    rows = requirements if requirements is not None else [
        {"id": rid, "criterion": "AC-01", "text": text, "status": statuses.get(rid, "SATISFIED"),
         "rationale": "The helper implements the quoted requirement.", "locations": ["svc/app.py:1"],
         "evidence": evidence} for rid, text in REQUIREMENTS]
    blocking = any(f["severity"] == "BLOCKING" for f in findings)
    report = {
        "schema_version": 1, "kind": "light-review-v1", "stage": "light", "review_id": review["id"],
        "reviewer_role": "al-architect", "model": attempt["model"], "invocation_id": review["id"] + "-light",
        "attempt_id": attempt["attempt_id"], "candidate_hash": review["candidate"]["fingerprint"],
        "task_hash": content["task_hash"], "packet_hash": packet_ref["sha256"],
        "inspected_artifacts": [packet_ref["sha256"]], "requirements": rows, "findings": list(findings),
        "prior_resolutions": list(prior_resolutions),
        "counterexample_search": [{
            "requirement_ids": [row["id"] for row in rows] or ["R-1"],
            "scenario": "A negative quantity accepted silently would contradict R-3.",
            "inspected_locations": ["svc/app.py:1"], "evidence": evidence,
            "result": "found" if blocking else "none_found",
            "rationale": "The candidate and its passing check were inspected."}],
        "status": "CHANGES_REQUIRED" if blocking else "APPROVED",
    }
    report.update(overrides)
    return report


def submit(cli, tmp_path, report, ok=True, name="light-report.json"):
    path = tmp_path / name
    path.write_text(json.dumps(report))
    return invoke(cli, "review-result", "--file", str(path), ok=ok)


def to_review(cli, tmp_path, repo, **kwargs):
    light_run(cli, tmp_path, repo, **kwargs)
    implement(cli, repo)
    code, out, err = invoke(cli, "verify")
    invoke(cli, "review-packet", "--stage", "light")
    return out


BLOCKER = {"id": "LF-1", "source": "R-3", "severity": "BLOCKING",
           "description": "A negative quantity is accepted instead of raising ValueError."}


def test_light_happy_path_reaches_approved_without_planning_or_comparison(cli, tmp_path, repo):
    out = light_run(cli, tmp_path, repo)
    assert "Task classification: LIGHT" in out and "next:" in out
    implement(cli, repo)
    code, out, err = invoke(cli, "verify")
    assert "light review R1 started" in out and "`review-packet --stage light`" in out
    st = state(cli)
    assert st["classification"] == "SMALL" and st["light"]["status"] == "active"
    assert st["proof_admission"]["status"] == "pending" and "planning_authorship" not in st
    assert "behavior_observations" not in st
    code, out, err = invoke(cli, "review-packet", "--stage", "light")
    packet = json.loads(out)["content"]
    assert packet["kind"] == "light-review-packet-v1"
    assert {item["reference"] for item in packet["knowledge"]["items"]} == {
        "packet:#/task_package", "packet:#/amendments", "packet:#/candidate",
        "packet:#/repository_review_rules", "packet:#/evidence", "packet:#/gates",
        "packet:#/unverified", "packet:#/coverage", "packet:#/rework_recovery_lineage",
    }
    assert "corpus retrieval refused" in packet["knowledge_metadata"]["source_basis"]
    assert packet["knowledge_metadata"]["observation"] == "prepared; host delivery and model use unobserved"
    assert packet["candidate"]["diff"] and packet["criteria"] == ["AC-01"]
    assert "behavior" not in packet
    assert packet["coverage"] == {"blockers": [], "notes": []}
    code, out, err = submit(cli, tmp_path, light_report(cli))
    assert "next: `approved`" in out
    code, out, err = invoke(cli, "approved")
    st = state(cli)
    assert st["status"] == "APPROVED" and st["approval"]["route"] == "light"
    assert st["approval"]["light"] == st["review"]["light"] and "comparison" not in st["approval"]
    assert [entry["status"] for entry in st["light"]["reviews"]] == ["APPROVED"]


# ---------------------------------------------------------------- shared states and helpers

def loaded(cli):
    import al_store
    return al_store.load(state(cli)["session_id"])


def refusal(call, *args):
    with pytest.raises(SystemExit) as exc:
        call(*args)
    return str(exc.value.code)


def planned_state(run_state, cli, tmp_path, repo):
    """A light run with gates planned and base-run and a broad check planned (phase PLANNING)."""
    run_state("light-planned", lambda: light_run(cli, tmp_path, repo))


def packet_state(run_state, cli, tmp_path, repo):
    """A light run whose R1 light packet is issued (stage light)."""
    run_state("light-packet", lambda: to_review(cli, tmp_path, repo))


def test_authored_review_assembles_only_fixed_fields_and_keeps_proof(cli, tmp_path, repo, run_state):
    from al_light_review import AUTHORED_FIELDS, AUTHORED_KIND

    packet_state(run_state, cli, tmp_path, repo)
    legacy = light_report(cli)
    report = {key: legacy[key] for key in AUTHORED_FIELDS}
    report["kind"] = AUTHORED_KIND
    invalid = dict(report, criteria=["AC-01"], inspected_artifacts=[{"sha256": report["packet_hash"]}])
    del invalid["invocation_id"]
    invalid["requirements"] = [dict(report["requirements"][0], evidence=[], locations=[])]
    error, _, _ = submit(cli, tmp_path, invalid, ok=False)
    assert "criteria: unexpected field" in error
    assert "inspected_artifacts: expected array of strings" in error
    assert "invocation_id: required" in error
    assert "requirements[0].evidence: expected one or more strings" in error
    assert "requirements[0].locations: expected one or more strings" in error
    error, _, _ = submit(cli, tmp_path, dict(report, packet_hash="0" * 64), ok=False)
    assert "does not match the issued packet" in error
    error, _, _ = submit(cli, tmp_path, dict(report, inspected_artifacts=[]), ok=False)
    assert "requires inspected packet provenance" in error
    error, _, _ = submit(cli, tmp_path, dict(report, policy_citations=["unissued.md"]), ok=False)
    assert "policy_citations must name paths captured" in error

    submit(cli, tmp_path, report)
    _, out, _ = submit(cli, tmp_path, report)
    assert "identical resubmission" in out
    review = state(cli)["review"]
    canonical = json.loads(Path(review["light"]["stored_path"]).read_bytes())
    original = json.loads(Path(review["light_authored"]["stored_path"]).read_bytes())
    assert original == report
    assert {key: canonical[key] for key in legacy} == legacy
    invoke(cli, "approved")
    assert state(cli)["status"] == "APPROVED"


def reviewed_state(run_state, cli, tmp_path, repo):
    """A light run whose R1 light review is saved with no findings (ready for `approved`)."""
    def build():
        to_review(cli, tmp_path, repo)
        submit(cli, tmp_path, light_report(cli))
    run_state("light-reviewed", build)


def blocked_state(run_state, cli, tmp_path, repo):
    """A light run whose R1 light review is saved with one blocking finding."""
    def build():
        to_review(cli, tmp_path, repo)
        submit(cli, tmp_path, light_report(cli, findings=[BLOCKER], statuses={"R-3": "UNSATISFIED"}))
    run_state("light-blocked", build)


def second_block(cli, tmp_path, repo):
    """From light-blocked: correction, a writer fix, verify, and R2 blocking again."""
    code, out, err = invoke(cli, "correction")
    assert "next: `writer start" in out
    implement(cli, repo, writer="fix", content="def parse_quantity(text):\n    return int(text)\n\n# fix\n")
    invoke(cli, "verify")
    invoke(cli, "review-packet", "--stage", "light")
    still = {"id": "LF-1", "source": "R-3", "status": "unresolved", "rationale": "Negative input is still accepted."}
    report = light_report(cli, findings=[dict(BLOCKER)], statuses={"R-3": "UNSATISFIED"},
                          prior_resolutions=[still])
    return submit(cli, tmp_path, report, name="second-report.json")


# ---------------------------------------------------------------- classification

def test_classify_light_refuses_designer_writers_reason_and_unready_specs(cli, tmp_path):
    invoke(cli, "start", "--spec", SPEC)
    base = ["classify", "LIGHT", "--reason", "small and fully specified helper"]
    code, out, err = invoke(cli, *base, "--designer", "no", ok=False)
    assert "spec-gate SPEC_READY" in str(code) + out + err
    invoke(cli, "spec-gate", "SPEC_READY")
    for extra, needle in ((["--designer", "yes"], "no Designer"),
                          (["--designer", "no", "--implementers", "al-engineer,al-builder"], "exactly one writer"),
                          (["--designer", "no", "--hard-part", "algorithm:x"], "full route")):
        code, out, err = invoke(cli, *base, *extra, ok=False)
        assert needle in str(code) + out + err
    code, out, err = invoke(cli, "classify", "LIGHT", "--designer", "no", ok=False)
    assert "--reason" in str(code) + out + err
    assert state(cli)["classification"] is None and "light" not in state(cli)
    code, out, err = invoke(cli, *base, "--designer", "no", "--owner")
    assert "the owner's explicit choice" in out and "AL · next:" in out
    st = state(cli)
    assert st["light"]["source"] == "owner" and st["classification"] == "SMALL"
    # The light route is left only by a recorded escalation, never by a silent reclassification.
    code, out, err = invoke(cli, "classify", "STANDARD", "--designer", "no", ok=False)
    assert "escalate --reason" in str(code) + out + err
    code, out, err = invoke(cli, "planning", "packet", ok=False)
    assert "no planning admission" in str(code) + out + err
    invoke(cli, "escalate", "--reason", "the owner wants full AL after all")
    code, out, err = invoke(cli, "classify", "SMALL", "--designer", "no", ok=False)
    assert "takes the full STANDARD" in str(code) + out + err
    assert state(cli)["classification"] == "STANDARD"


def test_harness_driven_runs_keep_the_full_route(cli, tmp_path):
    package = {"original_request": SPEC, "accepted_spec": SPEC, "acceptance": {"text": SPEC, "source": "harness"},
               "constraints": [], "ticket": {"present": False, "reason": "none"}, "criteria": ["AC-01"],
               "invariants": [], "routing_override": {"source": "explicit developer classification",
                                                      "classification": "SMALL"}}
    path = tmp_path / "package.json"
    path.write_text(json.dumps(package))
    invoke(cli, "start", "--package-file", str(path))
    invoke(cli, "spec-gate", "SPEC_READY")
    code, out, err = invoke(cli, "classify", "LIGHT", "--designer", "no", "--reason", "small", "--owner", ok=False)
    assert "Harness-driven run keeps the full route" in str(code) + out + err
    import al_light
    assert al_light.harness_bound({"integration": {}}, {}) and not al_light.harness_bound({}, {})
    assert al_light.harness_bound({}, {"implementation_risk": {"assessment": {}}})


# ---------------------------------------------------------------- light review validation

def test_light_review_validation_refuses_each_malformed_requirement_list(cli, tmp_path, repo, run_state):
    packet_state(run_state, cli, tmp_path, repo)
    import al_light_review as Review
    st = loaded(cli)
    assert Review.validate(st, light_report(cli)) == (0, 0)  # control: the genuine report is accepted

    def rows():
        return light_report(cli)["requirements"]

    def without(index, key):
        value = rows()
        del value[index][key]
        return value

    def changed(index, **fields):
        value = rows()
        value[index].update(fields)
        return value

    whole = [{"id": "R-1", "criterion": "AC-01", "text": SPEC, "status": "SATISFIED", "rationale": "All of it.",
              "locations": ["svc/app.py:1"], "evidence": rows()[0]["evidence"]}]
    cases = {
        "empty list": ([], "non-empty itemised list"),
        "single catch-all": (whole, "catch-all requirement is refused"),
        "single row of two statements": ([dict(whole[0], text=REQUIREMENTS[0][1] + " " + REQUIREMENTS[1][1])],
                                         "catch-all requirement is refused"),
        "catch-all among others": (whole + [dict(rows()[0], id="R-9", text="It returns the integer quantity")],
                                   "catch-all requirement is refused"),
        "statement not covered": (rows()[:2], "do not cover every statement of the specification"),
        "missing status": (without(0, "status"), "lacks status"),
        "missing evidence": (without(1, "evidence"), "lacks evidence"),
        "empty evidence": (changed(1, evidence=[]), "evidence must list passing ledger ids; accepted: E"),
        "unknown evidence": (changed(0, evidence=["E999"]), "evidence must list passing ledger ids; accepted: E"),
        "bad status": (changed(0, status="DONE"), "SATISFIED, UNSATISFIED or NOT_APPLICABLE"),
        "text not in package": (changed(2, text="It raises KeyError for a missing quantity."),
                                "does not appear in the task package"),
        "repeated text": (changed(1, text=REQUIREMENTS[0][1]), "repeats another requirement"),
        "unknown criterion": (changed(0, criterion="AC-09"), "unknown criterion"),
        "uncovered criterion": ([{k: v for k, v in r.items() if k != "criterion"} for r in rows()],
                                "cover every task package criterion"),
    }
    for name, (requirements, needle) in cases.items():
        report = light_report(cli, requirements=requirements)
        assert needle in refusal(Review.validate, st, report), name
    unsatisfied = light_report(cli, statuses={"R-3": "UNSATISFIED"}, status="CHANGES_REQUIRED")
    assert "UNSATISFIED requirement requires a linked blocking finding: R-3" in refusal(Review.validate, st, unsatisfied)
    # A requirement may quote part of a statement; together the rows reach every statement.
    split = rows()[:2] + [dict(rows()[2], text="It raises ValueError"),
                          dict(rows()[2], id="R-4", text="for a negative quantity.")]
    split_report = light_report(cli, requirements=split)
    split_report["counterexample_search"][0]["requirement_ids"] = ["R-1", "R-2", "R-3", "R-4"]
    assert Review.validate(st, split_report) == (0, 0)
    assert Review.requirement_statements("# Title\n- Add a parse helper now\n```\nx\n```\nOne. Two words. Three more words here.") == [
        "Add a parse helper now", "Three more words here."]
    narrow = light_report(cli)
    narrow["counterexample_search"][0]["requirement_ids"] = ["R-1"]
    assert "omits requirement(s): R-2, R-3" in refusal(Review.validate, st, narrow)
    approving = light_report(cli, findings=[BLOCKER], statuses={"R-3": "UNSATISFIED"}, status="APPROVED")
    assert "cannot approve" in refusal(Review.validate, st, approving)
    resolved = light_report(cli, findings=[dict(BLOCKER, resolution={"status": "fixed"})])
    assert "carry no resolution" in refusal(Review.validate, st, resolved)
    assert Review.validate(st, light_report(cli, findings=[BLOCKER], statuses={"R-3": "UNSATISFIED"})) == (1, 0)
    # A single-statement specification may have a single requirement; only a catch-all is refused.
    import al_light
    assert len(Review._statements(SPEC)) == 3 and len(Review._statements(REQUIREMENTS[0][1])) == 1
    # The public command refuses an invalid report without saving it.
    submit(cli, tmp_path, light_report(cli, requirements=[]), ok=False)
    assert state(cli)["review"]["stage"] == "light" and state(cli)["light"]["reviews"] == []


def test_itemised_package_criteria_with_text_take_precedence(cli, tmp_path, repo):
    criterion = "AC-01 parse_quantity raises ValueError for a negative quantity"
    package = {"original_request": SPEC, "accepted_spec": SPEC, "acceptance": {"text": SPEC, "source": "ticket"},
               "constraints": [], "ticket": {"present": False, "reason": "none"}, "criteria": [criterion],
               "invariants": []}
    path = tmp_path / "package.json"
    path.write_text(json.dumps(package))
    invoke(cli, "start", "--package-file", str(path))
    invoke(cli, "spec-gate", "SPEC_READY")
    invoke(cli, "classify", "LIGHT", "--designer", "no", "--reason", "small and fully specified helper")
    manifest = applicable_manifest(state(cli), repo, argv=[sys.executable, "-c", "print('gate ok')"])
    (tmp_path / "gates.json").write_text(json.dumps(manifest))
    invoke(cli.raw, "gates", "plan", "--file", str(tmp_path / "gates.json"))
    invoke(cli, "gates", "run", "--stage", "base")
    invoke(cli, "evidence", "plan", "--area", "suite", "--tier", "broad", "--kind", "check", "--scope", "svc",
           "--", sys.executable, "-m", "compileall", "-q", "svc")
    implement(cli, repo)
    invoke(cli, "verify")
    invoke(cli, "review-packet", "--stage", "light")
    import al_light_review as Review
    st = loaded(cli)
    spec_only = light_report(cli)
    for row in spec_only["requirements"]:
        row["criterion"] = criterion
    assert "needs its own requirement quoting it" in refusal(Review.validate, st, spec_only)
    quoted = light_report(cli)
    for row in quoted["requirements"]:
        row["criterion"] = criterion
    quoted["requirements"].append(dict(quoted["requirements"][0], id="C-1", text=criterion))
    quoted["counterexample_search"][0]["requirement_ids"].append("C-1")
    assert Review.validate(st, quoted) == (0, 0)


# ---------------------------------------------------------------- approval

def test_every_light_approval_gap_blocks_approval(cli, tmp_path, repo, run_state):
    reviewed_state(run_state, cli, tmp_path, repo)
    import copy
    import al_light
    import al_proof_json as J
    import al_review
    st = loaded(cli)
    assert al_review.approval_gaps(st) == []  # control: the saved APPROVED light review approves

    def gaps(mutate):
        value = copy.deepcopy(st)
        mutate(value)
        return " | ".join(map(str, al_review.approval_gaps(value)))

    def stage(value): value["review"]["stage"] = "light"
    assert "latest Architect light review incomplete" in gaps(stage)

    def broad(value): value["evidence"]["plan"]["suite"]["tier"] = "focused"
    assert "('evidence plan', 'EMPTY')" in gaps(broad)

    def gate(value): value["gate_runs"] = [r for r in value["gate_runs"] if r["stage"] != "candidate"]
    assert "candidate gate imports-root requires passing evidence" in gaps(gate)

    late = copy.deepcopy(st)
    late["writers"]["late"] = dict(late["writers"]["engineer"], id="late", state="ACTIVE")
    assert "light route: writer(s) still ACTIVE: late" in " ".join(al_light.approval_gaps(late))

    def files(value): value["review"]["candidate"]["changed_paths"] = ["svc/f%d.py" % i for i in range(9)]
    assert "9 changed files exceed the light limit of 8" in gaps(files)

    def lines(value):
        value["review"]["candidate"]["diff"] += "@@ -0,0 +1,401 @@\n" + "+x\n" * 401
    assert "changed non-test lines exceed the light limit of 400" in gaps(lines)

    def test_lines(value):
        value["review"]["candidate"]["diff"] += ("diff --git a/tests/test_x.py b/tests/test_x.py\n--- a/tests/test_x.py\n"
                                                 "+++ b/tests/test_x.py\n@@ -0,0 +1,500 @@\n" + "+x\n" * 500)
    assert "light limit exceeded" not in gaps(test_lines)

    def code_lines(value):  # the same 500 lines under a code path do exceed the limit
        value["review"]["candidate"]["diff"] += ("diff --git a/svc/x.py b/svc/x.py\n--- a/svc/x.py\n"
                                                 "+++ b/svc/x.py\n@@ -0,0 +1,500 @@\n" + "+x\n" * 500)
    assert "changed non-test lines exceed the light limit of 400" in gaps(code_lines)

    stale = J.snapshot(st["session_id"], dict(J.read(st["light"]["authority"]), criteria=["AC-02"]), "light-authority-v1")
    def authority(value): value["light"]["authority"] = stale
    # Both the explicit authority check and the light review's own revalidation refuse it.
    assert "light authority invalid" in gaps(authority) and "light review artifact invalid" in gaps(authority)

    listed = J.snapshot(st["session_id"], [], "light-requirements-v1")
    def requirements(value): value["light"]["requirements"] = listed
    assert "light requirement list differs" in gaps(requirements)

    harness = copy.deepcopy(st)
    harness["integration"] = {}
    assert "Harness-driven run cannot approve" in " ".join(al_light.approval_gaps(harness))


def test_a_blocking_light_review_refuses_approval_and_routes_to_correction(cli, tmp_path, repo, run_state):
    blocked_state(run_state, cli, tmp_path, repo)
    st = state(cli)
    assert st["findings"]["blocking"] == 1 and st["light"]["blocks"] == 1
    code, out, err = invoke(cli, "approved", ok=False)
    assert "light review has blocking findings" in str(code) + out + err
    code, out, err = invoke(cli, "next")
    assert "`correction`" in out and "escalates" in out
    # The light correction admits one writer, like the route.
    code, out, err = invoke(cli, "correction", "--route", "al-engineer,al-builder", ok=False)
    assert "the light route admits one writer" in str(code) + out + err
    assert state(cli)["status"] == "RUNNING" and state(cli)["phase"] == "REVIEW"
    assert state(cli)["correction_iteration"] == 0


# ---------------------------------------------------------------- size limits and units

def test_size_limits_are_inclusive_bounds_on_the_measured_candidate(cli, tmp_path, repo):
    import al_light
    assert al_light.limit_gaps({"files": 8, "lines": 400, "new_units": []}) == []
    assert [t for t, _ in al_light.limit_gaps({"files": 9, "lines": 400, "new_units": []})] == ["size"]
    assert [t for t, _ in al_light.limit_gaps({"files": 8, "lines": 401, "new_units": []})] == ["size"]
    assert [t for t, _ in al_light.limit_gaps({"files": 1, "lines": 1, "new_units": ["pkg"]})] == ["new-unit"]
    invoke(cli, "start", "--spec", SPEC)
    (repo / "svc/big.py").write_text("x = 1\n" * 399)
    (repo / "svc/app.py").write_text("x = 2\n")  # one removed and one added line
    st = loaded(cli)
    size = al_light.measure(st)
    assert (size["files"], size["lines"]) == (2, 401) and size["new_units"] == []
    diff = "diff --git a/s.sql b/s.sql\n--- a/s.sql\n+++ b/s.sql\n@@ -1 +1 @@\n--- comment\n+++ comment\n"
    assert al_light.changed_lines({"diff": diff, "untracked": {}}) == 2


def test_test_files_count_toward_the_file_limit_but_not_the_line_limit(cli, tmp_path, repo):
    """A small change with a thorough suite stays light; code lines alone are limited (#184)."""
    import al_light
    invoke(cli, "start", "--spec", SPEC)
    (repo / "svc/feature.py").write_text("x = 1\n" * 400)
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "tests/test_feature.py").write_text("assert True\n" * 500)
    (repo / "tests/conftest.py").write_text("y = 1\n" * 20)
    size = al_light.measure(loaded(cli))
    assert (size["files"], size["lines"], size["test_lines"]) == (3, 400, 520)
    assert al_light.limit_gaps(size) == []
    (repo / "svc/feature.py").write_text("x = 1\n" * 401)  # code beyond the limit still escalates
    size = al_light.measure(loaded(cli))
    assert [r for _, r in al_light.limit_gaps(size)] == ["401 changed non-test lines exceed the light limit of 400"]
    for i in range(6):  # test files still count as files
        (repo / ("tests/test_more%d.py" % i)).write_text("assert True\n")
    size = al_light.measure(loaded(cli))
    assert size["files"] == 9 and "9 changed files exceed the light limit of 8" in [r for _, r in al_light.limit_gaps(size)]


def test_test_lines_have_their_own_backstop_and_quoted_paths_are_measured(cli, tmp_path, repo):
    """Test-looking paths cannot carry an unbounded change, and a non-ASCII tracked path
    (git C-quotes it in the diff header) is measured under its real name, not crashed on."""
    import subprocess
    import al_light
    (repo / "svc/café.py").write_text("x = 1\n")
    subprocess.run(["git", "add", "svc/café.py"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "non-ascii"], cwd=repo, check=True)
    invoke(cli, "start", "--spec", SPEC)
    (repo / "svc/café.py").write_text("x = 1\n" + "y = 2\n" * 10)
    (repo / "tests").mkdir(exist_ok=True)
    (repo / "tests/test_big.py").write_text("assert True\n" * 1200)
    size = al_light.measure(loaded(cli))
    assert (size["lines"], size["test_lines"]) == (10, 1200) and al_light.limit_gaps(size) == []
    (repo / "tests/test_big.py").write_text("assert True\n" * 1201)
    size = al_light.measure(loaded(cli))
    assert [r for _, r in al_light.limit_gaps(size)] == ["1201 changed test lines exceed the light limit of 1200"]
    header = 'diff --git "a/svc/caf\\303\\251.py" "b/svc/caf\\303\\251.py"'
    assert al_light._diff_path(header) == "svc/café.py"
    assert al_light._diff_path('diff --git "a/q\\"t.py" "b/q\\"t.py"') == 'q"t.py'
    assert al_light.is_test(None) is False


def test_test_paths_follow_common_layouts_and_names_without_catching_lookalikes():
    import al_light
    tests = ["tests/test_app.py", "test/a.py", "src/test/java/AppTest.java", "web/__tests__/a.js", "spec/a_spec.rb",
             "fixtures/data.json", "conftest.py", "pkg/handler_test.go", "web/a.test.ts", "web/a.spec.tsx",
             "pkg/testdata/golden.txt", "tests/fixtures/a.json"]
    # Nested spec/specs/fixtures directories are often code or runtime data, so they stay code.
    code = ["svc/app.py", "contest.py", "latest/x.py", "attestation.py", "pytest.ini", "spec.md", "testing.py",
            "inventory/__init__.py", "pkg/spec/schema.go", "api/specs/openapi.yaml", "app/fixtures/initial.json"]
    assert [p for p in tests if not al_light.is_test(p)] == []
    assert [p for p in code if al_light.is_test(p)] == []


def test_new_units_count_against_the_base_tree_except_a_first_package(cli, tmp_path, repo):
    import al_light
    import subprocess
    invoke(cli, "start", "--spec", SPEC)
    for name in ("newpkg/pyproject.toml", "newpkg/mod.py"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("[project]\nname='n'\n" if name.endswith(".toml") else "x = 1\n")
    st = loaded(cli)
    assert al_light.new_units(st, ["newpkg/mod.py", "newpkg/pyproject.toml", "svc/app.py"]) == ["newpkg"]
    assert al_light.new_units(st, ["svc/app.py"]) == []


def test_the_first_package_of_a_unitless_repository_is_not_new(cli, tmp_path, repo):
    import al_light
    import subprocess
    subprocess.run(["git", "rm", "-q", "pyproject.toml"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "unitless"], cwd=repo, check=True)
    invoke(cli, "start", "--spec", SPEC)
    for name in ("one/pyproject.toml", "two/package.json"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("{}\n")
    st = loaded(cli)
    assert al_light.new_units(st, ["one/pyproject.toml"]) == []
    assert al_light.new_units(st, ["one/pyproject.toml", "two/package.json"]) == ["one", "two"]


# ---------------------------------------------------------------- escalation

def test_a_change_beyond_the_file_limit_escalates_at_verify(cli, tmp_path, repo, run_state):
    planned_state(run_state, cli, tmp_path, repo)
    files = tuple("svc/f%d.py" % i for i in range(9))
    implement(cli, repo, files=files, content="x = 1\n")
    code, out, err = invoke(cli, "verify")
    assert "light route escalated to STANDARD (size)" in out and "AL · next: `planning packet`" in out
    st = state(cli)
    record = st["light"]["escalation"]
    assert st["light"]["status"] == "escalated" and st["classification"] == "STANDARD"
    assert record["trigger"] == "size" and "9 changed files" in record["reason"] and record["command"] == "verify"
    assert st["review"] is None and set(st["writers"]) == {"engineer"} and st["evidence"]["entries"]
    # The full route now needs planning admission before review.
    code, out, err = invoke(cli, "verify", ok=False)
    assert "proof admission pending" in str(code) + out + err


def test_a_new_unit_escalates_at_verify(cli, tmp_path, repo, run_state):
    planned_state(run_state, cli, tmp_path, repo)
    implement(cli, repo, files=("newpkg/pyproject.toml",), content="[project]\nname='newpkg'\n")
    code, out, err = invoke(cli, "verify")
    assert "light route escalated to STANDARD (new-unit)" in out
    assert state(cli)["light"]["escalation"]["reason"] == "the change creates new unit(s) newpkg"


def test_the_owner_can_escalate_at_any_point_and_it_is_recorded(cli, tmp_path, repo, run_state):
    planned_state(run_state, cli, tmp_path, repo)
    invoke(cli, "writer", "start", "--id", "engineer", "--role", "al-engineer", "--files", "svc/app.py")
    code, out, err = invoke(cli, "escalate", "--reason", "the owner wants the full review")
    assert "escalated to STANDARD (owner): the owner wants the full review" in out and "next:" in out
    st = state(cli)
    assert st["phase"] == "IMPLEMENTATION" and st["writers"]["engineer"]["state"] == "ACTIVE"
    assert st["light"]["escalation"]["trigger"] == "owner" and st["light"]["escalation"]["to_phase"] == "IMPLEMENTATION"
    code, out, err = invoke(cli, "escalate", "--reason", "again", ok=False)
    assert "not on the light route" in str(code) + out + err
    code, out, err = invoke(cli, "classify", "LIGHT", "--designer", "no", "--reason", "back", ok=False)
    assert "stays on the full route" in str(code) + out + err


def test_a_second_block_escalates_and_the_full_route_must_resolve_the_carried_finding(cli, tmp_path, repo, run_state):
    blocked_state(run_state, cli, tmp_path, repo)
    code, out, err = second_block(cli, tmp_path, repo)
    assert "light review R2 saved (CHANGES_REQUIRED, 1 blocking" in out
    assert "escalated to STANDARD (second-block)" in out and "1 open light finding(s) carried" in out
    st = state(cli)
    record = st["light"]["escalation"]
    assert st["phase"] == "CORRECTION" and st["classification"] == "STANDARD" and st["review"] is None
    assert [f["id"] for f in json.loads(Path(record["carried_findings"]["stored_path"]).read_bytes())] == ["LF-1"]
    assert len(record["light_reviews"]) == 2 and st["correction_iteration"] == 2
    # The planning Architect is given the carried findings with its packet.
    code, out, err = invoke(cli, "planning", "packet")
    assert [f["id"] for f in json.loads(out)["authoring"]["light_escalation"]["carried_findings"]] == ["LF-1"]
    from launcher_context import admit_planning
    admit_planning(cli.raw)
    assert state(cli)["proof_admission"]["status"] == "admitted"
    implement(cli, repo, writer="full-fix")
    invoke(cli, "evidence", "run", "--area", "suite")
    from launcher_context import observe_behavior
    observe_behavior(cli.raw)
    invoke(cli, "verify")
    st = state(cli)
    assert st["review"]["stage"] == "fresh" and "route" not in st["review"]
    from evidence_helpers import _review_report
    invoke(cli, "review-packet", "--stage", "fresh")
    fresh = tmp_path / "fresh.json"
    fresh.write_text(json.dumps(_review_report(cli, "fresh", "full-fresh", False)))
    invoke(cli, "review-fresh", "--file", str(fresh))
    plan = tmp_path / "plan.md"
    plan.write_text("The admitted plan rejects negative quantities.\n")
    invoke(cli, "review-compare-start", "--plan", str(plan))
    invoke(cli, "review-packet", "--stage", "compare")
    compare = _review_report(cli, "compare", "full-compare", False)
    path = tmp_path / "compare.json"
    path.write_text(json.dumps(compare))
    code, out, err = invoke(cli, "review-result", "--file", str(path), ok=False)
    assert "unresolved prior blocking finding LF-1" in str(code) + out + err
    evidence = [e["id"] for e in state(cli)["evidence"]["entries"] if e["status"] == "PASS"][-1]
    compare["prior_resolutions"] = [{"id": "LF-1", "source": "R-3", "status": "fixed",
                                     "rationale": "Negative quantities now raise ValueError.",
                                     "locations": ["svc/app.py:3"], "evidence": [evidence]}]
    path.write_text(json.dumps(compare))
    invoke(cli, "review-result", "--file", str(path))
    code, out, err = invoke(cli, "approved")
    st = state(cli)
    assert st["status"] == "APPROVED" and "comparison" in st["approval"] and "route" not in st["approval"]


# ---------------------------------------------------------------- the full route is unchanged

def test_the_full_route_is_unchanged(cli, tmp_path, repo, run_state):
    run_state("verified")
    import al_light
    st = state(cli)
    assert "light" not in st and not al_light.active(st) and al_light.carried_findings(st) == []
    invoke(cli, "review-start")
    st = state(cli)
    assert st["review"]["stage"] == "fresh" and "route" not in st["review"]
    code, out, err = invoke(cli, "review-packet", "--stage", "light", ok=False)
    assert "the light packet needs a light review" in str(code) + out + err
    code, out, err = invoke(cli, "escalate", "--reason", "x", ok=False)
    assert "not on the light route" in str(code) + out + err
    import al_behavior_observations as O
    assert al_light.knowledge_block(loaded(cli)) == ""


def test_the_knowledge_slot_is_bounded_and_cited_by_reference(cli, tmp_path, repo, run_state):
    planned_state(run_state, cli, tmp_path, repo)
    import al_light
    slot = al_light.knowledge_slot()
    assert slot["items"] == [] and slot["max_items"] == 16 and slot["max_bytes"] == 8192
    item = {"reference": "sha256:" + "a" * 64, "revision": "HEAD", "purpose": "the parser rule"}
    assert len(al_light.knowledge_slot([item] * 16)["items"]) == 16
    assert "at most 16 items" in refusal(al_light.knowledge_slot, [item] * 17)
    assert "byte bound" in refusal(al_light.knowledge_slot, [dict(item, purpose="x" * 9000)])
    assert "knowledge item" in refusal(al_light.knowledge_slot, [dict(item, excerpt="whole file")])
    import al_intent
    assert "light route: no planning Architect" in al_intent._next_without_blocker(state(cli))
    invoke(cli, "writer", "start", "--id", "engineer", "--role", "al-engineer", "--files", "svc/app.py")
    body = tmp_path / "body.md"
    body.write_text("Implement parse_quantity.\n")
    code, out, err = invoke(cli, "writer", "handoff", "--id", "engineer", "--body-file", str(body))
    assert "KNOWLEDGE — bounded advisory context; preparation only" in out
    handoff = state(cli)["writers"]["engineer"]["handoffs"][-1]
    context = handoff["knowledge_context"]
    assert context["items"] and context["items_bytes"] <= slot["max_bytes"]
    assert context["graph_context"]["status"] == "unavailable"
    assert any(item["reference"].endswith("/" + context["task_revision"]) for item in context["items"])


def test_an_amendment_stales_the_light_authority_until_classify_light_renews_it(cli, tmp_path, repo, run_state):
    planned_state(run_state, cli, tmp_path, repo)
    implement(cli, repo)
    amendment = tmp_path / "amendment.json"
    amendment.write_text(json.dumps({"id": "A-1", "source": "owner", "criteria": ["AC-02"],
                                     "text": "Also reject an empty quantity string with ValueError."}))
    invoke(cli, "task", "amend", "--file", str(amendment))
    import al_light
    assert "light authority differs" in refusal(al_light.authority, loaded(cli))
    invoke(cli, "spec-gate", "SPEC_READY")
    code, out, err = invoke(cli, "classify", "LIGHT", "--designer", "no", "--reason", "still small and specified")
    current = al_light.authority(loaded(cli))
    assert current["value"]["criteria"] == ["AC-01", "AC-02"] and state(cli)["writers"]["engineer"]
    assert state(cli)["light"]["status"] == "active"


# ---------------------------------------------------------------- follow-up rules (#184 review)

BENCHMARK = Path(__file__).resolve().parents[5] / "benchmarks/al_speed/task/spec.md"
BENCHMARK_QUOTES = [
    "Build a small inventory web service in Python with Flask, in this repository.",
    "a package named `inventory` whose `inventory/__init__.py` exposes `create_app()` returning a Flask app.",
    "Keep items in memory (a fresh, empty store per `create_app()` call).",
    "Add the dependencies to `requirements.txt` and write tests with pytest.",
    "`POST /items` with a JSON object body `{\"name\", \"quantity\", \"price\"}` creates an item and returns 201 "
    "with `{\"id\", \"name\", \"quantity\", \"price\"}`.",
    "Ids are positive integers assigned in order.",
    "`name`: a string of 1 to 100 characters after trimming surrounding whitespace (store it trimmed).",
    "`quantity`: a JSON integer from 1 to 1000 inclusive. Booleans are not integers. Floats (even `2.0`), strings "
    "and numbers outside the range are rejected.",
    "`price`: a JSON number or a numeric string, from 0.01 to 100000 inclusive, with at most two decimal places.",
    "Booleans, non-numeric strings, NaN, infinities and values outside the range are rejected.",
    "Return it as a string with exactly two decimals, for example \u201c12.50\u201d.",  # smart quotes
    "GET /items returns 200 with a JSON list of all items in id order.",  # backticks dropped
    "`GET /items/<id>` returns 200 with the item, or 404 with `{\"error\": ...}`.",
    "`PATCH /items/<id>/quantity` with `{\"delta\"}` adjusts the quantity and returns 200 with the item.",
    "`delta`: a JSON integer from -1000 to 1000 inclusive; booleans, floats and strings are rejected.",
    "If the resulting quantity would fall below 0 or rise above 1000, return 409 with `{\"error\": ...}` and leave "
    "the item unchanged.",
    "An unknown id returns 404.",
    "Every invalid request (a body that is not a JSON object, missing or extra fields, any value rule above) returns "
    "400 with `{\"error\": \"<message>\"}`.",
    "The service must never answer a client mistake with a 500, however large or strange the submitted value is.",
]
META = ("There is nothing else to decide: use these rules exactly, and make reasonable choices for anything not "
        "stated without asking.")


def test_statements_join_wrapped_lines_and_drop_short_labels():
    import al_light_review as Review
    wrapped = "Intro line.\n\nThe service returns 200 for a\nvalid request and 404 otherwise.\n- `name`: a string\n  of 1 to 100 characters."
    assert Review.requirement_statements(wrapped) == [
        "The service returns 200 for a valid request and 404 otherwise.", "a string of 1 to 100 characters."]
    assert Review.requirement_statements("Package and entry point: a package named x exposes y.") == [
        "a package named x exposes y."]
    assert Review.requirement_statements(META) == [META]  # a six-word lead-in is not a label
    split = [Review.canon("The service returns 200 for a valid"), Review.canon("request and 404 otherwise.")]
    assert Review.covered(Review.canon("The service returns 200 for a valid request and 404 otherwise."), split)
    assert not Review.covered(Review.canon("The service returns 200 for a valid request and 404 otherwise."),
                              [Review.canon("returns 200 for a valid")])
    assert Review.canon("`x` \u201cy\u201d **z** _w_ snake_case") == 'x "y" z w snake_case'


def test_a_reasonable_itemised_review_of_the_benchmark_spec_is_accepted(cli, tmp_path, repo):
    invoke(cli, "start", "--spec-file", str(BENCHMARK))
    invoke(cli, "spec-gate", "SPEC_READY")
    invoke(cli, "classify", "LIGHT", "--designer", "no", "--reason", "small and fully specified service")
    manifest = applicable_manifest(state(cli), repo, argv=[sys.executable, "-c", "print('gate ok')"])
    (tmp_path / "gates.json").write_text(json.dumps(manifest))
    invoke(cli.raw, "gates", "plan", "--file", str(tmp_path / "gates.json"))
    invoke(cli, "gates", "run", "--stage", "base")
    invoke(cli, "evidence", "plan", "--area", "suite", "--tier", "broad", "--kind", "check", "--scope", "svc",
           "--", sys.executable, "-m", "compileall", "-q", "svc")
    implement(cli, repo)
    invoke(cli, "verify")
    invoke(cli, "review-packet", "--stage", "light")
    import al_light_review as Review
    st = loaded(cli)
    evidence = [e["id"] for e in st["evidence"]["entries"] if e["area"] == "suite" and e["status"] == "PASS"][-1:]

    def row(index, text):
        return {"id": "R-%d" % index, "criterion": "AC-01", "text": text, "status": "SATISFIED",
                "rationale": "Implemented and exercised.", "locations": ["svc/app.py:1"], "evidence": evidence}
    meta = {"id": "N-1", "text": META, "status": "NOT_APPLICABLE", "rationale": "Guidance to the implementer, not a requirement."}
    rows = [row(i, q) for i, q in enumerate(BENCHMARK_QUOTES, 1)] + [meta]

    def report(requirements):
        value = light_report(cli, requirements=requirements)
        value["counterexample_search"][0]["requirement_ids"] = [r["id"] for r in requirements if r["status"] != "NOT_APPLICABLE"]
        return value
    # Wrapped sentences, a label prefix, backticks, smart quotes and a meta statement are all accepted.
    assert Review.validate(st, report(rows)) == (0, 0)
    conflict = next(i for i, q in enumerate(BENCHMARK_QUOTES) if q.startswith("If the resulting"))
    without = rows[:conflict] + rows[conflict + 1:]
    assert "do not cover every statement" in refusal(Review.validate, st, report(without))
    short = rows[:conflict] + [row(99, "return 409 with")] + rows[conflict + 1:]
    assert "do not cover every statement" in refusal(Review.validate, st, report(short))
    assert "do not cover every statement" in refusal(Review.validate, st, report(rows[:-1]))
    noisy = rows[:-1] + [dict(meta, evidence=evidence, locations=["svc/app.py:1"])]
    assert "one-line rationale and no locations or evidence" in refusal(Review.validate, st, report(noisy))
    lines = rows[:-1] + [dict(meta, rationale="Guidance.\nMore guidance.")]
    assert "one-line rationale" in refusal(Review.validate, st, report(lines))
    every = [dict(r, status="NOT_APPLICABLE", rationale="n/a") for r in rows if r["id"] != "N-1"] + [meta]
    for r in every:
        r.pop("locations", None), r.pop("evidence", None)
    assert "cover every task package criterion" in refusal(Review.validate, st, report(every))


def test_a_standard_run_moves_to_the_light_route_only_by_the_owner_and_is_recorded(cli, tmp_path):
    invoke(cli, "start", "--spec", SPEC)
    invoke(cli, "spec-gate", "SPEC_READY")
    invoke(cli, "classify", "STANDARD", "--designer", "no", "--reason", "ordinary feature")
    light = ["classify", "LIGHT", "--designer", "no", "--reason", "the owner asked for light"]
    code, out, err = invoke(cli, *light, ok=False)
    assert "only the owner may move it to the light route" in str(code) + out + err
    assert state(cli)["classification"] == "STANDARD" and "light" not in state(cli)
    code, out, err = invoke(cli, *light, "--owner")
    assert "reclassified from STANDARD to the light route (recorded): ordinary feature" in out
    earlier = state(cli)["light"]["reclassified_from"]
    assert earlier["classification"] == "STANDARD" and earlier["classification_reason"] == "ordinary feature"


def test_an_unstaged_move_is_one_file_and_a_gitlink_change_escalates(cli, tmp_path, repo):
    import al_light
    import al_scope as S
    invoke(cli, "start", "--spec", SPEC)
    (repo / "svc/app.py").rename(repo / "svc/moved.py")
    st = loaded(cli)
    size = al_light.measure(st)
    assert size["moves"] == [("svc/app.py", "svc/moved.py")] and (size["files"], size["lines"]) == (1, 0)
    assert al_light.limit_gaps(size) == []
    (repo / "svc/moved.py").write_text("x = 1\ny = 2\n")  # no longer identical: two files again
    size = al_light.measure(loaded(cli))
    assert size["moves"] == [] and size["files"] == 2
    candidate = S.capture_candidate(loaded(cli))
    candidate["files"] = candidate["files"] + [{
        "path": "vendor/lib", "index": {"mode": "160000", "oid": "b" * 40}, "head": {"mode": "160000", "oid": "a" * 40},
        "base": {"mode": "160000", "oid": "a" * 40}, "child": {"state": "initialized"},
        "worktree": {"type": "gitlink", "mode": "160000", "oid": "b" * 40}}]
    candidate["changed_paths"] = ["svc/app.py", "svc/moved.py", "vendor/lib"]
    size = al_light.measure(loaded(cli), candidate)
    assert size["gitlinks"] == ["vendor/lib"]
    assert ("size", "gitlink (submodule) change(s) vendor/lib hide their size from the light limits") in al_light.limit_gaps(size)


def test_a_carried_blocker_left_unresolved_deferred_or_disputed_still_blocks(cli, tmp_path, repo, run_state):
    def build():
        to_review(cli, tmp_path, repo)
        submit(cli, tmp_path, light_report(cli, findings=[BLOCKER], statuses={"R-3": "UNSATISFIED"}))
        invoke(cli, "correction")
        implement(cli, repo, writer="fix")
        invoke(cli, "verify")
        invoke(cli, "review-packet", "--stage", "light")
    run_state("light-second-packet", build)
    import al_light_review as Review
    st = loaded(cli)
    evidence = [e["id"] for e in st["evidence"]["entries"] if e["area"] == "suite" and e["status"] == "PASS"][-1:]
    fixed = {"id": "LF-1", "source": "R-3", "status": "fixed", "rationale": "Negative quantities raise ValueError.",
             "locations": ["svc/app.py:3"], "evidence": evidence}
    assert Review.validate(st, light_report(cli, prior_resolutions=[fixed])) == (0, 0)
    for status in ("unresolved", "deferred", "disputed"):
        kept = {"id": "LF-1", "source": "R-3", "status": status, "rationale": "Not fixed in this round."}
        assert "contradictory review verdict" in refusal(Review.validate, st, light_report(cli, prior_resolutions=[kept])), status
        assert Review.validate(st, light_report(cli, prior_resolutions=[kept], status="CHANGES_REQUIRED")) == (1, 0), status
    assert "requires an explicit prior resolution" in refusal(Review.validate, st, light_report(cli))


def test_light_packet_carries_advisory_coverage_as_unverified(run_state, cli, tmp_path, repo, monkeypatch):
    import al_light_review as LightReview
    import al_service_coverage as Coverage

    packet_state(run_state, cli, tmp_path, repo)
    # Deliver the same policy decision as gates status for a manifest with a missing binding.
    coverage = {"assessment": {"gaps": [
        {"code": "missing-check", "unit": ".", "path": ".", "reason": "no executable binding"}
    ]}}
    monkeypatch.setattr(Coverage, "coverage_notes", lambda _: Coverage.notes(coverage))
    st = loaded(cli)
    review = st["review"]
    prior_packet = json.loads(Path(review["packets"]["light"]["stored_path"]).read_bytes())
    packet = LightReview.packet(st, st["session_id"], review, prior_packet["attempt"])
    assert packet["coverage"]["blockers"] == []
    assert packet["coverage"]["notes"] == [
        "coverage unverified (in the change's scope; AL could not establish this check): missing-check: . no executable binding"
    ]


def test_authored_review_reports_provenance_location_and_itemization_together(repo, monkeypatch):
    import al_light_review as review
    digest = 'a' * 64
    criterion = 'AC-01: Return the requested quantity.'
    packet = {'criteria': [criterion]}
    monkeypatch.setattr(review.A, 'read_json', lambda ref: packet)
    state = {'review': {'packets': {'light': {'sha256': digest}}}}
    authored = {key: ('reviewer' if expected == 'string' else [])
                for key, expected in review.AUTHORED_FIELDS.items()}
    authored.update(packet_hash=digest, inspected_artifacts=[{'sha256': digest}],
                    requirements=[{'id': 'R1', 'status': 'SATISFIED', 'criterion': 'AC-01',
                                   'text': 'Reject a different condition.', 'locations': ['/external/log'],
                                   'evidence': ['E1']}])
    with pytest.raises(SystemExit) as caught:
        review._assemble(state, authored)
    message = str(caught.value)
    assert 'inspected_artifacts: expected array of strings' in message
    assert 'requirements[0].locations' in message
    assert 'needs its own requirement quoting it' in message and criterion in message


def test_numbered_criterion_labels_resolve_only_with_a_unique_reference():
    from al_light_review import resolve
    first = 'C1. Return the selected record.'
    second = 'AC-2. Preserve sibling records.'
    criteria = [first, second, 'Note. This is ordinary prose.']
    assert resolve('C1', criteria) == first
    assert resolve('AC-2', criteria) == second
    assert resolve('Note', criteria) == 'Note'
    assert resolve('C1', criteria + ['C1: Another obligation.']) == 'C1'
    assert resolve('C1', criteria + ['C1']) == 'C1'
