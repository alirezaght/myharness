"""Public refresh costs, bounded reuse and retained history are observable (#59)."""

import importlib
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from harness.controller import HarnessController
from harness.db import connect
from harness.knowledge.integration import refresh_until_settled
from harness.knowledge.models import ContextRequest, digest
from harness.knowledge.query import explain, query
from harness.knowledge.refresh import refresh
from harness.knowledge.retention import retain
from tests.test_knowledge_lifecycle import git, members
from tests.test_knowledge_lifecycle import graph as graph

refresh_module = importlib.import_module("harness.knowledge.refresh")


def _citations(conn, scope, text):
    bundle = query(conn, scope, ContextRequest(text))
    assert bundle.payload["assertions"]
    assert bundle.payload["citations"]
    for citation in bundle.payload["citations"]:
        raw = (scope.repository / citation["locator"]).read_bytes()
        assert digest(raw[citation["start_byte"] : citation["end_byte"]]) == citation["span_sha256"]
    return bundle


def test_four_scenarios_measure_reads_reuse_growth_and_current_citations(graph):
    conn, scope = graph
    config = scope.repository / "pyproject.toml"
    config.write_text('[project]\nname = "alpha"\n')
    git(scope.repository, "add", ".")
    byte_count = sum((scope.repository / p).stat().st_size for p in ("a.py", "b.py", config.name))
    cold = refresh(conn, scope, facts=None)
    before_bundle = _citations(conn, scope, "alpha")
    warm = refresh(conn, scope, facts=None)
    assert warm.snapshot_id == cold.snapshot_id and warm.status == "unchanged"
    (scope.repository / "a.py").write_text("import changed\n")
    edited = refresh(conn, scope, facts=None)
    bundle = _citations(conn, scope, "changed")
    assert {c["version_id"] for c in bundle.payload["citations"]}.isdisjoint(
        {c["version_id"] for c in before_bundle.payload["citations"] if c["locator"] == "a.py"}
    )
    config.write_text('[project]\nname = "updated"\n')
    configured = refresh(conn, scope, facts=None)
    _citations(conn, scope, "updated")
    assert [r.diagnostics["extracted_sources"] for r in (cold, warm, edited, configured)] == [
        3,
        0,
        1,
        1,
    ]
    assert [r.diagnostics["reused_sources"] for r in (cold, warm, edited, configured)] == [
        0,
        3,
        2,
        2,
    ]
    assert cold.diagnostics["bytes_read"] == warm.diagnostics["bytes_read"] == byte_count
    assert cold.diagnostics["revalidation_bytes_read"] == byte_count
    assert warm.diagnostics["revalidation_files_read"] == 0
    for result in (cold, warm, edited, configured):
        metrics = result.diagnostics
        assert metrics["files_read"] == metrics["inventory_files"] == 3
        assert metrics["read_failures"] == 0
        assert metrics["elapsed_seconds"] >= metrics["scan_seconds"] > 0
        assert metrics["read_hash_seconds"] >= metrics["hash_seconds"] > 0
        assert metrics["estimated_remaining_seconds"] is None
        assert "full inventory" in metrics["reconciliation"]
        assert metrics["storage_after"]["logical_bytes"] > 0
    assert warm.diagnostics["logical_growth_bytes"] == 0
    assert configured.diagnostics["history"]["snapshots"] == 3
    assert configured.diagnostics["history"]["versions"] == 5
    db = Path(conn.execute("PRAGMA database_list").fetchone()[2])
    with closing(connect(db)) as reopened:
        assert (
            members(reopened, configured.snapshot_id)["a.py"]["version_id"]
            == members(conn, edited.snapshot_id)["a.py"]["version_id"]
        )
        assert reopened.execute("PRAGMA foreign_key_check").fetchall() == []


def test_settlement_aggregates_all_rounds_and_reports_bounded_deferral(graph, monkeypatch):
    conn, scope = graph
    monkeypatch.setattr(refresh_module, "MAX_PUBLISH_SOURCES", 1)
    controller = HarnessController(conn)
    partial = refresh_until_settled(controller, scope, rounds=1, facts=None)
    assert partial.status == "published-partial"
    assert partial.diagnostics["rounds"] == 1
    assert partial.diagnostics["pending_sources"] == 1
    assert partial.diagnostics["estimated_remaining_seconds"] is None
    # Restart with the partial graph; report only this invocation's work.
    result = refresh_until_settled(controller, scope, facts=None)
    assert result.status == "published"
    assert result.diagnostics["pending_sources"] == 0
    assert result.diagnostics["extracted_sources"] == 1
    assert result.diagnostics["reused_sources"] == 1
    assert all(
        r["membership_state"] == "present" for r in members(conn, result.snapshot_id).values()
    )
    # Fresh multi-round refresh must include the first round's reads and extraction.
    (scope.repository / "a.py").write_text("import one\n")
    (scope.repository / "b.py").write_text("import two\n")
    result = refresh_until_settled(controller, scope, facts=None)
    assert result.diagnostics["round_statuses"] == ["published-partial", "published"]
    assert result.diagnostics["rounds"] == 2
    assert result.diagnostics["files_read"] == 4
    assert result.diagnostics["extracted_sources"] == 2
    assert result.diagnostics["reused_sources"] == 1
    _citations(conn, scope, "one two")


def test_warm_bulk_lookup_is_bounded_and_current_purge_is_still_enforced(graph):
    conn, scope = graph
    for i in range(805):
        (scope.repository / f"m{i}.py").write_text(f"def worker_{i}():\n    return {i}\n")
    git(scope.repository, "add", ".")
    first = refresh(conn, scope, facts=None)
    statements = []
    conn.set_trace_callback(statements.append)
    try:
        warm = refresh(conn, scope, facts=None)
    finally:
        conn.set_trace_callback(None)
    assert warm.status == "unchanged" and warm.snapshot_id == first.snapshot_id
    assert warm.diagnostics["files_read"] == 807
    assert warm.diagnostics["reused_sources"] == 807
    assert warm.diagnostics["extracted_sources"] == 0
    lookups = [
        s
        for s in statements
        if s.startswith("SELECT") and ("knowledge_extraction_cache" in s or "knowledge_purges" in s)
    ]
    assert (
        len(lookups) <= 7
    )  # one project key scan and two three-chunk reads, rather than 1614 lookups
    from harness.knowledge.policy import current_operator_scope
    from harness.knowledge.retention import purge

    version = members(conn, first.snapshot_id)["a.py"]["version_id"]
    purge(conn, scope, [version])
    current = current_operator_scope(conn, scope.repository)
    result = refresh(conn, current, facts=None)
    assert any(g.get("reason") == "purged" and g["locator"] == "a.py" for g in result.coverage)
    assert "a.py" not in {
        c["locator"] for c in query(conn, current, ContextRequest("alpha")).payload["citations"]
    }


def test_retention_reports_eligible_and_protected_history_after_bounded_expiry(graph):
    conn, scope = graph
    first = refresh(conn, scope, facts=None)
    bundles = [_citations(conn, scope, text) for text in ("alpha", "beta", "import")]
    for bundle in bundles:
        conn.execute(
            "UPDATE knowledge_bundles SET created_at='2026-01-01' WHERE bundle_hash=?",
            (bundle.bundle_hash,),
        )
    conn.execute(
        "INSERT INTO knowledge_bundle_pins VALUES (?,?)", (bundles[0].bundle_hash, "review:pinned")
    )
    (scope.repository / "b.py").write_text("import changed\n")
    active = refresh(conn, scope, facts=None)
    retained_members = members(conn, first.snapshot_id)
    result = retain(conn, scope, now=datetime(2026, 12, 1, tzinfo=UTC), limit=1)
    assert result["bundles"] == result["eligible_remaining"] == 1
    assert result["protected_bundles"] == result["history"]["pinned_bundles"] == 1
    assert result["protected_payload_bytes"] > 0 and result["eligible_payload_bytes"] > 0
    assert result["history"]["snapshots"] == 2 and result["history"]["versions"] == 3
    assert result["storage_after"]["logical_bytes"] >= result["storage_after"]["reusable_bytes"]
    assert members(conn, first.snapshot_id) == retained_members
    assert (
        conn.execute("SELECT active_snapshot_id FROM knowledge_projects").fetchone()[0]
        == active.snapshot_id
    )
    assert explain(
        conn, scope, bundles[0].bundle_hash, bundles[0].payload["assertions"][0]["assertion_id"]
    )
    again = retain(conn, scope, now=datetime(2026, 12, 1, tzinfo=UTC), limit=1)
    assert again["bundles"] == 1 and again["eligible_remaining"] == 0
    db = Path(conn.execute("PRAGMA database_list").fetchone()[2])
    with closing(connect(db)) as reopened:
        assert (
            reopened.execute(
                "SELECT count(*) FROM knowledge_bundles WHERE payload IS NOT NULL"
            ).fetchone()[0]
            == 1
        )
        assert members(reopened, first.snapshot_id) == retained_members
        assert reopened.execute("PRAGMA foreign_key_check").fetchall() == []


def test_racing_source_is_withheld_and_failed_publication_preserves_snapshot(graph, monkeypatch):
    import sqlite3

    conn, scope = graph
    initial = refresh(conn, scope, facts=None)
    (scope.repository / "a.py").write_text("import changed\n")
    actual = refresh_module.read_source

    def moved(root, locator, limit):
        if locator == "a.py":
            (root / locator).write_text("import raced\n")
        return actual(root, locator, limit)

    monkeypatch.setattr(refresh_module, "read_source", moved)
    raced = refresh(conn, scope, facts=None)
    # With no other changed source to publish, the existing contract retains the pointer.
    assert raced.status == "incomplete" and raced.snapshot_id == initial.snapshot_id
    assert any(g["status"] == "unstable" for g in raced.coverage)
    assert raced.diagnostics["coverage_gaps"] > 0
    assert "a.py" not in {
        c["locator"]
        for c in query(conn, scope, ContextRequest("alpha changed")).payload["citations"]
    }
    monkeypatch.setattr(refresh_module, "read_source", actual)
    conn.execute(
        "CREATE TEMP TRIGGER fail_cursor BEFORE INSERT ON knowledge_snapshot_cursor "
        "BEGIN SELECT RAISE(ABORT, 'injected'); END"
    )
    with pytest.raises(sqlite3.IntegrityError, match="injected"):
        refresh(conn, scope, facts=None)
    assert (
        conn.execute("SELECT active_snapshot_id FROM knowledge_projects").fetchone()[0]
        == raced.snapshot_id
    )
    assert members(conn, initial.snapshot_id)["a.py"]["membership_state"] == "present"
    assert (
        conn.execute(
            "SELECT status FROM knowledge_refresh_attempts ORDER BY rowid DESC LIMIT 1"
        ).fetchone()[0]
        == "incomplete"
    )


def test_profile_reproduces_four_phases_and_refuses_existing_output(graph, tmp_path):
    import json

    from scripts.knowledge_evaluation.refresh_profile import profile

    _, scope = graph
    root = scope.repository
    directory = root / "harness/knowledge"
    directory.mkdir(parents=True)
    (directory / "consumers.py").write_text(
        '"""knowledge refresh consumers"""\ndef lookup():\n    return 3\n'
    )
    (directory / "sources.py").write_text('"""separate sensitive refusal corpus"""\n')
    (root / "pyproject.toml").write_text('[project]\nname = "knowledge"\n')
    git(root, "add", ".")
    git(
        root,
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "profile corpus",
    )
    output = tmp_path / "measurement"
    rows = profile(output, source=root, revision="HEAD")
    persisted = json.loads((output / "results.json").read_text())
    assert persisted == rows
    assert [r["phase"] for r in rows] == ["cold", "warm", "one-file-edit", "configuration-change"]
    assert [r["metrics"]["extracted_sources"] for r in rows] == [2, 0, 1, 1]
    assert [r["metrics"]["reused_sources"] for r in rows] == [0, 2, 1, 1]
    assert {r["corpus_files"] for r in rows} == {2}
    assert all(r["query_seconds"] > 0 and r["query_citations"] > 0 for r in rows)
    assert rows[-1]["history_after_query"]["snapshots"] == 3
    assert all(r["structure_space"]["status"] in {"measured", "unavailable"} for r in rows)
    with pytest.raises(FileExistsError):
        profile(output, source=root, revision="HEAD")
    assert json.loads((output / "results.json").read_text()) == rows


def test_restart_and_rename_reconcile_without_watcher_and_drop_old_citations(graph):
    conn, scope = graph
    first = refresh(conn, scope, facts=None)
    original_version = members(conn, first.snapshot_id)["a.py"]["version_id"]
    (scope.repository / "a.py").rename(scope.repository / "renamed.py")
    git(scope.repository, "add", "-A")
    database = Path(conn.execute("PRAGMA database_list").fetchone()[2])
    with closing(connect(database)) as reopened:
        result = refresh(reopened, scope, facts=None)
        membership = members(reopened, result.snapshot_id)
        assert membership["a.py"]["membership_state"] == "deleted"
        assert membership["renamed.py"]["membership_state"] == "present"
        assert membership["renamed.py"]["version_id"] != original_version
        citations = _citations(reopened, scope, "alpha").payload["citations"]
        assert "renamed.py" in {c["locator"] for c in citations}
        assert original_version not in {c["version_id"] for c in citations}
        assert result.diagnostics["extracted_sources"] == 1
        assert refresh(reopened, scope, facts=None).diagnostics["extracted_sources"] == 0


def test_facts_unavailable_is_reported_and_text_fallback_is_reused(graph):
    from harness.knowledge.al_facts import FactsUnavailable
    from harness.knowledge.models import EXTRACTOR_VERSION

    conn, scope = graph

    class UnavailableFacts:
        def query(self, *args):
            raise FactsUnavailable("injected transport refusal")

    result = refresh(conn, scope, facts=UnavailableFacts())
    assert result.status == "published"
    assert any(g.get("reason") == "al-facts-unavailable" for g in result.coverage)
    assert {
        r[0] for r in conn.execute("SELECT extractor_version FROM knowledge_source_versions")
    } == {EXTRACTOR_VERSION}
    assert result.diagnostics["extracted_sources"] == 2
    _citations(conn, scope, "alpha")
    warm = refresh(conn, scope, facts=UnavailableFacts())
    assert warm.snapshot_id == result.snapshot_id
    assert warm.status == "unchanged"
    assert warm.diagnostics["extracted_sources"] == 0
    assert warm.diagnostics["reused_sources"] == 2
    assert any(g.get("reason") == "al-facts-unavailable" for g in warm.coverage)
