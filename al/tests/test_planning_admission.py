"""Real packet/report/authority protocol with a fake external model boundary."""

import copy
import json
from pathlib import Path
import subprocess
import sys

import pytest

from al.tests.planning_helpers import prepare, report_for, save_report
from al.tests.runtime_run_helpers import launched, launched_state, public_run


def state_path(launched, platform="codex"):
    return launched[2] / ("." + platform) / "al-runtime/pin-flow.json"


def prepared(launched):
    """The genuine issued planning packet (real launcher commands), built once per process (#182)."""
    return launched_state(launched, "planning-packet", prepare)


# Platform-agnostic flow: the shared scripts are byte-identical across platforms (parity test).
@pytest.mark.parametrize("platform", ["codex"])
def test_actual_packet_report_materialization_and_separate_admission(launched, platform):
    packet, report = prepared(launched)
    saved = save_report(launched, platform, report)
    assert saved.returncode == 0, (saved.stdout[-3000:], saved.stderr[-3000:])
    refs = json.loads(saved.stdout)
    assert (
        json.loads(state_path(launched, platform).read_bytes())["proof_admission"]["status"]
        == "pending"
    )
    retained_report = json.loads(Path(refs["report"]["stored_path"]).read_bytes())
    materialized = json.loads(Path(refs["materialized_obligations"]["stored_path"]).read_bytes())
    expected = copy.deepcopy(report["authored_obligations"])
    expected["authorship"]["report_ref"] = refs["report"]
    assert materialized == expected
    assert retained_report["authored_obligations"]["authorship"]["report_ref"] is None
    assert retained_report == report
    admitted = public_run(
        launched,
        platform,
        "planning",
        "admit",
        "--file",
        refs["materialized_obligations"]["stored_path"],
    )
    assert admitted.returncode == 0, (admitted.stdout[-3000:], admitted.stderr[-3000:])
    state = json.loads(state_path(launched, platform).read_bytes())
    assert state["proof_admission"]["status"] == "admitted"
    authority = json.loads(Path(state["proof_admission"]["authority"]["stored_path"]).read_bytes())
    assert authority["behavior_obligations"] == refs["materialized_obligations"]
    assert (
        authority["requirement_lineage_hash"]
        == packet["content"]["binding"]["requirement_lineage_hash"]
    )
    assert authority["original_task_package"] == state["task_package"]
    assert state["status"] == "RUNNING" and state["phase"] == "PLANNING"
    result = public_run(launched, platform, "phase", "IMPLEMENTATION")
    assert result.returncode == 0, result.stderr
    assert json.loads(state_path(launched, platform).read_bytes())["phase"] == "IMPLEMENTATION"
    writer = public_run(
        launched,
        platform,
        "writer",
        "start",
        "--id",
        "no-gates",
        "--role",
        "al-engineer",
        "--files",
        "artifact.md",
    )
    assert writer.returncode == 0, writer.stderr
    assert json.loads(state_path(launched, platform).read_bytes())["writers"]["no-gates"]["state"] == "ACTIVE"


REFUSALS = (
    "foreign-run",
    "wrong-model",
    "forged-role",
    "self-reference",
    "empty-plan",
    "missing-plan",
    "missing-scenario",
    "missing-failure",
    "unknown-consumer",
    "missing-criterion",
    "blocked",
    "unknown-field",
)


def refused_report(report, mutation):
    report = copy.deepcopy(report)
    if mutation == "foreign-run":
        report["binding"]["run_id"] = "00000000"
    elif mutation == "wrong-model":
        report["model"] = "unapproved-model"
    elif mutation == "forged-role":
        report["authored_obligations"]["authorship"]["role"] = "al-builder"
    elif mutation == "self-reference":
        report["authored_obligations"]["authorship"]["report_ref"] = report["authored_obligations"][
            "criteria_registry"
        ][0]["artifact"]
    elif mutation == "empty-plan":
        report["implementation_plan"] = "  "
    elif mutation == "missing-plan":
        del report["implementation_plan"]
    elif mutation == "missing-scenario":
        report["authored_obligations"]["obligations"][0]["scenarios"].pop()
    elif mutation == "missing-failure":
        report["authored_obligations"]["obligations"][0]["scenarios"][1]["failure_case_ids"] = []
    elif mutation == "unknown-consumer":
        report["authored_obligations"]["obligations"][0]["consumer_inventory"]["uncertainties"] = [
            "Unexamined export consumer"
        ]
    elif mutation == "missing-criterion":
        report["authored_obligations"]["criteria_registry"] = []
    elif mutation == "blocked":
        report["specification"]["status"] = "SPEC_BLOCKED"
    else:
        report["claim_approved"] = True
    return report


# The `planning report` decision, read-only, against the genuine issued state in one child process.
# "report" makes the checks `cmd_report` makes on the report before saving anything (no invocation
# stamp or discovery supplement is supplied, so those steps are no-ops): the strict model-JSON parse,
# the template's fixed identity fields (restored when omitted, refused when changed), then the report
# validation. "validate" runs the report validation alone, as the rebind and inherited-lineage paths
# call it, so its own binding and authorship checks are proven too. Authoring readiness needs the
# protected launcher; the public refusal in the test covers it.
DECIDE = """
import json, sys
sys.path[:0] = [sys.argv[1], sys.argv[2]]
import al_planning, al_planning_template as Template, al_proof_json
state_path, reports = sys.argv[3], json.loads(sys.stdin.read())
for raw in reports:
    for mode in ("report", "validate"):
        before = open(state_path, "rb").read()
        st = json.loads(before)
        try:
            current, contents, attempt = al_planning.packet(st, current_source=False)
            report = al_proof_json.loads(raw.encode())
            if mode == "report" and isinstance(report, dict):
                revision = al_planning.revision_lineage(st, contents)
                Template.restore_fixed(report, Template.template(current["packet"], contents, lineage=revision),
                                       Template.restored(revision))
            al_planning.validate_report(st, report, current, contents, attempt, None)
        except SystemExit as refusal:
            decision = "refused: " + str(refusal.code)
        else:
            decision = "accepted"
        print(json.dumps([mode, decision, open(state_path, "rb").read() == before]))
"""


def report_decisions(launched, reports):
    """Per report, the ["report", ...] and ["validate", ...] decisions with state-unchanged flags."""
    source, _, repo, _, env = launched
    scripts = source / "codex/skills/al/scripts"
    child = subprocess.run(
        [sys.executable, "-I", "-B", "-c", DECIDE, str(scripts), str(source), str(state_path(launched))],
        cwd=repo, env=env, capture_output=True, text=True, timeout=120,
        input=json.dumps([value if isinstance(value, str) else json.dumps(value) for value in reports]),
    )
    assert child.returncode == 0, (child.stdout[-2000:], child.stderr[-2000:])
    decisions = [json.loads(line) for line in child.stdout.splitlines() if line.startswith("[")]
    assert len(decisions) == 2 * len(reports), (child.stdout[-2000:], child.stderr[-2000:])
    return [decisions[index:index + 2] for index in range(0, len(decisions), 2)]


def test_report_refusals_preserve_pending_state(launched):
    _, report = prepared(launched)
    before = state_path(launched).read_bytes()
    assert json.loads(before)["proof_admission"]["status"] == "pending"
    # One public refusal through the launcher (a check only the report validation makes); then every
    # refusal through the report decision and through the validation alone, and last the unmutated
    # report, which both accept, so a broken harness cannot pass.
    result = save_report(launched, "codex", refused_report(report, "blocked"))
    assert result.returncode != 0
    assert state_path(launched).read_bytes() == before
    decisions = report_decisions(
        launched, [refused_report(report, mutation) for mutation in REFUSALS] + [report]
    )
    for mutation, pair in zip(REFUSALS, decisions):
        for mode, decision, unchanged in pair:
            assert decision.startswith("refused") and unchanged, (mutation, mode, decision, unchanged)
    assert decisions[-1] == [["report", "accepted", True], ["validate", "accepted", True]], decisions[-1]


def test_source_changed_packet_is_not_reused_and_old_report_cannot_bind_new_packet(launched):
    packet, report = prepared(launched)
    (launched[2] / "external-change.txt").write_text("changed during planning\n")
    retained = save_report(launched, "codex", report)
    assert retained.returncode == 0, (retained.stdout[-2000:], retained.stderr[-2000:])
    reference = json.loads(retained.stdout)["report"]
    immutable = Path(reference["stored_path"]).read_bytes()
    assert json.loads(immutable) == report
    before = state_path(launched).read_bytes()
    refused = public_run(launched, "codex", "planning", "admit")
    assert refused.returncode != 0
    assert "source observation changed" in refused.stdout + refused.stderr
    assert state_path(launched).read_bytes() == before
    current = public_run(launched, "codex", "planning", "packet")
    assert current.returncode == 0, (current.stdout[-2000:], current.stderr[-2000:])
    fresh = json.loads(current.stdout)
    assert fresh["packet"]["sha256"] != packet["packet"]["sha256"]
    assert fresh["content"]["attempt"]["attempt_id"] != packet["content"]["attempt"]["attempt_id"]
    history = json.loads(state_path(launched).read_bytes())["planning_history"]
    assert history[-1]["report"] == reference
    assert Path(reference["stored_path"]).read_bytes() == immutable
    before = state_path(launched).read_bytes()
    stale = save_report(launched, "codex", report)
    assert stale.returncode != 0
    assert state_path(launched).read_bytes() == before
    valid = save_report(launched, "codex", report_for(fresh))
    assert valid.returncode == 0, (valid.stdout[-2000:], valid.stderr[-2000:])


def test_saved_report_is_immutable_and_substantive_amendment_returns_pending(launched):
    _, report = prepared(launched)
    saved = save_report(launched, "codex", report)
    assert saved.returncode == 0, (saved.stdout[-2000:], saved.stderr[-2000:])
    before = state_path(launched).read_bytes()
    # An identical resubmit is an idempotent success; a different report is still refused.
    duplicate = save_report(launched, "codex", report)
    assert duplicate.returncode == 0, (duplicate.stdout[-2000:], duplicate.stderr[-2000:])
    assert json.loads(duplicate.stdout)["report"] == json.loads(saved.stdout)["report"]
    changed = copy.deepcopy(report)
    changed["specification"]["reason"] += " (changed)"
    assert save_report(launched, "codex", changed).returncode != 0
    assert state_path(launched).read_bytes() == before
    admitted = public_run(launched, "codex", "planning", "admit")
    assert admitted.returncode == 0, (admitted.stdout[-2000:], admitted.stderr[-2000:])
    old = json.loads(state_path(launched).read_bytes())
    amendment = launched[2].parent / "amendment.json"
    amendment.write_text(
        json.dumps(
            {
                "id": "new-observable-outcome",
                "text": "Also preserve existing immutable planning reports.",
                "source": "explicit fixture user",
            }
        )
    )
    result = public_run(launched, "codex", "task", "amend", "--file", str(amendment))
    assert result.returncode == 0, (result.stdout[-2000:], result.stderr[-2000:])
    state = json.loads(state_path(launched).read_bytes())
    assert state["proof_admission"]["status"] == "pending"
    assert "authority" not in state["proof_admission"]
    assert state["proof_admission"]["invalidation_generation"] == 1
    assert state["runtime_origin"] == old["runtime_origin"]
    assert state["planning_authorship"] == old["planning_authorship"]


def test_unavailable_unsaved_attempt_requires_recorded_replacement(launched):
    packet, report = prepared(launched)
    old = packet["content"]["attempt"]
    marked = public_run(
        launched,
        "codex",
        "model-unavailable",
        old["model"],
        "--reason",
        "External model provider is unavailable in this protocol fixture.",
    )
    assert marked.returncode == 0, (marked.stdout[-2000:], marked.stderr[-2000:])
    before = state_path(launched).read_bytes()
    stale = save_report(launched, "codex", report)
    assert stale.returncode != 0
    assert "unavailable Architect attempt" in stale.stdout + stale.stderr
    assert state_path(launched).read_bytes() == before
    replaced = public_run(launched, "codex", "planning", "packet", "--replace-unavailable-attempt")
    assert replaced.returncode == 0, (replaced.stdout[-2000:], replaced.stderr[-2000:])
    current = json.loads(replaced.stdout)
    attempt = current["content"]["attempt"]
    assert attempt["attempt_id"] != old["attempt_id"]
    assert attempt["model"] != old["model"]
    assert attempt["fallback_event_reference"] is not None
    saved = save_report(launched, "codex", report_for(current))
    assert saved.returncode == 0, (saved.stdout[-2000:], saved.stderr[-2000:])
    before = state_path(launched).read_bytes()
    refused = public_run(launched, "codex", "planning", "packet", "--replace-unavailable-attempt")
    assert refused.returncode != 0
    assert "saved Architect planning report is immutable" in refused.stdout + refused.stderr
    assert state_path(launched).read_bytes() == before
    admitted = public_run(launched, "codex", "planning", "admit")
    assert admitted.returncode == 0, (admitted.stdout[-2000:], admitted.stderr[-2000:])


def test_supplied_materialization_cannot_change_scenario_content(launched):
    _, report = prepared(launched)
    saved = save_report(launched, "codex", report)
    assert saved.returncode == 0, (saved.stdout[-2000:], saved.stderr[-2000:])
    ref = json.loads(saved.stdout)["materialized_obligations"]
    materialized = json.loads(Path(ref["stored_path"]).read_bytes())
    materialized["obligations"][0]["observable_outcome"] = "A different unreviewed behavior."
    path = launched[2].parent / "altered-obligations.json"
    path.write_text(json.dumps(materialized))
    before = state_path(launched).read_bytes()
    result = public_run(launched, "codex", "planning", "admit", "--file", str(path))
    assert result.returncode != 0
    assert "materialized obligation bytes differ" in result.stdout + result.stderr
    assert state_path(launched).read_bytes() == before


def test_duplicate_or_nonfinite_model_json_is_rejected_without_state_write(launched):
    _, report = prepared(launched)
    malformed = {
        '{"schema_version":1,"schema_version":1}': "duplicate proof JSON key: schema_version",
        '{"value":NaN}': "nonfinite proof JSON",
    }
    decisions = report_decisions(launched, [*malformed, report])
    for (bad_json, reason), pair in zip(malformed.items(), decisions):
        for mode, decision, unchanged in pair:
            assert decision.startswith("refused") and reason in decision and unchanged, (bad_json, mode, decision)
    assert decisions[-1] == [["report", "accepted", True], ["validate", "accepted", True]], decisions[-1]
