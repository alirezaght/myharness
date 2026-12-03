"""A property token is not the whole receiver of an EventSource listener."""

import pytest

from harness.knowledge.models import V3_CODE_FACTS_EXTRACTOR
from tests.test_knowledge_engineering_bindings import assert_provider_cache_upgrade
from tests.test_knowledge_engineering_paths import engineering

PREFIX = "const stream = new EventSource('/events'); "


@pytest.mark.parametrize(
    "expression",
    [
        "other.stream.addEventListener('failure', fn);",
        "this.stream.addEventListener('failure', fn);",
        "other.deep.stream.addEventListener('failure', fn);",
        "other?.stream.addEventListener('failure', fn);",
        "other['stream'].addEventListener('failure', fn);",
        "other[stream].addEventListener('failure', fn);",
        "other[key].addEventListener('failure', fn);",
        "getReceiver().addEventListener('failure', fn);",
        "(stream).addEventListener('failure', fn);",
        "(choose ? stream : other).addEventListener('failure', fn);",
        "stream?.addEventListener('failure', fn);",
        "stream.addEventListener?.('failure', fn);",
        "stream['addEventListener']('failure', fn);",
        "stream[method]('failure', fn);",
        "stream[method]?.('failure', fn);",
        "stream! .addEventListener('failure', fn);",
        "stream as any .addEventListener('failure', fn);",
        "stream satisfies any .addEventListener('failure', fn);",
        "stream?.['addEventListener']('failure', fn);",
        "(stream.addEventListener)('failure', fn);",
        "(0, stream.addEventListener)('failure', fn);",
        "stream.addEventListener.call(stream, 'failure', fn);",
        "stream.addEventListener.apply(stream, ['failure', fn]);",
        "stream.addEventListener.bind(stream)('failure', fn);",
        "new stream.addEventListener('failure', fn);",
        "stream.addEventListener`failure`;",
        r"\u0073tream.addEventListener('failure', fn);",
        "other.λstream.addEventListener('failure', fn);",
        "class Target { #stream; run() { this.#stream.addEventListener('failure', fn); } }",
    ],
)
def test_unsupported_whole_receiver_expressions_never_borrow_a_local_binding(expression):
    edges, gaps = engineering("app.js", (PREFIX + expression).encode())
    assert edges == [], (expression, edges)
    assert gaps and all(gap["status"] == "unresolved" for gap in gaps), expression


@pytest.mark.parametrize(
    "expression",
    [
        "stream.addEventListener('failure', fn);",
        "if (enabled) stream.addEventListener('failure', fn);",
        "if (enabled) { stream.addEventListener('failure', fn); }",
        "void stream.addEventListener('failure', fn);",
        "const configured = stream.addEventListener('failure', fn);",
        "configure(stream.addEventListener('failure', fn));",
        "const view = {listener: stream.addEventListener('failure', fn)};",
        "if (a < stream.readyState) {} stream.addEventListener('failure', fn);",
        "// other.stream.addEventListener('failure', fn);\nstream.addEventListener('failure', fn);",
        "const text = \"other.stream.addEventListener('failure', fn);\"; "
        "stream.addEventListener('failure', fn);",
    ],
)
def test_direct_local_receivers_keep_their_literal_subscription_in_expression_contexts(expression):
    edges, gaps = engineering("app.js", (PREFIX + expression).encode())
    assert gaps == []
    assert [(edge[0], edge[1]) for edge in edges] == [("consumes", "event:sse:/events#failure")]
    assert edges[0][2]["engineering"]["verification"] == "source-backed"


@pytest.mark.parametrize(
    "locator", ["view.jsx", "view.tsx", "view.vue", "view.svelte", "view.astro"]
)
def test_embedded_languages_do_not_turn_literal_markup_into_listener_code(locator):
    text = PREFIX + "const view = <div>stream.addEventListener('failure', fn)</div>;"
    edges, gaps = engineering(locator, text.encode())
    assert edges == []
    assert gaps and all(gap["status"] == "unresolved" for gap in gaps)


@pytest.mark.parametrize(
    "source",
    [
        PREFIX + "const view = <div>stream.addEventListener('failure', fn)</div>;",
        PREFIX + "<!-- stream.addEventListener('failure', fn);\n",
        "const stream: EventSource = new EventSource('/events'); "
        "stream.addEventListener('failure', fn);",
        "const stream = new window.EventSource('/events'); stream.addEventListener('failure', fn);",
        "const stream = new (EventSource)('/events'); stream.addEventListener('failure', fn);",
    ],
)
def test_unsupported_language_and_construction_contexts_report_uncertainty(source):
    edges, gaps = engineering("app.js", source.encode())
    assert edges == []
    assert gaps and all(gap["status"] == "unresolved" for gap in gaps)


@pytest.mark.parametrize("older_provider_first", [False, True])
@pytest.mark.parametrize(
    "expression",
    [
        "other.stream.addEventListener('failure', fn);",
        "this.stream.addEventListener('failure', fn);",
        "other?.stream.addEventListener('failure', fn);",
        "new stream.addEventListener('failure', fn);",
    ],
)
def test_warm_v3_member_false_edges_are_superseded_with_history_retained(
    tmp_path, monkeypatch, expression, older_provider_first
):
    # The member cases emitted source-backed edges in E62's real v3 before candidate.
    assert_provider_cache_upgrade(
        tmp_path,
        monkeypatch,
        PREFIX + expression,
        "/events",
        older_provider_first,
        V3_CODE_FACTS_EXTRACTOR,
        "engineering-sse-v3",
    )
