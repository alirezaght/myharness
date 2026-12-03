-- Derived explanations remain separate from factual assertions and approvals.
CREATE TABLE knowledge_summaries (
 summary_id TEXT PRIMARY KEY,
 project_id TEXT NOT NULL REFERENCES knowledge_projects(project_id),
 task_id TEXT,
 kind TEXT NOT NULL CHECK(kind IN ('component','project','task')),
 subject TEXT NOT NULL,
 snapshot_id TEXT NOT NULL REFERENCES knowledge_snapshots(snapshot_id),
 cache_key TEXT NOT NULL UNIQUE,
 scope_json TEXT NOT NULL,
 evidence_json TEXT NOT NULL,
 generation_json TEXT NOT NULL,
 payload TEXT,
 created_at TEXT NOT NULL,
 invalidated_at TEXT
);
CREATE INDEX knowledge_summary_scope ON knowledge_summaries(project_id,task_id,created_at);
CREATE TABLE knowledge_summary_dependencies (
 summary_id TEXT NOT NULL REFERENCES knowledge_summaries(summary_id),
 assertion_id TEXT NOT NULL REFERENCES knowledge_assertions(assertion_id),
 version_id TEXT NOT NULL REFERENCES knowledge_source_versions(version_id),
 PRIMARY KEY(summary_id,assertion_id,version_id)
);
CREATE INDEX knowledge_summary_version ON knowledge_summary_dependencies(version_id);
