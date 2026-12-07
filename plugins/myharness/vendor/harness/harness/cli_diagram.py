"""`harness diagram ...`: diagrams and their comments in the conversation, no browser (#294).

`show` records the current design as the next diagram version when it changed (as opening the
dashboard did) and prints Mermaid for the host to render, plus every element id a comment can
name. `comment` records the developer's comment on an element of the current version;
`resolve` and `reopen` are the developer's verdicts on an addressed comment; `comments` lists
open ones and `address` marks the ones a redesign handled (harness.redesign).
"""

import argparse

from harness.cli_commands import _controller
from harness.comments import CommentService, element_labels
from harness.diagram_mermaid import mermaid
from harness.diagrams import DiagramService
from harness.redesign import PROG, address, list_open
from harness.state_comments import CommentKind, CommentStatus


def _show(controller, args) -> None:
    service = DiagramService(controller, args.task_id)
    past = args.version is not None
    recorded = None if past else service.sync()
    version = service.version(args.version) if past else service.latest()
    if version is None:
        print(f"task {service.task_id} has no diagrams yet: no design entry has a notation line")
        return
    latest = service.latest()
    moved = DiagramService.needs(service.model(), latest)
    current = latest is not None and latest.version == version.version and not moved
    state = "current" if current else "not current"
    if moved:
        state += "; the design changed since, run show without --version to record it"
    note = " (recorded now)" if recorded else ""
    print(f"task {service.task_id} · diagram version {version.version} ({state}){note}")
    for title, source in mermaid(version.model):
        print(f"\n{title}:\n```mermaid\n{source}\n```")
    print("\nelements (comment: harness diagram comment <task> <element id> --kind <kind> <text>):")
    for element_id, (kind, label) in service.elements(version).items():
        print(f"  {element_id} · {kind} · {label}")


def _awaiting(controller, task_id: str) -> None:
    """Addressed comments wait for the developer's verdict; name them so it can be asked."""
    service = DiagramService(controller, task_id)
    waiting = [c for c in service.ws.comments() if c.status == CommentStatus.ADDRESSED]
    if not waiting:
        return
    labels = element_labels(service, waiting)
    print("addressed, waiting for the developer to resolve or re-open:")
    for comment in waiting:
        kind, label = labels[comment.id]
        element = f"{kind} {label} ({comment.element_id})" if kind else comment.element_id
        print(f"#{comment.id} · {comment.kind} · {element}")
        print("\n".join("    " + line for line in comment.text.splitlines() or [""]))
    print(f"verdict: harness diagram resolve|reopen {service.task_id} <comment id>")


def cmd_diagram(args: argparse.Namespace) -> int:
    with _controller(args) as controller:
        action = args.diagram_action
        if action == "show":
            _show(controller, args)
        elif action == "comments":
            listing = list_open(controller, args.task_id)
            print(listing.replace(f"uv run {PROG} address", "harness diagram address"))
            _awaiting(controller, args.task_id)
        elif action == "address":
            print(address(controller, args.task_id, args.comment_ids))
        else:
            comments = CommentService(controller, args.task_id)
            if action == "comment":
                latest = comments.diagrams.latest()
                version = args.version
                if version is None:
                    version = latest.version if latest else 0
                text = " ".join(args.text)
                comment, _ = comments.add(version, args.element_id, args.kind, text)
                print(f"#{comment.id} {comment.kind} on {comment.element_id} (version {version})")
            else:
                move = comments.resolve if action == "resolve" else comments.reopen
                comment, moved = move(args.comment_id)
                verb = "resolved" if action == "resolve" else "re-opened"
                print(f"#{comment.id} {verb}" if moved else f"#{comment.id} already {verb}")
    return 0


def add_diagram_parser(subparsers: argparse._SubParsersAction) -> None:
    diagram = subparsers.add_parser("diagram", help="diagrams as Mermaid and their comments")
    actions = diagram.add_subparsers(dest="diagram_action", required=True)

    def action(name: str, help_text: str) -> argparse.ArgumentParser:
        parser = actions.add_parser(name, help=help_text)
        parser.add_argument("task_id")
        return parser

    show = action("show", "record the current design's diagrams and print them as Mermaid")
    show.add_argument("--version", type=int, help="an earlier version (read only)")
    comment = action("comment", "record the developer's comment on a diagram element")
    comment.add_argument("element_id", help="an element id from `harness diagram show`")
    comment.add_argument("text", nargs="+")
    comment.add_argument("--kind", required=True, choices=[str(k) for k in CommentKind])
    comment.add_argument("--version", type=int, help="the version commented on (default latest)")
    action("comments", "list the open comments")
    resolve = action("resolve", "the developer accepts how an addressed comment was handled")
    resolve.add_argument("comment_id", type=int)
    reopen = action("reopen", "the developer re-opens an addressed comment")
    reopen.add_argument("comment_id", type=int)
    handled = action("address", "mark comments a redesign handled (records the new version)")
    handled.add_argument("comment_ids", type=int, nargs="+")
    diagram.set_defaults(handler=cmd_diagram)
