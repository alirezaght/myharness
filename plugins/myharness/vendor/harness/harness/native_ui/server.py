"""Task-bound MCP Apps tools; owner capabilities never enter model-visible output."""

import secrets
import shlex
import sqlite3
import time
from collections import OrderedDict
from dataclasses import replace
from importlib.resources import files

from harness.native_ui import actions
from harness.native_ui.protocol import ProtocolError

RESOURCE = "ui://harness/review/v1.html"
MIME = "text/html;profile=mcp-app"
TTL = 3600
MAX_COMPONENTS = 32


def schema(properties, required):
    return {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }


class Server:
    def __init__(self, context):
        self.context = context
        self.initialized = False
        self.render_ui = False
        self.ready = False
        self.components = OrderedDict()

    def close(self):
        self.components.clear()
        self.ready = False

    def request(self, message):
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            raise ProtocolError(-32600, "JSON-RPC 2.0 object required")
        method, params = message.get("method"), message.get("params", {})
        if not isinstance(params, dict):
            raise ProtocolError(-32602, "Object params required")
        ident = message.get("id")
        if ident is not None and (isinstance(ident, bool) or not isinstance(ident, (int, str))):
            raise ProtocolError(-32600, "Invalid request identity")
        if method == "initialize":
            if self.initialized:
                raise ProtocolError(-32600, "MCP connection already initialized")
            self.initialized = True
            requested = params.get("protocolVersion")
            supported = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}
            version = requested if requested in supported else "2025-11-25"
            caps = params.get("capabilities", {})
            if not isinstance(caps, dict) or not isinstance(caps.get("extensions", {}), dict):
                raise ProtocolError(-32602, "Invalid MCP client capabilities")
            extension = caps.get("extensions", {}).get("io.modelcontextprotocol/ui", {})
            qualified = (
                isinstance(extension, dict)
                and isinstance(extension.get("mimeTypes", []), list)
                and MIME in extension.get("mimeTypes", [])
            )
            self.render_ui = qualified
            self.context = replace(
                self.context, app_authority=self.context.app_authority and qualified
            )
            return {
                "protocolVersion": version,
                "capabilities": {
                    "tools": {},
                    "resources": {},
                    "extensions": {"io.modelcontextprotocol/ui": {"mimeTypes": [MIME]}},
                },
                "serverInfo": {"name": "harness-review", "version": "1.0.0"},
            }
        if not self.initialized:
            raise ProtocolError(-32000, "Initialize MCP before using the component")
        if method == "notifications/initialized":
            self.ready = True
            return {}
        if method == "ping":
            return {}
        if not self.ready:
            raise ProtocolError(-32000, "MCP initialized notification required")
        if method == "tools/list":
            return {"tools": self.tools()}
        if method == "resources/list":
            return {"resources": [{"uri": RESOURCE, "name": "Harness review", "mimeType": MIME}]}
        if method == "resources/read":
            if set(params) - {"uri", "_meta"} or params.get("uri") != RESOURCE:
                raise ProtocolError(-32602, "Unknown UI resource")
            if "_meta" in params and not isinstance(params["_meta"], dict):
                raise ProtocolError(-32602, "Unknown UI resource")
            html = files("harness.native_ui").joinpath("static/review.html").read_text()
            return {
                "contents": [
                    {
                        "uri": RESOURCE,
                        "mimeType": MIME,
                        "text": html,
                        "_meta": {
                            "ui": {"csp": {"connectDomains": [], "resourceDomains": []}},
                        },
                    }
                ]
            }
        if method == "tools/call":
            return self.call(params)
        raise ProtocolError(-32601, "Unsupported MCP method")

    def tools(self):
        string = {"type": "string"}
        return [
            {
                "name": "harness_open",
                "title": "Review Harness task",
                "description": (
                    "Open an existing task in this project's native owner review component."
                ),
                "inputSchema": schema({"task": string}, ["task"]),
                "annotations": {"readOnlyHint": True, "openWorldHint": False},
                "_meta": {"ui": {"resourceUri": RESOURCE, "visibility": ["model", "app"]}},
            },
            {
                "name": "harness_ui",
                "title": "Harness owner action",
                "description": (
                    "Component-only task controls. The model cannot invoke owner actions."
                ),
                "inputSchema": schema(
                    {
                        "capability": string,
                        "operation": {"type": "string", "enum": sorted(actions.OPERATIONS)},
                        "payload": {"type": "object"},
                    },
                    ["capability", "operation", "payload"],
                ),
                "annotations": {
                    "readOnlyHint": False,
                    "destructiveHint": True,
                    "idempotentHint": False,
                    "openWorldHint": False,
                },
                "_meta": {"ui": {"resourceUri": RESOURCE, "visibility": ["app"]}},
            },
        ]

    def _component(self, token):
        if not isinstance(token, str) or token not in self.components:
            raise ValueError("Component authority is missing; reopen the task")
        task, owner, expires = self.components[token]
        if expires < time.monotonic() or actions.owner(self.context, task) != owner:
            del self.components[token]
            raise ValueError("Component authority expired or ownership changed; reopen the task")
        return task, owner

    def _result(self, task, capability, status=200, result=None):
        view = actions.snapshot(self.context, task)
        return {
            "content": [{"type": "text", "text": "Harness task review updated."}],
            "structuredContent": {"task": task, "status": status},
            "isError": status >= 400,
            "_meta": {
                "harness": {
                    "capability": capability,
                    "snapshot": view,
                    "status": status,
                    "result": result or {},
                }
            },
        }

    def _fallback(self, task):
        argv = ["harness", "show", task]
        text = (
            "This client cannot render the Harness review component. "
            "In the selected project, run " + shlex.join(argv) + ". "
            "Use the same owner-configured HARNESS_DB or --db selection used to start Harness. "
            "The installed plugin's scripts/harness accepts the same arguments."
        )
        return {
            "content": [{"type": "text", "text": text}],
            "structuredContent": {
                "task": task,
                "status": 200,
                "continuation": {
                    "kind": "cli",
                    "argv": argv,
                    "configuration": "selected-project-and-startup-database",
                },
            },
            "isError": False,
        }

    def call(self, params):
        try:
            if set(params) - {"name", "arguments", "_meta"}:
                raise ValueError("Unknown tool parameters")
            arguments = params.get("arguments", {})
            if not isinstance(arguments, dict):
                raise ValueError("Object arguments required")
            if params.get("name") == "harness_open":
                if set(arguments) != {"task"} or not isinstance(arguments["task"], str):
                    raise ValueError("Existing task identity required")
                task = arguments["task"]
                owner = actions.owner(self.context, task)
                if not self.render_ui:
                    return self._fallback(task)
                capability = secrets.token_urlsafe(32)
                self.components[capability] = (task, owner, time.monotonic() + TTL)
                if len(self.components) > MAX_COMPONENTS:
                    self.components.popitem(last=False)
                return self._result(task, capability)
            if params.get("name") != "harness_ui" or set(arguments) != {
                "capability",
                "operation",
                "payload",
            }:
                raise ValueError("Unknown component tool or arguments")
            task, owner = self._component(arguments["capability"])
            status, result = actions.apply(
                self.context, task, owner, arguments["operation"], arguments["payload"]
            )
            return self._result(task, arguments["capability"], status, result)
        except (ValueError, LookupError, OSError, sqlite3.Error):
            # Domain conflicts use their safe adapter response. Internal paths and credentials
            # from an exception never become model-visible tool text.
            return {
                "isError": True,
                "content": [
                    {
                        "type": "text",
                        "text": "Harness component request refused. "
                        "Reopen the task or use the dashboard.",
                    }
                ],
            }
