"""Development cases; held-out model relevance evaluation lives in separate fixtures."""

import os
import subprocess
from dataclasses import replace
from importlib import import_module

import pytest

from harness.db import connect
from harness.knowledge.models import ContextRequest, RefreshRequest, canonical, digest
from harness.knowledge.query import explain, query
from harness.knowledge.refresh import refresh
from harness.knowledge.retention import purge
from harness.knowledge.semantic import LocalOnnxEmbedder, ModelIdentity, SemanticUnavailable
from harness.knowledge.semantic_chunks import chunks
from tests.test_knowledge_snapshots import graph as graph


class RecordingEmbedder:
    """Fault/control adapter, not model quality evidence."""

    identity = ModelIdentity(runtime="test-control", dimension=3)

    def __init__(self):
        self.calls = []
        self.hook = None

    def embed(self, texts):
        self.calls.append(texts)
        if self.hook and texts != ("serve\n",):
            hook, self.hook = self.hook, None
            hook()
        return tuple((1.0, 0.0, 0.0) for _ in texts)


@pytest.fixture
def recording(monkeypatch):
    adapter = RecordingEmbedder()
    module = import_module("harness.knowledge.semantic")
    monkeypatch.setattr(module, "resolve_embedder", lambda: adapter)
    return adapter


def request(text="serve", mode="hybrid"):
    return ContextRequest(text, retrieval_mode=mode)


def test_cache_reopens_reuses_and_migrates_without_rewriting_history(graph, recording):
    conn, scope = graph
    snapshot = refresh(conn, scope).snapshot_id
    first = query(conn, scope, request())
    count = first.payload["retrieval"]["inferred_chunks"]
    assert count > 0
    assert first.payload["semantic_selection"]
    assert first.payload["assertions"]
    assert all(a["confidence"] == 1 for a in first.payload["assertions"])
    db_path = conn.execute("PRAGMA database_list").fetchone()[2]
    reopened = connect(db_path)
    try:
        recording.calls.clear()
        warm = query(reopened, scope, request())
        assert warm.payload["retrieval"]["cache_hits"] == count
        assert warm.payload["retrieval"]["inferred_chunks"] == 0
        assert recording.calls == [("serve\n",)]
        assert reopened.execute(
            "SELECT 1 FROM knowledge_snapshots WHERE snapshot_id=?", (snapshot,)
        ).fetchone()
        recording.identity = replace(recording.identity, pooling="changed-model-contract")
        migrated = query(reopened, scope, request())
        assert migrated.payload["retrieval"]["cache_hits"] == 0
        assert migrated.payload["retrieval"]["inferred_chunks"] == count
        assert migrated.payload["retrieval"]["model"]["pooling"] == "changed-model-contract"
    finally:
        reopened.close()


def test_partition_precedes_model_and_warm_cache_ranking(graph, recording):
    conn, scope = graph
    refresh(conn, scope)
    query(conn, scope, request())
    version = conn.execute(
        "SELECT v.version_id FROM knowledge_source_versions v "
        "JOIN knowledge_sources s USING(source_id) WHERE s.locator='consumer.py'"
    ).fetchone()[0]
    restricted = replace(scope, permitted_source_versions=frozenset({version}))
    recording.calls.clear()
    bundle = query(conn, restricted, request())
    assert {c["locator"] for c in bundle.payload["citations"]} == {"consumer.py"}
    assert recording.calls == [("serve\n",)]
    assert bundle.payload["retrieval"]["cache_hits"] == 1
    assert bundle.payload["retrieval"]["eligible_source_versions"] == 1
    assert bundle.payload["retrieval"]["indexed_source_versions"] == 1
    assert bundle.payload["retrieval"]["indexed_vector_bytes"] == 12
    assert all(a["object"] != "symbol:service:serve" for a in bundle.payload["assertions"])


def test_stale_delete_edit_and_purge_discard_derived_vectors(graph, recording):
    conn, scope = graph
    refresh(conn, scope)
    old = query(conn, scope, request())
    versions = {c["version_id"] for c in old.payload["citations"]}
    (scope.repository / "service.py").unlink()
    stale = query(conn, scope, request())
    assert all(c["locator"] != "service.py" for c in stale.payload["citations"])
    (scope.repository / "service.py").write_text("def changed():\n    return 2\n")
    refresh(conn, scope)
    changed = query(conn, scope, request("changed"))
    assert changed.payload["retrieval"]["inferred_chunks"] > 0
    assert any(a["object"] == "symbol:service:changed" for a in changed.payload["assertions"])
    purge(conn, scope, versions)
    assert not conn.execute(
        "SELECT 1 FROM knowledge_semantic_vectors WHERE version_id=?", (next(iter(versions)),)
    ).fetchone()
    assert conn.execute(
        "SELECT 1 FROM knowledge_snapshots WHERE snapshot_id=?", (old.payload["snapshot_id"],)
    ).fetchone()


def test_revocation_during_inference_cannot_publish(graph, recording):
    conn, scope = graph
    refresh(conn, scope)
    version = conn.execute("SELECT version_id FROM knowledge_source_versions LIMIT 1").fetchone()[0]
    recording.hook = lambda: purge(conn, scope, [version])
    with pytest.raises(PermissionError, match="no longer permitted|policy revoked or stale"):
        query(conn, scope, request())
    assert conn.execute("SELECT count(*) FROM knowledge_semantic_vectors").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM knowledge_bundles").fetchone()[0] == 0


def test_source_change_during_inference_degrades_to_current_graph(graph, recording):
    conn, scope = graph
    refresh(conn, scope)
    recording.hook = lambda: (scope.repository / "service.py").write_text(
        "def replacement():\n    pass\n"
    )
    result = query(conn, scope, request())
    assert result.payload["retrieval"]["availability"] == "semantic-source-stale"
    assert result.payload["retrieval"]["effective_mode"] == "graph"
    assert result.payload["semantic_selection"] == {}
    assert all(c["locator"] != "service.py" for c in result.payload["citations"])
    assert conn.execute("SELECT count(*) FROM knowledge_semantic_vectors").fetchone()[0] == 0


def test_capacity_and_missing_model_preserve_literal_results(graph, recording, monkeypatch):
    conn, scope = graph
    refresh(conn, scope)
    store = import_module("harness.knowledge.semantic_store")
    monkeypatch.setattr(store, "MAX_PROJECT_ROWS", 0)
    bounded = query(conn, scope, request())
    assert bounded.payload["retrieval"]["partial"] is True
    assert bounded.payload["assertions"]
    assert conn.execute("SELECT count(*) FROM knowledge_semantic_vectors").fetchone()[0] == 0
    module = import_module("harness.knowledge.semantic")
    monkeypatch.setattr(module, "resolve_embedder", lambda: None)
    offline = query(conn, scope, request())
    assert offline.payload["retrieval"]["effective_mode"] == "graph"
    assert offline.payload["retrieval"]["availability"] == "model-not-configured"
    assert any(a["object"] == "symbol:service:serve" for a in offline.payload["assertions"])
    with pytest.raises(SemanticUnavailable, match="model-unavailable"):
        LocalOnnxEmbedder(scope.repository / "missing")


def test_chunks_preserve_multibyte_spans_and_definition_association():
    raw = ("# Résumé\n\n" + "é" * 3000 + "\n").encode()
    evidence = (
        {"assertion_id": "a", "predicate": "described-by", "start_byte": 0, "end_byte": len(raw)},
    )
    units = chunks(raw, "text", evidence)
    assert len(units) >= 2
    for unit in units:
        assert raw[unit.start : unit.end].decode() == unit.text
        assert digest(raw[unit.start : unit.end]) == unit.sha256
        assert unit.assertions == ("a",)
        assert len(unit.text.encode()) <= 4096


@pytest.mark.skipif(
    not (
        os.environ.get("HARNESS_TEST_KNOWLEDGE_MODEL") or os.environ.get("HARNESS_KNOWLEDGE_MODEL")
    ),
    reason="pinned model not provisioned",
)
def test_real_local_model_paraphrase_delivers_byte_correct_context(graph, monkeypatch):
    conn, scope = graph
    import onnxruntime as ort

    disabled = []
    original_disable, original_session = ort.disable_telemetry_events, ort.InferenceSession

    def disable():
        disabled.append(True)
        original_disable()

    def session(*args, **kwargs):
        assert disabled, "optional telemetry must be disabled before model session construction"
        return original_session(*args, **kwargs)

    monkeypatch.setattr(ort, "disable_telemetry_events", disable)
    monkeypatch.setattr(ort, "InferenceSession", session)
    monkeypatch.setenv(
        "HARNESS_KNOWLEDGE_MODEL",
        os.environ.get("HARNESS_TEST_KNOWLEDGE_MODEL") or os.environ["HARNESS_KNOWLEDGE_MODEL"],
    )
    (scope.repository / "service.py").write_text(
        "def restore_archive():\n"
        '    """Recover lost records from durable backup storage."""\n    return True\n'
    )
    refresh(conn, scope)
    baseline = query(
        conn,
        scope,
        request("Retrieve erased information using a saved copy?", mode="graph"),
    )
    assert all(
        a["object"] != "symbol:service:restore_archive" for a in baseline.payload["assertions"]
    )
    result = query(conn, scope, request("Retrieve erased information using a saved copy?"))
    assert result.payload["retrieval"]["availability"] == "available"
    from harness.execution_logs import redact_value

    assert redact_value(result.payload["retrieval"]) == result.payload["retrieval"]
    assert result.payload["retrieval"]["inferred_chunks"] > 0
    target = next(
        a for a in result.payload["assertions"] if a["object"] == "symbol:service:restore_archive"
    )
    assert target["assertion_id"] in result.payload["semantic_selection"]
    refs = explain(conn, scope, result.bundle_hash, target["assertion_id"], include_evidence=True)[
        "citations"
    ]
    assert any("durable backup storage" in ref["text"] for ref in refs)
    assert all(
        digest((scope.repository / c["locator"]).read_bytes()) == c["content_sha256"] for c in refs
    )
    assert target["verification"] == "source-backed"
    assert result.payload["retrieval"]["remote_cost_usd"] == 0
    assert result.payload["retrieval"]["local_compute_cost_usd"] is None
    reopened = connect(conn.execute("PRAGMA database_list").fetchone()[2])
    try:
        warm = query(reopened, scope, request("Retrieve erased information using a saved copy?"))
        assert warm.payload["retrieval"]["inferred_chunks"] == 0
        assert warm.payload["retrieval"]["cache_hits"] > 0
        rows = reopened.execute(
            "SELECT c.*,s.locator FROM knowledge_semantic_vectors c "
            "JOIN knowledge_source_versions v USING(version_id) "
            "JOIN knowledge_sources s USING(source_id) WHERE c.project_id=?",
            (scope.project_id,),
        ).fetchall()
        assert rows
        for row in rows:
            raw = (scope.repository / row["locator"]).read_bytes()
            assert row["content_sha256"] == digest(raw)
            assert row["span_sha256"] == digest(raw[row["start_byte"] : row["end_byte"]])
            assert row["model_id"] == warm.payload["retrieval"]["model_identity"]
            assert row["dimension"] == 384 and len(row["vector"]) == 1536
    finally:
        reopened.close()


def test_modes_preserve_exact_references_and_association_is_not_an_edge(graph, recording):
    conn, scope = graph
    refresh(conn, scope)
    results = {
        mode: query(
            conn,
            scope,
            ContextRequest("serve", entity_refs=("symbol:service:serve",), retrieval_mode=mode),
        ).payload
        for mode in ("lexical", "semantic", "graph", "hybrid")
    }
    for mode, payload in results.items():
        assert payload["retrieval"]["effective_mode"] == mode
        assert any(a["object"] == "symbol:service:serve" for a in payload["assertions"])
        assert all(a["predicate"] != "semantic-association" for a in payload["assertions"])
        assert all(
            e["predicate"] != "semantic-association" for p in payload["paths"] for e in p["edges"]
        )
        if mode in {"lexical", "semantic"}:
            assert payload["paths"] == []
    assert results["lexical"]["semantic_selection"] == {}
    with pytest.raises(ValueError, match="retrieval mode"):
        query(conn, scope, request(mode="unknown"))


@pytest.mark.parametrize(
    "assignment",
    [
        'password = "excluded-secret-value"\n',
        'settings = {"password":"excluded-secret-value"}\n',
    ],
)
def test_sensitive_source_and_sensitive_query_never_reach_model(graph, recording, assignment):
    conn, scope = graph
    (scope.repository / "service.py").write_text(assignment)
    refresh(conn, scope)
    safe = query(conn, scope, request("recover"))
    assert all(c["locator"] != "service.py" for c in safe.payload["citations"])
    before = len(recording.calls)
    result = query(conn, scope, request('{"api_key":"sensitive-query-value"}'))
    assert len(recording.calls) == before
    assert result.payload["retrieval"]["availability"] == "query-sensitive"
    assert all(
        "excluded-secret-value" not in text and "sensitive-query-value" not in text
        for batch in recording.calls
        for text in batch
    )
    assert all(c["locator"] != "service.py" for c in result.payload["citations"])


def test_malformed_model_output_falls_back_without_partial_cache(graph, recording):
    conn, scope = graph
    refresh(conn, scope)
    recording.embed = lambda texts: ((float("nan"), 0.0, 0.0),) * len(texts)
    result = query(conn, scope, request())
    assert result.payload["retrieval"]["availability"] == "invalid-model-output"
    assert result.payload["retrieval"]["effective_mode"] == "graph"
    assert result.payload["assertions"]
    assert conn.execute("SELECT count(*) FROM knowledge_semantic_vectors").fetchone()[0] == 0


def test_index_progresses_beyond_first_window_and_stale_proposals_backfill(graph, recording):
    conn, scope = graph
    for number in range(14):
        (scope.repository / f"archive_{number}.py").write_text(
            f'def archive_{number}():\n    """Store numbered records."""\n    pass\n'
        )
    subprocess.run(["git", "-C", str(scope.repository), "add", "."], check=True)
    refresh(conn, scope)
    versions = conn.execute(
        "SELECT v.version_id,s.locator FROM knowledge_source_versions v "
        "JOIN knowledge_sources s USING(source_id) ORDER BY v.version_id"
    ).fetchall()
    target = versions[-1]
    stale = versions[-2]
    target_text = (scope.repository / target["locator"]).read_text()
    stale_text = (scope.repository / stale["locator"]).read_text()

    def controlled_vectors(texts):
        return tuple(
            (1.0, 0.0, 0.0)
            if text == "recover\n" or text in stale_text
            else (0.8, 0.6, 0.0)
            if text in target_text
            else (0.0, 1.0, 0.0)
            for text in texts
        )

    recording.embed = controlled_vectors
    first = query(conn, scope, request("recover", mode="semantic"))
    assert target["version_id"] not in {c["version_id"] for c in first.payload["citations"]}
    for _ in range(6):
        query(conn, scope, request("recover", mode="semantic"))
    assert (
        conn.execute(
            "SELECT complete FROM knowledge_semantic_progress WHERE version_id=?",
            (target["version_id"],),
        ).fetchone()[0]
        == 1
    )
    warm = query(conn, scope, request("recover", mode="semantic"))
    assert target["version_id"] in {c["version_id"] for c in warm.payload["citations"]}
    assert warm.payload["retrieval"]["eligible_source_versions"] == len(versions)
    assert warm.payload["retrieval"]["indexed_source_versions"] == len(versions)
    (scope.repository / stale["locator"]).write_text("# removed stale high-scoring record\n")
    fresh = query(conn, scope, request("recover", mode="semantic"))
    assert target["version_id"] in {c["version_id"] for c in fresh.payload["citations"]}
    assert stale["version_id"] not in {c["version_id"] for c in fresh.payload["citations"]}
    assert fresh.payload["retrieval"]["availability"] == "available"


def test_appended_schema_rejects_untrusted_huge_versions_without_migrating(graph):
    from harness.db import _migrations
    from harness.migration_compatibility import validate_history

    conn, _ = graph
    conn.execute("INSERT INTO schema_migrations VALUES (1000000000000,'unknown.sql','now')")
    with pytest.raises(RuntimeError, match="appended prefix"):
        validate_history(conn, _migrations())
    assert (
        conn.execute("SELECT name FROM schema_migrations WHERE version=26").fetchone()[0]
        == "0026_knowledge_semantic.sql"
    )
    assert conn.execute("SELECT count(*) FROM knowledge_semantic_vectors").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM knowledge_semantic_progress").fetchone()[0] == 0
    assert dict((v, name) for v, name, _ in _migrations())[26] == "0026_knowledge_semantic.sql"


def test_unreadable_missing_sources_do_not_pin_incremental_indexing(graph, recording):
    conn, scope = graph
    for number in range(12):
        (scope.repository / f"pending_{number}.py").write_text(
            f"def pending_{number}():\n    pass\n"
        )
    subprocess.run(["git", "-C", str(scope.repository), "add", "."], check=True)
    refresh(conn, scope)
    versions = conn.execute(
        "SELECT v.version_id,s.locator FROM knowledge_source_versions v "
        "JOIN knowledge_sources s USING(source_id) ORDER BY v.version_id"
    ).fetchall()
    for row in versions[:6]:
        (scope.repository / row["locator"]).unlink()
    target = versions[-1]["version_id"]
    for _ in range(6):
        query(conn, scope, request())
    assert (
        conn.execute(
            "SELECT complete FROM knowledge_semantic_progress WHERE version_id=?", (target,)
        ).fetchone()[0]
        == 1
    )
    assert (
        conn.execute(
            "SELECT complete FROM knowledge_semantic_progress WHERE version_id=?",
            (versions[0]["version_id"],),
        ).fetchone()[0]
        == 0
    )


def test_ordinary_credential_policy_text_remains_eligible(graph, recording):
    conn, scope = graph
    text = 'policy = "Password resets require administrator approval."\n'
    (scope.repository / "service.py").write_text(text)
    refresh(conn, scope)
    result = query(conn, scope, request("administrator"))
    assert any(c["locator"] == "service.py" for c in result.payload["citations"])
    assert any(
        "Password resets require administrator approval." in item
        for batch in recording.calls
        for item in batch
    )


def test_immutable_historical_chunks_reuse_without_pruning_each_other(graph, recording):
    from tests.test_knowledge_commit_snapshots import commit

    conn, scope = graph
    (scope.repository / "service.py").write_text(
        "def serve():\n    return 1\n\ndef archive():\n    return 2\n"
    )
    original = commit(scope.repository)
    old = refresh(conn, scope, RefreshRequest(commit=original))
    query(conn, scope, request())
    (scope.repository / "service.py").write_text("def replacement():\n    return 3\n")
    current = commit(scope.repository)
    refresh(conn, scope, RefreshRequest(commit=current))
    query(conn, scope, request("replacement"))
    historical = ContextRequest("serve", as_of_snapshot=old.snapshot_id, retrieval_mode="hybrid")
    first = query(conn, scope, historical)
    assert first.payload["retrieval"]["inferred_chunks"] >= 2
    second = query(conn, scope, historical)
    assert second.payload["retrieval"]["inferred_chunks"] == 0
    assert second.payload["retrieval"]["cache_hits"] >= 2
    assert second.payload["commit"] == original
    assert any(a["object"] == "symbol:service:archive" for a in second.payload["assertions"])


def assert_current_citations(scope, bundle):
    assert bundle.payload["citations"]
    for citation in bundle.payload["citations"]:
        raw = (scope.repository / citation["locator"]).read_bytes()
        assert digest(raw) == citation["content_sha256"]
        assert digest(raw[citation["start_byte"] : citation["end_byte"]]) == citation["span_sha256"]


def test_typed_query_keeps_fusion_order_under_lexical_competition(graph, recording):
    conn, scope = graph
    (scope.repository / "service.py").write_text(
        'def restore():\n    """serve records with durable recovery '
        + " ".join(f"context{n}" for n in range(100))
        + '."""\n    pass\n'
    )
    # One literal hit competes with two hits in longer evidence: fusion is strict,
    # independent of assertion-ID ordering among the source-description rows.
    (scope.repository / "literal.py").write_text("def serve():\n    pass\n")
    subprocess.run(["git", "-C", str(scope.repository), "add", "."], check=True)
    refresh(conn, scope)

    def vectors(texts):
        return tuple(
            (1.0, 0.0, 0.0)
            if text == "serve records\n" or "def restore" in text
            else (0.2, 0.98, 0.0)
            if "def serve" in text
            else (0.8, 0.6, 0.0)
            for text in texts
        )

    recording.embed = vectors
    preferences = ContextRequest("serve records", stage="planning", retrieval_mode="graph")
    literal = query(conn, scope, preferences)
    fused = query(conn, scope, replace(preferences, retrieval_mode="hybrid"))

    def definitions(bundle):
        return [a["object"] for a in bundle.payload["assertions"] if a["predicate"] == "defines"]

    assert definitions(literal)[:2] == ["symbol:literal:serve", "symbol:service:restore"]
    assert definitions(fused)[:2] == ["symbol:service:restore", "symbol:literal:serve"]
    assert definitions(
        query(conn, scope, replace(preferences, retrieval_mode="hybrid"))
    ) == definitions(fused)
    selected = fused.payload["context"]["presentation"]["selection"]
    assert any("semantic-association" in item["reasons"] for item in selected)
    assert all(
        ("semantic-association" in item["reasons"])
        == (item["assertion_id"] in fused.payload["semantic_selection"])
        for item in selected
    )
    assert_current_citations(scope, fused)


@pytest.fixture
def staged_graph(tmp_path):
    import json

    from harness.knowledge.policy import operator_scope
    from tests.al_facts_support import source_facts
    from tests.test_knowledge_engineering_paths import CLIENT, SERVER

    root = tmp_path / "staged"
    root.mkdir()
    sources = {
        "server.py": SERVER,
        "app.js": CLIENT,
        "test_server.py": b"from server import Handler\n",
        "AGENTS.md": b"Review failure stream contracts before changing server.py.\n",
        "links.md": (
            "```engineering-links\n"
            + json.dumps(
                {
                    "schema": 1,
                    "links": [
                        {
                            "subject": "event:sse:/events#failure",
                            "relation": "relevant-test",
                            "target": "module:test_server",
                            "support": "Declared failure stream regression relevance.",
                        }
                    ],
                }
            )
            + "\n```\n"
        ).encode(),
    }
    for name, raw in sources.items():
        (root / name).write_bytes(raw)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    with connect(tmp_path / "staged.db") as conn:
        scope = operator_scope(root)
        refresh(conn, scope, facts=source_facts(root, tmp_path / "facts"))
        yield conn, scope


def staged_request(stage, mode="hybrid"):
    return ContextRequest(
        "failure stream",
        stage=stage,
        retrieval_mode=mode,
        objective="find regression tests" if stage == "verification" else "",
        entity_refs=("event:sse:/events#failure",),
        affected_entities=("file:server.py",),
    )


def assert_staged_evidence(scope, bundle):
    assertions = bundle.payload["assertions"]
    assert {a["predicate"] for a in assertions} >= {"produces", "consumes", "relevant-test"}
    declarations = [
        a
        for a in assertions
        if a["predicate"] == "relevant-test"
        and a["applicability"].get("evidence_kind") == "declaration"
    ]
    assert declarations and all(a["verification"] == "unverified" for a in declarations)
    assert all(a["predicate"] != "semantic-association" for a in assertions)
    assert_current_citations(scope, bundle)


@pytest.mark.skipif(
    not os.environ.get("HARNESS_TEST_KNOWLEDGE_MODEL"), reason="pinned model not provisioned"
)
@pytest.mark.parametrize("stage", ["planning", "implementation", "verification"])
def test_real_local_model_staged_engineering_query(staged_graph, monkeypatch, stage):
    conn, scope = staged_graph
    monkeypatch.setenv("HARNESS_KNOWLEDGE_MODEL", os.environ["HARNESS_TEST_KNOWLEDGE_MODEL"])
    first = query(conn, scope, staged_request(stage))
    assert first.payload["retrieval"]["availability"] == "available"
    assert first.payload["retrieval"]["inferred_chunks"] > 0
    assert first.payload["retrieval"]["model"]["dimension"] == 384
    assert_staged_evidence(scope, first)
    selected = first.payload["context"]["presentation"]["selection"]
    assert any("semantic-association" in item["reasons"] for item in selected)
    target = next(a for a in first.payload["assertions"] if a["predicate"] == "produces")
    refs = explain(conn, scope, first.bundle_hash, target["assertion_id"], include_evidence=True)[
        "citations"
    ]
    assert any("event: failure" in c["text"] for c in refs)
    with connect(conn.execute("PRAGMA database_list").fetchone()[2]) as reopened:
        warm = query(reopened, scope, staged_request(stage))
        assert warm.payload["retrieval"]["cache_hits"] > 0
        assert warm.payload["retrieval"]["inferred_chunks"] == 0
        assert warm.payload["assertions"] == first.payload["assertions"]
        assert (
            reopened.execute(
                "SELECT bundle_hash FROM knowledge_receipts WHERE receipt_id=?", (first.receipt_id,)
            ).fetchone()[0]
            == first.bundle_hash
        )
        assert_staged_evidence(scope, warm)


def test_missing_model_staged_fallback_is_grounded_and_deterministic(staged_graph, monkeypatch):
    conn, scope = staged_graph
    monkeypatch.delenv("HARNESS_KNOWLEDGE_MODEL", raising=False)
    baseline = query(conn, scope, staged_request("verification", "graph"))
    fallback = query(conn, scope, staged_request("verification"))
    assert fallback.payload["retrieval"]["availability"] == "model-not-configured"
    assert fallback.payload["retrieval"]["effective_mode"] == "graph"
    assert fallback.payload["semantic_selection"] == {}
    assert fallback.payload["assertions"] == baseline.payload["assertions"]
    assert (
        fallback.payload["context"]["presentation"] == baseline.payload["context"]["presentation"]
    )
    assert_staged_evidence(scope, fallback)
    assert (
        query(conn, scope, staged_request("verification")).payload["assertions"]
        == fallback.payload["assertions"]
    )
    assert (
        conn.execute(
            "SELECT bundle_hash FROM knowledge_receipts WHERE receipt_id=?", (baseline.receipt_id,)
        ).fetchone()[0]
        == baseline.bundle_hash
    )


def test_typed_semantic_scope_and_stale_inference_preserve_history(staged_graph, recording):
    conn, scope = staged_graph
    request = staged_request("planning")
    first = query(conn, scope, request)
    warm = query(conn, scope, request)
    assert warm.payload["retrieval"]["cache_hits"] > 0
    assert warm.payload["retrieval"]["inferred_chunks"] == 0
    assert_staged_evidence(scope, warm)
    version = next(c["version_id"] for c in warm.payload["citations"] if c["locator"] == "app.js")
    restricted = replace(scope, permitted_source_versions=frozenset({version}))
    scoped = query(conn, restricted, request)
    assert {c["locator"] for c in scoped.payload["citations"]} == {"app.js"}
    assert all(a["predicate"] != "produces" for a in scoped.payload["assertions"])
    assert_current_citations(restricted, scoped)
    recording.identity = replace(recording.identity, pooling="force-cold-inference")
    changed = []

    def moving_vectors(texts):
        if any("class Handler" in text for text in texts):
            (scope.repository / "server.py").write_text("def replacement():\n    pass\n")
            changed.append(True)
        return tuple((1.0, 0.0, 0.0) for _ in texts)

    recording.embed = moving_vectors
    stale = query(conn, scope, request)
    assert changed
    assert stale.payload["retrieval"]["availability"] == "semantic-source-stale"
    assert stale.payload["retrieval"]["effective_mode"] == "graph"
    assert stale.payload["semantic_selection"] == {}
    assert all(c["locator"] != "server.py" for c in stale.payload["citations"])
    assert all(a["predicate"] != "produces" for a in stale.payload["assertions"])
    assert_current_citations(scope, stale)
    assert (
        conn.execute(
            "SELECT count(*) FROM knowledge_semantic_vectors WHERE model_id=?",
            (recording.identity.key,),
        ).fetchone()[0]
        == 0
    )
    with connect(conn.execute("PRAGMA database_list").fetchone()[2]) as reopened:
        assert (
            reopened.execute(
                "SELECT bundle_hash FROM knowledge_receipts WHERE receipt_id=?", (first.receipt_id,)
            ).fetchone()[0]
            == first.bundle_hash
        )
        stored = reopened.execute(
            "SELECT payload FROM knowledge_bundles WHERE bundle_hash=?", (first.bundle_hash,)
        ).fetchone()[0]
        import json

        assert json.loads(stored)["citations"] == first.payload["citations"]


@pytest.mark.skipif(
    not os.environ.get("HARNESS_TEST_KNOWLEDGE_MODEL"), reason="pinned model not provisioned"
)
def test_real_local_model_public_named_checks_survive_cross_case_competition(
    staged_graph, monkeypatch
):
    conn, scope = staged_graph
    monkeypatch.setenv("HARNESS_KNOWLEDGE_MODEL", os.environ["HARNESS_TEST_KNOWLEDGE_MODEL"])
    # The published named-check query competes with the failure-stream case in
    # the same index, including repeated vocabulary in several test sources.
    boilerplate = "# " + "stale citation graph neighbor denied tests " * 45 + "\n"
    sources = {
        "service.py": boilerplate
        + "def generic_helper():\n    return 'stale citation graph neighbor denied'\n"
        + "def citation_current():\n    return 'validate source'\n",
        "tests/test_graph.py": boilerplate
        + "def test_graph_neighbor_denials():\n    assert 'graph neighbor denied'\n"
        + "def test_graph_miscellaneous():\n    assert 'graph'\n",
        "tests/test_parent.py": boilerplate
        + "def test_parent_denial_withholds_children():\n    assert 'denied withheld'\n",
        "tests/test_sources.py": boilerplate
        + "def test_citations_revalidate():\n    assert 'citation'\n",
    }
    for name, text in sources.items():
        path = scope.repository / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    subprocess.run(["git", "-C", str(scope.repository), "add", "."], check=True)
    from tests.al_facts_support import source_facts

    refresh(
        conn, scope, facts=source_facts(scope.repository, scope.repository.parent / "cross-facts")
    )
    request = ContextRequest(
        "tests stale citation graph neighbor denied",
        stage="verification",
        objective="Find regression tests proving stale citations and graph neighbors are withheld.",
        affected_entities=("file:service.py",),
        estimated_tokens=4096,
        retrieval_mode="hybrid",
    )
    expected = {
        "symbol:tests.test_graph:test_graph_neighbor_denials",
        "symbol:tests.test_parent:test_parent_denial_withholds_children",
        "symbol:tests.test_sources:test_citations_revalidate",
        "symbol:service:citation_current",
    }
    first = query(conn, scope, request)
    warm = query(conn, scope, request)
    for bundle in (first, warm):
        assertions = bundle.payload["assertions"]
        assert bundle.payload["retrieval"]["availability"] == "available"
        definitions = [a["object"] for a in assertions if a["predicate"] == "defines"]
        assert expected <= set(definitions)
        last_required = max(i for i, a in enumerate(assertions) if a["object"] in expected)
        assert not any(
            a["predicate"] == "described-by"
            and a["subject"].startswith("module:")
            or a["object"] == "symbol:service:generic_helper"
            for a in assertions[: last_required + 1]
        )
        assert all(
            a["verification"] == "source-backed" for a in assertions if a["object"] in expected
        )
        assert_current_citations(scope, bundle)
        assert bundle.payload["budget"]["estimated_tokens"] <= 4096
        assert len(canonical(bundle.to_dict()).encode()) <= request.limits.bytes
        selected = bundle.payload["context"]["presentation"]["selection"]
        semantic_ids = set(bundle.payload["semantic_selection"])
        assert semantic_ids
        assert semantic_ids <= {a["assertion_id"] for a in assertions}
        assert all(
            ("semantic-association" in item["reasons"]) == (item["assertion_id"] in semantic_ids)
            for item in selected
        )
    cold_info, warm_info = first.payload["retrieval"], warm.payload["retrieval"]
    assert cold_info["inferred_chunks"] > 0
    assert cold_info["partial"]
    assert cold_info["indexed_source_versions"] < cold_info["eligible_source_versions"]
    # This corpus exceeds one query's source allowance. Warm reuse and further
    # indexing may change optional candidates; required source evidence stays stable.
    assert warm_info["cache_hits"] > 0
    assert cold_info["indexed_source_versions"] < warm_info["indexed_source_versions"]
    assert warm_info["indexed_source_versions"] <= warm_info["eligible_source_versions"]
    for stage in ("planning", "implementation", "verification"):
        stream = query(conn, scope, staged_request(stage))
        assert stream.payload["retrieval"]["availability"] == "available"
        assert_staged_evidence(scope, stream)
