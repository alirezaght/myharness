"""Responsive and disclosure behavior for the mounted project explorer."""

import base64
import hashlib
import json
import os
from pathlib import Path

import pytest

from harness.dashboard.server import STATIC_DIR
from tests.test_dashboard_browser import CHROME
from tests.test_dashboard_live_view_state_browser import chrome, evaluate, wait
from tests.test_execution_operations import operations as operations

pytestmark = [
    pytest.mark.browser,
    pytest.mark.skipif(CHROME is None, reason="Chrome/Chromium not installed"),
]


def test_explorer_keeps_scope_identity_accessible_without_dominating_overview(tmp_path):
    data = {
        "status": "available",
        "repository": "/workspace/a-project-with-a-long-path",
        "project_id": "project-" + "a" * 64,
        "snapshot_id": "snapshot-" + "b" * 64,
        "historical": False,
        "coverage_notice": "Bounded evidence; missing edges are unknown.",
        "view": "architecture",
        "dependency_analysis": "partial",
        "bounds": {
            "max_nodes": 40,
            "max_edges": 40,
            "omitted_seeds": 0,
            "omitted_nodes": 0,
            "omitted_edges": 0,
            "omitted_assertions": 0,
            "truncated": False,
        },
        "revision": None,
        "nodes": [
            {
                "id": "module:app",
                "label": "app",
                "kind": "module",
                "group": "package:app",
                "classification": "source-backed",
                "purpose": "Application entry point.",
            }
        ],
        "groups": [
            {
                "id": "package:app",
                "label": "package:app",
                "members": ["module:app"],
                "basis": "source-backed grouping",
            }
        ],
        "edges": [],
        "paths": [],
        "snapshots": [],
        "relations": [],
        "bundle": {
            "coverage": [],
            "staleness": [],
            "conflicts": [],
            "ambiguities": [],
            "exclusions": {},
            "assertions": [],
        },
    }
    script = (
        "const data=" + json.dumps(data) + ";"
        "window.postJson=async(path)=>({res:{ok:true},data});"
        "const root=renderKnowledgeExplorer('task-later');"
        "document.querySelector('main').append(root);"
        "window.__ready=true;"
    )
    html = tmp_path / "explorer.html"
    html.write_text(
        "<!doctype html><meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<link rel='stylesheet' href='file://{STATIC_DIR / 'app.css'}'>"
        f"<link rel='stylesheet' href='file://{STATIC_DIR / 'knowledge.css'}'>"
        f"<script src='file://{STATIC_DIR / 'knowledge.js'}'></script>"
        f"<script src='file://{STATIC_DIR / 'knowledge_explorer.js'}'></script>"
        "<main></main><script>" + script + "</script>",
        encoding="utf-8",
    )

    for width in (1280, 390):
        with chrome(tmp_path / f"profile-{width}", html.as_uri(), width, 844) as call:
            wait(
                call,
                "window.__ready && "
                "!document.querySelector('[role=status]').textContent.startsWith('Loading')",
            )
            metrics = evaluate(
                call,
                """(() => {const e=document.querySelector('.knowledge-explorer');
                  const status=e.querySelector('[role=status]');
                  const identity=e.querySelector('.knowledge-scope-identity');
                  const summary=e.querySelector('.knowledge-component-groups summary');
                  return {viewport:innerWidth,documentWidth:document.documentElement.scrollWidth,
                    status:status.textContent,placeholder:e.querySelector('[type=search]').placeholder,
                    hasComponent:Boolean(e.querySelector('[data-context-node]')),
                    summaryTop:summary.getBoundingClientRect().top,
                    fullIdentityHidden:!identity.open,
                    visibleText:e.innerText};})()""",
            )
            assert metrics["viewport"] == width
            assert metrics["documentWidth"] <= width
            assert metrics["hasComponent"]
            assert metrics["summaryTop"] < 844
            assert metrics["fullIdentityHidden"]
            assert "Bounded evidence; missing edges are unknown." in metrics["status"]
            assert "/workspace/a-project-with-a-long-path" not in metrics["status"]
            assert "Search project context" == metrics["placeholder"]
            evaluate(call, "document.querySelector('.knowledge-scope-identity summary').click()")
            identity_text = evaluate(
                call, "document.querySelector('.knowledge-scope-identity').innerText"
            )
            assert "/workspace/a-project-with-a-long-path" in identity_text
            assert "project-" + "a" * 64 in identity_text
            assert "task-later" in identity_text
            assert "snapshot-" + "b" * 64 in identity_text


def test_knowledge_edge_labels_keep_readable_halo_in_both_color_schemes(
    db_path, sample_repo, tmp_path
):
    from harness.dashboard.knowledge_view import knowledge_action
    from tests.test_dashboard import serve
    from tests.test_knowledge_dashboard import _task

    (sample_repo / "tests/test_export.py").write_text(
        "from demo.export import export_rows\n\n"
        "def test_rows():\n    assert export_rows([[\"a\"]]) == [\"a\"]\n",
        encoding="utf-8",
    )
    task_id = _task(db_path, sample_repo)
    status, refreshed = knowledge_action(
        db_path, json.dumps({"task": task_id}).encode(), "refresh"
    )
    assert status == 200 and refreshed["status"] in {"published", "published-partial"}
    status, public_graph = knowledge_action(
        db_path,
        json.dumps({"task": task_id, "view": "code", "relation": "imports"}).encode(),
        "explore",
    )
    assert status == 200
    assert any(edge["predicate"] == "imports" for edge in public_graph["edges"])

    artifacts = Path(os.environ.get("HARNESS_EXPLORER_ARTIFACTS", tmp_path / "artifacts"))
    artifacts.mkdir(parents=True, exist_ok=True)
    observations = []
    with serve(db_path, task_id) as server:
        for scheme in ("light", "dark"):
            for width in (1280, 390):
                profile = tmp_path / f"mounted-profile-{scheme}-{width}"
                url = f"{server.url}?task={task_id}&tab=implementation"
                with chrome(profile, url, width, 844) as call:
                    call(
                        "Emulation.setEmulatedMedia",
                        {"features": [{"name": "prefers-color-scheme", "value": scheme}]},
                    )
                    wait(call, "document.readyState === 'complete'")
                    wait(
                        call,
                        "Boolean(document.querySelector('details[data-view-disclosure=knowledge]'))",
                    )
                    evaluate(
                        call,
                        "document.querySelector('details[data-view-disclosure=knowledge]').open=true",
                    )
                    wait(
                        call,
                        "Boolean(document.querySelector("
                        "'.knowledge-explorer .knowledge-graph-svg'))",
                    )
                    evaluate(
                        call,
                        "(() => {const e=document.querySelector('.knowledge-explorer');"
                        "const view=e.querySelector('[name=view]');view.value='code';"
                        "view.dispatchEvent(new Event('change',{bubbles:true}));})()",
                    )
                    wait(
                        call,
                        "document.querySelector('.knowledge-explorer')?._explorerState.data?.edges"
                        ".some(edge=>edge.predicate==='imports')",
                    )
                    evaluate(
                        call,
                        "(() => {const e=document.querySelector('.knowledge-explorer');"
                        "const relation=e.querySelector('[name=relation]');"
                        "relation.value='imports';"
                        "relation.dispatchEvent(new Event('change',{bubbles:true}));})()",
                    )
                    wait(
                        call,
                        "(() => {const e=document.querySelector('.knowledge-explorer');"
                        "const data=e?._explorerState.data;return data?.relation==='imports'"
                        "&&data.edges.length>0&&data.edges.every(edge=>edge.predicate==='imports')"
                        "&&[...e.querySelectorAll('.knowledge-edge-label')]"
                        ".every(label=>label.textContent==='imports')})()",
                    )
                    metrics = evaluate(
                        call,
                        """(() => {
                          const explorer=document.querySelector('.knowledge-explorer');
                          const data=explorer._explorerState.data;
                          const edge=data.edges.find(item=>item.predicate==='imports');
                          const svg=explorer.querySelector('.knowledge-graph-svg');
                          const index=data.edges.filter(item=>item.subject&&item.object)
                            .slice(0,16).findIndex(item=>item.assertion_id===edge.assertion_id);
                          const label=svg.querySelectorAll('.knowledge-edge-label')[index];
                          const sourceNode=[...svg.querySelectorAll('.knowledge-node')]
                            .find(node=>node.dataset.knowledgeNode===edge.subject);
                          const source=sourceNode?.querySelector('text');
                          const scroller=svg.closest('.knowledge-graph-scroll');
                          svg.closest('.knowledge-graph').scrollIntoView({block:'center'});
                          let labelRect=label.getBoundingClientRect();
                          let sourceRect=source.getBoundingClientRect();
                          const scrollRect=scroller.getBoundingClientRect();
                          scroller.scrollLeft+=(labelRect.left+labelRect.right)/2
                            -(scrollRect.left+scrollRect.right)/2;
                          labelRect=label.getBoundingClientRect();
                          sourceRect=source.getBoundingClientRect();
                          const relationship=[...explorer.querySelectorAll(
                            '[data-relationship] summary')]
                            .find(summary=>summary.textContent.includes(edge.subject)
                              &&summary.textContent.includes(edge.object));
                          const color=value=>{
                            const probe=document.createElement('span');probe.style.color=value;
                            document.body.append(probe);
                            const resolved=getComputedStyle(probe).color;probe.remove();
                            return resolved.match(/[\\d.]+/g).slice(0,3).map(Number);
                          };
                          const luminance=value=>{
                            const linear=color(value).map(part=>{
                              const channel=part/255;
                              return channel<=.04045?channel/12.92:((channel+.055)/1.055)**2.4;
                            });
                            return .2126*linear[0]+.7152*linear[1]+.0722*linear[2];
                          };
                          const fill=getComputedStyle(label).fill;
                          const halo=getComputedStyle(label).stroke;
                          const values=[luminance(fill),luminance(halo)].sort((a,b)=>b-a);
                          const bounds=rect=>({left:rect.left,right:rect.right,
                            top:rect.top,bottom:rect.bottom});
                          const title=svg.querySelectorAll('.knowledge-arrow')[index]
                            ?.querySelector('title');
                          const sheets=[...document.styleSheets];
                          const dark=matchMedia('(prefers-color-scheme: dark)').matches;
                          return {viewport:innerWidth,dark,
                            rootScheme:getComputedStyle(document.documentElement).colorScheme,
                            themeCapability:sheets.some(sheet=>[...sheet.cssRules].some(rule=>
                              rule.selectorText===':root'&&rule.style.colorScheme==='light dark')),
                            fill,halo,contrast:(values[0]+.05)/(values[1]+.05),
                            text:label.textContent,predicate:edge.predicate,
                            subject:edge.subject,object:edge.object,
                            origin:edge.origin,verification:edge.verification,
                            sourceAccessible:sourceNode?.getAttribute('aria-label')
                              ?.includes(edge.subject)&&relationship?.textContent.includes(edge.subject),
                            directed:svg.querySelectorAll('.knowledge-arrow')[index]?.hasAttribute('marker-end'),
                            title:title?.textContent,labelBounds:bounds(labelRect),
                            sourceBounds:bounds(sourceRect),viewportBounds:bounds(scrollRect),
                            labelVisible:labelRect.left>=scrollRect.left+3
                              &&labelRect.right<=scrollRect.right-3,
                            sourceVisible:sourceRect.left>=scrollRect.left+3
                              &&sourceRect.right<=scrollRect.right-3,
                            scrollLeft:scroller.scrollLeft,
                            workspaceCss:sheets.some(sheet=>sheet.href?.endsWith('/workspace.css')),
                            knowledgeCss:sheets.some(sheet=>sheet.href?.endsWith('/knowledge.css')),
                            dashboardPath:location.pathname};
                        })()""",
                    )
                    assert metrics["viewport"] == width
                    assert metrics["dark"] == (scheme == "dark")
                    assert metrics["rootScheme"] == scheme
                    assert metrics["themeCapability"]
                    assert metrics["workspaceCss"]
                    assert metrics["knowledgeCss"]
                    assert metrics["dashboardPath"] == "/"
                    assert metrics["text"] == "imports"
                    assert metrics["subject"] and metrics["object"]
                    assert metrics["origin"] == "static-analysis"
                    assert metrics["verification"] == "source-backed"
                    assert metrics["directed"]
                    assert metrics["title"] == (
                        f"{metrics['subject']} {metrics['predicate']} {metrics['object']}"
                        f" · {metrics['verification']} · {metrics['origin']}"
                    )
                    assert metrics["labelVisible"]
                    assert metrics["sourceAccessible"]
                    assert metrics["contrast"] >= 4.5
                    shot = call("Page.captureScreenshot", {"format": "png"})
                    image_bytes = base64.b64decode(shot["data"])
                    screenshot_path = artifacts / f"mounted-halo-{scheme}-{width}.png"
                    screenshot_path.write_bytes(image_bytes)
                    observations.append(
                        {
                            "scheme": scheme,
                            "width": width,
                            "metrics": metrics,
                            "screenshot": str(screenshot_path),
                            "sha256": hashlib.sha256(image_bytes).hexdigest(),
                        }
                    )
    print("mounted Knowledge Explorer contrast evidence: " + json.dumps(observations))


def test_authenticated_receipt_selection_and_stale_refusal_in_dashboard(operations, tmp_path):
    from tests.test_dashboard import serve
    from tests.test_execution_operations import generated_handoff_fixture
    from tests.test_knowledge_delivery import delivered, seed_task

    operation, _, controller, _, _, execution, _ = operations
    child, _ = generated_handoff_fixture(operations)
    scope = seed_task(operations)
    first = delivered(operation, child)
    latest = delivered(operation, child)
    assert first["receipt_id"] != latest["receipt_id"]

    sibling = controller.create_task("unrelated receipt viewer")
    controller.workspace(sibling.id).checkpoint(
        "investigation", {"repo_root": str(scope.repository)}
    )
    task_id = execution["task_id"]
    with (
        serve(operation.database, task_id) as server,
        chrome(
            tmp_path / "receipt-profile",
            f"{server.url}?task={task_id}&workspace=run&tab=history&details=records",
            1280,
            900,
        ) as call,
    ):
        wait(call, "Boolean(document.querySelector('.knowledge-context select option[value]'))")
        available = evaluate(
            call,
            "[...document.querySelectorAll('.knowledge-context select option')].map(o=>o.value)",
        )
        assert first["receipt_id"] in available
        assert latest["receipt_id"] in available

        evaluate(
            call,
            "(() => {const s=document.querySelector('.knowledge-context select');"
            f"s.value={json.dumps(first['receipt_id'])};"
            "s.dispatchEvent(new Event('change',{bubbles:true}));})()",
        )
        receipt_label = json.dumps(f"Receipt {first['receipt_id']}")
        wait(
            call,
            f"document.querySelector('.knowledge-context').textContent.includes({receipt_label})",
        )
        selected = evaluate(
            call,
            "({receipt:document.querySelector('.knowledge-context select').value,"
            "text:document.querySelector('.knowledge-context').textContent,"
            "content:document.querySelector('.knowledge-context pre')?.textContent})",
        )
        assert selected["receipt"] == first["receipt_id"]
        assert first["bundle_hash"] in selected["text"]
        assert first["presentation"]["sha256"] in selected["text"]
        assert json.loads(selected["content"]) == first["context"]

        foreign = evaluate(
            call,
            "(async()=>{const r=await postJson('/api/knowledge/context',{"
            f"task:{json.dumps(sibling.id)},receipt_id:{json.dumps(first['receipt_id'])}"
            "});return {status:r.res.status,error:r.data.error};})()",
        )
        assert foreign == {"status": 403, "error": "receipt unavailable to selected task"}

        (scope.repository / "source/bounded.py").write_text(
            "def bounded_fixture():\n    return 'changed'\n", encoding="utf-8"
        )
        evaluate(call, "document.querySelector('.knowledge-explorer')._reloadContext()")
        wait(call, "document.querySelector('.knowledge-context').textContent.includes('stale')")
        assert not evaluate(call, "Boolean(document.querySelector('.knowledge-context pre'))")
