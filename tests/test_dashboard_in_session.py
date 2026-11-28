"""Approve & Implement in a plugin session continues in the developer's conversation (#177)."""

import json
import os
import shutil

import pytest

from harness.dashboard.server import DashboardServer
from harness.execution_in_session import TOKEN_PREFIX
from tests.test_dashboard import api, needs_git, serve
from tests.test_dashboard_approval import _approve, _final, _rows, _tokens, approval_task
from tests.test_execution_in_session import PLUGIN_ROLES, PLUGIN_SKILL, _without_host_cli

pytestmark = needs_git


@pytest.fixture(autouse=True)
def plugin_session(monkeypatch, tmp_path):
    from tests.execution_helpers import isolated_launch_environment
    from tests.fixture_workers import FixtureWorkers

    monkeypatch.setattr(DashboardServer, "poll_seconds", 0.05)
    isolated_launch_environment(monkeypatch, tmp_path / "launch-fixture")
    monkeypatch.setenv("HARNESS_PLUGIN", "1")
    monkeypatch.setenv("HARNESS_ALCTL", shutil.which("alctl"))
    monkeypatch.setenv("HARNESS_AL_PACKAGE", str(PLUGIN_SKILL))
    monkeypatch.setenv("HARNESS_AL_ROLES", str(PLUGIN_ROLES))
    _without_host_cli(monkeypatch)
    # Approve & Implement now waits for the guarded AL initialization itself (as the browser
    # does, without a client timeout); the shared raw-POST helper's 5 s read timeout is too short.
    import socket

    connect = socket.create_connection
    monkeypatch.setattr(
        socket, "create_connection", lambda address, *_, **__: connect(address, timeout=120)
    )
    with FixtureWorkers():
        yield


def test_plugin_approve_reserves_in_session_and_shows_the_continuation(db_path, sample_repo):
    task_id = approval_task(db_path, sample_repo)
    with serve(db_path, task_id) as server:
        assert _final(server)["enabled"] is True
        tokens = _tokens(server, task_id)
        status, data = _approve(server, tokens)
        page = api(server)
        again_status, again = _approve(server, tokens)
    assert status == 201 and data["created"] is True
    launch = data["launch"]
    assert launch["mode"] == "in-session" and launch["status"] == "Running", launch
    follow = launch["continuation"]
    assert follow["skill"] == "/myharness:al" and follow["al_run_id"]
    assert follow["launcher_prefix"].startswith(os.environ["HARNESS_ALCTL"] + " run ")
    assert data["execution"]["mode"] == "in-session"
    # Sealed approval, then an in-session reservation: no native child or worker attempt.
    [row] = _rows(db_path, "executions")
    assert row["approval_id"] == data["approval"]["id"] and row["native_id"] is None
    assert row["worker_token"].startswith(TOKEN_PREFIX) and row["al_run_id"] == follow["al_run_id"]
    assert _rows(db_path, "execution_attempts") == []
    kinds = [r["kind"] for r in _rows(db_path, "events")]
    assert kinds[-4:] == [
        "spec.approved",
        "approval.granted",
        "execution.reserved",
        "execution.in_session",
    ]
    assert json.loads(_rows(db_path, "events")[-1]["payload"])["al_run_id"] == follow["al_run_id"]
    shown = page["task"]["execution"]
    assert shown["status"] == "Running" and shown["in_session"]["al_run_id"] == follow["al_run_id"]
    # A repeated press records no second approval and keeps the same in-session run.
    assert again_status == 200 and again["created"] is False
    assert again["launch"]["continuation"] == follow
    assert len(_rows(db_path, "approvals")) == 1 and len(_rows(db_path, "executions")) == 1
