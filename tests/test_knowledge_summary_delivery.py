"""Actual authenticated assignment return includes exact cited derived context."""

from importlib import import_module

import pytest

from harness.knowledge.models import ContextRequest
from harness.knowledge.policy import current_operator_scope
from harness.knowledge.summaries import generate
from harness.knowledge.summary_contract import SummaryRequest
from tests.test_execution_operations import generated_handoff_fixture
from tests.test_execution_operations import operations as operations
from tests.test_knowledge_delivery import delivered, register, seed_task


class Provider:
    identity = {"model": "controlled-test-response", "profile_identity": "test-transport-only"}

    def generate(self, evidence, *, cancelled):
        aid = next(a["assertion_id"] for a in evidence["assertions"] if a["predicate"] == "defines")
        return {
            "claims": [
                {
                    "text": "The bounded fixture returns the fixed value three.",
                    "category": "fact",
                    "topic": "purpose",
                    "citations": [aid],
                }
            ],
            "uncertainty": ["Only the bounded fixture was examined."],
            "coverage": ["This is task-local derived context."],
        }, {"usage": None, "cost": None}


def seed_summary(operations):
    _, _, controller, _, _, _, _ = operations
    generated_handoff_fixture(operations)
    scope = seed_task(operations)
    request = SummaryRequest(
        "bounded fixture", "task", ContextRequest(entity_refs=("module:source.bounded",))
    )
    result = generate(controller.conn, scope, request, provider=Provider())
    assert result["raw_bundle"]["assertions"], result["raw_bundle"].get("ambiguities")
    assert result["status"] == "generated", result
    return scope, result["summary"]


def test_authenticated_assignment_issues_summary_and_unchanged_source_citations(operations):
    operation, _, controller, _, _, _, _ = operations
    scope, summary = seed_summary(operations)
    reader = register(operations)
    context = delivered(operation, reader)["context"]
    included = context["summaries"][0]
    assert included["summary_id"] == summary["summary_id"]
    assert included["claims"][0]["text"] == summary["claims"][0]["text"]
    assert set(included["derivation"]["assertion_ids"]) <= {
        a["assertion_id"] for a in context["assertions"]
    }
    assert all(c["content_sha256"] for c in context["citations"])
    assert included["source_review"] == "unreviewed" and included["coverage_complete"] is False
    assert (
        scope.repository / "source/bounded.py"
    ).read_text() == "def bounded_fixture():\n    return 3\n"
    row = controller.conn.execute(
        "SELECT payload FROM knowledge_bundles WHERE bundle_hash=?", (context["bundle_hash"],)
    ).fetchone()
    assert summary["summary_id"] in row[0]


def test_global_component_summary_reaches_later_task_through_recipient_authorization(operations):
    operation, _, controller, _, _, _, _ = operations
    generated_handoff_fixture(operations)
    scoped = seed_task(operations)
    global_scope = current_operator_scope(controller.conn, scoped.repository)
    request = SummaryRequest(
        "bounded fixture", "component", ContextRequest(entity_refs=("module:source.bounded",))
    )
    result = generate(controller.conn, global_scope, request, provider=Provider())
    assert result["status"] == "generated", result
    reader = register(operations)
    context = delivered(operation, reader)["context"]
    included = context["summaries"][0]
    assert included["summary_id"] == result["summary"]["summary_id"]
    assert included["scope"]["task_id"] is None
    assert included["claims"][0]["citations"]
    assert context["context"]["binding"]["task_id"] == scoped.task_id
    assert context["budget"]["serialized_bytes"] < 28672


def test_summary_invalidation_after_preparation_refuses_return(operations, monkeypatch):
    operation, _, controller, _, _, _, _ = operations
    _, summary = seed_summary(operations)
    reader = register(operations)
    module = import_module("harness.knowledge.integration")
    actual = module.assignment_context
    invalidated = []

    def invalidate(*args):
        result = actual(*args)
        assert result["status"] == "available", result
        assert result["context"]["summaries"][0]["summary_id"] == summary["summary_id"]
        controller.conn.execute(
            "UPDATE knowledge_summaries SET invalidated_at='now' WHERE summary_id=?",
            (summary["summary_id"],),
        )
        invalidated.append(summary["summary_id"])
        return result

    monkeypatch.setattr(module, "assignment_context", invalidate)
    with pytest.raises((ValueError, PermissionError, LookupError)):
        operation.dispatch(reader, "await_assignment", {"timeout": 1})
    assert invalidated == [summary["summary_id"]]
    assert not controller.conn.execute(
        "SELECT 1 FROM reliability_timeline_links WHERE reference_id "
        "LIKE 'await_assignment-return-prepared:%'"
    ).fetchone()
