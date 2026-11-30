"""Central read-only PostgreSQL connection for the agent and geographic insights.

No credentials are stored in source code. Configure PGDATABASE, PGUSER and
PGPASSWORD in .env or the process environment; PGHOST defaults to the supplied RDS host.
"""
from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import re
from typing import Iterator

import psycopg
from dotenv import load_dotenv

# Load .env from this project directory, regardless of the working directory.
# Explicit environment variables always take precedence.
load_dotenv(dotenv_path=Path(__file__).resolve().with_name(".env"), override=False)

DEFAULT_HOST = "zuzu.cjo4y2jzzy7c.il-central-1.rds.amazonaws.com"


class DatabaseConfigurationError(RuntimeError):
    """Required PostgreSQL settings haven't been supplied."""


def settings() -> dict:
    required = ("PGDATABASE", "PGUSER", "PGPASSWORD")
    missing = [key for key in required if not os.environ.get(key)]
    if missing:
        raise DatabaseConfigurationError(
            "Missing PostgreSQL environment variables: " + ", ".join(missing) +
            ". Set them before starting Streamlit."
        )
    schema = os.environ.get("PGSCHEMA", "public")
    if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", schema):
        raise DatabaseConfigurationError("PGSCHEMA must be a simple PostgreSQL identifier.")
    try:
        port = int(os.environ.get("PGPORT", "5432"))
        timeout_ms = int(os.environ.get("PGSTATEMENT_TIMEOUT_MS", "30000"))
        connect_timeout = int(os.environ.get("PGCONNECT_TIMEOUT", "8"))
    except ValueError as exc:
        raise DatabaseConfigurationError("PGPORT and timeout settings must be integers.") from exc
    if not 1 <= port <= 65535 or not 1000 <= timeout_ms <= 300000 or not 1 <= connect_timeout <= 30:
        raise DatabaseConfigurationError("Invalid PostgreSQL port or timeout.")
    sslmode = os.environ.get("PGSSLMODE", "require")
    if sslmode not in ("require", "verify-ca", "verify-full"):
        raise DatabaseConfigurationError("PGSSLMODE must be require, verify-ca, or verify-full.")
    return {
        "host": os.environ.get("PGHOST", DEFAULT_HOST),
        "port": port,
        "dbname": os.environ["PGDATABASE"],
        "user": os.environ["PGUSER"],
        "password": os.environ["PGPASSWORD"],
        "sslmode": sslmode,
        "connect_timeout": connect_timeout,
        # The server enforces read-only + query execution limits for *all* tools.
        "options": (f"-c default_transaction_read_only=on "
                    f"-c statement_timeout={timeout_ms} "
                    f"-c search_path={schema}"),
    }


@contextmanager
def connect_readonly() -> Iterator[psycopg.Connection]:
    """Open and always close a TLS PostgreSQL connection, read-only by default."""
    conn = psycopg.connect(**settings())
    try:
        yield conn
    finally:
        conn.close()


def healthcheck() -> None:
    with connect_readonly() as conn:
        conn.execute("SELECT 1").fetchone()
