"""In-session executions (#177): the current conversation continues a Harness-initialized AL run.

`harness execution start` reserves the approval's execution without a native child, runs the
same guarded AL initialization a native supervisor runs (`initialize_execution`), and prints
the exact run to continue. The mode is sealed into the reservation's immutable handoff, so one
approval keeps one mode: an in-session reservation refuses a native launch and vice versa.

Status follows the AL run: each refresh replays the run's outbox through the ordinary event
projection (a guarded `implementation.result` is still the only way to Completed) and mirrors
whether the run is RUNNING or stopped. No heartbeat, worker or native recovery applies.
"""

import json
import os
import secrets
import shlex
import subprocess
from functools import lru_cache
from pathlib import Path

from harness.execution_models import RECOVERABLE, TERMINAL, ExecutionConflict

NATIVE, IN_SESSION = "native", "in-session"
MODES = frozenset({NATIVE, IN_SESSION})
# Marks the conversation's ownership of an in-session execution; no worker process holds it.
TOKEN_PREFIX = "in-session-"
_REPLAY_ROUNDS = 64


def default_mode(*, native=False, in_session=False):
    """`--native`/`--in-session` win; otherwise in-session inside the plugin, else native."""
    from harness.execution_hosts import plugin_session

    if native and in_session:
        raise ValueError("choose either --native or --in-session, not both")
    if native:
        return NATIVE
    if in_session:
        return IN_SESSION
    return IN_SESSION if plugin_session() else NATIVE


@lru_cache(maxsize=256)
def _sealed_mode(path, expected):
    from harness.execution_handoff import read_handoff

    mode = read_handoff(path, expected).get("execution_mode", NATIVE)
    if mode not in MODES:
        raise ExecutionConflict("unknown sealed execution mode")
    return mode


def execution_mode(execution, *, strict=True):
    """The mode sealed in the execution's handoff; handoffs without one are native.

    `strict=False` answers None when the handoff cannot be read, for callers whose own
    authority check refuses an unreadable handoff anyway."""
    try:
        return _sealed_mode(str(execution["handoff_path"]), execution["handoff_hash"])
    except (OSError, ValueError):
        if strict:
            raise
        return None


def mode_conflict(saved_mode):
    if saved_mode == IN_SESSION:
        return (
            "approval already reserved for an in-session execution; continue it in your "
            "conversation (harness execution status shows the exact run). A native launch "
            "is refused for this approval."
        )
    return (
        "approval already reserved for a native execution; use its native start and recovery "
        "actions. An in-session start is refused for this approval."
    )


def refuse_native(execution, action="native launch or recovery"):
    """Native child supervision never applies to an in-session execution."""
    if execution_mode(execution, strict=False) == IN_SESSION:
        raise ExecutionConflict(
            f"execution {execution['id']} runs in-session; {action} does not apply. Continue the "
            f"AL run in your conversation: {status_command(execution)} prints the exact "
            "continuation."
        )


def harness_command():
    """How the conversation runs Harness: the plugin's wrapper (beside its private `alctl`,
    `<root>/scripts/harness`) in a plugin session, so the text works without a global install."""
    from harness.execution_hosts import plugin_session

    alctl = os.environ.get("HARNESS_ALCTL")
    if plugin_session() and alctl:
        return shlex.quote(str(Path(alctl).parent / "harness"))
    return "harness"


def start_command(execution):
    """The exact in-session start (or re-claim) command; a non-legacy epoch names itself, as
    every mutation at a selected runtime epoch must."""
    from harness.execution_epochs import LEGACY

    command = f"{harness_command()} execution start {execution['task_id']} --in-session"
    if (execution["epoch_id"], execution["authority_generation"]) != (LEGACY, 0):
        command += (
            f" --expected-epoch {shlex.quote(execution['epoch_id'])}"
            f" --expected-authority-generation {execution['authority_generation']}"
        )
    return command


def status_command(execution):
    return f"{harness_command()} execution status {execution['task_id']} {execution['id']}"


def skill_command():
    from harness.execution_hosts import plugin_session

    return "/myharness:al" if plugin_session() else "/al"


def _initialized_run(conn, execution):
    if execution["al_run_id"]:
        return execution["al_run_id"]
    row = conn.execute(
        "SELECT identity FROM execution_initializations WHERE execution_id=? AND epoch_id=? "
        "AND state='Active'",
        (execution["id"], execution["epoch_id"]),
    ).fetchone()
    if row and row["identity"]:
        return json.loads(row["identity"]).get("al_run_id")
    return None


def continuation(conn, execution):
    """The exact AL run the conversation continues, or None for a native execution."""
    from harness.execution_handoff import read_handoff
    from harness.execution_hosts import al_argv, managed_launcher

    if execution_mode(execution, strict=False) != IN_SESSION:
        return None
    envelope = read_handoff(execution["handoff_path"], execution["handoff_hash"])
    run_id = _initialized_run(conn, execution)
    skill = skill_command()
    try:
        launcher = managed_launcher()
        prefix = shlex.join(
            al_argv(
                launcher,
                execution["host"],
                envelope["repository"],
                execution["al_session_id"],
                existing_run=True,
            )
        )
        launcher_error = None
    except ValueError as error:
        prefix, launcher_error = None, str(error)
    package = str(Path(execution["handoff_path"]).parent / "task-package.json")
    if execution["status"] in TERMINAL:
        instruction = (
            f"The in-session AL run {execution['al_session_id']} / {run_id} is "
            f"{execution['status']}; nothing to continue. Deliver with the Harness delivery "
            "command when the result is approved."
        )
    elif run_id is None:
        instruction = (
            f"The AL run is not initialized yet. Run `{start_command(execution)}` to "
            "initialize it through the guarded launcher; never start an AL run yourself."
        )
    elif claimable(execution):
        instruction = (
            f"The in-session AL run {execution['al_session_id']} / {run_id} is "
            f"{execution['status']} at runtime epoch {execution['epoch_id']} (authority "
            f"generation {execution['authority_generation']}) and has no owner: a runtime "
            f"recovery selected this epoch. Run `{start_command(execution)}` to re-claim it "
            "in this conversation through the guarded launcher (it reuses the existing run and "
            "never starts another; it stays in-session, never native), then continue it with "
            f"{skill}."
        )
    else:
        instruction = (
            f"Continue in this conversation: run {skill} on the existing AL session "
            f"{execution['al_session_id']} run {run_id} (runtime epoch "
            f"{execution['epoch_id']}, authority generation "
            f"{execution['authority_generation']}). Harness already initialized it through "
            "the guarded launcher: never invoke `start` and never create another AL run. "
            + (
                f"Run every AL state command as `{prefix} <command>`. "
                if prefix
                else f"The protected launcher is unavailable ({launcher_error}); fix it first. "
            )
            + f"The approved handoff is {execution['handoff_path']} and the exact task "
            f"package is {package}; retain both verbatim. Approval, evidence and review "
            "guards are unchanged: only AL's guarded approval completes this execution."
        )
    return {
        "mode": IN_SESSION,
        "skill": skill,
        "task_id": execution["task_id"],
        "execution_id": execution["id"],
        "al_session_id": execution["al_session_id"],
        "al_run_id": run_id,
        "runtime_epoch": execution["epoch_id"],
        "authority_generation": execution["authority_generation"],
        "repository": envelope["repository"],
        "handoff": execution["handoff_path"],
        "task_package": package,
        "launcher_prefix": prefix,
        "launcher_error": launcher_error,
        "status_command": status_command(execution),
        "instruction": instruction,
    }


def claimable(execution):
    """An unowned in-session execution the conversation may (re)claim: a fresh reservation, or
    a recoverable one whose ownership a runtime-recovery activation cleared at its new epoch."""
    return execution["worker_token"] is None and (
        execution["status"] == "Reserved" or execution["status"] in RECOVERABLE
    )


def _claim(conn, execution_id, epoch=None):
    """Take conversation ownership of an unowned execution, or keep the existing one.

    `epoch` is the caller's (epoch_id, authority_generation); a selected (non-legacy) runtime
    epoch refuses the claim without it, exactly as every other mutation there does."""
    from harness.db import transaction, utcnow
    from harness.execution_epochs import require_active_epoch

    expected = (
        {}
        if epoch is None
        else {"expected_epoch_id": epoch[0], "expected_authority_generation": epoch[1]}
    )
    with transaction(conn):
        execution = require_active_epoch(conn, execution_id, mutation=True, **expected)
        if execution_mode(execution) != IN_SESSION:
            raise ExecutionConflict(mode_conflict(NATIVE))
        token = execution["worker_token"]
        if token is None:
            if not claimable(execution):
                raise ExecutionConflict(
                    "in-session start requires its unclaimed reservation or a recoverable "
                    "execution at the active runtime epoch"
                )
            token = TOKEN_PREFIX + secrets.token_hex(24)
            conn.execute(
                "UPDATE executions SET status='Launching',worker_token=?,error=NULL,updated_at=? "
                "WHERE id=? AND worker_token IS NULL",
                (token, utcnow(), execution_id),
            )
        elif not token.startswith(TOKEN_PREFIX):
            raise ExecutionConflict("execution is owned by a native worker")
    return token


def _package(execution, envelope):
    from harness.execution_hosts import installed_package

    return installed_package(execution["host"], envelope["repository"], require_executable=False)


def initialize_in_session(controller, execution_id, *, epoch=None):
    """Guarded AL initialization for the conversation; AL's `start` runs at most once."""
    from harness.execution_authority import require_execution_authority
    from harness.execution_initialization import initialize_execution
    from harness.execution_logs import append_log
    from harness.execution_store import get_execution, update_owned
    from harness.execution_worker import worker_lock

    conn = controller.conn
    execution = get_execution(conn, execution_id)
    if execution_mode(execution) != IN_SESSION:
        raise ExecutionConflict(mode_conflict(NATIVE))
    if execution["status"] in TERMINAL:
        return {
            "status": execution["status"],
            "mode": IN_SESSION,
            "continuation": continuation(conn, execution),
        }
    # Non-blocking: a concurrent start or refresh holds the same lock a native worker would.
    with worker_lock(execution):
        token = _claim(conn, execution_id, epoch)
        execution = get_execution(conn, execution_id)
        first = _initialized_run(conn, execution) is None
        try:
            envelope = require_execution_authority(controller, execution_id, operation="launch")
            identity = initialize_execution(
                controller, execution, _package(execution, envelope), envelope
            )
        except (OSError, ValueError, LookupError, subprocess.SubprocessError) as error:
            from harness.execution_logs import redact

            message = "in-session AL initialization refused: " + redact(str(error))[-4096:]
            update_owned(conn, execution_id, token, status="Unavailable", error=message)
            append_log(conn, execution_id, "worker", message)
            return {"status": "Unavailable", "mode": IN_SESSION, "error": message}
        diagnostic = None
        try:
            _follow(controller, execution_id, token)
        except (OSError, ValueError, LookupError, subprocess.SubprocessError) as error:
            from harness.execution_logs import redact

            diagnostic = "in-session refresh failed: " + redact(str(error))[-1024:]
        if first:
            controller.workspace(execution["task_id"]).record_event(
                "execution.in_session",
                {
                    "execution_id": execution_id,
                    "al_session_id": execution["al_session_id"],
                    "al_run_id": identity["al_run_id"],
                    "epoch_id": execution["epoch_id"],
                },
            )
    current = get_execution(conn, execution_id)
    return {
        "status": current["status"],
        "mode": IN_SESSION,
        "continuation": continuation(conn, current),
        **({"refresh_error": diagnostic} if diagnostic else {}),
    }


def start_in_session(
    controller, task_id, *, host="claude", specs=None, expected_approval_binding=None, epoch=None
):
    """Reserve in-session (no native child), initialize AL once, print the continuation."""
    from harness.execution import start_execution
    from harness.execution_projection import execution_view

    reserved = start_execution(
        controller,
        task_id,
        host=host,
        specs=specs,
        launch=False,
        mode=IN_SESSION,
        expected_approval_binding=expected_approval_binding,
    )
    execution_id = reserved["execution"]["id"]
    launch = initialize_in_session(controller, execution_id, epoch=epoch)
    return {
        "created": reserved["created"],
        "execution": execution_view(controller.conn, execution_id),
        "launch": launch,
        "continuation": launch.get("continuation"),
    }


def _follow(controller, execution_id, token):
    """Replay the AL outbox, deliver saved decisions, then mirror the run's RUNNING/stopped."""
    from harness.execution_decisions import deliver_pending
    from harness.execution_handoff import read_handoff
    from harness.execution_hosts import al_source
    from harness.execution_store import get_execution, pending_deliveries, update_owned
    from harness.execution_worker import dispatch_pending, replay_source

    conn = controller.conn

    def replay():
        for _ in range(_REPLAY_ROUNDS):
            if replay_source(conn, execution_id, token):
                return

    replay()
    deliver_pending(controller, execution_id)
    if pending_deliveries(conn, execution_id):
        execution = get_execution(conn, execution_id)
        envelope = read_handoff(execution["handoff_path"], execution["handoff_hash"])
        dispatch_pending(controller, execution_id, _package(execution, envelope))
        replay()
    execution = get_execution(conn, execution_id)
    if execution["status"] in TERMINAL:
        return
    envelope = read_handoff(execution["handoff_path"], execution["handoff_hash"])
    source = al_source(execution, envelope)
    if not source.is_file():
        return
    state = json.loads(source.read_bytes())
    status = state.get("status")
    if status == "RUNNING":
        if execution["status"] != "Running" or execution["error"]:
            update_owned(conn, execution_id, token, status="Running", error=None)
    elif status == "CLOSED_BY_OVERRIDE":  # the developer's last-resort exit: final, not verified
        from harness.execution_projection import override_close_error

        error = override_close_error(state.get("stop_reason"))
        update_owned(conn, execution_id, token, status="Failed", error=error)
    elif isinstance(status, str) and status != "APPROVED":
        reason = state.get("stop_reason")
        error = f"AL run stopped with {status}" + (f": {reason}" if reason else "")
        if execution["status"] != "Interrupted" or execution["error"] != error:
            update_owned(conn, execution_id, token, status="Interrupted", error=error)


def refresh_in_session(controller, execution_id):
    """Bring an in-session execution's status up to its AL run; returns a diagnostic or None.

    A native execution, a terminal one or an uninitialized reservation is left unchanged."""
    from harness.execution_store import get_execution
    from harness.execution_worker import WorkerOwnedConflict, worker_lock

    conn = controller.conn
    execution = get_execution(conn, execution_id)
    token = execution["worker_token"]
    if (
        execution_mode(execution, strict=False) != IN_SESSION
        or execution["status"] in TERMINAL
        or not (token and token.startswith(TOKEN_PREFIX))
    ):
        return None
    try:
        with worker_lock(execution):
            _follow(controller, execution_id, token)
    except WorkerOwnedConflict:
        return "another Harness command is refreshing this execution; retry shortly"
    except (OSError, ValueError, LookupError, subprocess.SubprocessError) as error:
        from harness.execution_logs import redact

        return "in-session refresh failed: " + redact(str(error))[-1024:]
    return None
