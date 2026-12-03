"""Bounded derived vector persistence. Authorization belongs to the current partition."""

import struct
from dataclasses import asdict

from harness.knowledge.models import canonical, identity
from harness.knowledge.semantic import SemanticUnavailable, validate_vectors

MAX_PROJECT_ROWS = 8192
MAX_PROJECT_BYTES = 16 * 1024 * 1024


def chunk_key(scope, version, ref, chunk, chunker):
    return identity(
        scope.project_id,
        version,
        ref["content_sha256"],
        str(chunk.start),
        str(chunk.end),
        chunk.sha256,
        ref["extractor"],
        chunker,
    )


def lookup(conn, scope, key, model):
    row = conn.execute(
        "SELECT v.vector,v.dimension FROM knowledge_semantic_vectors v "
        "JOIN temp.k_versions k USING(version_id) WHERE v.project_id=? "
        "AND v.chunk_id=? AND v.model_id=?",
        (scope.project_id, key, model.key),
    ).fetchone()
    if row is None:
        return None
    if row["dimension"] != model.dimension or len(row["vector"]) != model.dimension * 4:
        return None
    try:
        return validate_vectors(
            (struct.unpack(f"<{model.dimension}f", row["vector"]),), 1, model.dimension
        )[0]
    except SemanticUnavailable:
        return None


def publish(conn, scope, ref, chunk, key, model, vector, chunker):
    # Caller holds publication transaction and has rebuilt the authorized partition.
    if not conn.execute(
        "SELECT 1 FROM temp.k_versions WHERE version_id=?", (ref["version_id"],)
    ).fetchone():
        raise PermissionError("semantic source no longer permitted")
    if any(
        not conn.execute("SELECT 1 FROM temp.k_eligible WHERE assertion_id=?", (aid,)).fetchone()
        for aid in chunk.assertions
    ):
        raise PermissionError("semantic assertion no longer permitted")
    for table in ("knowledge_semantic_vectors", "knowledge_semantic_progress"):
        conn.execute(
            f"DELETE FROM {table} WHERE project_id=? AND "
            "(model_id!=? OR chunker!=? OR (version_id NOT IN "
            "(SELECT m.version_id FROM knowledge_snapshot_sources m JOIN knowledge_projects p "
            "ON m.snapshot_id=p.active_snapshot_id WHERE p.project_id=?) "
            "AND version_id NOT IN (SELECT version_id FROM temp.k_versions)))",
            (scope.project_id, model.key, chunker, scope.project_id),
        )
    count, size = conn.execute(
        "SELECT count(*),coalesce(sum(length(vector)),0) FROM knowledge_semantic_vectors "
        "WHERE project_id=?",
        (scope.project_id,),
    ).fetchone()
    if count >= MAX_PROJECT_ROWS or size + model.dimension * 4 > MAX_PROJECT_BYTES:
        return False
    conn.execute(
        "INSERT OR REPLACE INTO knowledge_semantic_vectors VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            key,
            scope.project_id,
            ref["version_id"],
            ref["content_sha256"],
            chunk.start,
            chunk.end,
            chunk.sha256,
            ref["extractor"],
            chunker,
            model.key,
            canonical(asdict(model)),
            model.dimension,
            struct.pack(f"<{model.dimension}f", *vector),
            ref["observation_json"],
        ),
    )
    return True
