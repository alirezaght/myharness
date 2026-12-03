"""Public derived explanations preserve source authority and survive reconnect."""

import copy
import json
import sqlite3
import subprocess
from dataclasses import replace

import pytest

from harness.db import connect
from harness.knowledge.models import ContextRequest, canonical
from harness.knowledge.policy import operator_scope
from harness.knowledge.query import explain, query
from harness.knowledge.refresh import refresh
from harness.knowledge.summaries import generate
from harness.knowledge.summary_contract import SummaryRequest
from harness.knowledge.summary_store import read


@pytest.fixture
def summary_graph(tmp_path, monkeypatch):
    repository = tmp_path / "repo"
    repository.mkdir()
    subprocess.run(["git", "init", "-q", str(repository)], check=True)
    (repository / "service.py").write_text(
        '"""Routes requests to the local durable queue. Never sends credentials remotely."""\n'
        "def enqueue(request):\n    return request\n"
    )
    decisions = repository / "docs/decisions"
    decisions.mkdir(parents=True)
    (decisions / "DEC-0001-queue.md").write_text(
        "# DEC-0001 — Local queue\n\n- **ID:** DEC-0001\n- **Status:** approved\n"
        "- **Version:** 1\n- **Timestamp:** 2026-01-01\n- **Scope:** queue\n\n"
        "## Decision\n\nUse a local durable queue.\n\n"
        "## Rationale\n\nAvoid losing accepted work during a network outage.\n\n"
        "## Impact\n\nOnly one local writer is supported.\n"
    )
    subprocess.run(["git", "-C", str(repository), "add", "."], check=True)
    path = tmp_path / "state.db"
    conn = connect(path)
    scope = operator_scope(repository)
    refresh(conn, scope)
    yield conn, scope, path
    conn.close()


class Provider:
    identity = {"model": "controlled-test-response", "profile_identity": "test-transport-only"}

    def __init__(self):
        self.calls = 0
        self.observed_evidence = []

    def generate(self, evidence, *, cancelled):
        self.calls += 1
        self.observed_evidence.append(copy.deepcopy(evidence))
        component = next(a for a in evidence["assertions"] if a["subject"] == "module:service")
        rationale = next(a for a in evidence["assertions"] if a["predicate"] == "rationale")
        return {
            "claims": [
                {
                    "text": "The service routes requests to a local durable queue.",
                    "category": "fact",
                    "topic": "purpose",
                    "citations": [component["assertion_id"]],
                },
                {
                    "text": "Local queuing avoids losing accepted work during a network outage.",
                    "category": "fact",
                    "topic": "rationale",
                    "citations": [rationale["assertion_id"]],
                },
                {
                    "text": "Queue capacity has not been established by these sources.",
                    "category": "unknown",
                    "topic": "question",
                    "citations": [],
                },
            ],
            "uncertainty": ["Semantic support still requires independent source review."],
            "coverage": ["Only the supplied bounded component and decision subgraph was examined."],
        }, {"usage": {"input_tokens": 500, "output_tokens": 100}, "cost": None}


def request(kind="component"):
    return SummaryRequest("local queue", kind, ContextRequest("queue"))


def authority(conn):
    return {
        table: [tuple(r) for r in conn.execute("SELECT * FROM " + table)]
        for table in (
            "knowledge_assertions",
            "tasks",
            "executions",
            "execution_decisions",
            "investigation_decisions",
        )
    }


def test_generate_cache_reconnect_claim_support_and_agent_bundle(summary_graph):
    conn, scope, path = summary_graph
    raw = query(conn, scope, request().context)
    assert raw.payload["assertions"] and "summaries" not in raw.payload
    before = authority(conn)
    provider = Provider()
    result = generate(conn, scope, request(), provider=provider)
    assert result["status"] == "generated"
    item = result["summary"]
    assert item["claims"][0]["text"].startswith("The service routes requests")
    assert item["claims"][1]["category"] == "fact"
    assert item["claims"][2]["category"] == "unknown"
    assert item["source_review"] == "unreviewed" and item["coverage_complete"] is False
    assert item["freshness"] == "current"
    assert provider.observed_evidence == [item["subgraph"]]
    assert provider.observed_evidence[0]["request"]["kind"] == "component"
    assert item["subgraph"]["request"]["subject"] == "local queue"
    assert item["subgraph"]["request"]["scope"]["project_id"] == scope.project_id
    assert item["subgraph"]["request"]["context"]["query"] == "queue"
    assert "local durable queue" in item["subgraph"]["excerpts"][0]["text"] or any(
        "local durable queue" in excerpt["text"] for excerpt in item["subgraph"]["excerpts"]
    )
    assert item["generation"]["provider"] == provider.identity
    assert item["generation"]["metrics"]["cost"] is None
    assert item["generation"]["prompt_version"] and item["generation"]["schema_version"] == 1
    assert item["subgraph"]["citations"][0]["content_sha256"]
    aid = item["claims"][0]["citations"][0]
    source = explain(conn, scope, item["subgraph"]["bundle_hash"], aid, include_evidence=True)
    assert "local durable queue" in source["citations"][0]["text"]
    second = generate(conn, scope, request(), provider=provider)
    assert second["status"] == "reused" and provider.calls == 1
    assert second["summary"]["summary_id"] == item["summary_id"]
    with sqlite3.connect(path) as other:
        row = other.execute(
            "SELECT evidence_json,generation_json,payload FROM knowledge_summaries"
        ).fetchone()
        assert json.loads(row[0]) == item["subgraph"]
        assert json.loads(row[1]) == item["generation"]
        assert json.loads(row[2])["claims"] == item["claims"]
        assert (
            other.execute("SELECT count(*) FROM knowledge_summary_dependencies").fetchone()[0] > 1
        )
    # A different authorized role consumes the same derived record through a real issued bundle.
    agent = replace(scope, principal_id="new-agent", role="al-engineer", purpose="implementation")
    delivered = query(conn, agent, request().context)
    assert delivered.payload["summaries"][0]["summary_id"] == item["summary_id"]
    from harness.execution_logs import redact_value

    assert redact_value(delivered.payload["summaries"]) == delivered.payload["summaries"]
    assert delivered.payload["summaries"][0]["generation"]["metrics"]["usage"] == {
        "unit": "tokens",
        "input": 500,
        "cached_input": None,
        "output": 100,
    }
    assert len(canonical(delivered.to_dict()).encode()) <= delivered.payload["budget"]["max_bytes"]
    issued = conn.execute(
        "SELECT payload FROM knowledge_bundles WHERE bundle_hash=?", (delivered.bundle_hash,)
    ).fetchone()[0]
    assert json.loads(issued)["summaries"] == delivered.payload["summaries"]
    assert authority(conn) == before


def test_kind_model_and_task_scope_are_distinct_cache_identities(summary_graph):
    conn, scope, _ = summary_graph
    provider = Provider()
    component = generate(conn, scope, request(), provider=provider)["summary"]
    overview = generate(conn, scope, request("project"), provider=provider)["summary"]
    assert overview["summary_id"] != component["summary_id"]
    provider.identity = {**provider.identity, "model": "another-test-model"}
    changed = generate(conn, scope, request(), provider=provider)["summary"]
    assert changed["summary_id"] not in {overview["summary_id"], component["summary_id"]}
    with pytest.raises(ValueError, match="task scope"):
        generate(conn, scope, request("task"), provider=provider)
    recipient = replace(scope, task_id="different-task")
    assert read(conn, recipient, component["summary_id"])["scope"]["task_id"] is None
    assert query(conn, recipient, request().context).payload["summaries"]
    private = generate(conn, recipient, request("task"), provider=provider)["summary"]
    with pytest.raises(PermissionError, match="scope"):
        read(conn, replace(scope, task_id="sibling-task"), private["summary_id"])
    assert conn.execute("SELECT count(*) FROM knowledge_summaries").fetchone()[0] == 4


@pytest.mark.parametrize(
    "mutation",
    [
        "fabricated-citation",
        "approval-field",
        "missing-citation",
        "invented-rationale",
        "oversized",
        "unavailable",
    ],
)
def test_provider_faults_keep_authorized_raw_navigation_and_authority(summary_graph, mutation):
    conn, scope, _ = summary_graph
    before = authority(conn)

    class Fault(Provider):
        def generate(self, evidence, *, cancelled):
            value, metrics = super().generate(evidence, cancelled=cancelled)
            if mutation == "unavailable":
                raise OSError("private provider diagnostic")
            if mutation == "fabricated-citation":
                value["claims"][0]["citations"] = ["not-authorized"]
            elif mutation == "approval-field":
                value["approved"] = True
            elif mutation == "missing-citation":
                value["claims"][0]["citations"] = []
            elif mutation == "invented-rationale":
                value["claims"][0]["topic"] = "rationale"
            elif mutation == "oversized":
                value["claims"][0]["text"] = "x" * 13000
            return value, metrics

    result = generate(conn, scope, request(), provider=Fault())
    assert result["status"] == "unavailable"
    assert result["reason"] == "provider-or-evidence-unavailable"
    assert result["raw_bundle"]["assertions"]
    aid = result["raw_bundle"]["assertions"][0]["assertion_id"]
    assert explain(conn, scope, result["raw_bundle"]["bundle_hash"], aid)["citations"]
    assert conn.execute("SELECT count(*) FROM knowledge_summaries").fetchone()[0] == 0
    assert "private provider diagnostic" not in canonical(result)
    assert authority(conn) == before


def test_public_operator_api_exposes_cached_and_stale_summaries_with_raw_drilldown(summary_graph):
    from harness.cli_knowledge import inspect_knowledge, summarize_knowledge, summary_knowledge
    from harness.controller import HarnessController

    conn, scope, _ = summary_graph
    controller = HarnessController(conn)
    result = summarize_knowledge(controller, scope.repository, "queue", provider=Provider())
    assert result["status"] == "generated"
    summary_id = result["summary"]["summary_id"]
    assert (
        summary_knowledge(controller, scope.repository, summary_id)["claims"]
        == result["summary"]["claims"]
    )
    status = inspect_knowledge(controller, scope.repository)
    assert status["summaries"][0]["summary_id"] == summary_id
    assert status["summaries"][0]["freshness"] == "current"
    assert status["source_count"] == 2
    (scope.repository / "service.py").write_text('"""Changed purpose."""\n')
    status = inspect_knowledge(controller, scope.repository)
    assert status["summaries"] == [
        {
            "summary_id": summary_id,
            "freshness": "unavailable",
            "reason": "supporting-evidence-stale-or-unavailable",
        }
    ]
    assert query(conn, scope, request().context).payload["citations"]


def test_absent_decision_rationale_cannot_be_promoted_to_documented_fact(summary_graph):
    conn, scope, _ = summary_graph
    decision = scope.repository / "docs/decisions/DEC-0001-queue.md"
    decision.write_text(
        decision.read_text().replace("Avoid losing accepted work during a network outage.", "")
    )
    refresh(conn, scope)
    result = generate(conn, scope, request(), provider=Provider())
    assert result["status"] == "unavailable"
    assert result["raw_bundle"]["assertions"]
    assert conn.execute("SELECT count(*) FROM knowledge_summaries").fetchone()[0] == 0


def test_credential_like_generated_claim_is_omitted_while_raw_sources_remain(summary_graph):
    conn, scope, _ = summary_graph

    class Sensitive(Provider):
        def generate(self, evidence, *, cancelled):
            value, metrics = super().generate(evidence, cancelled=cancelled)
            value["claims"][0]["text"] = "password=synthetic-fixture-canary"
            return value, metrics

    result = generate(conn, scope, request(), provider=Sensitive())
    assert result["status"] == "generated"
    current = query(conn, scope, request().context)
    assert "summaries" not in current.payload and current.payload["assertions"]
    assert "synthetic-fixture-canary" not in canonical(current.to_dict())
    assert explain(
        conn, scope, current.bundle_hash, current.payload["assertions"][0]["assertion_id"]
    )["citations"]


@pytest.mark.parametrize("model_mode", ["missing", "local"])
def test_combined_public_cli_and_dashboard_routes(summary_graph, monkeypatch, capsys, model_mode):
    import os
    from importlib import import_module

    from harness.cli import main
    from harness.controller import HarnessController
    from harness.dashboard.knowledge_view import knowledge_action

    conn, scope, path = summary_graph
    controller = HarnessController(conn)
    task = controller.create_task("inspect combined knowledge")
    controller.workspace(task.id).checkpoint("investigation", {"repo_root": str(scope.repository)})
    provider = Provider()
    monkeypatch.setattr(
        import_module("harness.knowledge.summary_native"), "NativeSummaryProvider", lambda: provider
    )
    model = os.environ.get("HARNESS_TEST_KNOWLEDGE_MODEL")
    if model_mode == "local" and not model:
        pytest.skip("pinned model not provisioned")
    monkeypatch.setenv(
        "HARNESS_KNOWLEDGE_MODEL",
        model if model_mode == "local" else str(scope.repository / "missing-model"),
    )

    def run(*args):
        assert main(["--db", str(path), "knowledge", *args]) == 0
        return json.loads(capsys.readouterr().out)

    snapshot = run("refresh", task.id)["snapshot_id"]
    generated = run("summarize", task.id, "queue", "--kind", "component")
    assert generated["status"] == "generated" and provider.calls == 1
    item = run("summary", task.id, generated["summary"]["summary_id"])
    assert item["claims"] == generated["summary"]["claims"]
    bundle = run("query", task.id, "queue", "--as-of", snapshot)
    assert bundle["assertions"] and bundle["summaries"]
    assert bundle["retrieval"]["effective_mode"] == ("hybrid" if model_mode == "local" else "graph")
    if model_mode == "local":
        assert bundle["retrieval"]["availability"] == "available"
        assert bundle["retrieval"]["cache_hits"] > 0
    view = run(
        "explore",
        task.id,
        "--view",
        "code",
        "--focus",
        "module:service",
        "--search",
        "queue",
        "--relation",
        "defines",
        "--direction",
        "outgoing",
        "--as-of",
        snapshot,
    )
    assert view["nodes"] and view["edges"]
    assert view["view"] == "code" and view["direction"] == "outgoing"
    assert run("context", task.id, "--as-of", snapshot)["deliveries"] == []
    status, dashboard = knowledge_action(
        path, json.dumps({"task": task.id, "query": "queue"}).encode(), "query"
    )
    assert status == 200 and dashboard["assertions"] and dashboard["summaries"]
    assert provider.calls == 1  # Retrieval never generates explanatory text.
