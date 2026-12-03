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


def test_combined_http_actions_keep_fields_and_foreign_scope_closed(
    db_path, sample_repo, tmp_path, monkeypatch
):
    import shutil
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen

    from tests.test_dashboard import serve

    (sample_repo / "queue.py").write_text('"""The queue keeps pending requests locally."""\n')
    subprocess.run(["git", "-C", str(sample_repo), "add", "queue.py"], check=True)
    task = _task(db_path, sample_repo)
    other_task = _task(db_path, sample_repo)
    foreign_root = tmp_path / "foreign"
    shutil.copytree(sample_repo, foreign_root)
    foreign_task = _task(db_path, foreign_root)
    monkeypatch.setattr("harness.knowledge.summary_native.NativeSummaryProvider", Provider)

    status, rejected = knowledge_action(
        db_path, json.dumps({"task": task}).encode(), "approve-summary"
    )
    assert status == 409 and rejected["error"] == "unsupported knowledge action"

    with serve(db_path, task) as server:

        def post(action, body):
            request = Request(
                server.url.rstrip("/") + "/api/knowledge/" + action,
                data=json.dumps(body).encode(),
                headers={"Content-Type": "application/json", "Origin": server.url.rstrip("/")},
            )
            try:
                response = urlopen(request, timeout=10)
            except HTTPError as error:
                response = error
            with response:
                return response.status, json.loads(response.read())

        status, refreshed = post("refresh", {"task": task})
        assert status == 200 and refreshed["snapshot_id"]
        status, foreign = post("refresh", {"task": foreign_task})
        assert status == 200 and foreign["snapshot_id"] != refreshed["snapshot_id"]
        status, generated = post("summarize", {"task": task, "subject": "queue", "kind": "task"})
        assert status == 200 and generated["status"] == "generated", generated
        summary = generated["summary"]
        status, inspected = post("summary", {"task": task, "summary_id": summary["summary_id"]})
        assert status == 200 and inspected["claims"] == summary["claims"]
        status, explored = post("explore", {"task": task, "view": "code", "focus": "module:queue"})
        assert status == 200 and "module:queue" in {n["id"] for n in explored["nodes"]}
        status, context = post("context", {"task": task, "snapshot_id": refreshed["snapshot_id"]})
        assert status == 200 and context["deliveries"] == []
        for action, body in (
            ("summarize", {"task": task, "subject": "queue"}),
            ("summarize", {"task": task, "subject": [], "kind": "task"}),
            ("summarize", {"task": task, "subject": "queue", "kind": []}),
            (
                "summarize",
                {"task": task, "subject": "queue", "kind": "task", "project_id": "foreign"},
            ),
            (
                "summary",
                {"task": task, "summary_id": summary["summary_id"], "receipt_id": "forged"},
            ),
            ("summary", {"task": task, "summary_id": []}),
            ("summary", {"task": task, "summary_id": ""}),
            ("explore", {"task": task, "summary_id": summary["summary_id"]}),
            ("context", {"task": task, "view": "code"}),
        ):
            status, rejected = post(action, body)
            assert status == 409 and rejected["error"], (action, body, rejected)
        for action, body, expected in (
            ("summary", {"task": other_task, "summary_id": summary["summary_id"]}, 403),
            ("summary", {"task": foreign_task, "summary_id": summary["summary_id"]}, 404),
            ("explore", {"task": task, "snapshot_id": foreign["snapshot_id"]}, 403),
            ("context", {"task": task, "receipt_id": "foreign-receipt"}, 403),
        ):
            status, rejected = post(action, body)
            assert status == expected and rejected["error"], (action, body, rejected)
        status, query = post("query", {"task": task, "query": "queue"})
        assert status == 200 and query["assertions"] and query["summaries"]
    with sqlite3.connect(db_path) as observer:
        rows = observer.execute("SELECT summary_id,payload FROM knowledge_summaries").fetchall()
        assert [row[0] for row in rows] == [summary["summary_id"]]
        assert json.loads(rows[0][1])["claims"] == summary["claims"]
