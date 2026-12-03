"""Real loopback Chrome journey for cited Knowledge explanations."""

import base64
import hashlib
import json
import os
from pathlib import Path

import pytest

from tests.test_dashboard import serve
from tests.test_dashboard_browser import CHROME
from tests.test_knowledge_dashboard import _task

pytestmark = [pytest.mark.browser]


def test_summary_generation_sources_uncertainty_staleness_and_raw_fallback(
    db_path, sample_repo, tmp_path, monkeypatch
):
    from tests.test_dashboard_live_view_state_browser import chrome, evaluate, wait

    artifact_root = Path(os.environ.get("HARNESS_SUMMARY_ARTIFACTS", str(tmp_path)))
    artifact_root.mkdir(parents=True, exist_ok=True)
    captures = []

    def capture(call, state, width, height):
        screenshot = call(
            "Page.captureScreenshot", {"format": "png", "captureBeyondViewport": False}
        )
        artifact = artifact_root / f"knowledge-summary-{state}-{width}.png"
        raw = base64.b64decode(screenshot["data"])
        artifact.write_bytes(raw)
        item = {
            "path": str(artifact),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
            "state": state,
            "viewport": {"width": width, "height": height},
        }
        captures.append(item)
        print("SUMMARY_BROWSER_ARTIFACT " + json.dumps(item, sort_keys=True))

    source = sample_repo / "demo" / "export.py"
    marker = "dashboard_summary_purpose_marker"
    source.write_text(
        f"def {marker}():\n    return 'explains the export component'\n", encoding="utf-8"
    )
    task_id = _task(db_path, sample_repo)

    class Provider:
        fail = False

        @property
        def identity(self):
            return {"host": "test-provider", "model": "fixture", "profile_identity": "browser"}

        def generate(self, evidence, *, cancelled):
            if self.fail:
                raise OSError("provider deliberately unavailable")
            ids = [item["assertion_id"] for item in evidence["assertions"]]
            return (
                {
                    "claims": [
                        {
                            "text": f"The component {marker} describes the export behavior.",
                            "category": "fact",
                            "topic": "purpose",
                            "citations": ids[:1],
                        }
                    ],
                    "uncertainty": ["The bounded evidence does not establish runtime behavior."],
                    "coverage": ["Only the cited source spans in this snapshot were reviewed."],
                },
                {"cost": None, "usage": None},
            )

    provider = Provider()
    monkeypatch.setattr("harness.knowledge.summary_native.NativeSummaryProvider", lambda: provider)
    assert CHROME is not None, "Chrome/Chromium is required by the registered summary browser area"

    with (
        serve(db_path, task_id) as server,
        chrome(
            tmp_path / "summary-browser-profile",
            f"{server.url}?task={task_id}&workspace=run&tab=history&details=records",
            1280,
            800,
        ) as call,
    ):
        wait(call, "Boolean(document.querySelector('details[data-view-disclosure=knowledge]'))")
        evaluate(
            call,
            "window.knowledgeDisclosure=document.querySelector('details[data-v"
            "iew-disclosure=knowledge]');"
            "knowledgeDisclosure.open=true;"
            "window.knowledgePanel=knowledgeDisclosure.querySelector('.knowledge-panel');",
        )
        evaluate(
            call,
            "window.summaryResponses=[];window.realPostJson=postJson;"
            "postJson=async(url,payload)=>{const result=await realPostJson(url,payload);"
            "if(url==='/api/knowledge/summarize')summaryResponses.push({status:result.data.status,"
            "reason:result.data.reason,rawAssertions:result.data.raw_bundle?.a"
            "ssertions?.length||0});"
            "return result;};",
        )
        wait(call, "Boolean(knowledgePanel.querySelector('.knowledge-summary-form'))")
        evaluate(call, "knowledgePanel.querySelector('.knowledge-refresh').click()")
        wait(
            call,
            "knowledgePanel.querySelector('.knowledge-status').textContent.inc"
            "ludes('Index available')",
        )

        evaluate(
            call,
            f"const subject=knowledgePanel.querySelector('[aria-label=\"Summary subject\"]');"
            f"subject.value={json.dumps(marker)};subject.focus();"
            "window.summarySubmitCount=0;"
            "knowledgePanel.querySelector('.knowledge-summary-form').addEventL"
            "istener('submit',()=>summarySubmitCount++);",
        )
        for _ in range(2):
            call(
                "Input.dispatchKeyEvent",
                {
                    "type": "keyDown",
                    "key": "Tab",
                    "code": "Tab",
                    "windowsVirtualKeyCode": 9,
                    "nativeVirtualKeyCode": 9,
                },
            )
            call(
                "Input.dispatchKeyEvent",
                {
                    "type": "keyUp",
                    "key": "Tab",
                    "code": "Tab",
                    "windowsVirtualKeyCode": 9,
                    "nativeVirtualKeyCode": 9,
                },
            )
        assert evaluate(
            call,
            "document.activeElement===knowledgePanel.querySelector('.knowledge"
            "-summary-form button')",
        )
        call(
            "Input.dispatchKeyEvent",
            {
                "type": "rawKeyDown",
                "key": "Enter",
                "code": "Enter",
                "windowsVirtualKeyCode": 13,
                "nativeVirtualKeyCode": 36,
            },
        )
        call(
            "Input.dispatchKeyEvent",
            {"type": "char", "key": "Enter", "code": "Enter", "text": "\r"},
        )
        call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter"})
        wait(call, "summarySubmitCount===1")
        wait(
            call,
            "!knowledgePanel.querySelector('.knowledge-summary-form button').d"
            "isabled && knowledgePanel.querySelector('.knowledge-summary-resul"
            "ts').textContent.length>0",
        )
        generated = evaluate(
            call,
            "({summary:!!knowledgePanel.querySelector('.knowledge-summary'),te"
            "xt:knowledgePanel.querySelector('.knowledge-summary-results').tex"
            "tContent})",
        )
        assert generated["summary"], generated["text"]
        wait(
            call,
            "knowledgePanel.querySelector('.knowledge-summary').textContent.in"
            "cludes('Coverage limits')",
        )
        first = evaluate(
            call,
            "({text:knowledgePanel.querySelector('.knowledge-summary').textContent,"
            "keyboardLabel:knowledgePanel.querySelector('[aria-label=\"Summary "
            "subject\"]')?.getAttribute('aria-label'),"
            "focusInside:knowledgePanel.contains(document.activeElement)})",
        )
        assert marker in first["text"]
        assert "source review required" in first["text"]
        assert "The bounded evidence does not establish runtime behavior." in first["text"]
        assert "Only the cited source spans" in first["text"]
        assert "Claim type: fact · topic: purpose" in first["text"]
        assert first["keyboardLabel"] == "Summary subject"
        assert first["focusInside"]

        evaluate(
            call,
            "window.scrollTo(0,document.documentElement.scrollHeight);"
            "knowledgePanel.querySelector('[aria-label=\"Summary subject\"]').focus();"
            "window.beforeSummaryPollScroll=scrollY;"
            "window.statusPollSettled=false;"
            "window.summaryStatusPoll=loadKnowledgeStatus(knowledgePanel,knowl"
            "edgePanel.dataset.task)"
            ".then(()=>statusPollSettled=true);",
        )
        wait(call, "statusPollSettled")
        preserved = evaluate(
            call,
            "({scroll:scrollY,before:beforeSummaryPollScroll,focused:document."
            "activeElement===knowledgePanel.querySelector('[aria-label=\"Summar"
            "y subject\"]')})",
        )
        assert preserved["scroll"] == preserved["before"] and preserved["focused"], preserved

        evaluate(call, "knowledgePanel.querySelector('.knowledge-summary details').open=true")
        wait(
            call,
            "knowledgePanel.querySelector('.knowledge-summary pre').textConten"
            "t.includes('Source unavailable') || knowledgePanel.querySelector("
            "'.knowledge-summary pre').textContent.includes('dashboard_summary"
            "_purpose_marker')",
        )
        source_text = evaluate(
            call, "knowledgePanel.querySelector('.knowledge-summary pre').textContent"
        )
        assert marker in source_text, source_text
        assert "span sha256 " in source_text and "undefined" not in source_text, source_text

        # Open the saved route, then poll while reading an expanded citation.
        evaluate(call, "knowledgePanel.querySelector('.knowledge-summaries button').click()")
        wait(
            call,
            "Boolean(knowledgePanel.querySelector('.knowledge-saved-body .knowledge-summary'))",
        )
        evaluate(
            call,
            "window.savedPanel=knowledgePanel.querySelector('.knowledge-saved-"
            "body .knowledge-summary');"
            "window.savedSource=savedPanel.querySelector('details');savedSource.open=true;",
        )
        wait(
            call,
            "savedSource.querySelector('pre').textContent.includes('dashboard_"
            "summary_purpose_marker')",
        )
        evaluate(
            call,
            "window.savedSourceText=savedSource.querySelector('pre').textContent;"
            "savedSource.querySelector('summary').focus({preventScroll:true});"
            "window.savedScroll=scrollY;window.savedPollDone=false;"
            "loadKnowledgeStatus(knowledgePanel,knowledgePanel.dataset.task).t"
            "hen(()=>savedPollDone=true);",
        )
        wait(call, "savedPollDone")
        preserved_saved = evaluate(
            call,
            "({same:knowledgePanel.querySelector('.knowledge-saved-body .knowl"
            "edge-summary')===savedPanel,"
            "open:savedSource.open,text:savedSource.querySelector('pre').textContent,"
            "focused:document.activeElement===savedSource.querySelector('summa"
            "ry'),scroll:scrollY})",
        )
        assert preserved_saved["same"] and preserved_saved["open"] and preserved_saved["focused"], (
            preserved_saved
        )
        assert preserved_saved["text"] == evaluate(call, "savedSourceText")
        assert preserved_saved["scroll"] == evaluate(call, "savedScroll")

        for width, height in ((1280, 800), (390, 844)):
            call(
                "Emulation.setDeviceMetricsOverride",
                {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False},
            )
            evaluate(
                call,
                "knowledgePanel.querySelector('.knowledge-saved-body .knowledge-su"
                "mmary').scrollIntoView({block:'start'})",
            )
            summary_layout = evaluate(
                call,
                "({inner:innerWidth,visual:visualViewport.width,document:document."
                "documentElement.scrollWidth,"
                "panelRight:knowledgePanel.getBoundingClientRect().right,paragraph"
                "sFit:[...knowledgePanel.querySelectorAll('p')]"
                ".every(p=>p.scrollWidth<=p.clientWidth+1)})",
            )
            assert (
                abs(summary_layout["inner"] - width) < 1
                and abs(summary_layout["visual"] - width) < 1
            ), summary_layout
            assert (
                summary_layout["document"] <= width and summary_layout["panelRight"] <= width + 1
            ), summary_layout
            assert summary_layout["paragraphsFit"], summary_layout
            capture(call, "saved-after-poll", width, height)

        source.write_text(
            f"def {marker}():\n    return 'changed source invalidates the old explanation'\n",
            encoding="utf-8",
        )
        evaluate(call, "knowledgePanel.querySelector('.knowledge-refresh').click()")
        wait(
            call,
            "knowledgePanel.querySelector('.knowledge-status').textContent.inc"
            "ludes('stale or unavailable')",
        )
        stale = evaluate(call, "knowledgePanel.querySelector('.knowledge-status').textContent")
        assert "Saved explanations" in stale and "stale or unavailable" in stale
        panels = evaluate(
            call,
            "[...knowledgePanel.querySelectorAll('.knowledge-summary')].map(panel=>({"
            "freshness:panel.dataset.freshness,text:panel.textContent,details:"
            "panel.querySelectorAll('details').length}))",
        )
        assert len(panels) == 2, panels
        assert all(
            panel["freshness"] == "unavailable"
            and "withheld" in panel["text"]
            and "describes the export behavior" not in panel["text"]
            and panel["details"] == 0
            for panel in panels
        ), panels
        for width, height in ((1280, 800), (390, 844)):
            call(
                "Emulation.setDeviceMetricsOverride",
                {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False},
            )
            evaluate(
                call,
                "knowledgePanel.querySelector('.knowledge-summary-results').scroll"
                "IntoView({block:'start'})",
            )
            capture(call, "stale-withheld", width, height)

        provider.fail = True
        evaluate(
            call,
            "knowledgePanel.querySelector('[aria-label=\"Summary subject\"]').value="
            f"{json.dumps(marker)};"
            "knowledgePanel.querySelector('.knowledge-summary-form').requestSubmit();",
        )
        wait(
            call,
            "!knowledgePanel.querySelector('.knowledge-summary-form button').d"
            "isabled && summaryResponses.length===2",
        )
        fallback = evaluate(
            call,
            "({text:knowledgePanel.querySelector('.knowledge-summary-results')"
            ".textContent,response:summaryResponses.at(-1)})",
        )
        assert (
            fallback["response"]["status"] == "unavailable"
            and fallback["response"]["rawAssertions"] > 0
        ), fallback
        assert "raw sourced observations" in fallback["text"]
        assert (
            "Bundle " in fallback["text"] and "dashboard_summary_purpose_marker" in fallback["text"]
        )

        for width, height in ((1280, 800), (390, 844)):
            call(
                "Emulation.setDeviceMetricsOverride",
                {"width": width, "height": height, "deviceScaleFactor": 1, "mobile": False},
            )
            evaluate(
                call,
                "knowledgePanel.querySelector('.knowledge-summary-results').scroll"
                "IntoView({block:'start'})",
            )
            layout = evaluate(
                call,
                "({inner:innerWidth,visual:visualViewport.width,document:document."
                "documentElement.scrollWidth,"
                "panelRight:knowledgePanel.getBoundingClientRect().right,scrollY:scrollY,"
                "focused:document.activeElement?.getAttribute('aria-label')})",
            )
            assert abs(layout["inner"] - width) < 1 and abs(layout["visual"] - width) < 1, layout
            assert layout["document"] <= width, layout
            assert layout["panelRight"] <= width + 1, layout
            capture(call, "raw-fallback", width, height)

    manifest = artifact_root / "manifest.json"
    manifest.write_text(json.dumps({"schema_version": 1, "captures": captures}, indent=2) + "\n")
    print(
        "SUMMARY_BROWSER_MANIFEST "
        + json.dumps(
            {"path": str(manifest), "sha256": hashlib.sha256(manifest.read_bytes()).hexdigest()},
            sort_keys=True,
        )
    )
