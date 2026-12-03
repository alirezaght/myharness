"""Task-bound Explorer APIs expose cited summaries and preserve raw navigation on failures."""

import json
import sqlite3
import subprocess

from harness.dashboard.knowledge_view import knowledge_action, read_knowledge_evidence
from tests.test_knowledge_dashboard import _task


class Provider:
    identity = {"model": "controlled-test-response", "profile_identity": "test-transport-only"}

    def generate(self, evidence, *, cancelled):
        aid = next(a["assertion_id"] for a in evidence["assertions"] if "queue" in a["text"])
        return {
            "claims": [
                {
                    "text": "The queue component keeps pending requests locally.",
                    "category": "fact",
                    "topic": "purpose",
                    "citations": [aid],
                }
            ],
            "uncertainty": ["Only the bounded task subgraph was examined."],
            "coverage": ["Queue component only."],
        }, {"usage": None, "cost": None}


def test_task_bound_explorer_generation_inspection_and_source_navigation(
    db_path, sample_repo, monkeypatch
):
    source = sample_repo / "queue.py"
    source.write_text('"""The queue component keeps pending requests locally."""\n')
    subprocess.run(["git", "-C", str(sample_repo), "add", "queue.py"], check=True)
    task_id = _task(db_path, sample_repo)
    status, _ = knowledge_action(db_path, json.dumps({"task": task_id}).encode(), "refresh")
    assert status == 200
    monkeypatch.setattr("harness.knowledge.summary_native.NativeSummaryProvider", Provider)
    status, result = knowledge_action(
        db_path,
        json.dumps({"task": task_id, "subject": "queue", "kind": "task"}).encode(),
        "summarize",
    )
    assert status == 200 and result["status"] == "generated", result
    summary = result["summary"]
    assert summary["scope"]["task_id"] == task_id and summary["freshness"] == "current"
    assert summary["claims"][0]["category"] == "fact"
    status, inspected = knowledge_action(
        db_path,
        json.dumps({"task": task_id, "summary_id": summary["summary_id"]}).encode(),
        "summary",
    )
    assert status == 200 and inspected["claims"] == summary["claims"]
    evidence = read_knowledge_evidence(
        db_path, task_id, summary["subgraph"]["bundle_hash"], summary["claims"][0]["citations"][0]
    )
    assert any("pending requests locally" in ref["text"] for ref in evidence["citations"])
    with sqlite3.connect(db_path) as observer:
        row = observer.execute("SELECT payload,scope_json FROM knowledge_summaries").fetchone()
        assert json.loads(row[0])["claims"] == summary["claims"]
        assert json.loads(row[1])["task_id"] == task_id
    source.write_text('"""The queue implementation changed."""\n')
    status, result = knowledge_action(
        db_path,
        json.dumps({"task": task_id, "summary_id": summary["summary_id"]}).encode(),
        "summary",
    )
    assert status == 409 and "stale" in result["error"]
    status, raw = knowledge_action(
        db_path, json.dumps({"task": task_id, "query": "queue"}).encode(), "query"
    )
    assert status == 200 and "summaries" not in raw
    status, rejected = knowledge_action(
        db_path,
        json.dumps(
            {"task": task_id, "subject": "queue", "kind": "task", "approved": True}
        ).encode(),
        "summarize",
    )
    assert status == 409 and "unexpected" in rejected["error"]
