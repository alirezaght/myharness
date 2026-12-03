"""Dynamic object environments cannot prove lexical SSE name resolution."""

import json
from pathlib import Path

import pytest

from tests.test_knowledge_engineering_bindings import assert_provider_cache_upgrade
from tests.test_knowledge_engineering_paths import engineering

PREFIX = 'const stream = new EventSource("/events"); '
# The first case is the independent R4 review's exact source counterexample.
COUNTEREXAMPLES = [
    PREFIX + 'with (other) { stream.addEventListener("failure", fn); }',
    'with (other) { const stream = new EventSource("/events"); '
    'stream.addEventListener("failure", fn); }',
    'const STREAM = "/events"; with (other) { const stream = new EventSource(STREAM); '
    'stream.addEventListener("failure", fn); }',
    "function query() { return task ? '?task=yes' : ''; } "
    "with (other) { const stream = new EventSource('/events' + query()); "
    "stream.addEventListener('failure', fn); }",
]


@pytest.mark.parametrize(
    "source",
    COUNTEREXAMPLES
    + [
        PREFIX + 'with (other) stream.addEventListener("failure", fn);',
        PREFIX + 'with (other) if (enabled) stream.addEventListener("failure", fn); '
        'else stream.addEventListener("failure", fn);',
        PREFIX + 'with (other) while (enabled) { stream.addEventListener("failure", fn); }',
        PREFIX + "with (other) { function subscribe() { "
        'stream.addEventListener("failure", fn); } }',
        PREFIX + 'with (other) { const subscribe = () => stream.addEventListener("failure", fn); }',
        PREFIX + 'label: with (other) { { stream.addEventListener("failure", fn); } }',
        PREFIX + 'with (outer) { with (inner) { stream.addEventListener("failure", fn); } }',
        # A contextual method name cannot be disambiguated as control syntax by this
        # bounded lexer; do not borrow its parameter as the unrelated outer binding.
        PREFIX + 'const object = { with(stream) { stream.addEventListener("failure", fn); } };',
        "function query() { with (other) return task ? '?task=yes' : ''; } "
        "const stream = new EventSource('/events' + query()); "
        "stream.addEventListener('failure', fn);",
    ],
)
def test_dynamic_with_resolution_stays_unresolved_for_all_sse_indirections(source):
    edges, gaps = engineering("app.js", source.encode())
    assert edges == [], (source, edges)
    assert gaps and all(gap["status"] == "unresolved" for gap in gaps), source


@pytest.mark.parametrize(
    "unrelated",
    [
        "with (other) { ignore(); }",
        "{ with (other) ignore(); }",
        "// with (other) { stream.addEventListener('failure', fn); }\n",
        "const example = 'with (other) { stream.addEventListener() }';",
        "object.with(other, () => ignore());",
    ],
)
def test_unaffected_scopes_and_non_code_keep_direct_subscriptions(unrelated):
    source = PREFIX + unrelated + '\nstream.addEventListener("failure", fn);'
    edges, gaps = engineering("app.js", source.encode())
    assert gaps == []
    assert [(e[0], e[1]) for e in edges] == [("consumes", "event:sse:/events#failure")]
    assert edges[0][2]["engineering"]["verification"] == "source-backed"


@pytest.mark.parametrize("call", ["object.with", "object?.with"])
def test_property_calls_named_with_do_not_create_dynamic_scope(call):
    source = PREFIX + call + '(other, () => stream.addEventListener("failure", fn));'
    edges, gaps = engineering("app.js", source.encode())
    assert gaps == []
    assert [(e[0], e[1]) for e in edges] == [("consumes", "event:sse:/events#failure")]


def test_with_object_expression_and_following_lexical_scope_keep_their_own_receivers():
    source = (
        PREFIX + 'with (stream.addEventListener("before", fn) || other) { '
        'stream.addEventListener("blocked", fn); } '
        'stream.addEventListener("after", fn);'
    )
    edges, gaps = engineering("app.js", source.encode())
    assert [e[1] for e in edges] == ["event:sse:/events#before", "event:sse:/events#after"]
    assert gaps and all(gap["status"] == "unresolved" for gap in gaps)


@pytest.mark.parametrize("older_provider_first", [False, True])
@pytest.mark.parametrize("case", range(len(COUNTEREXAMPLES)))
def test_recorded_v4_provider_false_edges_are_superseded_with_history_retained(
    tmp_path, monkeypatch, case, older_provider_first
):
    # Genuine source-facts answers captured before the correction, not an injected edge.
    capture = json.loads((Path(__file__).parent / "fixtures/engineering_with_v4.json").read_text())[
        "cases"
    ][case]
    assert capture["source"] == COUNTEREXAMPLES[case]
    assert capture["answer"]["gaps"] == []
    assert any(
        e["relation"] == "consumes" and e["verification"] == "source-backed"
        for e in capture["answer"]["edges"]
    )
    assert_provider_cache_upgrade(
        tmp_path,
        monkeypatch,
        capture["source"],
        "/events",
        older_provider_first,
        "6+al-code-facts-4",
        "engineering-sse-v4",
        previous_answer=capture["answer"],
    )


@pytest.mark.parametrize(
    "change",
    [
        'eval("stream = other");',
        '(eval)("stream = other");',
        'function change() { eval("stream = other"); } change();',
        'const run = () => `${eval("stream = other")}`; run();',
    ],
)
def test_dynamic_eval_cannot_prove_the_receiver(change):
    source = 'let stream = new EventSource("/events"); ' + change
    edges, gaps = engineering(
        "app.js", (source + ' stream.addEventListener("failure", fn);').encode()
    )
    assert edges == []
    assert [gap["reason"] for gap in gaps] == ["sse-eval-binding-unresolved"]


@pytest.mark.parametrize("snippet", ['"eval";', "// eval()\n", "object.eval();", "object?.eval();"])
def test_eval_text_and_named_methods_preserve_the_listener(snippet):
    edges, gaps = engineering(
        "app.js", (PREFIX + snippet + ' stream.addEventListener("failure", fn);').encode()
    )
    assert not gaps
    assert [edge[1] for edge in edges] == ["event:sse:/events#failure"]


@pytest.mark.parametrize("older_provider_first", [False, True])
def test_refresh_supersedes_cached_v5_eval_edge(tmp_path, monkeypatch, older_provider_first):
    source = (
        'let stream = new EventSource("/events"); eval("stream = other"); '
        'stream.addEventListener("failure", fn);'
    )
    assert_provider_cache_upgrade(
        tmp_path,
        monkeypatch,
        source,
        "/events",
        older_provider_first,
        "6+al-code-facts-5",
        "engineering-sse-v5",
    )
