"""P2-05: a real headless Chrome selects an element, writes a comment and sees every state.

The write tests serve a copy of the static files plus a test-only driver script (the CSP allows
no inline script), so the production files stay untouched. Skipped only when no Chrome/Chromium
is installed. Set HARNESS_DASHBOARD_SCREENSHOT_DIR to a directory to also save the comments view
(comments-1280w.png, comments-390w.png).
"""

import html
import json
import os
import re
import shutil
import sqlite3
from importlib.resources import as_file
from pathlib import Path
from urllib.parse import quote

import pytest

from harness.comments import CommentService
from harness.dashboard import server as server_module
from harness.dashboard.server import DashboardServer
from tests.test_dashboard import api, serve
from tests.test_dashboard_browser import CHROME, _dom, _headless
from tests.test_dashboard_diagrams import _sample, _state, _with
from tests.test_dashboard_diagrams_browser import _items

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(CHROME is None, reason="Chrome/Chromium not installed"),
]
RESULT = re.compile(r'<pre id="driver-result">(.*?)</pre>', re.DOTALL)
TEXT = "<b>wrong</b> arrow"

DRIVER_JS = r"""
const RESULT = {};
const WAIT_MS = 6000;

function finish(extra) {
  Object.assign(RESULT, extra);
  const pre = document.createElement("pre");
  pre.id = "driver-result";
  pre.textContent = JSON.stringify(RESULT);
  document.body.append(pre);
}

function waitFor(step, pred) {
  const started = Date.now();
  return new Promise((resolve, reject) => {
    const poll = () => {
      const value = pred();
      if (value) resolve(value);
      else if (Date.now() - started > WAIT_MS) reject(new Error(`timed out: ${step}`));
      else setTimeout(poll, 50);
    };
    poll();
  });
}

const byId = (id) => document.getElementById(id);

async function fill() {
  const selector = `#diagrams [data-element-id="${CSS.escape(DRIVE.element)}"]`;
  const group = await waitFor("load", () => document.querySelector(selector));
  group.dispatchEvent(new MouseEvent("click", { bubbles: true }));
  const kind = await waitFor("form", () => byId("comment-kind"));
  kind.value = DRIVE.kind;
  kind.dispatchEvent(new Event("change", { bubbles: true }));
  const text = byId("comment-text");
  text.value = DRIVE.text;
  text.dispatchEvent(new Event("input", { bubbles: true }));
  text.focus();
  return text;
}

async function drive() {
  const text = await fill();
  if (DRIVE.expect === "draft") {
    text.setSelectionRange(3, 5);
    const before = byId("main").firstElementChild;
    await waitFor("re-render", () => byId("main").firstElementChild !== before);
    const now = byId("comment-text");
    finish({ active: document.activeElement.id, text: now.value, kind: byId("comment-kind").value,
      start: now.selectionStart, end: now.selectionEnd, replaced: now !== text });
    return;
  }
  byId("comment-form").requestSubmit();
  if (DRIVE.expect === "added") {
    const item = await waitFor("added", () => [...document.querySelectorAll(
      '#comments li[data-status="open"]')].find((li) => li.textContent.includes(DRIVE.text)));
    finish({ added: item.textContent, cleared: byId("comment-text").value,
      panel: byId("diagram-selection").textContent });
    return;
  }
  const alert = await waitFor("refused", () => byId("diagrams").dataset.version
    === String(DRIVE.settle) && document.querySelector("#diagram-selection [role=alert]"));
  finish({ alert: alert.textContent, reload: !!byId("comment-reload"),
    text: byId("comment-text").value, kind: byId("comment-kind").value });
}

document.addEventListener("DOMContentLoaded", () => {
  drive().catch((error) => finish({ error: error.message }));
});
"""


@pytest.fixture(autouse=True)
def short_streams(monkeypatch):
    monkeypatch.setattr(DashboardServer, "stream_lifetime", 0.5)


def _driven(tmp_path: Path, monkeypatch, plan: dict) -> None:
    """Serve a copy of the static files whose page also loads driver.js (with the plan)."""
    copied = tmp_path / "static"
    with as_file(server_module.STATIC_DIR) as real:
        shutil.copytree(real, copied)
    (copied / "driver.js").write_text(
        f'"use strict";\nconst DRIVE = {json.dumps(plan)};\n{DRIVER_JS}', encoding="utf-8"
    )
    page = copied / "index.html"
    tag = '<script src="/static/app.js" defer></script>'
    source = page.read_text(encoding="utf-8")
    assert source.count(tag) == 1
    page.write_text(
        source.replace(tag, f'{tag}\n    <script src="/static/driver.js" defer></script>'),
        encoding="utf-8",
    )
    monkeypatch.setattr(server_module, "STATIC_DIR", copied)
    driver = {"/static/driver.js": ("driver.js", "text/javascript; charset=utf-8")}
    monkeypatch.setattr(server_module, "STATIC", server_module.STATIC | driver)


def _result(dom: str) -> dict:
    found = RESULT.search(dom)
    assert found, dom[-2000:]
    data = json.loads(html.unescape(found.group(1)))
    assert "error" not in data, data
    return data


def _connection(server: DashboardServer) -> str:
    return next(item["id"] for item in _items(server) if item["kind"] == "connection")


def _rows(db_path: Path) -> tuple[list[tuple], list[tuple]]:
    conn = sqlite3.connect(db_path)
    try:
        comments = conn.execute(
            "SELECT diagram_version, element_id, kind, text, status FROM comments ORDER BY id"
        ).fetchall()
        events = conn.execute(
            "SELECT kind, payload FROM events WHERE kind LIKE 'comment.%' ORDER BY id"
        ).fetchall()
        return comments, events
    finally:
        conn.close()


def test_headless_chrome_keeps_draft_and_focus_across_a_live_re_render(
    db_path, tmp_path, monkeypatch
):
    task_id = _sample(db_path)
    with serve(db_path, task_id) as server:
        element = _connection(server)
        _driven(tmp_path, monkeypatch, {"element": element, "kind": "clarification",
                                        "text": "half typed", "expect": "draft"})  # fmt: skip
        dom = _dom(server, tmp_path / "profile")
    result = _result(dom)
    assert result["replaced"] is True and result["active"] == "comment-text"
    assert (result["text"], result["kind"]) == ("half typed", "clarification")
    assert (result["start"], result["end"]) == (3, 5)
    assert _rows(db_path)[0] == []


def _comment_states(db_path: Path, task_id: str) -> None:
    """Version 1 gets an open, an addressed and a resolved comment."""

    def step(controller):
        service = CommentService(controller, task_id)
        edge = "connection:browser->local-server"
        service.add(1, edge, "correction", "<img src=x onerror=alert(1)> wrong arrow")
        addressed, _ = service.add(1, edge, "clarification", "which protocol?")
        service.address(addressed.id)
        resolved, _ = service.add(1, "component:web-dashboard", "redesign", "split\nthis")
        service.address(resolved.id)
        service.resolve(resolved.id)

    _with(db_path, step)


def _shots(server: DashboardServer, profile: Path, fragment: str) -> None:
    directory = os.environ.get("HARNESS_DASHBOARD_SCREENSHOT_DIR")
    if not directory:
        return
    Path(directory).mkdir(parents=True, exist_ok=True)
    for width, height in ((1280, 7000), (390, 14000)):
        shot = Path(directory) / f"comments-{width}w.png"
        result = _headless(
            profile / f"{width}", f"--window-size={width},{height}", f"--screenshot={shot}",
            f"{server.url}?workspace=design&tab=diagram{fragment}",
        )  # fmt: skip
        assert result.returncode == 0 and shot.is_file(), result.stderr


def test_headless_chrome_shows_every_comment_state_and_old_version_comments(db_path, tmp_path):
    task_id = _sample(db_path)
    edge = quote("connection:browser->local-server", safe="")
    with serve(db_path, task_id) as server:
        api(server)
        _comment_states(db_path, task_id)
        current = _dom(
            server, tmp_path / "profile", f"?workspace=design&tab=diagram#element={edge}"
        )
        _shots(server, tmp_path / "profile-shots", f"?workspace=design&tab=diagram#element={edge}")
        _state(db_path, task_id, "component Exporter")
        assert api(server)["task"]["diagrams"]["current"]["version"] == 2
        later = _dom(
            server,
            tmp_path / "profile-b",
            "?workspace=design&tab=diagram#element=component%3Aexporter",
        )
        old = _dom(
            server,
            tmp_path / "profile-c",
            f"?workspace=design&tab=diagram#version=1&element={edge}",
        )
    assert "<h3>Comments (open 1 · addressed 1 · resolved 1)</h3>" in current
    for status in ("open", "addressed", "resolved"):
        assert f'<li data-status="{status}"><p>#' in current
    assert "#1 · open · correction · connection Browser -&gt; Local Server" in current
    assert "&lt;img src=x onerror=alert(1)&gt; wrong arrow" in current and "<img" not in current
    assert '<p class="comment-text">split\nthis</p>' in current
    assert f'<a href="#element={edge}">show in diagram</a>' in current
    assert "<h5>Comments on this element in version 1</h5>" in current
    assert '<form id="comment-form">' in current
    for kind in ("clarification", "correction", "redesign"):
        assert f'<option value="{kind}">{kind}</option>' in current
    assert '<textarea id="comment-text" rows="4"></textarea>' in current
    comment_textarea = current.split('<textarea id="comment-text"', 1)[1].split(">", 1)[0]
    assert "maxlength" not in comment_textarea
    assert '<p class="diagram-status">showing: version 1 (current)</p>' in current

    assert "· version 1 (not current)" in later
    assert f'<a href="#version=1&amp;element={edge}">show in diagram</a>' in later
    assert "<p>no comments on this element yet</p>" in later and 'id="comment-form"' in later

    assert "showing: version 1 (not current)" in old and 'id="comment-form"' not in old
    assert "comments can be added only on the current version" in old
    assert '<li data-status="open"><p>#1 · open · correction</p>' in old


COMMENT_ACTIONS = """(() => {
    const items = [...document.querySelectorAll('#comments li[data-status]')];
    if (items.length < 3) return null;
    const offered = {};
    for (const item of items) {
        offered[item.dataset.status] = [...item.querySelectorAll('button')]
            .map(button => button.textContent.trim());
    }
    return offered;
})()"""


def test_each_comment_state_offers_only_its_legal_actions(db_path, tmp_path):
    """The browser never offers Address (the harness addresses comments, not the operator)."""
    from tests.chrome_cdp import chrome_page

    task_id = _sample(db_path)
    edge = quote("connection:browser->local-server", safe="")
    with serve(db_path, task_id) as server:
        api(server)
        _comment_states(db_path, task_id)
        with chrome_page(tmp_path / "actions") as page:
            offered = page.open(
                f"{server.url}?workspace=design&tab=diagram#element={edge}", COMMENT_ACTIONS
            )
            page.settle()
            writes = [r for r in page.requests if r["method"] != "GET"]
    assert offered == {"open": [], "addressed": ["Resolve", "Re-open"], "resolved": ["Re-open"]}
    assert writes == []


def _pointer_target(call, selector, *, label=False):
    from tests.test_dashboard_live_view_state_browser import evaluate

    return evaluate(
        call,
        """(() => {
          const owner=document.querySelector(SELECTOR);
          for(let node=owner.parentElement;node;node=node.parentElement)
            if(node.tagName==='DETAILS')node.open=true;
          const target=LABEL ? owner.querySelector('text.edge-label') : owner;
          target.scrollIntoView({block:'center',inline:'center'});
          const rect=target.getBoundingClientRect();
          const fraction=LABEL==='start' ? 0.15 : LABEL==='end' ? 0.85 : 0.5;
          const point={x:rect.left+rect.width*fraction,y:rect.top+rect.height/2};
          const top=document.elementFromPoint(point.x,point.y);
          return {...point, target:top?.closest('[data-element-id],[data-compare-element]')
            ?.getAttribute('data-element-id')||top?.closest('[data-compare-element]')
            ?.getAttribute('data-compare-element'),tag:top?.tagName,
            role:owner.getAttribute('role'),tabindex:owner.getAttribute('tabindex'),
            label:owner.getAttribute('aria-label')};
        })()""".replace("SELECTOR", json.dumps(selector)).replace("LABEL", json.dumps(label)),
    )


def _pointer_click(call, point):
    call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": point["x"], "y": point["y"]})
    for kind in ("mousePressed", "mouseReleased"):
        call(
            "Input.dispatchMouseEvent",
            {"type": kind, "x": point["x"], "y": point["y"], "button": "left", "clickCount": 1},
        )


def _selected_edge(call):
    from tests.test_dashboard_live_view_state_browser import evaluate

    return evaluate(
        call,
        """({pressed:[...document.querySelectorAll(
             '#diagrams [data-element-id][aria-pressed=true]')]
             .map(node=>node.dataset.elementId),
           detail:document.querySelector('#diagram-selection dd')?.textContent,
           hash:new URLSearchParams(location.hash.slice(1)).get('element'),
           active:document.activeElement?.dataset.elementId,
           strokes:[...document.querySelectorAll(
             '#diagrams [data-stroke-for="data-element-id"][aria-pressed=true]')]
             .map(node=>node.dataset.strokeElement)})""",
    )


def _save_pointer_screenshot(call, tmp_path, width, name):
    import base64

    directory = Path(os.environ.get("HARNESS_DASHBOARD_SCREENSHOT_DIR", tmp_path))
    directory.mkdir(parents=True, exist_ok=True)
    screenshot = call("Page.captureScreenshot", {"format": "png"})
    (directory / f"{name}-{width}.png").write_bytes(base64.b64decode(screenshot["data"]))


@pytest.mark.parametrize("width,height", [(1280, 800), (390, 844)])
def test_reverse_edge_pointer_selects_each_direction_and_persists_comments(
    db_path, tmp_path, width, height
):
    """Use browser hit-testing, not dispatchEvent on the already-chosen SVG group."""
    from tests.test_dashboard_live_view_state_browser import chrome, evaluate, wait

    task_id = _sample(db_path)
    forward, reverse = "connection:browser->local-server", "connection:local-server->browser"
    expected, observations = {}, []
    with serve(db_path, task_id) as server:
        api(server)
        url = server.url + "?workspace=design&tab=diagram"
        with chrome(tmp_path / "pointer-profile", url, width, height) as call:
            wait(call, "Boolean(document.querySelector('#diagrams [data-element-id]'))")
            for element in (forward, reverse):
                selector = (
                    "#diagrams figure[data-diagram=component] [data-element-id="
                    + json.dumps(element)
                    + "]"
                )
                point = _pointer_target(call, selector)
                assert point["role"] == "button" and point["tabindex"] == "0"
                assert point["label"].startswith("connection ")
                _pointer_click(call, point)
                selected = _selected_edge(call)
                observations.append({"wanted": element, "hit": point, "selected": selected})
                text = f"pointer-{width}-{element}"
                expected[text] = element
                _pointer_click(call, _pointer_target(call, "#comment-text"))
                call("Input.insertText", {"text": text})
                _pointer_click(call, _pointer_target(call, "#comment-submit"))
                wait(
                    call,
                    "document.querySelector('#comments')?.textContent.includes("
                    + json.dumps(text)
                    + ")",
                )
            with sqlite3.connect(db_path) as connection:
                rows = connection.execute(
                    "SELECT text,element_id FROM comments WHERE task_id=? ORDER BY id", (task_id,)
                ).fetchall()
            persisted = dict(rows)
            call("Page.navigate", {"url": url})
            wait(call, "Boolean(document.querySelector('#diagrams [data-element-id]'))")
            for element in (forward, reverse):
                selector = (
                    "#diagrams figure[data-diagram=component] [data-element-id="
                    + json.dumps(element)
                    + "]"
                )
                _pointer_click(call, _pointer_target(call, selector))
                observations.append({"wanted": element, "reloaded": _selected_edge(call)})
            assert not evaluate(call, "document.documentElement.scrollWidth > innerWidth")
            _save_pointer_screenshot(call, tmp_path, width, "reciprocal-pointer")
    mismatches = [
        row
        for row in observations
        if (row.get("selected") or row["reloaded"])
        != {
            "pressed": [row["wanted"]],
            "detail": row["wanted"],
            "hash": row["wanted"],
            "active": row["wanted"],
            "strokes": [row["wanted"]],
        }
    ]
    assert persisted == expected and not mismatches, {
        "persisted": persisted,
        "expected": expected,
        "mismatches": mismatches,
    }


def _marker_size(call, element):
    from tests.test_dashboard_live_view_state_browser import evaluate

    return evaluate(
        call,
        """(() => {
          const line=[...document.querySelectorAll('#diagrams [data-stroke-element]')]
            .find(node=>node.dataset.strokeElement===ELEMENT).querySelector('polyline.edge');
          const id=line.getAttribute('marker-end').slice(5,-1);
          const marker=line.ownerSVGElement.querySelector('#'+CSS.escape(id));
          const scale=marker.markerUnits.baseVal===1
            ? 1 : parseFloat(getComputedStyle(line).strokeWidth);
          return [marker.markerWidth.baseVal.value*scale,marker.markerHeight.baseVal.value*scale];
        })()""".replace("ELEMENT", json.dumps(element)),
    )


@pytest.mark.parametrize("width,height", [(1280, 800), (390, 844)])
def test_reverse_edge_pointer_preserves_labels_nodes_keyboard_and_comparison(
    db_path, tmp_path, width, height
):
    from tests.test_dashboard_live_view_state_browser import chrome, evaluate, wait

    task_id = _sample(db_path)
    forward, reverse = "connection:browser->local-server", "connection:local-server->browser"
    base = "#diagrams figure[data-diagram=component] "
    with serve(db_path, task_id) as server:
        api(server)
        _state(db_path, task_id, "component Fixture Revision: comparison version")
        api(server)
        with chrome(
            tmp_path / "guard-profile", server.url + "?workspace=design&tab=diagram", width, height
        ) as call:
            wait(call, "Boolean(document.querySelector('#diagrams [data-element-id]'))")
            initial_markers = {
                element: _marker_size(call, element) for element in (forward, reverse)
            }
            for element, outside in ((forward, "start"), (reverse, "end")):
                selector = base + "[data-element-id=" + json.dumps(element) + "]"
                for label in (True, outside):
                    point = _pointer_target(call, selector, label=label)
                    assert point["target"] == element, point
                    _pointer_click(call, point)
                    assert _selected_edge(call) == {
                        "pressed": [element],
                        "detail": element,
                        "hash": element,
                        "active": element,
                        "strokes": [element],
                    }
                    for key, code in (("Enter", "Enter"), (" ", "Space")):
                        call(
                            "Input.dispatchKeyEvent", {"type": "keyDown", "key": key, "code": code}
                        )
                        call("Input.dispatchKeyEvent", {"type": "keyUp", "key": key, "code": code})
                        assert _selected_edge(call)["detail"] == element
                        assert evaluate(call, "document.activeElement.dataset.elementId") == element
                # A non-overlapped visible stroke selects and focuses the same label button.
                stroke = base + "[data-stroke-element=" + json.dumps(element) + "] polyline.edge"
                fraction = 0.85 if element == forward else 0.15
                point = evaluate(
                    call,
                    """(() => {
                    const path=document.querySelector(SELECTOR);
                    path.scrollIntoView({block:'center',inline:'center'});
                    const local=path.getPointAtLength(path.getTotalLength()*FRACTION);
                    const point=local.matrixTransform(path.getScreenCTM());
                    return {x:point.x,y:point.y,
                      target:document.elementFromPoint(point.x,point.y)
                        ?.closest('[data-stroke-element]')?.dataset.strokeElement};
                })()""".replace("SELECTOR", json.dumps(stroke)).replace("FRACTION", str(fraction)),
                )
                assert point["target"] == element, point
                _pointer_click(call, point)
                assert _selected_edge(call)["active"] == element
                assert _selected_edge(call)["strokes"] == [element]
                assert _marker_size(call, element) == initial_markers[element]
            # This painted part of the reverse label overlaps the forward line.
            # It must continue to activate its visible owning label, not a heuristic neighbour.
            reverse_selector = base + "[data-element-id=" + json.dumps(reverse) + "]"
            collision = _pointer_target(call, reverse_selector, label="start")
            assert collision["target"] == reverse and collision["tag"] == "text", collision
            _pointer_click(call, collision)
            assert _selected_edge(call)["detail"] == reverse
            node = base + '[data-element-id="component:browser"]'
            _pointer_click(call, _pointer_target(call, node))
            selected = _selected_edge(call)
            assert (
                selected["detail"] == selected["hash"] == selected["active"] == "component:browser"
            )
            assert selected["pressed"] and set(selected["pressed"]) == {"component:browser"}
            assert selected["strokes"] == []
            wait(call, "Boolean(document.querySelector('#diagram-compare [data-compare-element]'))")
            for side, version in (("from", 1), ("to", 2)):
                for element in (forward, reverse):
                    selector = (
                        '#diagram-compare [data-side="'
                        + side
                        + '"] figure[data-diagram=component] [data-compare-element='
                        + json.dumps(element)
                        + "]"
                    )
                    _pointer_click(call, _pointer_target(call, selector))
                    wait(
                        call,
                        "document.querySelector('#diagram-selection dd')?.textContent==="
                        + json.dumps(element),
                    )
                    assert evaluate(
                        call, "document.querySelector('#diagrams').dataset.version"
                    ) == str(version)
                    assert (
                        evaluate(call, "new URLSearchParams(location.hash.slice(1)).get('element')")
                        == element
                    )
                    assert (
                        evaluate(call, "document.activeElement.dataset.compareElement") == element
                    )
            assert not evaluate(call, "document.documentElement.scrollWidth > innerWidth")
            _save_pointer_screenshot(call, tmp_path, width, "reciprocal-controls")
