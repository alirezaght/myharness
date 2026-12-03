"""Explicit bounded generation. Refresh and retrieval never invoke a provider."""

import subprocess
from time import monotonic

from harness.db import transaction
from harness.knowledge.models import canonical, digest
from harness.knowledge.retention import require_operator
from harness.knowledge.summary_contract import (
    MAX_EVIDENCE_BYTES,
    NOTICE,
    PROMPT_VERSION,
    SCHEMA_VERSION,
    SummaryRequest,
    validate_output,
)
from harness.knowledge.summary_store import (
    MAX_RETAINED,
    binding,
    capture_excerpts,
    persist,
    read,
    validate_evidence,
)


def generate(conn, scope, request: SummaryRequest, *, provider=None, cancelled=lambda: False):
    from harness.knowledge.query import query
    from harness.knowledge.summary_native import NativeSummaryProvider

    require_operator(conn, scope)
    context = request.validate(scope)
    if conn.in_transaction:
        raise ValueError("summary generation requires no open transaction")
    bundle = query(conn, scope, context, include_summaries=False)
    raw = bundle.payload
    evidence = {
        k: raw[k]
        for k in (
            "snapshot_id",
            "evidence_mode",
            "commit",
            "assertions",
            "citations",
            "paths",
            "conflicts",
            "ambiguities",
            "coverage",
            "truncation",
        )
    }
    from harness.knowledge.context_request import preferences

    evidence["bundle_hash"] = bundle.bundle_hash
    evidence["request"] = {
        "kind": request.kind,
        "subject": request.subject,
        "scope": binding(scope),
        "context": preferences(context),
    }
    fallback = {"status": "unavailable", "raw_bundle": bundle.to_dict(), "notice": NOTICE}
    if not evidence["assertions"] or len(canonical(evidence).encode()) > MAX_EVIDENCE_BYTES:
        return {**fallback, "reason": "evidence-budget-or-empty"}
    try:
        capture_excerpts(conn, scope, evidence)
    except (ValueError, PermissionError):
        return {
            **fallback,
            "raw_bundle": query(conn, scope, context, include_summaries=False).to_dict(),
            "reason": "evidence-unavailable",
        }
    if len(canonical(evidence).encode()) > MAX_EVIDENCE_BYTES:
        return {**fallback, "reason": "evidence-budget-or-empty"}
    provider = provider or NativeSummaryProvider()
    started = monotonic()
    try:
        generation = {
            "provider": provider.identity,
            "prompt_version": PROMPT_VERSION,
            "schema_version": SCHEMA_VERSION,
        }
        key = digest(
            canonical(
                {
                    "evidence": evidence,
                    "scope": binding(scope),
                    "kind": request.kind,
                    "subject": request.subject,
                    "generation": generation,
                }
            ).encode()
        )
        retired = conn.execute(
            "SELECT invalidated_at FROM knowledge_summaries WHERE cache_key=?", (key,)
        ).fetchone()
        if retired and retired[0]:
            return {**fallback, "reason": "generation-retired"}
        if conn.execute(
            "SELECT 1 FROM knowledge_summaries WHERE cache_key=? AND payload IS NOT NULL "
            "AND invalidated_at IS NULL",
            (key,),
        ).fetchone():
            return {
                "status": "reused",
                "summary": read(conn, scope, key),
                "raw_bundle": bundle.to_dict(),
            }
        if (
            conn.execute(
                "SELECT count(*) FROM knowledge_summaries WHERE project_id=? ", (scope.project_id,)
            ).fetchone()[0]
            >= MAX_RETAINED
        ):
            return {**fallback, "reason": "retention-budget"}
        value, metrics = provider.generate(evidence, cancelled=cancelled)
        value = validate_output(value, evidence)
        if provider.identity != generation["provider"]:
            raise ValueError("summary provider identity changed")
        generation.update(metrics=metrics, latency_ms=(monotonic() - started) * 1000)
        value = {
            **value,
            "notice": NOTICE,
            "source_review": "unreviewed",
            "coverage_complete": False,
        }
        # Provider never holds a writer lock. Revalidate every dependency after the call.
        with transaction(conn):
            require_operator(conn, scope)
            validate_evidence(conn, scope, evidence, require_active=context.as_of_snapshot is None)
            if cancelled():
                raise ValueError("summary cancelled")
            count = conn.execute(
                "SELECT count(*) FROM knowledge_summaries WHERE project_id=? ", (scope.project_id,)
            ).fetchone()[0]
            if count >= MAX_RETAINED:
                raise ValueError("summary retention budget")
            summary_id = persist(conn, scope, request, evidence, generation, value, key)
        return {
            "status": "generated",
            "summary": read(conn, scope, summary_id),
            "raw_bundle": bundle.to_dict(),
        }
    except (
        ValueError,
        OSError,
        LookupError,
        PermissionError,
        TypeError,
        RecursionError,
        subprocess.SubprocessError,
    ):
        # Diagnostics are fixed, never provider/source text. Raw retrieval rechecks its own scope.
        return {
            **fallback,
            "raw_bundle": query(conn, scope, context, include_summaries=False).to_dict(),
            "reason": "provider-or-evidence-unavailable",
        }
