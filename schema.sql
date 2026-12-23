CREATE TABLE IF NOT EXISTS stations (
    station_code VARCHAR(8) PRIMARY KEY,
    station_name VARCHAR(160) NOT NULL,
    state_name VARCHAR(100),
    latitude DECIMAL(10, 7),
    longitude DECIMAL(10, 7)
);

CREATE TABLE IF NOT EXISTS trains (
    train_number VARCHAR(12) PRIMARY KEY,
    train_name VARCHAR(180) NOT NULL,
    train_type VARCHAR(40),
    origin_code VARCHAR(8),
    destination_code VARCHAR(8),
    overall_distance_km DECIMAL(8, 2),
    running_days VARCHAR(64)
);

CREATE TABLE IF NOT EXISTS train_routes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    train_number VARCHAR(12) NOT NULL,
    sequence_number INTEGER NOT NULL,
    station_code VARCHAR(8) NOT NULL,
    arrival_time VARCHAR(8),
    departure_time VARCHAR(8),
    journey_day INTEGER DEFAULT 1,
    distance_from_origin_km DECIMAL(8, 2) DEFAULT 0
);

CREATE TABLE IF NOT EXISTS coaches (
    coach_id INTEGER PRIMARY KEY AUTOINCREMENT,
    train_number VARCHAR(12) NOT NULL,
    coach_code VARCHAR(8) NOT NULL,
    coach_type VARCHAR(10),
    travel_class VARCHAR(12),
    seat_count INTEGER,
    layout_pattern VARCHAR(20)
);

CREATE TABLE IF NOT EXISTS seats (
    seat_id INTEGER PRIMARY KEY AUTOINCREMENT,
    coach_id INTEGER NOT NULL,
    seat_number VARCHAR(8) NOT NULL,
    berth_type VARCHAR(20),
    berth_position VARCHAR(20),
    seat_status VARCHAR(16) DEFAULT 'AVAILABLE',
    row_position INTEGER DEFAULT 0,
    column_position INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS bookings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pnr CHAR(10) NOT NULL UNIQUE,
    train_number VARCHAR(12) NOT NULL,
    journey_date DATE NOT NULL,
    boarding_code VARCHAR(8) NOT NULL,
    destination_code VARCHAR(8) NOT NULL,
    booking_status VARCHAR(20) DEFAULT 'CONFIRMED',
    total_fare DECIMAL(10, 2) NOT NULL,
    contact_email VARCHAR(254),
    email_status VARCHAR(24) DEFAULT 'NOT_CONFIGURED',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name VARCHAR(140) NOT NULL,
    email VARCHAR(254) NOT NULL COLLATE NOCASE UNIQUE,
    phone VARCHAR(24),
    password_hash VARCHAR(255) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS account_bookings (
    account_id INTEGER NOT NULL,
    booking_id INTEGER NOT NULL UNIQUE,
    PRIMARY KEY (account_id, booking_id)
);

CREATE TABLE IF NOT EXISTS passengers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id INTEGER NOT NULL,
    seat_id INTEGER,
    full_name VARCHAR(140) NOT NULL,
    age INTEGER NOT NULL,
    gender VARCHAR(2) DEFAULT 'U',
    berth_preference VARCHAR(20),
    reservation_status VARCHAR(20) DEFAULT 'CONFIRMED'
);

CREATE TABLE IF NOT EXISTS seat_inventory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    seat_id INTEGER NOT NULL,
    journey_date DATE NOT NULL,
    seat_status VARCHAR(16) DEFAULT 'AVAILABLE',
    booking_id INTEGER,
    held_until TIMESTAMP
);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    booking_id INTEGER NOT NULL,
    transaction_reference VARCHAR(36) NOT NULL UNIQUE,
    payment_method VARCHAR(24) NOT NULL,
    amount DECIMAL(10, 2) NOT NULL,
    payment_status VARCHAR(24) NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS fare_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    train_type VARCHAR(40) NOT NULL,
    travel_class VARCHAR(12) NOT NULL,
    base_fare_per_km DECIMAL(8, 4) NOT NULL,
    minimum_fare DECIMAL(8, 2) DEFAULT 0
);

CREATE TABLE IF NOT EXISTS ads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title VARCHAR(160) NOT NULL,
    subtitle VARCHAR(260),
    image_url VARCHAR(500) NOT NULL,
    click_url VARCHAR(500),
    display_order INTEGER DEFAULT 0,
    is_active INTEGER DEFAULT 1,
    start_date DATE,
    end_date DATE
);
