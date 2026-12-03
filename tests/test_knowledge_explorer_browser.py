"""Responsive and disclosure behavior for the mounted project explorer."""

import json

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
