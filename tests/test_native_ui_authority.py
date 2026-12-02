"""A model-visible tool and stale component cannot authorize owner mutations."""

import json

import pytest

from harness.native_ui.context import Context, bound
from harness.native_ui.server import Server
from tests.planning_session_fixture import session as session
from tests.test_dashboard_interview_recovery import interview_fixture
from tests.test_native_ui_actions import action, open_task
from tests.test_native_ui_protocol import initialized


def test_capability_is_component_only_and_wrong_task_payload_cannot_mutate(
    controller, db_path, tmp_path
):
    service, _, q = interview_fixture(controller, tmp_path)
    server = initialized(Context.create(tmp_path, db_path, app_authority=True))
    result = server.call({"name": "harness_open", "arguments": {"task": service.task_id}})
    component = result["_meta"]["harness"]
    public = {k: v for k, v in result.items() if k != "_meta"}
    token = component["capability"]
    assert token not in json.dumps(public)
    assert (
        "capability"
        not in server.request(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "resources/read",
                "params": {"uri": "ui://harness/review/v1.html"},
            }
        )["contents"][0]["text"].split("<body>")[0]
    )
    for key in ("", "made-up"):
        denied = server.call(
            {
                "name": "harness_ui",
                "arguments": {"capability": key, "operation": "answer", "payload": {}},
            }
        )
        assert denied["isError"] and "_meta" not in denied
    denied = action(server, component, "answer", {"task": "another-task"})
    assert denied["isError"]
    for payload in ({"db": "/tmp/other.db"}, {"isOwner": True}, {"app_authority": True}):
        assert action(server, component, "refresh", payload)["isError"]
    assert controller.workspace(service.task_id).question(q.id).answer is None
    # Opening another component does not revoke the existing view's valid scoped capability.
    other = open_task(server, service.task_id)
    assert other["capability"] != token and not action(server, component, "refresh", {})["isError"]
    server.close()
    assert action(server, component, "refresh", {})["isError"]


@pytest.mark.parametrize("opt_in,capable", [(False, True), (True, False)])
def test_unqualified_host_remains_read_only(controller, db_path, tmp_path, opt_in, capable):
    service, _, q = interview_fixture(controller, tmp_path)
    context = Context.create(tmp_path, db_path, app_authority=opt_in)
    if capable:
        server = initialized(context)
    else:
        server = Server(context)
        server.request(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"capabilities": {}}}
        )
        server.request({"jsonrpc": "2.0", "method": "notifications/initialized"})
    response = server.call({"name": "harness_open", "arguments": {"task": service.task_id}})
    assert not response["isError"]
    if capable:
        component = response["_meta"]["harness"]
        assert component["snapshot"]["native"]["writes"] is False
        assert "continuation" not in response["structuredContent"]
    else:
        assert "_meta" not in response and not server.components
        assert response["structuredContent"]["continuation"]["argv"] == [
            "harness",
            "show",
            service.task_id,
        ]
        assert "cannot render" in response["content"][0]["text"]
        assert "capability" not in json.dumps(response)
        component = {"capability": "unissued-model-owner-authority"}
    denied = action(
        server,
        component,
        "answer",
        {
            "expected": service.store.base(),
            "request_id": "unqualified-owner-answer",
            "question": q.id,
            "mode": "answer",
            "answer": "Export a CSV including archived items",
            "source": None,
            "ref": None,
        },
    )
    assert denied["isError"]
    assert controller.workspace(service.task_id).question(q.id).answer is None


def test_expired_capability_and_transaction_owner_change_reject_before_write(
    controller, db_path, tmp_path, monkeypatch
):
    from harness.db import transaction

    service, _, q = interview_fixture(controller, tmp_path)
    context = Context.create(tmp_path, db_path, app_authority=True)
    server = initialized(context)
    component = open_task(server, service.task_id)
    token = component["capability"]
    task, owner, _ = server.components[token]
    server.components[token] = (task, owner, -1)
    assert action(server, component, "refresh", {})["isError"]
    assert token not in server.components
    # Change the owner at the precise check boundary after acquiring the write transaction.
    original = Context.ownership

    def changed(self, c, task):
        return "replacement-owner" if c.conn.in_transaction else original(self, c, task)

    monkeypatch.setattr(Context, "ownership", changed)
    with (
        bound(context, service.task_id, None),
        pytest.raises(ValueError, match="ownership changed"),
        transaction(controller.conn),
    ):
        controller.conn.execute("UPDATE questions SET answer='unauthorized' WHERE id=?", (q.id,))
    assert controller.workspace(service.task_id).question(q.id).answer is None
    assert not controller.conn.in_transaction
    monkeypatch.setattr(Context, "ownership", original)
    with transaction(controller.conn):
        controller.conn.execute(
            "UPDATE questions SET answer='ordinary owner answer' WHERE id=?", (q.id,)
        )
    assert controller.workspace(service.task_id).question(q.id).answer == "ordinary owner answer"


def test_other_project_and_model_extras_are_rejected(controller, db_path, tmp_path):
    service, _, _ = interview_fixture(controller, tmp_path)
    elsewhere = tmp_path / "other"
    elsewhere.mkdir()
    server = initialized(Context.create(elsewhere, db_path, app_authority=True))
    assert server.call({"name": "harness_open", "arguments": {"task": service.task_id}})["isError"]
    assert server.call(
        {"name": "harness_open", "arguments": {"task": service.task_id, "project": str(tmp_path)}}
    )["isError"]


@pytest.mark.parametrize(
    "operation,payload",
    [
        ([], {}),
        ("planning", {"operation": "shell"}),
        ("refresh", []),
        ("run-command", {"command": "echo unsafe"}),
    ],
)
def test_invalid_component_operation_does_not_change_state(
    controller, db_path, tmp_path, operation, payload
):
    service, _, q = interview_fixture(controller, tmp_path)
    server = initialized(Context.create(tmp_path, db_path, app_authority=True))
    component = open_task(server, service.task_id)
    assert action(server, component, operation, payload)["isError"]
    assert controller.workspace(service.task_id).question(q.id).answer is None


def test_attached_component_survives_own_edits_and_expires_on_real_takeover(
    session, db_path, tmp_path
):
    from tests.planning_session_fixture import new_cap

    bridge, receipt, caller, _ = session
    server = initialized(Context.create(bridge.root, db_path, app_authority=True))
    component = open_task(server, bridge.task_id)
    for index in range(2):
        saved = action(
            server,
            component,
            "save-spec",
            {
                "expected": component["snapshot"]["authoring"]["base"],
                "request_id": f"native-attached-edit-{index}",
                "body": f"## Goal\nOwner edit {index}\n",
            },
        )
        assert not saved["isError"], saved
        assert saved["_meta"]["harness"]["capability"] == component["capability"]
        component = saved["_meta"]["harness"]
    replacement = new_cap(bridge, caller, "native-explicit-takeover", tmp_path / "capabilities")
    newer = bridge.attach(
        {
            "schema_version": 1,
            "project": bridge.project,
            "task": bridge.task_id,
            "request_id": "native-explicit-takeover",
            "expected": bridge.base(),
            "previous_epoch": receipt["epoch"],
        },
        caller,
        replacement,
        takeover=True,
    )
    assert newer["epoch"] == receipt["epoch"] + 1
    assert action(server, component, "refresh", {})["isError"]
    assert component["capability"] not in server.components
    assert (
        "Owner edit 1"
        in open_task(server, bridge.task_id)["snapshot"]["authoring"]["working"]["body"]
    )
