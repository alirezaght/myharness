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

from . import context, parsing
from . import files as classify
from .capture import LONG_HIDDEN, git
from .report import verification_status

FILE = "progress.diagram.json"
MAX_NEIGHBORS = 6
MAX_CHANGED = 12
SOLUTION_VERSION = 1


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
    if not isinstance(analysis, str):
        return info
    for line in analysis.splitlines():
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
        path.lower() in low or p.name.lower() in low or (len(p.stem) >= 3 and p.stem.lower() in low)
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
        return 'flowchart LR\n  EMPTY["No modified files yet"]'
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
    if not isinstance(text, str):
        return ""
    return re.sub(r"^[-\s]+", "", " ".join(text.split()))[:1600]


def _flow(raw):
    """Keep the same shape and text bounds for fresh and previously saved examples."""

    def plain(value):
        if not isinstance(value, str) or len(value) > 220 or any(ord(c) < 32 for c in value):
            return ""
        return " ".join(value.split())

    def pairs(rows):
        if (
            isinstance(rows, list)
            and 1 <= len(rows) <= 4
            and all(
                isinstance(pair, list) and len(pair) == 2 and all(map(plain, pair)) for pair in rows
            )
        ):
            return [[plain(a), plain(b)] for a, b in rows]
        return []

    if not isinstance(raw, dict) or raw.get("kind") not in ("branch", "sequence", "state"):
        return None
    cases = pairs(raw.get("cases"))
    trigger, rule = plain(raw.get("input")), plain(raw.get("rule"))
    if not trigger or not rule or not cases:
        return None
    flow = dict(
        kind=raw["kind"],
        input=trigger,
        rule=rule,
        same=plain(raw.get("same")),
        cases=cases,
        refs=[],
    )
    for key in ("question", "answer", "changed", "tradeoff"):
        if value := plain(raw.get(key)):
            flow[key] = value
    if raw["kind"] == "sequence" and (before := pairs(raw.get("before"))):
        flow["before"] = before
    if isinstance(raw.get("refs"), list):
        flow["refs"] = [s for ref in raw["refs"][:6] if (s := plain(ref))]
    return flow


def explanation(reply, repo, commit):
    """Optional writer account. Check locations against the immutable capture only."""
    match = re.search(r"(?m)^[ \t]*(?:- )?FLOW:[ \t]*(.{1,2400})$", reply or "")
    if not match:
        return None
    try:
        flow = _flow(json.loads(match[1]))
    except (ValueError, RecursionError):
        return None
    if not flow:
        return None
    refs = []
    for ref in flow["refs"]:
        if found := re.fullmatch(r"(.{1,180}):([1-9]\d{0,6})(?:-([1-9]\d{0,6}))?", ref):
            refs.append((found[1], int(found[2]), int(found[3] or found[2])))
    try:
        files = context.cited_sources(repo, commit, [path for path, _, _ in refs]) if refs else {}
    except (OSError, ValueError, subprocess.SubprocessError):
        files = {}
    flow["refs"] = list(
        dict.fromkeys(
            f"{p}:{n}" if n == end else f"{p}:{n}-{end}"
            for p, n, end in refs
            if n <= end <= len(files.get(p, ()))
        )
    )
    return flow


def evidence(tests, result=None):
    """Report only observations made for this attempt. Static test edges are not executions."""
    done = isinstance(result, dict)
    res = result if done else {}
    t = tests if isinstance(tests, dict) else {}
    notes = {
        n.get("code"): n.get("detail")
        for n in res.get("notes") or []
        if isinstance(n, dict) and isinstance(n.get("code"), str)
    }
    if t.get("container") or t.get("env_error"):
        label = "Tests unavailable · " + (
            "container unreachable" if t.get("container") else "environment error"
        )
    elif t.get("preexisting"):
        label = "Tests also failed on base"
    elif t.get("skipped") or (
        not t and ("no_test_command" in notes or "heavy_build_not_rerun" in notes)
    ):
        label = "Tests skipped"
    elif t.get("passed") is True and (
        t.get("exit") is None or type(t["exit"]) is int and t["exit"] == 0
    ):
        label = "Tests pass"
    elif t.get("passed") is False:
        label = "Tests fail"
    elif done or tests is not None:
        label = "Tests unavailable"
    else:
        label = "Tests pending"
    command = _first(t.get("command"))
    tone = {"Tests pass": "ok", "Tests fail": "bad"}.get(label, "wait")
    rows = [dict(text=label + (f" · {command}" if command else ""), tone=tone)]
    if not done:
        return rows + [dict(text="Review pending", tone="wait")]
    if verification := res.get("verification"):
        label = verification_status(verification).capitalize()
        command = _first(verification.get("command"))
        tone = (
            "ok"
            if verification.get("passed")
            else "wait"
            if verification.get("env_error")
            else "bad"
        )
        rows.append(dict(text=label + (f" · {command}" if command else ""), tone=tone))
    verdict = res.get("review")
    if res.get("pending_revision"):
        rows.append(dict(text=res.get("pending_message") or "Amendment pending", tone="wait"))
    if verdict == "APPROVE" and not res.get("removal_only"):
        rows.append(dict(text="Review: approved", tone="ok"))
    elif verdict == "REQUEST_CHANGES":
        rows.append(dict(text="Review: changes requested", tone="bad"))
    else:
        rows.append(dict(text="Review unavailable", tone="wait"))
    if res.get("removal_only"):
        rows.append(dict(text="Removal only · no fresh approval", tone="wait"))
    if res.get("removal_candidates") or "cut_skipped" in notes:
        rows.append(dict(text="Removal candidates remain", tone="wait"))
    if paths := res.get("possible_concurrent_files"):
        rows.append(dict(text=f"Possible concurrent edits in {len(paths)} file(s)", tone="wait"))
    for n in res.get("notes") or []:
        if isinstance(n, dict) and (
            n.get("code")
            in (
                "review_unverified",
                "review_partial",
                "reviewer_failed",
                "cut_failed",
                "writer_failed",
                "correction_failed",
            )
            # long lines shortened are listed when part of the change in them was not shown
            or (n.get("code") == "review_long_lines" and LONG_HIDDEN in str(n.get("detail")))
        ):
            rows.append(
                dict(text=f"{n['code'].replace('_', ' ')} · {_first(n.get('detail'))}", tone="wait")
            )
    findings = res.get("open_findings")
    if not isinstance(findings, list):
        findings = res.get("findings")
    if isinstance(findings, list) and findings:
        rows.append(dict(text=f"{len(findings)} open finding(s)", tone="bad"))
    status = "stopped" if res.get("stop") else res.get("status")
    if status != "approved":
        rows.append(
            dict(
                text="Stopped"
                if status == "stopped"
                else "Needs attention"
                if status == "needs_attention"
                else "Run status unknown",
                tone="bad" if status == "stopped" else "wait",
            )
        )
    return rows


def matches_attempt(meta, artifact):
    """A legacy view can omit task or revision. Reject an explicit conflict."""
    meta = meta if isinstance(meta, dict) else {}
    artifact = artifact if isinstance(artifact, dict) else {}
    return (not meta.get("attempt") or artifact.get("attempt") == meta["attempt"]) and all(
        meta.get(k) is None or artifact.get(k) is None or meta[k] == artifact[k]
        for k in ("task", "revision")
    )


def matches_capture(expected, artifact):
    if not isinstance(artifact, dict) or not matches_attempt(expected, artifact):
        return False
    expected_round = expected.get("round", expected.get("rounds"))
    artifact_round = artifact.get("round", artifact.get("rounds"))
    return (expected_round is None or artifact_round == expected_round) and (
        expected.get("commit") is None or artifact.get("commit") == expected["commit"]
    )


def solution(data, result=None, *, updates=None):
    """Normalize the current capture or a saved explanation into the shared view."""
    data = data if isinstance(data, dict) else {}
    res = result if isinstance(result, dict) else {}
    if not matches_capture(res, data):
        data = {}
    source = res if "solution" in res else data
    saved = source.get("solution")
    if (
        not isinstance(saved, dict)
        or type(saved.get("version")) is not int
        or saved["version"] != SOLUTION_VERSION
        or not matches_capture(source, saved)
        or not matches_capture(res, saved)
    ):
        saved = {}
    change = res.get("change")
    if not isinstance(change, dict):
        change = _parse_change(res.get("root_cause"))
    if not change and isinstance(data.get("change"), dict):
        change = data["change"]
    nodes = data["nodes"] if isinstance(data.get("nodes"), list) else []
    files = saved.get("files", data.get("files"))
    files = files if isinstance(files, list) else []
    files = files or [
        dict(
            name=n.get("path") or n.get("label", ""),
            added=n.get("added") or 0,
            removed=n.get("removed") or 0,
        )
        for n in nodes
        if isinstance(n, dict) and n.get("layer") == "changed"
    ]
    files = [
        dict(name=f["name"], added=f.get("added") or 0, removed=f.get("removed") or 0)
        for f in files
        if isinstance(f, dict) and isinstance(f.get("name"), str) and f["name"]
    ]
    if isinstance(res.get("files"), list):
        by_name = {f["name"]: f for f in files}
        files = [
            by_name.get(p, dict(name=p, added=0, removed=0))
            for p in res["files"]
            if isinstance(p, str)
        ]
    test_count = sum(bool(classify.TEST.search(f["name"])) for f in files)
    proof = evidence(res.get("tests", data.get("tests")), result)
    if not res and data.get("review"):
        proof = proof[:-1] + evidence(None, dict(review=data["review"]))[1:2]
    identity = {
        k: res.get(k, saved.get(k, data.get(k))) for k in ("task", "attempt", "revision", "commit")
    }
    identity["round"] = res.get("round", res.get("rounds", saved.get("round", data.get("round"))))
    if res.get("pending_revision"):
        phase = "amendment pending"
    elif any(
        isinstance(n, dict) and n.get("code") == "correction_failed" for n in res.get("notes") or []
    ):
        phase = "previous capture · correction failed"
    elif res.get("stop"):
        phase = "stopped"
    else:
        phase = "complete" if res else _first(data.get("stage")) or "live"
    fix = _first(saved.get("fix")) or _first(change.get("CHANGE")) or _first(change.get("CHOICE"))
    cause = _first(saved.get("cause")) or _first(change.get("CAUSE"))
    size = ""
    stats = res.get("size") or res
    if isinstance(stats, dict) and stats.get("added") is not None:
        size = f"+{stats['added']} −{stats.get('removed') or 0} lines"
    flow = _flow(saved.get("flow") if "solution" in source else data.get("flow"))
    # A draft belongs only to the current writer turn, never to a receipt or a capture.
    if updates is None:
        updates = saved.get("updates")
    draft = []
    if (
        not res
        and not identity["commit"]
        and phase in ("live", "updating")
        and isinstance(updates, list)
    ):
        draft = [
            s for s in updates[-3:] if isinstance(s, str) and 0 < len(s) <= 320 and s.isprintable()
        ]
    return dict(
        version=SOLUTION_VERSION,
        **identity,
        phase=phase,
        provisional=not res,
        flow=flow,
        ready=bool(cause or fix or res or flow or draft),
        updates=draft,
        counts=dict(total=len(files), source=len(files) - test_count, tests=test_count),
        cause=cause,
        owner=_first(saved.get("owner")) or _first(change.get("OWNER")),
        fix=fix,
        place=_first(saved.get("place")) or _first(change.get("PLACE")),
        reuse=_first(saved.get("reuse")) or _first(change.get("REUSE")),
        proof=[] if draft else proof,
        files=files,
        size=size,
    )


def solution_lines(sol):
    """The compact explanation shared with the terminal hosts."""
    if not sol.get("ready"):
        return [
            "Updating explanation…"
            if sol.get("phase") == "updating"
            else "Waiting for the writer’s explanation…"
        ]
    phase = sol.get("phase", "live")
    if sol.get("round"):
        phase += f" · round {sol['round']}"
    out = [f"How it works · {phase}"]
    flow = sol.get("flow")
    if sol.get("updates"):
        out.extend(["Writer’s draft", *sol["updates"]])
    elif flow:
        if flow.get("question"):
            out.append(flow["question"])
        out.extend([flow.get("answer") or flow["rule"], "Example · " + flow["input"]])
        if flow.get("answer") and flow["answer"] != flow["rule"]:
            out.append("Decision · " + flow["rule"])
        if flow.get("before"):
            out.append("Before")
            for i, (actor, action) in enumerate(flow["before"], 1):
                out.append(f"{i}. {actor} → {action}")
            out.append("After")
        for i, (label, outcome) in enumerate(flow["cases"], 1):
            out.append(f"{i}. {label} → {outcome}")
        if flow.get("changed"):
            out.append("Changed · " + flow["changed"])
        if flow["same"]:
            out.append("Unchanged · " + flow["same"])
        if flow.get("tradeoff"):
            out.append("Trade-off · " + flow["tradeoff"])
        if flow["refs"]:
            out.append("Source · " + ", ".join(flow["refs"]))
    else:
        out.append(sol["fix"] or sol["cause"] or "No explanation supplied.")
        if sol["place"] or sol["owner"]:
            out.append(sol["place"] or sol["owner"])
    if sol["proof"]:
        first, *rest = sol["proof"]
        out.append("Checks · " + first["text"])
        out.extend(p["text"] for p in rest)
    if sol["files"]:
        counts = sol["counts"]
        out.append(
            f"files  {counts['total']} changed · {counts['source']} source"
            f" · {counts['tests']} tests"
        )
        out.extend(f"       {f['name']} +{f['added']} −{f['removed']}" for f in sol["files"])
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
    identity=None,
    flow=None,
    review=None,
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
    top_deps = [p for p, _ in dep_scores.most_common(MAX_NEIGHBORS) if p not in set(top_callers)]
    top_tests = [p for p, _ in test_scores.most_common(MAX_NEIGHBORS)]

    test_status = "unknown"

    nodes = []
    path_to_id = {}

    def add_node(path, layer):
        if path in path_to_id:
            return path_to_id[path]
        nid = _mermaid_id(len(nodes) + 1)
        path_to_id[path] = nid
        added, removed = stats.get(path, (0, 0))
        syms = [s.name for s in graph.by_path.get(path, ())[:6]] if graph is not None else []
        node_find = _node_findings(path, findings)
        status = test_status if layer == "tests" else "warn" if node_find else "ok"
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

    data = dict(
        version=2,
        commit=commit,
        **(identity or {}),
        flow=flow,
        review=review,
        files=[
            dict(name=p, added=stats.get(p, (0, 0))[0], removed=stats.get(p, (0, 0))[1])
            for p in raw_paths
        ],
        tests=tests,
        stage=stage,
        change=change_info,
        nodes=nodes,
        edges=edges,
        mermaid=to_mermaid(nodes, edges),
        ascii=to_ascii(nodes, edges, change_info),
    )

    data["solution"] = solution(data)
    return data


class LiveDiagram:
    """Keep edits across rounds, but start a fresh draft for each writer turn."""

    def __init__(self, folder, identity, graph, edited_paths):
        self.folder = folder
        self.identity = identity
        self.graph = graph
        self.edited_paths = edited_paths
        self.updates = []
        self.data = None

    def edit(self, path):
        if path not in self.edited_paths:
            self.edited_paths.append(path)
            self.data = None
        elif self.data:
            return
        self._publish()

    def update(self, text):
        if text in self.updates:
            return
        self.updates = [*self.updates[-2:], text]
        self._publish()

    def _publish(self):
        # Text-only updates reuse the graph even on large repositories.
        if self.data is None:
            self.data = build(
                edited_paths=self.edited_paths,
                graph=self.graph,
                identity=self.identity,
                stage="live" if self.identity["round"] == 1 else "updating",
            )
        self.data["solution"] = solution(self.data, updates=self.updates)
        write(self.folder, self.data)


def publish(folder, repo=None, **options):
    """Keep optional presentation work outside the worker's failure path."""
    try:
        data = build(repo, **options)
        write(folder, data)
        return data
    except Exception:  # noqa: BLE001 - checks and review do not depend on the diagram
        return None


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
        path = Path(folder) / FILE
        if path.is_symlink():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, RecursionError):
        return None
