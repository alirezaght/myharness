"""Destructuring writes must never retain a proven original EventSource binding."""

import pytest

from harness.knowledge.models import PREVIOUS_CODE_FACTS_EXTRACTOR
from tests.test_knowledge_engineering_bindings import assert_provider_cache_upgrade
from tests.test_knowledge_engineering_paths import engineering

LISTENER = "stream.addEventListener('failure', fn);"
PREFIX = "let stream = new EventSource('/events'); let other, extra; "


@pytest.mark.parametrize(
    "write",
    [
        "[stream, other] = sources;",
        "[other, stream, extra] = sources;",
        "[stream, , other] = sources;",
        "[, stream, other] = sources;",
        "[...stream] = sources;",
        "({stream, other} = source);",
        "({other, stream, extra} = source);",
        "({channel: stream, other} = source);",
        "({outer: {stream, other}} = source);",
        "({outer: [stream, other]} = source);",
        "[stream, {nested: other}] = sources;",
        "[{nested: stream}, other] = sources;",
        "[[stream, other], extra] = sources;",
        "({stream = fallback, other} = source);",
        "[stream = fallback, other] = sources;",
        "({...stream} = source);",
        "for ([stream, other] of sources) {}",
        "for ({stream, other} of sources) {}",
        "if (enabled) { [stream, other] = sources; }",
        "[stream.addEventListener, other] = replacements;",
        "({handler: stream.addEventListener, other} = source);",
        "stream[method] = replacement;",
        "const message = `${([stream, other] = sources)}`;",
    ],
)
def test_destructuring_and_unsupported_receiver_writes_withhold_subscription(write):
    edges, gaps = engineering("app.js", (PREFIX + write + LISTENER).encode())
    assert edges == [], (write, edges)
    assert gaps and all(gap["status"] == "unresolved" for gap in gaps)


@pytest.mark.parametrize(
    "source",
    [
        PREFIX + "const f = (stream, other = create()) => { " + LISTENER + " };",
        PREFIX + "const f = ({stream, other}) => { " + LISTENER + " };",
        PREFIX + "function f({stream, other}) { " + LISTENER + " }",
        PREFIX + "function f() { let [stream, other] = sources; " + LISTENER + " }",
        "function query() { return task ? '?task=yes' : ''; } "
        "let other; [query, other] = helpers; "
        "const stream = new EventSource('/events' + query()); " + LISTENER,
        "const PATH='/events'; let other; ({PATH, other} = config); "
        "const stream = new EventSource(PATH); " + LISTENER,
    ],
)
def test_pattern_shadowing_and_helper_or_path_replacement_remain_unresolved(source):
    edges, gaps = engineering("app.js", source.encode())
    assert edges == [], edges
    assert gaps and all(gap["status"] == "unresolved" for gap in gaps)


@pytest.mark.parametrize(
    "read",
    [
        "const values = [stream, other];",
        "const example = '[stream, other] = sources;';",
        "/* [stream, other] = sources; */",
        "const example = /stream = other/;",
        "consume([stream, other]);",
        "({stream: other, item: extra} = source);",
        "({'stream': other, item: extra} = source);",
        "({nested: {stream: other}, item: extra} = source);",
        "({[stream]: other, item: extra} = source);",
        "[other = stream, extra] = sources;",
        "[{nested: other = stream}, extra] = sources;",
        "const message = `${stream.readyState}`;",
    ],
)
def test_literal_receiver_survives_unrelated_patterns_and_read_only_references(read):
    edges, gaps = engineering("app.js", (PREFIX + read + LISTENER).encode())
    assert gaps == []
    assert [(edge[0], edge[1]) for edge in edges] == [("consumes", "event:sse:/events#failure")]
    assert edges[0][2]["engineering"]["verification"] == "source-backed"


@pytest.mark.parametrize("older_provider_first", [False, True])
@pytest.mark.parametrize(
    "write",
    [
        "[stream, other] = sources;",
        "({stream, other} = source);",
        "[stream, {nested: other}] = sources;",
        "for ([stream, other] of sources) {}",
    ],
)
def test_warm_v2_false_edges_are_superseded_without_source_edits_or_history_loss(
    tmp_path, monkeypatch, write, older_provider_first
):
    # These four patterns produced real source-backed false edges in the E40
    # before-candidate run. Preserve that provider behavior as an explicit old transport.
    assert_provider_cache_upgrade(
        tmp_path,
        monkeypatch,
        PREFIX + write + LISTENER,
        "/events",
        older_provider_first,
        PREVIOUS_CODE_FACTS_EXTRACTOR,
        "engineering-sse-v2",
    )
