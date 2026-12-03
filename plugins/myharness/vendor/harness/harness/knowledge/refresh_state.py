"""Bounded refresh reads; publication still rechecks authority under its write lock."""

BATCH_SIZE = 400


def cached_versions(conn, project, extractors):
    extractors = tuple(extractors)
    if not extractors:
        return frozenset()
    marks = ",".join("?" for _ in extractors)
    rows = conn.execute(
        "SELECT c.version_id FROM knowledge_extraction_cache c "
        "JOIN knowledge_source_versions v USING(version_id) "
        "JOIN knowledge_sources s USING(source_id) "
        f"WHERE s.project_id=? AND c.extractor_version IN ({marks})",
        (project, *extractors),
    )
    versions = set()
    while batch := rows.fetchmany(BATCH_SIZE):
        versions.update(r[0] for r in batch)
    return frozenset(versions)


def chunks(versions):
    versions = list(dict.fromkeys(versions))
    for start in range(0, len(versions), BATCH_SIZE):
        yield versions[start : start + BATCH_SIZE]


def extraction_coverage(conn, project, versions):
    found = {}
    for batch in chunks(versions):
        marks = ",".join("?" for _ in batch)
        found.update(
            ((r[0], r[1]), r[2])
            for r in conn.execute(
                "SELECT c.version_id,c.extractor_version,c.coverage_json "
                "FROM knowledge_extraction_cache c "
                "JOIN knowledge_source_versions v USING(version_id) "
                "JOIN knowledge_sources s USING(source_id) "
                f"WHERE s.project_id=? AND c.version_id IN ({marks})",
                (project, *batch),
            )
        )
    return found


def purged_versions(conn, versions):
    found = set()
    for batch in chunks(versions):
        marks = ",".join("?" for _ in batch)
        found.update(
            r[0]
            for r in conn.execute(
                "SELECT target_sha256 FROM knowledge_purges "
                f"WHERE target_kind='source-version' AND target_sha256 IN ({marks}) "
                "UNION SELECT e.version_id FROM knowledge_evidence e "
                "JOIN knowledge_assertion_state a USING(assertion_id) "
                f"WHERE e.version_id IN ({marks})",
                (*batch, *batch),
            )
        )
    return found
