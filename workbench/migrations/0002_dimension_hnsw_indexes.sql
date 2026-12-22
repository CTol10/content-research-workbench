-- Dimension-specific HNSW indexes are created lazily by
-- PgVectorIndex._ensure_ann_index after the first corpus with a new dimension
-- is indexed. The migration version is retained for existing databases that
-- already recorded it under the legacy evidence.sql bootstrap.
SELECT 1;
