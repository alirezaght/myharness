"""Closed task actions delegate to the existing guarded dashboard adapters."""

import json

from harness.dashboard.approve import approve_task
from harness.dashboard.authoring_actions import authoring_action
from harness.dashboard.comments_view import add_comment, move_comment
from harness.dashboard.view import combined_view, open_state
from harness.native_ui.context import bound

AUTHORING = {"answer", "save-spec", "planning"}
PLANNING = {
    "question-ask",
    "question-wording",
    "question-answer",
    "question-unknown",
    "question-defer",
    "design-add",
    "design-none",
    "design-decide",
    "scenario-add",
    "scenario-decide",
    "test-plan-approve",
    "advance",
    "back",
}
OPERATIONS = AUTHORING | {"refresh", "add-comment", "resolve-comment", "reopen-comment", "approve"}


def owner(context, task):
    if not context.db.is_file():
        raise ValueError("Task database does not exist; start Harness in this project first")
    with open_state(context.db) as controller:
        return context.ownership(controller, task)


def snapshot(context, task):
    owner(context, task)
    data = combined_view(context.db, task, None, root=context.project)
    if data.get("authoring", {}).get("error"):
        raise ValueError("Task is outside this project")
    # The model receives only a summary. Full task data stays in component-only metadata.
    data.pop("tasks", None)
    data["native"] = {
        "writes": context.app_authority,
        "approval": context.app_authority and context.provider is not None,
        "provider": context.provider,
        "limitation": None
        if context.app_authority
        else "Owner controls require a configured host with app-only tool and metadata isolation.",
    }
    return data


def apply(context, task, captured_owner, operation, payload):
    if (
        not isinstance(operation, str)
        or operation not in OPERATIONS
        or not isinstance(payload, dict)
    ):
        raise ValueError("Unsupported component operation")
    if owner(context, task) != captured_owner:
        raise ValueError("Component ownership changed; reopen the task")
    if operation == "refresh":
        if payload:
            raise ValueError("Refresh takes no payload")
        return 200, {}
    if not context.app_authority:
        raise ValueError("Owner controls are disabled on this host")
    if "task" in payload:
        raise ValueError("Task is fixed by the component capability")
    body = json.dumps({"task": task, **payload}, allow_nan=False).encode()
    with bound(context, task, captured_owner):
        if operation in AUTHORING:
            if operation == "planning":
                change = payload.get("operation")
                if not isinstance(change, dict) or change.get("op") not in PLANNING:
                    raise ValueError("Unsupported planning operation")
            return authoring_action(context.db, context.project, body, operation)
        if operation == "add-comment":
            return add_comment(context.db, body)
        if operation in {"resolve-comment", "reopen-comment"}:
            return move_comment(context.db, body, operation.split("-")[0])
        if context.provider not in {"codex", "claude"}:
            raise ValueError("Approval needs an established execution provider")
        return approve_task(
            context.db,
            body,
            None,
            execution_context={"host": context.provider, "in_session": context.in_session},
        )
