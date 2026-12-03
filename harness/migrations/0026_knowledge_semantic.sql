-- Derived, disposable vectors only. No inference or corpus backfill in a migration.
CREATE TABLE knowledge_semantic_vectors (
    chunk_id TEXT NOT NULL,
    project_id TEXT NOT NULL,
    version_id TEXT NOT NULL REFERENCES knowledge_source_versions(version_id),
    content_sha256 TEXT NOT NULL,
    start_byte INTEGER NOT NULL,
    end_byte INTEGER NOT NULL,
    span_sha256 TEXT NOT NULL,
    extractor TEXT NOT NULL,
    chunker TEXT NOT NULL,
    model_id TEXT NOT NULL,
    model_json TEXT NOT NULL,
    dimension INTEGER NOT NULL,
    vector BLOB NOT NULL,
    observation_json TEXT NOT NULL,
    PRIMARY KEY (chunk_id, model_id)
);
CREATE INDEX knowledge_semantic_project ON knowledge_semantic_vectors(project_id,version_id);
CREATE TABLE knowledge_semantic_progress (
    project_id TEXT NOT NULL,
    version_id TEXT NOT NULL REFERENCES knowledge_source_versions(version_id),
    model_id TEXT NOT NULL,
    chunker TEXT NOT NULL,
    complete INTEGER NOT NULL CHECK (complete IN (0,1)),
    PRIMARY KEY (project_id,version_id,model_id,chunker)
);
