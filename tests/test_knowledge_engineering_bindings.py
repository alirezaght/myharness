"""Scope/mutation regressions and invalidation of prior SSE extraction mistakes."""

import importlib
import sqlite3
import subprocess
from copy import deepcopy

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
    previous_answer=None,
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
            if previous_answer is not None:
                return deepcopy(previous_answer)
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
