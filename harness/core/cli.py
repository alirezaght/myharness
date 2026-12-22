"""Harness command line: `intake` (prompt hook), `record`, `run`, `wait`, `watch`, `view`,
`amend`, `status`, `context`, `stats`.

`run` starts the task in a detached worker (its own process group, logging to the task folder)
and waits for it up to `--wait` seconds, so a run is never cut short by the caller's own command
time limit. While it waits it prints the run's progress lines as they arrive (#318). When the
wait ends first it says so; `harness wait <task>` keeps waiting. `harness watch` shows the live
step list in a terminal; `harness view` prints the address of the same run as a live local page
(Progress, Diagram, Summary) for a browser pane.
"""

import argparse
import errno
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

from . import diagram, evolve, hosts, progress, rollup
from .executor import ROUNDS, Run, compact, continuing
from .stops import Stop
from .store import Store, git_dir, repository_of, task_index

# `/harness`, `/myharness:harness` (Claude/Gemini/Antigravity) and `$harness` (Codex).
ENTRY = re.compile(r"^\s*[/$](?:myharness:)?harness(?:\s+|$)(.*)\Z", re.DOTALL)


def _session():
    return (
        os.environ.get("ANTIGRAVITY_CONVERSATION_ID")
        or os.environ.get("CODEX_THREAD_ID")
        or os.environ.get("CLAUDE_CODE_SESSION_ID")
    )


def intake(stdin, plain=False, antigravity=False):
    """Prompt hook: record a `/harness <request>` prompt as a task, byte for byte.

    Supports Claude Code (`UserPromptSubmit`), Codex (`--plain`), and Antigravity (`--antigravity`
    or auto-detected `PreInvocation` camelCase payloads with `lastUserInput`, #320).
    """
    try:
        event = json.loads(stdin)
        is_agy = antigravity or ("lastUserInput" in event and "prompt" not in event)
        raw_prompt = (event.get("lastUserInput") if is_agy else event.get("prompt")) or ""
        match = ENTRY.match(raw_prompt)
        if not match or not match[1].strip():
            if is_agy:
                print(json.dumps({}))
            return 0
        cwd = event.get("cwd") or (event.get("workspacePaths") or ["."])[0]
        session = event.get("conversationId") if is_agy else event.get("session_id")
        if not session:
            session = _session()
        store = Store(cwd)
        task = store.create(match[1].strip(), session=session)
        note = f"Harness recorded this request as task {task}."
        if is_agy:
            print(
                json.dumps(
                    {
                        "injectSteps": [
                            {"systemMessage": {"systemMessage": note}},
                        ]
                    }
                )
            )
        elif plain:  # Codex adds a hook's plain standard output to the context
            print(note)
            root = os.environ.get("MYHARNESS_PLUGIN_ROOT")
            if root:
                # The desktop skill catalog can omit the plugin component of the cache path.
                print(f"Harness skill: {Path(root) / 'codex-skills/harness/SKILL.md'}")
                print(f"Harness launcher: {Path(root) / 'scripts/harness'}")
        else:
            print(
                json.dumps(
                    {
                        "hookSpecificOutput": {
                            "hookEventName": "UserPromptSubmit",
                            "additionalContext": note,
                        }
                    }
                )
            )
    except Exception as exc:  # noqa: BLE001 - the developer's prompt must go through regardless
        print(f"harness intake skipped: {exc}", file=sys.stderr)
    return 0


FINAL = ("approved", "needs_attention", "stopped", "amended")
DECIDED = ("approved", "needs_attention")
WAIT = 540  # under the 10-minute limit of an agent's shell command
EXIT = {"approved": 0, "needs_attention": 2, "stopped": 3}
QUIET = 60  # seconds without a progress line before `run` says the stage is still working
# Printed under a result that left findings or a failed check open (#378).
NEXT = (
    "next: accept the change as it is, continue (`harness run {task} --continue` sends what is "
    "open to the same writer for one more round), or clarify (`harness amend {task}`) and rerun"
)
_children = set()  # (task, pid) until the launching process reaps its own child


class WorkerUnknown(Exception):
    """A restricted process cannot establish whether the worker is still running."""


def _alive(pid):
    if pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, ValueError, OverflowError):
        return False
    except OSError as error:
        raise WorkerUnknown from error
    return True


def is_worker(pid, task=None):
    """Whether `pid` is a live Harness worker (for `task`, if given). A pid alone is not enough:
    a stale pid file may name a process that reused the number."""
    if (task, pid) in _children:
        return True
    if not _alive(pid):
        return False
    try:
        lookup = subprocess.run(
            ["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise WorkerUnknown from error
    command = lookup.stdout.strip()
    if lookup.returncode or not command:
        if not _alive(pid):
            return False
        raise WorkerUnknown
    return "harness.core run" in command and (task is None or f" {task} " in f"{command} ")


def _worker(store, task):
    import fcntl

    folder = store.folder(task)
    status = store.get(task)["status"]
    if status not in ("queued", "running"):
        return None
    try:
        if status == "running":
            # Shared locks need only read access. Never create or truncate a
            # worker's files just to check liveness in a restricted worktree.
            with (folder / "worker.lock").open("rb") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
                except BlockingIOError:
                    return True
            return None
        pid = int((folder / "worker.pid").read_text())
    except (FileNotFoundError, ValueError):
        return None
    except OSError as error:
        raise WorkerUnknown from error
    return pid if is_worker(pid, task) else None


def _wait_launcher_hint(as_json):
    if as_json or not os.environ.get("MYHARNESS_PLUGIN_ROOT"):
        return ""
    return (
        "\nIf the launcher path is missing, find `scripts/harness` in the current myharness "
        "plugin installation and retry the same wait from the original checkout with the "
        "original launch permissions."
    )


def _restricted_wait(task, seconds, plugin_wait=False, as_json=False):
    flags = " --plugin-wait" if plugin_wait else ""
    if as_json:
        flags += " --json"
    target = f" {task}" if task else ""
    print(
        f"Cannot verify worker status with current permissions. Retry "
        f"`harness wait{target} --wait {seconds}{flags}` with the same permissions used to "
        f"launch the worker. Do not start a new run.{_wait_launcher_hint(as_json)}",
        file=sys.stderr,
    )
    return 3


def _report(result, as_json, store):
    if result["status"] == "stopped":
        stop = result["stop"]
        print(f"harness stopped ({stop['kind']}): {stop['code']}: {stop['detail']}")
        print(stop["remedy"], file=sys.stderr)
    else:
        print(json.dumps(result, indent=2) if as_json else compact(result))
        if not as_json and continuing(store, result["task"], result)[0]:
            print(NEXT.format(task=result["task"]))
    if result.get("receipt_unavailable"):
        print(f"Result file unavailable. Use `harness status {result['task']}`.")
    else:
        print(f"details: {store.folder(result['task']) / 'result.json'}")
    if result.get("pending_message"):
        print(result["pending_message"], file=sys.stderr)
    return EXIT[result["status"]]


class _Printer:
    """Prints the run's new progress lines, flushed, so a client that streams command output
    shows them live; after QUIET seconds without one, says which stage is still working."""

    def __init__(self, folder, offset):
        self.folder, self.offset = folder, offset
        self.heard, self.t, self.stage = time.time(), 0, None
        # A later wait starts mid-log: the stage still running was printed by the one before.
        for record in progress.read(folder)[0] if offset else []:
            self.t = record.get("t", self.t)  # the quiet note counts from the run's start
            if record.get("kind") == "stage":
                self.stage = record["text"]

    def drain(self):
        records, self.offset, restarted = progress.read(self.folder, self.offset)
        if restarted:
            self.stage = None
        for record in records:
            print(progress.line(record), flush=True)
            self.heard, self.t = time.time(), record.get("t", self.t)
            if record.get("kind") == "stage":
                self.stage = record["text"]
        if not records and self.stage and time.time() - self.heard >= QUIET:
            self.t += time.time() - self.heard
            self.heard = time.time()
            print(f"{progress.clock(self.t)} … still working: {self.stage}", flush=True)
        try:
            (self.folder / progress.SEEN).write_text(str(self.offset))
        except OSError:
            pass


def _seen(folder):
    try:
        return int((folder / progress.SEEN).read_text())
    except (OSError, ValueError):
        return 0


def announce(task, folder):
    """Say where this task's step list is, for a client that draws it while `run` or `wait` runs
    (the Claude Code plugin's progress card): `live/<task>.json` and `live/latest.json` in
    Harness's state folder. Never fails the wait."""
    live = task_index().parent / "live"
    note = json.dumps(dict(task=task, view=str(folder / progress.VIEW), at=time.time()))
    try:
        live.mkdir(parents=True, exist_ok=True)
        for name in (f"{task}.json", "latest.json"):
            tmp = live / f".{name}.{os.getpid()}"
            tmp.write_text(note)
            tmp.replace(live / name)
    except OSError:
        pass


def wait_for(store, task, seconds, as_json=False, offset=None, plugin_wait=False):
    """Wait for the task's result, printing its progress lines from `offset` (default: where the
    last wait stopped) as they arrive."""
    deadline = time.monotonic() + seconds
    folder = store.folder(task)
    announce(task, folder)
    printer = _Printer(folder, _seen(folder) if offset is None else offset)
    while True:
        row = store.get(task)
        if row["status"] in FINAL and row["result"]:
            printer.drain()
            return _report(json.loads(row["result"]), as_json, store)
        printer.drain()
        previous_status = row["status"]
        unknown = False
        try:
            worker = _worker(store, task)
        except WorkerUnknown:
            worker, unknown = None, True
        if not worker:
            row = store.get(task)  # it may have finished since the status was read
            if row["status"] in FINAL and row["result"]:
                printer.drain()
                return _report(json.loads(row["result"]), as_json, store)
            if previous_status == "queued" and row["status"] == "running":
                continue  # the worker acquired its lock during the process lookup
            if unknown:
                return _restricted_wait(task, seconds, plugin_wait, as_json)
            log = store.folder(task) / "worker.log"
            print(f"task {task}: not running and no result; see {log}", file=sys.stderr)
            return 3
        if time.monotonic() >= deadline:
            pending = plugin_wait and not as_json
            suffix = " --plugin-wait" if pending else ""
            last = printer.stage
            if not last:
                stages = store.events(task)
                last = stages[-1]["stage"] if stages else "starting"
            print(
                f"task {task}: still running (last stage: {last}); run "
                f"`harness wait {task} --wait {seconds}{suffix}` the same way to keep waiting"
                f"{_wait_launcher_hint(as_json)}"
            )
            return 0 if pending else 4
        time.sleep(1.0)


def watch(store, task, interval=1.0):
    """Show the run's live step list until the task is final: redrawn in a terminal, one line per
    event otherwise. A task not started yet is waited for."""
    folder = store.folder(task)
    tty = sys.stdout.isatty()
    records, offset, idle = [], 0, 0
    try:
        while True:
            row = store.get(task)
            final = row["status"] in FINAL and bool(row["result"])
            new, offset, restarted = progress.read(folder, offset)
            if restarted:
                records = []
            records += new
            if tty:
                try:  # the time since the last line, from the log's last write
                    quiet = time.time() - (folder / progress.LOG).stat().st_mtime
                except OSError:
                    quiet = 0
                now = None if final or not records else records[-1]["t"] + quiet
                try:
                    view_meta = json.loads((folder / progress.VIEW).read_text()).get("meta")
                except (OSError, ValueError):
                    view_meta = None
                lines = progress.render_box(
                    task,
                    records,
                    now,
                    diagram_data=diagram.read(folder),
                    meta=view_meta,
                    color=not os.environ.get("NO_COLOR"),
                    waiting=row["status"] if not records and not final else None,
                    spec=row.get("spec"),
                    result=json.loads(row["result"]) if final else None,
                )
                print("\x1b[H\x1b[2J" + "\n".join(lines), flush=True)
            else:
                for record in new:
                    print(progress.line(record), flush=True)
            if final:
                result = json.loads(row["result"])
                status = result["status"]
                if not tty:
                    print(f"task {task}: {status.upper()}", flush=True)
                if result.get("pending_message"):
                    print(result["pending_message"], file=sys.stderr)
                return EXIT[status]
            running = row["status"] in ("queued", "running")
            idle = idle + 1 if running and not _worker(store, task) else 0
            if idle >= 3:  # three looks, so a worker that is just starting is not mistaken
                print(f"task {task}: not running and no result; see {folder / 'worker.log'}")
                return 3
            time.sleep(interval)
    except WorkerUnknown:
        return _restricted_wait(task, WAIT)
    except KeyboardInterrupt:
        return 130


def start_worker(store, task, repo, args):
    """Start the run in its own process group, unless one is already running for the task.
    Whether it started one."""
    import fcntl

    with (store.folder(task) / "start.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if _worker(store, task):
            return False
        row = store.get(task)
        result = json.loads(row["result"]) if row["result"] else None
        if getattr(args, "continued", False):
            if not continuing(store, task, result)[0]:
                return False
        elif row["status"] in DECIDED and result and not result.get("pending_revision"):
            return False
        _notice_reviewer(task, repo, args)
        return _launch(store, task, repo, args)


def _notice_reviewer(task, repo, args):
    adapter, executable = hosts.reviewer_target(
        args.host,
        args.executable,
        getattr(args, "reviewer_host", None),
        getattr(args, "reviewer_executable", None),
    )
    if detail := adapter.review_limitation(repo, executable):
        remedy = f"For review, set --reviewer-executable to a usable {adapter.name} CLI."
        print(
            f"harness: review unavailable for task {task}. {detail} "
            f"Writing and checks will continue. {remedy}",
            file=sys.stderr,
            flush=True,
        )


def _launch(store, task, repo, args):
    folder = store.folder(task)
    for name in (progress.LOG, progress.SEEN, progress.VIEW):  # the new run's starts empty
        (folder / name).unlink(missing_ok=True)
    store.set_status(task, "queued")
    argv = [sys.executable, "-m", "harness.core", "run", task, "--foreground"]
    argv += ["--repository", str(repo), "--host", args.host, "--rounds", str(args.rounds)]
    for flag, value in (
        ("--reviewer-effort", args.reviewer_effort),
        ("--intake", getattr(args, "intake", None)),
        ("--executable", args.executable),
        ("--reviewer-host", getattr(args, "reviewer_host", None)),
        ("--reviewer-executable", getattr(args, "reviewer_executable", None)),
        ("--writer-model", args.writer_model),
        ("--writer-effort", getattr(args, "writer_effort", None)),
        ("--reviewer-model", args.reviewer_model),
    ):
        if value:
            argv += [flag, value]
    argv += ["--no-context"] * bool(args.no_context) + ["--verbose"] * bool(args.verbose)
    argv += ["--mutants"] * bool(args.mutants)
    argv += ["--docker"] * bool(getattr(args, "docker", False))
    argv += ["--continue"] * bool(getattr(args, "continued", False))
    with (folder / "worker.log").open("w") as log:
        proc = subprocess.Popen(
            argv,
            cwd=repo,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=log,
            start_new_session=True,
        )
    (folder / "worker.pid").write_text(str(proc.pid))
    # The launcher knows its own child even when a sandbox denies process
    # inspection before the worker can acquire its lock.
    child = (task, proc.pid)
    _children.add(child)

    def reap():
        try:
            proc.wait()
        finally:
            _children.discard(child)

    threading.Thread(target=reap, daemon=True).start()
    return True


def _version(text):
    """A `--from-version` or `--before-version` value: dotted numbers, as the receipts hold them."""
    value = text.strip()
    if not re.fullmatch(r"[vV]?\d+(\.\d+)*", value, re.ASCII) or not rollup.version_key(value):
        raise argparse.ArgumentTypeError(f"not a version such as 0.5.44: {text[:40]}")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(prog="harness", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("intake", help="Prompt hook (reads the hook event on stdin)")
    i.add_argument("--plain", action="store_true", help="print the note as plain text (Codex)")
    i.add_argument(
        "--antigravity",
        action="store_true",
        help="emit Antigravity PreInvocation injectSteps JSON",
    )
    n = sub.add_parser("record", help="record the request on stdin as a task and print its id")
    n.add_argument("--repository", type=Path)
    r = sub.add_parser("run", help="execute a recorded task and print one compact result")
    r.add_argument("task", nargs="?", help="task id (default: the latest task)")
    r.add_argument("--spec-file", type=Path, help="record this request as a new task first")
    r.add_argument("--repository", type=Path, help="default: the task's own repository, else here")
    r.add_argument(
        "--host",
        choices=hosts.SUPPORTED_HOSTS,
        help="default: claude; with --continue, the host of the run it continues",
    )
    r.add_argument(
        "--reviewer-host",
        choices=hosts.SUPPORTED_HOSTS,
        help="host CLI for the reviewer (default: same as --host)",
    )
    r.add_argument("--executable")
    r.add_argument("--reviewer-executable")
    r.add_argument("--writer-model")
    r.add_argument("--writer-effort")
    r.add_argument("--reviewer-model")
    r.add_argument("--reviewer-effort")
    r.add_argument("--rounds", type=int, default=ROUNDS)
    r.add_argument(
        "--docker",
        action="store_true",
        help="let the writer and the test command reach the local Docker daemon (tests that "
        "start containers); off by default, as Docker can mount any of your files",
    )
    r.add_argument("--json", action="store_true", help="print the full result")
    r.add_argument("--verbose", action="store_true", help="progress on stderr")
    r.add_argument(
        "--no-context", action="store_true", help="run without the context graph (ablation)"
    )
    r.add_argument(
        "--mutants", action="store_true", help="also run diff-targeted mutants on the tests"
    )
    r.add_argument(
        "--continue",
        dest="continued",
        action="store_true",
        help="one more round on a finished task: its writer's thread gets what the result left "
        "open (open findings, a failed check)",
    )
    r.add_argument("--wait", type=int, default=WAIT, help="seconds to wait for the result")
    r.add_argument("--foreground", action="store_true", help="run in this process (the worker)")
    w = sub.add_parser("wait", help="keep waiting for a running task's result")
    w.add_argument("task", nargs="?")
    w.add_argument("--repository", type=Path)
    w.add_argument("--wait", type=int, default=WAIT)
    w.add_argument("--json", action="store_true")
    for command in (r, w):
        command.add_argument(
            "--plugin-wait",
            action="store_true",
            help="report still running as a successful poll in text mode (default exit 4)",
        )
    r.add_argument(
        "--intake",
        choices=("clear", "answered", "assumed"),
        help="host-reported outcome of the specification gap check",
    )
    v = sub.add_parser("watch", help="show a task's live step list until it is final")
    v.add_argument("task", nargs="?", help="task id (default: the latest task)")
    v.add_argument("--repository", type=Path)
    lv = sub.add_parser("view", help="print the address of a live page for a browser pane")
    lv.add_argument("task", nargs="?", help="task id (default: the next or current run)")
    a = sub.add_parser("amend", help="append clarified answers (stdin) to a task's request")
    a.add_argument("task", nargs="?")
    a.add_argument("--repository", type=Path)
    s = sub.add_parser("status", help="print a task's result")
    s.add_argument("task", nargs="?")
    s.add_argument("--repository", type=Path)
    c = sub.add_parser("context", help="print the context packet a writer would get")
    c.add_argument("task", nargs="?", help="task id (default: the request on stdin)")
    c.add_argument("--repository", type=Path)
    d = sub.add_parser("diagram", help="show How it works, cases and verification")
    d.add_argument("task", nargs="?", help="task id (default: the latest task)")
    d.add_argument("--repository", type=Path)
    d.add_argument("--mermaid", action="store_true", help="export the static file graph as Mermaid")
    d.add_argument("--json", action="store_true", help="output structured diagram JSON")
    d.add_argument("--flow", action="store_true", help="print the file-level flow instead")
    ev = sub.add_parser(
        "evolve", help="mine recurring findings & noisy checks and propose verified rules (#314)"
    )
    ev.add_argument("--repository", type=Path)
    ev.add_argument(
        "--report",
        action="store_true",
        help="show outcomes, candidates and learned rules to look at again (default)",
    )
    ev.add_argument(
        "--propose",
        action="store_true",
        help="validate on tasks held out of mining & record proposals",
    )
    ev.add_argument(
        "--branch", action="store_true", help="also create review branch(es) for repo proposals"
    )
    ev.add_argument("--reject", metavar="ID", help="permanently reject a proposal id")
    ev.add_argument("--scope", choices=("all", "repo", "core"), default="all")
    ev.add_argument("--cross-repo", action="store_true", help="aggregate across all indexed repos")
    ev.add_argument("--min-promote", type=int, default=evolve.DEFAULT_MIN_PROMOTE)
    ev.add_argument("--min-demote", type=int, default=evolve.DEFAULT_MIN_DEMOTE)
    ev.add_argument("--max-agreement", type=float, default=evolve.DEFAULT_MAX_AGREEMENT)
    ev.add_argument("--json", action="store_true")
    st = sub.add_parser("stats", help="roll up the recorded runs: codes, counts and rates")
    st.add_argument("--repository", type=Path)
    st.add_argument("--all", action="store_true", help="every repository in the task index")
    st.add_argument("--since", type=int, metavar="DAYS", help="only tasks of the last DAYS days")
    st.add_argument(
        "--from-version",
        metavar="X.Y.Z",
        type=_version,
        help="only runs of that harness version and newer",
    )
    st.add_argument(
        "--before-version",
        metavar="X.Y.Z",
        type=_version,
        help="only runs older than that harness version, and those that name none",
    )
    st.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if args.cmd == "intake":
        return intake(sys.stdin.read(), args.plain, args.antigravity)
    if args.cmd == "run" and args.continued and args.spec_file:
        parser.error("--continue continues a recorded task; a new request has nothing to continue")
    if args.cmd == "run" and args.docker:
        os.environ[hosts.DOCKER_OPT_IN] = "1"  # read by `hosts.agent_env` for the agents and tests
    if args.cmd == "view":  # needs no repository: the page finds the run through its live note
        from . import viewer, widget

        if args.task and not widget.TASK.fullmatch(args.task):
            print(f"harness: not a task id: {args.task[:40]}", file=sys.stderr)
            return 2
        url = viewer.address(args.task)
        if not url:
            print("harness: the live view did not start; use `harness watch`", file=sys.stderr)
            return 3
        print(f"live view: {url}")
        return 0
    task_id = getattr(args, "task", None)
    reading = args.cmd in ("wait", "watch", "status", "diagram", "stats")
    try:
        # A recorded task runs in the repository it was recorded in, wherever this was started.
        where = (args.repository or (task_id and repository_of(task_id)) or Path.cwd()).resolve()
        if args.cmd == "stats":
            if (
                args.from_version
                and args.before_version
                and rollup.version_key(args.from_version) >= rollup.version_key(args.before_version)
            ):
                print(
                    f"harness: no version is both {args.from_version} or newer and older than "
                    f"{args.before_version}",
                    file=sys.stderr,
                )
                return 2
            report = rollup.collect(
                where, args.all, args.since, args.from_version, args.before_version
            )
            print(json.dumps(report) if args.json else rollup.text(report))
            return 0
        store = Store(where, read_only=reading)
        repo = store.repo  # always the top level: a run started in a subdirectory sees it all
        if args.cmd == "record":
            # What the prompt hook does for a typed `/harness <request>`, for a request that
            # reached the skill another way (#335): the task id is known before the run starts.
            request = sys.stdin.read().strip()
            if not request:
                raise Stop("unknown_task", "no request on stdin")
            task = store.create(request, _session())
            print(f"Harness recorded this request as task {task}.")
            return 0
        if args.cmd == "amend":
            task = args.task or store.latest()
            if not task:
                raise Stop("unknown_task", "no recorded request")
            store.amend(task, sys.stdin.read())
            print(f"task {task}: request updated")
            return 0
        if args.cmd == "wait":
            task = args.task or store.latest()
            if not task:
                raise Stop("unknown_task", "no tasks yet")
            return wait_for(store, task, args.wait, args.json, plugin_wait=args.plugin_wait)
        if args.cmd == "watch":
            task = args.task or store.latest()
            if not task:
                raise Stop("unknown_task", "no tasks yet")
            return watch(store, task)
        if args.cmd == "status":
            task = args.task or store.latest()
            if not task:
                raise Stop("unknown_task", "no tasks yet")
            row = store.get(task)
            print(row["result"] or json.dumps(dict(task=task, status=row["status"])))
            return 0
        if args.cmd == "context":
            from . import context
            from .capture import head

            request = store.get(args.task)["spec"] if args.task else sys.stdin.read()
            text, stats = context.writer_packet(store, repo, head(repo), request, args.task)
            print(text or "(no related context found)")
            print(json.dumps(stats), file=sys.stderr)
            return 0
        if args.cmd == "diagram":
            task = args.task or store.latest()
            if not task:
                raise Stop("unknown_task", "no tasks yet")
            folder = store.folder(task)
            row = store.get(task)
            res = json.loads(row["result"]) if row.get("result") and row["status"] in FINAL else {}
            data = diagram.read(folder)
            identity = {key: (res or row).get(key) for key in ("attempt", "revision")}
            identity.update(
                task=task, commit=res.get("commit"), round=res.get("round", res.get("rounds"))
            )
            if not res:
                try:
                    view = json.loads((folder / progress.VIEW).read_text())
                    if diagram.matches_attempt({"attempt": identity["attempt"]}, view.get("meta")):
                        identity["revision"] = (view.get("meta") or {}).get(
                            "revision", identity["revision"]
                        )
                        identity["round"] = view.get("round")
                except (OSError, ValueError, AttributeError):
                    pass
            if data is None or not diagram.matches_capture(identity, data):
                commit = identity.pop("commit")
                data = diagram.build(
                    repo,
                    identity=identity,
                    base=res.get("base"),
                    commit=commit,
                    changed=res.get("files"),
                    analysis=res.get("root_cause") or res.get("analysis") or "",
                    tests=res.get("tests"),
                    findings=res.get("open_findings", res.get("findings")),
                    stage="verified" if res else "live",
                )
            data["solution"] = diagram.solution(data, res or None)
            if args.json:
                data["flow"] = data["solution"]["flow"]
                print(json.dumps(data, indent=2))
            elif args.mermaid:
                print(data.get("mermaid") or "")
            elif args.flow:
                print("\n".join(data.get("ascii") or ["(no modified files yet)"]))
            else:
                lines = diagram.solution_lines(data["solution"])
                width = max(20, shutil.get_terminal_size().columns)
                lines = [textwrap.fill(line, width, subsequent_indent="  ") for line in lines]
                print("\n".join(lines))
            return 0
        if args.cmd == "evolve":
            if args.reject:
                rec = evolve.reject(store, args.reject)
                print(json.dumps(rec, indent=2) if args.json else f"rejected {rec['id']}")
                return 0
            report = evolve.mine(
                store,
                repo,
                cross_repo=args.cross_repo,
                min_promote=args.min_promote,
                min_demote=args.min_demote,
                max_agreement=args.max_agreement,
                scope=args.scope,
            )
            proposals = None
            if args.propose:
                proposals = evolve.propose(store, repo, report, create_branch=args.branch)
            if args.json:
                payload = dict(report, proposals=proposals) if proposals is not None else report
                print(json.dumps(payload, indent=2))
            else:
                print(evolve.format_report(report))
                if proposals is not None:
                    for item in proposals:
                        print(evolve.format_proposal(item))
            return 0
        spec_text = None
        if args.spec_file:
            spec_text = (
                sys.stdin.read() if str(args.spec_file) == "-" else args.spec_file.read_text()
            )
        task = (
            store.create(spec_text, _session()) if args.spec_file else (args.task or store.latest())
        )
        if not task:
            raise Stop("unknown_task", "no recorded request")
        row = store.get(task)
        latest = json.loads(row["result"]) if row["result"] else None
        if args.continued:
            # Only a finished run that left something open is continued (#378). Anything else is
            # said and left as it is; a run still going is waited for, as without the flag.
            receipt, _, reason = continuing(store, task, latest)
            args.host = args.host or (receipt or {}).get("host")
            if not receipt and (args.foreground or not _worker(store, task)):
                print(f"task {task}: nothing to continue ({reason})", file=sys.stderr)
                return _report(latest, args.json, store) if latest else 3
        elif (
            not args.foreground
            and row["status"] in DECIDED
            and latest
            and not latest.get("pending_revision")
        ):
            # Running a finished task again would overwrite its record; give the record instead.
            # A stopped task (a signed-out host, a failed writer) simply runs again.
            print(
                f"task {task} already finished; `harness amend {task}` with new answers runs "
                "it again",
                file=sys.stderr,
            )
            return _report(latest, args.json, store)
        args.host = args.host or "claude"
        if not args.foreground:
            started = start_worker(store, task, repo, args)
            return wait_for(
                store,
                task,
                args.wait,
                args.json,
                offset=0 if started else None,
                plugin_wait=args.plugin_wait,
            )
        _notice_reviewer(task, repo, args)
        announce(task, store.folder(task))
        run = Run(
            store,
            task,
            repo,
            args.host,
            args.executable,
            args.writer_model,
            args.reviewer_model,
            args.reviewer_effort,
            args.rounds,
            log=(lambda m: print(m, file=sys.stderr)) if args.verbose else (lambda m: None),
            use_context=not args.no_context,
            use_mutants=args.mutants,
            reviewer_host=args.reviewer_host,
            reviewer_executable=args.reviewer_executable,
            writer_effort=args.writer_effort,
            intake=args.intake,
            continued=args.continued,
        )
        try:
            result = run.execute()  # records a stopped result itself before raising
        finally:
            pid_file = store.folder(task) / "worker.pid"
            try:
                if pid_file.read_text().strip() == str(os.getpid()):
                    pid_file.unlink(missing_ok=True)
            except FileNotFoundError:
                pass  # foreground runs have no launcher pid
        return _report(result, args.json, store)
    except WorkerUnknown:
        return _restricted_wait(task, args.wait, args.plugin_wait, args.json)
    except (sqlite3.Error, OSError) as error:
        if isinstance(error, OSError) and error.errno not in (
            errno.EROFS,
            errno.EPERM,
            errno.EACCES,
        ):
            raise
        if isinstance(error, sqlite3.Error) and (
            getattr(error, "sqlite_errorcode", 0) & 255
        ) not in (
            sqlite3.SQLITE_READONLY,
            sqlite3.SQLITE_PERM,
            sqlite3.SQLITE_AUTH,
            sqlite3.SQLITE_CANTOPEN,
        ):
            raise
        if args.cmd in ("wait", "watch"):
            return _restricted_wait(
                task_id,
                getattr(args, "wait", WAIT),
                getattr(args, "plugin_wait", False),
                getattr(args, "json", False),
            )
        if isinstance(error, OSError):
            # Permission errors can also come from a spec file or a host executable.
            if args.cmd != "record" or not error.filename:
                print(f"Harness cannot access a required path: {error}", file=sys.stderr)
                return 3
            target = error.filename
        else:
            target = git_dir(where) / "myharness" / "state.db"
        access = "read" if reading else "write"
        print(
            f"Harness needs {access} access to the task store at {target}. "
            f"Retry `harness {args.cmd}` with access to that path and its directory.",
            file=sys.stderr,
        )
        return 3
    except Stop as stop:
        print(f"harness stopped ({stop.kind}): {stop}\n{stop.remedy}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
