"""In-session executions (#177): the developer's conversation continues a guarded AL run."""

import json
import os
import shlex
import shutil
import sys
from pathlib import Path

import pytest

from harness.approval import ApprovalGate
from harness.execution import start_execution
from harness.execution_hosts import installed_package, managed_launcher
from harness.execution_in_session import (
    IN_SESSION,
    NATIVE,
    TOKEN_PREFIX,
    _claim,
    claimable,
    continuation,
    default_mode,
    execution_mode,
    refresh_in_session,
    start_command,
    start_in_session,
)
from harness.execution_models import ExecutionConflict
from harness.execution_projection import execution_view
from harness.execution_store import get_execution
from harness.spec_store import SpecStore
from tests.complete_task import settle
from tests.execution_helpers import event

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_SKILL = ROOT / "al/claude/skills/al"
PLUGIN_ROLES = ROOT / "al/claude/agents"


def _executable(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(0o755)
    return path


def _without_host_cli(monkeypatch):
    """PATH with no `claude`/`codex` executable: in-session never needs the host CLI."""
    kept = [
        entry
        for entry in os.environ.get("PATH", "").split(os.pathsep)
        if entry and not any((Path(entry) / name).exists() for name in ("claude", "codex"))
    ]
    monkeypatch.setenv("PATH", os.pathsep.join(kept))
    assert shutil.which("claude") is None and shutil.which("codex") is None


def _approved(controller, repo, monkeypatch):
    monkeypatch.chdir(repo)
    tid = controller.create_task("Implement a safe and verifiable fixture change", "trivial").id
    settle(controller, tid)
    controller.advance(tid)
    ApprovalGate(controller, tid, SpecStore(repo / "docs/specs" / tid), repo).approve()
    return tid


# --- host resolution -------------------------------------------------------------------------


def test_plugin_package_and_roles_resolve_without_a_host_cli(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    launcher = _executable(tmp_path / "plugin/scripts/alctl")
    monkeypatch.setenv("HARNESS_PLUGIN", "1")
    monkeypatch.setenv("HARNESS_ALCTL", str(launcher))
    _without_host_cli(monkeypatch)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    # The isolated home holds no global AL skill or roles: only the plugin's copies exist.
    assert not (Path.home() / ".claude/skills/al").exists()
    with pytest.raises(ValueError, match="installed AL skill unavailable"):
        installed_package("claude", repo, require_executable=False)
    monkeypatch.setenv("HARNESS_AL_PACKAGE", str(PLUGIN_SKILL))
    with pytest.raises(ValueError, match="role resources unavailable"):
        installed_package("claude", repo, require_executable=False)
    monkeypatch.setenv("HARNESS_AL_ROLES", str(PLUGIN_ROLES))
    package = installed_package("claude", repo, require_executable=False)
    assert package["package"] == str(PLUGIN_SKILL.resolve())
    assert package["executable"] is None and package["launcher"] == str(launcher)
    # A native launch still requires the selected host's CLI.
    with pytest.raises(ValueError, match="claude CLI unavailable"):
        installed_package("claude", repo)


def test_plugin_launcher_wins_over_path_only_in_a_plugin_session(tmp_path, monkeypatch):
    private = _executable(tmp_path / "plugin/scripts/alctl")
    on_path = _executable(tmp_path / "bin/alctl")
    monkeypatch.setenv("HARNESS_ALCTL", str(private))
    monkeypatch.setenv("PATH", str(on_path.parent) + os.pathsep + os.environ["PATH"])
    monkeypatch.delenv("HARNESS_PLUGIN", raising=False)
    assert managed_launcher() == str(on_path)
    monkeypatch.setenv("HARNESS_PLUGIN", "1")
    assert managed_launcher() == str(private)


# --- mode selection ----------------------------------------------------------------------------


def test_default_mode_follows_the_plugin_and_explicit_flags_win(monkeypatch):
    monkeypatch.delenv("HARNESS_PLUGIN", raising=False)
    assert default_mode() == NATIVE
    assert default_mode(in_session=True) == IN_SESSION
    monkeypatch.setenv("HARNESS_PLUGIN", "1")
    assert default_mode() == IN_SESSION
    assert default_mode(native=True) == NATIVE
    with pytest.raises(ValueError, match="not both"):
        default_mode(native=True, in_session=True)


@pytest.mark.parametrize(
    ("plugin", "flags", "expected"),
    [
        (None, [], "native"),
        ("1", [], "in-session"),
        ("1", ["--native"], "native"),
        (None, ["--in-session"], "in-session"),
    ],
)
def test_execution_start_cli_selects_the_mode(
    monkeypatch, controller, db_path, plugin, flags, expected
):
    from harness import cli_execution
    from harness.cli import main

    tid = controller.create_task("Select the execution mode", "trivial").id

    if plugin:
        monkeypatch.setenv("HARNESS_PLUGIN", plugin)
    else:
        monkeypatch.delenv("HARNESS_PLUGIN", raising=False)
    calls = []
    monkeypatch.setattr(
        cli_execution, "start_execution", lambda *a, **k: calls.append("native") or {}
    )
    monkeypatch.setattr(
        "harness.execution_in_session.start_in_session",
        lambda *a, **k: calls.append("in-session") or {},
    )
    assert main(["--db", str(db_path), "execution", "start", tid, *flags]) == 0
    assert calls == [expected]


def test_execution_start_cli_passes_an_explicit_epoch_to_an_in_session_reclaim(
    monkeypatch, controller, db_path
):
    from harness import cli_execution
    from harness.cli import main

    tid = controller.create_task("Re-claim at a selected runtime epoch", "trivial").id
    calls = []
    monkeypatch.setattr(
        "harness.execution_in_session.start_in_session",
        lambda *a, **k: calls.append(k["epoch"]) or {},
    )
    monkeypatch.setattr(cli_execution, "start_execution", lambda *a, **k: calls.append("native"))
    epoch = ["--expected-epoch", "epoch-2", "--expected-authority-generation", "3"]
    assert main(["--db", str(db_path), "execution", "start", tid, "--in-session", *epoch]) == 0
    assert main(["--db", str(db_path), "execution", "start", tid, "--in-session"]) == 0
    assert calls == [("epoch-2", 3), None]
    # A native start takes no epoch: native recovery has its own resume/reconnect commands.
    assert main(["--db", str(db_path), "execution", "start", tid, "--native", *epoch]) == 1
    assert calls == [("epoch-2", 3), None]


def test_execution_start_cli_refuses_both_modes(db_path, capsys):
    from harness.cli import main

    with pytest.raises(SystemExit):
        main(["--db", str(db_path), "execution", "start", "t-1", "--native", "--in-session"])
    assert "not allowed with argument" in capsys.readouterr().err


# --- one approval keeps one mode ---------------------------------------------------------------


def test_an_in_session_reservation_refuses_every_native_path(controller, sample_repo, monkeypatch):
    from harness.execution_recovery import (
        reconcile_execution,
        reconnect_execution,
        resume_execution,
    )
    from harness.execution_worker import launch_worker

    tid = _approved(controller, sample_repo, monkeypatch)
    with pytest.raises(ValueError, match="never launches"):
        start_execution(controller, tid, launch=True, mode=IN_SESSION)
    reserved = start_execution(controller, tid, launch=False, mode=IN_SESSION)
    eid = reserved["execution"]["id"]
    execution = get_execution(controller.conn, eid)
    sealed = json.loads(Path(execution["handoff_path"]).read_bytes())
    assert sealed["execution_mode"] == IN_SESSION and execution_mode(execution) == IN_SESSION
    assert reserved["execution"]["mode"] == IN_SESSION
    # Same approval, same mode: idempotent.
    assert start_execution(controller, tid, launch=False, mode=IN_SESSION)["created"] is False
    with pytest.raises(ExecutionConflict, match="in-session execution"):
        start_execution(controller, tid, launch=False)
    with pytest.raises(ExecutionConflict, match="runs in-session"):
        launch_worker(controller.conn, eid)
    with pytest.raises(ExecutionConflict, match="runs in-session"):
        resume_execution(controller, eid)
    with pytest.raises(ExecutionConflict, match="runs in-session"):
        reconcile_execution(
            controller, eid, outcome="not-started", evidence="inspected: nothing was started"
        )
    # Refresh never launches a native worker for an in-session execution.
    assert reconnect_execution(controller, eid)["status"] == "Reserved"
    assert not controller.conn.execute("SELECT 1 FROM execution_attempts").fetchall()


def test_a_native_reservation_refuses_an_in_session_start(controller, sample_repo, monkeypatch):
    tid = _approved(controller, sample_repo, monkeypatch)
    eid = start_execution(controller, tid, launch=False)["execution"]["id"]
    execution = get_execution(controller.conn, eid)
    assert "execution_mode" not in json.loads(Path(execution["handoff_path"]).read_bytes())
    assert execution_mode(execution) == NATIVE
    with pytest.raises(ExecutionConflict, match="native execution"):
        start_execution(controller, tid, launch=False, mode=IN_SESSION)
    with pytest.raises(ExecutionConflict, match="native execution"):
        start_in_session(controller, tid)


# --- re-claim after a runtime-recovery activation ------------------------------------------------


def _as_after_activation(conn, eid, status="Interrupted"):
    """What execution_runtime_activation leaves at the selected epoch: no owner, recoverable."""
    conn.execute(
        "UPDATE executions SET status=?,worker_token=NULL,al_run_id='run-recovered',error=NULL "
        "WHERE id=?",
        (status, eid),
    )
    return get_execution(conn, eid)


@pytest.mark.parametrize("status", ["Interrupted", "Unavailable", "RecoveryRequired"])
def test_a_recovery_cleared_in_session_execution_is_reclaimed_in_session(
    controller, sample_repo, monkeypatch, status
):
    from harness.execution_recovery import resume_execution
    from harness.resume import resume_point

    tid = _approved(controller, sample_repo, monkeypatch)
    eid = start_execution(controller, tid, launch=False, mode=IN_SESSION)["execution"]["id"]
    conn = controller.conn
    execution = _as_after_activation(conn, eid, status)
    assert claimable(execution)
    # The conversation is told exactly how to re-claim it, never to go native.
    instruction = continuation(conn, execution)["instruction"]
    assert f"`harness execution start {tid} --in-session`" in instruction
    assert "re-claim" in instruction and "never native" in instruction
    point = resume_point(controller, tid, SpecStore(sample_repo / "docs/specs" / tid), sample_repo)
    assert point.next_command == f"harness execution start {tid} --in-session"
    assert any("re-claim" in note for note in point.notes)
    # Unowned, so a refresh leaves it alone until it is re-claimed.
    assert refresh_in_session(controller, eid) is None
    assert get_execution(conn, eid)["status"] == status
    token = _claim(conn, eid)
    claimed = get_execution(conn, eid)
    assert token.startswith(TOKEN_PREFIX) and claimed["worker_token"] == token
    assert claimed["status"] == "Launching" and not claimable(claimed)
    assert _claim(conn, eid) == token  # the conversation keeps its ownership
    # The mode rule holds: native recovery never applies.
    with pytest.raises(ExecutionConflict, match="runs in-session"):
        resume_execution(controller, eid)


def test_reclaim_never_takes_a_native_or_finished_execution(controller, sample_repo, monkeypatch):
    tid = _approved(controller, sample_repo, monkeypatch)
    eid = start_execution(controller, tid, launch=False, mode=IN_SESSION)["execution"]["id"]
    conn = controller.conn
    _as_after_activation(conn, eid)
    conn.execute("UPDATE executions SET worker_token='native-worker' WHERE id=?", (eid,))
    with pytest.raises(ExecutionConflict, match="owned by a native worker"):
        _claim(conn, eid)
    conn.execute("UPDATE executions SET status='Completed',worker_token=NULL WHERE id=?", (eid,))
    with pytest.raises(ExecutionConflict, match="unclaimed reservation or a recoverable"):
        _claim(conn, eid)
    conn.execute("UPDATE executions SET status='Running' WHERE id=?", (eid,))
    with pytest.raises(ExecutionConflict, match="unclaimed reservation or a recoverable"):
        _claim(conn, eid)
    # A native execution in the same state is never claimed in-session.
    other = _approved(controller, sample_repo, monkeypatch)
    native = start_execution(controller, other, launch=False)["execution"]["id"]
    _as_after_activation(conn, native)
    with pytest.raises(ExecutionConflict, match="native execution"):
        _claim(conn, native)
    assert get_execution(conn, native)["worker_token"] is None


def test_reclaim_at_a_selected_epoch_names_and_requires_that_epoch(
    controller, sample_repo, monkeypatch
):
    from harness import execution_epochs

    tid = _approved(controller, sample_repo, monkeypatch)
    eid = start_execution(controller, tid, launch=False, mode=IN_SESSION)["execution"]["id"]
    execution = dict(_as_after_activation(controller.conn, eid))
    execution.update(epoch_id="epoch-2", authority_generation=3)
    assert start_command(execution) == (
        f"harness execution start {tid} --in-session --expected-epoch epoch-2 "
        "--expected-authority-generation 3"
    )
    seen = []
    real = execution_epochs.require_active_epoch

    def spy(conn, execution_id, **kwargs):
        seen.append(kwargs)
        return real(conn, execution_id, **kwargs)

    monkeypatch.setattr(execution_epochs, "require_active_epoch", spy)
    _claim(controller.conn, eid, ("legacy-0", 0))
    assert seen == [
        {"mutation": True, "expected_epoch_id": "legacy-0", "expected_authority_generation": 0}
    ]
    # A stale epoch is refused exactly as every other mutation refuses it.
    controller.conn.execute("UPDATE executions SET worker_token=NULL WHERE id=?", (eid,))
    with pytest.raises(ExecutionConflict, match="stale_epoch"):
        _claim(controller.conn, eid, ("epoch-2", 3))


def test_plugin_continuation_names_the_plugin_wrapper_and_quotes_the_prefix(
    controller, sample_repo, monkeypatch, tmp_path
):
    tid = _approved(controller, sample_repo, monkeypatch)
    eid = start_execution(controller, tid, launch=False, mode=IN_SESSION)["execution"]["id"]
    conn = controller.conn
    root = tmp_path / "plugin cache/myharness"
    launcher = _executable(root / "scripts/alctl")
    monkeypatch.setenv("HARNESS_PLUGIN", "1")
    monkeypatch.setenv("HARNESS_ALCTL", str(launcher))
    wrapper = shlex.quote(str(root / "scripts/harness"))
    reserved = continuation(conn, get_execution(conn, eid))
    assert f"`{wrapper} execution start {tid} --in-session`" in reserved["instruction"]
    assert reserved["status_command"] == f"{wrapper} execution status {tid} {eid}"
    conn.execute(
        "UPDATE executions SET status='Running',worker_token=?,al_run_id='run-1' WHERE id=?",
        (TOKEN_PREFIX + "fixture", eid),
    )
    running = continuation(conn, get_execution(conn, eid))
    # The launcher path holds a space: the prefix is shell-quoted and splits back exactly.
    argv = shlex.split(running["launcher_prefix"])
    assert argv[0] == str(launcher) and argv[-1] == "--"
    assert f"`{running['launcher_prefix']} <command>`" in running["instruction"]
    monkeypatch.delenv("HARNESS_PLUGIN")
    assert continuation(conn, get_execution(conn, eid))["status_command"] == (
        f"harness execution status {tid} {eid}"
    )


# --- status follows the AL run -----------------------------------------------------------------


def _in_session_fixture(controller, sample_repo, monkeypatch, tmp_path):
    """A claimed in-session execution whose AL state file and outbox the test writes."""
    from harness.execution_projection import ingest_event

    tid = _approved(controller, sample_repo, monkeypatch)
    eid = start_execution(controller, tid, launch=False, mode=IN_SESSION)["execution"]["id"]
    conn = controller.conn
    # An unclaimed reservation is left alone.
    assert refresh_in_session(controller, eid) is None
    assert get_execution(conn, eid)["status"] == "Reserved"
    conn.execute(
        "UPDATE executions SET status='Launching',worker_token=? WHERE id=?",
        (TOKEN_PREFIX + "fixture", eid),
    )
    source = tmp_path / "al-state.json"
    monkeypatch.setattr("harness.execution_hosts.al_source", lambda *a: source)
    outbox = []

    def replay(connection, execution_id, token):
        # Stands in for the AL outbox replay; the real one is exercised end to end below.
        assert token == TOKEN_PREFIX + "fixture"
        while outbox:
            ingest_event(connection, execution_id, outbox.pop(0))
        return True

    monkeypatch.setattr("harness.execution_worker.replay_source", replay)
    return conn, eid, source, outbox


def test_status_follows_the_al_run_and_only_a_guarded_result_completes(
    controller, sample_repo, monkeypatch, tmp_path
):
    conn, eid, source, outbox = _in_session_fixture(controller, sample_repo, monkeypatch, tmp_path)

    def al_run(status, reason=None, events=()):
        source.write_text(json.dumps({"status": status, "stop_reason": reason}))
        outbox.extend(events)
        assert refresh_in_session(controller, eid) is None
        return get_execution(conn, eid)

    running = al_run("RUNNING", events=[event(conn, eid, 1, "run.started", {"status": "RUNNING"})])
    assert running["status"] == "Running" and running["al_run_id"] == "run123"
    stopped = al_run(
        "STOPPED_WITH_BLOCKERS",
        "provider unavailable",
        [event(conn, eid, 2, "run.ended", {"status": "STOPPED_WITH_BLOCKERS"})],
    )
    assert stopped["status"] == "Interrupted"
    assert stopped["error"] == "AL run stopped with STOPPED_WITH_BLOCKERS: provider unavailable"
    # AL continuing the same run brings the execution back to Running.
    assert al_run("RUNNING")["status"] == "Running"
    # AL's APPROVED status alone never completes the execution: the guarded receipt does.
    assert al_run("APPROVED")["status"] == "Running"
    receipt = {
        "status": "APPROVED",
        "approval": {
            k: "fixture" for k in ("review", "task_hash", "fresh", "comparison", "evidence")
        }
        | {"fingerprint": "fixture"},
    }
    override = {"id": "OVR-1", "gate": "verification", "subject": "suite: NOT_RUN", "reason": "x"}
    receipt["approval"]["overrides"] = [override]  # the developer's overrides travel with it
    completed = al_run("APPROVED", events=[event(conn, eid, 3, "implementation.result", receipt)])
    assert completed["status"] == "Completed"
    assert execution_view(conn, eid)["developer_overrides"] == [override]
    assert refresh_in_session(controller, eid) is None


@pytest.mark.parametrize("replayed", [True, False])
def test_a_run_closed_by_developer_override_ends_the_execution_unverified(
    controller, sample_repo, monkeypatch, tmp_path, replayed
):
    """#298: AL's `override close` is final and never a verified result, whether Harness learns
    it from the replayed `run.ended` event or from the run state itself."""
    from harness.execution_models import TERMINAL

    conn, eid, source, outbox = _in_session_fixture(controller, sample_repo, monkeypatch, tmp_path)
    reason = "developer override: The owner finishes this change by hand."
    source.write_text(json.dumps({"status": "CLOSED_BY_OVERRIDE", "stop_reason": reason}))
    if replayed:
        ended = {"status": "CLOSED_BY_OVERRIDE", "reason": reason}
        outbox.append(event(conn, eid, 1, "run.started", {"status": "RUNNING"}))
        outbox.append(event(conn, eid, 2, "run.ended", ended))
    assert refresh_in_session(controller, eid) is None
    closed = get_execution(conn, eid)
    assert closed["status"] == "Failed" and closed["status"] in TERMINAL
    expected = "closed by developer override: The owner finishes this change by hand."
    assert closed["error"] == expected
    assert closed["result"] is None
    view = execution_view(conn, eid)
    assert "nothing was verified or approved" in view["status_explanation"]
    assert view["verification"]["status"] == "incomplete" and view["developer_overrides"] == []


def test_resume_lists_the_in_session_continuation(controller, sample_repo, monkeypatch):
    from harness.resume import resume_point

    tid = _approved(controller, sample_repo, monkeypatch)
    eid = start_execution(controller, tid, launch=False, mode=IN_SESSION)["execution"]["id"]
    store = SpecStore(sample_repo / "docs/specs" / tid)
    assert resume_point(controller, tid, store, sample_repo).next_command == (
        f"harness execution start {tid} --in-session"
    )
    controller.conn.execute(
        "UPDATE executions SET status='Running',worker_token=? WHERE id=?",
        (TOKEN_PREFIX + "fixture", eid),
    )
    point = resume_point(controller, tid, store, sample_repo)
    assert point.resumable and point.next_command == f"harness execution status {tid} {eid}"
    [note] = [n for n in point.notes if n.startswith("in-session:")]
    assert "harness execution start" in note and "--in-session" in note  # not yet initialized


# --- end to end with the real guarded launcher --------------------------------------------------


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS protected launcher fixture")
def test_in_session_start_initializes_once_and_prints_the_exact_continuation(
    controller, monkeypatch, launched
):
    import subprocess

    from harness import execution_initialization
    from harness.cli import main
    from harness.execution_hosts import al_argv

    _, _, repo, launcher, env = launched
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("HARNESS_PLUGIN", "1")
    monkeypatch.setenv("HARNESS_ALCTL", str(launcher))
    monkeypatch.setenv("HARNESS_AL_PACKAGE", str(PLUGIN_SKILL))
    monkeypatch.setenv("HARNESS_AL_ROLES", str(PLUGIN_ROLES))
    _without_host_cli(monkeypatch)
    starts = []
    real = execution_initialization.run_owned

    def spy(argv, **kwargs):
        if "start" in argv[argv.index("--") :]:
            starts.append(argv)
        return real(argv, **kwargs)

    monkeypatch.setattr(execution_initialization, "run_owned", spy)
    tid = _approved(controller, repo, monkeypatch)
    first = start_in_session(controller, tid)
    eid = first["execution"]["id"]
    execution = get_execution(controller.conn, eid)
    follow = first["continuation"]
    assert first["created"] and first["launch"]["status"] == "Running"
    assert len(starts) == 1
    assert execution["native_id"] is None and execution["worker_token"].startswith(TOKEN_PREFIX)
    assert not controller.conn.execute("SELECT 1 FROM execution_attempts").fetchall()
    prefix = shlex.join(
        al_argv(str(launcher), "claude", repo, execution["al_session_id"], existing_run=True)
    )
    assert follow == follow | {
        "mode": IN_SESSION,
        "skill": "/myharness:al",
        "al_session_id": execution["al_session_id"],
        "al_run_id": execution["al_run_id"],
        "runtime_epoch": execution["epoch_id"],
        "authority_generation": execution["authority_generation"],
        "launcher_prefix": prefix,
    }
    assert execution["al_run_id"]
    assert f"`{prefix} <command>`" in follow["instruction"]
    assert "never invoke `start`" in follow["instruction"]
    # A repeated start re-validates the same guarded run and never starts AL again.
    second = start_in_session(controller, tid)
    assert second["created"] is False and second["continuation"] == follow
    assert len(starts) == 1
    kinds = [e.kind for e in controller.workspace(tid).events()]
    assert kinds.count("execution.in_session") == 1
    # The approval can no longer launch a native child.
    with pytest.raises(ExecutionConflict, match="in-session execution"):
        start_execution(controller, tid)
    # The conversation stops the run through the protected launcher; status follows it.
    stopped = subprocess.run(
        [*shlex.split(prefix), "stopped", "--reason", "Developer paused the run"],
        cwd=repo,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert stopped.returncode == 0, stopped.stderr + stopped.stdout
    db = Path(controller.conn.execute("PRAGMA database_list").fetchone()["file"])
    assert main(["--db", str(db), "execution", "status", tid, eid]) == 0
    status = get_execution(controller.conn, eid)
    assert status["status"] == "Interrupted"
    assert status["error"] == "AL run stopped with STOPPED_WITH_BLOCKERS: Developer paused the run"
    # A runtime-recovery activation clears ownership; the conversation re-claims the same run
    # in-session through the guarded initialization, which never starts AL again.
    controller.conn.execute("UPDATE executions SET worker_token=NULL WHERE id=?", (eid,))
    assert (
        "re-claim"
        in continuation(controller.conn, get_execution(controller.conn, eid))["instruction"]
    )
    again = start_in_session(controller, tid)
    reclaimed = get_execution(controller.conn, eid)
    assert again["created"] is False and len(starts) == 1
    assert reclaimed["worker_token"].startswith(TOKEN_PREFIX)
    assert reclaimed["al_run_id"] == execution["al_run_id"]
    assert reclaimed["status"] == "Interrupted" and "Developer paused the run" in reclaimed["error"]
    assert not controller.conn.execute("SELECT 1 FROM execution_attempts").fetchall()


def test_cli_answer_points_an_in_session_run_to_the_conversation(
    controller, sample_repo, monkeypatch, db_path, capsys
):
    """#294: an in-session run's agents ask in the conversation; nothing is queued for a
    supervisor that does not exist there."""
    from harness import execution_al_live as Live
    from harness.cli import main

    tid = _approved(controller, sample_repo, monkeypatch)
    eid = start_execution(controller, tid, launch=False, mode=IN_SESSION)["execution"]["id"]
    controller.conn.execute("UPDATE executions SET status='Running' WHERE id=?", (eid,))
    controller.conn.commit()
    code = main(["--db", str(db_path), "execution", "answer", tid, eid, "Q1", "8080"])
    assert code == 1 and "answer them there" in capsys.readouterr().err
    assert Live.pending_answers(get_execution(controller.conn, eid)) == []
