"""Partition-first, bounded lexical and typed relationship retrieval."""

import json
from collections import Counter, deque
from time import monotonic

from harness.db import transaction, utcnow
from harness.knowledge.context_ranking import (
    RANKING_VERSION,
    declared_test_relevance,
    fit_context,
    name_relevance,
    ranked_candidates,
    reasons,
)
from harness.knowledge.context_ranking import (
    tokens as context_tokens,
)
from harness.knowledge.context_request import (
    candidate_context,
    candidate_sources,
    derive_binding,
    preferences,
    task_aware,
)
from harness.knowledge.identity import resolve
from harness.knowledge.models import (
    MAX_REFRESH_BYTES,
    MAX_SOURCE_BYTES,
    ContextBundle,
    ContextRequest,
    canonical,
    digest,
)
from harness.knowledge.policy import policy_digest, validate_scope
from harness.knowledge.receipts import record as record_receipt
from harness.knowledge.sources import SourceSizeCapped, _git, read_source

_DEFAULT_CONTEXT_REQUEST = ContextRequest()
CANDIDATE_CAP = 2000
_RELATIONS = {
    "imports",
    "calls",
    "produces",
    "consumes",
    "routes-to",
    "implements",
    "relevant-test",
    "serves-endpoint",
    "calls-endpoint",
    "defines",
    "references",
    "supersedes",
    "version-of",
    "governed-by",
    "designed-by",
    "observed-at",
}
_ROW = (
    "SELECT a.*,s.scoped_key AS subject,o.scoped_key AS object "
    "FROM knowledge_assertions a JOIN temp.k_eligible k USING(assertion_id) "
    "JOIN knowledge_entities s ON s.entity_id=a.subject_id "
    "LEFT JOIN knowledge_entities o ON o.entity_id=a.object_id "
)


def visible_coverage(conn, scope, coverage, snapshot):
    """Project diagnostics using source bindings, including retained pre-fix rows."""
    bindings = {}
    for row in conn.execute(
        "SELECT s.locator,s.visibility,v.version_id,v.observation_json,v.extraction_status,"
        "t.detail_json FROM knowledge_snapshot_sources m JOIN knowledge_sources s USING(source_id) "
        "JOIN knowledge_source_versions v USING(version_id) LEFT JOIN "
        "knowledge_snapshot_source_state t ON t.snapshot_id=m.snapshot_id "
        "AND t.source_id=m.source_id WHERE m.snapshot_id=? AND s.project_id=?",
        (snapshot, scope.project_id),
    ):
        observed = json.loads(row["observation_json"])
        detail = json.loads(row["detail_json"]) if row["detail_json"] else {}
        visibility = detail.get("visibility", observed.get("visibility", row["visibility"]))
        # Old deferred placeholders defaulted to public without recording their owner.
        # A new source-bound gap records visibility explicitly in its state detail.
        if (
            row["extraction_status"] == "unread"
            and visibility == "project"
            and ("visibility" not in detail)
        ):
            visibility = None
        bindings[row["locator"]] = (visibility, row["version_id"])
    allowed = {"project", "task:" + scope.task_id} if scope.task_id else {"project"}
    visible = []
    for gap in coverage:
        name = gap.get("locator")
        binding = bindings.get(name)
        visibility = gap.get("visibility")
        if name:
            if binding:
                bound_visibility, version = binding
                if bound_visibility not in allowed:
                    continue
                if scope.permitted_source_versions is not None and (
                    version not in scope.permitted_source_versions
                ):
                    continue
                if visibility is None:
                    visibility = bound_visibility
            elif visibility is None or scope.permitted_source_versions is not None:
                # Unbound legacy locators have no trustworthy public/private classification.
                continue
        if visibility is None and not name:
            if gap.get("status") in {"structured-source-unavailable", "structured-record-cap"}:
                # Retained task-record diagnostics did not record a trustworthy task owner.
                continue
            visibility = "project"
        if visibility in allowed:
            visible.append(gap)
    return visible


def _partition(conn, scope, snapshot):
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS k_snapshot(snapshot_id TEXT)")
    conn.execute("DELETE FROM temp.k_snapshot")
    conn.execute("INSERT INTO temp.k_snapshot VALUES (?)", (snapshot,))
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS k_versions(version_id TEXT PRIMARY KEY)")
    conn.execute("DELETE FROM temp.k_versions")
    conn.execute(
        "INSERT INTO temp.k_versions SELECT m.version_id FROM knowledge_snapshot_sources m "
        "JOIN knowledge_sources s USING(source_id) JOIN knowledge_source_versions v "
        "USING(version_id) "
        "WHERE m.snapshot_id=? AND s.project_id=? AND "
        "(json_extract(v.observation_json,'$.visibility') IS NULL "
        "OR json_extract(v.observation_json,'$.visibility')='project' "
        "OR json_extract(v.observation_json,'$.visibility')=?) "
        "AND m.membership_state='present' AND NOT EXISTS (SELECT 1 FROM knowledge_purges p "
        "WHERE p.target_kind='source-version' AND p.target_sha256=v.version_id) "
        "AND NOT EXISTS (SELECT 1 FROM knowledge_evidence pe JOIN knowledge_assertion_state ps "
        "USING(assertion_id) WHERE pe.version_id=v.version_id) "
        "AND (NOT EXISTS (SELECT 1 FROM knowledge_source_class c WHERE c.source_id=s.source_id "
        "AND c.material_class='lesson-import') AND NOT EXISTS "
        "(SELECT 1 FROM knowledge_import_sources i WHERE i.version_id=m.version_id) "
        "AND s.kind!='lesson' "
        "AND s.locator NOT LIKE 'docs/knowledge/imports/%' OR EXISTS "
        "(SELECT 1 FROM knowledge_import_sources i JOIN knowledge_grants g USING(grant_id) "
        "JOIN knowledge_imports l ON l.grant_id=i.grant_id AND l.lesson_id=i.lesson_id "
        "AND l.version=i.version AND l.project_id=? WHERE i.version_id=m.version_id "
        "AND g.source_project=json_extract(v.observation_json,'$.source_project') "
        "AND g.destination_project=? AND "
        "g.material_sha256=json_extract(v.observation_json,'$.lesson_sha256') "
        "AND g.approval_ref=json_extract(v.observation_json,'$.approval_ref') "
        "AND i.lesson_id=json_extract(v.observation_json,'$.lesson_id') "
        "AND i.version=json_extract(v.observation_json,'$.lesson_version') AND "
        "g.revoked_at IS NULL))",
        (
            snapshot,
            scope.project_id,
            "task:" + (scope.task_id or ""),
            scope.project_id,
            scope.project_id,
        ),
    )
    if scope.permitted_source_versions is not None:
        # No variable-number IN clause or corpus-dependent candidate statistics.
        conn.execute("CREATE TEMP TABLE IF NOT EXISTS k_allowed(version_id TEXT PRIMARY KEY)")
        conn.execute("DELETE FROM temp.k_allowed")
        conn.executemany(
            "INSERT INTO temp.k_allowed VALUES (?)",
            [(v,) for v in sorted(scope.permitted_source_versions)],
        )
        conn.execute(
            "DELETE FROM temp.k_versions WHERE version_id NOT IN (SELECT version_id FROM "
            "temp.k_allowed)"
        )
    conn.execute(
        "CREATE TEMP TABLE IF NOT EXISTS k_possible(assertion_id TEXT PRIMARY KEY,rowid INTEGER)"
    )
    conn.execute(
        "CREATE TEMP TABLE IF NOT EXISTS k_eligible(assertion_id TEXT PRIMARY KEY,rowid INTEGER)"
    )
    conn.execute("DELETE FROM temp.k_possible")
    conn.execute("DELETE FROM temp.k_eligible")
    conn.execute(
        "INSERT INTO temp.k_possible SELECT a.assertion_id,a.rowid FROM knowledge_assertions a "
        "JOIN knowledge_snapshot_assertions m USING(assertion_id) WHERE m.snapshot_id=? "
        "AND a.project_id=? AND NOT EXISTS (SELECT 1 FROM knowledge_assertion_state p "
        "WHERE p.assertion_id=a.assertion_id) AND EXISTS (SELECT 1 FROM knowledge_evidence e "
        "JOIN temp.k_versions v USING(version_id) WHERE e.assertion_id=a.assertion_id) "
        "AND NOT EXISTS (SELECT 1 FROM knowledge_evidence e WHERE e.assertion_id=a.assertion_id "
        "AND NOT EXISTS (SELECT 1 FROM temp.k_versions v WHERE v.version_id=e.version_id))",
        (snapshot, scope.project_id),
    )
    # Admit roots then nodes whose entire parent set is admitted. Cycles never enter.
    conn.execute(
        "INSERT INTO temp.k_eligible SELECT p.* FROM temp.k_possible p WHERE NOT EXISTS "
        "(SELECT 1 FROM knowledge_derivations d WHERE d.assertion_id=p.assertion_id)"
    )
    while True:
        changed = conn.execute(
            "INSERT OR IGNORE INTO temp.k_eligible SELECT p.* FROM temp.k_possible p "
            "WHERE NOT EXISTS (SELECT 1 FROM knowledge_derivations d "
            "WHERE d.assertion_id=p.assertion_id AND NOT EXISTS (SELECT 1 FROM temp.k_eligible e "
            "WHERE e.assertion_id=d.parent_assertion_id))"
        ).rowcount
        if not changed:
            break


def _evidence(conn, aid):
    refs = [
        dict(r)
        for r in conn.execute(
            "SELECT e.*,v.content_sha256,s.locator,CASE WHEN s.locator LIKE "
            "'docs/knowledge/imports/%' THEN 'lesson' ELSE s.kind END AS "
            "kind,v.observation_json FROM "
            "knowledge_evidence e "
            "JOIN knowledge_source_versions v USING(version_id) JOIN knowledge_sources s "
            "USING(source_id) "
            "JOIN temp.k_eligible k ON k.assertion_id=e.assertion_id WHERE e.assertion_id=? "
            "ORDER BY e.version_id,e.start_byte,e.end_byte",
            (aid,),
        )
    ]

    from harness.knowledge.commit_sources import snapshot_observation

    for ref in refs:
        ref["observation_json"] = canonical(snapshot_observation(conn, ref))
    return refs


def _citation_current(scope, ref, *, conn=None, cache=None, reads=None):
    cache = {} if cache is None else cache
    key = ref["version_id"]
    read_limit = MAX_SOURCE_BYTES
    try:
        if key not in cache:
            if reads is not None:
                if reads["count"] >= reads.get("max_count", 80) or (
                    reads["bytes"] >= reads.get("max_bytes", MAX_REFRESH_BYTES)
                ):
                    reads["limited"] = True
                    reads.setdefault("limited_versions", set()).add(key)
                    return False
                reads["count"] += 1
            if reads is not None:
                read_limit = min(
                    MAX_SOURCE_BYTES, reads.get("max_bytes", MAX_REFRESH_BYTES) - reads["bytes"]
                )
            kind = ref.get("kind", "text")
            observation = json.loads(ref["observation_json"])
            if kind in {"python", "text"} and observation.get("mode") == "commit":
                from harness.knowledge.commit_sources import read_blob

                raw = read_blob(scope.repository, observation, read_limit)
            elif kind in {"python", "text"}:
                raw = read_source(scope.repository, ref["locator"], read_limit)
            elif kind == "lesson" and conn is not None:
                from harness.knowledge.lessons import current_bytes

                raw = current_bytes(conn, scope, ref)
            elif (
                kind in {"requirements", "design", "checkpoint", "task-event", "execution-event"}
                and conn is not None
            ):
                from harness.knowledge.adapters import current_bytes

                raw = current_bytes(conn, scope, kind, json.loads(ref["observation_json"]))
            elif kind == "contribution" and conn is not None:
                from harness.knowledge.contributions import current_bytes

                raw = current_bytes(conn, scope, json.loads(ref["observation_json"]))
            elif kind == "artifact":
                observation = json.loads(ref["observation_json"])
                if observation.get("artifact_sha256") != ref["content_sha256"]:
                    return False
                raw = read_source(scope.repository, observation["artifact_locator"], read_limit)
            else:
                # Contribution and lesson carriers require their supervisor-validated resolver.
                return False
            if len(raw) > read_limit:
                if reads is not None:
                    reads["limited"] = True
                    reads.setdefault("limited_versions", set()).add(key)
                cache[key] = (b"", "")
                return False
            if reads is not None:
                reads["bytes"] += len(raw)
            cache[key] = (raw, digest(raw))
        raw, content_hash = cache[key]
        return (
            0 <= ref["start_byte"] <= ref["end_byte"] <= len(raw)
            and content_hash == ref["content_sha256"]
            and digest(raw[ref["start_byte"] : ref["end_byte"]]) == ref["span_sha256"]
        )
    except (OSError, UnicodeError, ValueError, KeyError, LookupError) as error:
        if (
            reads is not None
            and isinstance(error, SourceSizeCapped)
            and read_limit < MAX_SOURCE_BYTES
        ):
            reads["limited"] = True
            reads.setdefault("limited_versions", set()).add(key)
        cache[key] = (b"", "")
        return False


def _head_observation(conn, scope, snapshot):
    cursor = conn.execute(
        "SELECT head,branch,mode FROM knowledge_snapshot_cursor WHERE snapshot_id=?", (snapshot,)
    ).fetchone()
    if cursor and cursor["mode"] == "commit":
        return [{"status": "immutable-commit-evidence", "commit": cursor["head"]}]
    if not cursor or not cursor["head"]:
        return []
    head = _git(scope.repository, "rev-parse", "HEAD")
    branch = _git(scope.repository, "symbolic-ref", "--quiet", "HEAD")
    current = head.stdout.decode().strip() if not head.returncode else None
    current_branch = branch.stdout.decode().strip() if not branch.returncode else None
    if current == cursor["head"]:
        return [] if current_branch == cursor["branch"] else [{"status": "snapshot-branch-changed"}]
    if not current:
        return [{"status": "ancestry-unknown"}]
    ancestry = _git(scope.repository, "merge-base", "--is-ancestor", cursor["head"], current)
    return [
        {
            "status": {0: "snapshot-behind-head", 1: "snapshot-diverged"}.get(
                ancestry.returncode, "ancestry-unknown"
            )
        }
    ]


def _candidates(conn, scope, request, exclusions, semantic=None, mode="graph"):
    semantic = semantic or {}
    references, ambiguities = set(), []
    for ref in dict.fromkeys((*request.entity_refs, *request.affected_entities)):
        alternatives = resolve(conn, scope.project_id, ref)
        references.update(alternatives)
        if len(alternatives) != 1:
            ambiguities.append(
                {
                    "reference": ref,
                    "status": "ambiguous-identity" if alternatives else "unresolved-identity",
                    "alternatives": list(alternatives),
                }
            )
    tokens = context_tokens(request)
    ids = set()
    if tokens:
        expression = " OR ".join('"' + token.replace('"', '""') + '"' for token in tokens)
        # Evaluate the full-text match once, then intersect: a join let SQLite re-run MATCH per
        # eligible row, which is quadratic in common tokens on a large snapshot (#12).
        if task_aware(request):
            # Score only eligible rows before capping. Hash order otherwise discards useful
            # evidence before typed ranking; global FTS statistics must not rank other projects.
            score = " + ".join("(instr(haystack, ?) > 0)" for _ in tokens)
            lexical = (
                "WITH m AS MATERIALIZED (SELECT rowid AS r FROM knowledge_assertion_fts "
                "WHERE knowledge_assertion_fts MATCH ?), permitted AS MATERIALIZED ("
                "SELECT a.assertion_id,lower(s.scoped_key || ' ' || coalesce(o.scoped_key,'') "
                "|| ' ' || a.text) AS haystack FROM knowledge_assertions a "
                "JOIN temp.k_eligible k USING(assertion_id) "
                "JOIN knowledge_entities s ON s.entity_id=a.subject_id "
                "LEFT JOIN knowledge_entities o ON o.entity_id=a.object_id "
                "WHERE k.rowid IN (SELECT r FROM m)) SELECT assertion_id FROM permitted "
                "ORDER BY (" + score + ") DESC,assertion_id LIMIT ?"
            )
            matched = conn.execute(lexical, (expression, *tokens, CANDIDATE_CAP))
        else:
            matched = conn.execute(
                "WITH m AS MATERIALIZED (SELECT rowid AS r FROM knowledge_assertion_fts "
                "WHERE knowledge_assertion_fts MATCH ?) SELECT k.assertion_id FROM "
                "temp.k_eligible k WHERE k.rowid IN (SELECT r FROM m) "
                "ORDER BY k.assertion_id LIMIT ?",
                (expression, CANDIDATE_CAP),
            )
        ids.update(r[0] for r in matched)
        # Legacy snapshots use a bounded permitted-only slice, without backfill.
        legacy = conn.execute(
            _ROW
            + "WHERE NOT EXISTS (SELECT 1 FROM knowledge_assertion_fts f WHERE f.rowid=a.rowid) "
            "ORDER BY a.assertion_id LIMIT ?",
            (CANDIDATE_CAP,),
        ).fetchall()
        for row in legacy:
            haystack = f"{row['subject']} {row['object'] or ''} {row['text']}".lower()
            if any(t in haystack for t in tokens):
                ids.add(row["assertion_id"])
        if len(legacy) == CANDIDATE_CAP:
            exclusions["legacy-candidate-cap"] += 1
    explicit = set()
    for ref in sorted(references):
        if len(explicit) >= CANDIDATE_CAP:
            exclusions["candidate-cap"] += 1
            break
        explicit.update(
            r[0]
            for r in conn.execute(
                "SELECT a.assertion_id FROM knowledge_assertions a JOIN temp.k_eligible k "
                "USING(assertion_id) "
                "WHERE a.subject_id=(SELECT entity_id FROM knowledge_entities WHERE "
                "project_id=? AND scoped_key=?) "
                "OR a.object_id=(SELECT entity_id FROM knowledge_entities WHERE "
                "project_id=? AND scoped_key=?) "
                "ORDER BY a.assertion_id LIMIT ?",
                (scope.project_id, ref, scope.project_id, ref, CANDIDATE_CAP - len(explicit)),
            )
        )
    source_explicit = set()
    if task_aware(request):
        source_explicit, guidance = candidate_sources(conn, request, CANDIDATE_CAP)
        explicit.update(source_explicit | guidance)
    if mode == "semantic":
        ids = set(semantic)
    else:
        ids.update(semantic)
    ids.update(explicit)
    if len(ids) >= CANDIDATE_CAP:
        exclusions["candidate-cap"] += 1
    ids = [*sorted(source_explicit), *sorted(explicit - source_explicit), *sorted(ids - explicit)][
        :CANDIDATE_CAP
    ]
    rows = {}
    for aid in ids:
        row = conn.execute(_ROW + "WHERE a.assertion_id=?", (aid,)).fetchone()
        rows[aid] = dict(row)
    ordered = sorted(
        rows,
        key=lambda aid: (
            -int(aid in explicit),
            -int(declared_test_relevance(rows[aid])),
            -sum(
                t
                in f"{rows[aid]['subject']} {rows[aid]['object'] or ''} {rows[aid]['text']}".lower()
                for t in tokens
            ),
            aid,
        ),
    )
    if semantic:
        lexical_ranks = {
            aid: rank
            for rank, aid in enumerate(ordered, 1)
            if aid not in semantic
            or any(
                t
                in f"{rows[aid]['subject']} {rows[aid]['object'] or ''} {rows[aid]['text']}".lower()
                for t in tokens
            )
        }
        semantic_ranks = {aid: rank for rank, aid in enumerate(semantic, 1)}
        for aid, row in rows.items():
            row["_fusion"] = (1 / (60 + lexical_ranks[aid]) if aid in lexical_ranks else 0) + (
                1 / (60 + semantic_ranks[aid]) if aid in semantic_ranks else 0
            )
        ordered.sort(key=lambda aid: (-int(aid in explicit), -rows[aid]["_fusion"], aid))
    if task_aware(request):
        located = candidate_context(conn, rows, CANDIDATE_CAP)
        for row in rows.values():
            row["_resolved_reference"] = row["subject"] in references or row["object"] in references
            row["_reference_definition"] = (
                row["predicate"] == "defines" and row["object"] in references
            )
        ordered = ranked_candidates(rows, request, located, exclusions)
    return rows, ordered, ambiguities, references


def _path(row, entity):
    reverse = row["object"] == entity
    return {
        "assertion_id": row["assertion_id"],
        "predicate": row["predicate"],
        "direction": "reverse" if reverse else "forward",
        "from": row["object"] if reverse else row["subject"],
        "to": row["subject"] if reverse else row["object"],
    }


def _expand(conn, rows, seeds, references, limits, exclusions, *, examined=0, per_hub=None):
    selected, paths = list(seeds), {}
    queue = deque()
    for aid in seeds:
        row = rows[aid]
        edge = next(
            (
                _path(row, ref)
                for ref in sorted(references)
                if ref in {row["subject"], row["object"]}
            ),
            None,
        )
        if edge and limits.hops and row["object"] and row["predicate"] in _RELATIONS:
            paths[aid] = {"assertion_ids": [aid], "edges": [edge], "impact": "likely-source-impact"}
        queue.append((aid, 0))
    visited_entities = set()
    while queue and examined < limits.examined_edges:
        aid, depth = queue.popleft()
        if depth >= limits.hops:
            continue
        row = rows[aid]
        for entity_id in sorted({row["subject_id"], row["object_id"]} - {None}):
            if entity_id in visited_entities:
                continue
            visited_entities.add(entity_id)
            remaining = limits.examined_edges - examined
            if not remaining:
                break
            allowance = min(remaining, per_hub) if per_hub else remaining
            edges = conn.execute(
                _ROW + "WHERE (a.subject_id=? OR a.object_id=?) AND a.object_id IS NOT NULL "
                "AND a.predicate IN (" + ",".join("?" for _ in _RELATIONS) + ") "
                "ORDER BY a.assertion_id LIMIT ?",
                (entity_id, entity_id, *sorted(_RELATIONS), allowance),
            ).fetchall()
            examined += len(edges)
            if per_hub and len(edges) == allowance:
                exclusions["hub-edge-budget"] += 1
            for edge in edges:
                other = edge["assertion_id"]
                if other in selected:
                    continue
                rows[other] = dict(edge)
                selected.append(other)
                connecting = row["subject"] if entity_id == row["subject_id"] else row["object"]
                prefix = list(paths.get(aid, {"edges": []})["edges"])
                if prefix and prefix[-1]["to"] != connecting:
                    # A branch at an earlier node starts from that node's actual prefix.
                    cut = next(
                        (i for i, step in enumerate(prefix) if step["from"] == connecting), None
                    )
                    prefix = prefix[:cut] if cut is not None else []
                typed = [*prefix, _path(edge, connecting)]
                if len(typed) <= limits.hops:
                    paths[other] = {
                        "assertion_ids": [step["assertion_id"] for step in typed],
                        "edges": typed,
                        "impact": "likely-source-impact",
                    }
                queue.append((other, depth + 1))
    # Hydrate reached entities only after typed traversal has had its work allowance.
    # Scalar facts have citations, but never become graph edges or traversal roots.
    entities = (
        list(
            dict.fromkeys(
                entity_id
                for aid in selected
                if aid in seeds or aid in paths
                for entity_id in (rows[aid]["subject_id"], rows[aid]["object_id"])
                if entity_id is not None
            )
        )
        if limits.hops
        else []
    )
    for entity_id in entities:
        remaining = limits.examined_edges - examined
        if not remaining:
            exclusions["edge-budget"] += 1
            break
        allowance = min(remaining, per_hub) if per_hub else remaining
        facts = conn.execute(
            _ROW + "WHERE a.subject_id=? AND a.object_id IS NULL ORDER BY a.assertion_id LIMIT ?",
            (entity_id, allowance),
        ).fetchall()
        examined += len(facts)
        if len(facts) == allowance:
            exclusions[
                "hub-fact-budget" if per_hub and allowance < remaining else "edge-budget"
            ] += 1
        for fact in facts:
            other = fact["assertion_id"]
            if other not in selected:
                rows[other] = dict(fact)
                selected.append(other)
    if queue and examined == limits.examined_edges:
        exclusions["edge-budget"] += 1
    return selected, paths, examined


def _integrity(rows):
    groups, decisions, conflicts = {}, {}, []
    for row in rows.values():
        if row["verification"] == "broken-evidence":
            conflicts.append({"assertion_id": row["assertion_id"], "status": "broken-evidence"})
        applicability = json.loads(row["applicability_json"])
        if row["predicate"] in {"title", "status", "scope", "binding"}:
            key = (row["subject"], row["predicate"], canonical(applicability))
            groups.setdefault(key, []).append(row)
        if (
            row["predicate"] == "version-of"
            and row["subject"].startswith("decision:")
            and not applicability.get("historical")
        ):
            decisions.setdefault(row["object"], []).append(row)
    for (subject, predicate, _), claims in groups.items():
        if len({r["value_json"] for r in claims}) > 1:
            conflicts.append(
                {
                    "subject": subject,
                    "predicate": predicate,
                    "status": "incompatible-sourced-values",
                    "assertion_ids": sorted(r["assertion_id"] for r in claims),
                }
            )
    for subject, claims in decisions.items():
        if len({r["subject"] for r in claims}) > 1:
            conflicts.append(
                {
                    "subject": subject,
                    "status": "conflicting-current-decision-versions",
                    "assertion_ids": sorted(r["assertion_id"] for r in claims),
                }
            )
    return conflicts


def _bundle_size(payload):
    while True:
        size = len(canonical({"bundle_hash": "0" * 64, "receipt_id": "0" * 32, **payload}).encode())
        if "estimated_tokens" in payload["budget"]:
            payload["budget"]["estimated_tokens"] = (3 * size + 7) // 8
        if payload["budget"]["serialized_bytes"] == size:
            return size
        payload["budget"]["serialized_bytes"] = size


def _fit(payload, limit, exclusions, units=None, refresh=None):
    while True:
        if "semantic_selection" in payload:
            present = {a["assertion_id"] for a in payload["assertions"]}
            payload["semantic_selection"] = {
                aid: info for aid, info in payload["semantic_selection"].items() if aid in present
            }
        if refresh is not None:
            refresh()
        payload["exclusions"] = dict(sorted(exclusions.items()))
        payload["truncation"] = bool(exclusions)
        size = _bundle_size(payload)
        if size <= limit:
            return
        # Preserve each integrity kind/count before evicting otherwise-fitting evidence.
        collapsed = False
        for field in ("coverage", "staleness", "conflicts", "ambiguities"):
            if field in {"ambiguities", "conflicts"} and "request" in payload.get("context", {}):
                continue
            observations = payload[field]
            if not observations or all(item.get("summarized") for item in observations):
                continue
            counts = Counter()
            for item in observations:
                if item.get("summarized"):
                    counts.update(item["counts"])
                else:
                    counts[item.get("status", "observation")] += 1
            summary = [{"status": "integrity-summary", "summarized": True, "counts": dict(counts)}]
            next_exclusions = exclusions.copy()
            next_exclusions["metadata-detail-budget"] += 1
            candidate = dict(
                payload,
                **{field: summary},
                budget=dict(payload["budget"]),
                exclusions=dict(sorted(next_exclusions.items())),
                truncation=True,
            )
            if _bundle_size(candidate) >= size:
                continue
            payload[field] = summary
            exclusions["metadata-detail-budget"] += 1
            collapsed = True
            break
        if collapsed:
            continue
        retrieval = payload.get("retrieval", {})
        if "model" in retrieval:
            retrieval.pop("model")
            exclusions["metadata-detail-budget"] += 1
            continue
        if payload["assertions"]:
            removed = {payload["assertions"][-1]["assertion_id"]}
            if units:
                removed = units.pop()
            payload["assertions"] = [
                a for a in payload["assertions"] if a["assertion_id"] not in removed
            ]
            payload["citations"] = [
                c for c in payload["citations"] if c["assertion_id"] not in removed
            ]
            payload["paths"] = [
                p for p in payload["paths"] if not removed.intersection(p["assertion_ids"])
            ]
            exclusions["byte-budget"] += len(removed)
            continue
        raise ValueError("request metadata exceeds bundle budget")


def query(
    conn, scope, request: ContextRequest = _DEFAULT_CONTEXT_REQUEST, *, include_summaries=True
) -> ContextBundle:
    started, reads = (
        monotonic(),
        {"count": 0, "bytes": 0, "max_count": 40, "max_bytes": MAX_REFRESH_BYTES // 2},
    )
    request_preferences = preferences(request)
    if not isinstance(request.retrieval_mode, str) or request.retrieval_mode not in {
        "auto",
        "lexical",
        "semantic",
        "graph",
        "hybrid",
    }:
        raise ValueError("unsupported knowledge retrieval mode")
    project = validate_scope(conn, scope)
    if scope.snapshot_id and request.as_of_snapshot not in {None, scope.snapshot_id}:
        raise PermissionError("review snapshot is pinned")
    snapshot = scope.snapshot_id or request.as_of_snapshot or project["active_snapshot_id"]
    binding_enabled = task_aware(request)
    bounded_snapshot = binding_enabled and scope.permitted_source_versions is None
    snap = conn.execute(
        "SELECT * FROM knowledge_snapshots WHERE snapshot_id=? AND project_id=?"
        + (" AND length(CAST(observation_json AS BLOB))<=?" if bounded_snapshot else ""),
        (snapshot, scope.project_id, (MAX_SOURCE_BYTES - 1024) // 6)
        if bounded_snapshot
        else (snapshot, scope.project_id),
    ).fetchone()
    if not snap:
        raise ValueError("no authorized knowledge snapshot; refresh first")
    _partition(conn, scope, snapshot)
    binding = (
        derive_binding(conn, scope, snapshot, reads, snapshot_observation=snap["observation_json"])
        if binding_enabled
        else None
    )
    if binding_enabled:
        reads.update(
            max_count=36 + reads["count"],
            max_bytes=MAX_REFRESH_BYTES // 2 - 4 * 1024 * 1024 + reads["bytes"],
        )
    exclusions = Counter()
    from harness.knowledge.semantic_retrieval import candidates as semantic_candidates

    semantic, retrieval = semantic_candidates(conn, scope, request, snapshot, reads)
    rows, ordered, ambiguities, references = _candidates(
        conn, scope, request, exclusions, semantic, retrieval["effective_mode"]
    )
    seeds = ordered[: request.limits.assertions]
    if len(ordered) > len(seeds):
        exclusions["assertion-budget"] += len(ordered) - len(seeds)
    examined, parent_lists, closures = 0, {}, {}

    def discover_parents(aid, trail=frozenset()):
        nonlocal examined
        if aid in closures:
            return closures[aid]
        if aid in trail:
            return False
        parents = tuple(
            r[0]
            for r in conn.execute(
                "SELECT d.parent_assertion_id FROM knowledge_derivations d "
                "JOIN temp.k_eligible k ON k.assertion_id=d.parent_assertion_id "
                "WHERE d.assertion_id=? ORDER BY 1 LIMIT ?",
                (aid, min(request.limits.assertions + 1, request.limits.examined_edges - examined)),
            )
        )
        examined += len(parents)
        parent_lists[aid] = parents
        complete = (
            len(parents)
            == conn.execute(
                "SELECT count(*) FROM knowledge_derivations WHERE assertion_id=?", (aid,)
            ).fetchone()[0]
        )
        for parent in parents:
            if parent not in rows:
                rows[parent] = dict(
                    conn.execute(_ROW + "WHERE a.assertion_id=?", (parent,)).fetchone()
                )
            if not discover_parents(parent, trail | {aid}):
                complete = False
        closures[aid] = complete
        return complete

    # Required provenance gets the shared work allowance before optional traversal.
    for aid in seeds:
        discover_parents(aid)
    if retrieval["effective_mode"] in {"lexical", "semantic"}:
        selected, paths = list(seeds), {}
    else:
        selected, paths, examined = _expand(
            conn,
            rows,
            seeds,
            references,
            request.limits,
            exclusions,
            examined=examined,
            per_hub=16 if task_aware(request) else None,
        )
    immutable = json.loads(snap["observation_json"]).get("mode") == "commit"
    historical = immutable or (
        scope.snapshot_id is None
        and request.as_of_snapshot is not None
        and snapshot != project["active_snapshot_id"]
    )
    payload = {
        "schema_version": 2,
        "retrieval": retrieval,
        "semantic_selection": {},
        "snapshot_id": snapshot,
        "policy_digest": policy_digest(scope),
        "purpose": scope.purpose,
        "query": request.query,
        "entity_refs": list(request.entity_refs),
        "as_of_snapshot": request.as_of_snapshot,
        "evidence_mode": "commit" if immutable else "working-tree",
        "commit": json.loads(snap["observation_json"]).get("head") if immutable else None,
        "assertions": [],
        "citations": [],
        "paths": [],
        "ambiguities": ambiguities,
        "conflicts": _integrity(rows),
        "staleness": [],
        "coverage": visible_coverage(conn, scope, json.loads(snap["coverage_json"]), snapshot),
        "exclusions": {},
        "truncation": False,
        "budget": {
            "max_bytes": request.limits.bytes,
            "max_assertions": request.limits.assertions,
            "max_hops": request.limits.hops,
            "max_examined_edges": request.limits.examined_edges,
            "max_source_reads": 80,
            "max_source_bytes": MAX_REFRESH_BYTES,
            "examined_edges": examined,
            "serialized_bytes": 0,
        },
        "notice": "Context grants no execution or approval authority; "
        "no result proves no dependency.",
    }
    if (
        request.retrieval_mode == "auto"
        and retrieval["effective_mode"] == "graph"
        and retrieval["availability"] == "not-requested"
    ):
        payload.pop("retrieval")
        payload.pop("semantic_selection")
    if task_aware(request):
        payload["context"] = {
            "request_identity": digest(canonical(request_preferences).encode()),
            "binding_identity": binding.identity,
            "ranking_version": RANKING_VERSION,
            "request": request_preferences,
            "binding": binding.to_dict(),
        }
        payload["budget"].update(
            estimated_tokens=0,
            max_estimated_tokens=request.estimated_tokens,
            token_estimator="serialized-utf8-bytes-div4-plus50pct-margin-not-tokenizer-exact",
            token_estimator_limits=(
                "50% safety margin, not an upper bound; IDs, language and tokenizer can exceed it."
            ),
        )

    def fit(units=None):
        if "retrieval" in payload:
            payload["semantic_selection"] = {
                a["assertion_id"]: {"reason": "semantic-association"}
                for a in payload["assertions"]
                if a["assertion_id"] in semantic
            }
        fit_context(payload, request, _fit, request.limits.bytes, exclusions, units)

    if scope.permitted_source_versions is not None:
        payload["coverage"] = [
            {"status": "packet-local", "whole_repository_coverage": "not-assessed"}
        ]
    else:
        if not historical or immutable:
            payload["staleness"].extend(_head_observation(conn, scope, snapshot))
        state_coverage = [
            {
                "status": "source-removed" if row[0] == "deleted" else "source-unknown",
                "locator": row[1],
                "reason": row[2],
            }
            for row in conn.execute(
                "SELECT m.membership_state,s.locator,t.reason FROM knowledge_snapshot_sources m "
                "JOIN knowledge_sources s USING(source_id) LEFT JOIN "
                "knowledge_snapshot_source_state t "
                "ON t.snapshot_id=m.snapshot_id AND t.source_id=m.source_id WHERE m.snapshot_id=? "
                "AND m.membership_state!='present' ORDER BY s.locator",
                (snapshot,),
            )
        ]
        payload["coverage"].extend(visible_coverage(conn, scope, state_coverage, snapshot)[:200])
        attempt = conn.execute(
            "SELECT status,coverage_json,created_at FROM knowledge_refresh_attempts "
            "WHERE project_id=? ORDER BY rowid DESC LIMIT 1",
            (scope.project_id,),
        ).fetchone()
        if (
            attempt
            and attempt["status"] == "incomplete"
            and (attempt["created_at"] >= snap["created_at"])
        ):
            payload["coverage"].extend(
                dict(c, since_snapshot=True)
                for c in visible_coverage(
                    conn, scope, json.loads(attempt["coverage_json"]), snapshot
                )
            )
    cache, emitted, visiting = reads.pop("semantic_cache", {}), set(), set()

    def include(aid):
        nonlocal examined
        if aid in emitted or aid in visiting:
            return
        if len(payload["assertions"]) >= request.limits.assertions:
            exclusions["assertion-budget"] += 1
            return
        if len(visiting) >= request.limits.assertions:
            exclusions["parent-budget"] += 1
            return
        visiting.add(aid)
        if not discover_parents(aid):
            visiting.remove(aid)
            exclusions["parent-budget"] += 1
            return
        parents = parent_lists[aid]
        for parent in parents:
            include(parent)
        visiting.remove(aid)
        if not set(parents) <= emitted:
            exclusions["parent-budget"] += 1
            return
        if len(payload["assertions"]) >= request.limits.assertions:
            exclusions["assertion-budget"] += 1
            return
        refs = _evidence(conn, aid)
        if not all(
            (historical and not immutable and ref["kind"] != "lesson")
            or _citation_current(scope, ref, conn=conn, cache=cache, reads=reads)
            for ref in refs
        ):
            status = (
                "withheld-source-read-budget"
                if any(ref["version_id"] in reads.get("limited_versions", ()) for ref in refs)
                else "withheld-stale-evidence"
            )
            payload["staleness"].append({"assertion_id": aid, "status": status})
            return
        row = rows[aid]
        applicability = json.loads(row["applicability_json"])
        assertion = {
            key: row[key]
            for key in (
                "assertion_id",
                "subject",
                "predicate",
                "object",
                "text",
                "origin",
                "verification",
                "confidence",
            )
        }
        assertion.update(
            value=json.loads(row["value_json"]),
            applicability=applicability,
            historical=historical or bool(applicability.get("historical")),
            derivation_parents=list(parents),
        )
        payload["assertions"].append(assertion)
        payload["citations"].extend(
            {
                key: ref[key]
                for key in (
                    "assertion_id",
                    "version_id",
                    "locator",
                    "content_sha256",
                    "start_byte",
                    "end_byte",
                    "span_sha256",
                    "observation_json",
                )
            }
            for ref in refs
        )
        if aid in paths:
            payload["paths"].append(paths[aid])
        emitted.add(aid)

    # Interleave direct relevance with reverse impact, keeping whole evidence units.
    relationship_order = sorted(
        paths,
        key=lambda aid: (
            -int(any(e["direction"] == "reverse" for e in paths[aid]["edges"])),
            len(paths[aid]["edges"]),
            aid,
        ),
    )
    reverse = [
        aid
        for aid in relationship_order
        if aid not in seeds and any(e["direction"] == "reverse" for e in paths[aid]["edges"])
    ]
    units = []

    def pack(aid):
        required = paths[aid]["assertion_ids"] if aid in paths else [aid]
        before = set(emitted)
        for member in required:
            include(member)
        added = emitted - before
        if not set(required) <= emitted:
            exclusions["evidence-unit-budget"] += 1
            payload["assertions"] = [
                a for a in payload["assertions"] if a["assertion_id"] not in added
            ]
            payload["citations"] = [
                c for c in payload["citations"] if c["assertion_id"] not in added
            ]
            payload["paths"] = [
                p for p in payload["paths"] if not added.intersection(p["assertion_ids"])
            ]
            emitted.difference_update(added)
            return False
        if added:
            units.append(added)
        fit(units)
        emitted.intersection_update(a["assertion_id"] for a in payload["assertions"])
        return bool(added & emitted)

    direct, impact = deque(seeds), deque(reverse)
    attempted = set()
    if semantic and binding_enabled:
        located = candidate_context(conn, {aid: rows[aid] for aid in seeds}, CANDIDATE_CAP)
        named_end = 0
        for index, aid in enumerate(seeds):
            why = reasons(rows[aid], request, located.get(aid, ()))
            if name_relevance(rows[aid], request) and (
                "test-focused-objective" in why or "exact-affected-source" in why
            ):
                named_end = index + 1
        # Keep the ranked prefix through relevant named checks/definitions ahead
        # of optional semantic reverse paths, preserving earlier grounded priorities.
        for _ in range(named_end):
            aid = direct.popleft()
            attempted.add(aid)
            pack(aid)
    while direct or impact:
        for stream in (direct, impact):
            while stream:
                aid = stream.popleft()
                if aid in attempted:
                    continue
                attempted.add(aid)
                if pack(aid):
                    break
    for aid in dict.fromkeys([*relationship_order, *selected]):
        if aid not in attempted:
            pack(aid)
    if reads.get("limited"):
        exclusions["source-read-budget"] += 1
    reads.update(
        max_count=76 if binding_enabled else 80,
        max_bytes=MAX_REFRESH_BYTES - 4 * 1024 * 1024 if binding_enabled else MAX_REFRESH_BYTES,
    )
    packed = {a["assertion_id"] for a in payload["assertions"]}
    payload["paths"] = [p for p in payload["paths"] if set(p["assertion_ids"]) <= packed]
    payload["budget"]["examined_edges"] = examined
    fit(units)
    # A new read pass closes source edits during candidate selection and packing.
    final_cache = {}
    if (
        not historical
        or immutable
        or any(a["applicability"].get("imported") for a in payload["assertions"])
    ):
        for aid in {c["assertion_id"] for c in payload["citations"]}:
            if not all(
                (historical and not immutable and ref["kind"] != "lesson")
                or _citation_current(scope, ref, conn=conn, cache=final_cache, reads=reads)
                for ref in _evidence(conn, aid)
            ):
                raise ValueError("selected source changed before bundle publication")
    if include_summaries:
        from harness.knowledge.summary_store import attach

        attach(conn, scope, payload, reads, max_bytes=request.limits.bytes)
    encoded = canonical(payload)
    bundle_hash = digest(encoded.encode())
    expired = conn.execute(
        "SELECT invalidated_at FROM knowledge_bundles WHERE bundle_hash=?", (bundle_hash,)
    ).fetchone()
    if expired and expired[0]:
        # A new retrieval may issue new immutable bytes, never restore an expired row.
        payload["new_issuance"] = digest((bundle_hash + utcnow()).encode())
        fit(units)
        encoded = canonical(payload)
        bundle_hash = digest(encoded.encode())
    with transaction(conn):
        from harness.knowledge.store import ensure_project

        ensure_project(conn, scope)
        current = validate_scope(conn, scope)
        if binding_enabled:
            reads.update(max_count=80, max_bytes=MAX_REFRESH_BYTES)
            if derive_binding(conn, scope, snapshot, reads) != binding:
                raise PermissionError("knowledge context binding changed before publication")
        if (
            not scope.snapshot_id
            and not request.as_of_snapshot
            and current["active_snapshot_id"] != snapshot
        ):
            raise ValueError("knowledge snapshot changed before bundle publication")
        # Rebuild the partition to close revocation/purge races, including historical reads.
        _partition(conn, scope, snapshot)
        if any(
            not conn.execute(
                "SELECT 1 FROM temp.k_eligible WHERE assertion_id=?", (a["assertion_id"],)
            ).fetchone()
            for a in payload["assertions"]
        ):
            raise PermissionError("selected knowledge no longer permitted")
        for summary in payload.get("summaries", []):
            from harness.knowledge.summary_store import presentation, read

            if presentation(read(conn, scope, summary["summary_id"], reads=reads)) != summary:
                raise ValueError("summary changed before bundle publication")
        existing = conn.execute(
            "SELECT invalidated_at FROM knowledge_bundles WHERE bundle_hash=?", (bundle_hash,)
        ).fetchone()
        if existing and existing[0]:
            raise PermissionError("bundle-invalidated during publication; query again")
        conn.execute(
            "INSERT OR IGNORE INTO knowledge_bundles VALUES (?,?,?,?,?,?,?,NULL)",
            (
                bundle_hash,
                scope.project_id,
                snapshot,
                payload["policy_digest"],
                scope.purpose,
                encoded,
                utcnow(),
            ),
        )
        conn.executemany(
            "INSERT OR IGNORE INTO knowledge_bundle_sources VALUES (?,?)",
            [(bundle_hash, v) for v in sorted({c["version_id"] for c in payload["citations"]})],
        )
        conn.execute(
            "INSERT OR IGNORE INTO knowledge_bundle_scope VALUES (?,?,?,?,?,?)",
            (
                bundle_hash,
                scope.principal_id,
                scope.purpose,
                scope.packet_hash,
                scope.policy_generation,
                scope.execution_id,
            ),
        )
        if scope.execution_id:
            conn.execute(
                "INSERT OR IGNORE INTO knowledge_bundle_pins VALUES (?,?)",
                (bundle_hash, f"execution:{scope.execution_id}"),
            )
        receipt_id = record_receipt(conn, scope, payload, bundle_hash, reads, started)
    return ContextBundle(bundle_hash, payload, receipt_id)


def _derivation(conn, payload, assertion_id):
    allowed = {item["assertion_id"]: item for item in payload["assertions"]}
    remaining = min(200, payload.get("budget", {}).get("max_examined_edges", 200))
    pending, visited, edges, complete = deque([assertion_id]), set(), [], True
    direct = []
    while pending:
        child = pending.popleft()
        if child in visited:
            continue
        visited.add(child)
        parents = [
            r[0]
            for r in conn.execute(
                "SELECT parent_assertion_id FROM knowledge_derivations WHERE assertion_id=? "
                "ORDER BY parent_assertion_id LIMIT ?",
                (child, remaining),
            )
        ]
        remaining -= len(parents)
        count = conn.execute(
            "SELECT count(*) FROM knowledge_derivations WHERE assertion_id=?", (child,)
        ).fetchone()[0]
        if count != len(parents):
            complete = False
        recorded = allowed[child].get("derivation_parents")
        if recorded is not None and recorded != parents:
            complete = False
        for parent in parents:
            if parent not in allowed:
                complete = False
                continue
            if child == assertion_id:
                direct.append(parent)
            edges.append({"child_assertion_id": child, "parent_assertion_id": parent})
            pending.append(parent)
    parent_ids = {edge["parent_assertion_id"] for edge in edges} - {assertion_id}
    return {
        "status": "complete" if complete else "incomplete",
        "direct_parent_ids": direct,
        "edges": edges,
        "assertions": [
            item for item in payload["assertions"] if item["assertion_id"] in parent_ids
        ],
        "citations": [ref for ref in payload["citations"] if ref["assertion_id"] in parent_ids],
    }


def _fit_explanation(result, limit):
    if len(canonical(result).encode()) > limit:
        result["derivation"] = {
            "status": "unavailable-budget",
            "direct_parent_ids": [],
            "edges": [],
            "assertions": [],
            "citations": [],
        }
    if len(canonical(result).encode()) > limit:
        for citation in result["citations"]:
            if "text" in citation:
                citation.update(text="", truncated=True)
    if len(canonical(result).encode()) > limit:
        raise ValueError("knowledge explanation exceeds response budget")


def _explanation_binding(conn, scope, payload, reads):
    """Revalidate mutable task context without substituting an immutable bundle."""
    context = payload["context"]
    try:
        stored = context["binding"]
        identity = context["binding_identity"]
        if not isinstance(stored, dict) or digest(canonical(stored).encode()) != identity:
            raise ValueError("invalid binding identity")
        current = derive_binding(conn, scope, payload["snapshot_id"], reads)
        if current.identity != identity:
            raise ValueError("binding changed")
    except (KeyError, TypeError, ValueError, PermissionError):
        raise PermissionError("stale knowledge context; issue a fresh query") from None


def explain(conn, scope, bundle_hash: str, assertion_id: str, *, include_evidence=False) -> dict:
    started, reads = monotonic(), {"count": 0, "bytes": 0}
    validate_scope(conn, scope)
    row = conn.execute(
        "SELECT * FROM knowledge_bundles WHERE bundle_hash=? AND project_id=?",
        (bundle_hash, scope.project_id),
    ).fetchone()
    state = conn.execute(
        "SELECT reason FROM knowledge_bundle_state WHERE bundle_hash=?", (bundle_hash,)
    ).fetchone()
    if state:
        code = {"purged": "bundle-purged", "expired": "bundle-expired"}.get(
            state[0], "bundle-invalidated"
        )
        raise PermissionError(code + ": bundle unavailable to current scope")
    if (
        not row
        or row["invalidated_at"]
        or row["policy_digest"] != policy_digest(scope)
        or not row["payload"]
    ):
        raise PermissionError("bundle unavailable to current scope")
    payload = json.loads(row["payload"])
    binding_enabled = "context" in payload
    if binding_enabled:
        reads.update(max_count=4, max_bytes=4 * 1024 * 1024)
        _explanation_binding(conn, scope, payload, reads)
        reads.update(
            max_count=reads["count"] + 72,
            max_bytes=reads["bytes"] + MAX_REFRESH_BYTES - 8 * 1024 * 1024,
        )
    _partition(conn, scope, payload["snapshot_id"])
    if any(
        not conn.execute(
            "SELECT 1 FROM temp.k_eligible WHERE assertion_id=?", (a["assertion_id"],)
        ).fetchone()
        for a in payload["assertions"]
    ):
        raise PermissionError("bundle contains revoked or purged evidence")
    assertion = next((a for a in payload["assertions"] if a["assertion_id"] == assertion_id), None)
    if assertion is None:
        raise ValueError("assertion absent from bundle")
    snapshot = conn.execute(
        "SELECT active_snapshot_id FROM knowledge_projects WHERE project_id=?", (scope.project_id,)
    ).fetchone()[0]
    historical = (
        payload.get("as_of_snapshot") is not None
        and payload["snapshot_id"] != snapshot
        and scope.snapshot_id is None
    )
    cache = {}
    if (
        not historical
        or payload.get("evidence_mode") == "commit"
        or any(a["applicability"].get("imported") for a in payload["assertions"])
    ):
        for item in payload["assertions"]:
            if not all(
                (
                    historical
                    and payload.get("evidence_mode") != "commit"
                    and ref["kind"] != "lesson"
                )
                or _citation_current(scope, ref, conn=conn, cache=cache, reads=reads)
                for ref in _evidence(conn, item["assertion_id"])
            ):
                raise ValueError("bundle evidence is stale")
    current_refs = {ref["version_id"]: ref for ref in _evidence(conn, assertion_id)}
    citations = [
        dict(c, observation_json=current_refs[c["version_id"]]["observation_json"])
        for c in payload["citations"]
        if c["assertion_id"] == assertion_id
    ]
    if include_evidence:
        for ref in _evidence(conn, assertion_id):
            if not _citation_current(scope, ref, conn=conn, cache=cache, reads=reads):
                raise ValueError("selected evidence bytes are unavailable or stale")
        for citation in citations:
            raw = cache[citation["version_id"]][0]
            excerpt = raw[citation["start_byte"] : citation["end_byte"]]
            citation.update(
                text=excerpt[:4096].decode("utf-8", errors="ignore"), truncated=len(excerpt) > 4096
            )
    result = {
        "bundle_hash": bundle_hash,
        "receipt_id": "0" * 32,
        "assertion": assertion,
        "citations": citations,
        "paths": [
            p
            for p in payload["paths"]
            if assertion_id in (p.get("assertion_ids", []) if isinstance(p, dict) else p)
        ],
        "derivation": _derivation(conn, payload, assertion_id),
        "authority": "derived context only",
    }
    _fit_explanation(result, min(32768, payload.get("budget", {}).get("max_bytes", 32768)))
    with transaction(conn):
        validate_scope(conn, scope)
        current_bundle = conn.execute(
            "SELECT invalidated_at,payload FROM knowledge_bundles WHERE bundle_hash=?",
            (bundle_hash,),
        ).fetchone()
        if not current_bundle or current_bundle[0] or not current_bundle[1]:
            raise PermissionError("bundle-invalidated during explanation")
        _partition(conn, scope, payload["snapshot_id"])
        if any(
            not conn.execute(
                "SELECT 1 FROM temp.k_eligible WHERE assertion_id=?", (item["assertion_id"],)
            ).fetchone()
            for item in payload["assertions"]
        ):
            raise PermissionError("bundle contains revoked or purged evidence")
        if binding_enabled:
            reads.update(max_count=80, max_bytes=MAX_REFRESH_BYTES)
            _explanation_binding(conn, scope, payload, reads)
        receipt_id = record_receipt(conn, scope, payload, bundle_hash, reads, started)
    result["receipt_id"] = receipt_id
    return result
