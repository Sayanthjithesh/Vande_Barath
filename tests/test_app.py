import sys
import os
import re
import pytest
from types import SimpleNamespace
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import app as app_module
import setup_supabase


def test_home_loads(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert b"Vande Barath" in resp.data
    assert b"vande-barath-logo.png" in resp.data
    assert b'class="page-loader"' in resp.data
    assert b'aria-label="Loading Vande Barath"' in resp.data
    assert b'class="page-loader-brand"' in resp.data
    assert b"booking-stepper" in resp.data
    assert b'class="opening-title"' in resp.data
    assert b'aria-current="step"' in resp.data
    assert b"TRAIN RESERVATIONS" in resp.data
    assert b"Search trains." in resp.data
    assert b"Make the journey" not in resp.data


def test_vercel_requires_supabase_connection(monkeypatch, client):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.delenv("SUPABASE_DATABASE_URL", raising=False)

    response = client.get("/")

    assert response.status_code == 503
    assert b"Booking service is not configured" in response.data


def test_postgres_sql_adapter_translates_sqlite_compatibility_syntax():
    sql = app_module.adapt_postgres_sql(
        "SELECT * FROM ads WHERE start_date <= date('now') "
        "AND instr(running_days, ?) > 0 AND email = ? COLLATE NOCASE"
    )

    assert "start_date <= CURRENT_DATE" in sql
    assert "POSITION(%s IN running_days) > 0" in sql
    assert "LOWER(email) = LOWER(%s)" in sql
    assert sql.count("%s") == 2
    assert app_module.adapt_postgres_sql(
        "INSERT OR IGNORE INTO fare_rules (train_type) VALUES (?)"
    ) == "INSERT INTO fare_rules (train_type) VALUES (%s) ON CONFLICT DO NOTHING"


def test_postgres_connection_uses_supabase_url_and_hybrid_rows(monkeypatch, app):
    database_url = "postgresql://test:test@pooler.example.test:6543/postgres"
    calls = []

    class FakeCursor:
        description = [SimpleNamespace(name="value")]

        def execute(self, query, args=()):
            calls.append((query, args))
            self.value = args[0]

        def fetchone(self):
            return (self.value,)

        def close(self):
            pass

    class FakeConnection:
        def cursor(self):
            return FakeCursor()

        def close(self):
            pass

    def connect(url, **kwargs):
        calls.append((url, kwargs))
        return FakeConnection()

    monkeypatch.setenv("SUPABASE_DATABASE_URL", database_url)
    monkeypatch.setattr(app_module.psycopg, "connect", connect)

    with app.app_context():
        row = app_module.get_db().execute("SELECT ? AS value", (42,)).fetchone()

    assert calls[0] == (
        database_url,
        {"prepare_threshold": None, "connect_timeout": 10},
    )
    assert calls[1] == ("SELECT %s AS value", (42,))
    assert row["value"] == 42
    assert row[0] == 42
    assert dict(row) == {"value": 42}


def test_supabase_setup_refuses_to_seed_existing_data():
    class ExistingBookingsCursor:
        result = None

        def execute(self, query, args=()):
            if "to_regclass" in query:
                self.result = ("public.stations",) if args[0] == "public.stations" else (None,)
            else:
                self.result = (True,)

        def fetchone(self):
            return self.result

    with pytest.raises(RuntimeError, match="Refusing to seed a non-empty Supabase"):
        setup_supabase._ensure_empty_database(ExistingBookingsCursor())


def test_supabase_setup_builds_the_demo_schedule():
    seed_rows = setup_supabase._local_seed_rows()

    assert len(seed_rows["stations"]) == 18
    assert len(seed_rows["trains"]) == 17
    assert len(seed_rows["seats"]) == 5732


def test_home_has_clear_station_choices(client):
    response = client.get("/")
    assert b'Choose departure station' in response.data
    assert b'Choose destination station' in response.data
    assert b'<select id="from-station"' in response.data
    assert b"Ahmedabad Junction (ADI)" in response.data
    assert b'list="station-options"' not in response.data


def test_search_returns_trains_for_journey_weekday(client):
    resp = client.get("/search?from=NDLS&to=BSB&date=2026-12-25")
    assert resp.status_code == 200
    assert b"VB2001" in resp.data
    assert b"06:00" in resp.data


def test_search_returns_new_sample_service_times(client):
    response = client.get("/search?from=NDLS&to=LKO&date=2026-12-25")
    assert response.status_code == 200
    assert b"VB4001" in response.data
    assert b"14:30" in response.data
    assert b"20:10" in response.data


def test_daily_demo_routes_cover_every_station_pair_on_every_weekday(app):
    with app.app_context():
        stations = app_module.query_db("SELECT station_code FROM stations")
        station_codes = [station["station_code"] for station in stations]
        weekdays = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")
        for weekday in weekdays:
            uncovered = app_module.query_db(
                """SELECT COUNT(*)
                   FROM stations origin CROSS JOIN stations destination
                   WHERE origin.station_code <> destination.station_code
                     AND NOT EXISTS (
                         SELECT 1
                         FROM trains t
                         JOIN train_routes boarding
                           ON boarding.train_number = t.train_number
                         JOIN train_routes destination_route
                           ON destination_route.train_number = t.train_number
                          AND destination_route.sequence_number > boarding.sequence_number
                         WHERE t.train_number IN ('DEMO9001', 'DEMO9002')
                           AND instr(t.running_days, ?) > 0
                           AND boarding.station_code = origin.station_code
                           AND destination_route.station_code = destination.station_code
                     )""",
                (weekday,),
            )[0][0]
            assert uncovered == 0

        assert len(station_codes) == 18


def test_demo_routes_are_searchable_through_december_2027(client):
    for day in range(25, 32):
        response = client.get(
            f"/search?from=NDLS&to=JTJ&date=2027-12-{day:02d}"
        )
        assert response.status_code == 200
        assert b"DEMO9001" in response.data or b"DEMO9002" in response.data


def test_search_rejects_dates_outside_supported_window(client):
    response = client.get("/search?from=NDLS&to=BSB&date=2028-01-01")
    assert response.status_code == 200
    assert b"through 2027-12-31" in response.data
    assert b"DEMO9001" not in response.data


def test_booking_rejects_dates_after_supported_window(client):
    response = client.post(
        "/api/book",
        json={
            "train_number": "DEMO9001",
            "journey_date": "2028-01-01",
            "boarding_code": "NDLS",
            "destination_code": "JTJ",
            "travel_class": "SL",
            "contact_email": "passenger@example.com",
            "seat_ids": [1],
            "passengers": [{"full_name": "Test Passenger", "age": 30}],
        },
    )
    assert response.status_code == 400
    assert "through 2027-12-31" in response.get_json()["error"]


def test_search_accepts_station_names(client):
    resp = client.get("/search?from=New%20Delhi&to=Varanasi&date=2026-12-25")
    assert resp.status_code == 200
    assert b"VB2001" in resp.data
    assert b"NDLS" in resp.data


def test_search_invalid_date_does_not_crash(client):
    resp = client.get("/search?from=NDLS&to=BSB&date=not-a-date")
    assert resp.status_code == 200
    assert b"No matching trains found" in resp.data


def test_home_has_ads(client):
    resp = client.get("/")
    assert b"Vande Bharat Express" in resp.data


def test_search_empty(client):
    resp = client.get("/search?from=NDLS&to=BSB&date=2026-12-25")
    assert resp.status_code == 200


def test_search_same_station(client):
    resp = client.get("/search?from=NDLS&to=NDLS&date=2026-12-25")
    assert resp.status_code == 200


def test_api_seats(client):
    resp = client.get("/api/seats/VB2001?class=CC&from=NDLS&to=BSB&date=2026-12-25")
    assert resp.status_code == 200
    data = resp.get_json()
    assert "classes" in data
    assert "seats" in data
    assert {seat["coach_code"] for seat in data["seats"]} == {"D1", "D2", "D3", "D4"}
    assert len(data["seats"]) == 312


def test_api_seats_missing_params(client):
    resp = client.get("/api/seats/VB2001")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["seats"] == []


def test_seat_map_page(client):
    resp = client.get("/seat-map/VB2001?class=CC&from=NDLS&to=BSB&date=2026-12-25")
    assert resp.status_code == 200
    assert b"Select seats" in resp.data
    assert b"document.getElementById(\"travel-class\").value" in resp.data
    assert b"coach-select" in resp.data
    assert b"contact-email" in resp.data


def test_book_valid(client, monkeypatch):
    for name in ("MAIL_SERVER", "MAIL_PORT", "MAIL_DEFAULT_SENDER", "MAIL_USERNAME", "MAIL_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    # First load seats to get seat IDs
    resp = client.get("/api/seats/VB2001?class=CC&from=NDLS&to=BSB&date=2026-12-25")
    seats = resp.get_json()["seats"]
    available = [s for s in seats if s["seat_status"] == "AVAILABLE"]
    if not available:
        # All seats booked from earlier tests; skip
        return
    seat_ids = [s["seat_id"] for s in available[:2]]
    payload = {
        "train_number": "VB2001",
        "journey_date": "2026-12-25",
        "boarding_code": "NDLS",
        "destination_code": "BSB",
        "travel_class": "CC",
        "contact_email": "asha@example.com",
        "seat_ids": seat_ids,
        "passengers": [
            {"full_name": "Alice Sharma", "age": 30, "gender": "F", "berth_preference": "LOWER"},
            {"full_name": "Bob Sharma", "age": 5, "gender": "M", "berth_preference": ""},
        ],
    }
    resp = client.post("/api/book", json=payload)
    assert resp.status_code == 200
    data = resp.get_json()
    assert "pnr" in data
    assert data["passenger_count"] == 2
    held = client.get("/api/seats/VB2001?class=CC&from=NDLS&to=BSB&date=2026-12-25").get_json()["seats"]
    assert all(next(s for s in held if s["seat_id"] == sid)["seat_status"] == "HELD" for sid in seat_ids)
    status_resp = client.get(f"/pnr/{data['pnr']}")
    assert status_resp.status_code == 200
    assert b"Awaiting payment" in status_resp.data
    assert b"Alice Sharma" in status_resp.data
    assert client.get(f"/ticket/{data['pnr']}").status_code == 409
    payment_page = client.get(f"/payment/{data['pnr']}")
    assert payment_page.status_code == 200
    payment_token = re.search(rb'name="csrf_token" value="([^"]+)"', payment_page.data).group(1).decode()
    payment = client.post(
        f"/payment/{data['pnr']}",
        data={"csrf_token": payment_token, "method": "UPI", "success": "true"},
    )
    assert payment.status_code == 302
    assert payment.headers["Location"].endswith(f"/pnr/{data['pnr']}")
    status_resp = client.get(f"/pnr/{data['pnr']}")
    assert b"Booking Confirmed" in status_resp.data
    assert b"D1" in status_resp.data
    assert b"email_status" not in status_resp.data
    assert b"email-delivery-status" in status_resp.data
    assert b"not configured" in status_resp.data
    assert b"confirmation-overlay" in status_resp.data
    assert b"Vande Barath" in status_resp.data
    ticket = client.get(f"/ticket/{data['pnr']}")
    assert ticket.status_code == 200
    assert ticket.mimetype == "application/pdf"
    assert ticket.data.startswith(b"%PDF-1.4")
    assert b"/Subtype /Image" in ticket.data
    assert b"/Logo Do" in ticket.data
    assert b"/ExtGState << /WM 8 0 R >>" in ticket.data
    assert b"/WM gs" in ticket.data
    assert b"1.000 0.600 0.200 rg" in ticket.data
    assert b"0.075 0.533 0.031 rg" in ticket.data
    assert ticket.data.rstrip().endswith(b"%%EOF")
    for label in (
        b"VANDE BARATH",
        b"VANDE BARATH TRAIN TICKET",
        b"TRAVEL AND BOOKING NOTES",
        b"New Delhi",
        b"Varanasi",
        b"COACH / SEAT",
        b"not valid for travel",
    ):
        assert label in ticket.data
    xref_offset = int(re.search(rb"startxref\n(\d+)\n", ticket.data).group(1))
    assert ticket.data[xref_offset:xref_offset + 4] == b"xref"


def test_successful_payment_sends_professional_email(monkeypatch, client):
    seats = client.get(
        "/api/seats/VB2001?class=CC&from=NDLS&to=BSB&date=2026-12-25"
    ).get_json()["seats"]
    seat = next(seat for seat in seats if seat["seat_status"] == "AVAILABLE")
    response = client.post(
        "/api/book",
        json={
            "train_number": "VB2001",
            "journey_date": "2026-12-25",
            "boarding_code": "NDLS",
            "destination_code": "BSB",
            "travel_class": "CC",
            "contact_email": "asha@example.com",
            "seat_ids": [seat["seat_id"]],
            "passengers": [{"full_name": "Asha Sharma", "age": 31, "gender": "F"}],
        },
    )
    pnr = response.get_json()["pnr"]
    monkeypatch.setenv("MAIL_SERVER", "smtp.example.test")
    monkeypatch.setenv("MAIL_PORT", "587")
    monkeypatch.setenv("MAIL_DEFAULT_SENDER", "bookings@example.test")
    monkeypatch.setenv("MAIL_USE_TLS", "true")
    monkeypatch.setenv("MAIL_USERNAME", "demo-user")
    monkeypatch.setenv("MAIL_PASSWORD", "demo-password")
    sent = []

    class SmtpStub:
        def __init__(self, server, port, timeout):
            assert server == "smtp.example.test"
            assert port == 587
            assert timeout == 15

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_value, traceback):
            return False

        def starttls(self, context):
            assert context is not None

        def login(self, username, password):
            assert (username, password) == ("demo-user", "demo-password")

        def send_message(self, message):
            sent.append(message)

    monkeypatch.setattr(app_module.smtplib, "SMTP", SmtpStub)
    payment = client.post(
        "/api/payments",
        json={"pnr": pnr, "method": "UPI", "success": True},
    )
    assert payment.status_code == 200
    assert payment.get_json()["email_status"] == "SENT"
    assert len(sent) == 1
    message = sent[0]
    assert message["To"] == "asha@example.com"
    assert pnr in message["Subject"]
    plain_text = message.get_body(preferencelist=("plain",)).get_content()
    html_content = message.get_body(preferencelist=("html",)).get_content()
    for expected in ("VANDE BARATH", pnr, "New Delhi", "Varanasi", "Asha Sharma", "age 31", seat["coach_code"], seat["seat_number"]):
        assert expected in plain_text
    assert "Passenger and seat details" in html_content
    with client.application.app_context():
        status = app_module.query_db("SELECT email_status FROM bookings WHERE pnr = ?", (pnr,), one=True)
        assert status["email_status"] == "SENT"


def test_email_failure_keeps_booking_confirmed_and_reports_failure(monkeypatch, client):
    seats = client.get(
        "/api/seats/VB2001?class=CC&from=NDLS&to=BSB&date=2026-12-25"
    ).get_json()["seats"]
    seat = next(seat for seat in seats if seat["seat_status"] == "AVAILABLE")
    booking = client.post(
        "/api/book",
        json={
            "train_number": "VB2001",
            "journey_date": "2026-12-25",
            "boarding_code": "NDLS",
            "destination_code": "BSB",
            "travel_class": "CC",
            "contact_email": "asha@example.com",
            "seat_ids": [seat["seat_id"]],
            "passengers": [{"full_name": "Asha", "age": 31, "gender": "F"}],
        },
    ).get_json()
    monkeypatch.setenv("MAIL_SERVER", "smtp.example.test")
    monkeypatch.setenv("MAIL_DEFAULT_SENDER", "bookings@example.test")
    monkeypatch.setenv("MAIL_USE_TLS", "true")
    monkeypatch.delenv("MAIL_USERNAME", raising=False)
    monkeypatch.delenv("MAIL_PASSWORD", raising=False)

    class FailedSmtp:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_value, traceback):
            return False

        def starttls(self, context):
            pass

        def send_message(self, message):
            raise app_module.smtplib.SMTPException("test failure")

    monkeypatch.setattr(app_module.smtplib, "SMTP", FailedSmtp)
    result = client.post(
        "/api/payments",
        json={"pnr": booking["pnr"], "method": "CARD", "success": True},
    )
    assert result.status_code == 200
    assert result.get_json()["booking_status"] == "CONFIRMED"
    assert result.get_json()["email_status"] == "FAILED"


def test_book_missing_fields(client):
    resp = client.post("/api/book", json={"train_number": "VB2001"})
    assert resp.status_code == 400


def test_simulated_payment_failure_releases_held_seat(client):
    seats = client.get(
        "/api/seats/VB2001?class=CC&from=NDLS&to=BSB&date=2026-12-25"
    ).get_json()["seats"]
    selected_seat = next(seat for seat in seats if seat["seat_status"] == "AVAILABLE")
    seat_id = selected_seat["seat_id"]
    booking = client.post(
        "/api/book",
        json={
            "train_number": "VB2001",
            "journey_date": "2026-12-25",
            "boarding_code": "NDLS",
            "destination_code": "BSB",
            "travel_class": "CC",
            "contact_email": "asha@example.com",
            "seat_ids": [seat_id],
            "passengers": [{"full_name": "Asha", "age": 28, "gender": "F"}],
        },
    ).get_json()
    result = client.post(
        "/api/payments",
        json={"pnr": booking["pnr"], "method": "CARD", "success": False},
    )
    assert result.status_code == 200
    assert result.get_json()["booking_status"] == "CANCELLED"
    seats = client.get(
        "/api/seats/VB2001?class=CC&from=NDLS&to=BSB&date=2026-12-25"
    ).get_json()["seats"]
    assert next(seat for seat in seats if seat["seat_id"] == seat_id)["seat_status"] == "AVAILABLE"


def test_expired_payment_hold_cancels_booking(client):
    seats = client.get(
        "/api/seats/VB2001?class=CC&from=NDLS&to=BSB&date=2026-12-25"
    ).get_json()["seats"]
    selected_seat = next(seat for seat in seats if seat["seat_status"] == "AVAILABLE")
    seat_id = selected_seat["seat_id"]
    booking = client.post(
        "/api/book",
        json={
            "train_number": "VB2001",
            "journey_date": "2026-12-25",
            "boarding_code": "NDLS",
            "destination_code": "BSB",
            "travel_class": "CC",
            "contact_email": "asha@example.com",
            "seat_ids": [seat_id],
            "passengers": [{"full_name": "Asha", "age": 28, "gender": "F"}],
        },
    ).get_json()
    with client.application.app_context():
        app_module.get_db().execute(
            "UPDATE seat_inventory SET held_until = datetime('now','-1 minute') WHERE booking_id = (SELECT id FROM bookings WHERE pnr = ?)",
            (booking["pnr"],),
        )
        app_module.get_db().commit()
    response = client.post(
        "/api/payments",
        json={"pnr": booking["pnr"], "method": "UPI", "success": True},
    )
    assert response.status_code == 409
    assert response.get_json()["booking_status"] == "CANCELLED"
    seats = client.get(
        "/api/seats/VB2001?class=CC&from=NDLS&to=BSB&date=2026-12-25"
    ).get_json()["seats"]
    assert next(seat for seat in seats if seat["seat_id"] == seat_id)["seat_status"] == "AVAILABLE"


def test_account_registration_links_bookings_and_requires_csrf(anonymous_client):
    client = anonymous_client
    page = client.get("/account")
    token = re.search(rb'name="csrf_token" value="([^"]+)"', page.data).group(1).decode()
    registration = client.post(
        "/account",
        data={
            "csrf_token": token,
            "action": "register",
            "full_name": "Asha Sharma",
            "email": "asha@example.com",
            "phone": "",
            "password": "secure-demo-password",
        },
    )
    assert registration.status_code == 302
    assert registration.headers["Location"].endswith("/dashboard")
    assert client.get("/dashboard").status_code == 200

    seats = client.get(
        "/api/seats/VB2001?class=CC&from=NDLS&to=BSB&date=2026-12-25"
    ).get_json()["seats"]
    selected_seat = next(seat for seat in seats if seat["seat_status"] == "AVAILABLE")
    seat_id = selected_seat["seat_id"]
    booking = client.post(
        "/api/book",
        json={
            "train_number": "VB2001",
            "journey_date": "2026-12-25",
            "boarding_code": "NDLS",
            "destination_code": "BSB",
            "travel_class": "CC",
            "contact_email": "asha@example.com",
            "seat_ids": [seat_id],
            "passengers": [{"full_name": "Asha Sharma", "age": 30, "gender": "F"}],
        },
    ).get_json()
    dashboard = client.get("/dashboard")
    assert booking["pnr"].encode() in dashboard.data
    assert b"Asha Sharma" in dashboard.data
    assert b"age 30" in dashboard.data
    assert selected_seat["seat_number"].encode() in dashboard.data
    assert booking["pnr"].encode() in client.get("/bookings").data

    pnr_lookup = client.get("/pnr", query_string={"pnr": booking["pnr"].lower()})
    assert pnr_lookup.status_code == 200
    assert booking["pnr"].encode() in pnr_lookup.data
    assert b"Asha Sharma" in pnr_lookup.data
    assert f'value="{booking["pnr"]}"'.encode() in pnr_lookup.data

    dashboard = client.get("/dashboard")
    logout_token = re.search(rb'name="csrf_token" value="([^"]+)"', dashboard.data).group(1).decode()
    logout = client.post(
        "/account",
        data={"csrf_token": logout_token, "action": "logout"},
    )
    assert logout.status_code == 302
    assert client.get("/dashboard").headers["Location"].endswith("/account")
    guest_bookings = client.get("/bookings")
    assert guest_bookings.status_code == 302
    assert guest_bookings.headers["Location"].endswith("/account")

    account_page = client.get("/account")
    login_token = re.search(rb'name="csrf_token" value="([^"]+)"', account_page.data).group(1).decode()
    wrong_password = client.post(
        "/account",
        data={
            "csrf_token": login_token,
            "action": "login",
            "email": "asha@example.com",
            "password": "incorrect-password",
        },
    )
    assert wrong_password.status_code == 401
    login_token = re.search(rb'name="csrf_token" value="([^"]+)"', wrong_password.data).group(1).decode()
    login = client.post(
        "/account",
        data={
            "csrf_token": login_token,
            "action": "login",
            "email": "ASHA@example.com",
            "password": "secure-demo-password",
        },
    )
    assert login.status_code == 302
    assert login.headers["Location"].endswith("/dashboard")
    assert booking["pnr"].encode() in client.get("/dashboard").data

    dashboard = client.get("/dashboard")
    logout_token = re.search(rb'name="csrf_token" value="([^"]+)"', dashboard.data).group(1).decode()
    client.post("/account", data={"csrf_token": logout_token, "action": "logout"})
    register_page = client.get("/account")
    duplicate_token = re.search(rb'name="csrf_token" value="([^"]+)"', register_page.data).group(1).decode()
    duplicate = client.post(
        "/account",
        data={
            "csrf_token": duplicate_token,
            "action": "register",
            "full_name": "Another Asha",
            "email": "ASHA@example.com",
            "phone": "",
            "password": "another-secure-password",
        },
    )
    assert duplicate.status_code == 409


def test_existing_booking_can_be_linked_to_account_by_pnr_and_email(client):
    with client.application.app_context():
        app_module.get_db().execute(
            """INSERT INTO bookings
               (pnr, train_number, journey_date, boarding_code, destination_code,
                booking_status, total_fare, contact_email)
               VALUES (?, ?, ?, ?, ?, 'CONFIRMED', ?, ?)""",
            (
                "PNRTEST234",
                "VB2001",
                "2026-12-25",
                "NDLS",
                "BSB",
                500,
                "test-passenger@example.com",
            ),
        )
        app_module.get_db().execute(
            """INSERT INTO bookings
               (pnr, train_number, journey_date, boarding_code, destination_code,
                booking_status, total_fare, contact_email)
               VALUES (?, ?, ?, ?, ?, 'CONFIRMED', ?, ?)""",
            (
                "PNRTEST235",
                "VB2001",
                "2026-12-25",
                "NDLS",
                "BSB",
                500,
                "someone-else@example.com",
            ),
        )
        app_module.get_db().commit()

    dashboard = client.get("/dashboard")
    token = re.search(rb'name="csrf_token" value="([^"]+)"', dashboard.data).group(1).decode()
    mismatch = client.post(
        "/bookings/claim",
        data={"csrf_token": token, "pnr": "PNRTEST235"},
    )
    assert mismatch.status_code == 302
    assert b"PNRTEST235" not in client.get("/dashboard").data

    dashboard = client.get("/dashboard")
    token = re.search(rb'name="csrf_token" value="([^"]+)"', dashboard.data).group(1).decode()
    linked = client.post(
        "/bookings/claim",
        data={"csrf_token": token, "pnr": "PNRTEST234"},
    )
    assert linked.status_code == 302
    response = client.get("/dashboard")
    assert b"PNRTEST234" in response.data
    assert b"Your booking was added to this account." in response.data


def test_booking_uses_train_fare_and_journey_distance(client):
    seat_response = client.get(
        "/api/seats/RAJ1001?class=3A&from=NDLS&to=HWH&date=2026-12-25"
    ).get_json()
    assert seat_response["classes"] == ["1A", "2A", "3A"]
    seats = seat_response["seats"]
    seat_id = next(seat["seat_id"] for seat in seats if seat["seat_status"] == "AVAILABLE")
    response = client.post(
        "/api/book",
        json={
            "train_number": "RAJ1001",
            "journey_date": "2026-12-25",
            "boarding_code": "NDLS",
            "destination_code": "HWH",
            "travel_class": "3A",
            "contact_email": "asha@example.com",
            "seat_ids": [seat_id],
            "passengers": [{"full_name": "Asha", "age": 28, "gender": "F"}],
        },
    )
    assert response.status_code == 200
    assert response.get_json()["total_fare"] == 1734.0


def test_booking_rejects_seat_from_another_class(client):
    seats = client.get(
        "/api/seats/VB2001?class=CC&from=NDLS&to=BSB&date=2026-12-25"
    ).get_json()["seats"]
    seat_id = next(seat["seat_id"] for seat in seats if seat["seat_status"] == "AVAILABLE")
    response = client.post(
        "/api/book",
        json={
            "train_number": "VB2001",
            "journey_date": "2026-12-25",
            "boarding_code": "NDLS",
            "destination_code": "BSB",
            "travel_class": "EC",
            "contact_email": "asha@example.com",
            "seat_ids": [seat_id],
            "passengers": [{"full_name": "Asha", "age": 28, "gender": "F"}],
        },
    )
    assert response.status_code == 400
    assert "Selected seats do not match" in response.get_json()["error"]


def test_pnr_not_found(client):
    resp = client.get("/pnr/ZZZZZZZZZZ")
    assert resp.status_code == 200
    assert b"not found" in resp.data.lower()
    assert b'value="ZZZZZZZZZZ"' in resp.data


def test_route_page(client):
    resp = client.get("/route/VB2001?from=NDLS&to=BSB&date=2026-12-25")
    assert resp.status_code == 200
    assert b"VB2001" in resp.data
    assert b"FULL SCHEDULED ROUTE" in resp.data
    assert b"route-map-svg" in resp.data
    assert b"polyline" in resp.data
    assert b"route-map-active" in resp.data


def test_pnr_lookup_and_dashboard_require_account(anonymous_client):
    assert anonymous_client.get("/pnr").status_code == 302
    assert anonymous_client.get("/pnr").headers["Location"].endswith("/account")
    response = anonymous_client.get("/dashboard")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/account")
    assert anonymous_client.get("/bookings").headers["Location"].endswith("/account")


def test_account_required_before_app_entry(anonymous_client):
    account_page = anonymous_client.get("/account")
    assert account_page.status_code == 200
    assert b'aria-selected="true" data-panel="register-panel"' in account_page.data
    assert b"Create a passenger account" in account_page.data
    for path in ("/", "/search", "/dashboard", "/api/seats/VB2001"):
        response = anonymous_client.get(path)
        assert response.status_code == 302
        assert response.headers["Location"].endswith("/account")


def test_seed_data_created(app):
    with app.app_context():
        from app import query_db
        trains = query_db("SELECT COUNT(*) FROM trains")[0][0]
        assert trains >= 15
        stations = query_db("SELECT COUNT(*) FROM stations")[0][0]
        assert stations >= 18
        ads = query_db("SELECT COUNT(*) FROM ads")[0][0]
        assert ads >= 4
        seats = query_db("SELECT COUNT(*) FROM seats")[0][0]
        assert seats > 0


def test_seed_data_adds_services_to_existing_database_without_duplicates(app):
    with app.app_context():
        from app import get_db, query_db, seed_data
        db = get_db()
        db.execute(
            "DELETE FROM seats WHERE coach_id IN (SELECT coach_id FROM coaches WHERE train_number = 'VB4001')"
        )
        db.execute("DELETE FROM coaches WHERE train_number = 'VB4001'")
        db.execute("DELETE FROM train_routes WHERE train_number = 'VB4001'")
        db.execute("DELETE FROM trains WHERE train_number = 'VB4001'")
        db.commit()
        seed_data()
        seed_data()
        train = query_db("SELECT train_number FROM trains WHERE train_number = 'VB4001'", one=True)
        routes = query_db(
            "SELECT station_code, departure_time FROM train_routes WHERE train_number = 'VB4001' ORDER BY sequence_number"
        )
        seats = query_db(
            """SELECT COUNT(*) FROM seats s
               JOIN coaches c ON c.coach_id = s.coach_id
               WHERE c.train_number = 'VB4001' AND c.travel_class = 'CC'"""
        )[0][0]
        assert train["train_number"] == "VB4001"
        assert len(routes) == 4
        assert routes[0]["departure_time"] == "14:30"
        assert seats == 312


def test_seed_data_repairs_missing_station_on_existing_database(app):
    with app.app_context():
        from app import get_db, query_db, seed_data
        get_db().execute("DELETE FROM stations WHERE station_code = 'KNP'")
        get_db().commit()
        seed_data()
        station = query_db("SELECT station_name FROM stations WHERE station_code = 'KNP'", one=True)
        assert station["station_name"] == "Kanpur Central"


def test_init_db_upgrades_previous_booking_tables(app):
    with app.app_context():
        db = app_module.get_db()
        db.execute("DROP TABLE seat_inventory")
        db.execute(
            """CREATE TABLE seat_inventory (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   seat_id INTEGER NOT NULL,
                   journey_date DATE NOT NULL,
                   seat_status VARCHAR(16) DEFAULT 'AVAILABLE'
               )"""
        )
        db.execute("DROP TABLE passengers")
        db.execute(
            """CREATE TABLE passengers (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   booking_id INTEGER NOT NULL,
                   full_name VARCHAR(140) NOT NULL,
                   age INTEGER NOT NULL,
                   gender VARCHAR(2) DEFAULT 'U',
                   berth_preference VARCHAR(20),
                   reservation_status VARCHAR(20) DEFAULT 'CONFIRMED'
               )"""
        )
        db.execute("DROP TABLE bookings")
        db.execute(
            """CREATE TABLE bookings (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   pnr CHAR(10) NOT NULL UNIQUE,
                   train_number VARCHAR(12) NOT NULL,
                   journey_date DATE NOT NULL,
                   boarding_code VARCHAR(8) NOT NULL,
                   destination_code VARCHAR(8) NOT NULL,
                   booking_status VARCHAR(20) DEFAULT 'CONFIRMED',
                   total_fare DECIMAL(10, 2) NOT NULL,
                   created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
               )"""
        )
        db.commit()

    app_module.init_db()

    with app.app_context():
        db = app_module.get_db()
        inventory_columns = {row["name"] for row in db.execute("PRAGMA table_info(seat_inventory)")}
        passenger_columns = {row["name"] for row in db.execute("PRAGMA table_info(passengers)")}
        booking_columns = {row["name"] for row in db.execute("PRAGMA table_info(bookings)")}
        assert {"booking_id", "held_until"} <= inventory_columns
        assert "seat_id" in passenger_columns
        assert {"contact_email", "email_status"} <= booking_columns
