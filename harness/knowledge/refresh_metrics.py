"""Refresh diagnostics measure work, never grant reuse or source authority."""

from pathlib import Path
from time import perf_counter


def sqlite_space(conn):
    page_size = conn.execute("PRAGMA page_size").fetchone()[0]
    pages = conn.execute("PRAGMA page_count").fetchone()[0]
    free = conn.execute("PRAGMA freelist_count").fetchone()[0]
    database = conn.execute("PRAGMA database_list").fetchone()[2]

    def size(name):
        try:
            return Path(name).stat().st_size if database else 0
        except FileNotFoundError:
            return 0

    return {
        "logical_bytes": pages * page_size,
        "reusable_bytes": free * page_size,
        "main_file_bytes": size(database),
        "wal_file_bytes": size(database + "-wal"),
        "space_scope": "whole SQLite database; WAL may duplicate main pages",
    }


def history_counts(conn, project):
    counts = {}
    for key, table in (("snapshots", "knowledge_snapshots"), ("versions", "knowledge_sources")):
        if key == "versions":
            sql = (
                "SELECT count(*) FROM knowledge_source_versions v "
                "JOIN knowledge_sources s USING(source_id) WHERE s.project_id=?"
            )
        else:
            sql = f"SELECT count(*) FROM {table} WHERE project_id=?"
        counts[key] = conn.execute(sql, (project,)).fetchone()[0]
    counts["pinned_bundles"] = conn.execute(
        "SELECT count(*) FROM knowledge_bundles b WHERE b.project_id=? "
        "AND EXISTS (SELECT 1 FROM knowledge_bundle_pins p WHERE p.bundle_hash=b.bundle_hash)",
        (project,),
    ).fetchone()[0]
    counts["bundle_payload_bytes"] = conn.execute(
        "SELECT coalesce(sum(length(CAST(payload AS BLOB))),0) FROM knowledge_bundles "
        "WHERE project_id=?",
        (project,),
    ).fetchone()[0]
    return counts


def finish(conn, project, result, metrics, started, before):
    after = sqlite_space(conn)
    metrics.update(
        storage_before=before,
        storage_after=after,
        logical_growth_bytes=after["logical_bytes"] - before["logical_bytes"],
        history=history_counts(conn, project),
        rounds=1,
        pending_sources=sum(
            g.get("reason") in {"publish-batch-deferred", "refresh-bytes-capped"}
            for g in result.coverage
        ),
        coverage_gaps=len(result.coverage),
        estimated_remaining_seconds=None,
        estimate_basis="unknown: pending source sizes and extraction costs vary",
        reconciliation="full inventory and source hashing each round; no watcher cursor consumed",
        read_accounting="successful returned source bytes; failed reads are unmeasured",
    )
    metrics["elapsed_seconds"] = perf_counter() - started
    return metrics


def aggregate(results):
    metrics = dict(results[-1].diagnostics)
    for key in (
        "elapsed_seconds",
        "scan_seconds",
        "read_hash_seconds",
        "hash_seconds",
        "facts_seconds",
        "extraction_seconds",
        "revalidation_seconds",
        "prepare_seconds",
        "publication_seconds",
        "cache_seconds",
        "read_attempts",
        "files_read",
        "bytes_read",
        "read_failures",
        "revalidation_files_read",
        "revalidation_bytes_read",
        "revalidation_read_attempts",
        "extracted_sources",
        "extraction_attempts",
        "extraction_failures",
        "reused_sources",
        "rounds",
    ):
        metrics[key] = sum(r.diagnostics.get(key, 0) for r in results)
    metrics["storage_before"] = results[0].diagnostics.get("storage_before", {})
    metrics["logical_growth_bytes"] = sum(
        r.diagnostics.get("logical_growth_bytes", 0) for r in results
    )
    metrics["round_statuses"] = [r.status for r in results]
    return metrics
