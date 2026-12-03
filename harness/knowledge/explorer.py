"""Bounded human views of the authorized graph; no independent graph or authority."""

import json
from collections import defaultdict

from harness.knowledge.models import ContextRequest, QueryLimits
from harness.knowledge.policy import validate_scope
from harness.knowledge.query import _partition, query

VIEWS = {"architecture", "code", "impact", "history"}
DIRECTIONS = {"both", "incoming", "outgoing"}
_NAVIGATION = {"defines", "described-by"}


def _kind(key):
    return key.split(":", 1)[0]


def _seeds(conn, scope, snapshot, view):
    _partition(conn, scope, snapshot)
    # Prefer engineering interfaces over code, and modules over individual symbols.
    selection = (
        "SELECT DISTINCT n.scoped_key,n.kind FROM knowledge_entities n "
        "JOIN knowledge_assertions a ON (a.subject_id=n.entity_id OR a.object_id=n.entity_id) "
        "JOIN temp.k_eligible k USING(assertion_id) WHERE n.project_id=? "
    )
    if view == "history":
        selection += "AND n.kind IN ('decision','requirement','design','task') "
    elif view != "code":
        selection += "AND (n.kind!='symbol' OR a.predicate NOT IN ('defines','described-by')) "
    count = conn.execute(
        "SELECT count(*) FROM (" + selection + ")", (scope.project_id,)
    ).fetchone()[0]
    rows = conn.execute(
        selection + "ORDER BY CASE WHEN n.kind IN ('domain','component','service','api',"
        "'endpoint','event','datastore','database') THEN 0 WHEN n.kind='module' THEN 1 "
        "WHEN n.kind='file' THEN 2 WHEN n.kind='decision' THEN 3 "
        "WHEN n.kind='symbol' THEN 6 ELSE 5 END,n.scoped_key LIMIT 40",
        (scope.project_id,),
    ).fetchall()
    return [r[0] for r in rows], count


def explore(
    conn,
    scope,
    *,
    view="architecture",
    focus="",
    search="",
    relation="",
    direction="both",
    snapshot_id=None,
):
    if view not in VIEWS or direction not in DIRECTIONS:
        raise ValueError("unsupported knowledge view or direction")
    for value, maximum in ((focus, 512), (search, 4096), (relation, 128)):
        if not isinstance(value, str) or len(value.encode()) > maximum:
            raise ValueError("invalid explorer selection")
    if snapshot_id is not None and (not isinstance(snapshot_id, str) or not snapshot_id):
        raise ValueError("invalid snapshot selection")
    project = conn.execute(
        "SELECT * FROM knowledge_projects WHERE project_id=?", (scope.project_id,)
    ).fetchone()
    base = {
        "view": view,
        "focus": focus,
        "direction": direction,
        "relation": relation,
        "project_id": scope.project_id,
        "repository": str(scope.repository),
        "task_id": scope.task_id,
        "authority": "derived context only; no approval transfer",
        "nodes": [],
        "edges": [],
        "groups": [],
        "bundle": None,
        "next_actions": ["Refresh project knowledge", "Select a component or search sources"],
    }
    if not project or not project["active_snapshot_id"]:
        if snapshot_id:
            raise PermissionError("snapshot unavailable to current project")
        return {**base, "status": "not-indexed", "snapshots": [], "dependency_analysis": "unknown"}
    project = validate_scope(conn, scope)
    selected = snapshot_id or project["active_snapshot_id"]
    snap = conn.execute(
        "SELECT * FROM knowledge_snapshots WHERE snapshot_id=? AND project_id=?",
        (selected, scope.project_id),
    ).fetchone()
    if not snap:
        raise PermissionError("snapshot unavailable to current project")
    seeds, seed_count = _seeds(conn, scope, selected, view)
    bundle = query(
        conn,
        scope,
        ContextRequest(
            search,
            (focus,) if focus else (() if search else tuple(seeds)),
            snapshot_id,
            QueryLimits(),
        ),
    ).to_dict()
    assertions = bundle["assertions"]
    citations = defaultdict(list)
    for citation in bundle["citations"]:
        citations[citation["assertion_id"]].append(citation)
    visible = []
    for assertion in assertions:
        if relation and assertion["predicate"] != relation:
            continue
        if view == "history" and not any(
            key and _kind(key) in {"decision", "requirement", "design", "task"}
            for key in (assertion["subject"], assertion["object"])
        ):
            continue
        if view != "code" and assertion["predicate"] == "defines":
            continue
        if focus and direction == "incoming" and assertion["object"] != focus:
            continue
        if focus and direction == "outgoing" and assertion["subject"] != focus:
            continue
        visible.append(assertion)
    nodes, edges = {}, []
    for assertion in visible:
        for key in (assertion["subject"], assertion["object"]):
            if not key:
                continue
            if key not in nodes and len(nodes) < 40:
                nodes[key] = {
                    "id": key,
                    "kind": _kind(key),
                    "label": key.split(":", 1)[-1],
                    "assertion_ids": [],
                    "purpose": None,
                    "group": None,
                    "classification": "inferred component"
                    if _kind(key) == "module"
                    else "source entity",
                }
            if key in nodes:
                nodes[key]["assertion_ids"].append(assertion["assertion_id"])
                if assertion["subject"] == key and assertion["predicate"] in {
                    "described-by",
                    "purpose",
                    "title",
                    "rationale",
                    "decision",
                }:
                    nodes[key]["purpose"] = assertion["text"][:512]
        if assertion["object"] and assertion["subject"] in nodes and assertion["object"] in nodes:
            edges.append(
                {
                    **assertion,
                    "id": assertion["assertion_id"],
                    "from": assertion["subject"],
                    "to": assertion["object"],
                    "inferred": assertion["verification"] != "source-backed"
                    or assertion["origin"] in {"inferred", "attributed-inference"},
                    "citations": citations[assertion["assertion_id"]],
                }
            )
    groups = defaultdict(list)
    for node in nodes.values():
        key = node["id"]
        group = (
            "package:" + key.split(":", 1)[-1].split(".")[0]
            if node["kind"] == "module"
            else "kind:" + node["kind"]
        )
        node["group"] = group
        groups[group].append(key)
    dependency_edges = [a for a in assertions if a["object"] and a["predicate"] not in _NAVIGATION]
    observation = json.loads(snap["observation_json"])
    snapshots = [
        dict(r)
        for r in conn.execute(
            "SELECT snapshot_id,parent_id,created_at FROM knowledge_snapshots WHERE project_id=? "
            "ORDER BY rowid DESC LIMIT 30",
            (scope.project_id,),
        )
    ]
    return {
        **base,
        "status": "available" if assertions else "no-current-evidence",
        "active_snapshot_id": project["active_snapshot_id"],
        "snapshot_id": selected,
        "historical": selected != project["active_snapshot_id"],
        "revision": observation,
        "snapshots": snapshots,
        "nodes": list(nodes.values()),
        "edges": edges[:40],
        "groups": [
            {"id": k, "label": k, "basis": "inferred navigation grouping", "members": v}
            for k, v in groups.items()
        ],
        "bundle": bundle,
        "relations": sorted({a["predicate"] for a in assertions if a["object"]}),
        "dependency_analysis": "partial" if dependency_edges else "unknown",
        "coverage_notice": (
            "Bounded evidence, not a complete dependency inventory. Missing edges are unknown."
        ),
        "bounds": {
            "max_nodes": 40,
            "max_edges": 40,
            "seed_candidates": seed_count,
            "omitted_nodes": len(
                {key for a in visible for key in (a["subject"], a["object"]) if key} - nodes.keys()
            ),
            "omitted_edges": len([a for a in visible if a["object"]]) - len(edges[:40]),
            "omitted_seeds": max(0, seed_count - len(seeds)),
            "omitted_assertions": len(assertions) - len(visible),
            "query_exclusions": bundle["exclusions"],
            "truncated": bundle["truncation"],
        },
        "paths": bundle["paths"],
        "impact_notice": (
            "Incoming relationships suggest likely impact; they do not prove runtime reachability."
        ),
    }
