"""Module run states of test_runtime_batch6 built on the prebuilt `verified` run (#182).

Every state here starts with `hook_regression_helpers.begin(cli, tmp, repo)`, which is exactly what
the built-in `verified` state records. `derived_state` restores that template (byte-identical, built
from the pristine seed) and runs only the remaining public commands, then records the result as a
module template like `run_state(name, build)` does; later requests restore that template.
"""
import json

import run_templates
from batch5_helpers import state
from hook_regression_helpers import invoke, save_report
from test_hook_batch6 import _manifest, _source


def derived_state(run_state, name, base, build):
    """`run_state(name, build)` whose first build starts from the built-in state `base`."""
    key = "module:" + name
    if key in run_templates._TEMPLATES:
        return run_state(name, build)  # restores the recorded template; `build` is not run
    run_state(base)  # genuine base: built from the seed, or restored byte-identical to it
    result = build()
    run_state._record(key)
    template = run_templates._TEMPLATES[key]
    (template / "result.json").write_text(json.dumps(run_state._portable(result, template)))
    return result


def ruled_after_begin(cli, tmp, repo):
    """`batch6_helpers.ruled` after its `begin`."""
    (repo / "Makefile").write_text("lint-imports:\n\ttrue\n")
    file = tmp / "rules.json"
    file.write_text(json.dumps(_manifest(state(cli), rule=_source(repo, "Makefile"))))
    invoke(cli, "gates", "plan", "--file", str(file))


def gated_after_begin(cli, tmp, repo, argv):
    """`batch6_helpers.gated` after its `begin`."""
    file = tmp / "active.json"
    file.write_text(json.dumps(_manifest(state(cli), source=_source(repo, "svc/app.py"), active="loc", argv=argv)))
    invoke(cli, "gates", "plan", "--file", str(file))
    invoke(cli, "gates", "run", "--stage", "base")
    invoke(cli, "gates", "run", "--stage", "candidate")


def compare_issued_after_begin(cli, tmp, repo):
    """`batch5_helpers.second_round` after its `begin`, then the round-two comparison packet issued
    (the first half of `batch5_helpers.comparison`). Returns the explicit `fixed` resolution."""
    finding = {"id": "F-fresh", "source": "AC-01", "severity": "BLOCKING", "description": "Source still requires a verified fix."}
    invoke(cli, "review-start"); invoke(cli, "review-packet", "--stage", "fresh")
    fresh = save_report(cli, tmp, "fresh", "fresh-one", findings=[finding]); invoke(cli, "review-fresh", "--file", str(fresh))
    unresolved = {"id": "F-fresh", "source": "AC-01", "status": "unresolved", "rationale": "Still present."}
    plan = tmp / "compare-one.md"; plan.write_text("Explicitly resolve every prior blocker.\n")
    invoke(cli, "review-compare-start", "--plan", str(plan)); invoke(cli, "review-packet", "--stage", "compare")
    first = save_report(cli, tmp, "compare", "compare-one", prior_resolutions=[unresolved])
    data = json.loads(first.read_text()); data["status"] = "CHANGES_REQUIRED"; first.write_text(json.dumps(data))
    invoke(cli, "review-result", "--file", str(first)); invoke(cli, "correction", "--route", "al-engineer"); invoke(cli, "phase", "FINALIZATION")
    invoke(cli, "writer", "start", "--id", "correction", "--role", "al-engineer", "--files", "svc/app.py")
    (repo / "svc/app.py").write_text("verified_fix = True\n"); invoke(cli, "writer", "finish", "--id", "correction", "--outcome", "success")
    invoke(cli, "phase", "VERIFICATION"); invoke(cli, "gates", "run", "--stage", "candidate"); invoke(cli, "evidence", "run", "--area", "unit", "--fresh")
    invoke(cli, "review-start"); invoke(cli, "review-packet", "--stage", "fresh")
    fresh = save_report(cli, tmp, "fresh", "fresh-two"); invoke(cli, "review-fresh", "--file", str(fresh))
    resolution = {"id": "F-fresh", "source": "AC-01", "status": "fixed", "rationale": "Verified source correction.",
                  "locations": ["svc/app.py:1"], "evidence": [state(cli)["evidence"]["entries"][-1]["id"]]}
    plan = tmp / "compare-two.md"; plan.write_text("Explicitly resolve every prior blocker.\n")
    invoke(cli, "review-compare-start", "--plan", str(plan)); invoke(cli, "review-packet", "--stage", "compare")
    return resolution
