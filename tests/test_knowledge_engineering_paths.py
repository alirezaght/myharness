"""Static source paths do not prove event delivery or behavioral test coverage."""

import importlib.util
import json
import sqlite3
import subprocess
from pathlib import Path

import pytest

from harness.db import connect
from harness.knowledge.extract import extract_source
from harness.knowledge.models import ContextRequest, SourceVersion, canonical
from harness.knowledge.policy import operator_scope
from harness.knowledge.query import explain, query
from harness.knowledge.refresh import refresh

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "engineering_blob", ROOT / "al/codex/skills/al/scripts/al_blob_analysis.py"
)
BLOB = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BLOB)

SERVER = b"""STREAM = "/events"
class Handler:
    def get(self, url):
        if url.path == STREAM:
            self.stream()
    def stream(self):
        return self.frame()
    def frame(self):
        return f"event: failure\\ndata: {{}}\\n\\n".encode()
"""
CLIENT = b"""// new EventSource('/fake');
const STREAM = "/events";
function connect() {
  const stream = new EventSource(STREAM);
  stream.addEventListener("failure", event => show(event));
}
"""


def engineering(locator, raw):
    result = BLOB.code_edges(locator, raw)
    return [
        edge
        for edge in result["edges"]
        if edge[0] in {"produces", "consumes", "routes-to", "calls"}
    ], result.get("gaps", [])


def test_source_provable_event_path_and_utf8_citations():
    server, gaps = engineering("server.py", SERVER)
    assert gaps == []
    assert {(e[0], e[1]) for e in server} >= {
        ("routes-to", "symbol:server:Handler.stream"),
        ("calls", "symbol:server:Handler.frame"),
        ("produces", "event:sse:/events#failure"),
    }
    raw = "// café\n".encode() + CLIENT
    client, gaps = engineering("app.js", raw)
    assert gaps == []
    assert [(e[0], e[1]) for e in client] == [("consumes", "event:sse:/events#failure")]
    for edge in server + client:
        source = SERVER if edge in server else raw
        assert b"failure" in source[edge[3] : edge[4]] or edge[0] in {"calls", "routes-to"}
        assert edge[2]["engineering"]["verification"] == "source-backed"
        assert edge[2]["engineering"]["evidence_kind"] == "static"


@pytest.mark.parametrize(
    "raw",
    [
        (
            b"""const code = "const stream = new EventSource('/events'); """
            b"""stream.addEventListener('failure', fn);";"""
        ),
        (
            b"""/* const stream = new EventSource('/events'); """
            b"""stream.addEventListener('failure', fn); */"""
        ),
        b"""const regex = /const stream = new EventSource('events');/;""",
        b"""const stream = new EventSource(dynamic); stream.addEventListener('failure', fn);""",
        (
            b"const stream = new EventSource('/events'); "
            b"const obj = { method(stream) { stream.addEventListener('failure', fn); } };"
        ),
        (
            b"let stream = new EventSource('/events'); [stream] = other; "
            b"stream.addEventListener('failure', fn);"
        ),
        (
            b"import { custom as EventSource } from 'custom'; "
            b"const stream = new EventSource('/events'); stream.addEventListener('failure', fn);"
        ),
        (
            b"const stream = new EventSource('/events'); stream.addEventListener = other; "
            b"stream.addEventListener('failure', fn);"
        ),
        (
            b"""let stream = new EventSource('/events'); """
            b"""stream = other; stream.addEventListener('failure', fn);"""
        ),
        (
            b"""const stream = new EventSource('/events'); """
            b"""function f(stream) { stream.addEventListener('failure', fn); }"""
        ),
        (
            b"""const EventSource = custom; """
            b"""const stream = new EventSource('/events'); """
            b"""stream.addEventListener('failure', fn);"""
        ),
        b"""const stream = new EventSource('/events'); stream.addEventListener(eventName, fn);""",
        (
            b"""function f() { const stream = new EventSource('/events'); """
            b"""} stream.addEventListener('failure', fn);"""
        ),
        (
            b"""const stream = new EventSource('/events' + dynamic()); """
            b"""stream.addEventListener('failure', fn);"""
        ),
    ],
)
def test_unsupported_binding_or_quoted_code_never_claims_subscription(raw):
    edges, _ = engineering("app.js", raw)
    assert not edges


def test_identical_event_names_are_scoped_by_exact_stream_path():
    first, _ = engineering("a.js", CLIENT)
    second, _ = engineering("b.js", CLIENT.replace(b"/events", b"/other"))
    assert first[0][1] == "event:sse:/events#failure"
    assert second[0][1] == "event:sse:/other#failure"
    computed, gaps = engineering(
        "server.py", SERVER.replace(b"url.path == STREAM", b"url.path == dynamic()")
    )
    assert not any(e[0] == "produces" for e in computed)
    assert gaps[0]["reason"] == "sse-producer-route-ambiguous"


def test_real_dashboard_source_has_the_expected_failure_path():
    producer, gaps = engineering(
        "harness/dashboard/server.py", (ROOT / "harness/dashboard/server.py").read_bytes()
    )
    consumer, client_gaps = engineering(
        "harness/dashboard/static/app.js", (ROOT / "harness/dashboard/static/app.js").read_bytes()
    )
    assert not gaps and not client_gaps
    assert any(e[0:2] == ["produces", "event:sse:/api/stream#failure"] for e in producer)
    assert any(e[0:2] == ["consumes", "event:sse:/api/stream#failure"] for e in consumer)
    assert any(
        e[0:2] == ["routes-to", "symbol:harness.dashboard.server:DashboardHandler._stream"]
        for e in producer
    )


def test_refresh_removes_changed_and_deleted_routing_without_erasing_history(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "server.py").write_bytes(SERVER)
    (root / "app.js").write_bytes(CLIENT)
    (root / "test_server.py").write_text("from server import Handler\n")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    path = tmp_path / "state.db"
    conn = connect(path)
    scope = operator_scope(root)
    before = refresh(conn, scope)
    request = ContextRequest(entity_refs=("event:sse:/events#failure", "module:server"))
    bundle = query(conn, scope, request)
    facts = bundle.payload["assertions"]
    assert {a["predicate"] for a in facts} >= {"produces", "consumes", "relevant-test"}
    assert all(a["predicate"] != "verified-by" for a in facts)
    production = next(a for a in facts if a["predicate"] == "produces")
    original_id = production["assertion_id"]
    evidence = explain(conn, scope, bundle.bundle_hash, original_id, include_evidence=True)
    assert evidence["citations"][0]["locator"] == "server.py"
    assert "event: failure" in evidence["citations"][0]["text"]
    assert len(canonical(bundle.to_dict()).encode()) <= 32768
    assert all(len(p["edges"]) <= 2 for p in bundle.payload["paths"])
    (root / "server.py").write_bytes(SERVER.replace(b"/events", b"/changed"))
    stale = query(conn, scope, request)
    assert original_id not in {a["assertion_id"] for a in stale.payload["assertions"]}
    changed = refresh(conn, scope)
    current = query(conn, scope, ContextRequest(entity_refs=("event:sse:/changed#failure",)))
    assert any(a["predicate"] == "produces" for a in current.payload["assertions"])
    old = query(conn, scope, request)
    assert not any(
        a["predicate"] == "produces" and a["object"] == "event:sse:/events#failure"
        for a in old.payload["assertions"]
    )
    (root / "server.py").unlink()
    subprocess.run(
        ["git", "-C", str(root), "rm", "--cached", "server.py"], check=True, capture_output=True
    )
    deleted = refresh(conn, scope)
    after = query(conn, scope, ContextRequest(entity_refs=("event:sse:/changed#failure",)))
    assert not any(a["predicate"] == "produces" for a in after.payload["assertions"])
    with sqlite3.connect(path) as other:
        assert (
            other.execute(
                "SELECT count(*) FROM knowledge_assertions WHERE assertion_id=?", (original_id,)
            ).fetchone()[0]
            == 1
        )
        assert (
            other.execute(
                "SELECT count(*) FROM knowledge_snapshots WHERE snapshot_id IN (?,?,?)",
                (before.snapshot_id, changed.snapshot_id, deleted.snapshot_id),
            ).fetchone()[0]
            == 3
        )
    conn.close()


def test_legacy_rows_and_explicit_declarations_preserve_uncertainty():
    raw = b"import service\n"
    legacy = {
        "relation": "imports",
        "target": "module:service",
        "value": None,
        "text": "import service",
        "start": 0,
        "end": 14,
    }
    source = SourceVersion("s", "v", "client.py", "python", "", raw, {})
    assertion = extract_source(source, [legacy]).assertions[-1]
    assert (assertion.subject, assertion.verification) == ("module:client", "source-backed")
    declaration = {
        "schema": 1,
        "links": [
            {
                "subject": "event:sse:/events#failure",
                "relation": "governed-by",
                "target": "decision:DEC-0017",
                "support": "DEC-0017 states failures are shown in the dashboard.",
            }
        ],
    }
    raw = ("```engineering-links\n" + json.dumps(declaration) + "\n```\n").encode()
    source = SourceVersion("s", "v", "links.md", "text", "", raw, {})
    declared = next(a for a in extract_source(source).assertions if a.predicate == "governed-by")
    assert declared.verification == "unverified"
    assert declared.applicability["target_resolution"] == "unresolved"
    assert raw[declared.start_byte : declared.end_byte].startswith(b"```engineering-links")
    raw = raw.replace(b"governed-by", b"verified-by")
    invalid = extract_source(SourceVersion("s", "v", "links.md", "text", "", raw, {}))
    assert not any(a.predicate == "verified-by" for a in invalid.assertions)
    assert invalid.coverage[0]["reason"] == "invalid-engineering-declaration"


def test_legacy_provider_cannot_cache_away_engineering_after_upgrade(tmp_path):
    from tests.al_facts_support import source_facts

    root = tmp_path / "repo"
    root.mkdir()
    (root / "server.py").write_bytes(SERVER)
    (root / "app.js").write_bytes(CLIENT)
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    facts = source_facts(root, tmp_path / "facts")

    class Legacy:
        def query(self, *args):
            answer = facts.query(*args)
            answer.pop("capabilities", None)
            answer["edges"] = [
                edge
                for edge in answer["edges"]
                if edge["relation"] in {"imports", "serves-endpoint", "calls-endpoint"}
            ]
            return answer

    conn = connect(tmp_path / "state.db")
    scope = operator_scope(root)
    legacy = refresh(conn, scope, facts=Legacy())
    request = ContextRequest(entity_refs=("event:sse:/events#failure",))
    assert query(conn, scope, request).payload["assertions"] == []
    upgraded = refresh(conn, scope, facts=facts)
    assert upgraded.snapshot_id != legacy.snapshot_id
    assert {a["predicate"] for a in query(conn, scope, request).payload["assertions"]} >= {
        "produces",
        "consumes",
    }
    conn.close()


def test_direct_declared_test_relevance_survives_incidental_import_saturation(tmp_path):
    from harness.knowledge.models import QueryLimits

    root = tmp_path / "repo"
    root.mkdir()
    (root / "server.py").write_bytes(SERVER)
    (root / "app.js").write_bytes(CLIENT)
    (root / "test_behavior.py").write_text("def test_failure_frame():\n    pass\n")
    for i in range(50):
        (root / f"test_incidental_{i}.py").write_text("from server import Handler\n")
    declaration = {
        "schema": 1,
        "links": [
            {
                "subject": "event:sse:/events#failure",
                "relation": "relevant-test",
                "target": "symbol:test_behavior:test_failure_frame",
                "support": "Explicitly declared failure-frame regression relevance; unverified.",
            }
        ],
    }
    (root / "links.md").write_text("```engineering-links\n" + json.dumps(declaration) + "\n```\n")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    conn = connect(tmp_path / "state.db")
    scope = operator_scope(root)
    refresh(conn, scope)
    for stage in (None, "planning"):
        bundle = query(
            conn,
            scope,
            ContextRequest(
                entity_refs=("event:sse:/events#failure", "module:server"),
                stage=stage,
                limits=QueryLimits(assertions=6, bytes=8192),
            ),
        )
        relevance = [a for a in bundle.payload["assertions"] if a["predicate"] == "relevant-test"]
        assert relevance[0]["object"] == "symbol:test_behavior:test_failure_frame"
        assert relevance[0]["verification"] == "unverified"
        assert relevance[0]["applicability"]["evidence_kind"] == "declaration"
        assert len(bundle.payload["assertions"]) <= 6
        assert len(canonical(bundle.to_dict()).encode()) <= 8192
    conn.close()
