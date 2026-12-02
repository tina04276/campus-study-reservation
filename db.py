import json
import os
import re
import secrets
from pathlib import Path

import bcrypt
from email_validator import validate_email
from psycopg import sql

ROOT = Path(__file__).parent
CATEGORIES = [
    ("GENERAL", "一般座位", 1, 20), ("VIP", "VIP 座位", 1, 35),
    ("ROOM2", "雙人研究室", 2, 60), ("ROOM4", "四人研究室", 4, 100),
]
PLAN = [
    ("A", "西北安靜自習區", "GENERAL", 4, 7, 4, 24, ["Wi-Fi","每席插座","閱讀燈","桌面隔板"]),
    ("B", "西南VIP專注區", "VIP", 2, 7, 4, 12, ["Wi-Fi","插座","高隔板","加寬桌面","人體工學椅"]),
    ("C", "東北雙人討論區", "ROOM2", 1, 5, 3, 4, ["雙人桌","白板","插座","可關閉房門"]),
    ("D", "東南四人協作區", "ROOM4", 1, 3, 3, 2, ["四人桌","白板","顯示器","插座","可關閉房門"]),
]
LOCATIONS = {"A": "學習中心 1F · 西北", "B": "學習中心 1F · 西南",
             "C": "學習中心 1F · 東北", "D": "學習中心 1F · 東南"}



TEACHER_EMAIL = "teacher-demo@campus.example.com"
TEACHER_MANAGED = "teacher-demo-managed-v1"
LEGACY_DEMO_USERS = ("admin@example.edu", "student@example.edu")
LEGACY_PLAN_NAMES = {
    "GENERAL": "一般自習區（示範）", "VIP": "VIP 自習區（示範）",
    "ROOM2": "雙人研究室（示範）", "ROOM4": "四人研究室（示範）",
}


def original_v2_plan():
    baseline = {}
    for (zone,_,category,*_), (_,_,capacity,rate), count in zip(PLAN,CATEGORIES,(8,6,2,2)):
        gear = ["Wi-Fi","插座","閱讀燈"] + (["白板"] if capacity>1 else [])
        baseline[zone] = {
            "name":LEGACY_PLAN_NAMES[category],"category":category,"location":"校園學習中心 · 示範配置",
            "hourly_rate":rate,"capacity":capacity,"equipment":sorted(gear),"is_active":True,
            "grid_rows":4,"grid_cols":7,"aisle_col":4,"entrance_col":4,
            "seats":[dict(seat_code=f"{category}-{i:02}",row_no=r,col_no=c,is_active=True)
                     for i,(r,c) in enumerate(coordinates(4,7,4)[:count],1)],
        }
    return baseline

def hash_password(password):
    if len(password) < 8 or len(password.encode()) > 72:
        raise ValueError("密碼至少 8 字元，UTF-8 最多 72 位元組")
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=10)).decode()


def equipment_set(db, space_id, names):
    db.execute("DELETE FROM space_equipment WHERE space_id=%s", (space_id,))
    for name in sorted(set(names)):
        db.execute("INSERT INTO equipment(name) VALUES(%s) ON CONFLICT DO NOTHING", (name,))
        db.execute("""INSERT INTO space_equipment SELECT %s,equipment_id FROM equipment
                      WHERE name=%s ON CONFLICT DO NOTHING""", (space_id, name))


def coordinates(rows, cols, aisle):
    return [(r,c) for r in range(1,rows+1) for c in range(1,cols+1) if c != aisle]


def migrate(db):
    columns = {row["column_name"] for row in db.execute(
        """SELECT column_name FROM information_schema.columns
           WHERE table_schema=current_schema() AND table_name='study_spaces'""")}
    db.execute("""ALTER TABLE study_spaces
        ADD COLUMN IF NOT EXISTS category_id uuid REFERENCES categories,
        ADD COLUMN IF NOT EXISTS capacity int NOT NULL DEFAULT 1 CHECK(capacity>0),
        ADD COLUMN IF NOT EXISTS hourly_rate int NOT NULL DEFAULT 0 CHECK(hourly_rate>=0),
        ADD COLUMN IF NOT EXISTS grid_rows int NOT NULL DEFAULT 4 CHECK(grid_rows BETWEEN 1 AND 20),
        ADD COLUMN IF NOT EXISTS grid_cols int NOT NULL DEFAULT 7 CHECK(grid_cols BETWEEN 1 AND 15),
        ADD COLUMN IF NOT EXISTS aisle_col int NOT NULL DEFAULT 4,
        ADD COLUMN IF NOT EXISTS entrance_col int NOT NULL DEFAULT 4;
        ALTER TABLE seats ADD COLUMN IF NOT EXISTS row_no int NOT NULL DEFAULT 0,
                          ADD COLUMN IF NOT EXISTS col_no int NOT NULL DEFAULT 0;
        ALTER TABLE reservations ADD COLUMN IF NOT EXISTS amount int NOT NULL DEFAULT 0 CHECK(amount>=0),
                                 ADD COLUMN IF NOT EXISTS party_size int NOT NULL DEFAULT 1 CHECK(party_size>=1);
        ALTER TABLE seats ALTER COLUMN seat_id SET DEFAULT gen_random_uuid();
        ALTER TABLE users ALTER COLUMN user_id SET DEFAULT gen_random_uuid();
        ALTER TABLE study_spaces ALTER COLUMN space_id SET DEFAULT gen_random_uuid();
        ALTER TABLE opening_hours ALTER COLUMN opening_hours_id SET DEFAULT gen_random_uuid();
        ALTER TABLE reservations ALTER COLUMN reservation_id SET DEFAULT gen_random_uuid();
        ALTER TABLE payment_orders ALTER COLUMN order_id SET DEFAULT gen_random_uuid();
        ALTER TABLE wallet_transactions ALTER COLUMN transaction_id SET DEFAULT gen_random_uuid();
        """)
    db.execute("""UPDATE study_spaces SET hourly_rate=0 WHERE hourly_rate IS NULL;
                  ALTER TABLE study_spaces ALTER COLUMN hourly_rate SET NOT NULL;
                  ALTER TABLE study_spaces ALTER COLUMN hourly_rate SET DEFAULT 0""")
    if "category" in columns:
        unknown = db.execute("""SELECT category FROM study_spaces WHERE category IS NOT NULL
                             AND NOT EXISTS (SELECT 1 FROM categories WHERE code=study_spaces.category)""").fetchone()
        if unknown:
            raise ValueError("存在無法對應的舊分類")
        db.execute("""UPDATE study_spaces s SET category_id=c.category_id FROM categories c
                      WHERE s.category_id IS NULL AND c.code=coalesce(s.category,'GENERAL')""")
        if "capacity" not in columns:
            db.execute("""UPDATE study_spaces s SET capacity=c.default_capacity FROM categories c
                          WHERE c.category_id=s.category_id""")
    db.execute("""UPDATE study_spaces SET category_id=(SELECT category_id FROM categories WHERE code='GENERAL')
                  WHERE category_id IS NULL""")
    db.execute("ALTER TABLE study_spaces ALTER COLUMN category_id SET NOT NULL")
    if "equipment" in columns:
        for space in db.execute("SELECT space_id,equipment FROM study_spaces"):
            for name in set(filter(None, (part.strip() for part in re.split(r"[,，、;；\n]+", space["equipment"] or "")))):
                db.execute("INSERT INTO equipment(name) VALUES(%s) ON CONFLICT DO NOTHING", (name,))
                db.execute("""INSERT INTO space_equipment SELECT %s,equipment_id FROM equipment
                              WHERE name=%s ON CONFLICT DO NOTHING""", (space["space_id"],name))
    for space in db.execute("SELECT * FROM study_spaces"):
        sid = space["space_id"]
        seats = db.execute("SELECT * FROM seats WHERE space_id=%s ORDER BY seat_code", (sid,)).fetchall()
        occupied = {(s["row_no"],s["col_no"]) for s in seats if s["row_no"] > 0 and s["col_no"] > 0}
        pending = [s for s in seats if s["row_no"] <= 0 or s["col_no"] <= 0]
        rows = space["grid_rows"]
        while True:
            available = [p for p in coordinates(rows,space["grid_cols"],space["aisle_col"]) if p not in occupied]
            if len(available) >= len(pending):
                break
            if rows == 20:
                raise ValueError("舊座位超出配置上限")
            rows += 1
        if rows != space["grid_rows"]:
            db.execute("UPDATE study_spaces SET grid_rows=%s WHERE space_id=%s", (rows,sid))
        if not 1 <= space["entrance_col"] <= space["grid_cols"] or not 0 <= space["aisle_col"] <= space["grid_cols"]:
            raise ValueError("舊入口或走道配置無效")
        valid = set(coordinates(rows,space["grid_cols"],space["aisle_col"]))
        if any(s["is_active"] and s not in pending and (s["row_no"],s["col_no"]) not in valid for s in seats):
            raise ValueError("舊座位座標無效")
        for seat,(r,c) in zip(pending,available):
            db.execute("UPDATE seats SET row_no=%s,col_no=%s WHERE seat_id=%s", (r,c,seat["seat_id"]))
    for constraint in db.execute("""SELECT conname FROM pg_constraint
        WHERE conrelid='reservations'::regclass AND contype='c'
          AND pg_get_constraintdef(oid) LIKE '%%status%%' AND pg_get_constraintdef(oid) NOT LIKE '%%NO_SHOW%%'"""):
        db.execute(sql.SQL("ALTER TABLE reservations DROP CONSTRAINT {}").format(sql.Identifier(constraint["conname"])))
    db.execute("""DO $$ BEGIN
      IF NOT EXISTS(SELECT 1 FROM pg_constraint WHERE conrelid='reservations'::regclass AND conname='campus_reservation_status') THEN
        ALTER TABLE reservations ADD CONSTRAINT campus_reservation_status CHECK(status IN ('RESERVED','CANCELLED','NO_SHOW'));
      END IF;
      IF NOT EXISTS(SELECT 1 FROM pg_constraint WHERE conrelid='reservations'::regclass AND conname='campus_no_overlap') THEN
        ALTER TABLE reservations ADD CONSTRAINT campus_no_overlap EXCLUDE USING gist
          (seat_id WITH =, tstzrange(start_at,end_at,'[)') WITH &&) WHERE (status='RESERVED');
      END IF;
    END $$;
    DROP INDEX IF EXISTS uq_seats_layout;
    CREATE UNIQUE INDEX IF NOT EXISTS campus_seat_position ON seats(space_id,row_no,col_no)
        WHERE is_active=TRUE AND row_no>0 AND col_no>0;
    CREATE INDEX IF NOT EXISTS campus_reservation_user ON reservations(user_id,start_at DESC);
    CREATE INDEX IF NOT EXISTS campus_noshow ON reservations(start_at) WHERE status='RESERVED';
    ALTER TABLE study_spaces DROP COLUMN IF EXISTS category, DROP COLUMN IF EXISTS equipment;
    INSERT INTO wallets(user_id) SELECT user_id FROM users WHERE role='STUDENT' ON CONFLICT DO NOTHING;
    """)


def seed(db):
    examples = [(zone,name,code,rows,cols,aisle,count,gear,LOCATIONS[zone],None)
                for zone,name,code,rows,cols,aisle,count,gear in PLAN]
    examples += [
        ("E","Library Study Hall","GENERAL",2,5,3,8,["Wi-Fi"],"Library 2F",0),
        ("E","Learning Commons","GENERAL",2,4,2,6,["Wi-Fi"],"Academic Building 1F",0),
    ]
    for zone,name,code,rows,cols,aisle,count,gear,location,rate in examples:
        cat = db.execute("SELECT * FROM categories WHERE code=%s", (code,)).fetchone()
        sid = db.execute("""INSERT INTO study_spaces(name,location,category_id,capacity,hourly_rate,
            grid_rows,grid_cols,aisle_col,entrance_col) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING space_id""",
            (name,location,cat["category_id"],cat["default_capacity"],
             cat["default_hourly_rate"] if rate is None else rate,rows,cols,aisle,aisle)).fetchone()["space_id"]
        equipment_set(db,sid,gear)
        for i,(r,c) in enumerate(coordinates(rows,cols,aisle)[:count],1):
            db.execute("INSERT INTO seats(space_id,seat_code,row_no,col_no) VALUES(%s,%s,%s,%s)",
                       (sid,f"{zone}{i:02}",r,c))
        db.execute("""INSERT INTO opening_hours(space_id,weekday,open_time,close_time)
                      SELECT %s,d,'08:00','22:00' FROM generate_series(1,7) d""", (sid,))



def expand_legacy_plan(db, baseline):
    """Apply the plan only where the site's complete V2 configuration still matches."""
    for zone,name,code,rows,cols,aisle,count,gear in PLAN:
        expected = baseline.get(zone)
        if not expected:
            continue
        expected_name = expected.get("name")
        if expected_name not in (name,LEGACY_PLAN_NAMES[code]):
            continue
        spaces = db.execute("""SELECT s.*,c.code AS category,
            ARRAY(SELECT e.name FROM equipment e JOIN space_equipment se USING(equipment_id)
                  WHERE se.space_id=s.space_id ORDER BY e.name) AS equipment
            FROM study_spaces s JOIN categories c USING(category_id) WHERE s.name=%s AND c.code=%s""",
            (expected_name,code)).fetchall()
        if len(spaces)!=1:
            continue
        space = spaces[0]
        sid = space["space_id"]
        seats = db.execute("""SELECT seat_code,row_no,col_no,is_active FROM seats
                              WHERE space_id=%s ORDER BY seat_code""",(sid,)).fetchall()
        fields = ("name","category","location","hourly_rate","capacity","equipment","is_active",
                  "grid_rows","grid_cols","aisle_col","entrance_col")
        actual = {**{field:space[field] for field in fields},"seats":seats}
        actual["equipment"] = sorted(actual["equipment"])
        if actual!=expected or not space["is_active"] or any(not t["is_active"] for t in seats):
            continue
        positions = coordinates(rows,cols,aisle)
        used = {(t["row_no"],t["col_no"]) for t in seats}
        empty = [p for p in positions if p not in used]
        needed = count-len(seats)
        if needed<0 or not used.issubset(positions) or len(empty)<needed:
            continue
        used_codes = {t["seat_code"] for t in seats}
        new_codes = (f"{zone}{i:02}" for i in range(1,301))
        new_codes = (c for c in new_codes if c not in used_codes)
        db.execute("""UPDATE study_spaces SET location=%s,grid_rows=%s,grid_cols=%s,aisle_col=%s,
                      entrance_col=%s WHERE space_id=%s""",(LOCATIONS[zone],rows,cols,aisle,aisle,sid))
        equipment_set(db,sid,gear)
        for code,(r,c) in zip(new_codes,empty[:needed]):
            db.execute("INSERT INTO seats(space_id,seat_code,row_no,col_no) VALUES(%s,%s,%s,%s)",
                       (sid,code,r,c))


def retire_published_passwords(db):
    marker = "retire-v2-public-passwords"
    if db.execute("SELECT 1 FROM schema_versions WHERE version=%s",(marker,)).fetchone():
        return
    for email in LEGACY_DEMO_USERS:
        account = db.execute("SELECT user_id,password_hash FROM users WHERE email=%s",(email,)).fetchone()
        # V2 publicly documented these two initial passwords. Keep account IDs and customized hashes.
        published = (email.split("@",1)[0]+"123").encode()
        if account and bcrypt.checkpw(published,account["password_hash"].encode()):
            db.execute("UPDATE users SET password_hash=%s WHERE user_id=%s",
                       (hash_password(secrets.token_urlsafe(32)),account["user_id"]))
    db.execute("INSERT INTO schema_versions(version) VALUES(%s)",(marker,))


def bootstrap_accounts(db):
    admin_email = os.getenv("ADMIN_EMAIL","").strip().lower()
    admin_password = os.getenv("ADMIN_PASSWORD")
    if admin_email and admin_password:
        admin_email = validate_email(admin_email,check_deliverability=False).normalized.lower()
        if admin_email in (*LEGACY_DEMO_USERS,TEACHER_EMAIL):
            raise ValueError("ADMIN_EMAIL must be a private administrator account")
        existing = db.execute("SELECT role FROM users WHERE email=%s",(admin_email,)).fetchone()
        if existing and existing["role"]!="ADMIN":
            raise ValueError("ADMIN_EMAIL already belongs to a non-admin account")
        if not existing:
            db.execute("INSERT INTO users(email,password_hash,role) VALUES(%s,%s,'ADMIN')",
                       (admin_email,hash_password(admin_password)))

    password = os.getenv("TEACHER_DEMO_PASSWORD")
    managed = db.execute("SELECT 1 FROM schema_versions WHERE version=%s",(TEACHER_MANAGED,)).fetchone()
    if not password and not managed:
        return
    if password and not 20<=len(password.encode())<=72:
        raise ValueError("TEACHER_DEMO_PASSWORD must use 20 to 72 UTF-8 bytes")
    if password and admin_password and secrets.compare_digest(password.encode(),admin_password.encode()):
        raise ValueError("The administrator and teacher demo must use different passwords")
    account = db.execute("SELECT * FROM users WHERE email=%s FOR UPDATE",(TEACHER_EMAIL,)).fetchone()
    if account and (not managed or account["role"]!="STUDENT"):
        raise ValueError("The reserved teacher demo email conflicts with an existing account")
    if not account:
        account = db.execute("INSERT INTO users(email,password_hash,role) VALUES(%s,%s,'STUDENT') RETURNING *",
                             (TEACHER_EMAIL,hash_password(password or secrets.token_urlsafe(32)))).fetchone()
        db.execute("INSERT INTO schema_versions(version) VALUES(%s) ON CONFLICT DO NOTHING",(TEACHER_MANAGED,))
    elif not password or not bcrypt.checkpw(password.encode(),account["password_hash"].encode()):
        db.execute("UPDATE users SET password_hash=%s WHERE user_id=%s",
                   (hash_password(password or secrets.token_urlsafe(32)),account["user_id"]))
    db.execute("INSERT INTO wallets(user_id,balance) VALUES(%s,0) ON CONFLICT DO NOTHING",(account["user_id"],))

def initialize(db):
    db.execute("SELECT pg_advisory_xact_lock(538246110)")
    fresh = db.execute("SELECT to_regclass('study_spaces') IS NULL AS fresh").fetchone()["fresh"]
    db.execute((ROOT/"schema.sql").read_text())
    with db.cursor() as cur:
        cur.executemany("""INSERT INTO categories(code,name,default_capacity,default_hourly_rate)
                           VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING""", CATEGORIES)
    if not db.execute("SELECT 1 FROM schema_versions WHERE version='campus-v3.2'").fetchone():
        migrate(db)
        if fresh:
            seed(db)
        db.execute("INSERT INTO schema_versions(version) VALUES('campus-v3.2')")
    baseline = os.getenv("LEGACY_V2_BASELINE")
    if not db.execute("SELECT 1 FROM schema_versions WHERE version='v3-space-plan'").fetchone():
        if baseline or db.execute("SELECT 1 FROM schema_versions WHERE version='v2-demo-spaces'").fetchone():
            expand_legacy_plan(db,json.loads(baseline) if baseline else original_v2_plan())
            db.execute("INSERT INTO schema_versions(version) VALUES('v3-space-plan')")
    retire_published_passwords(db)
    bootstrap_accounts(db)
