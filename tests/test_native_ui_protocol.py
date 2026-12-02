"""The shipped stdio protocol rejects invalid frames and serves the real resource."""

import io
import json
import subprocess
import sys

import pytest

from harness.native_ui.context import Context
from harness.native_ui.protocol import MAX_MESSAGE, serve
from harness.native_ui.server import MIME, RESOURCE, Server


def initialized(context):
    server = Server(context)
    server.request(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {
                    "extensions": {"io.modelcontextprotocol/ui": {"mimeTypes": [MIME]}}
                },
                "clientInfo": {"name": "fixture", "version": "1"},
            },
        }
    )
    server.request({"jsonrpc": "2.0", "method": "notifications/initialized"})
    return server


def test_stdio_process_negotiates_and_serves_bundled_ui_without_project_state(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    requests = [
        {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list"},
        {
            "id": 3,
            "method": "resources/read",
            "params": {"uri": RESOURCE, "_meta": {"progressToken": "resource-read"}},
        },
        {
            "id": 4,
            "method": "tools/call",
            "params": {"name": "harness_open", "arguments": {"task": "missing"}},
        },
    ]
    result = subprocess.run(
        [sys.executable, "-m", "harness.native_ui", "--project", str(project)],
        input="".join(json.dumps({"jsonrpc": "2.0", **q}) + "\n" for q in requests),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0 and result.stderr == ""
    replies = [json.loads(line) for line in result.stdout.splitlines()]
    assert [row["id"] for row in replies] == [1, 2, 3, 4]
    assert replies[0]["result"]["protocolVersion"] == "2025-06-18"
    tools = replies[1]["result"]["tools"]
    assert tools[0]["_meta"]["ui"]["resourceUri"] == RESOURCE
    assert tools[1]["_meta"]["ui"]["visibility"] == ["app"]
    content = replies[2]["result"]["contents"][0]
    assert content["mimeType"] == MIME and "Harness review" in content["text"]
    assert "ui/initialize" in content["text"] and "callServerTool" in content["text"]
    assert replies[3]["result"]["isError"]
    assert list(project.iterdir()) == []


@pytest.mark.parametrize(
    "frame",
    [
        b"{broken}\n",
        b"[]\n",
        b'{"jsonrpc":"2.0","id":1,"method":"ping","params":[]}\n',
        b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"x":NaN}}\n',
    ],
)
def test_bad_frame_returns_error_and_next_valid_frame_still_works(tmp_path, frame):
    stream = io.BytesIO(frame + b'{"jsonrpc":"2.0","id":2,"method":"initialize"}\n')
    out = io.StringIO()
    server = Server(Context.create(tmp_path))
    serve(server, stream, out)
    rows = [json.loads(line) for line in out.getvalue().splitlines()]
    assert "error" in rows[0] and rows[1]["result"]["serverInfo"]["name"] == "harness-review"
    assert not server.components and not server.ready


def test_oversized_frame_is_drained_before_the_next_request(tmp_path):
    out = io.StringIO()
    serve(
        Server(Context.create(tmp_path)),
        io.BytesIO(
            b"x" * (MAX_MESSAGE + 8) + b'\n{"jsonrpc":"2.0","id":2,"method":"initialize"}\n'
        ),
        out,
    )
    rows = [json.loads(line) for line in out.getvalue().splitlines()]
    assert len(rows) == 2 and rows[0]["error"]["code"] == -32600
    assert rows[1]["id"] == 2 and "result" in rows[1]


def test_ordinary_worker_mutations_do_not_import_the_optional_native_ui(tmp_path):
    script = r"""
import importlib.abc
import json
import sys
from pathlib import Path

class ExecutionSnapshot(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname == "harness.native_ui" or fullname.startswith("harness.native_ui."):
            raise ModuleNotFoundError("UI modules are outside the execution snapshot")

sys.meta_path.insert(0, ExecutionSnapshot())
from harness.db import connect
from harness.controller import HarnessController
conn = connect(Path(sys.argv[1]))
controller = HarnessController(conn)
task = controller.create_task("Preserve the worker mutation boundary", "trivial")
assert controller.get_task(task.id).request == "Preserve the worker mutation boundary"
assert not any(name.startswith("harness.native_ui") for name in sys.modules)
conn.close()
print(json.dumps({"task": task.id, "created": True}))
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path / "worker.db")],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["created"] is True
