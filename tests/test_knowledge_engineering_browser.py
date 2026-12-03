"""Engineering trust labels, citations and layout in real Chrome."""

import base64

import pytest

from tests.test_dashboard_browser import CHROME
from tests.test_knowledge_ui_browser import _json_for_script, _page

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(CHROME is None, reason="Chrome/Chromium not installed"),
]


def test_engineering_relationships_keep_uncertainty_visible_and_fit_narrow_view(tmp_path):
    from harness.dashboard.server import STATIC_DIR
    from tests.test_dashboard_live_view_state_browser import chrome, evaluate, wait

    bundle = {
        "bundle_hash": "engineering-fixture",
        "snapshot_id": "engineering-snapshot",
        "budget": {"serialized_bytes": 512, "max_bytes": 32768, "max_assertions": 40},
        "notice": "Context grants no execution or approval authority.",
        "coverage": [],
        "conflicts": [],
        "staleness": [],
        "paths": [
            {
                "assertion_ids": ["producer"],
                "edges": [
                    {
                        "assertion_id": "producer",
                        "direction": "reverse",
                        "from": "event:sse:/api/stream#failure",
                        "to": "symbol:harness.dashboard.server:DashboardHandler._frame",
                    }
                ],
            }
        ],
        "citations": [
            {
                "assertion_id": "producer",
                "locator": "harness/dashboard/server.py",
                "start_byte": 100,
                "end_byte": 200,
            }
        ],
        "assertions": [
            {
                "assertion_id": aid,
                "subject": (
                    "symbol:harness.dashboard.server:DashboardHandler._frame"
                    if aid == "producer"
                    else "event:sse:/api/stream#failure"
                ),
                "predicate": predicate,
                "object": target,
                "text": "source observation",
                "origin": origin,
                "verification": verification,
                "applicability": {"evidence_kind": kind},
            }
            for aid, predicate, target, origin, verification, kind in [
                (
                    "producer",
                    "produces",
                    "event:sse:/api/stream#failure",
                    "static-analysis",
                    "source-backed",
                    "static",
                ),
                (
                    "test",
                    "relevant-test",
                    "file:tests/test_dashboard_busy.py",
                    "static-analysis",
                    "source-backed",
                    "static-test-relevance",
                ),
                (
                    "decision",
                    "governed-by",
                    "decision:DEC-0017",
                    "attributed-inference",
                    "unverified",
                    "declaration",
                ),
            ]
        ],
    }
    html = tmp_path / "engineering.html"
    html.write_text(
        _page(
            STATIC_DIR,
            "renderKnowledgeResults(document.getElementById('out'),'t-engineering',"
            + _json_for_script(bundle)
            + ");",
        )
    )
    for width, height in ((1280, 800), (390, 844)):
        with chrome(tmp_path / f"profile-{width}", html.as_uri(), width, height) as call:
            wait(call, "document.querySelectorAll('.knowledge-assertion').length===3")
            text = evaluate(call, "document.body.innerText")
            producer_text = evaluate(
                call, "document.getElementById('knowledge-evidence-producer').innerText"
            )
            assert "DashboardHandler._frame · produces" in producer_text
            assert "Related to event:sse:/api/stream#failure" in producer_text
            titles = evaluate(
                call,
                "[...document.querySelectorAll('.knowledge-arrow title')].map(t=>t.textContent)",
            )
            assert any(
                "DashboardHandler._frame produces event:sse:/api/stream#failure" in title
                for title in titles
            )
            assert "Static source relationship; runtime delivery is not established." in text
            assert (
                "Test relevance from source; behavioral coverage requires execution evidence."
                in text
            )
            assert "Declared applicability; external references" in text
            assert "unverified" in text
            assert "harness/dashboard/server.py · bytes 100–200" in text
            metrics = evaluate(
                call,
                "({width:window.innerWidth,overflow:document.documentElement.scrollWidth,"
                "paragraphsFit:[...document.querySelectorAll('.knowledge-panel p')]"
                ".every(p=>p.scrollWidth<=p.clientWidth+1)})",
            )
            assert metrics["width"] == width
            assert metrics["overflow"] <= width
            assert metrics["paragraphsFit"]
            evaluate(call, "document.querySelector('[data-knowledge-node]').focus()")
            call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter"})
            wait(call, "document.activeElement.classList.contains('knowledge-assertion')")
            # Focus navigation scrolls the cited assertion into view on both viewports.
            assert evaluate(
                call,
                "(()=>{const r=document.activeElement.getBoundingClientRect();"
                "return r.top<window.innerHeight&&r.bottom>0})()",
            )
            shot = call("Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False})
            (tmp_path / f"engineering-{width}.png").write_bytes(base64.b64decode(shot["data"]))
