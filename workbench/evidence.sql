CREATE TABLE IF NOT EXISTS research_corpora (
    scope text NOT NULL,
    embedding_version text NOT NULL,
    revision text NOT NULL,
    chunk_count integer NOT NULL CHECK (chunk_count >= 0),
    PRIMARY KEY (scope, embedding_version)
);

CREATE TABLE IF NOT EXISTS research_evidence (
    scope text NOT NULL,
    embedding_version text NOT NULL,
    revision text NOT NULL,
    id text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('body', 'narration', 'comment')),
    title text NOT NULL,
    url text NOT NULL,
    text text NOT NULL,
    embedding vector NOT NULL,
    dimensions integer GENERATED ALWAYS AS (vector_dims(embedding)) STORED,
    PRIMARY KEY (scope, embedding_version, id),
    FOREIGN KEY (scope, embedding_version) REFERENCES research_corpora (scope, embedding_version) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS research_evidence_search_scope
    ON research_evidence (scope, embedding_version, revision, dimensions, kind);
CREATE TABLE IF NOT EXISTS research_schema_migrations (
    version text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
);
INSERT INTO research_schema_migrations (version) VALUES ('0001_evidence_schema')
    ON CONFLICT (version) DO NOTHING;
INSERT INTO research_schema_migrations (version) VALUES ('0002_dimension_hnsw_indexes')
    ON CONFLICT (version) DO NOTHING;

-- `embedding` is an untyped `vector` column because embedding models can differ
-- in dimension, and pgvector requires a fixed dimension for HNSW/IVFFlat.
-- PgVectorIndex creates one partial expression HNSW index per observed
-- dimension (`research_evidence_hnsw_<dim>` on `(embedding::vector(dim))`)
-- when a corpus is indexed. The B-tree above still narrows scope filters.
