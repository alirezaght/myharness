"""Zero-token live logical architecture diagram for a Harness task (#330).

Built deterministically in code from `context.Graph`, git diff stats, the writer's `CHANGE` block,
architecture checks, tests, and review findings — zero model calls. Saved as `progress.diagram.json`
in the task folder so every host's native widget (Claude Ink, Antigravity sidecar, Codex MCP Apps,
Gemini CLI `harness watch` / `harness diagram`) renders the exact same logical picture.
"""

import json
import re
import subprocess
from collections import Counter
from pathlib import Path, PurePosixPath

from . import files as classify
from . import parsing
from .capture import git

FILE = "progress.diagram.json"
MAX_NEIGHBORS = 6
MAX_CHANGED = 12


def _short_label(path):
    p = PurePosixPath(path)
    if p.parent.name and p.name in ("__init__.py", "index.ts", "index.js", "mod.rs"):
        return f"{p.parent.name}/{p.name}"
    return p.name


def _numstat(repo, base, commit):
    """Per-file (added, removed) line counts between `base` and `commit`."""
    if not (repo and base and commit):
        return {}
    try:
        out = git(repo, "diff", "--numstat", base, commit)
    except (OSError, subprocess.SubprocessError):
        return {}
    stats = {}
    for line in out.splitlines():
        parts = line.split("\t", 2)
        if len(parts) != 3:
            continue
        add, rem, path = parts
        stats[path] = (int(add) if add.isdigit() else 0, int(rem) if rem.isdigit() else 0)
    return stats


def _parse_change(analysis):
    info = {}
    for line in (analysis or "").splitlines():
        if ": " in line:
            key, value = line.split(": ", 1)
            if key in parsing.FIELDS and value.strip():
                info[key] = value.strip()
    return info


def _matches_text(path, text):
    if not text:
        return False
    low = text.lower()
    p = PurePosixPath(path)
    return (
        path.lower() in low
        or p.name.lower() in low
        or (len(p.stem) >= 3 and p.stem.lower() in low)
    )


def _node_findings(path, findings):
    if not findings:
        return []
    name = PurePosixPath(path).name
    hits = []
    for item in findings:
        text = item.get("text", "") if isinstance(item, dict) else str(item)
        if path in text or (len(name) >= 4 and name in text):
            hits.append(text[:140])
    return hits[:4]


def _arch_warnings(arch):
    """Extract (src, dst) or single-path warning pairs from architecture findings."""
    pairs = []
    for item in arch or ():
        path = item.get("path")
        text = item.get("text") or ""
        # Cycle messages look like `a.py -> b.py -> a.py` or mention a target path
        targets = re.findall(r"[\w./-]+\.(?:py|ts|tsx|js|jsx|go|rs|java|rb|cs)", text)
        if path and targets:
            for t in targets:
                if t != path:
                    pairs.append((path, t))
                    break
    return pairs


def _mermaid_id(idx):
    return f"N{idx}"


def _escape_mermaid(text):
    return str(text).replace('"', "'").replace("\n", " ")


def to_mermaid(nodes, edges):
    """Render a valid `flowchart LR` Mermaid diagram from structured nodes and edges."""
    if not nodes:
        return "flowchart LR\n  EMPTY[\"No modified files yet\"]"
    by_layer = {"callers": [], "changed": [], "dependencies": [], "tests": []}
    for node in nodes:
        by_layer.setdefault(node["layer"], []).append(node)
    titles = (
        ("callers", "Callers"),
        ("changed", "Changed / Owner"),
        ("dependencies", "Dependencies / Reused"),
        ("tests", "Tests"),
    )
    lines = ["flowchart LR"]
    for key, title in titles:
        group = by_layer.get(key) or []
        if not group:
            continue
        lines.append(f'  subgraph {key}["{title}"]')
        for n in group:
            suffix = ""
            if n.get("owner"):
                suffix += " ★"
            if n.get("added") or n.get("removed"):
                suffix += f" (+{n['added']}/-{n['removed']})"
            if n["layer"] == "tests":
                if n.get("status") == "pass":
                    suffix += " ✓"
                elif n.get("status") == "fail":
                    suffix += " ✗"
            label = _escape_mermaid(f"{n['label']}{suffix}")
            lines.append(f'    {n["id"]}["{label}"]')
        lines.append("  end")
    for e in edges:
        if e["kind"] == "warning":
            lines.append(f"  {e['from']} -. warning .-> {e['to']}")
        elif e["kind"] == "covers":
            lines.append(f"  {e['from']} -. covers .-> {e['to']}")
        else:
            lines.append(f"  {e['from']} --> {e['to']}")
    return "\n".join(lines)


def to_ascii(nodes, edges, change_info):
    """Compact 2–5 line Unicode logical flow for terminal and Claude Ink cards."""
    if not nodes:
        return []
    by_layer = {"callers": [], "changed": [], "dependencies": [], "tests": []}
    for n in nodes:
        by_layer.setdefault(n["layer"], []).append(n)

    def fmt_list(items, limit=3, show_delta=False):
        shown = []
        for n in items[:limit]:
            tag = "★" if n.get("owner") else ""
            delta = (
                f" (+{n['added']}/-{n['removed']})"
                if show_delta and (n.get("added") or n.get("removed"))
                else ""
            )
            mark = (
                " ✓"
                if n["layer"] == "tests" and n.get("status") == "pass"
                else " ✗"
                if n["layer"] == "tests" and n.get("status") == "fail"
                else ""
            )
            shown.append(f"{tag}{n['label']}{delta}{mark}")
        if len(items) > limit:
            shown.append(f"+{len(items) - limit}")
        return ", ".join(shown)

    out = []
    parts = []
    if by_layer["callers"]:
        parts.append(f"callers({fmt_list(by_layer['callers'], 2)})")
    if by_layer["changed"]:
        parts.append(f"[{fmt_list(by_layer['changed'], 3, show_delta=True)}]")
    if by_layer["dependencies"]:
        parts.append(f"reuses({fmt_list(by_layer['dependencies'], 2)})")
    if parts:
        out.append(" ──▶ ".join(parts))
    if by_layer["tests"]:
        out.append(f"tests: {fmt_list(by_layer['tests'], 3)}")
    warnings = [e for e in edges if e["kind"] == "warning"]
    if warnings:
        out.append(f"⚠ {len(warnings)} boundary warning(s)")
    if change_info.get("OWNER"):
        out.append(f"owner: {change_info['OWNER'][:88]}")
    if change_info.get("CAUSE"):
        out.append(f"cause: {change_info['CAUSE'][:88]}")
    elif change_info.get("PLACE"):
        out.append(f"place: {change_info['PLACE'][:88]}")
    if change_info.get("CHANGE"):
        out.append(f"plan: {change_info['CHANGE'][:88]}")
    return out


def _first(text):
    return re.sub(r"^[-\s]+", "", " ".join(str(text or "").split()))


def solution(data, result=None):
    """The solution at a glance, for every host: cause, fix, proof and the files (0 model calls).

    Built from the stored diagram (the writer's CHANGE block, the changed files, the tests' state)
    and, once the run has ended, its result (`status`, `findings`, `stop`, `added`, `removed`).
    `ready` is false until the writer has stated its cause or change."""
    data = data if isinstance(data, dict) else {}
    change = data.get("change") if isinstance(data.get("change"), dict) else {}
    nodes = [n for n in data.get("nodes") or [] if isinstance(n, dict)]
    files = [
        dict(name=n.get("label", ""), added=n.get("added") or 0, removed=n.get("removed") or 0)
        for n in nodes
        if n.get("layer") == "changed"
    ]
    tests = [n.get("status") for n in nodes if n.get("layer") == "tests"]
    state = "fail" if "fail" in tests else "pass" if "pass" in tests else "unknown"
    proof = [
        dict(
            text={"pass": "Tests pass", "fail": "Tests fail"}.get(state, "Tests not run yet"),
            tone={"pass": "ok", "fail": "bad"}.get(state, "wait"),
        )
    ]
    if not isinstance(result, dict):
        proof.append(dict(text="Review pending", tone="wait"))
    elif result.get("stop"):
        proof.append(dict(text="Stopped", tone="bad"))
    elif result.get("findings"):
        proof.append(dict(text=f"{len(result['findings'])} open finding(s)", tone="bad"))
    else:
        proof.append(dict(text=f"Review: {result.get('status') or 'done'}", tone="ok"))
    fix = _first(change.get("CHANGE")) or _first(change.get("CHOICE"))
    cause = _first(change.get("CAUSE"))
    size = ""
    if isinstance(result, dict) and result.get("added") is not None:
        size = f"+{result['added']} −{result.get('removed') or 0} lines"
    return dict(
        ready=bool(cause or fix),
        cause=cause,
        owner=_first(change.get("OWNER")),
        fix=fix,
        place=_first(change.get("PLACE")),
        reuse=_first(change.get("REUSE")),
        proof=proof,
        files=files,
        size=size,
    )


def solution_lines(sol):
    """`solution` as plain terminal rows: cause, fix, proof, files."""
    if not sol["ready"]:
        return ["The solution is drawn once the writer has stated its cause and change."]
    out = [f"cause  {sol['cause'] or '—'}"]
    if sol["owner"]:
        out.append(f"       owner: {sol['owner']}")
    out.append(f"fix    {sol['fix'] or '—'}")
    if sol["place"]:
        out.append(f"       where: {sol['place']}")
    elif sol["reuse"]:
        out.append(f"       reuses: {sol['reuse']}")
    out.append("proof  " + " · ".join(p["text"] for p in sol["proof"]))
    if sol["files"]:
        chips = ", ".join(f"{f['name']} +{f['added']} −{f['removed']}" for f in sol["files"][:6])
        more = f" (+{len(sol['files']) - 6} more)" if len(sol["files"]) > 6 else ""
        out.append(f"files  {chips}{more}")
    return out


def build(
    repo=None,
    *,
    base=None,
    commit=None,
    changed=None,
    graph=None,
    analysis="",
    arch=None,
    tests=None,
    findings=None,
    edited_paths=None,
    stage="live",
):
    """Build the logical architecture diagram dict from repository state (0 model calls)."""
    raw_paths = list(dict.fromkeys(changed if changed is not None else (edited_paths or [])))
    raw_paths = [p for p in raw_paths if p]
    stats = _numstat(repo, base, commit)
    change_info = _parse_change(analysis)

    changed_prod = [p for p in raw_paths if not classify.TEST.search(p)][:MAX_CHANGED]
    changed_tests = [p for p in raw_paths if classify.TEST.search(p)][:MAX_NEIGHBORS]
    changed_set = set(changed_prod)

    caller_scores = Counter()
    dep_scores = Counter()
    test_scores = Counter({t: 10 for t in changed_tests})
    raw_edges = []  # (src_path, dst_path, kind)

    if graph is not None and changed_prod:
        # Import edges from the graph
        for src, targets in graph.import_edges.items():
            src_is_test = bool(classify.TEST.search(src))
            for dst in targets:
                if src in changed_set and dst not in changed_set and not classify.TEST.search(dst):
                    dep_scores[dst] += 2
                    raw_edges.append((src, dst, "imports"))
                elif dst in changed_set and src not in changed_set:
                    if src_is_test:
                        test_scores[src] += 2
                        raw_edges.append((src, dst, "covers"))
                    else:
                        caller_scores[src] += 2
                        raw_edges.append((src, dst, "imports"))
                elif src in changed_set and dst in changed_set and src != dst:
                    raw_edges.append((src, dst, "imports"))

        # Symbol-level call & test-coverage edges
        for path in changed_prod:
            for sym in graph.by_path.get(path, ()):
                for caller in graph.callers.get(sym.id, ()):
                    if caller.path != path and not classify.TEST.search(caller.path):
                        if caller.path not in changed_set:
                            caller_scores[caller.path] += 1
                        raw_edges.append((caller.path, path, "calls"))
                for callee in graph.callees.get(sym.id, ()):
                    if callee.path != path and not classify.TEST.search(callee.path):
                        if callee.path not in changed_set:
                            dep_scores[callee.path] += 1
                        raw_edges.append((path, callee.path, "calls"))
                for cov_id in graph.covered_by.get(sym.id, ()):
                    cov = graph.by_id.get(cov_id)
                    if cov:
                        test_scores[cov.path] += 2
                        raw_edges.append((cov.path, path, "covers"))

    top_callers = [p for p, _ in caller_scores.most_common(MAX_NEIGHBORS)]
    top_deps = [
        p for p, _ in dep_scores.most_common(MAX_NEIGHBORS) if p not in set(top_callers)
    ]
    top_tests = [p for p, _ in test_scores.most_common(MAX_NEIGHBORS)]

    # Test pass/fail status from checks
    if isinstance(tests, dict) and "passed" in tests:
        test_status = "pass" if tests["passed"] else "fail"
    else:
        test_status = "unknown"

    nodes = []
    path_to_id = {}

    def add_node(path, layer):
        if path in path_to_id:
            return path_to_id[path]
        nid = _mermaid_id(len(nodes) + 1)
        path_to_id[path] = nid
        added, removed = stats.get(path, (0, 0))
        syms = (
            [s.name for s in graph.by_path.get(path, ())[:6]]
            if graph is not None
            else []
        )
        node_find = _node_findings(path, findings)
        status = (
            test_status
            if layer == "tests"
            else "warn"
            if node_find
            else "ok"
        )
        nodes.append(
            dict(
                id=nid,
                path=path,
                label=_short_label(path),
                layer=layer,
                owner=layer == "changed" and _matches_text(path, change_info.get("OWNER")),
                reused=layer == "dependencies" and _matches_text(path, change_info.get("REUSE")),
                added=added,
                removed=removed,
                symbols=syms,
                status=status,
                findings=node_find,
            )
        )
        return nid

    for p in top_callers:
        add_node(p, "callers")
    for p in changed_prod:
        add_node(p, "changed")
    for p in top_deps:
        add_node(p, "dependencies")
    for p in top_tests:
        add_node(p, "tests")

    # Deduplicate edges between included nodes
    edges = []
    seen_edges = set()
    for src, dst, kind in raw_edges:
        if src in path_to_id and dst in path_to_id and src != dst:
            key = (path_to_id[src], path_to_id[dst], kind)
            if key not in seen_edges:
                seen_edges.add(key)
                edges.append({"from": path_to_id[src], "to": path_to_id[dst], "kind": kind})

    # Overlay architecture warnings (cycles / reversed dependencies)
    for src, dst in _arch_warnings(arch):
        if src in path_to_id and dst in path_to_id and src != dst:
            key = (path_to_id[src], path_to_id[dst], "warning")
            if key not in seen_edges:
                seen_edges.add(key)
                edges.append({"from": path_to_id[src], "to": path_to_id[dst], "kind": "warning"})

    # If tests changed without any production file edits, link changed tests as active targets
    return dict(
        version=1,
        stage=stage,
        change=change_info,
        nodes=nodes,
        edges=edges,
        mermaid=to_mermaid(nodes, edges),
        ascii=to_ascii(nodes, edges, change_info),
    )


def write(folder, data):
    """Atomically save `progress.diagram.json` in `folder`. Never raises."""
    try:
        path = Path(folder) / FILE
        tmp = Path(folder) / (FILE + ".tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(path)
    except Exception:  # noqa: BLE001, S110 - diagram is a view; never affects the run
        pass


def read(folder):
    """Read `progress.diagram.json` from `folder`, or None."""
    try:
        data = json.loads((Path(folder) / FILE).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None
