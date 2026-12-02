"""Component actions persist through the existing services and immutable approval."""

from harness.dashboard.view import open_state
from harness.native_ui.context import Context
from tests.test_dashboard_approval import approval_task
from tests.test_dashboard_interview_recovery import interview_fixture
from tests.test_native_ui_protocol import initialized


def open_task(server, task):
    result = server.call({"name": "harness_open", "arguments": {"task": task}})
    assert not result.get("isError"), result
    return result["_meta"]["harness"]


def action(server, component, operation, payload):
    return server.call(
        {
            "name": "harness_ui",
            "arguments": {
                "capability": component["capability"],
                "operation": operation,
                "payload": payload,
            },
        }
    )


def test_answer_spec_and_plan_persist_and_stale_edits_are_refused(controller, db_path, tmp_path):
    service, first, second = interview_fixture(controller, tmp_path)
    server = initialized(Context.create(tmp_path, db_path, app_authority=True))
    component = open_task(server, service.task_id)
    base = component["snapshot"]["authoring"]["base"]
    answer = action(
        server,
        component,
        "answer",
        {
            "expected": base,
            "request_id": "native-answer-001",
            "question": second.id,
            "mode": "answer",
            "answer": "Export a CSV including archived items",
            "source": None,
            "ref": None,
        },
    )
    assert not answer["isError"], answer
    with open_state(db_path) as c:
        assert (
            c.workspace(service.task_id).question(second.id).answer
            == "Export a CSV including archived items"
        )
    stale = action(
        server,
        component,
        "save-spec",
        {
            "expected": base,
            "request_id": "native-stale-001",
            "body": "This must not replace the current spec",
        },
    )
    assert stale["isError"] and stale["_meta"]["harness"]["status"] == 409
    current = open_task(server, service.task_id)
    saved = action(
        server,
        current,
        "save-spec",
        {
            "expected": current["snapshot"]["authoring"]["base"],
            "request_id": "native-spec-001",
            "body": "## Goal\nRetain archived inventory in CSV exports.\n",
        },
    )
    assert not saved["isError"], saved
    current = saved["_meta"]["harness"]
    planned = action(
        server,
        current,
        "planning",
        {
            "expected": current["snapshot"]["authoring"]["base"],
            "request_id": "native-plan-001",
            "operation": {
                "op": "question-ask",
                "topic": "edge_cases",
                "text": "How are empty exports handled?",
                "decision": False,
            },
        },
    )
    assert not planned["isError"], planned
    reopened = open_task(server, service.task_id)
    assert "Retain archived inventory" in reopened["snapshot"]["authoring"]["working"]["body"]
    assert any(
        q["text"] == "How are empty exports handled?"
        for q in reopened["snapshot"]["authoring"]["questions"]
    )
    assert controller.workspace(service.task_id).question(first.id).status == "open"


def test_comments_and_codex_approval_keep_exact_task_and_immutable_input(
    db_path, sample_repo, monkeypatch
):
    from harness.comments import CommentService
    from harness.spec_record import content_hash, parse_spec

    task = approval_task(db_path, sample_repo)
    launches = []

    def launch(c, task_id, **kwargs):
        assert (
            c.conn.execute("SELECT count(*) FROM approvals WHERE task_id=?", (task_id,)).fetchone()[
                0
            ]
            == 1
        )
        launches.append((task_id, kwargs))
        return {"execution": None, "launch": {"status": "Fixture captured"}}

    monkeypatch.setattr("harness.execution_in_session.start_in_session", launch)
    server = initialized(
        Context.create(sample_repo, db_path, provider="codex", in_session=True, app_authority=True)
    )
    component = open_task(server, task)
    version = component["snapshot"]["task"]["diagrams"]["current"]["version"]
    added = action(
        server,
        component,
        "add-comment",
        {
            "version": version,
            "element": "connection:browser->local-server",
            "kind": "correction",
            "text": "Confirm loopback only",
            "request_id": "native-comment-001",
        },
    )
    assert not added["isError"], added
    comment = added["_meta"]["harness"]["result"]["comment"]
    final = added["_meta"]["harness"]["snapshot"]["task"]["approval_center"]["final"]
    refused = action(
        server, component, "approve", {k: final[k] for k in ("version", "spec_hash", "review_hash")}
    )
    assert refused["isError"] and not launches
    with open_state(db_path) as c:
        assert c.workspace(task).comments()[0].element_id == "connection:browser->local-server"
        CommentService(c, task).address(comment["id"], version)
    resolved = action(server, component, "resolve-comment", {"comment": comment["id"]})
    assert not resolved["isError"], resolved
    component = resolved["_meta"]["harness"]
    final = component["snapshot"]["task"]["approval_center"]["final"]
    approved = action(
        server, component, "approve", {k: final[k] for k in ("version", "spec_hash", "review_hash")}
    )
    assert not approved["isError"], approved
    assert launches == [(task, {"host": "codex", "specs": None})]
    with open_state(db_path) as c:
        row = dict(c.conn.execute("SELECT * FROM approvals WHERE task_id=?", (task,)).fetchone())
        assert c.workspace(task).comments()[0].status == "resolved"
        record = parse_spec(__import__("pathlib").Path(row["path"]))
        assert record.content_hash == content_hash(record.body) == final["spec_hash"]
    refreshed = open_task(server, task)
    assert any(
        blocker["code"] == "approved"
        for blocker in refreshed["snapshot"]["task"]["approval_center"]["final"]["blockers"]
    )
