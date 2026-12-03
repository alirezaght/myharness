#!/usr/bin/env python3
"""AL state store — where the run state lives and how a phase transition is
recorded. Observational only: it reads git, it never changes the tree or index.
"""
import contextlib
import fcntl
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import al_models  # noqa: E402
from al_phases import MAIN_PHASES, PHASE_AGENT  # noqa: E402

def _resolve_repo_root():
    cwd = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd()).resolve()
    import al_retry_control
    controlled=al_retry_control.git(("rev-parse","--show-toplevel"),root=cwd)
    if controlled is not None:return Path(controlled.decode().strip()).resolve()
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=5,
        )
        root = result.stdout.strip()
        if result.returncode == 0 and root:
            return Path(root).resolve()
    except (OSError, subprocess.SubprocessError):
        pass
    return cwd


REPO_ROOT = _resolve_repo_root()
RUNTIME_DIR = Path(os.environ.get("AL_RUNTIME_DIR") or REPO_ROOT / ".claude" / "al-runtime")
_pinned = sys.modules.get("_al_run_pin_context")
if _pinned is not None and _pinned.transaction.get("schema_version") in {2, 3}:
    from installer.runtime_pin_transaction import runtime_directory
    RUNTIME_DIR = runtime_directory(_pinned.transaction)
CURRENT = RUNTIME_DIR / "current"


def _ensure_runtime_dir():
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    ignore = RUNTIME_DIR / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n")
        return
    content = ignore.read_text()
    if "*" in content.splitlines():
        return
    separator = "" if not content or content.endswith("\n") else "\n"
    ignore.write_text(f"{content}{separator}*\n")


def _sanitise(sid):
    from al_schema import valid_id, refuse
    if sid and not valid_id(sid): refuse("invalid session identity")
    return sid


def new_session_id():
    return f"al-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}-{secrets.token_hex(3)}"


def session_id(explicit, allow_new=False):
    """--session wins; else the id `start` recorded in `current`; `start` may mint one."""
    if explicit is not None:
        if not _sanitise(explicit):sys.exit('al_state: invalid explicit session identity')
        return explicit
    from al_native_sessions import active,conversation
    current=active(conversation())
    # Under the managed launcher the run id was minted or resolved for this conversation.
    pinned=sys.modules.get('_al_run_pin_context')
    reserved=pinned.transaction['session_id'] if pinned is not None and pinned.transaction else None
    if current and not allow_new:
        if reserved is not None and current!=reserved:sys.exit('al_state: native conversation pointer differs from the protected run binding')
        return current
    if allow_new:
        return reserved or new_session_id()
    sys.exit("al_state: no session id — pass --session ID, or run `start` first "
             "(.claude/al-runtime/current is missing)")


def write_current(sid,context):
    from al_native_sessions import publish
    _ensure_runtime_dir()
    publish(sid,context)


def clear_current(sid):
    from al_native_sessions import clear
    clear(sid)


def state_path(sid):
    return RUNTIME_DIR / f"{sid}.json"


def load(sid):
    from al_writer_progress import report
    report('state-load', force=True)
    p = state_path(sid)
    if not p.exists():
        sys.exit(f"al_state: no AL run for session {sid} (run `start` first)")
    try:
        st = json.loads(p.read_text())
        from al_schema import validate_state
        validate_state(st)
        from al_new_origin import validate as validate_origin
        validate_origin(st)
        from al_rework_recovery_contract import require_current
        require_current(st)
        if "editorial_history" in st:
            from al_task_editorial import document_binding
            document_binding(st)
        if "publication_authorizations" in st or "publication_records" in st:
            from al_publication import history
            history(st)
        from al_scope import validate_identity
        validate_identity(st)
        return st
    except (ValueError, OSError, KeyError, TypeError) as exc:
        sys.exit("al_state: corrupt state: " + str(exc))


def save(sid, st):
    from al_writer_progress import report
    report('state-save', force=True)
    from al_schema import validate_state
    from al_events import prepare_commit
    _ensure_runtime_dir()
    path = state_path(sid)
    previous = json.loads(path.read_bytes()) if path.exists() else None
    guidance = sys.modules.get("al_recovery_guidance")
    if guidance is not None:
        guidance.verify_commit(previous)
    if any(key in st or key in (previous or {}) for key in ("publication_authorizations", "publication_records")):
        from al_publication import prepare_save as prepare_publication
        prepare_publication(st, previous)
    from al_rework_recovery_contract import prepare_save as prepare_recovery
    prepare_recovery(st, previous)
    from al_agent_exchange import produce
    for entry in st['evidence']['entries']:
        key = 'verification-result:' + entry['id']
        if entry['status'] != 'RUNNING' and entry.get('ended_at') and key not in st.get('agent_contracts', {}):
            produce(st, 'verification-result', entry['id'], entry, status='observed')
    from al_incident_sources import prepare_results
    prepare_results(st, previous)
    prepare_commit(previous, st)
    from al_new_origin import prepare_save
    prepare_save(st, previous)
    validate_state(st)
    st["updated_at"] = time.time()
    fd, tmp = tempfile.mkstemp(dir=RUNTIME_DIR, prefix=f".{sid}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(st, indent=2, allow_nan=False))
            f.flush()
            if os.fstat(f.fileno()).st_size > 16 * 1024 * 1024:
                raise SystemExit("al_state: run state exceeds the protected 16 MiB limit; previous state retained")
            os.fsync(f.fileno())
        os.replace(tmp, path)
        directory = os.open(RUNTIME_DIR, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    report('state-saved', force=True)


LOCK_POLL_SECONDS = 0.2
LOCK_WAIT_REPORT_SECONDS = 15.0


def _lock_holder(path):
    """The holder record a lock owner published; absent/corrupt/stale records are None."""
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(value, dict):
        return None
    pid = value.get('pid')
    if type(pid) is int and pid > 0:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return None
        except OSError:
            pass
    return value


def _publish_holder(path):
    from al_writer_progress import current_command
    record = {'pid': os.getpid(), 'command': current_command(), 'acquired': time.time()}
    try:
        tmp = path.with_name(path.name + f'.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(record))
        os.replace(tmp, path)
    except OSError:
        # The holder record is a diagnostic; failing to publish it never blocks the command.
        pass


def _retire_holder(path):
    try:
        value = json.loads(path.read_text())
        if isinstance(value, dict) and value.get('pid') == os.getpid():
            path.unlink()
    except (OSError, ValueError):
        pass


@contextlib.contextmanager
def locked(sid):
    """Exclusive lock for a load-modify-save that may race a long-running
    `evidence run` in another process.

    A blocked command says so, naming the command that holds the lock, instead of
    waiting silently; the holder record is published only while the lock is held."""
    from al_writer_progress import report, lock_wait
    report('state-lock', force=True)
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    holder = RUNTIME_DIR / f".{sid}.lock.holder"
    with open(RUNTIME_DIR / f".{sid}.lock", "w") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            started = time.monotonic()
            lock_wait(_lock_holder(holder), 0.0)
            reported = started
            while True:
                time.sleep(LOCK_POLL_SECONDS)
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    now = time.monotonic()
                    if now - reported >= LOCK_WAIT_REPORT_SECONDS:
                        reported = now
                        lock_wait(_lock_holder(holder), now - started)
        _publish_holder(holder)
        try:
            report('state-locked', force=True)
            yield
        finally:
            _retire_holder(holder)
            fcntl.flock(fh, fcntl.LOCK_UN)


def git(*args):
    from al_scope import git_bytes
    return git_bytes(*args).decode(errors="replace")


def set_phase(st, phase, agents=None, mode=None):
    if phase=='PLAN_CONFLICT' and st['phase']!=phase:
        from al_conflicts import enter
        enter(st)
    now = time.time()
    prev = st.get("phase")
    if prev and prev in st["phase_timings"] and st["phase_timings"][prev].get("ended") is None:
        st["phase_timings"][prev]["ended"] = now
    skipped = st.get("skipped_phases") or []
    from al_transitions import COMPLETION_EDGES
    occurrences = st.setdefault('phase_occurrences', [])
    complete = bool(occurrences and occurrences[-1]['ended'] is None and phase in COMPLETION_EDGES.get(prev, set()))
    if complete and prev not in st['completed_phases']:
        st['completed_phases'].append(prev)
    if occurrences and occurrences[-1]['ended'] is None:
        occurrences[-1].update(ended=now, completed=complete)
    occurrences.append({'phase': phase, 'started': now, 'ended': None, 'completed': False})
    st["phase"] = phase
    st["phase_timings"].setdefault(phase, {"started": now, "ended": None})
    if st["phase_timings"][phase].get("ended") is not None:  # re-entered phase (loop)
        st["phase_timings"][phase] = {"started": now, "ended": None}
    agents = agents or ([PHASE_AGENT[phase]] if phase in PHASE_AGENT else [])
    st["agents"] = agents
    st["handoffs"] = (st.get("handoffs") or 0) + len([r for r in agents if r in al_models.POLICY])
    ran = st.setdefault("roles_run", [])
    for role in agents:
        if role in al_models.POLICY and role not in ran:
            ran.append(role)
    if mode:
        st.setdefault("exec_mode", {})[phase] = mode
    refresh_active(st)
    st["pending_phases"] = [p for p in MAIN_PHASES
                            if p not in st["completed_phases"] and p not in skipped]


def refresh_active(st):
    """Recompute agent/model/effort for the active role without touching timings."""
    roles = [r for r in st.get("agents", []) if r in al_models.POLICY]
    if not roles:
        st["agent"], st["model"], st["effort"] = "AL", None, None
        return
    slot = al_models.resolve(st, roles[0])
    st["agent"] = al_models.display(roles[0])
    st["model"], st["effort"] = slot["model"], slot["effort"]

