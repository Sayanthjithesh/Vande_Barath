import html
import io
import logging
import math
import os
import re
import secrets
import string
import smtplib
import ssl
import sqlite3
import threading
import uuid
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from flask import Flask, render_template, request, redirect, url_for, session, jsonify, g, send_file, flash
from werkzeug.security import check_password_hash, generate_password_hash
import psycopg

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY") or secrets.token_hex(32)
app.config["DATABASE"] = os.path.join(app.instance_path, "reservation.db")
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
logger = logging.getLogger(__name__)
_initialized_databases = set()
_verified_schedule_databases = set()
_database_initialization_lock = threading.Lock()


class DatabaseConfigurationError(RuntimeError):
    pass


class HybridRow(dict):
    def __init__(self, names, values):
        super().__init__(zip(names, values))
        self._values = tuple(values)

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)

    def __iter__(self):
        return iter(self._values)


class PostgresCursor:
    def __init__(self, cursor):
        self._cursor = cursor

    def execute(self, query, args=()):
        sql = adapt_postgres_sql(query)
        if sql.strip().upper() != "BEGIN":
            self._cursor.execute(sql, args)
        return self

    def executemany(self, query, args):
        self._cursor.executemany(adapt_postgres_sql(query), args)
        return self

    def fetchone(self):
        row = self._cursor.fetchone()
        return postgres_row(self._cursor, row) if row is not None else None

    def fetchall(self):
        return [postgres_row(self._cursor, row) for row in self._cursor.fetchall()]

    def close(self):
        self._cursor.close()

    @property
    def rowcount(self):
        return self._cursor.rowcount


class PostgresConnection:
    def __init__(self, connection):
        self._connection = connection

    def cursor(self):
        return PostgresCursor(self._connection.cursor())

    def execute(self, query, args=()):
        return self.cursor().execute(query, args)

    def executemany(self, query, args):
        return self.cursor().executemany(query, args)

    def executescript(self, script):
        cursor = self.cursor()
        for statement in script.split(";"):
            if statement.strip():
                cursor.execute(statement)
        return cursor

    def commit(self):
        self._connection.commit()

    def rollback(self):
        self._connection.rollback()

    def close(self):
        self._connection.close()


def postgres_row(cursor, values):
    names = [column.name for column in cursor.description]
    return HybridRow(names, values)


def adapt_postgres_sql(query):
    sql = query
    ignore_conflicts = bool(re.match(r"\s*INSERT\s+OR\s+IGNORE\s+INTO\b", sql, re.IGNORECASE))
    sql = re.sub(
        r"\bINSERT\s+OR\s+IGNORE\s+INTO\b",
        "INSERT INTO",
        sql,
        flags=re.IGNORECASE,
    )
    sql = re.sub(r"\bBEGIN\s+IMMEDIATE\b", "BEGIN", sql, flags=re.IGNORECASE)
    sql = re.sub(
        r"\binstr\(([^,]+),\s*\?\s*\)\s*>\s*0",
        r"POSITION(? IN \1) > 0",
        sql,
        flags=re.IGNORECASE,
    )
    sql = re.sub(
        r"\bdatetime\('now'\s*,\s*'\+15 minutes'\)",
        "(CURRENT_TIMESTAMP + INTERVAL '15 minutes')",
        sql,
        flags=re.IGNORECASE,
    )
    sql = re.sub(
        r"\bdate\('now'\s*,\s*'\+1 year'\)",
        "(CURRENT_DATE + INTERVAL '1 year')::date",
        sql,
        flags=re.IGNORECASE,
    )
    sql = re.sub(r"\bdate\('now'\)", "CURRENT_DATE", sql, flags=re.IGNORECASE)
    sql = re.sub(
        r"([A-Za-z_][A-Za-z0-9_.]*)\s*=\s*\?\s+COLLATE\s+NOCASE",
        r"LOWER(\1) = LOWER(?)",
        sql,
        flags=re.IGNORECASE,
    )

    converted = []
    quote = None
    index = 0
    while index < len(sql):
        char = sql[index]
        if quote:
            converted.append(char)
            if char == quote:
                if index + 1 < len(sql) and sql[index + 1] == quote:
                    converted.append(sql[index + 1])
                    index += 1
                else:
                    quote = None
        elif char in {"'", '"'}:
            quote = char
            converted.append(char)
        elif char == "?":
            converted.append("%s")
        else:
            converted.append(char)
        index += 1
    sql = "".join(converted)
    if ignore_conflicts:
        sql = sql.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
    return sql


def supabase_database_url():
    return os.environ.get("SUPABASE_DATABASE_URL", "").strip()


def is_postgres_database():
    return bool(supabase_database_url())


COACH_PLANS = [
    {"train_type": "VANDE_BHARAT", "travel_class": "EC", "coach_code": "C1", "seat_count": 56, "layout": "2-2"},
    {"train_type": "VANDE_BHARAT", "travel_class": "EC", "coach_code": "C2", "seat_count": 56, "layout": "2-2"},
    {"train_type": "VANDE_BHARAT", "travel_class": "CC", "coach_code": "D1", "seat_count": 78, "layout": "2-2"},
    {"train_type": "VANDE_BHARAT", "travel_class": "CC", "coach_code": "D2", "seat_count": 78, "layout": "2-2"},
    {"train_type": "VANDE_BHARAT", "travel_class": "CC", "coach_code": "D3", "seat_count": 78, "layout": "2-2"},
    {"train_type": "VANDE_BHARAT", "travel_class": "CC", "coach_code": "D4", "seat_count": 78, "layout": "2-2"},
    {"train_type": "RAJDHANI", "travel_class": "1A", "coach_code": "H1", "seat_count": 18, "layout": "2-2"},
    {"train_type": "RAJDHANI", "travel_class": "2A", "coach_code": "A1", "seat_count": 48, "layout": "2-2"},
    {"train_type": "RAJDHANI", "travel_class": "3A", "coach_code": "B1", "seat_count": 64, "layout": "3-2"},
    {"train_type": "SHATABDI", "travel_class": "CC", "coach_code": "C1", "seat_count": 78, "layout": "2-2"},
    {"train_type": "SHATABDI", "travel_class": "EC", "coach_code": "E1", "seat_count": 56, "layout": "2-2"},
    {"train_type": "EXPRESS", "travel_class": "SL", "coach_code": "S1", "seat_count": 72, "layout": "3-2"},
    {"train_type": "EXPRESS", "travel_class": "SL", "coach_code": "S2", "seat_count": 72, "layout": "3-2"},
    {"train_type": "EXPRESS", "travel_class": "3A", "coach_code": "B1", "seat_count": 64, "layout": "3-2"},
    {"train_type": "MAIL", "travel_class": "SL", "coach_code": "S1", "seat_count": 72, "layout": "3-2"},
    {"train_type": "MAIL", "travel_class": "2S", "coach_code": "GS1", "seat_count": 108, "layout": "3-3"},
]

FARE_RULES = [
    ("VANDE_BHARAT", "EC", 2.50, 300.00),
    ("VANDE_BHARAT", "CC", 1.50, 150.00),
    ("RAJDHANI", "1A", 3.00, 500.00),
    ("RAJDHANI", "2A", 1.80, 250.00),
    ("RAJDHANI", "3A", 1.20, 150.00),
    ("SHATABDI", "EC", 2.20, 280.00),
    ("SHATABDI", "CC", 1.40, 140.00),
    ("EXPRESS", "SL", 0.65, 60.00),
    ("EXPRESS", "3A", 1.10, 120.00),
    ("MAIL", "SL", 0.60, 50.00),
    ("MAIL", "2S", 0.40, 30.00),
    ("UNKNOWN", "DEMO", 0.50, 50.00),
]

ADS = [
    {"title": "Vande Bharat Express", "subtitle": "Speed, comfort and world-class service on India's semi-high-speed rail.", "image_url": "https://images.unsplash.com/photo-1585313843077-72737467f661?q=80&w=1600&auto=format&fit=crop", "click_url": "/search?from=NDLS&to=BSB"},
    {"title": "Vande Bharat Chair Car", "subtitle": "Executive and chair-class coaches with ergonomic seating.", "image_url": "https://images.unsplash.com/photo-1533420613683-c245e813e64b?q=80&w=1600&auto=format&fit=crop", "click_url": "/search?from=NDLS&to=BSB"},
    {"title": "Vande Bharat Onboard Services", "subtitle": "Catering, Wi-Fi, infotainment and accessible travel for all.", "image_url": "https://images.unsplash.com/photo-1552633626-aa10bea622b5?q=80&w=1600&auto=format&fit=crop", "click_url": "/search?from=NDLS&to=BSB"},
    {"title": "Book Your Vande Bharat Seat", "subtitle": "Choose your preferred seat with live availability on the 3D coach map.", "image_url": "https://images.unsplash.com/photo-1534502848603-724577978e6e?q=80&w=1600&auto=format&fit=crop", "click_url": "/search?from=NDLS&to=BSB"},
]

MAX_JOURNEY_DATE = date(2027, 12, 31)
RUNNING_EVERY_DAY = "MON,TUE,WED,THU,FRI,SAT,SUN"


def get_db():
    db = getattr(g, "_database", None)
    if db is None:
        database_url = supabase_database_url()
        if database_url:
            connection = psycopg.connect(
                database_url,
                prepare_threshold=None,
                connect_timeout=10,
            )
            db = PostgresConnection(connection)
        elif os.environ.get("VERCEL"):
            raise DatabaseConfigurationError(
                "Configure SUPABASE_DATABASE_URL for Vercel."
            )
        else:
            db = sqlite3.connect(app.config["DATABASE"])
            db.row_factory = sqlite3.Row
        g._database = db
    return db


@app.teardown_appcontext
def close_connection(exception):
    db = getattr(g, "_database", None)
    if db is not None:
        db.close()


def init_db():
    with app.app_context():
        db = get_db()
        schema_name = "schema_postgres.sql" if supabase_database_url() else "schema.sql"
        schema = os.path.join(os.path.dirname(__file__), schema_name)
        if os.path.exists(schema):
            with open(schema, "r", encoding="utf-8") as f:
                db.executescript(f.read())
        if supabase_database_url():
            db.commit()
            return
        columns = {row["name"] for row in db.execute("PRAGMA table_info(seat_inventory)")}
        if "booking_id" not in columns:
            db.execute("ALTER TABLE seat_inventory ADD COLUMN booking_id INTEGER")
        if "held_until" not in columns:
            db.execute("ALTER TABLE seat_inventory ADD COLUMN held_until TIMESTAMP")
        passenger_columns = {row["name"] for row in db.execute("PRAGMA table_info(passengers)")}
        if "seat_id" not in passenger_columns:
            db.execute("ALTER TABLE passengers ADD COLUMN seat_id INTEGER")
        booking_columns = {row["name"] for row in db.execute("PRAGMA table_info(bookings)")}
        if "contact_email" not in booking_columns:
            db.execute("ALTER TABLE bookings ADD COLUMN contact_email VARCHAR(254)")
        if "email_status" not in booking_columns:
            db.execute("ALTER TABLE bookings ADD COLUMN email_status VARCHAR(24) DEFAULT 'NOT_CONFIGURED'")
        db.commit()


def seed_data():
    with app.app_context():
        db = get_db()
        cur = db.cursor()
        stations = [
            ("NDLS", "New Delhi", "Delhi", 28.6139, 77.2090),
            ("KNP", "Kanpur Central", "Uttar Pradesh", 26.4499, 80.3319),
            ("BSB", "Varanasi", "Uttar Pradesh", 25.3176, 82.9739),
            ("HWH", "Howrah", "West Bengal", 22.5855, 88.3355),
            ("MAS", "Chennai Central", "Tamil Nadu", 13.0827, 80.2707),
            ("BANG", "Bangalore City", "Karnataka", 12.9716, 77.5946),
            ("MMTS", "Mumbai Central", "Maharashtra", 18.9388, 72.8258),
            ("JP", "Jaipur", "Rajasthan", 26.9124, 75.7873),
            ("LKO", "Lucknow", "Uttar Pradesh", 26.8467, 80.9462),
            ("PNBE", "Patna", "Bihar", 25.5941, 85.1376),
            ("HYB", "Hyderabad", "Telangana", 17.3850, 78.4867),
            ("AGC", "Agra Cantt", "Uttar Pradesh", 27.1767, 78.0081),
            ("PRYJ", "Prayagraj Junction", "Uttar Pradesh", 25.4358, 81.8463),
            ("GAYA", "Gaya Junction", "Bihar", 24.7914, 85.0002),
            ("ST", "Surat", "Gujarat", 21.1702, 72.8311),
            ("ADI", "Ahmedabad Junction", "Gujarat", 23.0225, 72.5714),
            ("KPD", "Katpadi Junction", "Tamil Nadu", 12.9692, 79.1372),
            ("JTJ", "Jolarpettai Junction", "Tamil Nadu", 12.5703, 78.5732),
        ]
        cur.executemany(
            "INSERT OR IGNORE INTO stations (station_code, station_name, state_name, latitude, longitude) VALUES (?,?,?,?,?)",
            stations,
        )
        trains = [
            ("VB2001", "Vande Bharat Express", "VANDE_BHARAT", "NDLS", "BSB", 785, "MON,TUE,WED,THU,FRI,SAT,SUN"),
            ("VB2002", "Vande Bharat Express", "VANDE_BHARAT", "BSB", "NDLS", 785, "MON,TUE,WED,THU,FRI,SAT,SUN"),
            ("VB3001", "Vande Bharat Express", "VANDE_BHARAT", "NDLS", "HWH", 1445, "MON,TUE,WED,THU,FRI,SAT,SUN"),
            ("RAJ1001", "Rajdhani Express", "RAJDHANI", "NDLS", "HWH", 1445, "MON,WED,FRI,SUN"),
            ("SHAT1001", "Shatabdi Express", "SHATABDI", "NDLS", "JP", 305, "MON,TUE,WED,THU,FRI,SAT,SUN"),
            ("EXP5001", "Express Mail", "EXPRESS", "MMTS", "PNBE", 1690, "MON,TUE,WED,THU,FRI,SAT,SUN"),
            ("MAIL6001", "Mail Express", "MAIL", "MAS", "BANG", 359, "MON,TUE,WED,THU,FRI,SAT,SUN"),
            ("VB4001", "Vande Bharat Express", "VANDE_BHARAT", "NDLS", "LKO", 512, "MON,TUE,WED,THU,FRI,SAT,SUN"),
            ("VB4002", "Vande Bharat Express", "VANDE_BHARAT", "LKO", "NDLS", 512, "MON,TUE,WED,THU,FRI,SAT,SUN"),
            ("VB5001", "Vande Bharat Express", "VANDE_BHARAT", "NDLS", "PNBE", 1030, "MON,TUE,WED,THU,FRI,SAT,SUN"),
            ("VB5002", "Vande Bharat Express", "VANDE_BHARAT", "PNBE", "NDLS", 1030, "MON,TUE,WED,THU,FRI,SAT,SUN"),
            ("VB6001", "Vande Bharat Express", "VANDE_BHARAT", "MMTS", "ADI", 491, "MON,TUE,WED,THU,FRI,SAT,SUN"),
            ("VB6002", "Vande Bharat Express", "VANDE_BHARAT", "ADI", "MMTS", 491, "MON,TUE,WED,THU,FRI,SAT,SUN"),
            ("VB7001", "Vande Bharat Express", "VANDE_BHARAT", "MAS", "BANG", 362, "MON,TUE,WED,THU,FRI,SAT,SUN"),
            ("VB7002", "Vande Bharat Express", "VANDE_BHARAT", "BANG", "MAS", 362, "MON,TUE,WED,THU,FRI,SAT,SUN"),
        ]
        station_codes = [station[0] for station in stations]
        station_coordinates = {
            station[0]: (station[3], station[4])
            for station in stations
        }
        connector_plans = (
            ("DEMO9001", "Daily All-Stations Demo Connector 1", station_codes),
            ("DEMO9002", "Daily All-Stations Demo Connector 2", list(reversed(station_codes))),
        )
        connector_routes = {}
        connector_trains = []
        for connector_index, (train_number, train_name, route_codes) in enumerate(connector_plans):
            cumulative_distance = 0.0
            start_minute = (6 + connector_index * 12) * 60
            stops = []
            previous_code = None
            previous_departure_minute = start_minute
            for index, code in enumerate(route_codes):
                if previous_code is not None:
                    lat1, lon1 = station_coordinates[previous_code]
                    lat2, lon2 = station_coordinates[code]
                    lat1, lat2 = math.radians(lat1), math.radians(lat2)
                    delta_lat = lat2 - lat1
                    delta_lon = math.radians(lon2 - lon1)
                    haversine = (
                        math.sin(delta_lat / 2) ** 2
                        + math.cos(lat1) * math.cos(lat2)
                        * math.sin(delta_lon / 2) ** 2
                    )
                    cumulative_distance += 6371 * 2 * math.asin(
                        min(1, math.sqrt(haversine))
                    )
                    travel_minutes = max(30, round(
                        (cumulative_distance - previous_distance) / 80 * 60
                    ))
                    arrival_minute = previous_departure_minute + travel_minutes
                else:
                    arrival_minute = start_minute
                previous_distance = cumulative_distance
                arrival_time = (
                    f"{(arrival_minute % (24 * 60)) // 60:02d}:"
                    f"{arrival_minute % 60:02d}"
                    if index else None
                )
                departure_minute = (
                    arrival_minute + 10 if index else start_minute
                )
                departure_time = (
                    f"{(departure_minute % (24 * 60)) // 60:02d}:"
                    f"{departure_minute % 60:02d}"
                    if index < len(route_codes) - 1 else None
                )
                stops.append((
                    code,
                    arrival_time,
                    departure_time,
                    arrival_minute // (24 * 60) + 1,
                    round(cumulative_distance, 2),
                ))
                previous_departure_minute = departure_minute
                previous_code = code
            connector_trains.append((
                train_number,
                train_name,
                "EXPRESS",
                route_codes[0],
                route_codes[-1],
                round(cumulative_distance, 2),
                RUNNING_EVERY_DAY,
            ))
            connector_routes[train_number] = stops
        trains.extend(connector_trains)
        cur.executemany(
            "INSERT OR IGNORE INTO trains (train_number, train_name, train_type, origin_code, destination_code, overall_distance_km, running_days) VALUES (?,?,?,?,?,?,?)",
            trains,
        )
        routes = []
        route_data = {
            "VB2001": [("NDLS", None, "06:00", 1, 0), ("KNP", "09:30", "09:35", 1, 430), ("BSB", "13:30", None, 1, 785)],
            "VB2002": [("BSB", None, "15:00", 1, 0), ("KNP", "18:30", "18:35", 1, 355), ("NDLS", "22:00", None, 1, 785)],
            "VB3001": [("NDLS", None, "06:15", 1, 0), ("KNP", "09:30", "09:35", 1, 430), ("HWH", "13:30", None, 1, 1445)],
            "RAJ1001": [("NDLS", None, "16:55", 1, 0), ("HWH", "10:15", None, 2, 1445)],
            "SHAT1001": [("NDLS", None, "06:00", 1, 0), ("JP", "10:30", None, 1, 305)],
            "EXP5001": [("MMTS", None, "08:00", 1, 0), ("PNBE", "22:00", None, 1, 1690)],
            "MAIL6001": [("MAS", None, "20:00", 1, 0), ("BANG", "02:00", None, 2, 359)],
            "VB4001": [("NDLS", None, "14:30", 1, 0), ("AGC", "16:05", "16:10", 1, 188), ("KNP", "18:25", "18:30", 1, 430), ("LKO", "20:10", None, 1, 512)],
            "VB4002": [("LKO", None, "06:00", 1, 0), ("KNP", "07:40", "07:45", 1, 82), ("AGC", "10:00", "10:05", 1, 324), ("NDLS", "11:40", None, 1, 512)],
            "VB5001": [("NDLS", None, "05:25", 1, 0), ("KNP", "08:55", "09:00", 1, 430), ("PRYJ", "10:45", "10:50", 1, 635), ("BSB", "12:55", "13:00", 1, 785), ("GAYA", "15:50", "15:55", 1, 960), ("PNBE", "18:20", None, 1, 1030)],
            "VB5002": [("PNBE", None, "06:00", 1, 0), ("GAYA", "07:30", "07:35", 1, 110), ("BSB", "10:25", "10:30", 1, 245), ("PRYJ", "12:30", "12:35", 1, 395), ("KNP", "16:00", "16:05", 1, 600), ("NDLS", "20:00", None, 1, 1030)],
            "VB6001": [("MMTS", None, "07:10", 1, 0), ("ST", "09:55", "10:00", 1, 263), ("ADI", "12:00", None, 1, 491)],
            "VB6002": [("ADI", None, "15:00", 1, 0), ("ST", "17:00", "17:05", 1, 228), ("MMTS", "19:50", None, 1, 491)],
            "VB7001": [("MAS", None, "06:15", 1, 0), ("KPD", "08:10", "08:15", 1, 130), ("JTJ", "09:25", "09:30", 1, 214), ("BANG", "11:20", None, 1, 362)],
            "VB7002": [("BANG", None, "15:30", 1, 0), ("JTJ", "17:20", "17:25", 1, 148), ("KPD", "18:35", "18:40", 1, 232), ("MAS", "20:30", None, 1, 362)],
        }
        route_data.update(connector_routes)
        for tn, stops in route_data.items():
            for sequence_number, (code, arr, dep, day, dist) in enumerate(stops, start=1):
                existing_route = cur.execute(
                    "SELECT id FROM train_routes WHERE train_number = ? AND station_code = ? ORDER BY id LIMIT 1",
                    (tn, code),
                ).fetchone()
                if existing_route:
                    cur.execute(
                        """UPDATE train_routes
                           SET sequence_number = ?, arrival_time = ?, departure_time = ?,
                               journey_day = ?, distance_from_origin_km = ?
                           WHERE id = ?""",
                        (sequence_number, arr, dep, day, dist, existing_route["id"]),
                    )
                else:
                    routes.append((tn, sequence_number, code, arr, dep, day, dist))
        cur.executemany(
            "INSERT INTO train_routes (train_number, sequence_number, station_code, arrival_time, departure_time, journey_day, distance_from_origin_km) VALUES (?,?,?,?,?,?,?)",
            routes,
        )
        for train_type, travel_class, base, minimum in FARE_RULES:
            cur.execute(
                "INSERT OR IGNORE INTO fare_rules (train_type, travel_class, base_fare_per_km, minimum_fare) VALUES (?,?,?,?)",
                (train_type, travel_class, base, minimum),
            )
        for ad in ADS:
            cur.execute(
                "INSERT OR IGNORE INTO ads (title, subtitle, image_url, click_url, display_order, is_active, start_date, end_date) VALUES (?,?,?,?,?,1,date('now'),date('now','+1 year'))",
                (ad["title"], ad["subtitle"], ad["image_url"], ad["click_url"], ADS.index(ad) + 1),
            )
        db.commit()
        seed_coaches_and_seats(db)


def seed_coaches_and_seats(db):
    cur = db.cursor()
    cur.execute("SELECT train_number, train_type FROM trains")
    train_rows = cur.fetchall()
    for tn, ttype in train_rows:
        for plan in COACH_PLANS:
            if plan["train_type"] != ttype:
                continue
            cur.execute(
                "SELECT coach_id FROM coaches WHERE train_number = ? AND coach_code = ?",
                (tn, plan["coach_code"]),
            )
            if cur.fetchone():
                continue
            cur.execute(
                "INSERT INTO coaches (train_number, coach_code, coach_type, travel_class, seat_count, layout_pattern) VALUES (?,?,?,?,?,?)",
                (tn, plan["coach_code"], plan["travel_class"], plan["travel_class"], plan["seat_count"], plan["layout"]),
            )
            coach_id = cur.lastrowid
            columns_per_row = {"2-2": 4, "3-2": 5, "3-3": 6}.get(plan["layout"], 4)
            seat_number = 0
            row_pos = 1
            for i in range(plan["seat_count"]):
                seat_number += 1
                if seat_number > columns_per_row:
                    seat_number = 1
                    row_pos += 1
                col_pos = seat_number
                berth = berth_for(plan["travel_class"], col_pos, columns_per_row, row_pos)
                position = berth_position_for(berth)
                sn = f"{plan['coach_code']}{i+1:02d}"
                cur.execute(
                    "INSERT INTO seats (coach_id, seat_number, berth_type, berth_position, seat_status, row_position, column_position) VALUES (?,?,?,?,'AVAILABLE',?,?)",
                    (coach_id, sn, berth, position, row_pos, col_pos),
                )
    db.commit()


def initialize_database():
    database_url = supabase_database_url()
    if os.environ.get("VERCEL") and not database_url:
        raise DatabaseConfigurationError(
            "Configure SUPABASE_DATABASE_URL for Vercel."
        )
    database_key = database_url or os.path.abspath(app.config["DATABASE"])
    if database_key in _initialized_databases:
        return
    with _database_initialization_lock:
        if database_key in _initialized_databases:
            return
        if database_url:
            _initialized_databases.add(database_key)
            return
        init_db()
        seed_data()
        _initialized_databases.add(database_key)


@app.before_request
def ensure_database_initialized():
    if os.environ.get("VERCEL") or supabase_database_url():
        initialize_database()
        database_key = (
            supabase_database_url()
            or os.path.abspath(app.config["DATABASE"])
        )
        if database_key not in _verified_schedule_databases:
            if not query_db("SELECT 1 FROM stations LIMIT 1", one=True):
                raise DatabaseConfigurationError(
                    "The Supabase database has no schedule data. Run setup_supabase.py before using the app."
                )
            _verified_schedule_databases.add(database_key)


@app.before_request
def require_passenger_account():
    if request.endpoint in {"account", "static"} or session.get("user_id"):
        return None
    return redirect(url_for("account"))


@app.errorhandler(DatabaseConfigurationError)
def handle_database_configuration_error(error):
    logger.error("Database configuration error: %s", error)
    if request.path.startswith("/api/"):
        return jsonify({"error": "Booking service is not configured. Please try again later."}), 503
    return "Booking service is not configured. Please try again later.", 503


def berth_for(travel_class, col, columns_per_row, row):
    upper = (travel_class or "DEMO").upper()
    if upper in ("SL", "3A", "2A", "1A"):
        mod = col % 5
        if mod in (1, 2):
            return "LOWER"
        if mod in (3, 4):
            return "MIDDLE"
        return "UPPER"
    if upper in ("CC", "EC", "2S"):
        return "WINDOW" if col % 2 == 1 else "AISLE"
    return "AVAILABLE"


def berth_position_for(berth):
    if berth in ("LOWER", "MIDDLE", "UPPER", "SIDE_LOWER", "SIDE_UPPER"):
        return berth
    return "AVAILABLE"


def generate_pnr(length=10):
    chars = string.ascii_uppercase + string.digits
    chars = chars.replace("O", "").replace("0", "").replace("I", "").replace("1", "")
    return "".join(secrets.choice(chars) for _ in range(length))


def query_db(query, args=(), one=False):
    cur = get_db().execute(query, args)
    rv = cur.fetchall()
    cur.close()
    return (rv[0] if rv else None) if one else rv


@app.route("/")
def home():
    ads_rows = query_db("SELECT * FROM ads WHERE is_active = 1 AND (start_date IS NULL OR start_date <= date('now')) AND (end_date IS NULL OR end_date >= date('now')) ORDER BY display_order ASC, id ASC")
    ads = [dict(r) for r in ads_rows]
    stations = [dict(r) for r in query_db("SELECT station_code, station_name, state_name FROM stations ORDER BY station_name")]
    return render_template(
        "home.html",
        ads=ads,
        stations=stations,
        today=date.today().isoformat(),
        latest_journey_date=MAX_JOURNEY_DATE.isoformat(),
    )


def resolve_station_code(value):
    normalized = (value or "").strip()
    if not normalized:
        return ""
    station = query_db(
        "SELECT station_code FROM stations WHERE station_code = ? COLLATE NOCASE OR station_name = ? COLLATE NOCASE",
        (normalized, normalized),
        one=True,
    )
    return station["station_code"] if station else normalized.upper()


@app.route("/search", methods=["GET", "POST"])
def search():
    if request.method == "POST":
        params = {"from": request.form.get("from"), "to": request.form.get("to"), "date": request.form.get("date")}
        return redirect(url_for("search", **params))
    from_code = resolve_station_code(request.args.get("from"))
    to_code = resolve_station_code(request.args.get("to"))
    today = date.today()
    journey_date = request.args.get("date") or today.isoformat()
    trains = []
    try:
        parsed_journey_date = date.fromisoformat(journey_date)
        running_day = parsed_journey_date.strftime("%a").upper()
    except ValueError:
        parsed_journey_date = None
        running_day = None
    date_error = None
    if parsed_journey_date and not today <= parsed_journey_date <= MAX_JOURNEY_DATE:
        date_error = (
            f"Choose a journey date from today through {MAX_JOURNEY_DATE.isoformat()}."
        )
    if (
        from_code and to_code and from_code != to_code and running_day
        and not date_error
    ):
        trains = query_db(
            """SELECT t.train_number, t.train_name, t.train_type,
                   br.departure_time, dr.arrival_time,
                   (dr.journey_day - br.journey_day + 1) AS journey_days,
                   (dr.distance_from_origin_km - br.distance_from_origin_km) AS segment_distance
            FROM trains t
            JOIN train_routes br ON br.train_number = t.train_number AND br.station_code = ?
            JOIN train_routes dr ON dr.train_number = t.train_number AND dr.station_code = ? AND dr.sequence_number > br.sequence_number
            WHERE instr(t.running_days, ?) > 0
            ORDER BY br.departure_time""",
            (from_code, to_code, running_day),
        )
    return render_template(
        "search.html",
        trains=[dict(t) for t in trains],
        from_code=from_code,
        to_code=to_code,
        journey_date=journey_date,
        date_error=date_error,
    )


@app.route("/api/seats/<train_number>")
def api_seats(train_number):
    travel_class = request.args.get("class", "")
    from_code = request.args.get("from", "").upper()
    to_code = request.args.get("to", "").upper()
    journey_date = request.args.get("date") or date.today().isoformat()
    if not travel_class or not from_code or not to_code:
        return jsonify({"classes": [], "seats": []})
    classes = [r[0] for r in query_db("SELECT DISTINCT travel_class FROM coaches WHERE train_number = ? ORDER BY travel_class", (train_number,))]
    seats = query_db(
        """SELECT s.seat_id, c.coach_code, s.seat_number, s.berth_type, s.berth_position,
                  s.row_position, s.column_position,
                  COALESCE((
                      SELECT CASE
                          WHEN i.seat_status = 'PENDING_PAYMENT' AND i.held_until <= CURRENT_TIMESTAMP THEN 'AVAILABLE'
                          WHEN i.seat_status = 'PENDING_PAYMENT' THEN 'HELD'
                          ELSE i.seat_status
                      END
                      FROM seat_inventory i
                      WHERE i.seat_id = s.seat_id AND i.journey_date = ?
                      ORDER BY CASE WHEN i.seat_status = 'BOOKED' THEN 1 WHEN i.seat_status = 'PENDING_PAYMENT' THEN 2 WHEN i.seat_status = 'WAITLIST' THEN 3 ELSE 4 END, i.id DESC LIMIT 1
                  ), 'AVAILABLE') AS seat_status
            FROM seats s JOIN coaches c ON c.coach_id = s.coach_id
            WHERE c.train_number = ? AND c.travel_class = ?
            ORDER BY c.coach_code, s.row_position, s.column_position""",
        (journey_date, train_number, travel_class),
    )
    return jsonify({"classes": classes, "seats": [dict(s) for s in seats]})


@app.route("/seat-map/<train_number>")
def seat_map(train_number):
    travel_class = request.args.get("class", "CC")
    from_code = request.args.get("from", "NDLS")
    to_code = request.args.get("to", "BSB")
    journey_date = request.args.get("date") or date.today().isoformat()
    train = query_db("SELECT * FROM trains WHERE train_number = ?", (train_number,), one=True)
    if not train:
        return "Train not found", 404
    return render_template(
        "seat_map.html",
        train=dict(train),
        travel_class=travel_class,
        from_code=from_code,
        to_code=to_code,
        journey_date=journey_date,
        contact_email=session.get("user_email", ""),
    )


@app.route("/route/<train_number>")
def route(train_number):
    train = query_db("SELECT * FROM trains WHERE train_number = ?", (train_number,), one=True)
    if not train:
        return "Train not found", 404
    stops = query_db(
        """SELECT r.sequence_number, s.station_code, s.station_name, s.state_name,
                  s.latitude, s.longitude,
                  r.arrival_time, r.departure_time, r.journey_day, r.distance_from_origin_km
            FROM train_routes r
            JOIN stations s ON s.station_code = r.station_code
            WHERE r.train_number = ?
            ORDER BY r.sequence_number""",
        (train_number,),
    )
    stops = [dict(stop) for stop in stops]
    route_points = build_route_points(stops)
    from_code = request.args.get("from", "").upper()
    to_code = request.args.get("to", "").upper()
    route_codes = [point["station_code"] for point in route_points]
    if from_code in route_codes and to_code in route_codes:
        start = route_codes.index(from_code)
        end = route_codes.index(to_code)
        active_route_points = route_points[start:end + 1] if end >= start else []
    else:
        active_route_points = []
    return render_template(
        "route.html",
        train=dict(train),
        stops=stops,
        route_points=route_points,
        active_route_points=active_route_points,
        from_code=from_code,
        to_code=to_code,
        journey_date=request.args.get("date", ""),
    )


def build_route_points(stops):
    located_stops = [stop for stop in stops if stop["latitude"] is not None and stop["longitude"] is not None]
    if not located_stops:
        return []
    average_latitude = sum(stop["latitude"] for stop in located_stops) / len(located_stops)
    projected = [
        (stop, stop["longitude"] * math.cos(math.radians(average_latitude)))
        for stop in located_stops
    ]
    x_values = [point[1] for point in projected]
    y_values = [stop["latitude"] for stop, _ in projected]
    x_span = max(max(x_values) - min(x_values), 0.000001)
    y_span = max(max(y_values) - min(y_values), 0.000001)
    scale = min(680 / x_span, 280 / y_span)
    map_width = x_span * scale
    map_height = y_span * scale
    return [
        {
            **stop,
            "x": round(60 + (680 - map_width) / 2 + (x - min(x_values)) * scale, 1),
            "y": round(330 - (280 - map_height) / 2 - (stop["latitude"] - min(y_values)) * scale, 1),
        }
        for stop, x in projected
    ]


@app.route("/api/book", methods=["POST"])
def api_book():
    data = request.get_json(force=True)
    train_number = data.get("train_number")
    journey_date = data.get("journey_date")
    boarding_code = data.get("boarding_code")
    destination_code = data.get("destination_code")
    travel_class = data.get("travel_class")
    seat_ids = data.get("seat_ids", [])
    passengers = data.get("passengers", [])
    contact_email = str(data.get("contact_email") or session.get("user_email") or "").strip().lower()
    if not all([train_number, journey_date, boarding_code, destination_code, travel_class, seat_ids, passengers]):
        return jsonify({"error": "Missing required fields"}), 400
    if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", contact_email) or len(contact_email) > 254:
        return jsonify({"error": "Enter a valid contact email for the booking confirmation"}), 400
    if not isinstance(seat_ids, list) or not isinstance(passengers, list):
        return jsonify({"error": "Seat and passenger selections must be lists"}), 400
    try:
        journey_date = date.fromisoformat(journey_date).isoformat()
        seat_ids = [int(seat_id) for seat_id in seat_ids]
    except (TypeError, ValueError):
        return jsonify({"error": "Enter a valid journey date and seat selection"}), 400
    parsed_journey_date = date.fromisoformat(journey_date)
    if not date.today() <= parsed_journey_date <= MAX_JOURNEY_DATE:
        return jsonify({
            "error": (
                "Choose a journey date from today through "
                f"{MAX_JOURNEY_DATE.isoformat()}."
            )
        }), 400
    if len(seat_ids) != len(passengers) or len(seat_ids) > 6:
        return jsonify({"error": "Choose one seat per passenger, up to six passengers"}), 400
    if any(seat_id <= 0 for seat_id in seat_ids) or len(set(seat_ids)) != len(seat_ids):
        return jsonify({"error": "Choose a different seat for each passenger"}), 400
    if any(not isinstance(passenger, dict) for passenger in passengers):
        return jsonify({"error": "Passenger details must be valid objects"}), 400
    for passenger in passengers:
        name = str(passenger.get("full_name", "")).strip()
        try:
            age = int(passenger.get("age"))
        except (TypeError, ValueError):
            return jsonify({"error": "Enter a valid name and age for each passenger"}), 400
        if not name or len(name) > 140 or not 1 <= age <= 120:
            return jsonify({"error": "Enter a valid name and age for each passenger"}), 400
        passenger["full_name"] = name
        passenger["age"] = age
    db = get_db()
    cur = db.cursor()
    try:
        cur.execute("BEGIN IMMEDIATE")
        cur.execute(
            "DELETE FROM seat_inventory WHERE journey_date = ? AND seat_status = 'PENDING_PAYMENT' AND held_until <= CURRENT_TIMESTAMP",
            (journey_date,),
        )
        train = query_db("SELECT train_type FROM trains WHERE train_number = ?", (train_number,), one=True)
        if not train:
            db.rollback()
            return jsonify({"error": "Train not found"}), 404
        boarding = query_db(
            "SELECT sequence_number, distance_from_origin_km FROM train_routes WHERE train_number = ? AND station_code = ?",
            (train_number, boarding_code),
            one=True,
        )
        destination = query_db(
            "SELECT sequence_number, distance_from_origin_km FROM train_routes WHERE train_number = ? AND station_code = ?",
            (train_number, destination_code),
            one=True,
        )
        if not boarding or not destination or destination["sequence_number"] <= boarding["sequence_number"]:
            db.rollback()
            return jsonify({"error": "Invalid journey stations for this train"}), 400
        placeholders = ",".join("?" for _ in seat_ids)
        valid_seats = query_db(
            f"""SELECT s.seat_id FROM seats s
                JOIN coaches c ON c.coach_id = s.coach_id
                WHERE c.train_number = ? AND c.travel_class = ? AND s.seat_id IN ({placeholders})""",
            (train_number, travel_class, *seat_ids),
        )
        if len(valid_seats) != len(seat_ids):
            db.rollback()
            return jsonify({"error": "Selected seats do not match this train and class"}), 400
        if is_postgres_database():
            cur.execute(
                f"SELECT seat_id FROM seats WHERE seat_id IN ({placeholders}) "
                "ORDER BY seat_id FOR UPDATE",
                tuple(seat_ids),
            )
            cur.fetchall()
        for sid in seat_ids:
            row = query_db(
                """SELECT i.id FROM seat_inventory i
                   WHERE i.seat_id = ? AND i.journey_date = ?
                     AND (i.seat_status = 'BOOKED'
                          OR (i.seat_status = 'PENDING_PAYMENT' AND i.held_until > CURRENT_TIMESTAMP))
                   LIMIT 1""",
                (sid, journey_date),
            )
            if row:
                db.rollback()
                return jsonify({"error": "A selected seat is already booked"}), 409
        fare = query_db(
            "SELECT base_fare_per_km, minimum_fare FROM fare_rules WHERE train_type = ? AND travel_class = ?",
            (train["train_type"], travel_class),
            one=True,
        )
        rate = fare[0] if fare else 0.5
        minimum = fare[1] if fare else 50.0
        distance = destination["distance_from_origin_km"] - boarding["distance_from_origin_km"]
        total = max(rate * distance, minimum) * len(passengers)
        total = round(total, 2)
        pnr = generate_pnr()
        cur.execute(
            """INSERT INTO bookings
               (pnr, train_number, journey_date, boarding_code, destination_code,
                booking_status, total_fare, contact_email, email_status)
               VALUES (?,?,?,?,?,'PENDING',?,?,'NOT_CONFIGURED') RETURNING id""",
            (pnr, train_number, journey_date, boarding_code, destination_code, total, contact_email),
        )
        booking_id = cur.fetchone()["id"]
        user_id = session.get("user_id")
        if user_id:
            cur.execute(
                "INSERT INTO account_bookings (account_id, booking_id) VALUES (?,?)",
                (user_id, booking_id),
            )
        for sid, pax in zip(seat_ids, passengers):
            cur.execute(
                """INSERT INTO passengers
                   (booking_id, seat_id, full_name, age, gender, berth_preference, reservation_status)
                   VALUES (?,?,?,?,?,?,'PENDING')""",
                (booking_id, sid, pax["full_name"], pax["age"], pax.get("gender", "U"), pax.get("berth_preference", "")),
            )
            cur.execute(
                """INSERT INTO seat_inventory
                   (seat_id, journey_date, seat_status, booking_id, held_until)
                   VALUES (?,?,'PENDING_PAYMENT',?,datetime('now','+15 minutes'))""",
                (sid, journey_date, booking_id),
            )
        db.commit()
        return jsonify({"pnr": pnr, "total_fare": total, "passenger_count": len(passengers)})
    except Exception as e:
        db.rollback()
        return jsonify({"error": str(e)}), 500


@app.route("/pnr", defaults={"pnr": None})
@app.route("/pnr/<pnr>")
def pnr_status(pnr):
    lookup_pnr = (pnr or request.args.get("pnr", "")).strip().upper()
    error = None
    booking = None
    passengers = []
    train = None
    if lookup_pnr:
        if not re.fullmatch(r"[A-HJ-NP-Z2-9]{10}", lookup_pnr):
            error = "Enter the 10-character PNR shown on your booking confirmation."
        else:
            booking = query_db(
                "SELECT * FROM bookings WHERE UPPER(TRIM(pnr)) = ?",
                (lookup_pnr,),
                one=True,
            )
            if not booking:
                error = f"Booking not found for PNR {lookup_pnr}. Check the code and try again."
            else:
                booking = dict(booking)
                passengers = [
                    dict(p) for p in query_db(
                        """SELECT p.*, c.coach_code, s.seat_number, s.berth_type
                           FROM passengers p
                           LEFT JOIN seats s ON s.seat_id = p.seat_id
                           LEFT JOIN coaches c ON c.coach_id = s.coach_id
                           WHERE p.booking_id = ? ORDER BY p.id""",
                        (booking["id"],),
                    )
                ]
                train_row = query_db(
                    "SELECT * FROM trains WHERE train_number = ?",
                    (booking["train_number"],),
                    one=True,
                )
                train = dict(train_row) if train_row else None
    else:
        _ensure_csrf_token()
    return render_template(
        "pnr.html",
        booking=booking,
        passengers=passengers,
        train=train,
        error=error,
        lookup_pnr=lookup_pnr,
    )


def _process_payment(pnr, method, success):
    normalized_pnr = (pnr or "").strip().upper()
    normalized_method = (method or "").strip().upper()
    if not re.fullmatch(r"[A-Z2-9]{10}", normalized_pnr):
        return {"error": "Enter a valid PNR."}, 400
    if normalized_method not in {"UPI", "CARD", "NET_BANKING"}:
        return {"error": "Choose a supported simulated payment method."}, 400

    db = get_db()
    cur = db.cursor()
    try:
        cur.execute("BEGIN IMMEDIATE")
        booking = query_db(
            "SELECT id, total_fare, booking_status FROM bookings WHERE pnr = ?"
            + (" FOR UPDATE" if is_postgres_database() else ""),
            (normalized_pnr,),
            one=True,
        )
        if not booking:
            db.rollback()
            return {"error": "No booking was found for this PNR."}, 404
        if booking["booking_status"] != "PENDING":
            db.rollback()
            return {"error": "This booking is not awaiting simulated payment."}, 409

        passenger_count = query_db(
            "SELECT COUNT(*) FROM passengers WHERE booking_id = ?",
            (booking["id"],),
            one=True,
        )[0]
        active_holds = query_db(
            """SELECT COUNT(*) FROM seat_inventory
               WHERE booking_id = ? AND seat_status = 'PENDING_PAYMENT'
                 AND held_until > CURRENT_TIMESTAMP""",
            (booking["id"],),
            one=True,
        )[0]
        if passenger_count == 0 or active_holds != passenger_count:
            cur.execute("UPDATE bookings SET booking_status = 'CANCELLED' WHERE id = ?", (booking["id"],))
            cur.execute("UPDATE passengers SET reservation_status = 'CANCELLED' WHERE booking_id = ?", (booking["id"],))
            cur.execute("DELETE FROM seat_inventory WHERE booking_id = ?", (booking["id"],))
            db.commit()
            return {"pnr": normalized_pnr, "booking_status": "CANCELLED"}, 409

        reference = str(uuid.uuid4())
        cur.execute(
            """INSERT INTO payments
               (booking_id, transaction_reference, payment_method, amount, payment_status)
               VALUES (?,?,?,?,?)""",
            (
                booking["id"],
                reference,
                normalized_method,
                booking["total_fare"],
                "SIMULATED_SUCCESS" if success else "SIMULATED_FAILURE",
            ),
        )
        if success:
            cur.execute("UPDATE bookings SET booking_status = 'CONFIRMED' WHERE id = ?", (booking["id"],))
            cur.execute("UPDATE passengers SET reservation_status = 'CONFIRMED' WHERE booking_id = ?", (booking["id"],))
            cur.execute(
                """UPDATE seat_inventory SET seat_status = 'BOOKED', held_until = NULL
                   WHERE booking_id = ?""",
                (booking["id"],),
            )
        else:
            cur.execute("UPDATE bookings SET booking_status = 'CANCELLED' WHERE id = ?", (booking["id"],))
            cur.execute("UPDATE passengers SET reservation_status = 'CANCELLED' WHERE booking_id = ?", (booking["id"],))
            cur.execute("DELETE FROM seat_inventory WHERE booking_id = ?", (booking["id"],))
        db.commit()
        return {
            "pnr": normalized_pnr,
            "transaction_reference": reference,
            "booking_status": "CONFIRMED" if success else "CANCELLED",
            "amount": booking["total_fare"],
        }, 200
    except Exception:
        db.rollback()
        raise


def _send_confirmation_email(pnr):
    booking = query_db(
        """SELECT b.*, t.train_name, origin.station_name AS boarding_name,
                  destination.station_name AS destination_name,
                  board_route.departure_time, destination_route.arrival_time
           FROM bookings b
           JOIN trains t ON t.train_number = b.train_number
           JOIN stations origin ON origin.station_code = b.boarding_code
           JOIN stations destination ON destination.station_code = b.destination_code
           LEFT JOIN train_routes board_route
             ON board_route.train_number = b.train_number AND board_route.station_code = b.boarding_code
           LEFT JOIN train_routes destination_route
             ON destination_route.train_number = b.train_number AND destination_route.station_code = b.destination_code
           WHERE b.pnr = ?""",
        (pnr,),
        one=True,
    )
    if not booking or not booking["contact_email"]:
        status = "NOT_CONFIGURED"
    else:
        server = os.environ.get("MAIL_SERVER", "").strip()
        sender = (os.environ.get("MAIL_DEFAULT_SENDER") or os.environ.get("MAIL_USERNAME") or "").strip()
        username = os.environ.get("MAIL_USERNAME", "").strip()
        password = os.environ.get("MAIL_PASSWORD", "")
        if not server or not sender:
            status = "NOT_CONFIGURED"
        else:
            passengers = query_db(
                """SELECT p.full_name, p.age, p.gender, p.berth_preference,
                          c.coach_code, s.seat_number, s.berth_type
                   FROM passengers p LEFT JOIN seats s ON s.seat_id = p.seat_id
                   LEFT JOIN coaches c ON c.coach_id = s.coach_id
                   WHERE p.booking_id = ? ORDER BY p.id""",
                (booking["id"],),
            )
            text_passengers = "\n".join(
                f"- {p['full_name']}, age {p['age']}, {p['gender']}: "
                f"{p['coach_code'] or 'Coach pending'} / {p['seat_number'] or 'Seat pending'}"
                f"{' · ' + p['berth_type'] if p['berth_type'] else ''}"
                for p in passengers
            )
            html_rows = "".join(
                "<tr>"
                f"<td>{html.escape(str(p['full_name']))}</td>"
                f"<td>{html.escape(str(p['age']))}</td>"
                f"<td>{html.escape(str(p['gender']))}</td>"
                f"<td>{html.escape(str(p['coach_code'] or 'Pending'))} / "
                f"{html.escape(str(p['seat_number'] or 'Pending'))}</td>"
                f"<td>{html.escape(str(p['berth_type'] or '—'))}</td>"
                "</tr>"
                for p in passengers
            )
            route = (
                f"{booking['boarding_name']} ({booking['boarding_code']}) to "
                f"{booking['destination_name']} ({booking['destination_code']})"
            )
            plain_text = (
                "VANDE BARATH · BOOKING CONFIRMED\n"
                "DEMO RESERVATION — NOT VALID FOR TRAVEL\n\n"
                f"PNR: {booking['pnr']}\n"
                f"Train: {booking['train_name']} ({booking['train_number']})\n"
                f"Route: {route}\n"
                f"Departure: {booking['departure_time'] or 'As scheduled'} · "
                f"Arrival: {booking['arrival_time'] or 'As scheduled'}\n"
                f"Journey date: {booking['journey_date']}\n"
                f"Total fare: INR {booking['total_fare']}\n\n"
                f"Passengers and seats:\n{text_passengers}\n\n"
                "This is a simulated booking confirmation, not a valid rail ticket."
            )
            html_body = (
                "<html><body style='margin:0;background:#f4f7f9;font-family:Arial,sans-serif;color:#19344b'>"
                "<div style='max-width:680px;margin:24px auto;background:#fff;border:1px solid #dfe7ec;border-radius:14px;overflow:hidden'>"
                "<div style='padding:24px 30px;background:#102b46;color:#fff'>"
                "<div style='font-size:12px;letter-spacing:2px'>VANDE BARATH</div>"
                "<h1 style='margin:12px 0 4px;font-size:24px'>Booking confirmed</h1>"
                "<div style='font-size:12px;color:#d9e7ef'>DEMO RESERVATION · NOT VALID FOR TRAVEL</div></div>"
                "<div style='padding:24px 30px'>"
                f"<p style='font-size:13px'><b>PNR</b> {html.escape(str(booking['pnr']))}</p>"
                f"<p style='font-size:13px'><b>Train</b> {html.escape(str(booking['train_name']))} "
                f"({html.escape(str(booking['train_number']))})</p>"
                f"<p style='font-size:13px'><b>Route</b> {html.escape(route)}</p>"
                f"<p style='font-size:13px'><b>Departure / arrival</b> "
                f"{html.escape(str(booking['departure_time'] or 'As scheduled'))} / "
                f"{html.escape(str(booking['arrival_time'] or 'As scheduled'))}</p>"
                f"<p style='font-size:13px'><b>Journey date</b> {html.escape(str(booking['journey_date']))} "
                f"&nbsp; <b>Total fare</b> INR {html.escape(str(booking['total_fare']))}</p>"
                "<h2 style='font-size:16px;margin-top:24px'>Passenger and seat details</h2>"
                "<table style='width:100%;border-collapse:collapse;font-size:12px'>"
                "<thead><tr style='background:#edf3f6;text-align:left'>"
                "<th style='padding:9px'>Name</th><th style='padding:9px'>Age</th>"
                "<th style='padding:9px'>Gender</th><th style='padding:9px'>Coach / seat</th>"
                "<th style='padding:9px'>Berth</th></tr></thead>"
                f"<tbody>{html_rows}</tbody></table>"
                "<p style='margin-top:24px;padding:12px;background:#fff6e9;color:#754c26;font-size:11px'>"
                "This confirmation is for a simulated reservation and is not valid for travel.</p>"
                "<p style='font-size:12px;color:#687b8d'>Thank you for choosing Vande Barath.</p>"
                "</div></div></body></html>"
            )
            message = EmailMessage()
            message["Subject"] = f"Booking confirmed · Vande Barath · PNR {booking['pnr']}"
            message["From"] = sender
            message["To"] = booking["contact_email"]
            message.set_content(plain_text)
            message.add_alternative(html_body, subtype="html")

            try:
                port = int(os.environ.get("MAIL_PORT", "587"))
                use_tls = os.environ.get("MAIL_USE_TLS", "true").strip().lower() not in {"0", "false", "no"}
                if bool(username) != bool(password):
                    raise ValueError("Both MAIL_USERNAME and MAIL_PASSWORD are required for SMTP authentication.")
                with smtplib.SMTP(server, port, timeout=15) as smtp:
                    if use_tls:
                        smtp.starttls(context=ssl.create_default_context())
                    if username:
                        smtp.login(username, password)
                    smtp.send_message(message)
                status = "SENT"
            except (OSError, smtplib.SMTPException, ValueError):
                logger.exception("Could not send booking confirmation email.")
                status = "FAILED"

    if booking:
        get_db().execute("UPDATE bookings SET email_status = ? WHERE id = ?", (status, booking["id"]))
        get_db().commit()
    return status


@app.route("/api/payments", methods=["POST"])
def api_payment():
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("success"), bool):
        return jsonify({"error": "Choose a simulated payment outcome."}), 400
    result, status = _process_payment(data.get("pnr"), data.get("method"), data["success"])
    if status == 200 and result["booking_status"] == "CONFIRMED":
        result["email_status"] = _send_confirmation_email(result["pnr"])
    return jsonify(result), status


@app.route("/payment/<pnr>", methods=["GET", "POST"])
def payment_page(pnr):
    booking = query_db(
        """SELECT b.*, t.train_name FROM bookings b
           JOIN trains t ON t.train_number = b.train_number WHERE b.pnr = ?""",
        (pnr.strip().upper(),),
        one=True,
    )
    if not booking:
        return render_template("payment.html", booking=None, error="Booking not found."), 404
    booking = dict(booking)
    if request.method == "POST":
        if not _valid_csrf_token():
            return render_template("payment.html", booking=booking, error="Refresh the page and try again."), 400
        outcome = request.form.get("success")
        if outcome not in {"true", "false"}:
            return render_template("payment.html", booking=booking, error="Choose a payment outcome."), 400
        result, status = _process_payment(pnr, request.form.get("method"), outcome == "true")
        if status == 200 and result["booking_status"] == "CONFIRMED":
            email_status = _send_confirmation_email(result["pnr"])
            if email_status == "SENT":
                flash("A confirmation email has been sent to your booking email address.", "booking_email")
            elif email_status == "NOT_CONFIGURED":
                flash("Email delivery is not configured. You can still download the demo ticket.", "booking_email")
            else:
                flash("Email delivery failed. You can still download the demo ticket.", "booking_email")
            return redirect(url_for("pnr_status", pnr=pnr))
        if status == 200 or status == 409:
            return redirect(url_for("pnr_status", pnr=pnr))
        return render_template("payment.html", booking=booking, error=result["error"]), status
    if booking["booking_status"] != "PENDING":
        return redirect(url_for("pnr_status", pnr=pnr))
    _ensure_csrf_token()
    return render_template("payment.html", booking=booking)


def _ensure_csrf_token():
    session.setdefault("csrf_token", secrets.token_urlsafe(32))
    return session["csrf_token"]


def _valid_csrf_token():
    submitted = request.form.get("csrf_token", "")
    expected = session.get("csrf_token", "")
    return bool(expected) and secrets.compare_digest(submitted, expected)


@app.context_processor
def inject_csrf_token():
    return {"csrf_token": _ensure_csrf_token()}


@app.route("/account", methods=["GET", "POST"])
def account():
    if request.method == "GET":
        if session.get("user_id"):
            return redirect(url_for("dashboard"))
        _ensure_csrf_token()
        return render_template("account.html", show_register=True)

    if not _valid_csrf_token():
        return render_template("account.html", error="Refresh the page and try again."), 400
    action = request.form.get("action")
    if action == "logout":
        session.clear()
        return redirect(url_for("account"))

    if action == "register":
        name = request.form.get("full_name", "").strip()
        email = request.form.get("email", "").strip().lower()
        phone = request.form.get("phone", "").strip()
        password = request.form.get("password", "")
        if (not name or len(name) > 140 or len(email) > 254
                or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email)
                or len(password) < 10 or len(password) > 128 or len(phone) > 24):
            return render_template("account.html", error="Enter a valid name, email and phone. Passwords must be at least 10 characters.", show_register=True), 400
        try:
            cursor = get_db().execute(
                "INSERT INTO accounts (full_name, email, phone, password_hash) "
                "VALUES (?,?,?,?) RETURNING id",
                (name, email, phone or None, generate_password_hash(password)),
            )
            account_id = cursor.fetchone()["id"]
            cursor.close()
            get_db().commit()
            user = query_db("SELECT id, full_name, email FROM accounts WHERE id = ?", (account_id,), one=True)
        except (sqlite3.IntegrityError, psycopg.IntegrityError):
            return render_template("account.html", error="An account with that email already exists.", show_register=True), 409
    elif action == "login":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        user = query_db("SELECT id, full_name, email, password_hash FROM accounts WHERE email = ? COLLATE NOCASE", (email,), one=True)
        if not user or not check_password_hash(user["password_hash"], password):
            return render_template("account.html", error="Email or password is incorrect."), 401
    else:
        return render_template("account.html", error="Choose sign in or create an account."), 400

    session.clear()
    session["user_id"] = user["id"]
    session["user_name"] = user["full_name"]
    session["user_email"] = user["email"]
    _ensure_csrf_token()
    return redirect(url_for("dashboard"))


@app.route("/dashboard")
def dashboard():
    if not session.get("user_id"):
        return redirect(url_for("account"))
    bookings = [
        dict(booking) for booking in query_db(
            """SELECT b.*, t.train_name FROM account_bookings ab
               JOIN bookings b ON b.id = ab.booking_id
               JOIN trains t ON t.train_number = b.train_number
               WHERE ab.account_id = ? ORDER BY b.created_at DESC""",
            (session["user_id"],),
        )
    ]
    for booking in bookings:
        booking["passengers"] = [
            dict(passenger) for passenger in query_db(
                """SELECT p.full_name, p.age, p.reservation_status,
                          c.coach_code, s.seat_number
                   FROM passengers p
                   LEFT JOIN seats s ON s.seat_id = p.seat_id
                   LEFT JOIN coaches c ON c.coach_id = s.coach_id
                   WHERE p.booking_id = ? ORDER BY p.id""",
                (booking["id"],),
            )
        ]
    return render_template("dashboard.html", bookings=bookings)


@app.route("/bookings")
def bookings():
    if not session.get("user_id"):
        return render_template("dashboard.html", bookings=None)
    return dashboard()


@app.route("/bookings/claim", methods=["POST"])
def claim_booking():
    if not _valid_csrf_token():
        return "Refresh the page and try again.", 400
    pnr = request.form.get("pnr", "").strip().upper()
    if not re.fullmatch(r"[A-HJ-NP-Z2-9]{10}", pnr):
        flash("Enter the 10-character PNR from your booking.", "error")
        return redirect(url_for("dashboard"))
    booking = query_db(
        """SELECT id FROM bookings
           WHERE pnr = ?
             AND LOWER(COALESCE(contact_email, '')) = LOWER(?)""",
        (pnr, session["user_email"]),
        one=True,
    )
    if not booking:
        flash(
            "We couldn't match that PNR to a booking made with your account email.",
            "error",
        )
        return redirect(url_for("dashboard"))
    existing_owner = query_db(
        "SELECT account_id FROM account_bookings WHERE booking_id = ?",
        (booking["id"],),
        one=True,
    )
    if existing_owner:
        if existing_owner["account_id"] == session["user_id"]:
            flash("That booking is already in your account.", "success")
        else:
            flash("That booking is already linked to an account.", "error")
        return redirect(url_for("dashboard"))
    try:
        get_db().execute(
            "INSERT INTO account_bookings (account_id, booking_id) VALUES (?,?)",
            (session["user_id"], booking["id"]),
        )
        get_db().commit()
    except (sqlite3.IntegrityError, psycopg.IntegrityError):
        get_db().rollback()
        flash("That booking is already linked to an account.", "error")
        return redirect(url_for("dashboard"))
    flash("Your booking was added to this account.", "success")
    return redirect(url_for("dashboard"))


def _ticket_pdf(booking, passengers):
    def escape_pdf_text(value):
        text = str(value).encode("latin-1", "replace").decode("latin-1")
        return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    logo_path = os.path.join(
        os.path.dirname(__file__),
        "static",
        "images",
        "vande-barath-logo-pdf.jpg",
    )
    with open(logo_path, "rb") as logo_file:
        logo_data = logo_file.read()

    commands = []
    navy = (0.06, 0.17, 0.28)
    blue = (0.09, 0.40, 0.57)
    saffron = (1.0, 0.60, 0.20)
    india_green = (0.075, 0.533, 0.031)
    ink = (0.18, 0.27, 0.36)
    muted = (0.43, 0.51, 0.59)
    canvas = (0.965, 0.969, 0.976)
    pale = (0.98, 0.98, 0.965)
    line_color = (0.85, 0.89, 0.92)

    def rectangle(x, y, width, height, color):
        red, green, blue_value = color
        commands.append(
            f"q {red:.3f} {green:.3f} {blue_value:.3f} rg "
            f"{x} {y} {width} {height} re f Q"
        )

    def stroke_line(x1, y1, x2, y2, color, width=1):
        red, green, blue_value = color
        commands.append(
            f"q {red:.3f} {green:.3f} {blue_value:.3f} RG {width} w "
            f"{x1} {y1} m {x2} {y2} l S Q"
        )

    def circle(x, y, radius, color):
        red, green, blue_value = color
        handle = radius * 0.552285
        commands.append(
            f"q {red:.3f} {green:.3f} {blue_value:.3f} rg "
            f"{x + radius:.2f} {y:.2f} m "
            f"{x + radius:.2f} {y + handle:.2f} {x + handle:.2f} {y + radius:.2f} {x:.2f} {y + radius:.2f} c "
            f"{x - handle:.2f} {y + radius:.2f} {x - radius:.2f} {y + handle:.2f} {x - radius:.2f} {y:.2f} c "
            f"{x - radius:.2f} {y - handle:.2f} {x - handle:.2f} {y - radius:.2f} {x:.2f} {y - radius:.2f} c "
            f"{x + handle:.2f} {y - radius:.2f} {x + radius:.2f} {y - handle:.2f} {x + radius:.2f} {y:.2f} c f Q"
        )

    def text(x, y, value, size=10, color=ink, bold=False):
        red, green, blue_value = color
        font = "F2" if bold else "F1"
        commands.append(
            f"BT /{font} {size} Tf {red:.3f} {green:.3f} {blue_value:.3f} rg "
            f"1 0 0 1 {x} {y} Tm ({escape_pdf_text(value)}) Tj ET"
        )

    def compact(value, limit):
        value = str(value or "")
        return value if len(value) <= limit else value[:limit - 3] + "..."

    rectangle(0, 698, 595, 144, canvas)
    rectangle(0, 820, 595, 22, saffron)
    rectangle(0, 698, 595, 22, india_green)
    commands.append("q 170 0 0 100 36 720 cm /Logo Do Q")
    text(230, 800, "VANDE BARATH TRAIN TICKET", 10, navy, True)
    text(230, 777, "PNR", 8, muted, True)
    text(230, 752, booking["pnr"], 17, navy, True)
    text(410, 777, "BOOKING STATUS", 8, muted, True)
    text(410, 752, booking["booking_status"], 10, india_green, True)
    text(230, 730, f"{booking['train_number']}  |  {booking['train_name']}", 8, ink)

    rectangle(36, 520, 523, 147, pale)
    rectangle(36, 520, 4, 147, saffron)
    rectangle(555, 520, 4, 147, india_green)
    commands.append("q /WM gs 230 0 0 136 182 526 cm /Logo Do Q")
    text(54, 644, "FROM", 8, saffron, True)
    text(54, 623, compact(booking["boarding_name"], 25), 13, navy, True)
    text(54, 598, booking["boarding_code"], 18, saffron, True)
    text(54, 578, f"Depart {booking['departure_time'] or 'As scheduled'}", 9, ink)
    text(379, 644, "TO", 8, india_green, True)
    text(379, 623, compact(booking["destination_name"], 25), 13, navy, True)
    text(379, 598, booking["destination_code"], 18, india_green, True)
    text(379, 578, f"Arrive {booking['arrival_time'] or 'As scheduled'}", 9, ink)
    stroke_line(154, 608, 354, 608, line_color, 2)
    circle(154, 608, 4, saffron)
    circle(354, 608, 4, india_green)
    text(214, 617, "JOURNEY", 7, muted, True)

    rectangle(36, 455, 523, 49, canvas)
    rectangle(36, 500, 523, 4, saffron)
    rectangle(36, 455, 523, 3, india_green)
    stroke_line(167, 465, 167, 495, line_color, 1)
    stroke_line(298, 465, 298, 495, line_color, 1)
    stroke_line(429, 465, 429, 495, line_color, 1)
    travel_class = passengers[0]["travel_class"] if passengers else "N/A"
    travel_date = str(booking["journey_date"])
    train_display_name = booking["train_name"].replace(" Express", "")
    text(50, 487, "TRAIN", 7, muted, True)
    text(50, 468, f"{booking['train_number']} / {compact(train_display_name, 16)}", 7.5, ink, True)
    text(181, 487, "CLASS", 7, muted, True)
    text(181, 468, travel_class, 10, ink, True)
    text(312, 487, "JOURNEY DATE", 7, muted, True)
    text(312, 468, travel_date, 10, ink, True)
    text(443, 487, "TOTAL FARE", 7, muted, True)
    text(443, 468, f"INR {booking['total_fare']}", 10, ink, True)

    text(42, 427, "PASSENGERS AND SEAT ALLOCATION", 10, navy, True)
    rectangle(36, 397, 523, 23, navy)
    rectangle(36, 417, 523, 3, saffron)
    rectangle(36, 397, 523, 2, india_green)
    text(49, 405, "PASSENGER", 7, (1, 1, 1), True)
    text(272, 405, "AGE", 7, (1, 1, 1), True)
    text(326, 405, "COACH / SEAT", 7, (1, 1, 1), True)
    text(458, 405, "STATUS", 7, (1, 1, 1), True)
    row_height = min(48, max(30, 48 - (len(passengers) - 1) * 3))
    row_bottom = 397
    for index, passenger in enumerate(passengers):
        row_bottom -= row_height
        rectangle(36, row_bottom, 523, row_height, (1, 1, 1) if index % 2 == 0 else pale)
        coach_seat = (
            f"{passenger['coach_code']} / {passenger['seat_number']}"
            if passenger["seat_number"] else "Pending"
        )
        text(49, row_bottom + (row_height // 2) - 3, compact(passenger["full_name"], 31), 9, ink, True)
        text(272, row_bottom + (row_height // 2) - 3, str(passenger["age"]), 9, ink)
        text(326, row_bottom + (row_height // 2) - 3, compact(coach_seat, 17), 9, ink)
        text(458, row_bottom + (row_height // 2) - 3, passenger["reservation_status"], 8, blue, True)
        stroke_line(36, row_bottom, 559, row_bottom, line_color, 0.5)

    note_top = max(96, row_bottom - 14)
    note_height = note_top - 62
    rectangle(36, 62, 523, note_height, pale)
    rectangle(36, note_top - 3, 174, 3, saffron)
    rectangle(210, note_top - 3, 174, 3, (1, 1, 1))
    rectangle(384, note_top - 3, 175, 3, india_green)
    text(52, note_top - 23, "TRAVEL AND BOOKING NOTES", 8, navy, True)
    text(52, note_top - 43, "This is a simulated reservation and is not valid for travel.", 9, ink)
    text(52, note_top - 61, f"Keep PNR {booking['pnr']} to check your booking status in the app.", 9, ink)
    text(52, note_top - 79, f"Booking contact: {compact(booking['contact_email'] or 'Not provided', 56)}", 8, muted)
    text(52, note_top - 97, "For changes, return to the booking section or contact the service provider.", 8, muted)
    if note_height > 150:
        stroke_line(52, note_top - 113, 543, note_top - 113, line_color, 1)
        text(52, note_top - 132, "BOOKING RECORD", 8, navy, True)
        text(
            52,
            note_top - 152,
            f"Passengers: {len(passengers)}  |  Class: {travel_class}  |  Total fare: INR {booking['total_fare']}",
            8,
            ink,
        )
        text(52, note_top - 171, f"PNR reference: {booking['pnr']}", 8, ink, True)
    if note_height > 250:
        stroke_line(52, note_top - 190, 543, note_top - 190, line_color, 1)
        text(52, note_top - 210, "RETRIEVE THIS BOOKING", 8, navy, True)
        text(52, note_top - 230, "Use the PNR Status or Bookings section in the app to reopen these details.", 8, muted)
    rectangle(36, 48, 174, 2, saffron)
    rectangle(210, 48, 174, 2, (0.88, 0.90, 0.92))
    rectangle(384, 48, 175, 2, india_green)
    text(36, 32, "VANDE BARATH  |  DEMO TICKET", 7, muted, True)
    text(403, 32, f"Generated {datetime.now().strftime('%Y-%m-%d %H:%M')}", 7, muted)

    stream = ("\n".join(commands) + "\n").encode("latin-1")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R /F2 6 0 R >> /XObject << /Logo 7 0 R >> /ExtGState << /WM 8 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length " + str(len(stream)).encode("ascii") + b" >>\nstream\n" + stream + b"endstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>",
        b"<< /Type /XObject /Subtype /Image /Width 1760 /Height 1040 /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length "
        + str(len(logo_data)).encode("ascii")
        + b" >>\nstream\n"
        + logo_data
        + b"\nendstream",
        b"<< /Type /ExtGState /ca 0.12 /CA 0.12 >>",
    ]
    pdf = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(pdf))
        pdf.extend(f"{index} 0 obj\n".encode("ascii") + obj + b"\nendobj\n")
    xref_offset = len(pdf)
    pdf.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    pdf.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        pdf.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    pdf.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    )
    return bytes(pdf)


@app.route("/ticket/<pnr>")
def ticket_pdf(pnr):
    booking = query_db(
        """SELECT b.*, t.train_name, origin.station_name AS boarding_name,
                  destination.station_name AS destination_name,
                  boarding_route.departure_time,
                  destination_route.arrival_time
           FROM bookings b
           JOIN trains t ON t.train_number = b.train_number
           JOIN stations origin ON origin.station_code = b.boarding_code
           JOIN stations destination ON destination.station_code = b.destination_code
           LEFT JOIN train_routes boarding_route
             ON boarding_route.train_number = b.train_number
            AND boarding_route.station_code = b.boarding_code
           LEFT JOIN train_routes destination_route
             ON destination_route.train_number = b.train_number
            AND destination_route.station_code = b.destination_code
           WHERE b.pnr = ?""",
        (pnr.strip().upper(),),
        one=True,
    )
    if not booking:
        return "Booking not found", 404
    if booking["booking_status"] != "CONFIRMED":
        return "Complete simulated payment before downloading the ticket.", 409
    passengers = query_db(
        """SELECT p.full_name, p.age, p.reservation_status, s.seat_number,
                  c.coach_code, c.travel_class
           FROM passengers p LEFT JOIN seats s ON s.seat_id = p.seat_id
           LEFT JOIN coaches c ON c.coach_id = s.coach_id
           WHERE p.booking_id = ? ORDER BY p.id""",
        (booking["id"],),
    )
    pdf = _ticket_pdf(booking, passengers)
    return send_file(
        io.BytesIO(pdf),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=f"Vande-Barath-{booking['pnr']}.pdf",
    )


if __name__ == "__main__":
    os.makedirs(app.instance_path, exist_ok=True)
    initialize_database()
    app.run(
        debug=os.environ.get("FLASK_DEBUG") == "1",
        host=os.environ.get("HOST", "127.0.0.1"),
        port=int(os.environ.get("PORT", "5000")),
    )
