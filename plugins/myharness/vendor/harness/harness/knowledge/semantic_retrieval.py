"""Partition-first lazy semantic candidates; model failure preserves graph retrieval."""

import os
import struct
from dataclasses import asdict
from time import monotonic

from harness.db import transaction
from harness.knowledge import semantic, semantic_chunks, semantic_store
from harness.knowledge.models import digest
from harness.knowledge.policy import validate_scope
from harness.knowledge.sources import _SECRET

SOURCE_CAP = 6
CHUNK_CAP = 96


def candidates(conn, scope, request, snapshot, reads):
    from harness.knowledge.query import _citation_current, _evidence, _partition

    started = monotonic()
    requested = request.retrieval_mode
    effective = (
        "hybrid" if requested == "auto" and os.environ.get("HARNESS_KNOWLEDGE_MODEL") else requested
    )
    if effective == "auto":
        effective = "graph"
    info = {
        "requested_mode": requested,
        "effective_mode": effective,
        "availability": "not-requested",
        "cache_hits": 0,
        "inferred_chunks": 0,
        "model_calls": 0,
        "inferred_bytes": 0,
        "indexed_vector_bytes": 0,
        "partial": False,
        "remote_cost_usd": 0,
        "local_compute_cost_usd": None,
    }
    if effective not in {"hybrid", "semantic"}:
        return {}, info
    selections, pending, valid, cache = {}, [], [], {}
    original_count, original_bytes = reads["max_count"], reads["max_bytes"]
    reads["max_count"] = min(original_count, reads["count"] + 24)
    reads["max_bytes"] = max(reads["bytes"], original_bytes - 4 * 1024 * 1024)
    try:
        embedder = semantic.resolve_embedder()
        if embedder is None:
            raise semantic.SemanticUnavailable("model-not-configured")
        model = asdict(embedder.identity)
        model["vocabulary_sha256"] = model.pop("tokenizer_sha256")
        model["vocabulary_runtime"] = model.pop("tokenizer_runtime")
        info["model"] = model
        info["model_identity"] = embedder.identity.key
        text = (request.query + "\n" + request.objective).encode()[:8192].decode(errors="ignore")
        if _SECRET.search(text):
            raise semantic.SemanticUnavailable("query-sensitive")
        info["model_calls"] += 1
        query_vector = semantic.validate_vectors(
            embedder.embed((text,)), 1, embedder.identity.dimension
        )[0]
        validate_scope(conn, scope)
        _partition(conn, scope, snapshot)
        # All planning statistics and cache scores are confined to this authorized partition.
        missing = [
            row[0]
            for row in conn.execute(
                "SELECT DISTINCT e.version_id FROM knowledge_evidence e "
                "JOIN temp.k_eligible k USING(assertion_id) "
                "JOIN temp.k_versions v USING(version_id) "
                "LEFT JOIN knowledge_semantic_progress p ON p.project_id=? "
                "AND p.version_id=e.version_id AND p.model_id=? AND p.chunker=? "
                "WHERE coalesce(p.complete,0)=0 "
                "ORDER BY p.version_id IS NOT NULL,e.version_id LIMIT ?",
                (
                    scope.project_id,
                    embedder.identity.key,
                    semantic_chunks.CHUNKER_VERSION,
                    SOURCE_CAP + 1,
                ),
            )
        ]
        proposed = {}
        for row in conn.execute(
            "SELECT c.version_id,c.vector,c.dimension FROM knowledge_semantic_vectors c "
            "JOIN temp.k_versions v USING(version_id) WHERE c.project_id=? AND c.model_id=? "
            "AND c.chunker=? AND EXISTS (SELECT 1 FROM knowledge_evidence e "
            "JOIN temp.k_eligible k USING(assertion_id) WHERE e.version_id=c.version_id) "
            "ORDER BY c.chunk_id LIMIT ?",
            (
                scope.project_id,
                embedder.identity.key,
                semantic_chunks.CHUNKER_VERSION,
                semantic_store.MAX_PROJECT_ROWS,
            ),
        ):
            if (
                row["dimension"] != embedder.identity.dimension
                or len(row["vector"]) != row["dimension"] * 4
            ):
                continue
            try:
                vector = semantic.validate_vectors(
                    (struct.unpack(f"<{row['dimension']}f", row["vector"]),), 1, row["dimension"]
                )[0]
            except semantic.SemanticUnavailable:
                continue
            # Provisional cache association schedules rereads only. It never enters fusion.
            score = sum(a * b for a, b in zip(vector, query_vector, strict=True))
            proposed[row["version_id"]] = max(score, proposed.get(row["version_id"], -1))
        warm = sorted(proposed, key=lambda version: (-proposed[version], version))
        new_slots = SOURCE_CAP // 2 if warm else SOURCE_CAP
        versions = list(dict.fromkeys(missing[:new_slots] + warm + missing[new_slots:]))
        info["partial"] = len(versions) > SOURCE_CAP
        info["coverage_basis"] = "authorized-cache-proposals-then-byte-validated-seeds"
        examined_sources, completed, attempted = 0, [], []
        for attempt, version in enumerate(versions):
            if examined_sources >= SOURCE_CAP or attempt >= SOURCE_CAP * 3 or reads.get("limited"):
                info["partial"] = True
                break
            attempted.append(version)
            # Invalid/deleted proposals are discarded and the next peer backfills the slot.
            refs = []
            for row in conn.execute(
                "SELECT DISTINCT a.assertion_id,a.predicate,v.extractor_id,v.extractor_version "
                "FROM knowledge_evidence e JOIN temp.k_eligible k USING(assertion_id) "
                "JOIN knowledge_assertions a USING(assertion_id) "
                "JOIN knowledge_source_versions v USING(version_id) WHERE e.version_id=? "
                "ORDER BY a.assertion_id LIMIT 256",
                (version,),
            ):
                for ref in _evidence(conn, row["assertion_id"]):
                    if ref["version_id"] == version and _citation_current(
                        scope, ref, conn=conn, cache=cache, reads=reads
                    ):
                        refs.append(
                            dict(
                                ref,
                                predicate=row["predicate"],
                                extractor=row["extractor_id"] + ":" + row["extractor_version"],
                            )
                        )
            if not refs:
                info["partial"] = True
                continue
            raw = cache[version][0]
            if _SECRET.search(raw.decode("utf-8", errors="replace")):
                continue
            examined_sources += 1
            source_complete = True
            source_chunks = semantic_chunks.chunks(raw, refs[0]["kind"], refs)
            for chunk in source_chunks:
                if len(valid) >= CHUNK_CAP:
                    info["partial"] = True
                    source_complete = False
                    break
                ref = refs[0]
                key = semantic_store.chunk_key(
                    scope, version, ref, chunk, semantic_chunks.CHUNKER_VERSION
                )
                vector = semantic_store.lookup(conn, scope, key, embedder.identity)
                item = [ref, chunk, key, vector]
                valid.append(item)
                if vector is None:
                    pending.append(item)
                else:
                    info["cache_hits"] += 1
            if source_complete:
                completed.append(version)
            if len(source_chunks) == semantic_chunks.MAX_CHUNKS:
                info["partial"] = True
        info["eligible_chunks_examined"] = len(valid)

        def revalidate(*, source_bytes=False, items=None):
            current = validate_scope(conn, scope)
            if (
                not scope.snapshot_id
                and not request.as_of_snapshot
                and current["active_snapshot_id"] != snapshot
            ):
                raise ValueError("knowledge snapshot changed during semantic retrieval")
            _partition(conn, scope, snapshot)
            fresh = {}
            for ref, chunk, _, _ in valid if items is None else items:
                if not conn.execute(
                    "SELECT 1 FROM temp.k_versions WHERE version_id=?", (ref["version_id"],)
                ).fetchone():
                    raise PermissionError("semantic source no longer permitted")
                if not source_bytes:
                    continue
                if not _citation_current(scope, ref, conn=conn, cache=fresh, reads=reads):
                    raise semantic.SemanticUnavailable("semantic-source-stale")
                raw = fresh[ref["version_id"]][0]
                if digest(raw[chunk.start : chunk.end]) != chunk.sha256:
                    raise semantic.SemanticUnavailable("semantic-source-stale")
            if source_bytes:
                return fresh
            return {}

        for offset in range(0, len(pending), 16):
            batch = pending[offset : offset + 16]
            revalidate(source_bytes=True, items=batch)
            info["model_calls"] += 1
            vectors = semantic.validate_vectors(
                embedder.embed(tuple(item[1].text for item in batch)),
                len(batch),
                embedder.identity.dimension,
            )
            for item, vector in zip(batch, vectors, strict=True):
                item[3] = vector
                info["inferred_chunks"] += 1
                info["inferred_bytes"] += len(item[1].text.encode())
        # Recheck source bytes and scope after inference, including on warm-cache queries.
        with transaction(conn):
            verified_cache = revalidate(source_bytes=True)
            published_all = True
            for ref, chunk, key, vector in pending:
                if not semantic_store.publish(
                    conn,
                    scope,
                    ref,
                    chunk,
                    key,
                    embedder.identity,
                    vector,
                    semantic_chunks.CHUNKER_VERSION,
                ):
                    info["partial"] = True
                    published_all = False
            for version in attempted:
                if (
                    conn.execute(
                        "SELECT count(*) FROM knowledge_semantic_progress WHERE project_id=?",
                        (scope.project_id,),
                    ).fetchone()[0]
                    >= semantic_store.MAX_PROJECT_ROWS
                ):
                    info["partial"] = True
                    break
                if conn.execute(
                    "SELECT 1 FROM temp.k_versions WHERE version_id=?", (version,)
                ).fetchone():
                    conn.execute(
                        "INSERT OR IGNORE INTO knowledge_semantic_progress VALUES (?,?,?,?,0)",
                        (
                            scope.project_id,
                            version,
                            embedder.identity.key,
                            semantic_chunks.CHUNKER_VERSION,
                        ),
                    )
            if published_all:
                for version in completed:
                    if (
                        conn.execute(
                            "SELECT count(*) FROM knowledge_semantic_progress WHERE project_id=?",
                            (scope.project_id,),
                        ).fetchone()[0]
                        >= semantic_store.MAX_PROJECT_ROWS
                    ):
                        info["partial"] = True
                        break
                    conn.execute(
                        "INSERT OR REPLACE INTO knowledge_semantic_progress VALUES (?,?,?,?,1)",
                        (
                            scope.project_id,
                            version,
                            embedder.identity.key,
                            semantic_chunks.CHUNKER_VERSION,
                        ),
                    )
        for _, chunk, _, vector in valid:
            score = sum(a * b for a, b in zip(vector, query_vector, strict=True))
            if score <= 0:
                continue
            for aid in chunk.assertions:
                selections[aid] = max(score, selections.get(aid, -1))
        selections = dict(sorted(selections.items(), key=lambda item: (-item[1], item[0]))[:200])
        reads["semantic_cache"] = verified_cache
        info["availability"] = "available"
        info["validated_vector_bytes"] = len(valid) * embedder.identity.dimension * 4
        info["eligible_source_versions"] = conn.execute(
            "SELECT count(*) FROM temp.k_versions v WHERE EXISTS "
            "(SELECT 1 FROM knowledge_evidence e JOIN temp.k_eligible k USING(assertion_id) "
            "WHERE e.version_id=v.version_id)"
        ).fetchone()[0]
        info["indexed_source_versions"] = conn.execute(
            "SELECT count(*) FROM knowledge_semantic_progress p JOIN temp.k_versions v "
            "USING(version_id) WHERE p.project_id=? AND p.model_id=? AND p.chunker=? "
            "AND p.complete=1 AND EXISTS (SELECT 1 FROM knowledge_evidence e "
            "JOIN temp.k_eligible k USING(assertion_id) WHERE e.version_id=p.version_id)",
            (scope.project_id, embedder.identity.key, semantic_chunks.CHUNKER_VERSION),
        ).fetchone()[0]
        info["indexed_vector_bytes"] = conn.execute(
            "SELECT coalesce(sum(length(c.vector)),0) FROM knowledge_semantic_vectors c "
            "JOIN temp.k_versions v USING(version_id) WHERE c.project_id=? AND c.model_id=? "
            "AND c.chunker=? AND EXISTS (SELECT 1 FROM knowledge_evidence e "
            "JOIN temp.k_eligible k USING(assertion_id) WHERE e.version_id=c.version_id)",
            (scope.project_id, embedder.identity.key, semantic_chunks.CHUNKER_VERSION),
        ).fetchone()[0]
    except semantic.SemanticUnavailable as error:
        selections = {}
        info.update(availability=str(error), effective_mode="graph")
    reads.update(max_count=original_count, max_bytes=original_bytes)
    info["latency_ms"] = round((monotonic() - started) * 1000, 3)
    return selections, info
