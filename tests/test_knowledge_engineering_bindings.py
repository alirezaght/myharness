"""Scope/mutation regressions and invalidation of prior SSE extraction mistakes."""

import importlib
import sqlite3
import subprocess

import pytest

from harness.db import connect
from harness.knowledge.models import (
    CODE_FACTS_EXTRACTOR,
    EARLIER_CODE_FACTS_EXTRACTOR,
    ContextRequest,
)
from harness.knowledge.policy import operator_scope
from harness.knowledge.query import query
from harness.knowledge.refresh import refresh
from tests.al_facts_support import source_facts
from tests.test_knowledge_engineering_paths import engineering

LISTENER = "stream.addEventListener('failure', fn);"
QUERY_HELPER = "function query() { return task ? '?task=yes' : ''; }"
F1 = 'function other() { const PATH = "/wrong"; } const stream = new EventSource(PATH); '
F2 = 'let stream = new EventSource("/events"); stream &&= other; '


@pytest.mark.parametrize(
    "source",
    [
        "const PATH='/events'; const stream=new EventSource(PATH); " + LISTENER,
        "function connect() { const PATH='/events'; const stream=new EventSource(PATH); "
        + LISTENER
        + " }",
        "{ const PATH='/events'; function connect() { const stream=new EventSource(PATH); "
        + LISTENER
        + " } }",
        "const PATH='/events'; { const stream=new EventSource(PATH); " + LISTENER + " }",
        "const stream=new EventSource('/events'); " + LISTENER,
        QUERY_HELPER + " const stream=new EventSource('/events'+query()); " + LISTENER,
        "function connect() { "
        + QUERY_HELPER
        + " const stream=new EventSource('/events'+query()); "
        + LISTENER
        + " }",
        "let stream=new EventSource('/events'); if (stream && other) {} " + LISTENER,
    ],
)
def test_visible_prior_declarations_and_unmodified_receivers_remain_source_backed(source):
    edges, gaps = engineering("app.js", source.encode())
    assert gaps == []
    assert [(edge[0], edge[1]) for edge in edges] == [("consumes", "event:sse:/events#failure")]
    assert edges[0][2]["engineering"]["verification"] == "source-backed"


@pytest.mark.parametrize(
    "source",
    [
        F1 + LISTENER,
        "{ const PATH='/wrong'; } const stream=new EventSource(PATH); " + LISTENER,
        "function connect() { { const PATH='/wrong'; } const stream=new EventSource(PATH); "
        + LISTENER
        + " }",
        "const stream=new EventSource(PATH); const PATH='/events'; " + LISTENER,
        "function connect() { const stream=new EventSource(PATH); "
        + LISTENER
        + " } const PATH='/events';",
        "for (const PATH='/wrong'; flag;) {} const stream=new EventSource(PATH); " + LISTENER,
        "const PATH='/events'; function connect(PATH) { const stream=new EventSource(PATH); "
        + LISTENER
        + " }",
        "const PATH='/events'; { const PATH=dynamic; const stream=new EventSource(PATH); "
        + LISTENER
        + " }",
        "function other() { "
        + QUERY_HELPER
        + " } const stream=new EventSource('/events'+query()); "
        + LISTENER,
        "const expression="
        + QUERY_HELPER
        + "; const stream=new EventSource('/events'+query()); "
        + LISTENER,
        "const stream=new EventSource('/events'+query()); " + QUERY_HELPER + " " + LISTENER,
        QUERY_HELPER
        + " query ||= other; const stream=new EventSource('/events'+query()); "
        + LISTENER,
        "import { query } from 'other'; "
        + QUERY_HELPER
        + " const stream=new EventSource('/events'+query()); "
        + LISTENER,
        "for (const stream=new EventSource('/events'); flag;) {} " + LISTENER,
        LISTENER + " const stream=new EventSource('/events');",
    ],
)
def test_inaccessible_later_shadowed_and_unsupported_declarations_remain_unresolved(source):
    edges, gaps = engineering("app.js", source.encode())
    assert edges == []
    assert gaps and all(gap["status"] == "unresolved" for gap in gaps)


@pytest.mark.parametrize(
    "operator",
    [
        "=",
        "&&=",
        "||=",
        "??=",
        "+=",
        "-=",
        "*=",
        "/=",
        "%=",
        "**=",
        "<<=",
        ">>=",
        ">>>=",
        "&=",
        "|=",
        "^=",
    ],
)
def test_all_receiver_assignment_families_suppress_the_original_subscription(operator):
    source = f"let stream=new EventSource('/events'); stream {operator} other; " + LISTENER
    edges, gaps = engineering("app.js", source.encode())
    assert edges == []
    assert gaps and gaps[0]["reason"] == "sse-endpoint-or-receiver-unresolved"


@pytest.mark.parametrize(
    "mutation",
    [
        "++stream;",
        "stream--;",
        "for (stream of sources) {}",
        "for (stream in sources) {}",
        "stream.addEventListener &&= replacement;",
        "stream.addEventListener ||= replacement;",
        "stream.addEventListener ??= replacement;",
    ],
)
def test_receiver_iteration_increment_and_listener_mutations_remain_unresolved(mutation):
    source = "let stream=new EventSource('/events'); " + mutation + LISTENER
    edges, gaps = engineering("app.js", source.encode())
    assert edges == []
    assert gaps and gaps[0]["status"] == "unresolved"


@pytest.mark.parametrize("source,target", [(F1 + LISTENER, "/wrong"), (F2 + LISTENER, "/events")])
@pytest.mark.parametrize("older_provider_first", [False, True])
def test_unchanged_sources_supersede_persisted_v1_false_edges_and_reject_old_providers(
    tmp_path, monkeypatch, source, target, older_provider_first
):
    assert_provider_cache_upgrade(
        tmp_path,
        monkeypatch,
        source,
        target,
        older_provider_first,
        EARLIER_CODE_FACTS_EXTRACTOR,
        "engineering-sse-v1",
    )


def assert_provider_cache_upgrade(
    tmp_path,
    monkeypatch,
    source,
    target,
    older_provider_first,
    previous_extractor,
    previous_capability,
):
    root = tmp_path / "repo"
    root.mkdir()
    raw = source.encode()
    (root / "app.js").write_bytes(raw)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    facts = source_facts(root, tmp_path / "facts")
    event = "event:sse:" + target + "#failure"

    class PreviousProvider:
        def query(self, *args):
            answer = facts.query(*args)
            answer["capabilities"] = [previous_capability]
            answer["gaps"] = []
            answer["edges"] = [
                edge
                for edge in answer["edges"]
                if edge["relation"] in {"imports", "serves-endpoint", "calls-endpoint"}
            ]
            answer["edges"].append(
                {
                    "locator": "app.js",
                    "relation": "consumes",
                    "subject": "file:app.js",
                    "target": event,
                    "value": None,
                    "text": source,
                    "start": 0,
                    "end": len(raw),
                    "verification": "source-backed",
                    "evidence_kind": "static",
                }
            )
            return answer

    conn = connect(tmp_path / "state.db")
    scope = operator_scope(root)
    refresh_module = importlib.import_module("harness.knowledge.refresh")
    sources_module = importlib.import_module("harness.knowledge.sources")
    # Seed the observable prior-reader behavior using the previously published extractor
    # and provider capability. Production code then upgrades the same database/bytes.
    with monkeypatch.context() as previous:
        previous.setattr(refresh_module, "CODE_FACTS_EXTRACTOR", previous_extractor)
        previous.setattr(sources_module, "CODE_FACTS_EXTRACTOR", previous_extractor)
        previous.setattr(refresh_module, "ENGINEERING_FACTS_CAPABILITY", previous_capability)
        before = refresh(conn, scope, facts=PreviousProvider())
        old = query(conn, scope, ContextRequest(entity_refs=(event,)))
        old_edge = next(a for a in old.payload["assertions"] if a["predicate"] == "consumes")
    if older_provider_first:
        refused = refresh(conn, scope, facts=PreviousProvider())
        assert refused.snapshot_id != before.snapshot_id
        assert any(
            gap["reason"] == "engineering-facts-upgrade-required" for gap in refused.coverage
        )
        assert not any(
            a["predicate"] == "consumes"
            for a in query(conn, scope, ContextRequest(entity_refs=(event,))).payload["assertions"]
        )
    current = refresh(conn, scope, facts=facts)
    assert current.snapshot_id != before.snapshot_id
    assert (root / "app.js").read_bytes() == raw
    assert not any(
        a["predicate"] == "consumes"
        for a in query(conn, scope, ContextRequest(entity_refs=(event,))).payload["assertions"]
    )
    with sqlite3.connect(tmp_path / "state.db") as check:
        extractor = check.execute(
            "SELECT v.extractor_version FROM knowledge_snapshot_sources m "
            "JOIN knowledge_source_versions v USING(version_id) WHERE m.snapshot_id=?",
            (current.snapshot_id,),
        ).fetchone()[0]
        assert extractor == CODE_FACTS_EXTRACTOR != previous_extractor
        assert (
            check.execute(
                "SELECT count(*) FROM knowledge_assertions WHERE assertion_id=?",
                (old_edge["assertion_id"],),
            ).fetchone()[0]
            == 1
        )
        assert (
            check.execute(
                "SELECT count(*) FROM knowledge_snapshot_assertions "
                "WHERE snapshot_id=? AND assertion_id=?",
                (before.snapshot_id, old_edge["assertion_id"]),
            ).fetchone()[0]
            == 1
        )
    assert any(
        gap.get("locator") == "app.js" and gap.get("status") == "unresolved"
        for gap in current.coverage
    )
    (root / "extra.py").write_text("def unrelated():\n    return 1\n")
    subprocess.run(["git", "-C", str(root), "add", "extra.py"], check=True)
    cached = refresh(conn, scope, facts=facts)
    assert cached.snapshot_id != current.snapshot_id
    assert any(
        gap.get("locator") == "app.js" and gap.get("status") == "unresolved"
        for gap in cached.coverage
    )
    assert not any(
        a["predicate"] == "consumes"
        for a in query(conn, scope, ContextRequest(entity_refs=(event,))).payload["assertions"]
    )
    conn.close()


def test_stage_queries_follow_refreshed_routes_and_measured_no_change(tmp_path, monkeypatch):
    """The combined ranking and cache contracts describe the same current source graph."""
    import json

    from harness.knowledge.context_ranking import RANKING_VERSION
    from harness.knowledge.models import digest
    from tests.test_knowledge_engineering_paths import CLIENT, SERVER
    from tests.test_knowledge_lifecycle import git, members

    root = tmp_path / "repo"
    root.mkdir()
    (root / "server.py").write_bytes(SERVER)
    (root / "app.js").write_bytes(CLIENT)
    (root / "test_server.py").write_text("from server import Handler\n")
    links = {
        "schema": 1,
        "links": [
            {
                "subject": "event:sse:/events#failure",
                "relation": "relevant-test",
                "target": "module:test_server",
                "support": "Declared failure stream regression relevance; unverified.",
            }
        ],
    }
    (root / "links.md").write_text("```engineering-links\n" + json.dumps(links) + "\n```\n")
    git(root, "init", "-q")
    git(root, "add", ".")
    facts = source_facts(root, tmp_path / "facts")
    refresh_module = importlib.import_module("harness.knowledge.refresh")
    actual_extract = refresh_module.extract_source
    extracted = []

    def counted(source):
        extracted.append(source.locator)
        return actual_extract(source)

    monkeypatch.setattr(refresh_module, "extract_source", counted)
    with connect(tmp_path / "state.db") as conn:
        scope = operator_scope(root)
        first = refresh(conn, scope, facts=facts)
        assert sorted(extracted) == ["app.js", "links.md", "server.py", "test_server.py"]
        original = members(conn, first.snapshot_id)["server.py"]["version_id"]
        for stage in ("planning", "implementation", "verification"):
            bundle = query(
                conn,
                scope,
                ContextRequest(
                    "failure stream",
                    stage=stage,
                    affected_entities=("file:server.py",),
                    entity_refs=("event:sse:/events#failure", "module:server"),
                ),
            )
            assertions = bundle.payload["assertions"]
            assert {a["predicate"] for a in assertions} >= {"produces", "consumes", "relevant-test"}
            assert bundle.payload["context"]["ranking_version"] == RANKING_VERSION
            assert RANKING_VERSION not in {"task-context-4", "task-context-5"}
            declared = [
                a
                for a in assertions
                if a["predicate"] == "relevant-test"
                and a["applicability"].get("evidence_kind") == "declaration"
            ]
            assert declared and all(a["verification"] == "unverified" for a in declared)
            assert bundle.payload["citations"]
            for citation in bundle.payload["citations"]:
                raw = (root / citation["locator"]).read_bytes()
                span = raw[citation["start_byte"] : citation["end_byte"]]
                assert digest(span) == citation["span_sha256"]
        extracted.clear()
        warm = refresh(conn, scope, facts=facts)
        assert warm.status == "unchanged" and warm.snapshot_id == first.snapshot_id
        assert extracted == []
        assert warm.diagnostics["extracted_sources"] == 0
        assert warm.diagnostics["reused_sources"] == 4
        assert warm.diagnostics["cache_seconds"] > 0
        assert warm.diagnostics["elapsed_seconds"] >= warm.diagnostics["extraction_seconds"] >= 0
        request = ContextRequest(entity_refs=("event:sse:/events#failure",), stage="planning")
        (root / "server.py").write_bytes(SERVER.replace(b"/events", b"/changed"))
        assert not any(
            a["predicate"] == "produces" for a in query(conn, scope, request).payload["assertions"]
        )
        changed = refresh(conn, scope, facts=facts)
        assert extracted == ["server.py"] and changed.diagnostics["extracted_sources"] == 1
        current_request = ContextRequest(
            entity_refs=("event:sse:/changed#failure",), stage="planning"
        )
        current = query(conn, scope, current_request)
        assert any(a["predicate"] == "produces" for a in current.payload["assertions"])
        assert original not in {c["version_id"] for c in current.payload["citations"]}
        (root / "server.py").unlink()
        git(root, "rm", "--cached", "server.py")
        deleted = refresh(conn, scope, facts=facts)
        assert members(conn, deleted.snapshot_id)["server.py"]["membership_state"] == "deleted"
        assert not any(
            a["predicate"] in {"produces", "routes-to"}
            for a in query(conn, scope, current_request).payload["assertions"]
        )
        assert members(conn, first.snapshot_id)["server.py"]["version_id"] == original
        assert members(conn, changed.snapshot_id)["server.py"]["version_id"] != original
