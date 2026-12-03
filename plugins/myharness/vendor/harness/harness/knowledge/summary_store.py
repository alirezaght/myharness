"""Persist and reauthorize derived explanations with their entire bounded evidence subgraph."""

import json

from harness.db import utcnow
from harness.knowledge.models import MAX_REFRESH_BYTES, canonical, digest
from harness.knowledge.policy import validate_scope

MAX_RETAINED = 100


def binding(scope):
    return {
        "project_id": scope.project_id,
        "task_id": scope.task_id,
        "policy_generation": scope.policy_generation,
        "packet_hash": scope.packet_hash,
        "permitted_digest": scope.permitted_digest
        or (
            digest(canonical(sorted(scope.permitted_source_versions)).encode())
            if scope.permitted_source_versions is not None
            else None
        ),
        "review_id": scope.review_id,
    }


def compatible(stored, scope, kind):
    current = binding(scope)
    if stored == current:
        return True
    # Only an unbound project overview can cross task boundaries. Its entire subgraph
    # is still reauthorized against the recipient's partition before exposing any text.
    return (
        kind in {"component", "project"}
        and stored["task_id"] is None
        and all(
            stored[k] is None and current[k] is None
            for k in ("packet_hash", "permitted_digest", "review_id")
        )
        and stored["project_id"] == current["project_id"]
        and stored["policy_generation"] == current["policy_generation"]
    )


def validate_evidence(conn, scope, evidence, *, reads=None, require_active=False):
    from harness.knowledge.query import _ROW, _citation_current, _evidence, _partition

    project = validate_scope(conn, scope)
    if require_active and project["active_snapshot_id"] != evidence["snapshot_id"]:
        raise ValueError("summary snapshot changed")
    if scope.snapshot_id and scope.snapshot_id != evidence["snapshot_id"]:
        raise PermissionError("summary outside pinned snapshot")
    _partition(conn, scope, evidence["snapshot_id"])
    reads = (
        reads
        if reads is not None
        else {"count": 0, "bytes": 0, "max_count": 40, "max_bytes": MAX_REFRESH_BYTES // 2}
    )
    cache = {}
    for assertion in evidence["assertions"]:
        aid = assertion["assertion_id"]
        if not conn.execute(
            "SELECT 1 FROM temp.k_eligible WHERE assertion_id=?", (aid,)
        ).fetchone():
            raise PermissionError("summary evidence no longer permitted")
        current = dict(conn.execute(_ROW + "WHERE a.assertion_id=?", (aid,)).fetchone())
        if (
            any(
                current[k] != assertion[k]
                for k in (
                    "subject",
                    "predicate",
                    "object",
                    "text",
                    "origin",
                    "verification",
                    "confidence",
                )
            )
            or json.loads(current["value_json"]) != assertion["value"]
            or (json.loads(current["applicability_json"]) != assertion["applicability"])
        ):
            raise ValueError("summary supporting assertion changed")
        refs = _evidence(conn, aid)
        keys = (
            "assertion_id",
            "version_id",
            "locator",
            "content_sha256",
            "start_byte",
            "end_byte",
            "span_sha256",
            "observation_json",
        )
        expected = [c for c in evidence["citations"] if c["assertion_id"] == aid]
        if [{k: ref[k] for k in keys} for ref in refs] != expected:
            raise ValueError("summary dependencies changed")
        parents = sorted(
            r[0]
            for r in conn.execute(
                "SELECT parent_assertion_id FROM knowledge_derivations WHERE assertion_id=?", (aid,)
            )
        )
        if parents != sorted(assertion["derivation_parents"]):
            raise ValueError("summary graph dependencies changed")
        if not refs or not all(
            _citation_current(scope, ref, conn=conn, cache=cache, reads=reads) for ref in refs
        ):
            raise ValueError("summary source stale or unavailable")


def capture_excerpts(conn, scope, evidence):
    """Resolve cited bytes through the same kind-aware resolver as explanations."""
    from harness.knowledge.query import _citation_current, _evidence

    cache, excerpts, total, omitted = {}, {}, 0, 0
    reads = {"count": 0, "bytes": 0, "max_count": 40, "max_bytes": MAX_REFRESH_BYTES // 2}
    for assertion in evidence["assertions"]:
        for ref in _evidence(conn, assertion["assertion_id"]):
            if not _citation_current(scope, ref, conn=conn, cache=cache, reads=reads):
                raise ValueError("summary excerpt source unavailable")
            key = (ref["version_id"], ref["start_byte"], ref["end_byte"])
            if key in excerpts:
                excerpts[key]["assertion_ids"].append(assertion["assertion_id"])
                continue
            raw = cache[ref["version_id"]][0]
            span = raw[ref["start_byte"] : ref["end_byte"]]
            limit = min(2048, 16384 - total)
            if not limit:
                omitted += 1
                continue
            text = span[:limit].decode("utf-8", errors="replace")
            total += len(text.encode())
            excerpts[key] = {
                "assertion_ids": [assertion["assertion_id"]],
                "version_id": ref["version_id"],
                "locator": ref["locator"],
                "start_byte": ref["start_byte"],
                "end_byte": ref["end_byte"],
                "text": text,
                "truncated": len(span) > limit,
            }
    evidence["excerpts"] = list(excerpts.values())
    evidence["excerpt_coverage"] = {
        "omitted_spans": omitted,
        "complete": not omitted and not any(e["truncated"] for e in excerpts.values()),
    }


def read(conn, scope, summary_id, *, reads=None):
    validate_scope(conn, scope)
    row = conn.execute(
        "SELECT * FROM knowledge_summaries WHERE summary_id=? AND project_id=?",
        (summary_id, scope.project_id),
    ).fetchone()
    if not row or not row["payload"] or row["invalidated_at"]:
        raise LookupError("summary unavailable")
    if not compatible(json.loads(row["scope_json"]), scope, row["kind"]):
        raise PermissionError("summary outside authorized scope")
    evidence = json.loads(row["evidence_json"])
    validate_evidence(conn, scope, evidence, reads=reads)
    active = validate_scope(conn, scope)["active_snapshot_id"]
    return {
        "summary_id": row["summary_id"],
        "kind": row["kind"],
        "subject": row["subject"],
        "snapshot_id": row["snapshot_id"],
        "scope": json.loads(row["scope_json"]),
        "freshness": "current" if active == row["snapshot_id"] else "historical",
        "generation": json.loads(row["generation_json"]),
        "evidence_identity": digest(canonical(evidence).encode()),
        "subgraph": evidence,
        **json.loads(row["payload"]),
    }


def persist(conn, scope, request, evidence, generation, value, cache_key):
    summary_id = cache_key
    conn.execute(
        "INSERT OR IGNORE INTO knowledge_summaries VALUES (?,?,?,?,?,?,?,?,?,?,?,?,NULL)",
        (
            summary_id,
            scope.project_id,
            scope.task_id,
            request.kind,
            request.subject,
            evidence["snapshot_id"],
            cache_key,
            canonical(binding(scope)),
            canonical(evidence),
            canonical(generation),
            canonical(value),
            utcnow(),
        ),
    )
    conn.executemany(
        "INSERT OR IGNORE INTO knowledge_summary_dependencies VALUES (?,?,?)",
        [(summary_id, c["assertion_id"], c["version_id"]) for c in evidence["citations"]],
    )
    return summary_id


def presentation(item):
    """Keep expandable provenance in context without duplicating all raw excerpts."""
    result = {k: v for k, v in item.items() if k != "subgraph"}
    evidence = item["subgraph"]
    request = json.loads(canonical(evidence["request"]))
    request["context"].pop("estimated_tokens", None)
    generation = json.loads(canonical(item["generation"]))
    usage = generation.get("metrics", {}).get("usage")
    if isinstance(usage, dict):
        generation["metrics"]["usage"] = {
            "unit": "tokens",
            "input": usage.get("input_tokens"),
            "cached_input": usage.get("cached_input_tokens"),
            "output": usage.get("output_tokens"),
        }
    result["generation"] = generation
    result["derivation"] = {
        "snapshot_id": evidence["snapshot_id"],
        "bundle_hash": evidence["bundle_hash"],
        "assertion_ids": [a["assertion_id"] for a in evidence["assertions"]],
        "source_versions": sorted({c["version_id"] for c in evidence["citations"]}),
        "request": request,
    }
    return result


def inspect_summaries(conn, scope):
    validate_scope(conn, scope)
    results = []
    for row in conn.execute(
        "SELECT summary_id,scope_json,kind FROM knowledge_summaries WHERE project_id=? "
        "AND (task_id IS ? OR (task_id IS NULL AND kind IN ('component','project'))) "
        "ORDER BY created_at DESC,summary_id LIMIT 8",
        (scope.project_id, scope.task_id),
    ).fetchall():
        if not compatible(json.loads(row["scope_json"]), scope, row["kind"]):
            continue
        try:
            item = presentation(read(conn, scope, row["summary_id"]))
        except (ValueError, PermissionError, LookupError):
            item = {
                "summary_id": row["summary_id"],
                "freshness": "unavailable",
                "reason": "supporting-evidence-stale-or-unavailable",
            }
        results.append(item)
    return results


def attach(conn, scope, payload, reads, *, max_bytes):
    """Use only already-packed evidence: summaries spend the same context/read budget."""
    from harness.knowledge.query import _bundle_size

    allowed = {a["assertion_id"] for a in payload["assertions"]}
    rows = conn.execute(
        "SELECT summary_id FROM knowledge_summaries WHERE project_id=? "
        "AND (task_id IS ? OR (task_id IS NULL AND kind IN ('component','project'))) "
        "AND snapshot_id=? AND payload IS NOT NULL AND invalidated_at IS NULL "
        "ORDER BY created_at DESC,summary_id LIMIT 8",
        (scope.project_id, scope.task_id, payload["snapshot_id"]),
    ).fetchall()
    for row in rows:
        dependencies = {
            r[0]
            for r in conn.execute(
                "SELECT assertion_id FROM knowledge_summary_dependencies WHERE summary_id=?",
                (row[0],),
            )
        }
        if not dependencies or not dependencies <= allowed:
            continue
        try:
            item = presentation(read(conn, scope, row[0], reads=reads))
        except (ValueError, PermissionError, LookupError):
            continue
        from harness.execution_logs import redact_value

        if redact_value(item) != item:
            continue
        payload["summaries"] = [item]
        size = _bundle_size(payload)
        if size > max_bytes or (
            "max_estimated_tokens" in payload["budget"]
            and payload["budget"]["estimated_tokens"] > payload["budget"]["max_estimated_tokens"]
        ):
            del payload["summaries"]
            _bundle_size(payload)
            continue
        return
