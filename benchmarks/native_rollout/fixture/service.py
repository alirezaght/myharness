"""Local synthetic HTTP adapter for the inventory domain."""

import json
from http.server import BaseHTTPRequestHandler, HTTPServer

from stock import adjust

items = {str(i): {"name": "same", "quantity": 2} for i in (1, 2)}


class Handler(BaseHTTPRequestHandler):
    def send(self, code, payload):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(payload).encode())

    def do_GET(self):
        item = items.get(self.path.removeprefix("/items/"))
        self.send(200 if item else 404, item or {})

    def do_PATCH(self):
        try:
            identifier = self.path.removeprefix("/items/")
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            item = adjust(items, identifier, body["delta"])
        except KeyError:
            self.send(404, {})
        except ValueError:
            self.send(400, {})
        else:
            self.send(200, item)


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", 8080), Handler).serve_forever()
