"""PostgreSQL storage for probe data."""

from datetime import datetime
from typing import Any

from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS probe_data (
    id           BIGSERIAL PRIMARY KEY,
    probe_id     TEXT        NOT NULL,
    category     TEXT        NOT NULL,
    collected_at TIMESTAMPTZ NOT NULL,
    received_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    payload      JSONB       NOT NULL
);
-- Migration for tables created before `category` existed (old rows were system metrics).
ALTER TABLE probe_data ADD COLUMN IF NOT EXISTS category TEXT NOT NULL DEFAULT 'system';
ALTER TABLE probe_data ALTER COLUMN category DROP DEFAULT;
ALTER TABLE probe_data ADD COLUMN IF NOT EXISTS content TEXT;
CREATE INDEX IF NOT EXISTS probe_data_probe_time_idx
    ON probe_data (probe_id, collected_at DESC);
CREATE INDEX IF NOT EXISTS probe_data_category_time_idx
    ON probe_data (category, collected_at DESC);
"""


# Fixed key for the schema-migration advisory lock, so services starting together
# serialize their schema statements.
SCHEMA_LOCK_ID = 727_001_001

# True when SCHEMA_SQL has nothing left to do. Reads only the system catalogs, so it
# takes no lock on probe_data. Keep it in step with SCHEMA_SQL.
SCHEMA_CURRENT_SQL = """
SELECT count(*) = 2
       AND to_regclass('probe_data_probe_time_idx') IS NOT NULL
       AND to_regclass('probe_data_category_time_idx') IS NOT NULL
FROM pg_attribute
WHERE attrelid = to_regclass('probe_data')
  AND NOT attisdropped
  AND (attname = 'content' OR (attname = 'category' AND NOT atthasdef))
"""


class PostgresStore:
    def __init__(self, database_url: str) -> None:
        self._pool = ConnectionPool(database_url, min_size=1, max_size=10, open=False)

    def open(self) -> None:
        self._pool.open(wait=True, timeout=10)
        with self._pool.connection() as conn:
            # ALTER TABLE needs an exclusive lock even when it changes nothing, so any
            # reader holding a transaction open would stall every restart. Skip it.
            if conn.execute(SCHEMA_CURRENT_SQL).fetchone()[0]:
                return
            # Transaction-scoped lock: released automatically when the block commits.
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (SCHEMA_LOCK_ID,))
            # If a migration is blocked, fail visibly and let the service manager retry.
            conn.execute("SET LOCAL lock_timeout = '10s'")
            conn.execute(SCHEMA_SQL)

    def close(self) -> None:
        self._pool.close()

    def ping(self) -> bool:
        try:
            with self._pool.connection(timeout=2) as conn:
                conn.execute("SELECT 1")
            return True
        except Exception:
            return False

    def insert(
        self,
        probe_id: str,
        category: str,
        collected_at: datetime,
        data: dict[str, Any],
        content: str | None = None,
    ) -> tuple[int, datetime]:
        with self._pool.connection() as conn:
            row = conn.execute(
                "INSERT INTO probe_data (probe_id, category, collected_at, payload, content) "
                "VALUES (%s, %s, %s, %s, %s) RETURNING id, received_at",
                (probe_id, category, collected_at, Jsonb(data), content),
            ).fetchone()
        return row[0], row[1]
