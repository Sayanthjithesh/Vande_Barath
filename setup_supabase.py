import argparse
import os
import sqlite3
import sys
import tempfile
from unittest.mock import patch

import psycopg

import app as app_module


SEED_TABLES = (
    ("stations", ("station_code", "station_name", "state_name", "latitude", "longitude")),
    ("trains", ("train_number", "train_name", "train_type", "origin_code", "destination_code", "overall_distance_km", "running_days")),
    ("train_routes", ("id", "train_number", "sequence_number", "station_code", "arrival_time", "departure_time", "journey_day", "distance_from_origin_km")),
    ("coaches", ("coach_id", "train_number", "coach_code", "coach_type", "travel_class", "seat_count", "layout_pattern")),
    ("seats", ("seat_id", "coach_id", "seat_number", "berth_type", "berth_position", "seat_status", "row_position", "column_position")),
    ("fare_rules", ("id", "train_type", "travel_class", "base_fare_per_km", "minimum_fare")),
    ("ads", ("id", "title", "subtitle", "image_url", "click_url", "display_order", "is_active", "start_date", "end_date")),
)

SEQUENCES = (
    ("train_routes", "id"),
    ("coaches", "coach_id"),
    ("seats", "seat_id"),
    ("fare_rules", "id"),
    ("ads", "id"),
)

APP_TABLES = tuple(
    table
    for table, _ in SEED_TABLES
) + (
    "bookings",
    "accounts",
    "account_bookings",
    "passengers",
    "seat_inventory",
    "payments",
)


def _local_seed_rows():
    original_database = app_module.app.config["DATABASE"]
    with tempfile.TemporaryDirectory() as temp_dir:
        app_module.app.config["DATABASE"] = os.path.join(temp_dir, "seed.db")
        try:
            with patch.dict(
                os.environ,
                {"SUPABASE_DATABASE_URL": "", "VERCEL": ""},
            ):
                app_module.init_db()
                app_module.seed_data()

            local_db = sqlite3.connect(app_module.app.config["DATABASE"])
            try:
                return {
                    table: local_db.execute(
                        f'SELECT {", ".join(columns)} FROM "{table}"'
                    ).fetchall()
                    for table, columns in SEED_TABLES
                }
            finally:
                local_db.close()
        finally:
            app_module.app.config["DATABASE"] = original_database


def _ensure_empty_database(cursor):
    populated_tables = []
    for table in APP_TABLES:
        cursor.execute("SELECT to_regclass(%s)", (f"public.{table}",))
        if cursor.fetchone()[0] is None:
            continue
        cursor.execute(f'SELECT EXISTS (SELECT 1 FROM public."{table}" LIMIT 1)')
        if cursor.fetchone()[0]:
            populated_tables.append(table)
    if populated_tables:
        raise RuntimeError(
            "Refusing to seed a non-empty Supabase database. "
            f"Tables with data: {', '.join(populated_tables)}."
        )


def _run_schema(cursor):
    schema_path = os.path.join(os.path.dirname(__file__), "schema_postgres.sql")
    with open(schema_path, "r", encoding="utf-8") as schema_file:
        for statement in schema_file.read().split(";"):
            if statement.strip():
                cursor.execute(statement)


def _insert_seed_rows(cursor, seed_rows):
    for table, columns in SEED_TABLES:
        column_list = ", ".join(f'"{column}"' for column in columns)
        placeholders = ", ".join("%s" for _ in columns)
        query = (
            f'INSERT INTO public."{table}" ({column_list}) '
            f"VALUES ({placeholders}) ON CONFLICT DO NOTHING"
        )
        for offset in range(0, len(seed_rows[table]), 500):
            cursor.executemany(query, seed_rows[table][offset:offset + 500])

    for table, column in SEQUENCES:
        cursor.execute(
            f"""SELECT setval(
                    pg_get_serial_sequence(%s, %s),
                    GREATEST(COALESCE(MAX("{column}"), 1), 1),
                    MAX("{column}") IS NOT NULL
                )
                FROM public."{table}" """,
            (f"public.{table}", column),
        )


def seed_supabase_database(allow_existing=False):
    database_url = os.environ.get("SUPABASE_DATABASE_URL", "").strip()
    if not database_url:
        raise RuntimeError(
            "Set SUPABASE_DATABASE_URL to your Supabase Transaction Pooler connection string."
        )

    seed_rows = _local_seed_rows()
    with psycopg.connect(
        database_url,
        prepare_threshold=None,
        connect_timeout=10,
    ) as connection:
        cursor = connection.cursor()
        try:
            if not allow_existing:
                _ensure_empty_database(cursor)
            _run_schema(cursor)
            _insert_seed_rows(cursor, seed_rows)
        finally:
            cursor.close()
    return sum(len(rows) for rows in seed_rows.values())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--extend-schedule",
        action="store_true",
        help="Add current demo schedule rows to an initialized database without deleting existing data.",
    )
    arguments = parser.parse_args()
    if not os.environ.get("SUPABASE_DATABASE_URL", "").strip():
        if not sys.stdin.isatty():
            raise RuntimeError(
                "Set SUPABASE_DATABASE_URL before running setup_supabase.py non-interactively."
            )
        os.environ["SUPABASE_DATABASE_URL"] = input(
            "Paste the URL-encoded Supabase Transaction Pooler URI "
            "(visible in this terminal): "
        ).strip()
    row_count = seed_supabase_database(allow_existing=arguments.extend_schedule)
    if arguments.extend_schedule:
        print(
            f"Processed {row_count:,} demo schedule rows; "
            "existing rows were left unchanged."
        )
    else:
        print(f"Supabase database initialized with {row_count:,} demo schedule rows.")
