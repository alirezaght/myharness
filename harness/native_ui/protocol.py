"""Bounded MCP stdio framing. Stdout carries JSON-RPC messages only."""

import json
import sys

MAX_MESSAGE = 2 * 1024 * 1024


class ProtocolError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def reject_constants(value):
    raise ValueError("Non-finite JSON value")


def serve(server, source=None, target=None):
    source = sys.stdin.buffer if source is None else source
    target = sys.stdout if target is None else target
    while True:
        line = source.readline(MAX_MESSAGE + 1)
        if not line:
            server.close()
            return
        request_id = None
        try:
            if len(line) > MAX_MESSAGE:
                # Drain one rejected frame without allocating its unbounded remainder.
                while line and not line.endswith(b"\n"):
                    line = source.readline(MAX_MESSAGE + 1)
                raise ProtocolError(-32600, "MCP message exceeds the size limit")
            message = json.loads(line, parse_constant=reject_constants)
            if isinstance(message, dict):
                request_id = message.get("id")
            result = server.request(message)
            if request_id is None:
                continue
            response = {"jsonrpc": "2.0", "id": request_id, "result": result}
        except ProtocolError as error:
            response = {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": error.code, "message": str(error)},
            }
        except (ValueError, TypeError, RecursionError, UnicodeError):
            response = {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32700, "message": "Invalid MCP JSON message"},
            }
        target.write(json.dumps(response, allow_nan=False) + "\n")
        target.flush()
