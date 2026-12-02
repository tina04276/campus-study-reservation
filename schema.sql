CREATE EXTENSION IF NOT EXISTS btree_gist;
CREATE TABLE IF NOT EXISTS schema_versions(version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS login_attempt_limits(
 bucket text PRIMARY KEY, attempts integer NOT NULL CHECK(attempts > 0), expires_at timestamptz NOT NULL
);
CREATE INDEX IF NOT EXISTS login_attempt_limits_expiry_idx ON login_attempt_limits(expires_at);
CREATE TABLE IF NOT EXISTS users(
 user_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), email varchar(255) NOT NULL UNIQUE,
 password_hash varchar(255) NOT NULL, role varchar(20) NOT NULL CHECK(role IN ('ADMIN','STUDENT')),
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS categories(
 category_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), code varchar(20) NOT NULL UNIQUE, name varchar(100) NOT NULL,
 default_capacity int NOT NULL CHECK(default_capacity>0), default_hourly_rate int NOT NULL CHECK(default_hourly_rate>=0)
);
CREATE TABLE IF NOT EXISTS study_spaces(
 space_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), name varchar(100) NOT NULL, location varchar(255) NOT NULL,
 category_id uuid NOT NULL REFERENCES categories, capacity int NOT NULL DEFAULT 1 CHECK(capacity>0),
 hourly_rate int NOT NULL DEFAULT 0 CHECK(hourly_rate>=0), is_active bool NOT NULL DEFAULT true,
 grid_rows int NOT NULL DEFAULT 4 CHECK(grid_rows BETWEEN 1 AND 20),
 grid_cols int NOT NULL DEFAULT 7 CHECK(grid_cols BETWEEN 1 AND 15),
 aisle_col int NOT NULL DEFAULT 4 CHECK(aisle_col BETWEEN 0 AND grid_cols),
 entrance_col int NOT NULL DEFAULT 4 CHECK(entrance_col BETWEEN 1 AND grid_cols)
);
CREATE TABLE IF NOT EXISTS equipment(
 equipment_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), name varchar(100) NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS space_equipment(
 space_id uuid REFERENCES study_spaces, equipment_id uuid REFERENCES equipment, PRIMARY KEY(space_id,equipment_id)
);
CREATE TABLE IF NOT EXISTS seats(
 seat_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), space_id uuid NOT NULL REFERENCES study_spaces,
 seat_code varchar(30) NOT NULL, is_active bool NOT NULL DEFAULT true, row_no int NOT NULL,
 col_no int NOT NULL, UNIQUE(space_id,seat_code)
);
CREATE TABLE IF NOT EXISTS opening_hours(
 opening_hours_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), space_id uuid NOT NULL REFERENCES study_spaces,
 weekday int NOT NULL CHECK(weekday BETWEEN 1 AND 7), open_time time NOT NULL, close_time time NOT NULL,
 CHECK(close_time>open_time), UNIQUE(space_id,weekday)
);
CREATE TABLE IF NOT EXISTS reservations(
 reservation_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), user_id uuid NOT NULL REFERENCES users,
 seat_id uuid NOT NULL REFERENCES seats, start_at timestamptz NOT NULL, end_at timestamptz NOT NULL,
 status varchar(20) NOT NULL DEFAULT 'RESERVED', created_at timestamptz NOT NULL DEFAULT now(),
 amount int NOT NULL DEFAULT 0 CHECK(amount>=0), party_size int NOT NULL DEFAULT 1 CHECK(party_size>=1),
 CONSTRAINT campus_reservation_status CHECK(status IN ('RESERVED','CANCELLED','NO_SHOW')),
 CHECK(end_at>start_at)
);
CREATE TABLE IF NOT EXISTS wallets(
 user_id uuid PRIMARY KEY REFERENCES users, balance int NOT NULL DEFAULT 0 CHECK(balance>=0)
);
CREATE TABLE IF NOT EXISTS payment_orders(
 order_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), user_id uuid NOT NULL REFERENCES users,
 amount int NOT NULL CHECK(amount>0), status varchar(20) NOT NULL DEFAULT 'PENDING' CHECK(status IN ('PENDING','PAID','CANCELLED')),
 provider varchar(20) NOT NULL DEFAULT 'DEMO' CHECK(provider='DEMO'), request_key varchar(80) NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(), paid_at timestamptz, UNIQUE(user_id,request_key)
);
CREATE TABLE IF NOT EXISTS wallet_transactions(
 transaction_id uuid PRIMARY KEY DEFAULT gen_random_uuid(), user_id uuid NOT NULL REFERENCES users,
 amount int NOT NULL, kind varchar(20) NOT NULL, reference varchar(100) NOT NULL UNIQUE,
 reservation_id uuid REFERENCES reservations, order_id uuid REFERENCES payment_orders,
 created_at timestamptz NOT NULL DEFAULT now(),
 CHECK((kind='BOOKING' AND amount<0) OR (kind IN ('TOPUP','REFUND') AND amount>0))
);
CREATE TABLE IF NOT EXISTS attendance(
 reservation_id uuid PRIMARY KEY REFERENCES reservations, checked_in_at timestamptz NOT NULL, checked_out_at timestamptz
);
