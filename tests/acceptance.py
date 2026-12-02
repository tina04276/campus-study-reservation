"""Run once against an empty, disposable PostgreSQL database."""
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import psycopg
from fastapi.testclient import TestClient

import main

DAY = "2030-12-12"
T0 = datetime.fromisoformat(DAY+"T08:00:00+08:00")


def iso(h, m=0):
    return datetime.fromisoformat(DAY+f"T{h:02}:{m:02}:00+08:00").isoformat()


def run(client):
    def call(method, path, status, data=None, token=None):
        response = client.request(method,path,json=data,
                                  headers={"Authorization":"Bearer "+token} if token else {})
        assert response.status_code == status, (method,path,response.status_code,response.text)
        return response.json()

    def login(email, password, status=200):
        return call("POST","/api/login",status,{"email":email,"password":password})

    admin = login(os.environ["ADMIN_EMAIL"],os.environ["ADMIN_PASSWORD"])
    assert admin["role"]=="ADMIN" and admin["expires_in"]==7200
    login(os.environ["ADMIN_EMAIL"],"incorrect",401)
    a = admin["access_token"]
    account = {"email":"first@campus.example.com","password":"StudentPass2026"}
    first = call("POST","/api/admin/users",201,account,a)
    assert first["balance"]==0 and "password_hash" not in first
    call("POST","/api/admin/users",409,{**account,"email":account["email"].upper()},a)
    account2 = {**account,"email":"second@campus.example.com"}
    call("POST","/api/admin/users",201,account2,a)
    s = login(**account)["access_token"]
    other = login(**account2)["access_token"]

    window = f"?date={DAY}&start_time=09:00&end_time=10:00"
    call("GET","/api/me/reservations",401)
    call("GET","/api/admin/users",403,token=s)
    call("GET",f"/api/spaces?date={DAY}",422,token=s)
    snapshot = call("GET","/api/spaces"+window,200,token=s)
    assert snapshot["total_capacity"]==66 and snapshot["total_units"]==56
    assert snapshot["available_capacity"]==66
    filtered=call("GET","/api/spaces"+window+"&category=ROOM2",200,token=s)
    assert filtered["total_capacity"]==66 and len(filtered["spaces"])==1
    assert [z["total_units"] for z in snapshot["zones"]]==[24,12,4,2,14]
    rooms = {x["plan_zone"]:x for x in snapshot["spaces"] if x["plan_zone"]!="E"}
    room = rooms["C"]
    ids = [t["seat_id"] for t in room["seats"]]
    rs = {"seat_id":ids[0],"start_at":iso(9),"end_at":iso(10),"party_size":2,"expected_amount":60}
    call("POST","/api/reservations",422,{**rs,"party_size":3},s)
    call("POST","/api/reservations",422,{**rs,"start_at":iso(7),"end_at":iso(8)},s)
    call("POST","/api/reservations",422,{**rs,"start_at":iso(11),"end_at":iso(10)},s)
    call("POST","/api/reservations",422,{**rs,"start_at":iso(9)[:-6]},s)
    call("POST","/api/reservations",409,{**rs,"expected_amount":61},s)
    call("POST","/api/reservations",402,rs,s)

    payments = "/api/payments/topups"
    payload = {"amount":100,"request_key":"acceptance"}
    with patch.dict(os.environ,{"PAYMENT_MODE":"live"}):
        call("POST",payments,503,payload,s)
    order = call("POST",payments,201,payload,s)
    assert call("POST",payments,201,payload,s)["order_id"]==order["order_id"]
    call("POST",payments,409,{**payload,"amount":101},s)
    order_url = f"{payments}/{order['order_id']}"
    assert call("GET","/api/me/wallet",200,token=s)["balance"]==0
    call("POST",order_url+"/confirm",403,token=other)
    with patch.dict(os.environ,{"PAYMENT_MODE":""}):
        call("POST",order_url+"/confirm",503,token=s)
    call("POST",order_url+"/confirm",200,token=s)
    call("POST",order_url+"/confirm",200,token=s)
    assert call("GET","/api/me/wallet",200,token=s)["balance"]==100
    pending = call("POST",payments,201,{"amount":50,"request_key":"cancel-demo"},s)
    pending_path = f"{payments}/{pending['order_id']}"
    call("DELETE",pending_path,403,token=other)
    call("DELETE",pending_path,200,token=s)
    call("POST",pending_path+"/confirm",409,token=s)

    # 同一錢包兩筆各 80 點的不同座位同時扣點。
    rs80 = {**rs,"end_at":iso(10,20),"expected_amount":80}
    def parallel_book(seat_id):
        return client.post("/api/reservations",json={**rs80,"seat_id":seat_id},
                           headers={"Authorization":"Bearer "+s})
    with ThreadPoolExecutor(2) as pool:
        responses=list(pool.map(parallel_book,ids[:2]))
    assert sorted(r.status_code for r in responses)==[201,402], [r.text for r in responses]
    created=next(r.json() for r in responses if r.status_code==201)
    occupied_seat=ids[next(i for i,r in enumerate(responses) if r.status_code==201)]
    rid=created["reservation_id"]
    path="/api/reservations/"+rid
    assert call("GET","/api/me/wallet",200,token=s)["balance"]==20
    assert call("GET","/api/spaces"+window,200,token=s)["available_capacity"]==64
    schedule=f"/api/spaces/{room['space_id']}/schedule?date={DAY}"
    occupied=call("GET",schedule,200,token=other)["occupied"]
    assert len(occupied)==1 and set(occupied[0])=={"seat_id","seat_code","start_at","end_at"}
    assert occupied[0]["start_at"].endswith("Z")
    call("POST","/api/reservations",409,{**rs,"seat_id":occupied_seat,"start_at":DAY+"T01:00:00Z"},other)
    call("DELETE",path,403,token=other)
    with patch("main.now",return_value=datetime.fromisoformat(iso(8,30))+timedelta(seconds=1)):
        call("DELETE",path,409,token=s)
    with patch("main.now",return_value=datetime.fromisoformat(iso(8,30))):
        with ThreadPoolExecutor(2) as pool:
            codes=list(pool.map(lambda _:client.delete(path,headers={"Authorization":"Bearer "+s}).status_code,range(2)))
        assert sorted(codes)==[200,409],codes
    w=call("GET","/api/me/wallet",200,token=s)
    assert w["balance"]==100
    assert {t["kind"]:t["amount"] for t in w["transactions"]}=={"BOOKING":-80,"REFUND":80,"TOPUP":100}
    assert call("GET",schedule,200,token=other)["occupied"]==[]

    # 逾時釋位、報到邊界與提前離場。
    free=next(x for x in snapshot["spaces"] if x["plan_zone"]=="E")
    f1,f2,*_= [t["seat_id"] for t in free["seats"]]
    free1={**rs,"seat_id":f1,"party_size":1,"expected_amount":0}
    missed=call("POST","/api/reservations",201,free1,s)["reservation_id"]
    attended=call("POST","/api/reservations",201,{**free1,"seat_id":f2},s)["reservation_id"]
    missed_path="/api/reservations/"+missed
    attend_path="/api/reservations/"+attended
    call("POST",attend_path+"/check-in",409,token=s)
    with patch("main.now",return_value=datetime.fromisoformat(iso(9,15))):
        call("POST",attend_path+"/check-in",200,token=s)
        call("POST",attend_path+"/check-in",409,token=s)
        call("POST",attend_path+"/check-out",200,token=s)
    with patch("main.now",return_value=datetime.fromisoformat(iso(9,16))):
        assert call("GET",missed_path,200,token=s)["attendance_status"]=="NOT_ATTENDED"
        call("POST",missed_path+"/check-in",409,token=s)
        call("POST","/api/reservations",201,{**free1,"start_at":iso(9,16)},other)
        call("POST","/api/reservations",409,{**free1,"seat_id":f2,"start_at":iso(9,16)},other)
        assert call("GET",attend_path,200,token=s)["attendance_status"]=="CHECKED_OUT"

    # 座標唯一、走道、停用及總容量動態重算。
    sp=f"/api/admin/spaces/{room['space_id']}"
    call("POST",sp+"/seats",409,{"seat_code":"new","row_no":1,"col_no":1},a)
    call("POST",sp+"/seats",422,{"seat_code":"new","row_no":1,"col_no":3},a)
    call("PUT",sp,422,{**room,"grid_cols":4},a)
    call("DELETE",sp+"/seats/"+ids[0],200,token=a)
    assert call("GET","/api/spaces"+window,200,token=s)["total_capacity"]==64
    call("DELETE",sp,200,token=a)
    assert call("GET","/api/spaces"+window,200,token=s)["total_capacity"]==58
    call("PUT",sp,200,room,a)
    t=room["seats"][0]
    call("PUT",sp+"/seats/"+t["seat_id"],200,t,a)
    assert call("GET","/api/spaces"+window,200,token=s)["total_capacity"]==66
    call("PUT",sp+"/opening-hours/1",200,{"open_time":"10:00","close_time":"18:00"},a)
    call("GET","/api/admin/reservations",200,token=a)
    call("GET","/api/admin/payments",200,token=a)

    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        assert db.execute("SELECT count(*) FROM wallet_transactions WHERE reference LIKE 'REFUND:%'").fetchone()[0]==1
        assert db.execute("SELECT count(*) FROM seats").fetchone()[0]==56


if __name__=="__main__":
    os.environ["PAYMENT_MODE"]="demo"
    with patch("main.now",return_value=T0.astimezone(timezone.utc)):
        with TestClient(main.app) as client:
            run(client)
    print("通過 PostgreSQL API 驗收")
