"""The overlay is a hash-checked recorded return, not a substitute query."""

import pytest

from harness.cli_knowledge import context_knowledge
from harness.controller import HarnessController
from harness.db import connect
from harness.knowledge.models import canonical, digest
from harness.knowledge.refresh import refresh
from tests.test_execution_operations import generated_handoff_fixture
from tests.test_execution_operations import operations as operations
from tests.test_knowledge_delivery import delivered, seed_task
from tests.test_knowledge_lessons import graph as graph
from tests.test_knowledge_lessons import sharing as sharing


def test_exact_assignment_overlay_reconnect_and_task_isolation(operations):
    operation, _, controller, _, _, execution, _ = operations
    child, _ = generated_handoff_fixture(operations)
    scope = seed_task(operations)
    before = context_knowledge(controller, scope.repository, task_id=execution["task_id"])
    assert before["status"] == "unavailable" and before["context"] is None
    response = delivered(operation, child)
    approvals = [tuple(r) for r in controller.conn.execute("SELECT * FROM approvals")]
    before_receipts = controller.conn.execute("SELECT count(*) FROM knowledge_receipts").fetchone()[
        0
    ]
    conn = connect(operation.database)
    try:
        other = HarnessController(conn)
        overlay = context_knowledge(
            other, scope.repository, task_id=execution["task_id"], receipt_id=response["receipt_id"]
        )
        assert overlay["status"] == "available", overlay
        assert overlay["context"] == response["context"]
        assert digest(canonical(overlay["context"]).encode()) == response["presentation"]["sha256"]
        assert overlay["presentation"]["sha256"] == response["presentation"]["sha256"]
        assert overlay["presentation"]["model_use"] == "unobserved"
        assert overlay["role"] == "al-engineer"
        assert overlay["selection"]["request"]["stage"] == "planning"
        assert overlay["selection"]["presentation"]["selection"]
        sibling = other.create_task("unrelated task")
        with pytest.raises(PermissionError, match="receipt unavailable"):
            context_knowledge(
                other, scope.repository, task_id=sibling.id, receipt_id=response["receipt_id"]
            )
        assert [tuple(r) for r in conn.execute("SELECT * FROM approvals")] == approvals
        assert (
            conn.execute("SELECT count(*) FROM knowledge_receipts").fetchone()[0] == before_receipts
        )
    finally:
        conn.close()


def test_source_edit_withholds_current_overlay_and_explicit_history_retains_exact_bytes(operations):
    operation, _, controller, _, _, execution, _ = operations
    child, _ = generated_handoff_fixture(operations)
    scope = seed_task(operations)
    response = delivered(operation, child)
    (scope.repository / "source/bounded.py").write_text("def changed():\n    return 'changed'\n")
    stale = context_knowledge(controller, scope.repository, task_id=execution["task_id"])
    assert stale["status"] == "unavailable" and stale["context"] is None
    assert "stale" in stale["reason"]
    refresh(controller.conn, scope)
    implicit = context_knowledge(controller, scope.repository, task_id=execution["task_id"])
    assert implicit["status"] == "unavailable" and "historical" in implicit["reason"]
    history = context_knowledge(
        controller,
        scope.repository,
        task_id=execution["task_id"],
        snapshot_id=response["snapshot_id"],
        receipt_id=response["receipt_id"],
    )
    assert history["status"] == "available" and history["historical"]
    assert history["context"] == response["context"]
    assert history["presentation"]["sha256"] == response["presentation"]["sha256"]
    # Explicit history never bypasses a later purge.
    aid = history["context"]["assertions"][0]["assertion_id"]
    controller.conn.execute(
        "INSERT INTO knowledge_assertion_state VALUES (?, ?, ?)", (aid, "purged", None)
    )
    blocked = context_knowledge(
        controller,
        scope.repository,
        task_id=execution["task_id"],
        snapshot_id=response["snapshot_id"],
    )
    assert blocked["status"] == "unavailable" and blocked["context"] is None


def test_tampered_presentation_is_never_approximated(operations):
    operation, _, controller, _, _, execution, _ = operations
    child, _ = generated_handoff_fixture(operations)
    scope = seed_task(operations)
    response = delivered(operation, child)
    controller.conn.execute(
        "UPDATE reliability_timeline_links SET reference_id=? WHERE receipt_id=? "
        "AND reference_id LIKE 'await_assignment-return-prepared:%'",
        (
            "await_assignment-return-prepared:sha256:" + "0" * 64 + ":bytes:1",
            response["receipt_id"],
        ),
    )
    with pytest.raises(ValueError, match="presentation is unavailable"):
        context_knowledge(controller, scope.repository, task_id=execution["task_id"])


def test_historical_overlay_revalidates_imported_lesson_bytes(operations, sharing):
    from harness.knowledge.lessons import grant
    from tests.test_knowledge_lessons import install

    operation, _, controller, _, _, execution, _ = operations
    child, _ = generated_handoff_fixture(operations)
    scope = seed_task(operations)
    source_conn, source_scope, _, _, _, _, exported = sharing
    grant(source_conn, source_scope, controller.conn, scope, "portable", 1, grant_id="overlay")
    install(controller.conn, scope, exported["payload"])
    response = delivered(operation, child)
    assert any(
        c["locator"] == "docs/knowledge/imports/portable.md"
        for c in response["context"]["citations"]
    )
    (scope.repository / "service.py").write_text("def changed():\n    return 'new source'\n")
    refresh(controller.conn, scope)
    history = context_knowledge(
        controller,
        scope.repository,
        task_id=execution["task_id"],
        snapshot_id=response["snapshot_id"],
        receipt_id=response["receipt_id"],
    )
    assert history["status"] == "available" and history["historical"]
    lesson = scope.repository / "docs/knowledge/imports/portable.md"
    lesson.write_bytes(lesson.read_bytes() + b"\nchanged lesson\n")
    denied = context_knowledge(
        controller,
        scope.repository,
        task_id=execution["task_id"],
        snapshot_id=response["snapshot_id"],
        receipt_id=response["receipt_id"],
    )
    assert denied["status"] == "unavailable" and denied["context"] is None
    assert "stale" in denied["reason"]
