"""A run's live view as a local page, for a host with a browser pane beside the chat and no
widget of its own (the Claude desktop app): `harness view [task]` prints its address.

The page is the widget (`widget.html`: Progress, Diagram, Summary); it asks this server for the
step list every 2 s, so it costs no model tokens. The server answers on 127.0.0.1 only, under a
random path only the printed address holds, and only to a request that names it by a local host
name. It returns what the widget's own server returns (`widget.snapshot`): Harness's live notes
and the progress files of the task folders they name. No writes other than its own note
(`live/viewer.json`, so a later `harness view` reuses it). It ends after IDLE seconds unasked.
"""

import json
import os
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

from . import widget
from .store import task_index

IDLE = 30 * 60  # seconds without a request: a page left open on a finished run asks no more
NOTE = "viewer.json"
STARTING = 10  # seconds to wait for a new server's address


def _note_path():
    return task_index().parent / "live" / NOTE


def respond(path, host, token, port, now=None):
    """(status, content type, body) for a GET of `path` sent to `host`."""
    if host not in (f"127.0.0.1:{port}", f"localhost:{port}"):
        return 403, "text/plain", b"forbidden"  # a page elsewhere that resolves its name to here
    parts = urlsplit(path)
    prefix = f"/{token}/"
    if not parts.path.startswith(prefix):
        return 404, "text/plain", b"not found"
    name = parts.path[len(prefix) :]
    if name == "":
        return 200, "text/html; charset=utf-8", (Path(__file__).parent / "widget.html").read_bytes()
    if name == "ping":
        return 200, "text/plain", b"harness view"
    if name == "view":
        query = parse_qs(parts.query)
        task = (query.get("task") or [None])[0] or None
        try:
            since = float((query.get("since") or [""])[0])
        except ValueError:
            since = None
        attempt = (query.get("attempt") or [None])[0]
        history = query.get("history") == ["true"]
        shot = widget.snapshot(task, since, now, history=history, attempt=attempt)
        return 200, "application/json", json.dumps(shot).encode()
    return 404, "text/plain", b"not found"


def serve(out=sys.stdout, idle=IDLE):
    """Serve until `idle` seconds pass without a request; print the address first."""
    token = secrets.token_urlsafe(16)
    last = [time.time()]

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - the name http.server calls
            last[0] = time.time()
            port = self.server.server_address[1]
            status, kind, body = respond(self.path, self.headers.get("Host", ""), token, port)
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # quiet: the page asks every 2 s
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    url = f"http://127.0.0.1:{server.server_address[1]}/{token}/"
    note = _note_path()
    try:
        note.parent.mkdir(parents=True, exist_ok=True)
        tmp = note.with_name(f".{NOTE}.{os.getpid()}")
        tmp.write_text(json.dumps(dict(url=url, pid=os.getpid())))
        tmp.chmod(0o600)  # the address is the key to the page
        tmp.replace(note)
    except OSError:
        pass
    print(url, file=out, flush=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        while time.time() - last[0] < idle:
            time.sleep(min(5.0, idle))
    finally:
        server.shutdown()
        try:
            if json.loads(note.read_text()).get("url") == url:
                note.unlink()
        except (OSError, ValueError):
            pass
    return 0


def running():
    """The address of a server already answering, or None."""
    try:
        url = str(json.loads(_note_path().read_text())["url"])
        if not url.startswith("http://127.0.0.1:"):
            return None
        with urlopen(url + "ping", timeout=2) as answer:  # noqa: S310 - 127.0.0.1 only, checked
            return url if answer.read() == b"harness view" else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def address(task=None):
    """The live view's address for `task` (none: the next or current run), starting the server in
    its own process group unless one already answers. None when it cannot start."""
    url = running()
    if not url:
        proc = subprocess.Popen(
            [sys.executable, "-m", "harness.core.viewer"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            start_new_session=True,
        )
        found = []
        reader = threading.Thread(target=lambda: found.append(proc.stdout.readline()), daemon=True)
        reader.start()
        reader.join(STARTING)
        url = found[0].strip() if found else ""
        if not url.startswith("http://127.0.0.1:"):
            proc.kill()
            return None
    return url + (f"?task={task}" if task else "")


if __name__ == "__main__":
    sys.exit(serve())
