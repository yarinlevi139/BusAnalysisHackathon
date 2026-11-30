"""Explicit, opt-in import of generated data/bus.db into PostgreSQL.

Run this only if your RDS database is empty of bus data. The script refuses to
replace or append to existing stops or boardings; it never deletes rows.
"""
from __future__ import annotations

import argparse
from pathlib import Path
import sqlite3
import sys

import psycopg
from db import settings


DDL = """
CREATE TABLE IF NOT EXISTS stops (
    stop_id INTEGER PRIMARY KEY,
    gtfs_stop_id TEXT NOT NULL UNIQUE,
    stop_code TEXT,
    stop_name TEXT NOT NULL,
    zone TEXT NOT NULL,
    latitude DOUBLE PRECISION NOT NULL,
    longitude DOUBLE PRECISION NOT NULL
);
CREATE TABLE IF NOT EXISTS boardings (
    boarding_id BIGINT PRIMARY KEY,
    card_number TEXT NOT NULL,
    card_type TEXT NOT NULL,
    origin_stop_id INTEGER NOT NULL REFERENCES stops(stop_id),
    destination_stop_id INTEGER NOT NULL REFERENCES stops(stop_id),
    origin_latitude DOUBLE PRECISION NOT NULL,
    origin_longitude DOUBLE PRECISION NOT NULL,
    destination_latitude DOUBLE PRECISION NOT NULL,
    destination_longitude DOUBLE PRECISION NOT NULL,
    boarded_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    alighted_at TIMESTAMP WITHOUT TIME ZONE NOT NULL,
    purpose TEXT NOT NULL,
    is_transfer INTEGER NOT NULL,
    fare_paid DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_boardings_time ON boardings(boarded_at);
CREATE INDEX IF NOT EXISTS idx_boardings_od ON boardings(
    origin_latitude, origin_longitude, destination_latitude, destination_longitude);
CREATE INDEX IF NOT EXISTS idx_boardings_origin ON boardings(origin_stop_id);
CREATE INDEX IF NOT EXISTS idx_boardings_destination ON boardings(destination_stop_id);
"""

STOP_COLS = ("stop_id", "gtfs_stop_id", "stop_code", "stop_name", "zone", "latitude", "longitude")
BOARDING_COLS = (
    "boarding_id", "card_number", "card_type", "origin_stop_id", "destination_stop_id",
    "origin_latitude", "origin_longitude", "destination_latitude", "destination_longitude",
    "boarded_at", "alighted_at", "purpose", "is_transfer", "fare_paid",
)


def _copy_rows(source: sqlite3.Connection, target: psycopg.Connection,
               table: str, columns: tuple[str, ...]) -> int:
    # Table/columns are fixed constants, never supplied by the user/agent.
    names = ", ".join(columns)
    cur = source.execute(f"SELECT {names} FROM {table}")
    written = 0
    with target.cursor() as dst:
        with dst.copy(f"COPY {table} ({names}) FROM STDIN") as copy:
            for row in cur:
                copy.write_row(tuple(row))
                written += 1
    return written


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path(__file__).parent / "data" / "bus.db")
    args = parser.parse_args()
    if not args.source.is_file():
        parser.error(f"No SQLite source at {args.source}; run generate_data.py first")
    # A separate session with WRITE permissions is intentionally used by this
    # one-time importer. agent.py only uses connect_readonly().
    params = settings()
    schema = __import__("os").environ.get("PGSCHEMA", "public")
    params["options"] = f"-c search_path={schema} -c statement_timeout=0"
    with sqlite3.connect(args.source) as sqlite_db:
        for table, columns in (("stops", STOP_COLS), ("boardings", BOARDING_COLS)):
            actual = {row[1] for row in sqlite_db.execute(f"PRAGMA table_info({table})")}
            if not set(columns).issubset(actual):
                parser.error(f"SQLite source has incompatible {table} columns: {sorted(actual)}")
        with psycopg.connect(**params) as pg:
            with pg.cursor() as c:
                for ddl in DDL.split(";"):
                    if ddl.strip():
                        c.execute(ddl)
                existing_stops = c.execute("SELECT COUNT(*) FROM stops").fetchone()[0]
                existing_rides = c.execute("SELECT COUNT(*) FROM boardings").fetchone()[0]
                if existing_stops or existing_rides:
                    raise RuntimeError(
                        "RDS already contains bus data: refusing to overwrite/append. "
                        "Use an empty schema or manage existing data separately."
                    )
            stops = _copy_rows(sqlite_db, pg, "stops", STOP_COLS)
            rides = _copy_rows(sqlite_db, pg, "boardings", BOARDING_COLS)
    print(f"Imported {stops:,} real stop locations and {rides:,} SYNTHETIC rides into PostgreSQL.")


if __name__ == "__main__":
    try:
        main()
    except (psycopg.Error, RuntimeError) as exc:
        print(f"Import failed (no rows committed): {exc}", file=sys.stderr)
        sys.exit(1)
