"""Inspect exact recorded assignment returns under today's viewer eligibility."""

import json
import re

from harness.db import transaction
from harness.execution_logs import redact_value
from harness.knowledge.models import MAX_REFRESH_BYTES, canonical, digest
from harness.knowledge.policy import validate_scope
from harness.knowledge.query import _citation_current, _evidence, _partition

_REFERENCE = re.compile(r"await_assignment-return-prepared:sha256:([a-f0-9]{64}):bytes:(\d+)")


def _content(payload, receipt, reference):
    match = _REFERENCE.fullmatch(reference or "")
    if not match:
        raise ValueError("exact prepared-return presentation was not recorded")
    expected_hash, size = match[1], int(match[2])
    base = redact_value(
        {"bundle_hash": receipt["bundle_hash"], **payload, "receipt_id": receipt["receipt_id"]}
    )
    # These are the only dispatch telemetry variants. Only the exact recorded hash wins;
    # unknown historical transformations stay unavailable rather than approximated.
    variants = [base]
    for coordinated in (True, False):
        variants.append(
            {
                **base,
                "source_coverage": {
                    "immutable_snapshot_validated": None,
                    "mutable_source_not_checked": not coordinated,
                    "coordinated_source_consumption": coordinated,
                    "legacy_uncoordinated": not coordinated,
                },
            }
        )
    for candidate in variants:
        raw = canonical(candidate).encode()
        if len(raw) == size and digest(raw) == expected_hash:
            return candidate, expected_hash, size
    raise ValueError("exact recorded presentation is unavailable")


def context_view(conn, scope, *, receipt_id=None, snapshot_id=None):
    project = conn.execute(
        "SELECT * FROM knowledge_projects WHERE project_id=?", (scope.project_id,)
    ).fetchone()
    empty = {
        "status": "unavailable",
        "deliveries": [],
        "context": None,
        "reason": "No recorded assignment return for this task. Obtain an authorized assignment.",
        "authority": "context only; model use unobserved",
    }
    if not project:
        return empty
    project = validate_scope(conn, scope)
    if (
        snapshot_id
        and not conn.execute(
            "SELECT 1 FROM knowledge_snapshots WHERE snapshot_id=? AND project_id=?",
            (snapshot_id, scope.project_id),
        ).fetchone()
    ):
        raise PermissionError("snapshot unavailable to current project")
    links = conn.execute(
        "SELECT l.* FROM reliability_timeline_links l JOIN executions e ON e.id=l.execution_id "
        "JOIN knowledge_receipts r ON r.receipt_id=l.receipt_id AND r.bundle_hash=l.bundle_hash "
        "WHERE e.task_id=? AND r.project_id=? AND l.event_kind='retrieval.bundle' "
        "AND l.reference_id LIKE 'await_assignment-return-prepared:%' "
        "ORDER BY l.created_at DESC,l.rowid DESC LIMIT 100",
        (scope.task_id, scope.project_id),
    ).fetchall()
    if receipt_id and not any(link["receipt_id"] == receipt_id for link in links):
        raise PermissionError("receipt unavailable to selected task")
    empty["deliveries"] = [
        {k: link[k] for k in ("receipt_id", "snapshot_id", "execution_id", "created_at")}
        for link in links
    ]
    empty["delivery_limit"] = 100
    selected = next(
        (link for link in links if receipt_id is None or link["receipt_id"] == receipt_id), None
    )
    if selected is None:
        return empty
    receipt = conn.execute(
        "SELECT r.*,b.payload,b.invalidated_at,k.policy_generation FROM knowledge_receipts r "
        "JOIN knowledge_bundles b USING(bundle_hash) "
        "JOIN knowledge_bundle_scope k USING(bundle_hash) "
        "WHERE r.receipt_id=? AND b.project_id=? AND b.snapshot_id=r.snapshot_id "
        "AND b.policy_digest=r.policy_digest AND k.execution_id=? AND k.principal_id=?",
        (
            selected["receipt_id"],
            scope.project_id,
            selected["execution_id"],
            selected["principal_id"],
        ),
    ).fetchone()
    if (
        not receipt
        or receipt["invalidated_at"]
        or not receipt["payload"]
        or receipt["policy_generation"] != project["policy_generation"]
        or conn.execute(
            "SELECT 1 FROM knowledge_bundle_state WHERE bundle_hash=?", (selected["bundle_hash"],)
        ).fetchone()
    ):
        return {
            **empty,
            "reason": "Recorded bundle expired, revoked or invalidated. Obtain a fresh assignment.",
        }
    historical = receipt["snapshot_id"] != project["active_snapshot_id"]
    if historical and snapshot_id != receipt["snapshot_id"]:
        return {**empty, "reason": "Recorded return is historical. Select its snapshot explicitly."}
    if snapshot_id and snapshot_id != receipt["snapshot_id"]:
        return {**empty, "reason": "Recorded return belongs to a different snapshot."}
    payload = json.loads(receipt["payload"])
    if digest(receipt["payload"].encode()) != receipt["bundle_hash"]:
        raise ValueError("recorded bundle integrity mismatch")
    _partition(conn, scope, receipt["snapshot_id"])
    reads = {"count": 0, "bytes": 0, "max_count": 80, "max_bytes": MAX_REFRESH_BYTES}
    cache = {}
    for assertion in payload["assertions"]:
        aid = assertion["assertion_id"]
        if not conn.execute(
            "SELECT 1 FROM temp.k_eligible WHERE assertion_id=?", (aid,)
        ).fetchone():
            return {**empty, "reason": "Recorded evidence is no longer eligible for this viewer."}
        # Match query history semantics: retained repository bytes may be historical,
        # while imported lessons must still pass their live resolver and grant checks.
        if not all(
            (historical and payload.get("evidence_mode") != "commit" and ref["kind"] != "lesson")
            or _citation_current(scope, ref, conn=conn, cache=cache, reads=reads)
            for ref in _evidence(conn, aid)
        ):
            return {
                **empty,
                "reason": (
                    "Recorded evidence is stale or unavailable. "
                    "Refresh and obtain a fresh assignment."
                ),
            }
    content, sha, size = _content(payload, receipt, selected["reference_id"])
    with transaction(conn):
        current = validate_scope(conn, scope)
        if not snapshot_id and current["active_snapshot_id"] != receipt["snapshot_id"]:
            return {
                **empty,
                "reason": "Snapshot changed. Select the historical snapshot explicitly.",
            }
        _partition(conn, scope, receipt["snapshot_id"])
        if any(
            not conn.execute(
                "SELECT 1 FROM temp.k_eligible WHERE assertion_id=?", (a["assertion_id"],)
            ).fetchone()
            for a in payload["assertions"]
        ):
            return {**empty, "reason": "Recorded evidence is no longer eligible for this viewer."}
        if conn.execute(
            "SELECT 1 FROM knowledge_bundle_state WHERE bundle_hash=?", (receipt["bundle_hash"],)
        ).fetchone():
            return {**empty, "reason": "Recorded bundle is no longer available."}
    role = conn.execute(
        "SELECT role FROM reliability_observations WHERE execution_id=? AND principal_id=? "
        "AND started_at<=? ORDER BY started_at DESC LIMIT 1",
        (selected["execution_id"], selected["principal_id"], selected["created_at"]),
    ).fetchone()
    return {
        **empty,
        "status": "available",
        "reason": None,
        "deliveries": [
            {k: link[k] for k in ("receipt_id", "snapshot_id", "execution_id", "created_at")}
            for link in links
        ],
        "receipt_id": receipt["receipt_id"],
        "bundle_hash": receipt["bundle_hash"],
        "snapshot_id": receipt["snapshot_id"],
        "historical": historical,
        "execution_id": selected["execution_id"],
        "principal_id": selected["principal_id"],
        "role": role[0] if role else "not-recorded",
        "created_at": selected["created_at"],
        "context": content,
        "selection": content.get("context", {}),
        "presentation": {
            "sha256": sha,
            "size": size,
            "encoding": "canonical-json-utf8",
            "observation": "server-return-prepared",
            "model_use": "unobserved",
        },
    }
