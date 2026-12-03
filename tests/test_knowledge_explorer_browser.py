"""Responsive and disclosure behavior for the mounted project explorer."""

import base64
import hashlib
import json
import os
import subprocess
import tempfile
import time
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


def _public_checked_in_repository(root):
    checkout = Path(__file__).resolve().parents[1]
    repository = root / "public-dashboard"
    repository.mkdir()
    source_paths = (
        "harness/dashboard/server.py",
        "harness/dashboard/static/app.js",
        "tests/test_dashboard_stream.py",
        "docs/decisions/DEC-0010-dashboard-component-communication.md",
    )
    source_hashes = {}
    for relative in source_paths:
        content = subprocess.check_output(["git", "show", f"HEAD:{relative}"], cwd=checkout)
        destination = repository / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(content)
        source_hashes[relative] = hashlib.sha256(content).hexdigest()

    environment = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Public browser fixture",
        "GIT_AUTHOR_EMAIL": "public-fixture@example.invalid",
        "GIT_COMMITTER_NAME": "Public browser fixture",
        "GIT_COMMITTER_EMAIL": "public-fixture@example.invalid",
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z",
        "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
    }
    subprocess.run(["git", "init", "-q", str(repository)], check=True, env=environment)
    subprocess.run(["git", "-C", str(repository), "add", "."], check=True, env=environment)
    subprocess.run(
        [
            "git",
            "-C",
            str(repository),
            "commit",
            "-q",
            "-m",
            "Public checked-in dashboard sources",
        ],
        check=True,
        env=environment,
    )
    return repository, source_hashes, environment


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


@pytest.mark.parametrize(
    ("import_module", "import_symbol", "assertion"),
    [
        ("demo.export", "export_rows", 'export_rows([["a"]]) == ["a"]'),
        ("demo.api.routes", "ROUTES", '"/items" in ROUTES'),
    ],
)
def test_knowledge_edge_labels_keep_readable_halo_in_both_color_schemes(
    db_path, sample_repo, tmp_path, import_module, import_symbol, assertion
):
    from harness.dashboard.knowledge_view import knowledge_action
    from tests.test_dashboard import serve
    from tests.test_knowledge_dashboard import _task

    (sample_repo / "tests/test_export.py").write_text(
        f"from {import_module} import {import_symbol}\n\n"
        f"def test_rows():\n    assert {assertion}\n",
        encoding="utf-8",
    )
    task_id = _task(db_path, sample_repo)
    status, refreshed = knowledge_action(db_path, json.dumps({"task": task_id}).encode(), "refresh")
    assert status == 200 and refreshed["status"] in {"published", "published-partial"}
    status, public_graph = knowledge_action(
        db_path,
        # The overview is byte-bounded before relation filtering. Search the real source
        # module so unrelated evidence cannot evict this contrast target.
        json.dumps(
            {
                "task": task_id,
                "view": "code",
                "search": "tests.test_export",
                "relation": "imports",
            }
        ).encode(),
        "explore",
    )
    assert status == 200
    target = next(
        edge
        for edge in public_graph["edges"]
        if (
            edge["predicate"] == "imports"
            and edge["subject"] == "module:tests.test_export"
            and edge["object"] == f"module:{import_module}"
        )
    )
    assert target["origin"] == "static-analysis"
    assert target["verification"] == "source-backed"
    assert target["citations"]
    assert all(citation["locator"] == "tests/test_export.py" for citation in target["citations"])

    artifacts = Path(os.environ.get("HARNESS_EXPLORER_ARTIFACTS", tmp_path / "artifacts"))
    artifacts.mkdir(parents=True, exist_ok=True)
    artifacts = Path(tempfile.mkdtemp(prefix=f"mounted-import-{import_module}-", dir=artifacts))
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
                        "document.querySelector('.knowledge-explorer')?._explorerState.data?.view==='code'",
                    )
                    evaluate(
                        call,
                        "(() => {const e=document.querySelector('.knowledge-explorer');"
                        "e.querySelector('[name=search]').value='tests.test_export';"
                        "e.querySelector('form').requestSubmit();})()",
                    )
                    wait(
                        call,
                        "document.querySelector('.knowledge-explorer')?._explorerState.data?.edges"
                        f".some(edge=>edge.assertion_id==={json.dumps(target['assertion_id'])})",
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
                    assert metrics["subject"] == target["subject"]
                    assert metrics["object"] == target["object"]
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
                    navigation = evaluate(
                        call,
                        """(() => {
                      const e=document.querySelector('.knowledge-explorer');
                      const edge=e._explorerState.data.edges.find(x=>x.predicate==='imports');
                      const scroller=e.querySelector('.knowledge-graph-scroll');
                      const endpoints=[edge.subject,edge.object].map(id=>{
                        const node=[...e.querySelectorAll('[data-knowledge-node]')]
                          .find(n=>n.dataset.knowledgeNode===id);
                        const text=node.querySelector('text');
                        const r=text.getBoundingClientRect(),v=scroller.getBoundingClientRect();
                        scroller.scrollLeft+=(r.left+r.right-v.left-v.right)/2;
                        const visible=text.getBoundingClientRect();
                        return {id,readable:visible.left>=v.left&&visible.right<=v.right,
                          accessible:node.getAttribute('tabindex')==='0'
                            &&node.getAttribute('aria-label').includes(id)
                            &&node.querySelector('title').textContent===id};
                      });
                      e.querySelector('[data-knowledge-edge]').focus();
                      return endpoints;
                    })()""",
                    )
                    assert len(navigation) == 2
                    assert all(
                        endpoint["readable"] and endpoint["accessible"] for endpoint in navigation
                    )
                    call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter"})
                    call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter"})
                    details = evaluate(
                        call,
                        """(() => {
                      const detail=document.activeElement.closest('[data-relationship]');
                      return {open:detail?.open,text:detail?.innerText};
                    })()""",
                    )
                    assert details["open"]
                    for value in (
                        target["subject"],
                        target["object"],
                        "tests/test_export.py",
                        "source-backed",
                        "static-analysis",
                        "source sha256",
                    ):
                        assert value in details["text"]
                    for endpoint in navigation:
                        evaluate(
                            call,
                            "[...document.querySelectorAll('[data-knowledge-node]')]"
                            f".find(n=>n.dataset.knowledgeNode==={json.dumps(endpoint['id'])}).focus()",
                        )
                        call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter"})
                        call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter"})
                        wait(
                            call,
                            "document.querySelector('.knowledge-explorer')?._explorerState.data?.focus"
                            f"==={json.dumps(endpoint['id'])}",
                        )
                    observations.append(
                        {
                            "scheme": scheme,
                            "width": width,
                            "metrics": metrics,
                            "endpoints": navigation,
                            "keyboard_details": details,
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


def test_public_dashboard_explorer_reuses_history_and_retains_live_state(tmp_path):
    from harness.controller import HarnessController
    from harness.dashboard.knowledge_view import knowledge_action
    from harness.db import connect
    from tests.test_dashboard import serve
    from tests.test_knowledge_dashboard import _task

    public_repo, source_hashes, git_environment = _public_checked_in_repository(tmp_path)
    db_path = tmp_path / "public-dashboard.sqlite"
    first_task = _task(db_path, public_repo)
    status, first_refresh = knowledge_action(
        db_path, json.dumps({"task": first_task}).encode(), "refresh"
    )
    assert status == 200 and first_refresh["status"] in {"published", "published-partial"}

    later_task = _task(db_path, public_repo)
    status, reused_overview = knowledge_action(
        db_path, json.dumps({"task": later_task}).encode(), "explore"
    )
    assert status == 200
    assert reused_overview["snapshot_id"] == first_refresh["snapshot_id"]
    assert reused_overview["paths"] and reused_overview["edges"]

    changed_source = public_repo / "tests/test_dashboard_stream.py"
    changed_source.write_bytes(changed_source.read_bytes() + b"\n# second public source revision\n")
    git_environment = {
        **git_environment,
        "GIT_AUTHOR_DATE": "2026-01-02T00:00:00Z",
        "GIT_COMMITTER_DATE": "2026-01-02T00:00:00Z",
    }
    subprocess.run(["git", "-C", str(public_repo), "add", "."], check=True, env=git_environment)
    subprocess.run(
        ["git", "-C", str(public_repo), "commit", "-q", "-m", "Second public source revision"],
        check=True,
        env=git_environment,
    )
    status, second_refresh = knowledge_action(
        db_path, json.dumps({"task": later_task}).encode(), "refresh"
    )
    assert status == 200 and second_refresh["status"] in {"published", "published-partial"}
    assert second_refresh["snapshot_id"] != first_refresh["snapshot_id"]
    status, current_overview = knowledge_action(
        db_path, json.dumps({"task": later_task}).encode(), "explore"
    )
    assert status == 200
    assert first_refresh["snapshot_id"] in {
        snapshot["snapshot_id"] for snapshot in current_overview["snapshots"]
    }

    # Select a node from a real typed path, then verify the focused API view has
    # an incident relationship and cited assertion before driving the browser.
    candidates = []
    for path in current_overview["paths"]:
        for edge in path["edges"]:
            candidates.extend((edge["from"], edge["to"]))
    selected_node = None
    focused_overview = None
    for node_id in dict.fromkeys(candidates):
        focused_status, focused = knowledge_action(
            db_path,
            json.dumps(
                {
                    "task": later_task,
                    "view": "architecture",
                    "direction": "both",
                    "focus": node_id,
                }
            ).encode(),
            "explore",
        )
        if focused_status == 200 and focused["paths"] and focused["edges"]:
            incident = [
                edge
                for edge in focused["edges"]
                if node_id in {edge["from"], edge["to"]} and edge["citations"]
            ]
            if incident:
                selected_node = node_id
                focused_overview = focused
                break
    assert selected_node and focused_overview
    selected_edge = next(
        edge
        for edge in focused_overview["edges"]
        if selected_node in {edge["from"], edge["to"]} and edge["citations"]
    )
    assert any(selected_edge["id"] in path["assertion_ids"] for path in focused_overview["paths"])
    expected_locator = selected_edge["citations"][0]["locator"]

    artifact_base = Path(
        os.environ.get("HARNESS_EXPLORER_ARTIFACTS", str(tmp_path / "mounted-explorer-artifacts"))
    )
    artifact_base.mkdir(parents=True, exist_ok=True)
    artifact_dir = Path(tempfile.mkdtemp(prefix="public-run-", dir=artifact_base))
    screenshot_records = []
    viewport_records = []

    with serve(db_path, later_task) as server:
        for width, height in ((1280, 840), (390, 840)):
            with chrome(
                artifact_dir / f"chrome-profile-{width}",
                f"{server.url}?task={later_task}&workspace=run&tab=history&details=records",
                width,
                height,
            ) as call:
                wait(
                    call,
                    "Boolean(document.querySelector("
                    + json.dumps(".knowledge-explorer-content [data-context-node]")
                    + "))",
                )
                evaluate(
                    call,
                    "(() => {const original=renderExplorerContent;window.__renderTrace=[];"
                    "renderExplorerContent=(container,data,...args)=>{"
                    "window.__renderTrace.push({at:performance.now(),snapshot:data.snapshot_id,"
                    "bundle:data.bundle?.bundle_hash,view:data.view,focus:data.focus,"
                    "edgeCount:data.edges?.length,pathCount:data.paths?.length});"
                    "return original(container,data,...args);};})()",
                )
                evaluate(
                    call,
                    """(() => {
                      const e=document.querySelector('.knowledge-explorer');
                      for(let p=e.parentElement;p;p=p.parentElement){
                        if(p.tagName==='DETAILS')p.open=true;
                      }
                      e.scrollIntoView({block:'start'});
                    })()""",
                )
                overview_metrics = evaluate(
                    call,
                    """(() => {
                      const e=document.querySelector('.knowledge-explorer');
                      return {
                        viewport:innerWidth,
                        documentWidth:document.documentElement.scrollWidth,
                        explorerWidth:e.clientWidth,
                        explorerScrollWidth:e.scrollWidth,
                        nodeCount:e.querySelectorAll('[data-context-node]').length,
                        placeholder:e.querySelector('[type=search]').placeholder,
                        status:e.querySelector('[role=status]').textContent
                      };
                    })()""",
                )
                assert overview_metrics["viewport"] == width
                assert overview_metrics["documentWidth"] <= width
                assert overview_metrics["explorerScrollWidth"] <= overview_metrics["explorerWidth"]
                assert overview_metrics["nodeCount"] > 0
                assert overview_metrics["placeholder"] == "Search project context"
                assert second_refresh["snapshot_id"][:12] in overview_metrics["status"]
                assert "Current snapshot" in overview_metrics["status"]

                overview_png = artifact_dir / f"public-overview-{width}.png"
                shot = call(
                    "Page.captureScreenshot",
                    {"format": "png", "captureBeyondViewport": False},
                )
                overview_png.write_bytes(base64.b64decode(shot["data"]))

                evaluate(
                    call,
                    f"""(() => {{
                      const e=document.querySelector('.knowledge-explorer');
                      window.keptExplorer=e;
                      const node=[...e.querySelectorAll('[data-context-node]')]
                        .find(item=>item.dataset.contextNode==={json.dumps(selected_node)});
                      if(!node)throw new Error('chosen incident node is missing');
                      node.closest('details').open=true;node.focus();node.click();
                    }})()""",
                )
                wait(
                    call,
                    "Boolean(document.querySelector('[data-context-node][aria-pressed=true]'))",
                )
                wait(
                    call,
                    "Boolean(document.querySelector('.knowledge-explorer [data-relationship]'))",
                )
                relation_selector = json.dumps(f"[data-relationship='{selected_edge['id']}']")
                assert evaluate(
                    call,
                    "Boolean(document.querySelector('.knowledge-explorer ' + "
                    + relation_selector
                    + "))",
                )
                path_summary = evaluate(
                    call,
                    "[...document.querySelectorAll('.knowledge-explorer-content summary')]"
                    ".find(s=>s.textContent.includes('Typed paths'))?.textContent",
                )
                assert path_summary == "Typed paths and likely impact"
                evaluate(
                    call,
                    "[...document.querySelectorAll('.knowledge-explorer-content summary')]"
                    ".find(s=>s.textContent.includes('Typed paths')).click()",
                )
                path_text = evaluate(
                    call,
                    "[...document.querySelectorAll('.knowledge-explorer-content details')]"
                    ".find(d=>d.querySelector('summary')?.textContent.includes('Typed paths'))"
                    ".innerText",
                )
                assert selected_node in path_text

                edge_id = json.dumps(selected_edge["id"])
                key_result = evaluate(
                    call,
                    f"""(() => {{
                      const e=document.querySelector('.knowledge-explorer');
                      const edge=[...e.querySelectorAll('[data-knowledge-edge]')]
                        .find(item=>item.dataset.knowledgeEdge==={edge_id});
                      if(!edge)return false;
                      edge.focus();edge.dispatchEvent(new KeyboardEvent('keydown',{{
                        key:'Enter',bubbles:true}}));
                      const relation=e.querySelector(
                        '[data-relationship="'+edge.dataset.knowledgeEdge+'"]');
                      return Boolean(relation?.open&&document.activeElement===
                        relation.querySelector('summary'));
                    }})()""",
                )
                assert key_result
                evaluate(
                    call,
                    "document.querySelector("
                    + relation_selector
                    + ")"
                    + ".querySelector('button').click()",
                )
                wait(
                    call,
                    "document.querySelector('[data-context-node][aria-pressed=true]')"
                    f"?.dataset.contextNode==={json.dumps(selected_edge['to'])}",
                )
                # Return to the deterministic incident node for state persistence.
                evaluate(
                    call,
                    f"""(() => {{
                      const node=[...document.querySelectorAll(
                        '.knowledge-explorer [data-context-node]')]
                        .find(item=>item.dataset.contextNode==={json.dumps(selected_node)});
                      node.click();
                    }})()""",
                )
                wait(
                    call,
                    "document.querySelector('[data-context-node][aria-pressed=true]')"
                    f"?.dataset.contextNode==={json.dumps(selected_node)}",
                )

                evaluate(
                    call,
                    """(() => {
                      const e=document.querySelector('.knowledge-explorer');
                      const source=[...e.querySelectorAll('summary')].find(
                        item=>item.textContent.includes('Source observations'));
                      if(!source)throw new Error('source observations are unavailable');
                      source.click();
                      const path=[...e.querySelectorAll('summary')].find(
                        item=>item.textContent.includes('Typed paths'));
                      if(path&&!path.parentElement.open)path.click();
                      const group=[...e.querySelectorAll('.knowledge-component-groups > details')]
                        .find(item=>item.querySelector('[aria-pressed=true]'));
                      if(group)group.open=true;
                    })()""",
                )
                article_id = json.dumps(selected_edge["id"])
                source_article = evaluate(
                    call,
                    "([...document.querySelectorAll("
                    + json.dumps(".knowledge-explorer-content .knowledge-assertion")
                    + ")])"
                    ".find(item=>item.id.endsWith(" + article_id + "))?.id",
                )
                assert source_article
                source_article_js = json.dumps(source_article)
                evaluate(
                    call,
                    "(() => {"
                    "window.__sourceArticle=document.getElementById("
                    + source_article_js
                    + ");window.__sourceFetches=[];"
                    "window.__evidenceResponseArrived=false;window.__releaseEvidence=null;"
                    "const originalFetch=window.fetch;"
                    "window.fetch=async(...args)=>{const response=await originalFetch(...args);"
                    "if(String(args[0]).includes('/api/knowledge/explain')||"
                    "String(args[0]).includes('/api/knowledge/evidence')){"
                    "const body=await response.clone().text();"
                    "window.__sourceFetches.push({url:String(args[0]),status:response.status,"
                    "body});"
                    "if(String(args[0]).includes('/api/knowledge/evidence')){"
                    "window.__evidenceResponseArrived=true;"
                    "return await new Promise(resolve=>{window.__releaseEvidence=()=>"
                    "resolve(new Response(body,"
                    "{status:response.status,headers:response.headers}));});"
                    "}return response;}return response;};"
                    "})()",
                )
                evaluate(
                    call,
                    "document.getElementById("
                    + source_article_js
                    + ").querySelector('button').click()",
                )
                source_button = (
                    "[...document.getElementById("
                    + source_article_js
                    + ").querySelectorAll('button')]"
                    ".find(button=>button.textContent==='View cited source text')"
                )
                wait(call, "Boolean(" + source_button + ")")
                evaluate(
                    call,
                    "(" + source_button + ").click()",
                )
                wait(call, "window.__evidenceResponseArrived")
                source_scope_before_redraw = evaluate(
                    call,
                    "(()=>{const data=JSON.parse(document.querySelector("
                    + json.dumps(".knowledge-explorer-content")
                    + ")._identity);window.__sourceEvidenceIdentity="
                    + "value=>JSON.stringify({task:"
                    + json.dumps(later_task)
                    + ",snapshot:value.snapshot_id,bundle:value.bundle?.bundle_hash,"
                    + "view:value.view,focus:value.focus,search:value.search,"
                    + "direction:value.direction,relation:value.relation,"
                    + "assertions:value.bundle?.assertions,citations:value.bundle?.citations,"
                    + "coverage:value.bundle?.coverage,conflicts:value.bundle?.conflicts,"
                    + "staleness:value.bundle?.staleness,ambiguities:value.bundle?.ambiguities,"
                    + "exclusions:value.bundle?.exclusions,truncation:value.bundle?.truncation});"
                    + "window.__oldEvidenceIdentity=window.__sourceEvidenceIdentity(data);"
                    + "return {snapshot:data.snapshot_id,bundle:data.bundle?.bundle_hash,"
                    + "view:data.view,focus:data.focus,assertions:data.bundle?.assertions?.length,"
                    + "citations:data.bundle?.citations?.length};})()",
                )
                render_count = evaluate(call, "window.__renderTrace.length")
                evaluate(call, "document.querySelector('.knowledge-explorer')._reloadExplorer()")
                wait(call, f"window.__renderTrace.length>{render_count}")
                source_scope_after_redraw = evaluate(
                    call,
                    "(()=>{const data=JSON.parse(document.querySelector("
                    + json.dumps(".knowledge-explorer-content")
                    + ")._identity);return {snapshot:data.snapshot_id,"
                    + "bundle:data.bundle?.bundle_hash,view:data.view,focus:data.focus,"
                    + "assertions:data.bundle?.assertions?.length,"
                    + "citations:data.bundle?.citations?.length,"
                    + "sameEvidenceIdentity:window.__oldEvidenceIdentity==="
                    + "window.__sourceEvidenceIdentity(data)};})()",
                )
                print(
                    "PUBLIC_SOURCE_REDRAW "
                    + json.dumps(
                        {
                            "width": width,
                            "before": source_scope_before_redraw,
                            "after": source_scope_after_redraw,
                            "sameEvidenceIdentity": source_scope_after_redraw[
                                "sameEvidenceIdentity"
                            ],
                        },
                        sort_keys=True,
                    )
                )
                evaluate(call, "window.__releaseEvidence()")
                expected_locator_js = json.dumps(expected_locator)
                source_loaded = False
                source_deadline = time.monotonic() + 8
                while time.monotonic() < source_deadline:
                    source_loaded = evaluate(
                        call,
                        "document.getElementById("
                        + source_article_js
                        + ")?.querySelector('.knowledge-source-text')?.textContent.includes("
                        + expected_locator_js
                        + ")",
                    )
                    if source_loaded:
                        break
                    time.sleep(0.05)
                if not source_loaded:
                    source_result = evaluate(
                        call,
                        "({article:!!document.getElementById("
                        + source_article_js
                        + "),sameNode:document.getElementById("
                        + source_article_js
                        + ")===window.__sourceArticle,text:document.getElementById("
                        + source_article_js
                        + ")?.querySelector('.knowledge-source-text')?.textContent,"
                        + "buttons:[...document.getElementById("
                        + source_article_js
                        + ")?.querySelectorAll('button')||[]].map(button=>button.textContent),"
                        + "articleText:document.getElementById("
                        + source_article_js
                        + ")?.innerText,fetches:window.__sourceFetches,"
                        + "renders:window.__renderTrace})",
                    )
                    pytest.fail(f"cited source did not load {expected_locator}: {source_result}")
                cited_source_text = evaluate(
                    call,
                    "document.getElementById("
                    + source_article_js
                    + ").querySelector('.knowledge-source-text').textContent",
                )
                assert expected_locator in cited_source_text
                assert evaluate(
                    call,
                    "document.getElementById(" + source_article_js + ")===window.__sourceArticle",
                )

                # A bounded public graph can leave only 21px of group overflow.
                # Expand real content, then measure after focus before choosing offsets.
                scroll_ranges = evaluate(
                    call,
                    """(() => {
                      const e=document.querySelector('.knowledge-explorer');
                      const zoom=e.querySelector('[aria-label="Graph zoom"]');
                      zoom.value='125';zoom.dispatchEvent(new Event('input',{bubbles:true}));
                      const groups=e.querySelector('.knowledge-component-groups');
                      for(const group of groups.querySelectorAll(':scope > details')){
                        if(!group.open)group.querySelector('summary').click();
                      }
                      const summary=e.querySelector('.knowledge-directed-relationships summary');
                      summary.focus();
                      const graph=e.querySelector('.knowledge-graph-scroll');
                      return {
                        focus:summary.textContent,focused:document.activeElement===summary,
                        groups:{client:groups.clientHeight,scroll:groups.scrollHeight,
                          max:groups.scrollHeight-groups.clientHeight},
                        diagram:{client:graph.clientWidth,scroll:graph.scrollWidth,
                          max:graph.scrollWidth-graph.clientWidth}
                      };
                    })()""",
                )
                assert scroll_ranges["focused"], scroll_ranges
                assert scroll_ranges["groups"]["max"] > 0, scroll_ranges
                assert scroll_ranges["diagram"]["max"] > 0, scroll_ranges
                group_offset = max(1, scroll_ranges["groups"]["max"] // 2)
                graph_offset = max(1, scroll_ranges["diagram"]["max"] // 2)
                evaluate(
                    call,
                    f"""(() => {{
                      const e=document.querySelector('.knowledge-explorer');
                      e.querySelector('.knowledge-component-groups').scrollTop={group_offset};
                      e.querySelector('.knowledge-graph-scroll').scrollLeft={graph_offset};
                    }})()""",
                )
                wait(
                    call,
                    "document.querySelector('.knowledge-explorer')._explorerState"
                    f".scrollOffsets.get('groups')?.[1]==={group_offset}&&document.querySelector("
                    "'.knowledge-explorer')._explorerState"
                    f".scrollOffsets.get('diagram')?.[0]==={graph_offset}",
                )
                before = evaluate(
                    call,
                    """(() => {
                      const e=document.querySelector('.knowledge-explorer');
                      return {
                        selected:e.querySelector('[aria-pressed=true]')?.dataset.contextNode,
                        focus:document.activeElement?.textContent,
                        zoom:e.querySelector('[aria-label="Graph zoom"]').value,
                        groupOpen:[...e.querySelectorAll('.knowledge-component-groups > details')]
                          .some(item=>item.open),
                        sourceOpen:[...e.querySelectorAll('summary')]
                          .some(item=>item.textContent.includes('Source observations')&&
                            item.parentElement.open),
                        pathsOpen:[...e.querySelectorAll('summary')]
                          .some(item=>item.textContent.includes('Typed paths')&&
                            item.parentElement.open),
                        relationshipOpen:Boolean(e.querySelector('[data-relationship][open]')),
                        groupScroll:e.querySelector('.knowledge-component-groups').scrollTop,
                        graphScroll:e.querySelector('.knowledge-graph-scroll').scrollLeft,
                        bodyWidth:document.documentElement.scrollWidth,
                        viewport:innerWidth
                      };
                    })()""",
                )
                assert before["selected"] == selected_node
                assert before["zoom"] == "125"
                assert before["groupOpen"] and before["sourceOpen"]
                assert before["pathsOpen"] and before["relationshipOpen"]
                assert before["focus"] == scroll_ranges["focus"]
                assert before["groupScroll"] == group_offset > 0
                assert before["graphScroll"] == graph_offset > 0
                assert before["bodyWidth"] <= width and before["viewport"] == width

                event_kind = f"d1.public.explorer.sse.{width}"
                assert evaluate(call, "workspaceData.task.latest_activity?.kind") != event_kind
                # Observe the real main-tree replacement, then sample beyond the
                # Explorer's restoration frame without waiting on expected offsets.
                evaluate(
                    call,
                    "void (window.__explorerSsePaint = new Promise(resolve => {"
                    "const main = document.getElementById('main');"
                    "const observer = new MutationObserver(records => {"
                    "if (!records.some(record => record.type === 'childList') || "
                    "workspaceData.task.latest_activity?.kind !== "
                    + json.dumps(event_kind)
                    + ") return;"
                    "observer.disconnect();"
                    "requestAnimationFrame(() => requestAnimationFrame(() => {"
                    "const e = document.querySelector('.knowledge-explorer');"
                    "resolve({state: {"
                    "same:e===window.keptExplorer,"
                    "selected:e.querySelector('[aria-pressed=true]')?.dataset.contextNode,"
                    "focus:document.activeElement?.textContent,"
                    "zoom:e.querySelector('[aria-label=\"Graph zoom\"]').value,"
                    "groupOpen:[...e.querySelectorAll('.knowledge-component-groups > details')]"
                    ".some(item=>item.open),"
                    "sourceOpen:[...e.querySelectorAll('summary')]"
                    ".some(item=>item.textContent.includes('Source observations')&&"
                    "item.parentElement.open),"
                    "pathsOpen:[...e.querySelectorAll('summary')]"
                    ".some(item=>item.textContent.includes('Typed paths')&&"
                    "item.parentElement.open),"
                    "relationshipOpen:Boolean(e.querySelector('[data-relationship][open]')),"
                    "groupScroll:e.querySelector('.knowledge-component-groups').scrollTop,"
                    "graphScroll:e.querySelector('.knowledge-graph-scroll').scrollLeft,"
                    "bodyWidth:document.documentElement.scrollWidth,viewport:innerWidth"
                    "}});"
                    "}));"
                    "});"
                    "observer.observe(main, {childList:true});"
                    "}));",
                )
                conn = connect(db_path)
                try:
                    HarnessController(conn).workspace(later_task).record_event(
                        event_kind, {"viewport": width}
                    )
                finally:
                    conn.close()
                paint = evaluate(call, "window.__explorerSsePaint")
                after = paint["state"]
                assert after == {"same": True, **before}

                selected_png = artifact_dir / f"public-after-sse-{width}.png"
                shot = call(
                    "Page.captureScreenshot",
                    {"format": "png", "captureBeyondViewport": False},
                )
                selected_png.write_bytes(base64.b64decode(shot["data"]))
                screenshot_records.extend(
                    {
                        "stage": stage,
                        "width": width,
                        "path": str(path),
                        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                    }
                    for stage, path in (("overview", overview_png), ("after-sse", selected_png))
                )

                evaluate(
                    call,
                    """(() => {
                      const select=document.querySelector(
                        '.knowledge-explorer select[name=snapshot]');
                      select.value="""
                    + json.dumps(first_refresh["snapshot_id"])
                    + """;
                      select.dispatchEvent(new Event('change',{bubbles:true}));
                    })()""",
                )
                wait(
                    call,
                    "document.querySelector('.knowledge-explorer [role=status]')"
                    ".textContent.includes('Historical')",
                )
                historical_status = evaluate(
                    call, "document.querySelector('.knowledge-explorer [role=status]').textContent"
                )
                evaluate(
                    call,
                    """(() => {
                      const select=document.querySelector(
                        '.knowledge-explorer select[name=snapshot]');
                      select.value='';select.dispatchEvent(new Event('change',{bubbles:true}));
                    })()""",
                )
                wait(
                    call,
                    "document.querySelector('.knowledge-explorer [role=status]')"
                    ".textContent.includes('Current')",
                )
                current_status = evaluate(
                    call, "document.querySelector('.knowledge-explorer [role=status]').textContent"
                )
                viewport_records.append(
                    {
                        "width": width,
                        "overview": overview_metrics,
                        "selected_node": selected_node,
                        "incident_edge": selected_edge["id"],
                        "path_count": len(focused_overview["paths"]),
                        "source_locator": expected_locator,
                        "scroll_ranges_after_focus": scroll_ranges,
                        "sse_event_kind": event_kind,
                        "before_sse": before,
                        "after_sse": after,
                        "historical_status": historical_status,
                        "current_status": current_status,
                    }
                )

    manifest = {
        "schema_version": 1,
        "scenario": "public mounted dashboard Explorer, later task, SSE, and snapshot history",
        "fixture_commit": subprocess.check_output(
            ["git", "-C", str(public_repo), "rev-parse", "HEAD"], text=True
        ).strip(),
        "checked_in_source_sha256": source_hashes,
        "first_task": first_task,
        "later_task": later_task,
        "initial_snapshot": first_refresh["snapshot_id"],
        "later_task_reused_initial_snapshot": reused_overview["snapshot_id"]
        == first_refresh["snapshot_id"],
        "current_snapshot": second_refresh["snapshot_id"],
        "selected_node": selected_node,
        "selected_edge": selected_edge,
        "selected_path": next(
            path
            for path in focused_overview["paths"]
            if selected_edge["id"] in path["assertion_ids"]
        ),
        "source_locator": expected_locator,
        "source_excerpt_sha256": hashlib.sha256(cited_source_text.encode()).hexdigest(),
        "screenshots": screenshot_records,
        "viewports": viewport_records,
        "limitations": [
            (
                "Receipt selection, cross-task refusal, and stale receipt withholding are covered "
                "by the separate authenticated browser fixture."
            ),
            (
                "Partial-refresh/retry UI uses a focused simulated status fixture and is not part "
                "of this public-source browser journey."
            ),
        ],
    }
    manifest_path = artifact_dir / "public-explorer-manifest.json"
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    manifest_path.write_bytes(manifest_bytes)
    manifest_hash = hashlib.sha256(manifest_bytes).hexdigest()
    print(f"PUBLIC_EXPLORER_MANIFEST path={manifest_path} sha256={manifest_hash}")
    for record in screenshot_records:
        print(
            "PUBLIC_EXPLORER_SCREENSHOT "
            f"stage={record['stage']} width={record['width']} "
            f"path={record['path']} sha256={record['sha256']}"
        )
    assert manifest_path.is_file() and all(
        Path(item["path"]).is_file() for item in screenshot_records
    )
