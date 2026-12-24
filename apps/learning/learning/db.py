"""psycopg3 synchronous connection helpers (dict_row, libpq keyword or URL DSN)."""

import os
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row


def resolve_database_url(database_url: str | None = None) -> str:
    dsn = database_url if database_url is not None else os.environ.get("DATABASE_URL")
    if not dsn:
        raise RuntimeError("DATABASE_URL is not configured")
    return dsn


def connect(database_url: str | None = None, **kwargs):
    dsn = resolve_database_url(database_url)
    kwargs.setdefault("row_factory", dict_row)
    return psycopg.connect(dsn, **kwargs)


@contextmanager
def transaction(database_url: str | None = None):
    conn = connect(database_url)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


@contextmanager
def reader(database_url: str | None = None):
    conn = connect(database_url)
    try:
        yield conn
    finally:
        try:
            conn.rollback()
        finally:
            conn.close()
