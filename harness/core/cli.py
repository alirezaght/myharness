"""Harness command line: `intake` (prompt hook), `run`, `amend`, `status`, `context`."""

import argparse
import json
import re
import sys
from pathlib import Path

from .executor import Run, compact
from .stops import SAFETY, Stop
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
        print(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "UserPromptSubmit",
                        "additionalContext": f"Harness recorded this request as task {task}.",
                    }
                }
            )
        )
    except Exception as exc:  # noqa: BLE001 - the developer's prompt must go through regardless
        print(f"harness intake skipped: {exc}", file=sys.stderr)
    return 0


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
    r.add_argument("--rounds", type=int, default=3)
    r.add_argument("--json", action="store_true", help="print the full result")
    r.add_argument("--verbose", action="store_true", help="progress on stderr")
    r.add_argument(
        "--no-context", action="store_true", help="run without the context graph (ablation)"
    )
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
        repo = (args.repository or (task_id and repository_of(task_id)) or Path.cwd()).resolve()
        store = Store(repo)
        if args.cmd == "amend":
            task = args.task or store.latest()
            if not task:
                raise Stop("unknown_task", "no recorded request")
            store.amend(task, sys.stdin.read())
            print(f"task {task}: request updated")
            return 0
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
        )
        try:
            result = run.execute()
        except Stop as stop:
            if stop.kind != SAFETY:
                raise
            store.finish(
                task,
                dict(
                    task=task,
                    status="stopped",
                    stop=stop.record(),
                    stages=run.stages,
                    notes=run.notes,
                ),
            )
            raise
        print(json.dumps(result, indent=2) if args.json else compact(result))
        print(f"details: {store.folder(task) / 'result.json'}")
        return 0 if result["status"] == "approved" else 2
    except Stop as stop:
        print(f"harness stopped ({stop.kind}): {stop}\n{stop.remedy}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
