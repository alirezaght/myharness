"""Dependency movement, source revocation and budgets never publish obsolete explanations."""

from dataclasses import replace

import pytest

from harness.knowledge.models import ContextRequest, QueryLimits, canonical
from harness.knowledge.policy import current_operator_scope
from harness.knowledge.query import explain, query
from harness.knowledge.refresh import refresh
from harness.knowledge.retention import purge, retain
from harness.knowledge.summaries import generate
from harness.knowledge.summary_store import read
from tests.test_knowledge_summaries import Provider, request
from tests.test_knowledge_summaries import summary_graph as summary_graph


@pytest.mark.parametrize("movement", ["edit", "delete", "graph", "purge", "policy"])
def test_cached_dependency_changes_are_withheld_without_mutating_sources(summary_graph, movement):
    conn, scope, path = summary_graph
    item = generate(conn, scope, request(), provider=Provider())["summary"]
    if movement == "edit":
        (scope.repository / "service.py").write_text('"""Replaced service purpose."""\n')
    elif movement == "delete":
        (scope.repository / "service.py").unlink()
    elif movement == "graph":
        aid = item["claims"][0]["citations"][0]
        conn.execute(
            "UPDATE knowledge_assertions SET text='changed relationship' WHERE assertion_id=?",
            (aid,),
        )
    elif movement == "purge":
        purge(conn, scope, [item["subgraph"]["citations"][0]["version_id"]])
        scope = current_operator_scope(conn, scope.repository)
    else:
        conn.execute("UPDATE knowledge_projects SET policy_generation=policy_generation+1")
    with pytest.raises((ValueError, PermissionError, LookupError)):
        read(conn, scope, item["summary_id"])
    if movement == "policy":
        scope = current_operator_scope(conn, scope.repository)
    current = query(conn, scope, request().context)
    assert "summaries" not in current.payload
    assert current.payload["assertions"]  # Other authorized raw evidence remains usable.
    aid = current.payload["assertions"][0]["assertion_id"]
    assert explain(conn, scope, current.bundle_hash, aid)["citations"]
    with __import__("sqlite3").connect(path) as other:
        assert (
            other.execute("SELECT summary_id FROM knowledge_summaries").fetchone()[0]
            == item["summary_id"]
        )
        if movement == "purge":
            assert other.execute("SELECT payload FROM knowledge_summaries").fetchone()[0] is None


@pytest.mark.parametrize("movement", ["edit", "delete", "policy", "snapshot"])
def test_dependency_movement_during_provider_call_cannot_publish(summary_graph, movement):
    conn, scope, _ = summary_graph

    class Moving(Provider):
        def generate(self, evidence, *, cancelled):
            value = super().generate(evidence, cancelled=cancelled)
            if movement == "edit":
                (scope.repository / "service.py").write_text('"""Changed during generation."""\n')
            elif movement == "delete":
                (scope.repository / "service.py").unlink()
            elif movement == "policy":
                conn.execute("UPDATE knowledge_projects SET policy_generation=policy_generation+1")
            else:
                (scope.repository / "service.py").write_text('"""Changed snapshot."""\n')
                refresh(conn, scope)
            return value

    if movement == "policy":
        with pytest.raises(PermissionError, match="revoked"):
            generate(conn, scope, request(), provider=Moving())
    else:
        result = generate(conn, scope, request(), provider=Moving())
        assert result["status"] == "unavailable"
        assert result["raw_bundle"]["assertions"]
        if movement in {"edit", "delete"}:
            assert all(a["subject"] != "module:service" for a in result["raw_bundle"]["assertions"])
    assert conn.execute("SELECT count(*) FROM knowledge_summaries").fetchone()[0] == 0


def test_source_refresh_preserves_distinct_history_and_retention_expires_payload(summary_graph):
    conn, scope, _ = summary_graph
    first = generate(conn, scope, request(), provider=Provider())["summary"]
    import subprocess

    (scope.repository / "README.md").write_text("Unrelated snapshot addition.\n")
    subprocess.run(["git", "-C", str(scope.repository), "add", "README.md"], check=True)
    refresh(conn, scope)
    historical = read(conn, scope, first["summary_id"])
    assert historical["freshness"] == "historical"
    second = generate(conn, scope, request(), provider=Provider())["summary"]
    assert second["snapshot_id"] != first["snapshot_id"]
    assert second["summary_id"] != first["summary_id"]
    assert conn.execute("SELECT count(*) FROM knowledge_summaries").fetchone()[0] == 2
    conn.execute("UPDATE knowledge_summaries SET created_at='2000-01-01T00:00:00+00:00'")
    retain(conn, scope)
    with pytest.raises(LookupError):
        read(conn, scope, first["summary_id"])
    assert (
        conn.execute("SELECT count(*) FROM knowledge_summaries WHERE payload IS NULL").fetchone()[0]
        == 2
    )
    assert query(conn, scope, request().context).payload["assertions"]


def test_shared_context_and_storage_budgets_leave_raw_evidence_available(summary_graph):
    conn, scope, _ = summary_graph
    generate(conn, scope, request(), provider=Provider())
    small = query(conn, scope, ContextRequest("queue", limits=QueryLimits(bytes=4096)))
    assert "summaries" not in small.payload and small.payload["assertions"]
    assert len(canonical(small.to_dict()).encode()) <= 4096
    provider = Provider()
    import harness.knowledge.summaries as summaries

    old = summaries.MAX_RETAINED
    try:
        summaries.MAX_RETAINED = 1
        result = generate(conn, scope, request("project"), provider=provider)
    finally:
        summaries.MAX_RETAINED = old
    assert result["status"] == "unavailable" and result["reason"] == "retention-budget"
    assert result["raw_bundle"]["assertions"] and provider.calls == 0


def test_pinned_or_foreign_task_cannot_receive_cached_summary(summary_graph):
    conn, scope, _ = summary_graph
    item = generate(conn, scope, request(), provider=Provider())["summary"]
    permitted = frozenset(c["version_id"] for c in item["subgraph"]["citations"][:1])
    restricted = replace(
        scope, permitted_source_versions=permitted, packet_hash="packet", permitted_digest="subset"
    )
    assert "summaries" not in query(conn, restricted, request().context).payload
    with pytest.raises(PermissionError):
        read(conn, restricted, item["summary_id"])
    # Even a local subset without a precomputed packet digest cannot inherit overview metadata.
    subset = replace(scope, permitted_source_versions=permitted)
    assert "summaries" not in query(conn, subset, request().context).payload
    with pytest.raises(PermissionError):
        read(conn, subset, item["summary_id"])


def test_actual_lesson_grant_revocation_erases_cached_derived_text(summary_graph, tmp_path):
    import sqlite3
    import subprocess

    from harness.db import connect
    from harness.knowledge.lessons import export_lesson, grant, lesson_body, revoke
    from harness.knowledge.policy import operator_scope
    from harness.knowledge.store import ensure_project
    from harness.knowledge.summary_contract import SummaryRequest
    from tests.test_knowledge_lessons import approve, install

    conn, scope, _ = summary_graph
    body = lesson_body(
        scope.project_id, "portable", 1, "queue", "Use bounded parsing", "Static only"
    )
    approval = approve(scope, body)
    exported = export_lesson(conn, scope, body, approval)
    repository = tmp_path / "destination"
    repository.mkdir()
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    destination = tmp_path / "destination.db"
    other = connect(destination)
    try:
        target = operator_scope(repository)
        ensure_project(other, target)
        grant(conn, scope, other, target, "portable", 1, grant_id="summary-sharing")
        install(other, target, exported["payload"])

        class LessonProvider(Provider):
            def generate(self, evidence, *, cancelled):
                aid = evidence["assertions"][0]["assertion_id"]
                return {
                    "claims": [
                        {
                            "text": "The imported lesson suggests bounded static parsing.",
                            "category": "fact",
                            "topic": "constraint",
                            "citations": [aid],
                        }
                    ],
                    "uncertainty": ["The imported lesson remains a suggestion."],
                    "coverage": ["Imported lesson only."],
                }, {"usage": None, "cost": None}

        result = generate(other, target, SummaryRequest("bounded"), provider=LessonProvider())
        assert result["status"] == "generated", result
        summary_id = result["summary"]["summary_id"]
        assert query(other, target, ContextRequest("bounded")).payload["summaries"]
        assert revoke(conn, scope, other, target, "summary-sharing")["status"] == "revoked"
        target = current_operator_scope(other, repository)
        with pytest.raises((LookupError, PermissionError)):
            read(other, target, summary_id)
        assert not query(other, target, ContextRequest("bounded")).payload["assertions"]
        with sqlite3.connect(destination) as observer:
            row = observer.execute(
                "SELECT payload,evidence_json FROM knowledge_summaries"
            ).fetchone()
            assert row == (None, "{}")
        assert (repository / "docs/knowledge/imports/portable.md").read_text() == exported[
            "payload"
        ]
    finally:
        other.close()


def test_combined_purge_removes_vectors_progress_and_summary_dependencies(
    summary_graph, monkeypatch
):
    from importlib import import_module

    from tests.test_knowledge_semantic import RecordingEmbedder

    conn, scope, path = summary_graph
    monkeypatch.setattr(
        import_module("harness.knowledge.semantic"), "resolve_embedder", RecordingEmbedder
    )
    semantic_request = replace(
        request(), context=replace(request().context, retrieval_mode="hybrid")
    )
    item = generate(conn, scope, semantic_request, provider=Provider())["summary"]
    before_vectors = {
        r[0] for r in conn.execute("SELECT version_id FROM knowledge_semantic_vectors")
    }
    before_progress = {
        r[0] for r in conn.execute("SELECT version_id FROM knowledge_semantic_progress")
    }
    target = item["subgraph"]["citations"][0]["version_id"]
    assert target in before_vectors and target in before_progress
    assert len(before_vectors) > 1
    purge(conn, scope, [target])
    with __import__("sqlite3").connect(path) as other:
        assert {
            r[0] for r in other.execute("SELECT version_id FROM knowledge_semantic_vectors")
        } == before_vectors - {target}
        assert {
            r[0] for r in other.execute("SELECT version_id FROM knowledge_semantic_progress")
        } == before_progress - {target}
        assert other.execute(
            "SELECT payload,evidence_json FROM knowledge_summaries"
        ).fetchone() == (None, "{}")
        assert (
            other.execute("SELECT count(*) FROM knowledge_summary_dependencies").fetchone()[0] > 0
        )
        assert other.execute(
            "SELECT 1 FROM knowledge_source_versions WHERE version_id=?", (target,)
        ).fetchone()


def test_combined_retention_bounds_payloads_preserves_pins_and_history(summary_graph, tmp_path):
    from datetime import UTC, datetime

    conn, scope, path = summary_graph
    first = generate(conn, scope, request(), provider=Provider())["summary"]
    second = generate(conn, scope, request("project"), provider=Provider())["summary"]
    import shutil

    from harness.knowledge.policy import operator_scope

    foreign_root = tmp_path / "foreign"
    shutil.copytree(scope.repository, foreign_root)
    foreign = operator_scope(foreign_root)
    refresh(conn, foreign)
    foreign_item = generate(conn, foreign, request(), provider=Provider())["summary"]
    bundles = [query(conn, scope, ContextRequest(text)) for text in ("queue", "service")]
    conn.execute("UPDATE knowledge_summaries SET created_at='2000-01-01T00:00:00+00:00'")
    recent = generate(
        conn, scope, replace(request(), subject="queue purpose"), provider=Provider()
    )["summary"]
    conn.execute("UPDATE knowledge_bundles SET created_at='2000-01-01T00:00:00+00:00'")
    conn.execute(
        "INSERT INTO knowledge_bundle_pins VALUES (?,?)",
        (bundles[0].bundle_hash, "execution:active"),
    )
    history = conn.execute("SELECT count(*) FROM knowledge_snapshots").fetchone()[0]
    result = retain(conn, scope, now=datetime(2026, 12, 3, tzinfo=UTC), limit=1)
    assert result["limit"] == 1 and result["bundles"] == 1
    assert result["protected_bundles"] == 1 and result["protected_payload_bytes"] > 0
    assert result["storage_before"] and result["storage_after"] and result["history"]
    with __import__("sqlite3").connect(path) as other:
        rows = other.execute(
            "SELECT summary_id,payload,evidence_json FROM knowledge_summaries WHERE project_id=?",
            (scope.project_id,),
        ).fetchall()
        assert {r[0] for r in rows} == {
            first["summary_id"],
            second["summary_id"],
            recent["summary_id"],
        }
        assert sum(r[1] is None and r[2] == "{}" for r in rows) == 1
        assert other.execute(
            "SELECT payload FROM knowledge_bundles WHERE bundle_hash=?", (bundles[0].bundle_hash,)
        ).fetchone()[0]
        assert other.execute("SELECT count(*) FROM knowledge_snapshots").fetchone()[0] == history
    retain(conn, scope, limit=1)
    remaining = {
        r[0]
        for r in conn.execute(
            "SELECT summary_id FROM knowledge_summaries WHERE payload IS NOT NULL"
        )
    }
    assert remaining == {recent["summary_id"], foreign_item["summary_id"]}
