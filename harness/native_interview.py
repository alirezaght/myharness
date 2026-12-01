"""Task-local native writer checkpoints. These records convey context, never tool permission."""

import argparse
import json
import subprocess
from dataclasses import asdict
from pathlib import Path

from harness.agent_preexecution import consume, decision_data
from harness.cli_commands import _controller
from harness.current_decisions import matching_record, recorded_bindings
from harness.db import git_env, transaction
from harness.execution_files import read_file
from harness.interview import InterviewEngine, _is_non_answer

LABEL = "native_writer_interview"


def context(controller, args, inputs):
    task = controller.get_task(args.task_id)
    revision = subprocess.run(
        ["git", "rev-parse", "--show-toplevel", "HEAD^{commit}"],
        env=git_env(),
        capture_output=True,
        text=True,
        timeout=10,
    )
    if revision.returncode:
        raise ValueError("a committed Git revision is required for a native checkpoint")
    top, commit = revision.stdout.rstrip("\n").rsplit("\n", 1)
    root = Path(top).resolve()
    investigation = controller.workspace(task.id).latest_checkpoint("investigation")
    if investigation and Path(investigation.payload["repo_root"]).resolve() != root:
        raise ValueError("run the checkpoint from the task repository")
    files = {}
    for path in sorted(set(inputs)):
        sha = read_file(root, path, limit=1)["sha256"]
        if not sha:
            raise ValueError(f"unable to bind input: {path}")
        files[path] = sha
    return dict(
        repository=str(root),
        revision=commit,
        request=task.request,
        scope=args.scope,
        authorization=args.authorization,
        inputs=files,
    )


def evidence(controller, task_id, question, refs, scope):
    if not question:
        return []
    engine = InterviewEngine(controller, task_id)
    rows = [asdict(r) for r in engine.summary().requirements if r.text == question]
    if refs:
        selected = recorded_bindings(engine.ws)
        for ref in sorted(set(refs)):
            binding = selected.get(ref)
            try:
                record = matching_record(binding) if binding else None
            except (OSError, ValueError):
                record = None
            row = dict(reference=ref, unavailable=True)
            if record and record.status == "approved" and binding.get("contract"):
                try:
                    consume(
                        controller,
                        task_id,
                        "design-decision",
                        decision_data(record),
                        binding["contract"],
                    )
                except ValueError:
                    pass  # The accepted content no longer matches this reference.
                else:
                    row = dict(
                        reference=ref,
                        source=str(record.path),
                        version=record.version,
                        scope=record.scope,
                        decision=record.decision,
                        title=record.title,
                    )
                    matches = record.title == question or any(
                        r.get("proposal_id") and r["proposal_id"] == binding.get("proposal")
                        for r in rows
                    )
                    if matches and record.scope == scope:
                        row["statement"] = record.decision
            if binding is None:
                # Older investigation records can inform the owner. They lack a
                # content-bound acceptance receipt suitable for automatic reuse.
                checkpoint = engine.ws.latest_checkpoint("investigation")
                history = checkpoint.payload.get("decisions", []) if checkpoint else []
                pinned = next((r for r in history if r["id"] == ref), None)
                if pinned:
                    try:
                        candidate = matching_record(pinned)
                    except (OSError, ValueError):
                        candidate = None
                    if candidate and candidate.status == "approved":
                        row.update(
                            scope=candidate.scope,
                            title=candidate.title,
                            decision=candidate.decision,
                            source=str(candidate.path),
                        )
            rows.append(row)
    # Persist the same JSON representation that will be compared on the next invocation.
    return json.loads(json.dumps(rows))


def view(record):
    pending = next((e["question"] for e in record.payload["choices"] if "answer" not in e), None)
    return {
        "checkpoint": record.id,
        **record.payload,
        "pending_question": pending if record.payload["status"] == "ASK" else None,
    }


def stale(record, reason):
    return {"status": "STALE", "checkpoint": record.id, "reason": reason}


def operate(controller, args):
    ws = controller.workspace(args.task_id)
    previous = ws.latest_checkpoint(LABEL)
    old = previous.payload if previous else {}
    action = args.native_action
    if action != "open" and not previous:
        raise ValueError("open a native checkpoint first")
    if action != "resume" and args.expect != (previous.id if previous else None):
        raise ValueError("checkpoint changed; resume and use its current --expect id")

    try:
        binding = context(
            controller,
            args,
            getattr(args, "input", None) or old.get("binding", {}).get("inputs", []),
        )
    except (OSError, ValueError) as error:
        if action == "open":
            raise
        return stale(previous, str(error))

    if old and binding["repository"] != old["binding"]["repository"]:
        return stale(previous, "task checkpoint belongs to a different repository")
    if action == "open":
        payload = open_checkpoint(controller, args, old, binding)
    else:
        if binding != old["binding"]:
            return stale(
                previous, "request, repository revision, input, scope or authorization changed"
            )
        for entry in old["choices"]:
            try:
                current = evidence(
                    controller, args.task_id, entry["question"], entry["refs"], args.scope
                )
            except (OSError, ValueError) as error:
                return stale(previous, f"unable to validate interview evidence: {error}")
            if current != entry["sources"]:
                return stale(previous, "decision or accepted interview evidence changed")
        if action == "resume":
            return view(previous)
        if old["status"] != "ASK" or _is_non_answer(args.answer):
            raise ValueError("a substantive owner answer to an open question is required")
        choice = next(e for e in old["choices"] if "answer" not in e)
        if (choice["kind"] == "authority") != bool(args.permission):
            raise ValueError("record allow or deny only for an authority question")
        choice.pop("needs_confirmation", None)
        choice.update(answer=args.answer, provenance="owner", source=args.source)
        if args.permission:
            choice["permission"] = args.permission
        payload = dict(old, status=status(old["choices"]))
    if payload == old:
        return view(previous)
    return view(ws.checkpoint(LABEL, payload))


def status(choices):
    if any(entry.get("permission") == "deny" for entry in choices):
        return "HOLD"
    return "ASK" if any("answer" not in entry for entry in choices) else "READY"


def open_checkpoint(controller, args, old, binding):
    choices = []
    authority_changed = old and any(
        old["binding"][key] != binding[key] for key in ("scope", "authorization")
    )
    if authority_changed:
        choices.append(
            dict(
                question="What work does the owner now permit within this scope?",
                kind="authority",
                refs=[],
            )
        )
    choices.extend(dict(entry) for entry in old.get("choices", []))
    if args.kind == "authority" and args.decision:
        raise ValueError("authority questions require the current owner response")
    if args.question:
        refs = sorted(set(args.decision))
        match = next(
            (e for e in choices if e["question"] == args.question and e["kind"] == args.kind), None
        )
        if match is None:
            choices.append(dict(question=args.question, kind=args.kind, refs=refs))
        elif refs and refs != match["refs"]:
            match.update(refs=refs)
    elif args.decision or args.kind == "authority":
        raise ValueError("supply the material question")
    rebound = []
    for entry in choices:
        identity = {key: entry[key] for key in ("question", "kind", "refs")}
        if any(
            e["question"] == identity["question"] and e["kind"] == identity["kind"] for e in rebound
        ):
            continue
        sources = evidence(controller, args.task_id, entry["question"], entry["refs"], args.scope)
        current = dict(**identity, sources=sources)
        same_context = old.get("binding") == binding and old.get("example") == args.example
        statements = {s.get("statement") for s in sources}
        answered = "answer" in entry
        owner_answer = entry.get("provenance") == "owner"
        agrees = owner_answer and statements == {entry.get("answer")}
        if entry.get("permission") == "deny" and not authority_changed:
            current.update(
                answer=entry["answer"],
                permission="deny",
                source=entry["source"],
                provenance="owner",
            )
        elif answered and same_context and (entry["sources"] == sources or agrees):
            current = dict(entry, sources=sources)
        elif (
            entry.get("needs_confirmation")
            or authority_changed
            or (answered and (not same_context or owner_answer))
        ):
            current["needs_confirmation"] = True
        elif entry["kind"] == "behavior" and len(statements) == 1 and None not in statements:
            current.update(answer=statements.pop(), provenance="reviewed evidence")
        rebound.append(current)
    return dict(
        binding=binding,
        choices=rebound,
        status=status(rebound),
        example=args.example,
        next_action=args.next_action,
        progress=args.progress,
    )


def run(args):
    with _controller(args) as controller, transaction(controller.conn):
        result = operate(controller, args)
    print(json.dumps(result, indent=2))
    return 1 if result["status"] == "STALE" else 0


def text(value):
    if not value.strip():
        raise argparse.ArgumentTypeError("nonempty text required")
    return value.strip()


def add_native_parser(subparsers):
    parser = subparsers.add_parser("native", help="adaptive interview and native writer checkpoint")
    actions = parser.add_subparsers(dest="native_action", required=True)
    for name in ("open", "answer", "resume"):
        action = actions.add_parser(name)
        action.add_argument("task_id")
        action.add_argument("--scope", type=text, required=True)
        action.add_argument("--authorization", type=text, required=True)
        if name != "resume":
            action.add_argument("--expect", type=int, required=name == "answer")
        if name == "open":
            action.add_argument("--example", type=text, required=True)
            action.add_argument("--next-action", type=text, required=True)
            action.add_argument("--input", action="append", default=[])
            action.add_argument("--question", type=text)
            action.add_argument("--kind", choices=("behavior", "authority"), default="behavior")
            action.add_argument("--decision", action="append", default=[])
            action.add_argument("--progress", type=text)
        if name == "answer":
            action.add_argument("--answer", type=text, required=True)
            action.add_argument("--source", type=text, required=True)
            action.add_argument("--permission", choices=("allow", "deny"))
    parser.set_defaults(handler=run)
