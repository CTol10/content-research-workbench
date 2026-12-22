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
