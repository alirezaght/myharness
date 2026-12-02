"""Chromium drives the packaged MCP Apps resource through the SDK host bridge."""

# Embedded JavaScript and HTML assertions are intentionally kept intact for Chromium.
# E501 on this fixture mostly reports those browser-language expressions, not Python structure.
# ruff: noqa: E501

import base64
import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

import pytest

from tests.chrome_cdp import chrome_page
from tests.test_dashboard_approval import approval_task
from tests.test_dashboard_comments import EDGE

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/native_ui_browser_fixture"
RESOURCE = "ui://harness/review/v1.html"
REVERSE_EDGE = "connection:local-server->browser"
EXPECTED_MODIFIED_PLAN = "Design entries become a structured model with stable ids (E4)."
ORIGINAL_PLAN_STATEMENT = "Design entries become a structured model (E4)."
pytestmark = [pytest.mark.browser]


class ForegroundMcp:
    def __init__(
        self,
        project,
        db_path,
        *,
        owner_controls=True,
        hook_dir=None,
        launch_record=None,
        launch_state="ready",
        extra_env=None,
    ):
        flags = ["--provider", "codex", "--in-session"]
        if owner_controls:
            flags.append("--app-authority")
        env = {**os.environ, **(extra_env or {}), "PYTHONPATH": str(ROOT)}
        if hook_dir:
            env["PYTHONPATH"] = str(ROOT) + os.pathsep + str(hook_dir)
            env["NATIVE_FIXTURE_LAUNCH"] = str(launch_record)
            env["NATIVE_FIXTURE_LAUNCH_STATE"] = launch_state
        self.process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "harness.native_ui",
                "--project",
                str(project),
                "--db",
                str(db_path),
                *flags,
            ],
            cwd=ROOT,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self.ident = 0
        self.lock = threading.Lock()
        initialized = self.request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {
                    "extensions": {
                        "io.modelcontextprotocol/ui": {"mimeTypes": ["text/html;profile=mcp-app"]}
                    }
                },
                "clientInfo": {"name": "fixture", "version": "1"},
            },
        )
        assert initialized["result"]["protocolVersion"] == "2025-06-18"
        self.notify("notifications/initialized", {})

    def request(self, method, params):
        with self.lock:
            self.ident += 1
            ident = self.ident
            assert self.process.stdin and self.process.stdout
            self.process.stdin.write(
                json.dumps({"jsonrpc": "2.0", "id": ident, "method": method, "params": params})
                + "\n"
            )
            self.process.stdin.flush()
            row = json.loads(self.process.stdout.readline())
            assert row.get("id") == ident, row
            return row

    def notify(self, method, params):
        assert self.process.stdin
        self.process.stdin.write(
            json.dumps({"jsonrpc": "2.0", "method": method, "params": params}) + "\n"
        )
        self.process.stdin.flush()

    def close(self):
        if self.process.stdin:
            self.process.stdin.close()
        self.process.terminate()
        self.process.wait(timeout=15)


class AppFixture:
    def __init__(self, backend, task, bridge_path):
        self.backend = backend
        self.bridge_path = bridge_path
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                path = urlparse(self.path).path
                if path == "/":
                    body = b"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Host bridge fixture</title>
<style>body{margin:0;font:14px system-ui} iframe{display:block;width:100%;height:100vh;border:0}</style>
<iframe id="review-app" title="Harness native review" src="about:blank"></iframe>
<script type="module" src="/bridge.js"></script>"""

                    content_type = "text/html; charset=utf-8"
                elif path == "/bridge.js":
                    body = (FIXTURE / "host.bundle.js").read_bytes()
                    content_type = "text/javascript; charset=utf-8"
                elif path == "/resource":
                    result = owner.backend.request("resources/read", {"uri": RESOURCE})["result"]
                    body = result["contents"][0]["text"].encode()
                    content_type = "text/html;profile=mcp-app; charset=utf-8"
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                if urlparse(self.path).path != "/rpc":
                    self.send_error(404)
                    return
                params = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                response = owner.backend.request("tools/call", params)
                body = json.dumps(response.get("result", response.get("error"))).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/?task={task}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def _capture(page, filename):
    result = page.call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})
    Path(filename).parent.mkdir(parents=True, exist_ok=True)
    Path(filename).write_bytes(base64.b64decode(result["data"]))


def _click(page, selector):
    rect = page.evaluate(f"""(() => {{const d=document.querySelector('#review-app').contentDocument;
      const n=d.querySelector({json.dumps(selector)}); if(!n) return null;
      n.scrollIntoView({{block:'center'}}); const r=n.getBoundingClientRect(); return {{x:r.left+r.width/2,y:r.top+r.height/2}}}})()""")
    assert rect and rect["x"] < page.evaluate("innerWidth")
    for event in ("mousePressed", "mouseReleased"):
        page.call(
            "Input.dispatchMouseEvent",
            {"type": event, "x": rect["x"], "y": rect["y"], "button": "left", "clickCount": 1},
        )


def test_chromium_sdk_host_renders_effective_plan_and_directional_comment_controls(
    db_path, sample_repo, tmp_path
):
    task = approval_task(db_path, sample_repo)
    backend = ForegroundMcp(sample_repo, db_path)
    fixture = AppFixture(backend, task, FIXTURE / "host.bundle.js")
    screenshot_dir = Path(
        os.environ.get("HARNESS_DASHBOARD_SCREENSHOT_DIR", tmp_path / "screenshots")
    )
    try:
        with chrome_page(tmp_path / "chrome-wide", 1280, 900) as page:
            exceptions = []
            record = page._record
            page._record = lambda message: (
                exceptions.append(message)
                if message.get("method") in {"Runtime.exceptionThrown", "Log.entryAdded"}
                else None,
                record(message),
            )
            page.open(fixture.url, "document.readyState === 'complete'")
            try:
                page.wait_for(
                    "document.querySelector('#review-app')?.contentDocument?.querySelector('#review h1')?.textContent === 'Harness review'",
                    8,
                )
            except AssertionError as error:
                evidence = page.evaluate("""(() => ({hostEvents:window.__hostEvents,
                  iframe:document.querySelector('#review-app')?.contentDocument?.body?.innerText,
                  iframeUrl:document.querySelector('#review-app')?.contentWindow?.location?.href,
                  title:document.title}))()""")
                raise AssertionError(
                    f"SDK host bridge did not render; boundary evidence={evidence}; exceptions={exceptions}; network={page.requests}"
                ) from error
            wide = page.evaluate("""(() => {const d=document.querySelector('#review-app').contentDocument;
              return {text:d.querySelector('#review').innerText,
                overflow:d.documentElement.scrollWidth>d.defaultView.innerWidth,
                edges:[...d.querySelectorAll('#review svg g[role=button]')].map(x=>({label:x.getAttribute('aria-label'),focus:x.getAttribute('data-focus'),text:x.textContent})),
                options:[...d.querySelectorAll('#review select option')].map(x=>x.value)};})()""")
            assert wide["overflow"] is False
            page.evaluate(f"""(() => {{const d=document.querySelector('#review-app').contentDocument;
              const n=[...d.querySelectorAll('#review svg g[data-focus]')].find(x=>x.dataset.focus.endsWith({json.dumps(EDGE)}));
              n.scrollIntoView({{block:'center'}}); n.focus();}})()""")
            wide_focus = page.evaluate(f"""(() => {{const d=document.querySelector('#review-app').contentDocument;
              const n=[...d.querySelectorAll('#review svg g[data-focus]')].find(x=>x.dataset.focus.endsWith({json.dumps(EDGE)}));
              return {{active:d.activeElement===n,outline:d.defaultView.getComputedStyle(n).outlineWidth,
                label:n.getAttribute('aria-label'),text:n.textContent,focus:n.getAttribute('data-focus')}};}})()""")
            _capture(page, screenshot_dir / "native-review-1280w-edge.png")
            page.evaluate("""(() => {const d=document.querySelector('#review-app').contentDocument;
              [...d.querySelectorAll('#review h2')].find(x=>x.textContent==='Review and approve').scrollIntoView();
              d.querySelector('#native-review-confirm').focus();})()""")
            _capture(page, screenshot_dir / "native-review-1280w-approval.png")
            assert wide_focus["active"] and wide_focus["outline"] != "0px"
            assert wide_focus["focus"].endswith(EDGE)
            assert wide_focus["text"] and wide_focus["text"] in wide_focus["label"]
            assert "Browser -> Local Server" in wide_focus["label"]
            assert EXPECTED_MODIFIED_PLAN in wide["text"]
            assert ORIGINAL_PLAN_STATEMENT not in wide["text"]
            assert any(
                row["focus"].endswith(EDGE) and row["text"] in row["label"] for row in wide["edges"]
            )
            assert any(
                row["focus"].endswith(REVERSE_EDGE) and row["text"] in row["label"]
                for row in wide["edges"]
            )
            assert EDGE in wide["options"] and REVERSE_EDGE in wide["options"]
            _click(page, f'#review svg g[data-focus$="{EDGE}"]')
            assert (
                page.evaluate(
                    "document.querySelector('#review-app').contentDocument.querySelector('#review select').value"
                )
                == EDGE
            )
            page.call(
                "Emulation.setDeviceMetricsOverride",
                {"width": 390, "height": 844, "deviceScaleFactor": 1, "mobile": True},
            )
            page.wait_for("document.querySelector('#review-app').contentWindow.innerWidth === 390")
            narrow = page.evaluate("""(() => {const d=document.querySelector('#review-app').contentDocument;
              return {overflow:d.documentElement.scrollWidth>d.defaultView.innerWidth,
                color:d.defaultView.getComputedStyle(d.querySelector('#review h1')).color,
                diagramWidth:d.querySelector('#review .diagram').clientWidth,
                diagramScroll:d.querySelector('#review .diagram').scrollWidth};})()""")
            page.evaluate(f"""(() => {{const d=document.querySelector('#review-app').contentDocument;
              const n=[...d.querySelectorAll('#review svg g[data-focus]')].find(x=>x.dataset.focus.endsWith({json.dumps(REVERSE_EDGE)}));
              n.scrollIntoView({{block:'center'}}); n.focus();}})()""")
            narrow_focus = page.evaluate(f"""(() => {{const d=document.querySelector('#review-app').contentDocument;
              const n=[...d.querySelectorAll('#review svg g[data-focus]')].find(x=>x.dataset.focus.endsWith({json.dumps(REVERSE_EDGE)}));
              return {{active:d.activeElement===n,outline:d.defaultView.getComputedStyle(n).outlineWidth,
                label:n.getAttribute('aria-label'),text:n.textContent,focus:n.getAttribute('data-focus')}};}})()""")
            _capture(page, screenshot_dir / "native-review-390w-edge.png")
            page.evaluate("""(() => {const d=document.querySelector('#review-app').contentDocument;
              [...d.querySelectorAll('#review h2')].find(x=>x.textContent==='Review and approve').scrollIntoView();
              d.querySelector('#native-review-confirm').focus();})()""")
            _capture(page, screenshot_dir / "native-review-390w-approval.png")
            assert narrow["overflow"] is False
            assert narrow["diagramScroll"] >= narrow["diagramWidth"]
            assert narrow["color"]
            assert narrow_focus["active"] and narrow_focus["outline"] != "0px"
            assert narrow_focus["text"] and narrow_focus["text"] in narrow_focus["label"]
            assert "Local Server -> Browser" in narrow_focus["label"]
            assert narrow_focus["focus"].endswith(REVERSE_EDGE)
    finally:
        fixture.close()
        backend.close()


def test_chromium_distinguishes_approved_change_illustration_from_comment_targets(
    controller, db_path, sample_repo, monkeypatch, tmp_path
):
    from harness.change_diagrams import publish
    from harness.execution_store import get_execution
    from tests.test_change_diagrams import approved_with_prose, content

    task, execution_id, refs = approved_with_prose(controller, sample_repo, monkeypatch)
    execution = get_execution(controller.conn, execution_id)
    publish(controller, execution, content(controller, execution, refs))
    backend = ForegroundMcp(sample_repo, db_path)
    fixture = AppFixture(backend, task, FIXTURE / "host.bundle.js")
    frame = "document.querySelector('#review-app').contentDocument"
    try:
        with chrome_page(tmp_path / "chrome-change-map", 1280, 900) as page:
            page.open(fixture.url, "document.readyState === 'complete'")
            page.wait_for(
                f"{frame}.querySelector('[data-change-map] h3')?.textContent === 'Signed callback changes'"
            )
            illustration = page.evaluate(f"""(() => {{const d={frame};
              const section=d.querySelector('[data-change-map]');
              return {{text:section.innerText,
                selectable:[...section.querySelectorAll('[data-change]')].map(n=>({{
                  label:n.getAttribute('aria-label'),change:n.getAttribute('data-change'),
                  inferred:n.getAttribute('data-inferred'),focus:n.getAttribute('data-focus')}})),
                commentTargets:[...d.querySelectorAll('select[aria-label=\"Comment on component or relationship\"] option')].map(n=>n.value)}};}})()""")
            assert "Signed callback changes" in illustration["text"]
            assert "Planned change from the approved specification" in illustration["text"]
            edge = next(
                item for item in illustration["selectable"] if "daily import" in item["label"]
            )
            assert edge["change"] == "new" and edge["inferred"] == "true"
            assert "flow:notification-service->warehouse" not in illustration["commentTargets"]
            _click(page, '[data-change-map] [aria-label*="daily import"]')
            detail = page.evaluate(f"{frame}.querySelector('[data-change-map-detail]').innerText")
            assert "new · inferred relationship" in detail
            assert "Illustrative storage boundary inferred from daily warehouse import" in detail
            assert refs[1] in detail
            _capture(
                page,
                Path(os.environ.get("HARNESS_DASHBOARD_SCREENSHOT_DIR", tmp_path / "screenshots"))
                / "native-change-map-1280w.png",
            )
    finally:
        fixture.close()
        backend.close()


def _frame_doc(page):
    return "document.querySelector('#review-app').contentDocument"


def _click_question_action(page, question_id, text):
    rect = page.evaluate(f"""(() => {{const d={_frame_doc(page)};
      const article=[...d.querySelectorAll('article')].find(a=>a.querySelector('small')?.textContent.startsWith({json.dumps(f"Q{question_id} ·")}));
      const n=[...article.querySelectorAll('button')].find(x=>x.textContent==={json.dumps(text)});
      if(!n) return null; n.scrollIntoView({{block:'center'}}); const r=n.getBoundingClientRect();
      return {{x:r.left+r.width/2,y:r.top+r.height/2}};}})()""")
    assert rect
    for event in ("mousePressed", "mouseReleased"):
        page.call(
            "Input.dispatchMouseEvent",
            {"type": event, "x": rect["x"], "y": rect["y"], "button": "left", "clickCount": 1},
        )


def _click_text(page, text):
    rect = page.evaluate(f"""(() => {{const d={_frame_doc(page)};
      const n=[...d.querySelectorAll('button')].find(x=>x.textContent==={json.dumps(text)});
      if(!n) return null; n.scrollIntoView({{block:'center'}}); const r=n.getBoundingClientRect();
      return {{x:r.left+r.width/2,y:r.top+r.height/2}};}})()""")
    assert rect
    for event in ("mousePressed", "mouseReleased"):
        page.call(
            "Input.dispatchMouseEvent",
            {"type": event, "x": rect["x"], "y": rect["y"], "button": "left", "clickCount": 1},
        )


def _set_comment_field(page, value):
    page.evaluate(f"""(() => {{const d={_frame_doc(page)};
      const input=d.querySelector('textarea[aria-label="Diagram comment"]');
      input.value={json.dumps(value)}; input.dispatchEvent(new Event('input',{{bubbles:true}}));
      return input.value;}})()""")


def _select_edge(page, edge):
    page.evaluate(f"""(() => {{const d={_frame_doc(page)};
      const picker=d.querySelector('select[aria-label="Comment on component or relationship"]');
      picker.value={json.dumps(edge)}; picker.dispatchEvent(new Event('change',{{bubbles:true}}));}})()""")


def test_chromium_comment_selection_and_refresh_preserve_the_draft_for_both_directions(
    db_path, sample_repo, tmp_path
):
    task = approval_task(db_path, sample_repo)
    backend = ForegroundMcp(sample_repo, db_path)
    fixture = AppFixture(backend, task, FIXTURE / "host.bundle.js")
    screenshot_dir = Path(
        os.environ.get("HARNESS_DASHBOARD_SCREENSHOT_DIR", tmp_path / "screenshots")
    )
    try:
        with chrome_page(tmp_path / "chrome-comments", 1280, 900) as page:
            page.open(fixture.url, "document.readyState === 'complete'")
            page.wait_for(
                "document.querySelector('#review-app')?.contentDocument?.querySelector('#review h1')?.textContent === 'Harness review'"
            )
            _click(page, f'#review svg g[data-focus$="{EDGE}"]')
            assert (
                page.evaluate(
                    f"{_frame_doc(page)}.querySelector('select[aria-label=\\\"Comment on component or relationship\\\"]').value"
                )
                == EDGE
            )
            _set_comment_field(page, "draft survives refresh")
            _click_text(page, "Refresh")
            page.wait_for(
                f"{_frame_doc(page)}.querySelector('[role=status]')?.textContent === 'Refreshed.'"
            )
            pending = page.evaluate(
                f"{_frame_doc(page)}.querySelector('textarea[aria-label=\\\"Diagram comment\\\"]').value"
            )
            assert pending == "draft survives refresh"
            _set_comment_field(page, "browser points to server")
            _click_text(page, "Add comment")
            page.wait_for(
                f"{_frame_doc(page)}.querySelector('#review').innerText.includes('browser points to server')"
            )
            _select_edge(page, REVERSE_EDGE)
            assert (
                page.evaluate(
                    f"{_frame_doc(page)}.querySelector('select[aria-label=\\\"Comment on component or relationship\\\"]').value"
                )
                == REVERSE_EDGE
            )
            _set_comment_field(page, "server points back to browser")
            _click_text(page, "Add comment")
            page.wait_for(
                f"{_frame_doc(page)}.querySelector('#review').innerText.includes('server points back to browser')"
            )
        import sqlite3

        with sqlite3.connect(db_path) as connection:
            rows = connection.execute(
                "SELECT element_id,text,diagram_version FROM comments ORDER BY id"
            ).fetchall()
        assert rows == [
            (EDGE, "browser points to server", 1),
            (REVERSE_EDGE, "server points back to browser", 1),
        ]
        with chrome_page(tmp_path / "chrome-disconnected-draft", 390, 844) as page:
            page.open(fixture.url, "document.readyState === 'complete'")
            page.wait_for(
                f"{_frame_doc(page)}.querySelector('#review h1')?.textContent === 'Harness review'"
            )
            _select_edge(page, EDGE)
            _set_comment_field(page, "keep this unsaved comment")
            page.call("Network.enable")
            page.call(
                "Network.emulateNetworkConditions",
                {
                    "offline": True,
                    "latency": 0,
                    "downloadThroughput": 0,
                    "uploadThroughput": 0,
                },
            )
            _click_text(page, "Add comment")
            page.wait_for(
                f"{_frame_doc(page)}.querySelector('[role=alert]')?.textContent.includes('Connection lost. Your pending edits remain here.')"
            )
            observed = page.evaluate(f"""(() => {{const d={_frame_doc(page)};
              return {{alert:d.querySelector('[role=alert]')?.textContent,
                draft:d.querySelector('textarea[aria-label=\"Diagram comment\"]').value,
                disabled:[...d.querySelectorAll('button')].find(x=>x.textContent==='Add comment')?.disabled}};}})()""")
            assert "Connection lost. Your pending edits remain here." in observed["alert"]
            assert observed["draft"] == "keep this unsaved comment"
            assert observed["disabled"] is True
            page.evaluate(
                f"{_frame_doc(page)}.querySelector('[role=alert]').scrollIntoView({{block:'center'}})"
            )
            _capture(page, screenshot_dir / "native-comment-disconnected-alert.png")
            page.evaluate(
                f"{_frame_doc(page)}.querySelector('textarea[aria-label=\"Diagram comment\"]').scrollIntoView({{block:'center'}})"
            )
            _capture(page, screenshot_dir / "native-comment-disconnected-draft.png")
        with sqlite3.connect(db_path) as connection:
            rows_after_failure = connection.execute(
                "SELECT element_id,text,diagram_version FROM comments ORDER BY id"
            ).fetchall()
        assert rows_after_failure == rows
    finally:
        fixture.close()
        backend.close()


def test_chromium_answers_a_selected_nonfirst_interview_question_and_persists_it(
    controller, db_path, tmp_path
):
    import sqlite3

    from tests.test_dashboard_interview_recovery import interview_fixture

    service, first, selected = interview_fixture(controller, tmp_path)
    task = service.task_id
    backend = ForegroundMcp(tmp_path, db_path)
    fixture = AppFixture(backend, task, FIXTURE / "host.bundle.js")
    try:
        with chrome_page(tmp_path / "chrome-answer", 1280, 900) as page:
            page.open(fixture.url, "document.readyState === 'complete'")
            page.wait_for(
                "document.querySelector('#review-app')?.contentDocument?.querySelector('#review h1')?.textContent === 'Harness review'"
            )
            frame = "document.querySelector('#review-app').contentDocument"
            answer = "Keep archived records in the report"
            answer_selector = f'textarea[aria-label="Answer question {selected.id}"]'
            assert page.evaluate(f"{frame}.querySelector({json.dumps(answer_selector)}) !== null")
            page.evaluate(f"""(() => {{const d={frame}; const n=d.querySelector({json.dumps(answer_selector)});
              n.value={json.dumps(answer)}; n.dispatchEvent(new Event('input',{{bubbles:true}}));}})()""")
            _click_question_action(page, selected.id, "Save answer")
            page.wait_for(
                f"{frame}.querySelector('[role=status]')?.textContent === 'Saved.' || {frame}.querySelector('[role=alert]')"
            )
            observed = page.evaluate(f"""(() => {{const d={frame};
              const article=[...d.querySelectorAll('article')].find(a=>a.querySelector('small')?.textContent.startsWith({json.dumps(f"Q{selected.id} ·")}));
              return {{status:d.querySelector('[role=status]')?.textContent,
                alert:d.querySelector('[role=alert]')?.textContent, question:article?.innerText}};}})()""")
            assert observed["status"] == "Saved.", observed
            assert answer in observed["question"]
        with sqlite3.connect(db_path) as connection:
            selected_answer = connection.execute(
                "SELECT status,answer FROM questions WHERE id=?", (selected.id,)
            ).fetchone()
            untouched = connection.execute(
                "SELECT status,answer FROM questions WHERE id=?", (first.id,)
            ).fetchone()
        assert selected_answer == ("answered", answer)
        assert untouched == ("open", None)
    finally:
        fixture.close()
        backend.close()


def _prepare_addressed_comments(db_path, task):
    from harness.comments import CommentService
    from harness.dashboard.view import open_state

    with open_state(db_path) as controller:
        service = CommentService(controller, task)
        service.diagrams.sync()
        addressed = []
        for edge, text in (
            (EDGE, "Check browser to server direction"),
            (REVERSE_EDGE, "Check server to browser direction"),
        ):
            comment = service.add(1, edge, "correction", text)[0]
            service.address(comment.id, 1)
            addressed.append(comment.id)
    return addressed


def _provider_launch_fixture(tmp_path):
    shim = tmp_path / "provider-fixture"
    shim.mkdir()
    launch_record = tmp_path / "launch.json"
    (shim / "sitecustomize.py").write_text("""
import json, os
import harness.execution_initialization
from harness.execution_in_session import continuation
from harness.execution_store import bind_al_run, get_execution, update_owned

def fixture_initialize(controller, execution, package, envelope):
    row = get_execution(controller.conn, execution["id"])
    if os.environ["NATIVE_FIXTURE_LAUNCH_STATE"] == "unavailable":
        with open(os.environ["NATIVE_FIXTURE_LAUNCH"], "w") as stream:
            json.dump({"task": row["task_id"], "host": row["host"], "error": "fixture provider unavailable"}, stream)
        raise OSError("fixture provider unavailable")
    run_id = "run-native-browser-fixture"
    bind_al_run(controller.conn, row["id"], row["al_session_id"], run_id)
    update_owned(controller.conn, row["id"], row["worker_token"], status="Running")
    row = get_execution(controller.conn, row["id"])
    follow = continuation(controller.conn, row)
    with open(os.environ["NATIVE_FIXTURE_LAUNCH"], "w") as stream:
        json.dump({"task": row["task_id"], "host": row["host"], "instruction": follow["instruction"]}, stream)
    return {"al_session_id": row["al_session_id"], "al_run_id": run_id}

harness.execution_initialization.initialize_execution = fixture_initialize
""")
    return shim, launch_record


def _native_execution_environment(project, home):
    import shutil

    package_root = ROOT / "plugins/myharness/vendor/al/codex"
    skill = project / ".agents/skills/al"
    roles = project / ".codex/agents"
    skill.parent.mkdir(parents=True, exist_ok=True)
    roles.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(package_root / "skills/al", skill)
    shutil.copytree(package_root / "agents", roles)
    home.mkdir()
    env = {
        **os.environ,
        "HOME": str(home),
        "HARNESS_HOME": str(home / "harness-data"),
        "HARNESS_PLUGIN": "1",
    }
    result = subprocess.run(
        [sys.executable, str(ROOT / "plugins/myharness/scripts/alctl")],
        env=env | {"MYHARNESS_ALCTL_ENSURE_ONLY": "1"},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    env["HARNESS_ALCTL"] = result.stdout.strip()
    return env


def test_chromium_rejects_stale_spec_approval_without_recording_or_launching(
    db_path, sample_repo, tmp_path
):
    import sqlite3

    from harness.authoring import AuthoringService
    from harness.dashboard.view import open_state

    task = approval_task(db_path, sample_repo)
    shim, launch_record = _provider_launch_fixture(tmp_path)
    backend = ForegroundMcp(sample_repo, db_path, hook_dir=shim, launch_record=launch_record)
    fixture = AppFixture(backend, task, FIXTURE / "host.bundle.js")
    frame = "document.querySelector('#review-app').contentDocument"
    try:
        with chrome_page(tmp_path / "chrome-stale", 1280, 1000) as page:
            page.open(fixture.url, "document.readyState === 'complete'")
            page.wait_for(
                "document.querySelector('#review-app')?.contentDocument?.querySelector('#review h1')?.textContent === 'Harness review'"
            )
            visible_hash = page.evaluate(f"""(() => {{const d={frame};
              return [...d.querySelectorAll('small')].map(n=>n.textContent).find(t=>t.startsWith('Specification '));}})()""")
            assert "Specification sha256:" in visible_hash
            _click(page, "#native-review-confirm")
            assert page.evaluate(f"{frame}.querySelector('#native-approve').disabled") is False
            with open_state(db_path) as controller:
                service = AuthoringService(controller, sample_repo, task)
                base = service.store.base()
                service.save_spec(
                    expected=base,
                    request_id="native-stale-spec-approval",
                    body="## Updated after the component opened\n\nRetain the sample flow.\n",
                )
            _click_text(page, "Approve and implement")
            page.wait_for(
                f"{frame}.querySelector('[role=alert]')?.textContent.toLowerCase().includes('reload')"
            )
            alert = page.evaluate(f"{frame}.querySelector('[role=alert]').textContent")
            assert "reload" in alert.lower()
        with sqlite3.connect(db_path) as connection:
            approvals = connection.execute(
                "SELECT COUNT(*) FROM approvals WHERE task_id=?", (task,)
            ).fetchone()[0]
        assert approvals == 0
        assert not launch_record.exists()
    finally:
        fixture.close()
        backend.close()


def test_chromium_requires_confirmation_then_approves_the_reviewed_input_once(
    db_path, sample_repo, tmp_path
):
    import sqlite3

    task = approval_task(db_path, sample_repo)
    comment_ids = _prepare_addressed_comments(db_path, task)
    shim, launch_record = _provider_launch_fixture(tmp_path)
    backend = ForegroundMcp(
        sample_repo,
        db_path,
        hook_dir=shim,
        launch_record=launch_record,
        extra_env=_native_execution_environment(sample_repo, tmp_path / "codex-home"),
    )
    fixture = AppFixture(backend, task, FIXTURE / "host.bundle.js")
    frame = "document.querySelector('#review-app').contentDocument"
    try:
        with chrome_page(tmp_path / "chrome-approve", 1280, 1000) as page:
            page.open(fixture.url, "document.readyState === 'complete'")
            page.wait_for(
                "document.querySelector('#review-app')?.contentDocument?.querySelector('#review h1')?.textContent === 'Harness review'"
            )
            visible_hash = page.evaluate(f"""(() => {{const d={frame};
              return [...d.querySelectorAll('small')].map(n=>n.textContent).find(t=>t.startsWith('Specification '));}})()""")
            assert "Specification sha256:" in visible_hash
            for index in range(len(comment_ids)):
                _click_text(page, "Resolve comment")
                page.wait_for(
                    f"[...{frame}.querySelectorAll('article small')].filter(n=>n.textContent.includes('resolved')).length >= {index + 1}"
                )
            assert page.evaluate(f"{frame}.querySelector('#native-approve').disabled") is True
            _click_text(page, "Approve and implement")
            assert page.evaluate(f"{frame}.querySelector('#native-approve').disabled") is True
            assert not launch_record.exists()
            _click(page, "#native-review-confirm")
            assert page.evaluate(f"{frame}.querySelector('#native-review-confirm').checked") is True
            assert page.evaluate(f"{frame}.querySelector('#native-approve').disabled") is False
            _click_text(page, "Approve and implement")
            page.wait_for(
                f"{frame}.querySelector('#review').innerText.includes('Specification approved.')"
            )
            page.wait_for(f"Boolean({frame}.querySelector('[data-approval-outcome]'))")
            outcome = page.evaluate(f"{frame}.querySelector('[data-approval-outcome]').innerText")
            assert "AL initialization · Running" in outcome
            instruction = json.loads(launch_record.read_text())["instruction"]
            assert instruction in outcome
        with sqlite3.connect(db_path) as connection:
            statuses = connection.execute(
                "SELECT status FROM comments WHERE id IN (?,?) ORDER BY id", comment_ids
            ).fetchall()
            rows = connection.execute(
                "SELECT COUNT(*),MIN(content_hash),MAX(content_hash) FROM approvals WHERE task_id=?",
                (task,),
            ).fetchone()
        assert statuses == [("resolved",), ("resolved",)]
        assert rows[0] == 1 and rows[1] == rows[2]
        assert rows[1] == visible_hash.split()[1]
        launch = json.loads(launch_record.read_text())
        assert launch["task"] == task and launch["host"] == "codex"
        assert launch["instruction"] in outcome
    finally:
        fixture.close()
        backend.close()


def test_chromium_preserves_approval_when_in_session_initialization_is_unavailable(
    db_path, sample_repo, tmp_path
):
    import sqlite3

    task = approval_task(db_path, sample_repo)
    comment_ids = _prepare_addressed_comments(db_path, task)
    shim, launch_record = _provider_launch_fixture(tmp_path)
    backend = ForegroundMcp(
        sample_repo,
        db_path,
        hook_dir=shim,
        launch_record=launch_record,
        launch_state="unavailable",
        extra_env=_native_execution_environment(sample_repo, tmp_path / "codex-home"),
    )
    fixture = AppFixture(backend, task, FIXTURE / "host.bundle.js")
    frame = "document.querySelector('#review-app').contentDocument"
    try:
        with chrome_page(tmp_path / "chrome-launch-unavailable", 1280, 1000) as page:
            page.open(fixture.url, "document.readyState === 'complete'")
            page.wait_for(
                "document.querySelector('#review-app')?.contentDocument?.querySelector('#review h1')?.textContent === 'Harness review'"
            )
            for index in range(len(comment_ids)):
                _click_text(page, "Resolve comment")
                page.wait_for(
                    f"[...{frame}.querySelectorAll('article small')].filter(n=>n.textContent.includes('resolved')).length >= {index + 1}"
                )
            _click(page, "#native-review-confirm")
            _click_text(page, "Approve and implement")
            page.wait_for(
                f"{frame}.querySelector('[data-approval-outcome] [role=alert]')?.textContent.includes('Unavailable')"
            )
            failure = page.evaluate(f"{frame}.querySelector('[data-approval-outcome]').innerText")
            assert "AL initialization · Unavailable" in failure
            assert "fixture provider unavailable" in failure
            assert "The approval remains recorded." in failure
            assert "Current execution · Unavailable · in-session" in failure
            assert page.evaluate(
                f"Boolean({frame}.querySelector('[data-focus=\"approval-retry\"]'))"
            )
            page.evaluate(
                f"{frame}.querySelector('[data-approval-outcome]').scrollIntoView({{block:'center'}})"
            )
            _capture(
                page,
                Path(os.environ.get("HARNESS_DASHBOARD_SCREENSHOT_DIR", tmp_path / "screenshots"))
                / "native-review-launch-unavailable.png",
            )
            _click_text(page, "Retry AL initialization")
            page.wait_for(
                f"{frame}.querySelector('[data-approval-outcome] [role=alert]')?.textContent.includes('Unavailable')"
            )
        with sqlite3.connect(db_path) as connection:
            count = connection.execute(
                "SELECT COUNT(*) FROM approvals WHERE task_id=?", (task,)
            ).fetchone()[0]
        assert count == 1
    finally:
        fixture.close()
        backend.close()
