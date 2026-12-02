import hmac
import math
import os
import re
from contextlib import asynccontextmanager
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import bcrypt
import jwt
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from psycopg import errors
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
from pydantic import BaseModel, EmailStr, Field, field_validator

from db import LEGACY_PLAN_NAMES, PLAN, ROOT, TEACHER_EMAIL, coordinates, equipment_set, hash_password, initialize

TAIPEI = ZoneInfo("Asia/Taipei")
UTC = timezone.utc
MIN30 = timedelta(minutes=30)
MIN15 = timedelta(minutes=15)
Status = Literal["RESERVED","CANCELLED","NO_SHOW"]
Category = Literal["GENERAL","VIP","ROOM2","ROOM4"]
bearer = HTTPBearer(auto_error=False)
ZONES = {(label,code): zone for zone,name,code,*_ in PLAN for label in (name,LEGACY_PLAN_NAMES[code])}
LOGIN_WINDOW_SECONDS = 600
LOGIN_LIMIT_PER_CLIENT = 40
LOGIN_LIMIT_PER_ACCOUNT = 12
CREDENTIAL_PATHS = {"/api/auth/login", "/api/login", "/api/admin/users"}
APP_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; img-src 'self' data:; object-src 'none'; "
    "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
)


@asynccontextmanager
async def lifespan(app):
    secret = os.environ["JWT_SECRET"]
    if len(secret.encode()) < 32:
        raise ValueError("JWT_SECRET must have at least 32 bytes")
    app.state.secret = secret
    demo_password = os.getenv("TEACHER_DEMO_PASSWORD")
    app.state.teacher_session_tag = (hmac.digest(secret.encode(),b"teacher-demo:"+demo_password.encode(),"sha256").hex()
                                     if demo_password else None)
    app.state.dummy_password_hash = hash_password(os.urandom(32).hex()).encode()
    with ConnectionPool(os.environ["DATABASE_URL"], min_size=1, max_size=12,
                        kwargs={"row_factory":dict_row,"options":"-c timezone=UTC"}, open=False) as pool:
        with pool.connection() as db:
            initialize(db)
        app.state.pool = pool
        yield


app = FastAPI(title="校園自習空間預約系統", lifespan=lifespan)


@app.middleware("http")
async def secure_response(request, call_next):
    response = await call_next(request)
    headers = response.headers
    headers["X-Content-Type-Options"] = "nosniff"
    headers["X-Frame-Options"] = "DENY"
    headers["Referrer-Policy"] = "no-referrer"
    if request.url.scheme == "https" or os.getenv("RENDER") == "true":
        headers["Strict-Transport-Security"] = "max-age=31536000"
    if request.url.path == "/" or request.url.path.startswith("/api/"):
        headers["Content-Security-Policy"] = APP_CSP
        headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(RequestValidationError)
async def invalid_request(request, exc):
    if request.method == "POST" and request.url.path in CREDENTIAL_PATHS:
        return JSONResponse({"detail": "請檢查 Email 與密碼格式"}, status_code=422)
    return await request_validation_exception_handler(request, exc)


def fail(code, detail):
    raise HTTPException(code,detail)


@app.exception_handler(errors.UniqueViolation)
@app.exception_handler(errors.ExclusionViolation)
async def conflict(request, exc):
    return JSONResponse({"detail":"資料已存在、座標已占用，或預約時段重疊"},409)


def user(request: Request, token: HTTPAuthorizationCredentials | None = Depends(bearer)):
    try:
        claims = jwt.decode(token.credentials if token else "", request.app.state.secret,
                            algorithms=["HS256"], options={"require":["exp","user_id","role"]})
        tag = claims.get("teacher_session")
        if tag is not None and (not isinstance(tag,str) or not request.app.state.teacher_session_tag
                               or not hmac.compare_digest(tag,request.app.state.teacher_session_tag)):
            fail(401,"老師試用帳號已更新，請重新登入")
        return {"user_id":UUID(claims["user_id"]),"role":claims["role"]}
    except (jwt.InvalidTokenError, ValueError, TypeError):
        fail(401,"請重新登入")


def student(account=Depends(user)):
    if account["role"] != "STUDENT":
        fail(403,"限學生操作")
    return account["user_id"]


def admin(account=Depends(user)):
    if account["role"] != "ADMIN":
        fail(403,"限管理者操作")


def now():
    return datetime.now(UTC)


def sweep(pool):
    # Lock candidate rows in one statement, then inspect attendance using a fresh snapshot.
    with pool.connection() as db:
        cutoff = now()-MIN15
        ids = [r["reservation_id"] for r in db.execute("""SELECT r.reservation_id FROM reservations r
            WHERE r.status='RESERVED' AND r.start_at < %s
              AND NOT EXISTS(SELECT 1 FROM attendance a WHERE a.reservation_id=r.reservation_id)
            ORDER BY r.reservation_id FOR UPDATE OF r""", (cutoff,))]
        if ids:
            db.execute("""UPDATE reservations r SET status='NO_SHOW' WHERE r.reservation_id=ANY(%s)
                AND NOT EXISTS(SELECT 1 FROM attendance a WHERE a.reservation_id=r.reservation_id)""", (ids,))


def booking_db(request: Request):
    pool = request.app.state.pool
    sweep(pool)
    with pool.connection() as db:
        yield db


def database(request: Request):
    with request.app.state.pool.connection() as db:
        yield db


def wire(row):
    return {key: value.astimezone(UTC).isoformat().replace("+00:00","Z")
            if isinstance(value,datetime) else value for key,value in row.items()}


def required(db, query, args=(), message="找不到資料"):
    row = db.execute(query,args).fetchone()
    if not row:
        fail(404,message)
    return row


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(max_length=72)


class Booking(BaseModel):
    seat_id: UUID
    start_at: datetime
    end_at: datetime
    party_size: int = Field(default=1,ge=1)
    expected_amount: int | None = Field(default=None,ge=0)

    @field_validator("start_at", "end_at", mode="before")
    @classmethod
    def timestamp_format(cls, value):
        if not isinstance(value,str) or not re.fullmatch(
                r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|\+08:00)", value):
            raise ValueError("時間須使用 RFC 3339，並附 Z 或 +08:00")
        return value


class Topup(BaseModel):
    amount: int = Field(ge=50,le=10000)
    request_key: str = Field(min_length=1,max_length=80)


class Space(BaseModel):
    name: str = Field(min_length=1,max_length=100)
    location: str = Field(min_length=1,max_length=255)
    category: Category
    capacity: int | None = Field(default=None,ge=1,le=2147483647)
    hourly_rate: int | None = Field(default=None,ge=0,le=2147483647)
    is_active: bool = True
    grid_rows: int = Field(default=4,ge=1,le=20)
    grid_cols: int = Field(default=7,ge=1,le=15)
    aisle_col: int = Field(default=4,ge=0,le=15)
    entrance_col: int = Field(default=4,ge=1,le=15)
    equipment: list[str] = Field(default_factory=list,max_length=100)


class Seat(BaseModel):
    seat_code: str = Field(min_length=1,max_length=30)
    row_no: int = Field(default=0,ge=0,le=20)
    col_no: int = Field(default=0,ge=0,le=15)
    is_active: bool = True


class Hours(BaseModel):
    open_time: time
    close_time: time


@app.get("/api/health")
def health(db=Depends(database,scope="function")):
    db.execute("SELECT 1")
    return {"status":"ok"}


def login_slot(db, secret, scope, identity, maximum):
    bucket = hmac.digest(secret.encode(), f"{scope}:{identity}".encode(), "sha256").hex()
    accepted = db.execute("""INSERT INTO login_attempt_limits(bucket,attempts,expires_at)
        VALUES(%s,1,now()+make_interval(secs => %s))
        ON CONFLICT(bucket) DO UPDATE SET
            attempts=CASE WHEN login_attempt_limits.expires_at<=now() THEN 1
                          ELSE login_attempt_limits.attempts+1 END,
            expires_at=CASE WHEN login_attempt_limits.expires_at<=now() THEN excluded.expires_at
                            ELSE login_attempt_limits.expires_at END
        WHERE login_attempt_limits.expires_at<=now() OR login_attempt_limits.attempts<%s
        RETURNING bucket""", (bucket, LOGIN_WINDOW_SECONDS, maximum)).fetchone()
    return bucket if accepted else None


@app.post("/api/auth/login")
@app.post("/api/login")
def login(body: Credentials, request: Request):
    email = body.email.lower()
    client = request.client.host if request.client else "unknown"
    pool = request.app.state.pool
    secret = request.app.state.secret
    account_bucket = None
    with pool.connection() as db:
        if login_slot(db, secret, "client", client, LOGIN_LIMIT_PER_CLIENT):
            account_bucket = login_slot(db, secret, "account", email, LOGIN_LIMIT_PER_ACCOUNT)
        account = db.execute("SELECT * FROM users WHERE email=%s",(email,)).fetchone() if account_bucket else None
        db.execute("""DELETE FROM login_attempt_limits WHERE bucket IN (
            SELECT bucket FROM login_attempt_limits WHERE expires_at < now()-interval '1 hour'
            ORDER BY expires_at LIMIT 50 FOR UPDATE SKIP LOCKED)""")
    if account_bucket is None:
        raise HTTPException(429, "登入嘗試次數過多，請稍後再試",
                            headers={"Retry-After": str(LOGIN_WINDOW_SECONDS)})
    try:
        raw = body.password.encode()
    except UnicodeEncodeError:
        fail(401,"Email 或密碼錯誤")
    hashed = account["password_hash"].encode() if account else request.app.state.dummy_password_hash
    if len(raw)>72 or not bcrypt.checkpw(raw,hashed) or not account:
        fail(401,"Email 或密碼錯誤")
    with pool.connection() as db:
        db.execute("DELETE FROM login_attempt_limits WHERE bucket=%s", (account_bucket,))
    claims = {"user_id":str(account["user_id"]),"role":account["role"],"exp":now()+timedelta(hours=2)}
    if email==TEACHER_EMAIL:
        if not request.app.state.teacher_session_tag:
            fail(401,"Email 或密碼錯誤")
        claims["teacher_session"] = request.app.state.teacher_session_tag
    token = jwt.encode(claims,secret,algorithm="HS256")
    return {"access_token":token,"token_type":"bearer","expires_in":7200,
            "role":account["role"],"email":account["email"]}


def interval(start, end):
    if not start.tzinfo or not end.tzinfo:
        fail(422,"開始與結束時間必須含時區")
    a,b = start.astimezone(TAIPEI),end.astimezone(TAIPEI)
    if a.date()!=b.date() or b<=a:
        fail(422,"開始與結束必須為同一天，且結束晚於開始")
    return a,b


def local_window(day, start, end):
    if start.tzinfo or end.tzinfo:
        fail(422,"查詢時間使用臺北當地時間")
    return interval(datetime.combine(day,start,TAIPEI), datetime.combine(day,end,TAIPEI))


def bounds(day):
    return datetime.combine(day,time.min,TAIPEI),datetime.combine(day+timedelta(days=1),time.min,TAIPEI)


SPACE_SELECT = """SELECT s.*,c.code AS category,c.name AS category_name,
  ARRAY(SELECT e.name FROM equipment e JOIN space_equipment se USING(equipment_id)
        WHERE se.space_id=s.space_id ORDER BY e.name) AS equipment FROM study_spaces s JOIN categories c USING(category_id)"""


def spaces_snapshot(db, include_inactive=False, window=None, category=None):
    db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
    spaces = db.execute(SPACE_SELECT+" WHERE (s.is_active OR %s) ORDER BY s.name",
                        (include_inactive,)).fetchall()
    ids = [s["space_id"] for s in spaces]
    seats = db.execute("""SELECT * FROM seats WHERE space_id=ANY(%s) AND (is_active OR %s)
                          ORDER BY row_no,col_no,seat_code""",(ids,include_inactive)).fetchall()
    hours = db.execute("""SELECT * FROM opening_hours WHERE space_id=ANY(%s) ORDER BY weekday""",(ids,)).fetchall()
    occupied = set()
    if window:
        start,end = window
        occupied = {x["seat_id"] for x in db.execute("""SELECT r.seat_id FROM reservations r JOIN seats t USING(seat_id)
            WHERE t.space_id=ANY(%s) AND r.status='RESERVED' AND tstzrange(r.start_at,r.end_at,'[)') &&
            tstzrange(%s,%s,'[)')""",(ids,start,end))}
    by_space = {s["space_id"]:s for s in spaces}
    for space in spaces:
        space.update(plan_zone=ZONES.get((space["name"],space["category"]),"E"), seats=[],
                     opening_hours=[],total_capacity=0,total_units=0)
        if window:
            space.update(available_capacity=0,available_units=0)
    for hour in hours:
        by_space[hour["space_id"]]["opening_hours"].append(hour)
    for seat in seats:
        s = by_space[seat["space_id"]]
        active = s["is_active"] and seat["is_active"]
        s["seats"].append(seat)
        s["total_capacity"] += s["capacity"] if active else 0
        s["total_units"] += int(active)
        if window:
            open_now = any(h["weekday"]==start.isoweekday() and
                           h["open_time"]<=start.time()<end.time()<=h["close_time"]
                           for h in s["opening_hours"])
            seat["is_available"] = active and open_now and seat["seat_id"] not in occupied
            s["available_units"] += int(seat["is_available"])
            s["available_capacity"] += s["capacity"] if seat["is_available"] else 0
        else:
            seat["is_available"] = None
    keys = ["total_capacity","total_units"] + (["available_capacity","available_units"] if window else [])
    zones = [{"plan_zone":z, **{k:sum(s[k] for s in spaces if s["plan_zone"]==z) for k in keys}} for z in "ABCDE"]
    visible = [s for s in spaces if category is None or s["category"]==category]
    return {"spaces":visible,"zones":zones,**{k:sum(s[k] for s in spaces) for k in keys}}


def query_window(day, start_time, end_time):
    if any(v is not None for v in (day,start_time,end_time)):
        if None in (day,start_time,end_time):
            fail(422,"請同時提供日期、開始及結束時間")
        return local_window(day,start_time,end_time)


@app.get("/api/spaces")
def list_spaces(date: date | None=None, start_time: time | None=None, end_time: time | None=None,
                category: Category | None=None, uid=Depends(student), db=Depends(booking_db,scope="function")):
    return spaces_snapshot(db,window=query_window(date,start_time,end_time),category=category)


@app.get("/api/spaces/{space_id}/schedule")
def schedule(space_id: UUID, date: date, uid=Depends(student), db=Depends(booking_db,scope="function")):
    db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
    required(db,"SELECT 1 FROM study_spaces WHERE space_id=%s AND is_active",(space_id,))
    opening = db.execute("SELECT open_time,close_time FROM opening_hours WHERE space_id=%s AND weekday=%s",
                         (space_id,date.isoweekday())).fetchone()
    start,end = bounds(date)
    occupied = db.execute("""SELECT r.seat_id,t.seat_code,r.start_at,r.end_at FROM reservations r
        JOIN seats t USING(seat_id) WHERE t.space_id=%s AND t.is_active AND r.status='RESERVED'
        AND r.start_at<%s AND r.end_at>%s ORDER BY r.start_at""",(space_id,end,start)).fetchall()
    return {"date":date,"opening_hours":opening,"occupied":[wire(r) for r in occupied]}


def lock_wallet(db, uid):
    return required(db,"SELECT * FROM wallets WHERE user_id=%s FOR UPDATE",(uid,),"找不到錢包")


def ledger(db, uid, amount, kind, reservation_id=None, order_id=None):
    db.execute("""INSERT INTO wallet_transactions(user_id,amount,kind,reference,reservation_id,order_id)
        VALUES(%s,%s,%s,%s,%s,%s)""",(uid,amount,kind,f"{kind}:{reservation_id or order_id}",reservation_id,order_id))


@app.post("/api/reservations",status_code=201)
def book(body: Booking, uid=Depends(student), db=Depends(booking_db,scope="function")):
    start,end = interval(body.start_at,body.end_at)
    space = required(db,"""SELECT s.* FROM study_spaces s JOIN seats t USING(space_id)
        WHERE t.seat_id=%s FOR SHARE OF s""",(body.seat_id,))
    seat = required(db,"SELECT * FROM seats WHERE seat_id=%s FOR SHARE",(body.seat_id,))
    if not space["is_active"] or not seat["is_active"]:
        fail(422,"空間或座位已停用")
    if body.party_size>space["capacity"]:
        fail(422,"人數超出此單位容量")
    if end<=now():
        fail(422,"預約時段已結束")
    if not db.execute("""SELECT 1 FROM opening_hours WHERE space_id=%s AND weekday=%s
            AND open_time<=%s AND close_time>=%s""",
            (space["space_id"],start.isoweekday(),start.time(),end.time())).fetchone():
        fail(422,"時段超出開放時間")
    minutes = math.ceil((end-start).total_seconds()/60)
    amount = (space["hourly_rate"]*minutes+59)//60
    if amount>2147483647:
        fail(422,"預約金額超出上限")
    if body.expected_amount is not None and amount!=body.expected_amount:
        fail(409,{"message":"費率已變更，請重新確認","amount":amount})
    if amount:
        lock_wallet(db,uid)
    reservation = db.execute("""INSERT INTO reservations(user_id,seat_id,start_at,end_at,amount,party_size)
        VALUES(%s,%s,%s,%s,%s,%s) RETURNING reservation_id,amount,status""",
        (uid,body.seat_id,start,end,amount,body.party_size)).fetchone()
    if amount:
        if not db.execute("""UPDATE wallets SET balance=balance-%s WHERE user_id=%s AND balance>=%s
                             RETURNING balance""",(amount,uid,amount)).fetchone():
            fail(402,"點數不足")
        ledger(db,uid,-amount,"BOOKING",reservation_id=reservation["reservation_id"])
    return reservation


RESERVATIONS = """SELECT r.*,t.seat_code,s.name AS space_name,s.location,a.checked_in_at,a.checked_out_at
    FROM reservations r JOIN seats t USING(seat_id) JOIN study_spaces s USING(space_id)
    LEFT JOIN attendance a USING(reservation_id)"""


def present(row):
    moment = now()
    status = row["status"]
    active = status=="RESERVED"
    row["attendance_status"] = ("CANCELLED" if status=="CANCELLED" else "NOT_ATTENDED" if status=="NO_SHOW"
        else "CHECKED_OUT" if row["checked_out_at"] else "CHECKED_IN" if row["checked_in_at"] else "WAITING")
    row["payment_status"] = "FREE" if not row["amount"] else "REFUNDED" if status=="CANCELLED" else "PAID"
    row["can_cancel"] = active and not row["checked_in_at"] and moment<=row["start_at"]-MIN30
    row["can_check_in"] = active and not row["checked_in_at"] and row["start_at"]-MIN15<=moment<=row["start_at"]+MIN15 and moment<row["end_at"]
    row["can_check_out"] = active and bool(row["checked_in_at"]) and not row["checked_out_at"]
    return row


@app.get("/api/me/reservations")
def mine(date: date | None=None,status: Status | None=None,uid=Depends(student),db=Depends(booking_db,scope="function")):
    a,b = bounds(date) if date else (None,None)
    return [wire(present(r)) for r in db.execute(RESERVATIONS+""" WHERE r.user_id=%s
        AND (%s::timestamptz IS NULL OR r.start_at>=%s AND r.start_at<%s)
        AND (%s::text IS NULL OR r.status=%s) ORDER BY r.start_at DESC""",(uid,a,a,b,status,status))]


def owner(row, uid):
    if row["user_id"]!=uid:
        fail(403,"只能操作自己的資料")
    return row


@app.get("/api/me/reservations/{reservation_id}")
@app.get("/api/reservations/{reservation_id}")
def detail(reservation_id: UUID,uid=Depends(student),db=Depends(booking_db,scope="function")):
    return wire(present(owner(required(db,RESERVATIONS+" WHERE r.reservation_id=%s",(reservation_id,)),uid)))


def locked_reservation(db, reservation_id, uid):
    owner(required(db,"SELECT * FROM reservations WHERE reservation_id=%s FOR UPDATE",(reservation_id,)),uid)
    return present(required(db,RESERVATIONS+" WHERE r.reservation_id=%s",(reservation_id,)))


@app.delete("/api/reservations/{reservation_id}")
def cancel(reservation_id: UUID,uid=Depends(student),db=Depends(booking_db,scope="function")):
    target = owner(required(db,"SELECT * FROM reservations WHERE reservation_id=%s",(reservation_id,)),uid)
    if target["amount"]:
        lock_wallet(db,uid)
    r = locked_reservation(db,reservation_id,uid)
    if not r["can_cancel"]:
        fail(409,"僅限未報到且距開始至少 30 分鐘的有效預約")
    if r["amount"]:
        db.execute("UPDATE wallets SET balance=balance+%s WHERE user_id=%s",(r["amount"],uid))
        ledger(db,uid,r["amount"],"REFUND",reservation_id=reservation_id)
    db.execute("UPDATE reservations SET status='CANCELLED' WHERE reservation_id=%s",(reservation_id,))
    return wire(present(required(db,RESERVATIONS+" WHERE r.reservation_id=%s",(reservation_id,))))


@app.post("/api/reservations/{reservation_id}/check-in")
def check_in(reservation_id: UUID,uid=Depends(student),db=Depends(booking_db,scope="function")):
    r = locked_reservation(db,reservation_id,uid)
    moment = now()
    if not (r["status"]=="RESERVED" and not r["checked_in_at"] and
            r["start_at"]-MIN15<=moment<=r["start_at"]+MIN15 and moment<r["end_at"]):
        fail(409,"目前無法報到，請確認報到時窗與預約狀態")
    db.execute("INSERT INTO attendance(reservation_id,checked_in_at) VALUES(%s,%s)",(reservation_id,moment))
    return wire(present(required(db,RESERVATIONS+" WHERE r.reservation_id=%s",(reservation_id,))))


@app.post("/api/reservations/{reservation_id}/check-out")
def check_out(reservation_id: UUID,uid=Depends(student),db=Depends(booking_db,scope="function")):
    if not locked_reservation(db,reservation_id,uid)["can_check_out"]:
        fail(409,"僅限已報到且尚未離場的預約")
    db.execute("UPDATE attendance SET checked_out_at=%s WHERE reservation_id=%s",(now(),reservation_id))
    return wire(present(required(db,RESERVATIONS+" WHERE r.reservation_id=%s",(reservation_id,))))


def demo_enabled():
    return os.getenv("PAYMENT_MODE")=="demo"


def require_demo():
    if not demo_enabled():
        fail(503,"目前未開放模擬儲值")


@app.get("/api/me/wallet")
def wallet(uid=Depends(student),db=Depends(database,scope="function")):
    db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
    return {**required(db,"SELECT balance FROM wallets WHERE user_id=%s",(uid,)),
            "demo_enabled":demo_enabled(),
            "transactions":[wire(r) for r in db.execute("SELECT * FROM wallet_transactions WHERE user_id=%s ORDER BY created_at DESC",(uid,))],
            "orders":[wire(r) for r in db.execute("SELECT * FROM payment_orders WHERE user_id=%s ORDER BY created_at DESC",(uid,))]}


@app.post("/api/payments/topups",status_code=201)
def start_topup(body: Topup,uid=Depends(student),db=Depends(database,scope="function")):
    require_demo()
    lock_wallet(db,uid)
    order = db.execute("SELECT * FROM payment_orders WHERE user_id=%s AND request_key=%s",
                       (uid,body.request_key)).fetchone()
    if order:
        if order["amount"]!=body.amount:
            fail(409,"同一請求鍵的金額不同")
        return wire(order)
    return wire(db.execute("""INSERT INTO payment_orders(user_id,amount,request_key,status,provider)
                         VALUES(%s,%s,%s,'PENDING','DEMO') RETURNING *""",(uid,body.amount,body.request_key)).fetchone())


@app.post("/api/payments/topups/{order_id}/confirm")
def confirm(order_id: UUID,uid=Depends(student),db=Depends(database,scope="function")):
    require_demo()
    lock_wallet(db,uid)
    order = owner(required(db,"SELECT * FROM payment_orders WHERE order_id=%s FOR UPDATE",(order_id,)),uid)
    if order["status"]=="PAID":
        return wire(order)
    if order["status"]!="PENDING":
        fail(409,"訂單已取消")
    db.execute("UPDATE wallets SET balance=balance+%s WHERE user_id=%s",(order["amount"],uid))
    ledger(db,uid,order["amount"],"TOPUP",order_id=order_id)
    return wire(db.execute("UPDATE payment_orders SET status='PAID',paid_at=now() WHERE order_id=%s RETURNING *",
                           (order_id,)).fetchone())


@app.delete("/api/payments/topups/{order_id}")
@app.post("/api/payments/topups/{order_id}/cancel")
def cancel_topup(order_id: UUID,uid=Depends(student),db=Depends(database,scope="function")):
    order = owner(required(db,"SELECT * FROM payment_orders WHERE order_id=%s FOR UPDATE",(order_id,)),uid)
    if order["status"]!="PENDING":
        fail(409,"僅可取消待付款訂單")
    return wire(db.execute("UPDATE payment_orders SET status='CANCELLED' WHERE order_id=%s RETURNING *",(order_id,)).fetchone())


@app.get("/api/admin/spaces",dependencies=[Depends(admin)])
def admin_spaces(date: date | None=None,start_time: time | None=None,end_time: time | None=None,db=Depends(booking_db,scope="function")):
    return spaces_snapshot(db,True,query_window(date,start_time,end_time))


@app.get("/api/admin/categories",dependencies=[Depends(admin)])
def categories(db=Depends(database,scope="function")):
    return db.execute("SELECT * FROM categories ORDER BY default_hourly_rate").fetchall()


def lock_space(db, sid):
    return required(db,"SELECT * FROM study_spaces WHERE space_id=%s FOR UPDATE",(sid,),"找不到空間")


def save_space(db, body, sid=None):
    if body.aisle_col>body.grid_cols or body.entrance_col>body.grid_cols:
        fail(422,"入口及走道須位於配置範圍內")
    gear = [x.strip() for x in body.equipment if x.strip()]
    if any(len(x)>100 for x in gear):
        fail(422,"設備名稱最多 100 字元")
    category = required(db,"SELECT * FROM categories WHERE code=%s",(body.category,))
    if sid:
        lock_space(db,sid)
        if db.execute("""SELECT 1 FROM seats WHERE space_id=%s AND is_active AND
                (row_no NOT BETWEEN 1 AND %s OR col_no NOT BETWEEN 1 AND %s OR col_no=%s)""",
                (sid,body.grid_rows,body.grid_cols,body.aisle_col)).fetchone():
            fail(422,"配置或走道會覆蓋既有座位")
    fields = (body.name,body.location,category["category_id"],body.capacity or category["default_capacity"],
        category["default_hourly_rate"] if body.hourly_rate is None else body.hourly_rate,
        body.is_active,body.grid_rows,body.grid_cols,body.aisle_col,body.entrance_col)
    if sid:
        db.execute("""UPDATE study_spaces SET (name,location,category_id,capacity,hourly_rate,is_active,
                      grid_rows,grid_cols,aisle_col,entrance_col)=(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                      WHERE space_id=%s""",(*fields,sid))
    else:
        sid = db.execute("""INSERT INTO study_spaces(name,location,category_id,capacity,hourly_rate,is_active,
            grid_rows,grid_cols,aisle_col,entrance_col) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING space_id""",fields).fetchone()["space_id"]
    equipment_set(db,sid,gear)
    return required(db,SPACE_SELECT+" WHERE s.space_id=%s",(sid,))


@app.post("/api/admin/spaces",status_code=201,dependencies=[Depends(admin)])
def create_space(body: Space,db=Depends(database,scope="function")):
    return save_space(db,body)


@app.put("/api/admin/spaces/{space_id}",dependencies=[Depends(admin)])
def edit_space(space_id: UUID,body: Space,db=Depends(database,scope="function")):
    return save_space(db,body,space_id)


@app.delete("/api/admin/spaces/{space_id}",dependencies=[Depends(admin)])
def disable_space(space_id: UUID,db=Depends(database,scope="function")):
    lock_space(db,space_id)
    return db.execute("UPDATE study_spaces SET is_active=false WHERE space_id=%s RETURNING *",(space_id,)).fetchone()


def save_seat(db, space_id, body, seat_id=None):
    s = lock_space(db,space_id)
    old = required(db,"SELECT * FROM seats WHERE space_id=%s AND seat_id=%s",(space_id,seat_id)) if seat_id else None
    valid = coordinates(s["grid_rows"],s["grid_cols"],s["aisle_col"])
    used = {(r["row_no"],r["col_no"]) for r in db.execute("""SELECT seat_id,row_no,col_no
             FROM seats WHERE space_id=%s AND is_active""",(space_id,)) if r["seat_id"]!=seat_id}
    pos = (body.row_no,body.col_no)
    if pos==(0,0):
        pos = (old["row_no"],old["col_no"]) if old else next((p for p in valid if p not in used),None)
        if pos is None:
            fail(409,"配置已無空位")
    if pos not in valid and (body.is_active or not old or pos!=(old["row_no"],old["col_no"])):
        fail(422,"座位必須位於配置範圍內且避開走道")
    if body.is_active and pos in used:
        fail(409,"該位置已占用")
    values = (body.seat_code,body.is_active,*pos,space_id)
    if old:
        return db.execute("""UPDATE seats SET seat_code=%s,is_active=%s,row_no=%s,col_no=%s
                             WHERE space_id=%s AND seat_id=%s RETURNING *""",(*values,seat_id)).fetchone()
    return db.execute("""INSERT INTO seats(seat_code,is_active,row_no,col_no,space_id)
                         VALUES(%s,%s,%s,%s,%s) RETURNING *""",values).fetchone()


@app.post("/api/admin/spaces/{space_id}/seats",status_code=201,dependencies=[Depends(admin)])
def create_seat(space_id: UUID,body: Seat,db=Depends(database,scope="function")):
    return save_seat(db,space_id,body)


@app.put("/api/admin/spaces/{space_id}/seats/{seat_id}",dependencies=[Depends(admin)])
def edit_seat(space_id: UUID,seat_id: UUID,body: Seat,db=Depends(database,scope="function")):
    return save_seat(db,space_id,body,seat_id)


@app.delete("/api/admin/spaces/{space_id}/seats/{seat_id}",dependencies=[Depends(admin)])
def disable_seat(space_id: UUID,seat_id: UUID,db=Depends(database,scope="function")):
    lock_space(db,space_id)
    return required(db,"UPDATE seats SET is_active=false WHERE space_id=%s AND seat_id=%s RETURNING *",
                    (space_id,seat_id))


@app.put("/api/admin/spaces/{space_id}/opening-hours/{weekday}",dependencies=[Depends(admin)])
def save_hours(space_id: UUID,weekday: int,body: Hours,db=Depends(database,scope="function")):
    lock_space(db,space_id)
    if not 1<=weekday<=7 or body.open_time.tzinfo or body.close_time.tzinfo or body.open_time>=body.close_time:
        fail(422,"請確認星期及開放時間")
    return db.execute("""INSERT INTO opening_hours(space_id,weekday,open_time,close_time)
        VALUES(%s,%s,%s,%s) ON CONFLICT(space_id,weekday) DO UPDATE SET
        open_time=excluded.open_time,close_time=excluded.close_time RETURNING *""",
        (space_id,weekday,body.open_time,body.close_time)).fetchone()


@app.delete("/api/admin/spaces/{space_id}/opening-hours/{weekday}",dependencies=[Depends(admin)])
def close_day(space_id: UUID,weekday: int,db=Depends(database,scope="function")):
    lock_space(db,space_id)
    if not 1<=weekday<=7:
        fail(422,"星期必須介於 1 至 7")
    db.execute("DELETE FROM opening_hours WHERE space_id=%s AND weekday=%s",(space_id,weekday))
    return {"weekday":weekday,"closed":True}


@app.get("/api/admin/users",dependencies=[Depends(admin)])
def users(db=Depends(database,scope="function")):
    return [wire(r) for r in db.execute("""SELECT u.user_id,u.email,u.role,u.created_at,w.balance FROM users u
                         LEFT JOIN wallets w USING(user_id) WHERE role='STUDENT' ORDER BY created_at DESC""")]


@app.post("/api/admin/users",status_code=201,dependencies=[Depends(admin)])
def create_user(body: Credentials,db=Depends(database,scope="function")):
    if body.email.lower()==TEACHER_EMAIL:
        fail(409,"此 Email 保留供老師試用設定")
    try:
        hashed = hash_password(body.password)
    except ValueError as e:
        fail(422,str(e))
    account = db.execute("""INSERT INTO users(email,password_hash,role) VALUES(%s,%s,'STUDENT')
                             RETURNING user_id,email,role,created_at""",(body.email.lower(),hashed)).fetchone()
    db.execute("INSERT INTO wallets(user_id) VALUES(%s)",(account["user_id"],))
    return {**wire(account),"balance":0}


@app.get("/api/admin/reservations",dependencies=[Depends(admin)])
def all_reservations(db=Depends(booking_db,scope="function")):
    return [wire(present(r)) for r in db.execute(RESERVATIONS.replace("SELECT r.*","SELECT u.email,r.*")+
        " JOIN users u ON u.user_id=r.user_id ORDER BY r.start_at DESC")]


@app.get("/api/admin/payments",dependencies=[Depends(admin)])
def all_payments(db=Depends(database,scope="function")):
    return [wire(r) for r in db.execute(
        "SELECT p.*,u.email FROM payment_orders p JOIN users u USING(user_id) ORDER BY p.created_at DESC")]


app.mount("/",StaticFiles(directory=ROOT/"web",html=True),name="web")
