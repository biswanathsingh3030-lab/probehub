from datetime import datetime, timezone

from hub.db import SCHEMA_CURRENT_SQL, SCHEMA_LOCK_ID, SCHEMA_SQL, PostgresStore


class FakeResult:
    def __init__(self, row=None) -> None:
        self._row = row

    def fetchone(self):
        return self._row


class FakeConn:
    def __init__(self, log: list, row) -> None:
        self._log = log
        self._row = row

    def execute(self, sql, params=None):
        self._log.append((sql, params))
        return FakeResult(self._row)


class FakeConnectionCtx:
    def __init__(self, conn: FakeConn) -> None:
        self._conn = conn

    def __enter__(self) -> FakeConn:
        return self._conn

    def __exit__(self, *exc) -> bool:
        return False


class FakePool:
    def __init__(self, row=(1, datetime(2026, 11, 11, tzinfo=timezone.utc))) -> None:
        self.executed: list[tuple] = []
        self.opened = False
        self._row = row

    def open(self, wait=False, timeout=None) -> None:
        self.opened = True

    def close(self) -> None:
        pass

    def connection(self, timeout=None):
        return FakeConnectionCtx(FakeConn(self.executed, self._row))


def make_store(pool: FakePool) -> PostgresStore:
    store = PostgresStore("postgresql://unused")  # open=False, no connection made
    store._pool = pool
    return store


def test_constructing_store_does_not_connect():
    store = PostgresStore("postgresql://unused")
    assert store._pool is not None
    store.close()


def test_insert_passes_content_to_sql():
    pool = FakePool()
    store = make_store(pool)
    collected = datetime(2026, 11, 11, tzinfo=timezone.utc)

    store.insert("probe-1", "paste", collected, {"k": "v"}, content="hello")

    sql, params = pool.executed[0]
    assert "content" in sql
    assert "RETURNING id, received_at" in sql
    assert params[0] == "probe-1"
    assert params[1] == "paste"
    assert params[2] == collected
    assert params[4] == "hello"
    assert len(params) == 5


def test_insert_without_content_passes_none():
    pool = FakePool()
    store = make_store(pool)

    result = store.insert("probe-1", "system", datetime.now(timezone.utc), {"a": 1})

    sql, params = pool.executed[0]
    assert "content" in sql
    assert len(params) == 5
    assert params[4] is None
    assert result[0] == 1


def test_open_takes_advisory_lock_before_schema():
    pool = FakePool(row=(False,))
    store = make_store(pool)

    store.open()

    assert pool.opened is True
    assert [sql for sql, _ in pool.executed][0] == SCHEMA_CURRENT_SQL
    assert len(pool.executed) == 4
    lock_sql, lock_params = pool.executed[1]
    assert "pg_advisory_xact_lock" in lock_sql
    assert lock_params == (SCHEMA_LOCK_ID,)
    assert "lock_timeout" in pool.executed[2][0]
    assert pool.executed[3][0] == SCHEMA_SQL


def test_open_skips_schema_statements_when_current():
    pool = FakePool(row=(True,))
    store = make_store(pool)

    store.open()

    assert pool.executed == [(SCHEMA_CURRENT_SQL, None)]


def test_schema_adds_content_column():
    assert "ALTER TABLE probe_data ADD COLUMN IF NOT EXISTS content TEXT;" in SCHEMA_SQL
