"""Trusted startup scope and transaction-bound component ownership."""

import json
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path

from harness.cli_commands import task_repo_root
from harness.db import default_db_path
from harness.planning_session_store import PlanningSessionStore

ACTIVE = ContextVar("harness_native_ui_scope", default=None)


@dataclass(frozen=True)
class Context:
    project: Path
    db: Path
    provider: str | None = None
    in_session: bool = False
    app_authority: bool = False

    @classmethod
    def create(cls, project, db=None, **options):
        root = Path(project).resolve(strict=True)
        if not root.is_dir():
            raise ValueError("A project directory is required")
        path = Path(db).resolve() if db else default_db_path(root)
        return cls(root, path, **options)

    def ownership(self, controller, task):
        from harness.authoring import project_identity

        controller.get_task(task)
        owner = PlanningSessionStore(controller.conn, task).owner()
        if owner:
            if owner["project"] != project_identity(self.project):
                raise ValueError("Task belongs to another project")
        elif task_repo_root(controller, task).resolve() != self.project:
            raise ValueError("Task belongs to another project")
        identity = (
            {key: owner[key] for key in ("project", "mode", "epoch", "attachment_id")}
            if owner
            else None
        )
        return json.dumps(identity, sort_keys=True) if identity else None


@contextmanager
def bound(context, task, owner):
    token = ACTIVE.set((context, task, owner))
    from harness.planning_session_events import BROWSER_TASK, TRANSACTION_GUARD

    browser = BROWSER_TASK.set(task)
    guard = TRANSACTION_GUARD.set(guard_transaction)
    try:
        yield
    finally:
        TRANSACTION_GUARD.reset(guard)
        BROWSER_TASK.reset(browser)
        ACTIVE.reset(token)


def guard_transaction(conn):
    captured = ACTIVE.get()
    if captured is None:
        return
    from harness.controller import HarnessController

    context, task, owner = captured
    if context.ownership(HarnessController(conn), task) != owner:
        raise ValueError("Component ownership changed; reopen the task")
