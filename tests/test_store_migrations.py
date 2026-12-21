import sqlite3

from analysis_agent.store import SCHEMA_MIGRATIONS, Store


def test_fresh_store_records_all_migrations_once(tmp_path):
    path = tmp_path / "agent.sqlite"
    Store(path)
    Store(path)  # reopening must be a no-op
    with sqlite3.connect(path) as db:
        versions = [row[0] for row in db.execute("SELECT version FROM schema_migrations ORDER BY version")]
    assert versions == [version for version, _ in SCHEMA_MIGRATIONS]


def test_legacy_database_is_backfilled_without_data_loss(tmp_path):
    path = tmp_path / "legacy.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE posts (id TEXT PRIMARY KEY, data TEXT NOT NULL)")
        db.execute("INSERT INTO posts VALUES ('p1', '{}')")
        db.execute("""CREATE TABLE reviews (
            id TEXT PRIMARY KEY, post_id TEXT NOT NULL, text TEXT NOT NULL,
            prediction TEXT NOT NULL, error TEXT NOT NULL,
            revision INTEGER NOT NULL DEFAULT 0, correction TEXT, diagnosis TEXT)""")
        db.execute("""CREATE TABLE memory (
            review_id TEXT PRIMARY KEY, direction TEXT NOT NULL,
            schema_version TEXT NOT NULL, vector_version TEXT NOT NULL, vector TEXT NOT NULL)""")

    Store(path)

    with sqlite3.connect(path) as db:
        assert db.execute("SELECT count(*) FROM posts").fetchone()[0] == 1
        review_columns = {row[1] for row in db.execute("PRAGMA table_info(reviews)")}
        memory_columns = {row[1] for row in db.execute("PRAGMA table_info(memory)")}
        assert {"target", "evidence", "direction", "source_excerpts", "memory_examples"} <= review_columns
        assert "enabled" in memory_columns
        assert db.execute("SELECT count(*) FROM schema_migrations").fetchone()[0] == len(SCHEMA_MIGRATIONS)

    backup = path.with_name(f"{path.name}.bak-{SCHEMA_MIGRATIONS[0][0]}")
    assert backup.is_file()
    with sqlite3.connect(backup) as db:
        assert db.execute("SELECT count(*) FROM posts").fetchone()[0] == 1
        assert "target" not in {row[1] for row in db.execute("PRAGMA table_info(reviews)")}


def test_failed_migration_rolls_back_entire_batch(tmp_path, monkeypatch):
    import pytest

    from analysis_agent import store

    path = tmp_path / "agent.sqlite"
    Store(path)

    def broken(_db):
        _db.execute("CREATE TABLE should_not_persist (id TEXT)")
        raise RuntimeError("migration failed")

    monkeypatch.setattr(store, "SCHEMA_MIGRATIONS", (*SCHEMA_MIGRATIONS, ("9999_broken", broken)))
    with pytest.raises(RuntimeError, match="migration failed"):
        Store(path)
    with sqlite3.connect(path) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name='should_not_persist'").fetchone()
        assert not db.execute("SELECT 1 FROM schema_migrations WHERE version='9999_broken'").fetchone()
