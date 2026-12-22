import logging
import os
from collections.abc import Iterable
from pathlib import Path

from pgvector import Vector
from pgvector.psycopg import register_vector
from psycopg import Error as DatabaseError
from psycopg import connect
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from analysis_agent.evidence import Corpus, Evidence, EvidenceKind, validate_vector

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).with_name("migrations")
MIGRATION_LOCK_ID = 0x52455345
# Cosine distance ceiling for evidence hits; override with RESEARCH_EVIDENCE_MAX_DISTANCE.
MAX_COSINE_DISTANCE = float(os.environ.get("RESEARCH_EVIDENCE_MAX_DISTANCE", "0.92"))


def ann_index_name(dimensions: int) -> str:
    return f"research_evidence_hnsw_{int(dimensions)}"


def search_sql(dimensions: int) -> str:
    """Build the scoped evidence query targeting the dimension-specific HNSW index."""
    dimensions = int(dimensions)
    return f"""
        SELECT id, kind, title, url, text
        FROM (
            SELECT id, kind, title, url, text,
                   embedding::vector({dimensions}) <=> %(vector)s::vector({dimensions}) AS distance
            FROM research_evidence
            WHERE scope = %(scope)s
              AND embedding_version = %(version)s
              AND revision = %(revision)s
              AND dimensions = {dimensions}
              AND (%(kind)s::text IS NULL OR kind = %(kind)s)
            ORDER BY embedding::vector({dimensions}) <=> %(vector)s::vector({dimensions})
            LIMIT %(limit)s
        ) AS nearest
        WHERE distance < %(max_distance)s
        ORDER BY distance, id
    """


def apply_migrations(connection) -> list[str]:
    """Apply pending versioned migrations atomically and return newly applied versions."""
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS research_schema_migrations (
            version text PRIMARY KEY,
            applied_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    connection.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK_ID,))
    rows = connection.execute("SELECT version FROM research_schema_migrations ORDER BY version").fetchall()
    applied = {row[0] if not isinstance(row, dict) else row["version"] for row in rows}
    newly_applied = []
    for path in sorted(MIGRATIONS_DIR.glob("*.sql")):
        version = path.stem
        if version in applied:
            continue
        for statement in path.read_text(encoding="utf-8").split(";"):
            statement = statement.strip()
            if statement:
                connection.execute(statement)
        connection.execute("INSERT INTO research_schema_migrations (version) VALUES (%s)", (version,))
        newly_applied.append(version)
    return newly_applied


class PgVectorIndex:
    def __init__(self, dsn: str):
        self.dsn = dsn
        self.pool = ConnectionPool(
            dsn,
            min_size=0,
            max_size=6,
            timeout=5,
            open=False,
            configure=self._configure,
            # Avoid session-scoped prepared statements behind transaction poolers.
            kwargs={"connect_timeout": 5, "row_factory": dict_row, "prepare_threshold": None},
        )

    @staticmethod
    def _configure(connection):
        register_vector(connection)
        connection.commit()

    def open(self):
        with connect(self.dsn, connect_timeout=5) as connection:
            with connection.transaction():
                connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
                applied = apply_migrations(connection)
            if applied:
                logger.info("已应用 PostgreSQL 证据迁移: %s", ", ".join(applied))
        self.pool.open()

    def close(self):
        self.pool.close()

    def is_current(self, corpus: Corpus) -> int | None:
        with self.pool.connection() as connection:
            row = connection.execute(
                """SELECT chunk_count FROM research_corpora
                   WHERE scope = %s AND embedding_version = %s AND revision = %s""",
                (corpus.scope, corpus.embedding_version, corpus.revision),
            ).fetchone()
        return row["chunk_count"] if row else None

    def _ensure_ann_index(self, dimensions: int) -> None:
        """Create a dimension-specific HNSW expression index on first use.

        The column is untyped ``vector`` so embeddings from different models may
        have different dimensions. pgvector requires a fixed dimension for HNSW,
        hence one partial expression index per observed dimension.
        """
        if not 1 <= dimensions <= 16000:
            return
        name = ann_index_name(dimensions)
        try:
            with self.pool.connection() as connection:
                connection.execute(
                    f"CREATE INDEX IF NOT EXISTS {name} ON research_evidence "
                    f"USING hnsw ((embedding::vector({int(dimensions)})) vector_cosine_ops) "
                    f"WHERE dimensions = {int(dimensions)}"
                )
        except DatabaseError as error:
            logger.warning("创建向量 ANN 索引 %s 失败，回退为顺序扫描: %s", name, error)

    def replace(self, corpus: Corpus, entries: Iterable[tuple[Evidence, list[float]]]) -> int:
        rows = []
        dimensions: set[int] = set()
        for item, vector in entries:
            validated = validate_vector(vector)
            dimensions.add(len(validated))
            rows.append(
                (
                    corpus.scope,
                    corpus.embedding_version,
                    corpus.revision,
                    item.id,
                    item.kind,
                    item.title,
                    item.url,
                    item.text,
                    Vector(validated),
                )
            )
        with self.pool.connection() as connection, connection.cursor() as cursor:
            # Lock the corpus row first so concurrent rebuilds cannot mix snapshots.
            cursor.execute(
                """INSERT INTO research_corpora (scope, embedding_version, revision, chunk_count)
                   VALUES (%s, %s, %s, %s)
                   ON CONFLICT (scope, embedding_version) DO UPDATE
                   SET revision = excluded.revision, chunk_count = excluded.chunk_count""",
                (corpus.scope, corpus.embedding_version, corpus.revision, len(rows)),
            )
            cursor.execute(
                "DELETE FROM research_evidence WHERE scope = %s AND embedding_version = %s",
                (corpus.scope, corpus.embedding_version),
            )
            cursor.executemany(
                """INSERT INTO research_evidence
                   (scope, embedding_version, revision, id, kind, title, url, text, embedding)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                rows,
            )
        for dimension in dimensions:
            self._ensure_ann_index(dimension)
        return len(rows)

    def search(self, corpus: Corpus, vector: list[float], *, kind: EvidenceKind | None, limit: int) -> list[Evidence]:
        validated = validate_vector(vector)
        query_vector = Vector(validated)
        dimensions = len(validated)
        with self.pool.connection() as connection:
            rows = connection.execute(
                search_sql(dimensions),
                {
                    "vector": query_vector,
                    "scope": corpus.scope,
                    "version": corpus.embedding_version,
                    "revision": corpus.revision,
                    "kind": kind,
                    "limit": limit,
                    "max_distance": MAX_COSINE_DISTANCE,
                },
            ).fetchall()
        return [Evidence.model_validate(row) for row in rows]

    def read(self, corpus: Corpus, evidence_id: str) -> Evidence | None:
        with self.pool.connection() as connection:
            row = connection.execute(
                """SELECT id, kind, title, url, text FROM research_evidence
                   WHERE scope = %s AND embedding_version = %s AND revision = %s AND id = %s""",
                (corpus.scope, corpus.embedding_version, corpus.revision, evidence_id),
            ).fetchone()
        return Evidence.model_validate(row) if row else None
