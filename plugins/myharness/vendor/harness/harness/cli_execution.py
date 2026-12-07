"""Explicit execution operations; approval sealing remains a separate command."""

import json

from harness.cli_commands import _controller
from harness.execution import start_execution
from harness.execution_decisions import record_execution_decision
from harness.execution_logs import read_log
from harness.execution_projection import event_page, execution_view
from harness.execution_recovery import reconcile_execution, reconnect_execution, resume_execution
from harness.execution_store import get_execution


def _csv(value, *, empty=False):
    if value == "" and empty:
        return []
    values = [part.strip() for part in value.split(",")]
    if any(not part for part in values):
        raise ValueError("CSV scope contains an empty member")
    return values


def _epoch_args(args):
    identity = (
        getattr(args, "expected_epoch", None),
        getattr(args, "expected_authority_generation", None),
    )
    return (
        {}
        if identity == (None, None)
        else {"expected_epoch_id": identity[0], "expected_authority_generation": identity[1]}
    )


def _validate_planning_request(controller, args):
    row = controller.conn.execute(
        "SELECT request FROM execution_runtime_transitions WHERE execution_id=? AND request_id=?",
        (args.execution_id, args.request_id),
    ).fetchone()
    if not row:
        raise LookupError("planning recovery request not found for this execution")
    request = json.loads(row["request"])
    if (
        request.get("transition_mode")
        not in {"fresh-planning-missing-state", "fresh-planning-intact"}
        or request.get("preview_sha256") != args.preview_sha256
        or request.get("expected_epoch_id") != args.expected_epoch
        or request.get("expected_authority_generation") != args.expected_authority_generation
    ):
        raise ValueError("planning recovery request is bound to another preview or epoch")


def cmd_execution(args):
    with _controller(args) as controller:
        if args.action == "readiness":
            from harness.cli_commands import task_repo_root
            from harness.launch_readiness import readiness

            result = readiness(
                args.repo or task_repo_root(controller, args.task_id),
                args.host,
                accept_unverified_host_version=args.accept_unverified_host_version,
                task_id=args.task_id,
            )
        elif args.action == "start":
            from harness.execution_in_session import IN_SESSION, default_mode, start_in_session

            epoch = _epoch_args(args)
            if default_mode(native=args.native, in_session=args.in_session) == IN_SESSION:
                # The current conversation runs AL; no native CLI is launched or required.
                result = start_in_session(
                    controller,
                    args.task_id,
                    host=args.host,
                    specs=args.specs,
                    epoch=(
                        (epoch["expected_epoch_id"], epoch["expected_authority_generation"])
                        if epoch
                        else None
                    ),
                )
            elif epoch:
                raise ValueError(
                    "--expected-epoch re-claims an in-session execution; a native start "
                    "takes no epoch (use resume or reconnect)"
                )
            else:
                result = start_execution(
                    controller,
                    args.task_id,
                    host=args.host,
                    specs=args.specs,
                    accept_unverified_host_version=args.accept_unverified_host_version,
                )
        else:
            execution = get_execution(controller.conn, args.execution_id)
            if execution["task_id"] != args.task_id:
                raise ValueError("execution belongs to a different harness task")
            if args.action in {"spec-preview", "spec-restore"}:
                from harness.execution_spec_recovery import (
                    preview_spec_restoration,
                    restore_specification,
                )

                if args.action == "spec-preview":
                    result = preview_spec_restoration(
                        controller,
                        args.execution_id,
                        expected_epoch_id=args.expected_epoch,
                        expected_authority_generation=args.expected_authority_generation,
                    )
                else:
                    if args.confirm != "Restore approved specification":
                        raise ValueError(
                            'confirmation must exactly equal "Restore approved specification"'
                        )
                    result = restore_specification(
                        controller,
                        args.execution_id,
                        request_id=args.request_id,
                        preview_sha256=args.preview_sha256,
                        expected_epoch_id=args.expected_epoch,
                        expected_authority_generation=args.expected_authority_generation,
                    )
            elif args.action.startswith("planning-"):
                from harness.execution_planning_recovery import (
                    finish_planning,
                    inspect_planning,
                    preview_planning,
                    start_planning,
                )

                if args.action == "planning-preview":
                    result = preview_planning(
                        controller,
                        args.execution_id,
                        expected_epoch_id=args.expected_epoch,
                        expected_authority_generation=args.expected_authority_generation,
                    )
                elif args.action == "planning-start":
                    if args.confirm != "Start new planning":
                        raise ValueError('confirmation must exactly equal "Start new planning"')
                    result = start_planning(
                        controller,
                        args.execution_id,
                        request_id=args.request_id,
                        preview_sha256=args.preview_sha256,
                        expected_epoch_id=args.expected_epoch,
                        expected_authority_generation=args.expected_authority_generation,
                    )
                elif args.action == "planning-inspect":
                    _validate_planning_request(controller, args)
                    result = inspect_planning(
                        controller, args.execution_id, request_id=args.request_id
                    )
                else:
                    _validate_planning_request(controller, args)
                    result = finish_planning(
                        controller,
                        args.execution_id,
                        request_id=args.request_id,
                        preview_sha256=args.preview_sha256,
                    )
            elif args.action == "status":
                from harness.execution_in_session import refresh_in_session

                # An in-session execution has no worker: status follows its AL run here.
                diagnostic = refresh_in_session(controller, args.execution_id)
                result = execution_view(controller.conn, args.execution_id)
                if diagnostic:
                    result["refresh_error"] = diagnostic
            elif args.action == "events":
                result = event_page(controller.conn, args.execution_id, args.after, args.limit)
            elif args.action == "logs":
                result = read_log(controller.conn, args.execution_id, args.log_id)
            elif args.action in {"runtime-prepare", "runtime-inspect", "runtime-activate"}:
                from harness.execution_runtime_recovery import (
                    activate_runtime,
                    inspect_runtime,
                    prepare_runtime,
                )

                if args.action == "runtime-inspect":
                    result = inspect_runtime(
                        controller, args.execution_id, request_id=args.request_id
                    )
                else:
                    kwargs = {
                        "request_id": args.request_id,
                        "expected_epoch_id": args.expected_epoch,
                        "expected_authority_generation": args.expected_authority_generation,
                    }
                    if args.action == "runtime-prepare":
                        result = prepare_runtime(
                            controller, args.execution_id, reason=args.reason, **kwargs
                        )
                    else:
                        result = activate_runtime(
                            controller,
                            args.execution_id,
                            preparation_sha256=args.preparation_sha256,
                            **kwargs,
                        )
            elif args.action == "illustrate":
                from pathlib import Path

                from harness.change_diagrams import publish
                from harness.execution_contract import loads

                result = publish(
                    controller, execution, loads(Path(args.file).read_bytes(), max_bytes=65536)
                )
            elif args.action == "answer":
                # The developer's answer, given in chat, to an agent's open question (#294).
                from harness.execution_al_live import answer_supervised
                from harness.execution_in_session import IN_SESSION, execution_mode

                if execution_mode(execution) == IN_SESSION:
                    raise ValueError(
                        "an in-session run asks its questions in your conversation; answer"
                        " them there (execution answer is for a native run)"
                    )
                text = " ".join(args.text)
                result = answer_supervised(execution, args.question_id, text, source="cli")
            elif args.action == "upgrade-bridge":
                from harness.execution_bridge import upgrade_bridge

                result = upgrade_bridge(controller, args.execution_id, reason=args.reason)
            elif args.action == "retire-invalid-decision":
                from harness.execution_decisions import retire_invalid_decision

                result = retire_invalid_decision(
                    controller,
                    args.execution_id,
                    args.delivery_id,
                    expected_request_digest=args.request_sha256,
                    reason=args.reason,
                )
            elif args.action == "classify-templates":
                from harness.template_classification import register_classification

                result = register_classification(
                    controller,
                    args.execution_id,
                    args.inventory,
                    args.inventory_sha256,
                    args.classification,
                    args.classification_sha256,
                )
            elif args.action == "adopt-planning":
                from pathlib import Path

                from harness.execution_adoption import adopt_planning
                from harness.execution_contract import loads

                request = loads(Path(args.file).read_bytes(), max_bytes=4 * 1024 * 1024)
                result = adopt_planning(
                    controller,
                    args.execution_id,
                    request,
                    args.sha256,
                    approval_source=args.source,
                )
            elif args.action == "reconnect":
                result = reconnect_execution(controller, args.execution_id, **_epoch_args(args))
            elif args.action == "resume":
                result = resume_execution(controller, args.execution_id, **_epoch_args(args))
            elif args.action == "reconcile":
                result = reconcile_execution(
                    controller,
                    args.execution_id,
                    outcome=args.outcome,
                    evidence=args.evidence,
                    native_id=args.native_id,
                    **_epoch_args(args),
                )
            elif args.action == "decision":
                result = record_execution_decision(
                    controller,
                    args.execution_id,
                    args.blocker_id,
                    blocker_revision=args.revision,
                    request_id=args.request_id,
                    verdict=args.verdict,
                    decision_text=args.text,
                    tasks=_csv(args.tasks),
                    criteria=_csv(args.criteria, empty=True),
                    amendment=args.amendment,
                    **_epoch_args(args),
                )
            if args.action == "decision" and result["state"] == "Delivered":
                reconnect_execution(controller, args.execution_id, **_epoch_args(args))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


def add_execution_parser(subparsers):
    actions = subparsers.add_parser(
        "execution", help="start and monitor an approval-bound AL execution"
    ).add_subparsers(dest="action", required=True)
    for action in (
        "start",
        "readiness",
        "status",
        "events",
        "logs",
        "reconnect",
        "resume",
        "reconcile",
        "decision",
        "answer",
        "upgrade-bridge",
        "illustrate",
        "adopt-planning",
        "classify-templates",
        "retire-invalid-decision",
        "runtime-prepare",
        "runtime-inspect",
        "runtime-activate",
        "planning-preview",
        "planning-start",
        "planning-inspect",
        "planning-finish",
        "spec-preview",
        "spec-restore",
    ):
        p = actions.add_parser(action)
        p.add_argument("task_id")
        p.set_defaults(handler=cmd_execution)
        if action in {"readiness", "start"}:
            p.add_argument("--host", choices=["claude", "codex"], default="claude")
            p.add_argument(
                "--accept-unverified-host-version",
                action="store_true",
                help="explicitly accept a native CLI version outside the tested range; "
                "start records the override in the execution evidence",
            )
            p.add_argument("--repo" if action == "readiness" else "--specs")
            if action == "start":
                modes = p.add_mutually_exclusive_group()
                modes.add_argument(
                    "--in-session",
                    action="store_true",
                    help="initialize the AL run for the current conversation to continue "
                    "(default when HARNESS_PLUGIN=1); no native CLI is launched",
                )
                modes.add_argument(
                    "--native",
                    action="store_true",
                    help="launch the detached native host child (default outside the plugin)",
                )
                p.add_argument(
                    "--expected-epoch",
                    help="in-session re-claim at a selected runtime epoch (with "
                    "--expected-authority-generation), as `execution status` prints it",
                )
                p.add_argument("--expected-authority-generation", type=int)
            continue
        p.add_argument("execution_id")
        if action in {"planning-preview", "planning-start", "planning-inspect", "planning-finish"}:
            p.add_argument("--expected-epoch", required=True)
            p.add_argument("--expected-authority-generation", required=True, type=int)
        if action in {"planning-start", "planning-inspect", "planning-finish"}:
            p.add_argument("--request-id", required=True)
        if action in {"planning-start", "planning-inspect", "planning-finish"}:
            p.add_argument("--preview-sha256", required=True)
        if action in {"spec-preview", "spec-restore"}:
            p.add_argument("--expected-epoch", required=True)
            p.add_argument("--expected-authority-generation", required=True, type=int)
        if action == "spec-restore":
            p.add_argument("--request-id", required=True)
            p.add_argument("--preview-sha256", required=True)
            p.add_argument("--confirm", required=True)
        if action == "planning-start":
            p.add_argument("--confirm", required=True)
        if action in {
            "reconnect",
            "resume",
            "reconcile",
            "decision",
            "runtime-prepare",
            "runtime-activate",
        }:
            p.add_argument("--expected-epoch", required=action.startswith("runtime-"))
            p.add_argument(
                "--expected-authority-generation", type=int, required=action.startswith("runtime-")
            )
        if action.startswith("runtime-"):
            p.add_argument("--request-id", required=True)
            if action == "runtime-prepare":
                p.add_argument("--reason", required=True)
            elif action == "runtime-activate":
                p.add_argument("--preparation-sha256", required=True)
        elif action == "illustrate":
            p.add_argument("--file", required=True)
        elif action == "upgrade-bridge":
            p.add_argument("--reason", required=True)
        elif action == "retire-invalid-decision":
            p.add_argument("delivery_id")
            p.add_argument("--request-sha256", required=True)
            p.add_argument("--reason", required=True)
        elif action == "classify-templates":
            p.add_argument("--inventory", required=True)
            p.add_argument("--inventory-sha256", required=True)
            p.add_argument("--classification", required=True)
            p.add_argument("--classification-sha256", required=True)
        elif action == "adopt-planning":
            p.add_argument("--file", required=True)
            p.add_argument("--sha256", required=True)
            p.add_argument("--source", required=True, help="explicit user approval provenance")
        elif action == "events":
            p.add_argument("--after", type=int, default=0)
            p.add_argument("--limit", type=int, default=100)
        elif action == "logs":
            p.add_argument("log_id")
        elif action == "answer":
            p.add_argument("question_id", help="an open agent question, as status shows it")
            p.add_argument("text", nargs="+", help="the developer's answer")
        elif action == "reconcile":
            p.add_argument("--outcome", choices=["not-started", "exited"], required=True)
            p.add_argument("--evidence", required=True)
            p.add_argument("--native-id")
        elif action == "decision":
            p.add_argument("blocker_id")
            p.add_argument("--revision", required=True, type=int)
            p.add_argument("--request-id", required=True)
            p.add_argument(
                "--verdict", choices=["accept", "reject", "modify", "alternative"], required=True
            )
            p.add_argument("--text", required=True)
            p.add_argument("--tasks", required=True)
            p.add_argument("--criteria", required=True)
            p.add_argument("--amendment", action="store_true")
