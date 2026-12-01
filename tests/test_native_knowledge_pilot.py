from harness.cli_knowledge import native_packet
from harness.knowledge.models import RefreshRequest
from harness.knowledge.policy import current_operator_scope
from harness.knowledge.refresh import refresh


def test_native_packet_skips_off_and_rechecks_cited_bytes(controller, sample_repo):
    task = controller.create_task("Inspect export", "trivial").id
    assert native_packet(controller, sample_repo, task, "export") == {
        "status": "not-indexed",
        "items": [],
    }
    scope = current_operator_scope(controller.conn, sample_repo, task_id=task)
    refresh(controller.conn, scope, RefreshRequest(commit="HEAD"), facts=None)
    result = native_packet(controller, sample_repo, task, "export")
    assert result["status"] == "available" and result["items"]
    sources = {c["locator"] for row in result["items"] for c in row["citations"]}
    for path in sources:
        (sample_repo / path).write_text("new content")
    updated = native_packet(controller, sample_repo, task, "export")
    assert not any(c["locator"] in sources for item in updated["items"] for c in item["citations"])


def test_conflicting_context_is_returned_without_assertions(controller, sample_repo, monkeypatch):
    from types import SimpleNamespace

    import harness.cli_knowledge as cli

    task = controller.create_task("Inspect conflict", "trivial").id
    scope = current_operator_scope(controller.conn, sample_repo, task_id=task)
    snapshot = refresh(
        controller.conn, scope, RefreshRequest(commit="HEAD"), facts=None
    ).snapshot_id
    conflict = {"status": "conflicting-current-decision-versions"}
    monkeypatch.setattr(
        cli,
        "query",
        lambda *_: SimpleNamespace(
            to_dict=lambda: {
                "snapshot_id": snapshot,
                "assertions": [],
                "conflicts": [conflict],
                "ambiguities": [],
            }
        ),
    )
    assert cli.native_packet(controller, sample_repo, task, "decision") == {
        "status": "needs-source-review",
        "items": [],
        "conflicts": [conflict],
        "ambiguities": [],
    }


def test_empty_checkout_uses_unindexed_path_without_resolving_head(controller, tmp_path):
    import subprocess

    repo = tmp_path / "empty"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    task = controller.create_task("Empty inventory fixture", "trivial").id
    assert native_packet(controller, repo, task, "inventory") == {
        "status": "not-indexed",
        "items": [],
    }
