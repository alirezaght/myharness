"""Direct dispatch references preserve current sources, budgets and reviewer boundaries."""
import copy
import json
from pathlib import Path

import pytest
import al_artifacts as A
import al_knowledge_context as K
import al_proof_json as J
import al_store


@pytest.fixture
def current(run_state, state_file):
    run_state("implemented")
    return json.loads(state_file().read_bytes())


def assemble(st, **kwargs):
    return K.assemble(st, role="al-engineer", stage="implementation", paths=["svc/app.py"],
                      objective="Change the scoped service interface", **kwargs)


def test_stage_selection_and_source_refresh_preserve_authority(current, repo):
    before_state = copy.deepcopy(current)
    before = assemble(current)
    source = next(i for i in before["items"] if i["reference"] == "repository:svc/app.py")
    assert source["revision"] == A.digest((repo / "svc/app.py").read_bytes())
    assert any("admitted engineering decisions" in i["purpose"] for i in before["items"])
    planning = K.assemble(current, role="al-architect", stage="planning", paths=["svc/app.py"])
    assert not any("admitted engineering decisions" in i["purpose"] for i in planning["items"])
    (repo / "svc/app.py").write_text("def changed_interface(value):\n    return value\n")
    after = assemble(current)
    new_source = next(i for i in after["items"] if i["reference"] == source["reference"])
    assert new_source["revision"] != source["revision"]
    assert before["snapshot_id"] != after["snapshot_id"]
    assert current == before_state
    assert after["observation"] == "prepared; host delivery and model use unobserved"
    assert after["graph_context"]["status"] == "unavailable"
    assert "no corpus query attempted" in after["graph_context"]["reason"]
    assert after["source_basis"] == "bounded raw-source fallback"


def test_unavailable_or_foreign_task_is_excluded_without_reading_it(current, tmp_path):
    original = current["task_package"]
    foreign = tmp_path / "foreign-task"
    foreign.write_bytes(A.read(original))
    current["task_package"] = dict(original, stored_path=str(foreign))
    result = assemble(current)
    assert str(foreign) not in J.raw(result["items"]).decode()
    assert any("current task requirements" in x for x in result["exclusions"])
    current["task_package"] = original
    Path(original["stored_path"]).write_bytes(b"corrupt task")
    result = assemble(current)
    assert original["stored_path"] not in {i["reference"] for i in result["items"]}
    assert any("changed artifact" in x for x in result["exclusions"])


def test_guidance_consolidates_applicable_scopes_and_retains_test_sources(current, repo):
    rows = []
    for name in ("AGENTS.md", "svc/AGENTS.md", "web/AGENTS.md"):
        (repo / name).write_text("Keep scoped tests for interface changes.\n")
        rows.append({"path": name, "sha256": A.digest((repo / name).read_bytes())})
    ref = A.snapshot_bytes(current["session_id"], J.raw({"rules": rows}), "gate-manifest", "fixture")
    current["gate_manifests"] = [ref]
    result = K.assemble(current, role="al-engineer", stage="implementation",
                        paths=["svc/tests/fixtures/rows.json"])
    guidance = [i for i in result["items"] if "applicable guidance" in i["purpose"]]
    assert len(guidance) == 1
    assert guidance[0]["reference"] == "repository:AGENTS.md,svc/AGENTS.md"
    assert "scopes .,svc" in guidance[0]["purpose"]
    assert any(i["reference"] == "repository:svc/tests/fixtures/rows.json" for i in result["items"])
    (repo / "svc/AGENTS.md").write_text("Changed after manifest capture")
    changed = assemble(current)
    assert any("rule svc/AGENTS.md" in e for e in changed["exclusions"])
    assert "svc/AGENTS.md" not in J.raw(changed["items"]).decode()


def test_recovery_names_actual_recorded_failures_and_small_budget_is_explicit(current, repo):
    failure = {"id": "E-failed", "status": "FAIL", "area": "service-contract", "counts": {"failed": 1}}
    current["evidence"]["entries"].append(failure)
    current["phase"] = "CORRECTION"
    result = K.assemble(current, role="al-builder", stage="implementation", paths=["svc/app.py"])
    assert result["stage"] == "recovery"
    item = next(i for i in result["items"] if i["reference"] == "ledger:E-failed")
    assert item["revision"] == J.digest(failure)
    assert "recorded FAIL evidence" in item["purpose"]
    current["evidence"]["entries"].extend([dict(failure, id="E-old"), dict(failure, id="E-new")])
    complete = K.assemble(current, role="al-builder", stage="implementation", paths=["svc/app.py"])
    binding_refs = {current["task_package"]["stored_path"]} | {
        a["artifact"]["stored_path"] for a in current.get("amendments", [])}
    bindings = [i for i in complete["items"] if i["reference"] in binding_refs]
    latest = next(i for i in complete["items"] if i["reference"] == "ledger:E-new")
    assert current["task_package"]["stored_path"] in {i["reference"] for i in bindings}
    budget = len(J.raw(bindings + [latest]))
    pressured = K.assemble(current, role="al-builder", stage="implementation",
                           paths=["svc/app.py"], max_bytes=budget)
    assert "ledger:E-new" in {i["reference"] for i in pressured["items"]}
    assert "ledger:E-old" not in {i["reference"] for i in pressured["items"]}
    assert pressured["items_bytes"] <= budget
    paths = []
    for number in range(16):
        name = "svc/source_" + str(number) + ".py"
        (repo / name).write_text("value = 1\n")
        paths.append(name)
    crowded = K.assemble(current, role="al-builder", stage="implementation", paths=paths)
    assert len(crowded["items"]) == K.MAX_ITEMS
    assert "ledger:E-failed" in {i["reference"] for i in crowded["items"]}
    assert "context reference budget exhausted" in crowded["gaps"]
    tiny = assemble(current, max_bytes=2)
    assert tiny["items"] == [] and tiny["items_bytes"] == 2
    assert "context reference budget exhausted" in tiny["gaps"]
    with pytest.raises(ValueError):
        assemble(current, max_bytes=8193)


@pytest.mark.parametrize("stage", ["fresh", "light"])
def test_packet_projection_cannot_read_writer_state_or_follow_references(current, monkeypatch, stage):
    def forbidden(*args, **kwargs):
        raise AssertionError("packet context must never read artifacts or state")
    monkeypatch.setattr(A, "read", forbidden)
    monkeypatch.setattr(al_store, "load", forbidden)
    packet = {"stage": stage, "task_package": {"accepted_spec": "Review the service"},
              "candidate": {"fingerprint": "candidate"}, "evidence": {"entries": []},
              "fresh": {"secret": "comparison-only canary"}, "writer_output": "forbidden canary"}
    before = copy.deepcopy(packet)
    fresh = K.packet_context(packet)
    assert {i["reference"] for i in fresh["items"]} == {
        "packet:#/task_package", "packet:#/candidate", "packet:#/evidence"}
    assert "canary" not in J.raw(fresh).decode()
    assert "corpus retrieval refused" in fresh["source_basis"]
    assert fresh["packet_basis_sha256"] == J.digest(packet)
    packet["stage"] = "compare"
    comparison = K.packet_context(packet)
    assert "packet:#/fresh" in {i["reference"] for i in comparison["items"]}
    assert packet | {"stage": stage} == before
    with pytest.raises(ValueError, match="issued packet"):
        K.assemble(current, role="al-architect", stage="fresh")


def test_real_dispatch_retains_exact_prepared_prompt(current):
    import al_step
    current["step"] = {"seq": 0}
    record = al_step.new_dispatch(current, current["session_id"], role="al-architect",
                                  stage="planning", body="Plan the scoped interface change")
    raw = Path(record["prompt"]).read_bytes()
    assert A.read(record["context_preparation"]["prompt"]) == raw
    assert record["knowledge_context"]["snapshot_id"].encode() in raw
    assert record["knowledge_context"]["stage"] == "planning"
    assert "model use unobserved" in record["context_preparation"]["observation"]


def test_malformed_manifest_and_unavailable_scope_do_not_expand_retrieval(current):
    current["gate_manifests"] = [A.snapshot_bytes(current["session_id"], b'[]', "gate-manifest", "fixture")]
    result = K.assemble(current, role="al-architect", stage="planning")
    assert result["affected_paths"] == []
    assert "Gate manifest content unavailable or malformed." in result["gaps"]
    assert not any(i["reference"].startswith("repository:") for i in result["items"])


def test_full_fresh_packet_projects_only_its_issued_fields(cli, run_state):
    from hook_regression_helpers import invoke
    run_state("verified")
    invoke(cli, "review-start")
    _, output, _ = invoke(cli, "review-packet", "--stage", "fresh")
    packet = json.loads(output)["content"]
    references = {i["reference"] for i in packet["knowledge"]["items"]}
    assert "packet:#/task_package" in references and "packet:#/candidate" in references
    assert not references & {"packet:#/fresh", "packet:#/approved_inputs", "packet:#/writer_output"}
    basis = {k: v for k, v in packet.items() if k not in {"knowledge", "knowledge_metadata"}}
    assert packet["knowledge_metadata"]["packet_basis_sha256"] == J.digest(basis)


def test_artifact_directory_symlink_never_reads_foreign_bytes(current, tmp_path, monkeypatch):
    directory = Path(current["task_package"]["stored_path"]).parent
    foreign = tmp_path / "foreign-artifacts"
    directory.rename(foreign)
    directory.symlink_to(foreign, target_is_directory=True)
    def forbidden(*args):
        pytest.fail("followed foreign artifact-directory symlink")
    monkeypatch.setattr(A, "read", forbidden)
    result = assemble(current)
    assert current["task_package"]["stored_path"] not in {i["reference"] for i in result["items"]}
    assert any("current task requirements" in e for e in result["exclusions"])


def test_delta_projection_keeps_changed_evidence_without_duplicate_items():
    packet = {"stage": "compare", "review_mode": "delta",
              "task_package": {"accepted_spec": "preserve authorization"},
              "delta": {"paths": ["service.py"], "prior_findings": [{"id": "F-1"}]},
              "fresh": {"status": "CHANGES_REQUIRED"}}
    context = K.packet_context(packet)
    assert context["items"] == [{"reference": "packet:#/delta", "revision": J.digest(packet["delta"]),
                                 "purpose": "issued compare packet delta"}]
    metadata = K.packet_metadata(context, delta=True)
    assert "items" not in metadata
    assert metadata["packet_basis_sha256"] == J.digest(packet)
    assert "corpus retrieval refused" in metadata["source_basis"]
    assert "Clean host provenance unavailable." in metadata["gaps"]


def test_amended_task_context_retains_each_authorized_revision(current):
    original = current["task_package"]
    amendment = A.snapshot_bytes(current["session_id"], b'{"scope":"retain the service interface"}',
                                 "task-amendment", "accepted amendment")
    current["amendments"].append({"artifact": amendment})
    before = copy.deepcopy(current)
    context = assemble(current)
    assert context["task_revision"] == original["sha256"]
    assert context["amendment_revisions"] == [amendment["sha256"]]
    for ref in (original, amendment):
        assert any(i["reference"] == ref["stored_path"] and i["revision"] == ref["sha256"]
                   for i in context["items"])
    assert current == before
