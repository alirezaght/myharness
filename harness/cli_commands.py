"""Handlers for the harness subcommands; each opens the state DB only when it runs."""

import argparse
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from harness.classification import Complexity, interview_depth
from harness.controller import SOURCE_PROPOSED, HarnessController, Task, TaskNotFound
from harness.db import connect, default_db_path, repo_root
from harness.phases import Phase


def resolve_db_path(arg: str | None) -> Path:
    if arg:
        return Path(arg)
    env = os.environ.get("HARNESS_DB")
    return Path(env) if env else default_db_path()


@contextmanager
def _controller(args: argparse.Namespace, create: bool = False) -> Iterator[HarnessController]:
    path = resolve_db_path(args.db)
    if not create and not path.exists():
        raise TaskNotFound(args.task_id)
    conn = connect(path)
    from harness.planning_session_contract import SessionError
    from harness.planning_session_events import LEGACY_TASK
    from harness.planning_session_store import PlanningSessionStore

    task_id = getattr(args, "task_id", None)
    selectors = [
        getattr(args, name, None)
        for name in (
            "action",
            "interview_action",
            "design_action",
            "spec_action",
            "testplan_action",
            "decision_action",
            "context_action",
            "review_action",
        )
    ]
    readonly = getattr(args, "command", None) in {"show", "resume"} or any(
        v in {"show", "list", "summary", "checklist", "export", "preview", "history", "coverage"}
        for v in selectors
    )
    diagram = getattr(args, "diagram_action", None)  # `show` records a version unless --version
    readonly = (
        readonly
        or diagram == "comments"
        or (diagram == "show" and getattr(args, "version", None) is not None)
    )
    token = LEGACY_TASK.set(task_id if not readonly else None)
    try:
        owner = PlanningSessionStore(conn, task_id).owner() if task_id else None
        if owner and owner["mode"] == "attached" and not readonly:
            raise SessionError("SESSION_OPERATION_INCOMPATIBLE")
        yield HarnessController(conn)
    finally:
        LEGACY_TASK.reset(token)
        conn.close()


def task_repo_root(controller: HarnessController, task_id: str) -> Path:
    """The repository the task investigated; else the git top of the current directory."""
    checkpoint = controller.workspace(task_id).latest_checkpoint("investigation")
    root = checkpoint.payload.get("repo_root") if checkpoint else None
    return Path(root) if root else repo_root()


def _summary(task: Task) -> str:
    return (
        f"task {task.id} · phase {task.phase} · complexity {task.complexity}"
        f" ({task.complexity_source})"
    )


def cmd_start(args: argparse.Namespace) -> int:
    request = " ".join(args.request).strip()
    if not request:
        raise ValueError("request must not be empty")
    complexity = Complexity(args.complexity) if args.complexity else None
    with _controller(args, create=True) as controller:
        task = controller.create_task(request, complexity)
    print(
        f"task {task.id} created · phase {task.phase} · complexity {task.complexity}"
        f" ({task.complexity_source})"
    )
    if task.complexity_source == SOURCE_PROPOSED:
        print(
            "Initial complexity is provisional interview depth; "
            "reassess after clarification and repository inspection."
        )
        print(f"override: harness classify {task.id} <{'|'.join(Complexity)}>")
    return 0


def cmd_phase(args: argparse.Namespace) -> int:
    with _controller(args) as controller:
        if args.action == "next":
            task = controller.advance(args.task_id)
        else:
            task = controller.go_back(args.task_id, Phase(args.to_phase), args.reason or "")
    print(_summary(task))
    if args.action == "next" and task.phase is Phase.DESIGN:
        print(
            "After clarification, reassess inspected implementation risk: "
            f"harness classify {task.id} --assessment FILE --repo REPOSITORY"
        )
    if args.action == "next" and task.phase is Phase.APPROVAL:
        print("final design review passed (checkpoint recorded)")
    return 0


def cmd_classify(args: argparse.Namespace) -> int:
    with _controller(args) as controller:
        if args.assessment:
            from harness.complexity_assessment import record

            if args.level:
                raise ValueError("choose an explicit level or a risk assessment, not both")
            value = json.loads(Path(args.assessment).read_text())
            root = Path(args.repo) if args.repo else task_repo_root(controller, args.task_id)
            task = record(controller, args.task_id, value, root)
            from harness.task_risk import repair_proposal

            if proposal := repair_proposal(value):
                print(proposal)
        elif args.level:
            task = controller.set_complexity(args.task_id, Complexity(args.level))
        else:
            raise ValueError("classify requires a level or --assessment JSON")
    print(_summary(task))
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    from harness.approval import ApprovalGate  # lazy: approval imports the engines
    from harness.cli_spec import spec_store  # lazy: cli_spec imports this module

    with _controller(args) as controller:
        task = controller.get_task(args.task_id)
        history = controller.history(task.id)
        from harness.complexity_assessment import current

        risk = current(controller, task.id)
        store = spec_store(controller, task.id, None)
        root = task_repo_root(controller, task.id)
        approval = ApprovalGate(controller, task.id, store, root).status()
    print(_summary(task))
    if risk:
        print(
            f"implementation routing: {risk['al_classification']} · "
            f"{'current' if risk['current'] else 'STALE'}"
        )
        if not risk["current"]:
            print(risk.get("reason", "Reassess implementation risk"))
    elif task.complexity_source == SOURCE_PROPOSED:
        print(
            "implementation routing: provisional; "
            "clarify material choices and inspect existing patterns"
        )
    print(f"request: {task.request}")
    print(f"created: {task.created_at} · updated: {task.updated_at}")
    print(f"approval: {approval}")
    topics = ", ".join(interview_depth(task.complexity).topics)
    print(f"interview topics to check (asked only when unclear): {topics}")
    print("history:")
    for step in history:
        origin = step.from_phase or "-"
        reason = f" ({step.reason})" if step.reason else ""
        print(f"  {step.created_at} {origin} -> {step.to_phase}{reason}")
    return 0


def cmd_investigate(args: argparse.Namespace) -> int:
    with _controller(args) as controller:
        task = controller.get_task(args.task_id)
        root = Path(args.repo) if args.repo else repo_root()
        decisions = Path(args.decisions) if args.decisions else None
        from harness.knowledge.integration import investigate_with_context

        result = investigate_with_context(controller, task.id, root, decisions=decisions)
        report = result["report"]
    if args.json:
        print(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        print(report.render(full=args.full, task_id=task.id))
    return 0
