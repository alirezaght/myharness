"""Pure ordering and presentation contracts, independent of evaluation answers."""

from harness.knowledge.context_ranking import guidance_scope, presentation, rank_key
from harness.knowledge.models import ContextRequest


def row(aid, **changes):
    return {
        "assertion_id": aid,
        "subject": "module:service",
        "object": None,
        "predicate": "defines",
        "text": "service",
        "verification": "source-backed",
        "value": "service",
        "applicability": {},
        **changes,
    }


def test_exact_source_priority_and_test_objective_are_explainable():
    request = ContextRequest(
        "service",
        stage="verification",
        objective="find regression tests",
        affected_entities=("file:service.py",),
    )
    assert rank_key(row("z"), request, ["service.py"]) < rank_key(row("a"), request, ["other.py"])
    assert rank_key(row("z"), request, ["tests/test_service.py"]) < rank_key(
        row("a"), request, ["other.py"]
    )
    assert guidance_scope("AGENTS.md", request)
    assert not guidance_scope("unrelated/AGENTS.md", request)


def test_presentation_keeps_conflicts_scopes_and_original_provenance():
    request = ContextRequest(stage="implementation", affected_entities=("file:parser/api.py",))
    facts = [
        row("a", predicate="described-by", text="Run relevant checks"),
        row("b", predicate="described-by", text="Run relevant checks"),
        row("c", predicate="described-by", text="Different scoped instruction"),
    ]
    payload = {
        "assertions": facts,
        "citations": [
            {"assertion_id": "a", "locator": "AGENTS.md"},
            {"assertion_id": "b", "locator": "parser/AGENTS.md"},
            {"assertion_id": "c", "locator": "parser/CLAUDE.md"},
        ],
    }
    view = presentation(payload, request)
    assert len(view["guidance_presentation"]) == 2
    identical = next(group for group in view["guidance_presentation"] if len(group["members"]) == 2)
    assert {member["assertion_id"] for member in identical["members"]} == {"a", "b"}
    assert view["uncertainty"] and view["presentation_only"]
    assert payload["assertions"] == facts and len(payload["citations"]) == 3
    assert all(item["approval_reference"] is None for item in view["selection"])


def test_recorded_approval_remains_distinct_from_effective_or_historical_design():
    request = ContextRequest(stage="implementation")
    facts = [
        row("approved", subject="decision:DEC-0001:v1", predicate="status", value="approved"),
        row("effective", subject="design:entry-1", predicate="status", value="accepted"),
        row(
            "old",
            subject="decision:DEC-0002:v1",
            predicate="status",
            value="approved",
            historical=True,
        ),
    ]
    selected = presentation({"assertions": facts, "citations": []}, request)["selection"]
    assert selected[0]["approval_reference"] == {
        "assertion_id": "approved",
        "state": "recorded-approved",
    }
    assert selected[1]["approval_reference"] is None
    assert selected[2]["approval_reference"] is None


def test_requested_definition_and_test_support_survive_stage_ranking():
    from harness.knowledge.context_ranking import ranked_candidates

    request = ContextRequest(
        "stale citation",
        stage="verification",
        objective="find tests",
        affected_entities=("file:service.py",),
    )
    facts = {
        "test1": row("test1", text="stale citation tests"),
        "test2": row("test2", text="stale tests"),
        "test3": row("test3", text="citation tests"),
        "support": row("support", text="stale citation validation"),
        "irrelevant": row("irrelevant", text="unrelated helper"),
    }
    located = {aid: ["tests/test_service.py"] for aid in ("test1", "test2", "test3")}
    located.update(support=["service.py"], irrelevant=["service.py"])
    order = ranked_candidates(facts, request, located)
    assert order[:3] == ["test1", "test2", "support"]
    assert order.index("support") < order.index("irrelevant")
    facts["explicit"] = row(
        "explicit", text="resolve", _resolved_reference=True, _reference_definition=True
    )
    assert ranked_candidates(facts, request, located)[0] == "explicit"


def test_implementation_relevance_precedes_unrelated_approved_decisions():
    from harness.knowledge.context_ranking import ranked_candidates

    request = ContextRequest(
        "How does cache invalidation handle expired entries?", stage="implementation"
    )
    facts = {
        "decision": row(
            "decision",
            subject="decision:DEC-0001:v1",
            predicate="decision",
            text="Use a local database",
            _approved_decision=True,
        ),
        "implementation": row(
            "implementation",
            object="symbol:cache:invalidate",
            text="def invalidate(): # cache invalidation handles expired entries",
        ),
        "regression": row(
            "regression",
            object="symbol:tests:test_cache_invalidation",
            text="test cache invalidation handles expired entries",
        ),
    }
    located = {
        "decision": ["docs/decision.md"],
        "implementation": ["cache.py"],
        "regression": ["tests/test_cache.py"],
    }
    ordered = ranked_candidates(facts, request, located)
    assert ordered[0] == "implementation"
    assert "regression" in ordered
    assert ordered.index("decision") > ordered.index("implementation")
    verification = ContextRequest("Find cache invalidation regression tests", stage="verification")
    assert ranked_candidates(facts, verification, located)[0] == "regression"


def test_decision_objective_requires_recorded_approval_and_relevant_text():
    from harness.knowledge.context_ranking import ranked_candidates, reasons

    request = ContextRequest(
        "Which architecture decision governs cache invalidation?", stage="planning"
    )
    facts = {
        "decision": row(
            "decision",
            subject="decision:DEC-0002:v1",
            predicate="decision",
            text="Cache invalidation uses explicit revision keys",
            _approved_decision=True,
        ),
        "unrelated": row(
            "unrelated",
            subject="decision:DEC-0001:v1",
            predicate="decision",
            text="Use a local database",
            _approved_decision=True,
        ),
        "test": row(
            "test",
            object="symbol:tests:test_architecture_decision_cache_invalidation",
            text="Test architecture decision cache invalidation",
        ),
    }
    located = {
        "decision": ["docs/decision.md"],
        "unrelated": ["docs/other.md"],
        "test": ["tests/test_cache.py"],
    }
    assert ranked_candidates(facts, request, located)[0] == "decision"
    assert "recorded-approved-decision-objective" in reasons(
        facts["decision"], request, located["decision"]
    )
    assert "recorded-approved-decision-objective" not in reasons(
        facts["unrelated"], request, located["unrelated"]
    )


def test_focused_word_overlap_beats_long_scattered_text_without_matching_await():
    from harness.knowledge.context_ranking import lexical_relevance, ranked_candidates

    request = ContextRequest(
        "How does cache expiry return a wait response?", stage="implementation"
    )
    concise = row(
        "concise", text="cache expiry returns wait response", object="symbol:cache:expire"
    )
    scattered = row(
        "scattered",
        predicate="described-by",
        text=(
            "cache expiry wait response " + " ".join(f"unrelated{index}" for index in range(100))
        ),
    )
    false_match = row(
        "false", subject="module:worker", text="await task", object="symbol:worker:run"
    )
    wait_only = ContextRequest("wait", stage="implementation")
    assert lexical_relevance(false_match, wait_only) == 0
    facts = {fact["assertion_id"]: fact for fact in (concise, scattered, false_match)}
    located = {aid: ["worker.py"] for aid in facts}
    assert ranked_candidates(facts, request, located)[0] == "concise"
    for identifier in ("cacheExpiry", "cache_expiry"):
        exact = row(
            "exact", text=f"def {identifier}(): return None", object=f"symbol:cache:{identifier}"
        )
        assert lexical_relevance(exact, ContextRequest(identifier, stage="implementation")) > 0
        assert lexical_relevance(exact, ContextRequest("cache expiry", stage="implementation")) > 0


def test_source_diversity_keeps_named_checks_ahead_of_other_sources_boilerplate():
    from harness.knowledge.context_ranking import ranked_candidates

    request = ContextRequest(
        "cache expiry",
        stage="verification",
        objective="find regression tests",
        affected_entities=("file:cache.py",),
    )
    facts = {
        "expiry": row("expiry", object="symbol:checks:test_cache_expiry", text="check"),
        "cache": row("cache", object="symbol:checks:test_cache", text="check"),
        "prose": row("prose", predicate="described-by", text="cache expiry"),
        "helper": row("helper", object="symbol:cache:helper", text="cache expiry"),
        "implementation": row(
            "implementation", object="symbol:cache:expire", text="def expire(): pass"
        ),
    }
    located = {
        "expiry": ["tests/test_cache.py"],
        "cache": ["tests/test_cache.py"],
        "prose": ["tests/test_other.py"],
        "helper": ["cache.py"],
        "implementation": ["cache.py"],
    }
    ordered = ranked_candidates(facts, request, located)
    assert ordered[:3] == ["expiry", "cache", "implementation"]
    assert ordered.index("prose") > ordered.index("cache")
    assert ordered.index("helper") > ordered.index("implementation")
    # Insertion order cannot change ties or source selection under a bounded pack.
    assert ranked_candidates(dict(reversed(list(facts.items()))), request, located) == ordered


def test_fusion_competes_with_lexical_relevance_and_preserves_lexical_fallback():
    from harness.knowledge.context_ranking import ranked_candidates

    request = ContextRequest("cache expiry", stage="planning")
    facts = {
        "lexical": row("lexical", text="cache expiry"),
        "semantic": row("semantic", text="cache expiry with durable recovery and archives"),
    }
    assert ranked_candidates(facts, request, {}) == ["lexical", "semantic"]
    facts["semantic"]["_fusion"] = 0.03
    facts["lexical"]["_fusion"] = 0.02
    assert ranked_candidates(facts, request, {}) == ["semantic", "lexical"]
    facts["lexical"]["_fusion"] = 0.03
    assert ranked_candidates(facts, request, {}) == ["lexical", "semantic"]
    tied = {aid: row(aid, _fusion=0.03) for aid in ("z", "a")}
    assert ranked_candidates(tied, request, {}) == ["a", "z"]


def test_grounded_priorities_survive_stronger_semantic_competitors():
    from harness.knowledge.context_ranking import ranked_candidates

    competitor = row("semantic", text="cache expiry", _fusion=1)
    scenarios = [
        ({"_reference_definition": True, "_resolved_reference": True}, "other.md", "planning", ""),
        ({}, "AGENTS.md", "planning", ""),
        ({}, "service.py", "planning", ""),
        ({}, "tests/test_cache.py", "verification", "find regression tests"),
        ({"_approved_decision": True}, "decision.md", "implementation", "approved decision"),
        ({}, "cache.py", "implementation", ""),
        (
            {
                "predicate": "relevant-test",
                "origin": "attributed-inference",
                "applicability_json": '{"evidence_kind":"declaration"}',
            },
            "links.md",
            "verification",
            "",
        ),
    ]
    for changes, locator, stage, objective in scenarios:
        preferred = row("grounded", text="cache expiry", **changes)
        request = ContextRequest(
            "cache expiry",
            stage=stage,
            objective=objective,
            affected_entities=("file:service.py",),
        )
        assert (
            ranked_candidates(
                {"semantic": competitor, "grounded": preferred},
                request,
                {"semantic": ["other.md"], "grounded": [locator]},
            )[0]
            == "grounded"
        ), (changes, locator, stage, objective)
