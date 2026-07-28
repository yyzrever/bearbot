import asyncio
import os
import sqlite3
from contextlib import closing, contextmanager
from typing import Any, Iterable, Iterator, Sequence

DEFAULT_TIMEOUT = 20


@contextmanager
def _connect(path: str) -> Iterator[sqlite3.Connection]:
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    connection = sqlite3.connect(path, timeout=DEFAULT_TIMEOUT)
    connection.isolation_level = None
    try:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("PRAGMA foreign_keys=ON")
        yield connection
    finally:
        connection.close()


def _run(path: str, query: str, params: Sequence[Any], fetch: str) -> Any:
    with _connect(path) as connection, closing(connection.cursor()) as cursor:
        cursor.execute(query, tuple(params))
        if fetch == "one":
            return cursor.fetchone()
        if fetch == "all":
            return cursor.fetchall()
        if fetch == "rowcount":
            return cursor.rowcount
        return None


async def run_db_query(path: str, query: str, params: Sequence[Any] = (), fetch: str = "none") -> Any:
    return await asyncio.to_thread(_run, path, query, params, fetch)


class Database:
    def __init__(self, path: str) -> None:
        self.path = path

    def setup(self, *statements: str) -> None:
        with _connect(self.path) as connection:
            for statement in statements:
                connection.execute(statement)

    def migrate(self, table: str, columns: Iterable[tuple[str, str]]) -> None:
        with _connect(self.path) as connection:
            existing = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
            for name, definition in columns:
                if name not in existing:
                    connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")

    def execute_sync(self, query: str, params: Sequence[Any] = ()) -> None:
        _run(self.path, query, params, "none")

    def fetch_all_sync(self, query: str, params: Sequence[Any] = ()) -> list[tuple]:
        return _run(self.path, query, params, "all") or []

    async def execute(self, query: str, params: Sequence[Any] = ()) -> None:
        await run_db_query(self.path, query, params)

    async def modified(self, query: str, params: Sequence[Any] = ()) -> int:
        return await run_db_query(self.path, query, params, "rowcount") or 0

    async def fetch_one(self, query: str, params: Sequence[Any] = ()) -> tuple | None:
        return await run_db_query(self.path, query, params, "one")

    async def fetch_all(self, query: str, params: Sequence[Any] = ()) -> list[tuple]:
        return await run_db_query(self.path, query, params, "all") or []

    async def fetch_value(self, query: str, params: Sequence[Any] = (), default: Any = None) -> Any:
        row = await self.fetch_one(query, params)
        return row[0] if row else default

    async def fetch_column(self, query: str, params: Sequence[Any] = ()) -> list[Any]:
        return [row[0] for row in await self.fetch_all(query, params)]
