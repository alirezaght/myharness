"""A run's live step list as a Codex widget (#318): a stdio MCP server (MCP Apps) with the
standard library only.

`harness_progress(task?)` shows the widget (`widget.html`); the widget then calls the app-only
`harness_progress_view` every 2 s and stops once the run is final. Both return the step list
`harness watch` draws (`progress.render`). The server reads only Harness's live notes (the
`live/` folder `harness run` and `wait` write) and the progress files of the task folders they
name: no shell, no subprocess, no network, no writes. With no task it follows the run started
after it opened, or the one still working when it opened (#335).

Run it from the plugin: `scripts/harness -m harness.core.widget`.
"""

import json
import os
import re
import sys
import time
from pathlib import Path

from . import diagram, progress
from .store import task_index

URI = "ui://myharness/progress.html"
MIME = "text/html;profile=mcp-app"
TASK = re.compile(r"t\d{8}-\d{6}-[0-9a-f]{6}")
STALE = 5.0  # seconds: a note or a result older than the widget is an earlier run's
UI = {"csp": {"connectDomains": [], "resourceDomains": []}, "prefersBorder": True}
TASK_ARG = {"type": "string", "description": "Task id (t…), or omit for the next/current run."}

TOOLS = [
    {
        "name": "harness_progress",
        "title": "Harness progress",
        "description": (
            "Show live Harness progress and logical diagram widget. Call once before `harness run`."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"task": TASK_ARG},
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        "_meta": {
            "ui": {"resourceUri": URI, "visibility": ["model", "app"]},
            "openai/outputTemplate": URI,
            "openai/widgetAccessible": True,
            "openai/toolInvocation/invoking": "Opening Harness progress",
            "openai/toolInvocation/invoked": "Harness progress shown",
        },
    },
    {
        "name": "harness_progress_view",
        "title": "Harness progress (widget refresh)",
        "description": "Widget refresh endpoint (called by widget UI).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "task": TASK_ARG,
                "since": {"type": "number", "description": "Widget open epoch s."},
            },
            "additionalProperties": False,
        },
        "annotations": {"readOnlyHint": True, "openWorldHint": False},
        # visible to the app (the widget calls it) and the model, as the Codex spike proved
        "_meta": {"ui": {"visibility": ["model", "app"]}, "openai/widgetAccessible": True},
    },
]


class Unknown(LookupError):
    """A tool or resource this server does not have."""


def _json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _folder(note, task):
    """The task folder a live note names, only if it is a Harness task folder for that task."""
    view = Path(str(note.get("view", "")))
    folder = view.parent
    if (
        view.name == progress.VIEW
        and folder.name == task
        and folder.parent.name == "tasks"
        and folder.parent.parent.name == "myharness"
        and not any(p.is_symlink() for p in (folder, view, folder / progress.LOG))
    ):
        return folder
    return None


def _working(view):
    """Whether the process that wrote this step list is still there."""
    try:
        pid = int(view.get("pid"))
        if pid <= 1:
            return False
        os.kill(pid, 0)
    except PermissionError:
        return True  # there, and not ours to signal
    except (OSError, ValueError, TypeError, OverflowError):
        return False
    return True


def _current(view, since):
    """Whether a run announced before the widget opened is still its to show: still working, or
    finished after the widget opened."""
    if view.get("final"):
        return float(view.get("started") or 0) + float(view.get("t") or 0) >= since - STALE
    return _working(view)


def _safe_json(folder, name):
    path = Path(folder) / name
    if path.is_symlink():
        return None
    return _json(path)


def _safe_text(folder, name, limit=16000):
    path = Path(folder) / name
    try:
        if path.is_symlink():
            return None
        text = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not text:
        return None
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _result_summary(folder):
    res = _safe_json(folder, "result.json")
    if not isinstance(res, dict):
        return None
    usage = res.get("usage") or {}
    size = res.get("size") or {}
    findings = (
        res.get("open_findings")
        if isinstance(res.get("open_findings"), list)
        else (res.get("findings") or [])
    )
    change = diagram._parse_change(res.get("root_cause") or "")
    return dict(
        status=res.get("status"),
        solution=res.get("solution"),
        attempt=res.get("attempt"),
        tests=res.get("tests"),
        review=res.get("review"),
        notes=res.get("notes"),
        rounds=res.get("rounds"),
        added=size.get("added", res.get("added")),
        removed=size.get("removed", res.get("removed")),
        files=res.get("files") if isinstance(res.get("files"), list) else [],
        tokens=usage.get("tokens"),
        breakdown=usage.get("breakdown"),
        findings=findings,
        removal_candidates=res.get("removal_candidates") or [],
        restore=res.get("restore"),
        stop=res.get("stop"),
        change=change or None,
    )


def snapshot(task=None, since=None, now=None):
    """The step list for `task`, or for the run a fresh `latest` note names (one at most STALE
    seconds older than `since`). `waiting` while no run has written one yet."""
    now = time.time() if now is None else now
    since = now if since is None else since
    waiting = dict(task=task, lines=[], final=False, waiting=True)
    if task is not None and not TASK.fullmatch(str(task)):
        return dict(waiting, task=None, error=f"not a task id: {str(task)[:40]}")
    live = task_index().parent / "live"
    note = _json(live / f"{task or 'latest'}.json")
    if not isinstance(note, dict) or not TASK.fullmatch(str(note.get("task", ""))):
        return waiting
    earlier = False
    if task is None:
        # a run announced before the widget opened is shown only while it is still working
        earlier = float(note.get("at") or 0) < since - STALE
        task = note["task"]
    folder = _folder(note, task)
    view = _json(folder / progress.VIEW) if folder else None
    if earlier and not (isinstance(view, dict) and _current(view, since)):
        return waiting  # an earlier run's result, or a dead run: wait for this one to start
    if not isinstance(view, dict):
        return dict(waiting, task=task)
    started = float(view.get("started") or now)
    if view.get("final") and started + float(view.get("t") or 0) < since - STALE:
        return dict(waiting, task=task)  # the task's earlier run, until this one starts
    records = progress.read(folder)[0]
    elapsed = float(view.get("t") or 0) if view.get("final") else max(0.0, now - started)
    lines = progress.render(task, records, now - started)
    diag = _safe_json(folder, diagram.FILE)
    spec = _safe_text(folder, "spec.md")
    summary = _result_summary(folder) if view.get("final") else None
    attempt = (view.get("meta") or {}).get("attempt")
    if attempt:
        spec = _safe_text(folder, "attempt.md") or spec
        if diag and diag.get("attempt") != attempt:
            diag = None
        if view.get("final") and (summary or {}).get("attempt") != attempt:
            return dict(waiting, task=task)
    plan = view.get("plan") if isinstance(view.get("plan"), list) else []
    return dict(
        task=task,
        # found as the run in progress, not asked for: the widget keeps following `latest`, so the
        # run started next (the one it was opened for) takes over
        earlier=earlier,
        lines=lines,
        final=bool(view.get("final")),
        waiting=False,
        status=progress.status_of(view),
        started=started,
        elapsed=round(elapsed, 1),
        meta=view.get("meta"),
        done=view.get("done") or [],
        stage=view.get("stage"),
        rest=view.get("rest") or [],
        spec=spec,
        plan=plan,
        diagram=diag,
        solution=(summary or {}).get("solution") or diagram.solution(diag, summary),
        summary=summary,
    )


def _summary(shot):
    if shot["waiting"]:
        return "Harness progress widget: waiting for the run to start."
    return f"Harness progress widget: {shot['lines'][0] if shot['lines'] else shot['task']}."


def call(name, args, now=None):
    now = time.time() if now is None else now
    if name == "harness_progress":
        shot = dict(snapshot(args.get("task"), now, now), since=now)
        return {
            "content": [{"type": "text", "text": _summary(shot)}],
            "structuredContent": shot,
            "_meta": {"ui": {"resourceUri": URI}, "openai/outputTemplate": URI},
        }
    if name == "harness_progress_view":
        shot = snapshot(args.get("task"), args.get("since"), now)
        return {"content": [{"type": "text", "text": _summary(shot)}], "structuredContent": shot}
    raise Unknown(f"unknown tool {name}")


def handle(request):
    method = request.get("method")
    params = request.get("params") or {}
    if method == "initialize":
        return {
            "protocolVersion": params.get("protocolVersion") or "2025-06-18",
            "capabilities": {
                "tools": {"listChanged": False},
                "resources": {"listChanged": False, "subscribe": False},
                "extensions": {"io.modelcontextprotocol/ui": {}},
            },
            "serverInfo": {"name": "myharness-progress", "version": "1"},
        }
    if method == "ping":
        return {}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "resources/list":
        resource = dict(uri=URI, name="harness-progress", mimeType=MIME, _meta={"ui": UI})
        return {"resources": [dict(resource, title="Harness progress")]}
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
    if method == "prompts/list":
        return {"prompts": []}
    if method == "resources/read":
        if params.get("uri") != URI:
            raise Unknown(f"unknown resource {params.get('uri')}")
        html = (Path(__file__).parent / "widget.html").read_text(encoding="utf-8")
        meta = {"ui": UI, "openai/widgetPrefersBorder": True}
        return {"contents": [dict(uri=URI, mimeType=MIME, text=html, _meta=meta)]}
    if method == "tools/call":
        return call(params.get("name"), params.get("arguments") or {})
    raise NotImplementedError(method)


def serve(lines, write):
    """Answer each JSON-RPC request line; notifications and responses get no answer."""
    for raw in lines:
        try:
            request = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(request, dict) or request.get("id") is None or "method" not in request:
            continue
        try:
            answer = {"result": handle(request)}
        except NotImplementedError as error:
            answer = {"error": {"code": -32601, "message": f"method not found: {error}"}}
        except Unknown as error:
            answer = {"error": {"code": -32602, "message": str(error)}}
        except Exception as error:  # noqa: BLE001 - one bad request never ends the server
            answer = {"error": {"code": -32603, "message": repr(error)[:200]}}
        write(json.dumps({"jsonrpc": "2.0", "id": request["id"], **answer}) + "\n")


def main():
    def write(text):
        sys.stdout.write(text)
        sys.stdout.flush()

    serve(sys.stdin, write)


if __name__ == "__main__":
    main()
