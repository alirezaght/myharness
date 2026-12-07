"""Harness command line: `intake` (prompt hook), `run`, `wait`, `amend`, `status`, `context`.

`run` starts the task in a detached worker (its own process group, logging to the task folder)
and waits for it up to `--wait` seconds, so a run is never cut short by the caller's own command
time limit. When the wait ends first it says so; `harness wait <task>` keeps waiting.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from .executor import ROUNDS, Run, compact
from .stops import Stop
from .store import Store, repository_of

# `/harness`, `/myharness:harness` (Claude) and `$harness`, `$myharness:harness` (Codex).
ENTRY = re.compile(r"^\s*[/$](?:myharness:)?harness(?:\s+|$)(.*)\Z", re.DOTALL)


def intake(stdin, plain=False):
    """UserPromptSubmit hook: record a `/harness <request>` prompt as a task, byte for byte.

    The request never passes through a shell or the model's output; the conversation is told the
    task id. Any other prompt is ignored. A failure here never blocks the developer's prompt.
    """
    try:
        event = json.loads(stdin)
        match = ENTRY.match(event.get("prompt") or "")
        if not match or not match[1].strip():
            return 0
        store = Store(event.get("cwd") or ".")
        task = store.create(match[1].strip(), session=event.get("session_id"))
        note = f"Harness recorded this request as task {task}."
        if plain:  # Codex adds a hook's plain standard output to the context
            print(note)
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


FINAL = ("approved", "needs_attention", "stopped")
DECIDED = ("approved", "needs_attention")
WAIT = 540  # under the 10-minute limit of an agent's shell command
EXIT = {"approved": 0, "needs_attention": 2, "stopped": 3}


def _alive(pid):
    try:
        os.kill(pid, 0)
    except (OSError, ValueError):
        return False
    return True


def is_worker(pid, task=None):
    """Whether `pid` is a live Harness worker (for `task`, if given). A pid alone is not enough:
    a stale pid file may name a process that reused the number."""
    if not _alive(pid):
        return False
    try:
        command = subprocess.run(
            ["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=10
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return True  # cannot tell; assume it is ours rather than start a second run
    return "harness.core run" in command and (task is None or f" {task} " in f"{command} ")


def _worker(store, task):
    try:
        pid = int((store.folder(task) / "worker.pid").read_text())
    except (OSError, ValueError):
        return None
    return pid if is_worker(pid, task) else None


def _report(result, as_json, store):
    if result["status"] == "stopped":
        stop = result["stop"]
        print(f"harness stopped ({stop['kind']}): {stop['code']}: {stop['detail']}")
        print(stop["remedy"], file=sys.stderr)
    else:
        print(json.dumps(result, indent=2) if as_json else compact(result))
    print(f"details: {store.folder(result['task']) / 'result.json'}")
    return EXIT[result["status"]]


def wait_for(store, task, seconds, as_json=False):
    deadline = time.time() + seconds
    while True:
        row = store.get(task)
        if row["status"] in FINAL and row["result"]:
            return _report(json.loads(row["result"]), as_json, store)
        if not _worker(store, task):
            row = store.get(task)  # it may have finished since the status was read
            if row["status"] in FINAL and row["result"]:
                return _report(json.loads(row["result"]), as_json, store)
            log = store.folder(task) / "worker.log"
            print(f"task {task}: not running and no result; see {log}", file=sys.stderr)
            return 3
        if time.time() >= deadline:
            stages = store.events(task)
            last = stages[-1]["stage"] if stages else "starting"
            print(
                f"task {task}: still running (last stage: {last}); run "
                f"`harness wait {task}` the same way to keep waiting"
            )
            return 4
        time.sleep(1.0)


def start_worker(store, task, repo, args):
    """Start the run in its own process group, unless one is already running for the task."""
    if _worker(store, task):
        return
    folder = store.folder(task)
    store.set_status(task, "queued")
    argv = [sys.executable, "-m", "harness.core", "run", task, "--foreground"]
    argv += ["--repository", str(repo), "--host", args.host, "--rounds", str(args.rounds)]
    argv += ["--reviewer-effort", args.reviewer_effort]
    for flag, value in (
        ("--executable", args.executable),
        ("--writer-model", args.writer_model),
        ("--reviewer-model", args.reviewer_model),
    ):
        if value:
            argv += [flag, value]
    argv += ["--no-context"] * bool(args.no_context) + ["--verbose"] * bool(args.verbose)
    argv += ["--mutants"] * bool(args.mutants)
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
    # The parent never reaps a detached worker; a zombie would look alive to `os.kill(pid, 0)`.
    threading.Thread(target=proc.wait, daemon=True).start()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="harness", description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("intake", help="UserPromptSubmit hook (reads the hook event on stdin)")
    i.add_argument("--plain", action="store_true", help="print the note as plain text (Codex)")
    r = sub.add_parser("run", help="execute a recorded task and print one compact result")
    r.add_argument("task", nargs="?", help="task id (default: the latest task)")
    r.add_argument("--spec-file", type=Path, help="record this request as a new task first")
    r.add_argument("--repository", type=Path, help="default: the task's own repository, else here")
    r.add_argument("--host", choices=("claude", "codex"), default="claude")
    r.add_argument("--executable")
    r.add_argument("--writer-model")
    r.add_argument("--reviewer-model")
    r.add_argument("--reviewer-effort", default="medium")
    r.add_argument("--rounds", type=int, default=ROUNDS)
    r.add_argument("--json", action="store_true", help="print the full result")
    r.add_argument("--verbose", action="store_true", help="progress on stderr")
    r.add_argument(
        "--no-context", action="store_true", help="run without the context graph (ablation)"
    )
    r.add_argument(
        "--mutants", action="store_true", help="also run diff-targeted mutants on the tests"
    )
    r.add_argument("--wait", type=int, default=WAIT, help="seconds to wait for the result")
    r.add_argument("--foreground", action="store_true", help="run in this process (the worker)")
    w = sub.add_parser("wait", help="keep waiting for a running task's result")
    w.add_argument("task", nargs="?")
    w.add_argument("--repository", type=Path)
    w.add_argument("--wait", type=int, default=WAIT)
    w.add_argument("--json", action="store_true")
    a = sub.add_parser("amend", help="append clarified answers (stdin) to a task's request")
    a.add_argument("task", nargs="?")
    a.add_argument("--repository", type=Path)
    s = sub.add_parser("status", help="print a task's result")
    s.add_argument("task", nargs="?")
    s.add_argument("--repository", type=Path)
    c = sub.add_parser("context", help="print the context packet a writer would get")
    c.add_argument("task", nargs="?", help="task id (default: the request on stdin)")
    c.add_argument("--repository", type=Path)
    args = parser.parse_args(argv)
    if args.cmd == "intake":
        return intake(sys.stdin.read(), args.plain)
    try:
        # A recorded task runs in the repository it was recorded in, wherever this was started.
        task_id = getattr(args, "task", None)
        where = (args.repository or (task_id and repository_of(task_id)) or Path.cwd()).resolve()
        store = Store(where)
        repo = store.repo  # always the top level: a run started in a subdirectory sees it all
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
            return wait_for(store, task, args.wait, args.json)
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
        spec_text = None
        if args.spec_file:
            spec_text = (
                sys.stdin.read() if str(args.spec_file) == "-" else args.spec_file.read_text()
            )
        task = store.create(spec_text, None) if args.spec_file else (args.task or store.latest())
        if not task:
            raise Stop("unknown_task", "no recorded request")
        row = store.get(task)
        if not args.foreground and row["status"] in DECIDED and row["result"]:
            # Running a finished task again would overwrite its record; give the record instead.
            # A stopped task (a signed-out host, a failed writer) simply runs again.
            print(
                f"task {task} already finished; `harness amend {task}` with new answers runs "
                "it again",
                file=sys.stderr,
            )
            return _report(json.loads(row["result"]), args.json, store)
        if not args.foreground:
            start_worker(store, task, repo, args)
            return wait_for(store, task, args.wait, args.json)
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
        )
        try:
            result = run.execute()  # records a stopped result itself before raising
        finally:
            (store.folder(task) / "worker.pid").unlink(missing_ok=True)
        return _report(result, args.json, store)
    except Stop as stop:
        print(f"harness stopped ({stop.kind}): {stop}\n{stop.remedy}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
