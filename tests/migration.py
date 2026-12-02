"""Migration checks against an empty, disposable PostgreSQL database."""
import json
import os
from unittest.mock import patch

import psycopg
from psycopg.rows import dict_row

from db import PLAN, hash_password, initialize

LEGACY = """
CREATE TABLE users(user_id uuid PRIMARY KEY, email varchar(255) UNIQUE NOT NULL,
    password_hash varchar(255) NOT NULL, role varchar(20) NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE study_spaces(space_id uuid PRIMARY KEY, name varchar(100) NOT NULL, location varchar(255) NOT NULL,
    is_active bool NOT NULL DEFAULT true, category varchar(20), equipment varchar(500), hourly_rate int);
CREATE TABLE seats(seat_id uuid PRIMARY KEY,space_id uuid NOT NULL REFERENCES study_spaces,
    seat_code varchar(30) NOT NULL,is_active bool NOT NULL DEFAULT true,UNIQUE(space_id,seat_code));
CREATE TABLE reservations(reservation_id uuid PRIMARY KEY,user_id uuid NOT NULL REFERENCES users,
    seat_id uuid NOT NULL REFERENCES seats,start_at timestamptz NOT NULL,end_at timestamptz NOT NULL,
    status varchar(20) NOT NULL DEFAULT 'RESERVED' CHECK(status IN ('RESERVED','CANCELLED')),
    amount int NOT NULL DEFAULT 0,created_at timestamptz NOT NULL DEFAULT now());
"""

with psycopg.connect(os.environ["DATABASE_URL"],row_factory=dict_row) as db:
    db.execute(LEGACY)
    uid=db.execute("""INSERT INTO users(user_id,email,password_hash,role)
        VALUES(gen_random_uuid(),'legacy@campus.example.com',%s,'STUDENT') RETURNING user_id""",
        (hash_password("LegacySample2026"),)).fetchone()["user_id"]
    sid=db.execute("""INSERT INTO study_spaces(space_id,name,location,category,equipment,hourly_rate)
        VALUES(gen_random_uuid(),'既有研究室','二樓','ROOM2','白板，插座、白板',77) RETURNING space_id""").fetchone()["space_id"]
    for code in ["Z02","Z01"]:
        seat=db.execute("""INSERT INTO seats(seat_id,space_id,seat_code)
            VALUES(gen_random_uuid(),%s,%s) RETURNING seat_id""",(sid,code)).fetchone()["seat_id"]
    rid=db.execute("""INSERT INTO reservations(reservation_id,user_id,seat_id,start_at,end_at,status,amount)
        VALUES(gen_random_uuid(),%s,%s,'2030-12-12T09:00:00+08:00','2030-12-12T10:00:00+08:00','CANCELLED',77)
        RETURNING reservation_id""",(uid,seat)).fetchone()["reservation_id"]
with psycopg.connect(os.environ["DATABASE_URL"],row_factory=dict_row) as db:
    initialize(db)
    first=db.execute("""SELECT s.name,s.location,c.code,s.capacity,hourly_rate FROM study_spaces s
        JOIN categories c USING(category_id) WHERE space_id=%s""",(sid,)).fetchone()
    assert first=={"name":"既有研究室","location":"二樓","code":"ROOM2","capacity":2,"hourly_rate":77}
    gear=db.execute("""SELECT name FROM equipment JOIN space_equipment USING(equipment_id)
        WHERE space_id=%s ORDER BY name""",(sid,)).fetchall()
    assert {r["name"] for r in gear}=={"白板","插座"}
    assert db.execute("SELECT row_no,col_no FROM seats WHERE seat_id=%s",(seat,)).fetchone()=={"row_no":1,"col_no":1}
    r=db.execute("SELECT seat_id,status,amount,party_size FROM reservations WHERE reservation_id=%s",(rid,)).fetchone()
    assert r=={"seat_id":seat,"status":"CANCELLED","amount":77,"party_size":1}
    db.execute("UPDATE study_spaces SET hourly_rate=89,location='三樓' WHERE space_id=%s",(sid,))
with psycopg.connect(os.environ["DATABASE_URL"],row_factory=dict_row) as db:
    initialize(db)
    assert db.execute("SELECT count(*) AS total FROM seats").fetchone()["total"]==2
    assert db.execute("SELECT count(*) AS total FROM reservations").fetchone()["total"]==1
    final=db.execute("SELECT location,hourly_rate FROM study_spaces WHERE space_id=%s",(sid,)).fetchone()
    assert final=={"location":"三樓","hourly_rate":89}
print("通過 PostgreSQL 舊資料升級與重跑驗收")

# V2 匹配區才擴充，客製區與歷史資料保留。
baseline = {}
with psycopg.connect(os.environ["DATABASE_URL"],row_factory=dict_row) as db:
    for zone,name,code,*_ in PLAN[:2]:
        row = db.execute("""INSERT INTO study_spaces(name,location,category_id,capacity,hourly_rate)
            SELECT %s,%s,category_id,default_capacity,default_hourly_rate FROM categories WHERE code=%s
            RETURNING *""",(name,"V2 示範位置",code)).fetchone()
        sample=db.execute("""INSERT INTO seats(space_id,seat_code,row_no,col_no)
             VALUES(%s,%s,1,1) RETURNING *""",(row["space_id"],zone+"01")).fetchone()
        baseline[zone]={
            **{key:row[key] for key in ("name","location","capacity","hourly_rate","is_active","grid_rows",
                                        "grid_cols","aisle_col","entrance_col")},
            "category":code,"equipment":[],
            "seats":[{key:sample[key] for key in ("seat_code","row_no","col_no","is_active")}],
        }
        if zone=="A":
            original=sample
        else:
            db.execute("UPDATE study_spaces SET location='自訂位置' WHERE space_id=%s",(row["space_id"],))

with patch.dict(os.environ,{"LEGACY_V2_BASELINE":json.dumps(baseline)}):
    for _ in range(2):
        with psycopg.connect(os.environ["DATABASE_URL"],row_factory=dict_row) as db:
            initialize(db)
            spaces=db.execute("""SELECT s.name,s.location,count(t.seat_id) AS seats
                FROM study_spaces s JOIN seats t USING(space_id)
                WHERE s.name=ANY(%s) GROUP BY s.space_id ORDER BY count(t.seat_id) DESC""",
                ([baseline["A"]["name"],baseline["B"]["name"]],)).fetchall()
            assert [s["seats"] for s in spaces]==[24,1]
            assert spaces[1]["location"]=="自訂位置"
            assert db.execute("SELECT * FROM seats WHERE seat_id=%s",(original["seat_id"],)).fetchone()==original
print("通過 V2 示範區匹配擴充、客製保留與重跑驗收")
