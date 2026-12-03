"""Human projections reuse authorized evidence, never turn missing data into certainty."""

import json
from dataclasses import replace

import pytest

from harness.cli_knowledge import explore_knowledge, refresh_knowledge
from harness.controller import HarnessController
from harness.dashboard.knowledge_view import knowledge_action
from harness.db import connect
from harness.knowledge.explorer import explore
from harness.knowledge.models import Assertion, Extraction, PreparedSnapshot, RefreshRequest
from harness.knowledge.refresh import refresh
from harness.knowledge.sources import enumerate_sources
from harness.knowledge.store import publish_snapshot
from tests.test_knowledge_dashboard import _task
from tests.test_knowledge_snapshots import graph as graph


def test_public_index_overview_later_task_reuse_and_stale_history(db_path, sample_repo):
    first_task = _task(db_path, sample_repo)
    conn = connect(db_path)
    controller = HarnessController(conn)
    before = explore_knowledge(controller, sample_repo, task_id=first_task)
    assert before["status"] == "not-indexed" and before["dependency_analysis"] == "unknown"
    refresh_knowledge(controller, sample_repo, task_id=first_task)
    overview = explore_knowledge(controller, sample_repo, task_id=first_task)
    assert overview["nodes"] and overview["bundle"]["citations"]
    assert all(n["kind"] != "symbol" for n in overview["nodes"])
    assert all(g["basis"] == "inferred navigation grouping" for g in overview["groups"])
    snapshot = overview["snapshot_id"]
    shared = explore_knowledge(
        controller, sample_repo, task_id=first_task, focus="module:demo.export"
    )
    conn.close()
    second_task = _task(db_path, sample_repo)
    status, later = knowledge_action(
        db_path,
        json.dumps({"task": second_task, "focus": "module:demo.export"}).encode(),
        "explore",
    )
    assert status == 200 and later["snapshot_id"] == snapshot
    assert {n["id"] for n in later["nodes"]} == {n["id"] for n in shared["nodes"]}
    assert "module:demo.export" in {n["id"] for n in later["nodes"]}
    target = sample_repo / "demo/export.py"
    target.write_text("def replacement():\n    return 'replacement'\n")
    status, stale = knowledge_action(
        db_path,
        json.dumps({"task": second_task, "focus": "module:demo.export"}).encode(),
        "explore",
    )
    assert status == 200 and stale["bundle"]["staleness"]
    assert not any(n["id"] == "module:demo.export" for n in stale["nodes"])
    conn = connect(db_path)
    controller = HarnessController(conn)
    refresh_knowledge(controller, sample_repo, task_id=second_task)
    current = explore_knowledge(
        controller, sample_repo, task_id=second_task, focus="module:demo.export"
    )
    assert current["snapshot_id"] != snapshot
    assert "replacement" in json.dumps(current["bundle"]["assertions"])
    history = explore_knowledge(
        controller,
        sample_repo,
        task_id=second_task,
        snapshot_id=snapshot,
        focus="module:demo.export",
    )
    assert history["historical"] and history["bundle"]["assertions"]
    assert all(a["historical"] for a in history["bundle"]["assertions"])
    assert conn.execute("SELECT count(*) FROM approvals").fetchone()[0] == 0
    conn.close()


def test_typed_event_path_incoming_outgoing_and_inferred_governance(graph):
    conn, scope = graph
    inventory = enumerate_sources(scope, RefreshRequest())
    source = next(s for s in inventory.sources if s.locator == "service.py")
    claims = (
        Assertion(
            "module:service",
            "produces",
            "event:failure",
            None,
            "failure producer",
            0,
            len(source.raw),
        ),
        Assertion(
            "module:consumer",
            "consumes",
            "event:failure",
            None,
            "failure consumer",
            0,
            len(source.raw),
        ),
        Assertion(
            "event:failure",
            "governed-by",
            "decision:DEC-0010",
            None,
            "documented design association",
            0,
            len(source.raw),
            origin="attributed-inference",
            verification="unverified",
        ),
    )
    extraction = tuple(
        Extraction(claims) if s == source else Extraction(()) for s in inventory.sources
    )
    publish_snapshot(conn, PreparedSnapshot(scope, inventory, extraction, 0), expected_active=None)
    view = explore(conn, scope, focus="event:failure", view="impact")
    assert {(e["predicate"], e["from"], e["to"]) for e in view["edges"]} == {
        ("produces", "module:service", "event:failure"),
        ("consumes", "module:consumer", "event:failure"),
        ("governed-by", "event:failure", "decision:DEC-0010"),
    }
    assert next(e for e in view["edges"] if e["predicate"] == "governed-by")["inferred"]
    assert view["paths"] and all(e["citations"] for e in view["edges"])
    incoming = explore(conn, scope, focus="event:failure", direction="incoming")
    outgoing = explore(conn, scope, focus="event:failure", direction="outgoing")
    assert {e["predicate"] for e in incoming["edges"]} == {"produces", "consumes"}
    assert {e["predicate"] for e in outgoing["edges"]} == {"governed-by"}
    filtered = explore(conn, scope, focus="event:failure", relation="consumes")
    assert len(filtered["edges"]) == 1 and filtered["edges"][0]["from"] == "module:consumer"


def test_bounds_and_unknown_dependencies_without_analysis(graph):
    conn, scope = graph
    refresh(conn, scope, facts=None)
    partial = explore(conn, scope)
    assert partial["nodes"] and partial["dependency_analysis"] == "unknown"
    assert partial["edges"] == []
    assert "unknown" in partial["coverage_notice"]
    for i in range(55):
        path = scope.repository / f"part_{i}.py"
        path.write_text(f"def component_{i}():\n    return {i}\n")
    import subprocess

    subprocess.run(["git", "-C", str(scope.repository), "add", "."], check=True)
    refresh(conn, scope, facts=None)
    bounded = explore(conn, scope)
    assert bounded["bounds"]["omitted_seeds"] > 0
    assert 0 < len(bounded["nodes"]) <= 40 and len(bounded["edges"]) <= 40
    assert all(n["kind"] != "symbol" for n in bounded["nodes"])


def test_foreign_snapshot_and_invalid_selectors_are_rejected(graph):
    conn, scope = graph
    refresh(conn, scope)
    with pytest.raises(PermissionError, match="snapshot unavailable"):
        explore(conn, scope, snapshot_id="foreign")
    with pytest.raises(ValueError, match="unsupported"):
        explore(conn, scope, view="unsafe")
    with pytest.raises(PermissionError, match="mismatch"):
        explore(conn, replace(scope, repository=scope.repository.parent))


def test_dashboard_rejects_identity_override_and_bad_selection(db_path, sample_repo):
    task = _task(db_path, sample_repo)
    for selection in (
        {"project_id": "foreign"},
        {"snapshot_id": ""},
        {"direction": []},
        {"view": "bogus"},
    ):
        status, _ = knowledge_action(
            db_path, json.dumps({"task": task, **selection}).encode(), "explore"
        )
        assert status == 409


def test_overview_prioritizes_logical_components_over_task_event_volume(graph):
    conn, scope = graph
    inventory = enumerate_sources(scope, RefreshRequest())
    source = inventory.sources[0]
    claims = tuple(
        Assertion(
            f"task-event:task:{i}",
            "observed-status",
            None,
            "done",
            "task telemetry",
            0,
            len(source.raw),
        )
        for i in range(55)
    ) + (
        Assertion(
            "component:orders",
            "produces",
            "event:order-created",
            None,
            "Order processing publishes order-created",
            0,
            len(source.raw),
        ),
        Assertion(
            "component:billing",
            "consumes",
            "event:order-created",
            None,
            "Billing consumes order-created",
            0,
            len(source.raw),
        ),
        Assertion(
            "component:orders",
            "purpose",
            None,
            "Process orders",
            "Process orders",
            0,
            len(source.raw),
        ),
    )
    extractions = tuple(
        Extraction(claims) if s == source else Extraction(()) for s in inventory.sources
    )
    publish_snapshot(conn, PreparedSnapshot(scope, inventory, extractions, 0), expected_active=None)
    overview = explore(conn, scope)
    assert {"component:orders", "component:billing", "event:order-created"} <= {
        n["id"] for n in overview["nodes"]
    }
    assert (
        next(n for n in overview["nodes"] if n["id"] == "component:orders")["purpose"]
        == "Process orders"
    )
    assert {e["predicate"] for e in overview["edges"]} == {"produces", "consumes"}
    assert overview["bounds"]["omitted_seeds"] > 0
