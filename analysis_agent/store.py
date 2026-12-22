import json
import math
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from analysis_agent.settings import encode, post_key, post_keys, schema_version, source_aliases


def _table_columns(db, table: str) -> set[str]:
    return {column["name"] for column in db.execute(f"PRAGMA table_info({table})")}


def _add_column_if_missing(db, table: str, column: str, ddl: str) -> None:
    if column not in _table_columns(db, table):
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def _migrate_base_schema(db) -> None:
    for statement in (
        "CREATE TABLE IF NOT EXISTS posts (id TEXT PRIMARY KEY, data TEXT NOT NULL)",
        """CREATE TABLE IF NOT EXISTS reviews (
            id TEXT PRIMARY KEY, post_id TEXT NOT NULL REFERENCES posts(id),
            text TEXT NOT NULL, prediction TEXT NOT NULL, error TEXT NOT NULL,
            revision INTEGER NOT NULL DEFAULT 0, correction TEXT, diagnosis TEXT)""",
        "CREATE INDEX IF NOT EXISTS reviews_post ON reviews(post_id)",
        """CREATE TABLE IF NOT EXISTS memory (
            review_id TEXT PRIMARY KEY REFERENCES reviews(id),
            direction TEXT NOT NULL, schema_version TEXT NOT NULL,
            vector_version TEXT NOT NULL, vector TEXT NOT NULL)""",
        "CREATE INDEX IF NOT EXISTS memory_scope ON memory(direction, schema_version, vector_version)",
        """CREATE TABLE IF NOT EXISTS post_directions (
            scope TEXT PRIMARY KEY, direction TEXT NOT NULL,
            snapshot_id TEXT NOT NULL REFERENCES posts(id) ON DELETE CASCADE)""",
    ):
        db.execute(statement)


def _migrate_review_feedback_columns(db) -> None:
    _add_column_if_missing(db, "reviews", "target", "TEXT")
    _add_column_if_missing(db, "reviews", "evidence", "TEXT NOT NULL DEFAULT '{}'")
    _add_column_if_missing(db, "reviews", "direction", "TEXT")
    _add_column_if_missing(db, "reviews", "source_excerpts", "TEXT")
    _add_column_if_missing(db, "reviews", "memory_examples", "TEXT")


def _migrate_memory_enabled(db) -> None:
    _add_column_if_missing(db, "memory", "enabled", "INTEGER NOT NULL DEFAULT 1")


# Ordered, idempotent schema migrations; applied once each and recorded in schema_migrations.
SCHEMA_MIGRATIONS = (
    ("0001_base_schema", _migrate_base_schema),
    ("0002_review_feedback_columns", _migrate_review_feedback_columns),
    ("0003_memory_enabled", _migrate_memory_enabled),
)


def _pending_migrations(db) -> list[str]:
    has_table = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_migrations'").fetchone()
    if not has_table:
        return [version for version, _ in SCHEMA_MIGRATIONS]
    applied = {row[0] for row in db.execute("SELECT version FROM schema_migrations")}
    return [version for version, _ in SCHEMA_MIGRATIONS if version not in applied]


def _apply_migrations(db) -> None:
    db.execute("""
        CREATE TABLE IF NOT EXISTS schema_migrations (
            version TEXT PRIMARY KEY,
            applied_at TEXT NOT NULL DEFAULT (datetime('now'))
        )
    """)
    applied = {row["version"] for row in db.execute("SELECT version FROM schema_migrations")}
    for version, migrate in SCHEMA_MIGRATIONS:
        if version in applied:
            continue
        migrate(db)
        db.execute("INSERT INTO schema_migrations (version) VALUES (?)", (version,))


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._backup_if_upgrading()
        with self.connection() as db:
            db.execute("BEGIN IMMEDIATE")
            _apply_migrations(db)
        self._enable_wal()

    def _enable_wal(self) -> None:
        db = sqlite3.connect(self.path, timeout=15)
        try:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA synchronous=NORMAL")
        finally:
            db.close()

    def _backup_if_upgrading(self) -> Path | None:
        """Back up an existing database before applying pending migrations.

        Migrations run in one transaction, so failures roll back automatically;
        the backup additionally covers recovery from a bad but successful
        migration (restore by copying the ``.bak-<version>`` file back).
        """
        if not self.path.exists() or not self.path.stat().st_size:
            return None
        probe = sqlite3.connect(self.path)
        try:
            has_tables = probe.execute("SELECT 1 FROM sqlite_master WHERE type='table' LIMIT 1").fetchone()
            pending = _pending_migrations(probe) if has_tables else []
        finally:
            probe.close()
        if not pending:
            return None
        backup = self.path.with_name(f"{self.path.name}.bak-{pending[0]}")
        if backup.exists():
            return backup
        source = sqlite3.connect(self.path)
        destination = sqlite3.connect(backup)
        try:
            source.backup(destination)
        finally:
            destination.close()
            source.close()
        return backup

    @contextmanager
    def connection(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA busy_timeout=15000")
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db
        finally:
            db.close()

    def save_post(self, post_id, post, reviews, *, direction_override=None):
        with self.connection() as db:
            db.execute("INSERT INTO posts VALUES (?, ?)", (post_id, encode(post)))
            db.executemany(
                """
                INSERT INTO reviews (id, post_id, text, prediction, error, target, evidence, direction, source_excerpts, memory_examples)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                [
                    (
                        item["id"],
                        post_id,
                        item["text"],
                        encode(item["prediction"]),
                        item["error"],
                        item.get("target"),
                        encode(item.get("evidence", {})),
                        item.get("direction"),
                        encode(item.get("source_excerpts")),
                        encode(item.get("memory_examples")),
                    )
                    for item in reviews
                ],
            )
            if direction_override:
                scope, previous_snapshot = direction_override
                row = db.execute("SELECT snapshot_id FROM post_directions WHERE scope=?", (scope,)).fetchone()
                if (row["snapshot_id"] if row else "") != previous_snapshot:
                    raise ValueError("整帖方向已被更新，请刷新后重试")
                db.execute(
                    "INSERT OR REPLACE INTO post_directions VALUES (?, ?, ?)", (scope, post["direction"], post_id)
                )

    def post_direction(self, scope, *, configuration=None, post=None):
        with self.connection() as db:
            row = db.execute(
                """SELECT d.direction, d.snapshot_id, json_extract(p.data, '$.original_direction') AS original_direction
                                FROM post_directions d JOIN posts p ON p.id=d.snapshot_id WHERE d.scope=?""",
                (scope,),
            ).fetchone()
            if row or post is None:
                return dict(row) if row else None
            db.execute("BEGIN IMMEDIATE")
            rows = db.execute(
                """SELECT d.scope, d.direction, d.snapshot_id, p.data
                                 FROM post_directions d JOIN posts p ON p.id=d.snapshot_id
                                 WHERE json_extract(p.data, '$.configuration')=?
                                 ORDER BY (d.scope=?) DESC, p.rowid DESC""",
                (configuration, scope),
            ).fetchall()
            fields = ("title", "body", "narration")
            for candidate in rows:
                saved = json.loads(candidate["data"])
                if not post_keys(saved) & post_keys(post) or any(
                    (saved.get(field) or "") != (post.get(field) or "") for field in fields
                ):
                    continue
                db.execute(
                    "INSERT OR IGNORE INTO post_directions VALUES (?, ?, ?)",
                    (scope, candidate["direction"], candidate["snapshot_id"]),
                )
                return {
                    "direction": candidate["direction"],
                    "snapshot_id": candidate["snapshot_id"],
                    "original_direction": saved.get("original_direction"),
                }
            return None

    def existing_snapshots(self, snapshot_ids):
        with self.connection() as db:
            return {
                snapshot_id
                for snapshot_id in snapshot_ids
                if db.execute("SELECT 1 FROM posts WHERE id=?", (snapshot_id,)).fetchone() is not None
            }

    def replay_sources(self, project_sources):
        """Read a consistent set of the latest collected posts and their comment text."""
        with self.connection() as db:
            db.execute("BEGIN")
            snapshots = {
                row["id"]: json.loads(row["data"])
                for row in db.execute("""
                SELECT id, data FROM posts WHERE json_extract(data, '$.replayed_from') IS NULL ORDER BY rowid DESC
            """)
            }
            aliases = source_aliases(snapshots.values())
            scope = (
                None
                if project_sources is None
                else {post_key(aliases[key]) if key in aliases else key for key in project_sources}
            )
            selected = {}
            for snapshot_id, post in snapshots.items():
                original = post_key(post["url"])
                resolved = post.get("resolved_url") or aliases.get(original)
                key = post_key(resolved) if resolved else original
                if scope is None or key in scope:
                    selected.setdefault(
                        key,
                        {
                            "id": snapshot_id,
                            "post": {**post, **({"resolved_url": resolved} if resolved else {})},
                            "comments": [],
                        },
                    )
            by_snapshot_id = {snapshot["id"]: snapshot for snapshot in selected.values()}
            snapshot_ids = list(by_snapshot_id)
            for start in range(0, len(snapshot_ids), 900):
                chunk = snapshot_ids[start : start + 900]
                placeholders = ", ".join("?" for _ in chunk)
                for row in db.execute(
                    f"SELECT post_id, text FROM reviews WHERE post_id IN ({placeholders}) ORDER BY rowid",
                    chunk,
                ):
                    by_snapshot_id[row["post_id"]]["comments"].append(row["text"])
            return list(selected.values())

    def completed_replays(self, replay_key, configuration):
        with self.connection() as db:
            return {
                row[0]
                for row in db.execute(
                    """
                WITH latest AS (
                    SELECT json_extract(data, '$.replayed_from') AS source, data,
                           row_number() OVER (PARTITION BY json_extract(data, '$.replayed_from') ORDER BY rowid DESC) AS rank
                    FROM posts WHERE json_extract(data, '$.configuration')=?
                      AND json_extract(data, '$.replayed_from') IS NOT NULL
                )
                SELECT source FROM latest WHERE rank=1 AND json_extract(data, '$.replay_key')=?
                  AND json_extract(data, '$.replay_complete')=1
            """,
                    (configuration, replay_key),
                )
            }

    def resolved_source_aliases(self):
        with self.connection() as db:
            rows = db.execute("""SELECT data FROM posts WHERE json_extract(data, '$.resolved_url') != ''
                                 ORDER BY rowid DESC""")
            return source_aliases(json.loads(row["data"]) for row in rows)

    def feedback_sources(self):
        with self.connection() as db:
            rows = db.execute("""
                SELECT p.data FROM posts p WHERE EXISTS (
                    SELECT 1 FROM reviews r WHERE r.post_id=p.id AND r.correction IS NOT NULL
                ) OR EXISTS (SELECT 1 FROM post_directions d WHERE d.snapshot_id=p.id)
            """)
            return [json.loads(row["data"]) for row in rows]

    def list_reviews(self, reviewed=False, offset=0):
        with self.connection() as db:
            condition = "IS NOT NULL" if reviewed else "IS NULL"
            rows = db.execute(
                f"""
                SELECT r.*, p.data FROM reviews r JOIN posts p ON p.id=r.post_id
                WHERE r.correction {condition} ORDER BY r.rowid DESC LIMIT 50 OFFSET ?
            """,
                (offset,),
            )
            return [self.decode_review(row) for row in rows]

    def get(self, review_id):
        with self.connection() as db:
            row = db.execute(
                """SELECT r.*, p.data, m.enabled AS memory_enabled, m.vector_version AS memory_vector_version FROM reviews r
                                JOIN posts p ON p.id=r.post_id LEFT JOIN memory m ON m.review_id=r.id WHERE r.id=?""",
                (review_id,),
            ).fetchone()
            return self.decode_review(row) if row else None

    def analysis_snapshots(self):
        with self.connection() as db:
            rows = db.execute("""
                SELECT p.id AS snapshot_id, p.data, r.id, r.text, r.prediction, r.error, r.target, r.evidence,
                       r.correction, r.diagnosis, r.direction, m.enabled AS memory_enabled,
                       m.vector_version AS memory_vector_version
                FROM posts p LEFT JOIN reviews r ON r.post_id=p.id
                LEFT JOIN memory m ON m.review_id=r.id ORDER BY p.rowid DESC, r.rowid
            """)
            snapshots = {}
            for row in rows:
                snapshot = snapshots.get(row["snapshot_id"])
                if snapshot is None:
                    snapshot = {"id": row["snapshot_id"], "post": json.loads(row["data"]), "comments": []}
                    snapshots[row["snapshot_id"]] = snapshot
                if row["id"] is not None:
                    snapshot["comments"].append(
                        {
                            "id": row["id"],
                            "text": row["text"],
                            "error": row["error"],
                            "target": row["target"],
                            "prediction": json.loads(row["prediction"]),
                            "direction": row["direction"] or snapshot["post"]["direction"],
                            "evidence": json.loads(row["evidence"]),
                            "correction": json.loads(row["correction"]) if row["correction"] else None,
                            "diagnosed": row["diagnosis"] is not None,
                            "memory_enabled": row["memory_enabled"],
                            "memory_vector_version": row["memory_vector_version"],
                        }
                    )
            return list(snapshots.values())

    @staticmethod
    def decode_review(row):
        review = {
            **dict(row),
            **{
                key: json.loads(row[key]) if row[key] is not None else None
                for key in (
                    "data",
                    "prediction",
                    "correction",
                    "diagnosis",
                    "evidence",
                    "source_excerpts",
                    "memory_examples",
                )
            },
        }
        review["direction"] = review["direction"] or review["data"]["direction"]
        return review

    def correct(self, review_id, revision, correction, *, reset_feedback=True):
        with self.connection() as db:
            if reset_feedback:
                changed = db.execute(
                    """
                    UPDATE reviews SET correction=json_set(?, '$.memory_enabled', coalesce(
                        (SELECT enabled FROM memory WHERE review_id=reviews.id),
                        json_extract(correction, '$.memory_enabled'), 1)),
                        diagnosis=NULL, revision=revision+1 WHERE id=? AND revision=?
                """,
                    (encode(correction), review_id, revision),
                ).rowcount
            else:
                changed = db.execute(
                    """
                    UPDATE reviews SET correction=json_set(?, '$.memory_enabled', coalesce(
                        (SELECT enabled FROM memory WHERE review_id=reviews.id),
                        json_extract(correction, '$.memory_enabled'), 1)),
                        revision=revision+1 WHERE id=? AND revision=?
                """,
                    (encode(correction), review_id, revision),
                ).rowcount
            if not changed:
                raise ValueError("该记录已更新，请刷新后重试")
            if reset_feedback:
                db.execute("DELETE FROM memory WHERE review_id=?", (review_id,))
        return revision + 1

    def migrate_feedback_schemas(self, previous, current):
        changed = [
            (direction, old, current[direction]) for direction, old in previous.items() if old != current[direction]
        ]
        if not changed:
            return
        with self.connection() as db:
            db.executemany(
                """
                UPDATE reviews SET correction=json_set(correction, '$.schema', ?)
                WHERE json_extract(correction, '$.direction')=? AND json_extract(correction, '$.schema')=?
            """,
                [(new, direction, old) for direction, old, new in changed],
            )
            db.executemany(
                "UPDATE memory SET schema_version=? WHERE direction=? AND schema_version=?",
                [(new, direction, old) for direction, old, new in changed],
            )

    def save_memory(self, review_id, revision, diagnosis, direction, schema, version, vector):
        with self.connection() as db:
            changed = db.execute(
                "UPDATE reviews SET diagnosis=? WHERE id=? AND revision=? AND diagnosis IS NULL",
                (encode(diagnosis), review_id, revision),
            ).rowcount
            if changed:
                db.execute(
                    """
                    INSERT INTO memory (review_id, direction, schema_version, vector_version, vector, enabled)
                    SELECT id, ?, ?, ?, ?, coalesce(json_extract(correction, '$.memory_enabled'), 1)
                    FROM reviews WHERE id=?
                """,
                    (direction, schema, version, encode(vector), review_id),
                )
            return bool(changed)

    def set_memory_enabled(self, review_id, revision, enabled):
        with self.connection() as db:
            changed = db.execute(
                """
                UPDATE reviews SET revision=revision+1 WHERE id=? AND revision=?
                AND EXISTS (SELECT 1 FROM memory WHERE review_id=reviews.id)
            """,
                (review_id, revision),
            ).rowcount
            if not changed:
                raise ValueError("样例不存在或已更新，请刷新后重试")
            db.execute("UPDATE memory SET enabled=? WHERE review_id=?", (enabled, review_id))

    def replace_memory_vector(self, review_id, revision, direction, schema, version, vector):
        with self.connection() as db:
            changed = db.execute(
                """
                UPDATE reviews SET revision=revision+1 WHERE id=? AND revision=? AND diagnosis IS NOT NULL
                AND EXISTS (SELECT 1 FROM memory WHERE review_id=reviews.id AND direction=? AND schema_version=?)
            """,
                (review_id, revision, direction, schema),
            ).rowcount
            if not changed:
                raise ValueError("样例不存在或已更新，请刷新后重试")
            db.execute(
                "UPDATE memory SET vector_version=?, vector=? WHERE review_id=?", (version, encode(vector), review_id)
            )

    def retrieve(self, direction, schema, version, vector, excluded_urls):
        norm = math.hypot(*vector)
        if not norm:
            return []
        ranked = []
        with self.connection() as db:
            rows = db.execute(
                """
                SELECT m.vector, r.id, r.text, r.correction, r.diagnosis, p.data FROM memory m
                JOIN reviews r ON r.id=m.review_id JOIN posts p ON p.id=r.post_id
                WHERE m.direction=? AND m.schema_version=? AND m.vector_version=? AND m.enabled=1
            """,
                (direction, schema, version),
            )
            for row in rows:
                post = json.loads(row["data"])
                if post_keys(post) & excluded_urls:
                    continue
                previous = json.loads(row["vector"])
                previous_norm = math.hypot(*previous)
                if len(vector) == len(previous) and previous_norm:
                    score = sum(a * b for a, b in zip(vector, previous, strict=True)) / (norm * previous_norm)
                    if score >= 0.25:
                        ranked.append((score, row, post))
        ranked.sort(key=lambda candidate: (-candidate[0], candidate[1]["id"]))
        examples = []
        for _, row, post in ranked[:4]:
            correction = json.loads(row["correction"])
            examples.append(
                {
                    "id": row["id"],
                    "direction": direction,
                    "text": row["text"],
                    "context": post["context"],
                    "label": correction["label"],
                    "target": correction.get("target"),
                    "rules": json.loads(row["diagnosis"])["rules"],
                }
            )
        return examples

    def has_memory(self, direction, schema, version):
        with self.connection() as db:
            return (
                db.execute(
                    "SELECT 1 FROM memory WHERE direction=? AND schema_version=? AND vector_version=? AND enabled=1 LIMIT 1",
                    (direction, schema, version),
                ).fetchone()
                is not None
            )

    def classification_memory_counts(self, schemas, version):
        with self.connection() as db:
            rows = db.execute(
                """
                SELECT direction, schema_version, COUNT(*) AS total FROM memory
                WHERE enabled=1 AND vector_version=? GROUP BY direction, schema_version
            """,
                (version,),
            )
            counts = {
                row["direction"]: row["total"] for row in rows if schemas.get(row["direction"]) == row["schema_version"]
            }
        return {direction: counts.get(direction, 0) for direction in schemas}

    def memory_fingerprint(self, schemas, configuration, *, excluded_keys=()):
        with self.connection() as db:
            db.execute("BEGIN")
            examples = [
                tuple(row)
                for row in db.execute("""
                SELECT m.review_id, m.direction, m.schema_version, m.vector_version, m.vector, r.correction, r.diagnosis, p.data
                FROM memory m JOIN reviews r ON r.id=m.review_id JOIN posts p ON p.id=r.post_id
                WHERE m.enabled=1 ORDER BY m.review_id
            """)
                if schemas.get(row["direction"]) == row["schema_version"]
                and not post_keys(json.loads(row["data"])).intersection(excluded_keys)
            ]
            overrides = [
                tuple(row)
                for row in db.execute(
                    """
                SELECT d.scope, d.direction, d.snapshot_id, p.data FROM post_directions d JOIN posts p ON p.id=d.snapshot_id
                WHERE json_extract(p.data, '$.configuration')=? ORDER BY d.scope
            """,
                    (configuration,),
                )
                if not post_keys(json.loads(row["data"])).intersection(excluded_keys)
            ]
        return schema_version({"examples": examples, "overrides": overrides})

    def routing_examples(self, schemas, excluded_urls, configuration):
        examples = []
        seen_posts = set(excluded_urls)
        with self.connection() as db:
            overrides = db.execute(
                """
                SELECT p.data FROM post_directions d JOIN posts p ON p.id=d.snapshot_id
                WHERE json_extract(p.data, '$.configuration')=? ORDER BY p.rowid DESC
            """,
                (configuration,),
            )
            for row in overrides:
                post = json.loads(row["data"])
                if post_keys(post) & seen_posts:
                    continue
                seen_posts.update(post_keys(post))
                if post.get("original_direction") == post["direction"]:
                    continue
                examples.append(
                    {
                        "direction": post["direction"],
                        "title": (post.get("title") or "")[:300],
                        "body": (post.get("body") or "")[:400],
                        "narration": (post.get("narration") or "")[:400],
                        "rules": [],
                    }
                )
                if len(examples) == 4:
                    return examples
            rows = db.execute("""
                SELECT m.direction, m.schema_version, p.data, r.diagnosis FROM memory m
                JOIN reviews r ON r.id=m.review_id JOIN posts p ON p.id=r.post_id
                WHERE m.enabled=1 AND m.direction != json_extract(p.data, '$.direction')
                  AND coalesce(r.direction, json_extract(p.data, '$.direction')) = json_extract(p.data, '$.direction')
                  AND json_extract(p.data, '$.confirmed_direction') IS NULL
                  AND NOT EXISTS (
                      SELECT 1 FROM reviews other WHERE other.post_id=p.id
                        AND json_extract(other.correction, '$.direction') != m.direction
                  )
                ORDER BY m.rowid DESC
            """)
            for row in rows:
                post = json.loads(row["data"])
                if post_keys(post) & seen_posts or schemas.get(row["direction"]) != row["schema_version"]:
                    continue
                seen_posts.update(post_keys(post))
                examples.append(
                    {
                        "direction": row["direction"],
                        "title": post.get("title", "")[:300],
                        "body": (post.get("body") or "")[:400],
                        "narration": (post.get("narration") or "")[:400],
                        "rules": json.loads(row["diagnosis"])["rules"],
                    }
                )
                if len(examples) == 4:
                    break
        return examples
