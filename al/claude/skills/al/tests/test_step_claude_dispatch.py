"""`al step` dispatches on the Claude host with Claude's own model policy (#204).

The step driver is shared byte-for-byte between hosts, and its journeys run in the Codex suite.
Claude's `al_models` slots name a `subagent`, not a Codex `agent_type`, so the first dispatch on
Claude crashed while every Codex journey passed. These tests run the Claude copies themselves."""
import json
import sys

import al_models
import al_step
from hook_regression_helpers import applicable_manifest, invoke

PY = sys.executable
SPEC = "Add a parse_quantity helper to the service. It raises ValueError for a negative quantity."


def test_every_role_resolves_to_its_claude_subagent_on_either_tier():
    for role, entry in al_models.ALL_POLICY.items():
        assert al_step._agent({"model_tier": {role: "primary"}}, role) == entry["primary"]["subagent"]
        expected = (entry["fallback"] or entry["primary"])["subagent"]
        assert al_step._agent({"model_tier": {role: "fallback"}}, role) == expected
    assert al_step._agent({"model_tier": {"al-architect": "fallback"}}, "al-architect") == "al-architect-fallback"


def test_a_light_run_reaches_its_first_dispatch_on_claude(cli, tmp_path, repo):
    package = tmp_path / "package.json"
    package.write_text(json.dumps({
        "original_request": SPEC, "accepted_spec": SPEC, "acceptance": {"text": SPEC, "source": "owner"},
        "constraints": [], "ticket": {"present": False, "reason": "none"}, "criteria": ["AC-01"], "invariants": []}))
    plan = tmp_path / "writer-plan.json"
    plan.write_text(json.dumps({"writers": [{"id": "engineer", "role": "al-engineer", "files": ["svc/app.py"],
                                             "task": "Add parse_quantity to svc/app.py."}]}))
    invoke(cli, "start", "--package-file", str(package))
    manifest = applicable_manifest(json.loads(cli("show")[1]), repo, argv=[PY, "-c", "print('gate ok')"])
    (tmp_path / "gates.json").write_text(json.dumps(manifest))
    invoke(cli.raw, "gates", "plan", "--file", str(tmp_path / "gates.json"))
    code, out, err = cli("step", "--start", "--package-file", str(package), "--spec-status", "SPEC_READY",
                         "--route", "light", "--reason", "small, fully specified helper",
                         "--writer-plan", str(plan))
    assert code == 0, out + err
    stop = json.loads([line for line in out.splitlines() if line.startswith("AL-STEP ")][-1][len("AL-STEP "):])
    assert stop["stop"] == "DISPATCH", stop
    [dispatch] = stop["dispatches"]
    assert (dispatch["role"], dispatch["agent"]) == ("al-engineer", "al-engineer")
    assert "AL · DISPATCH al-engineer" in out
