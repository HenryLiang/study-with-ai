"""Create a local random identity and print its high-entropy Bearer token once.

Only the SHA-256 token digest is persisted. Usage: python -m learning.user
"""

import argparse
import json
import os
import sys

import psycopg
from psycopg.rows import dict_row

from .domain import create_user


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m learning.user")
    parser.add_argument("--database-url", default=None)
    parser.add_argument("--user-id", default=None)
    args = parser.parse_args(argv)
    dsn = args.database_url or os.environ.get("DATABASE_URL")
    if not dsn:
        print("DATABASE_URL is required", file=sys.stderr)
        return 2
    try:
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            user_id, token = create_user(conn, args.user_id)
    except psycopg.errors.UniqueViolation:
        print("user_id already exists", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"failed to create user ({type(exc).__name__})", file=sys.stderr)
        return 1
    print(json.dumps({"user_id": user_id, "token": token}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
