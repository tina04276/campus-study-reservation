"""Check teacher login and credential rotation against a disposable PostgreSQL database."""
import os
import secrets
from unittest.mock import patch

import psycopg
from fastapi.testclient import TestClient

from app.main import app
from db import TEACHER_EMAIL


def login(client, password):
    return client.post("/api/login",json={"email":TEACHER_EMAIL,"password":password})


def authorization(response):
    assert response.status_code==200,response.text
    assert response.json()["role"]=="STUDENT"
    assert response.headers["cache-control"]=="no-store"
    return {"Authorization":"Bearer "+response.json()["access_token"]}


if __name__=="__main__":
    original,password2=secrets.token_urlsafe(32),secrets.token_urlsafe(32)
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        old = dict(db.execute("SELECT email,user_id FROM users"))
    with patch.dict(os.environ,{"TEACHER_DEMO_PASSWORD":original}),TestClient(app,base_url="https://testserver") as client:
        assert client.get("/app.js").status_code==200
        root=client.get("/")
        assert root.status_code==200 and root.headers["strict-transport-security"]=="max-age=31536000"
        assert client.get("/api/me/wallet").status_code==401
        assert login(client,"incorrect").status_code==401
        token=authorization(login(client,original))
        assert client.get("/api/admin/users",headers=token).status_code==403
        assert client.get("/api/me/wallet",headers=token).json()["balance"]==0
        assert client.get("/api/spaces",headers=token).json()["total_capacity"]==66
        for email in old.keys() & {"admin@example.edu","student@example.edu"}:
            previous = email.split("@",1)[0]+"123"
            assert client.post("/api/login",json={"email":email,"password":previous}).status_code==401
    with patch.dict(os.environ,{"TEACHER_DEMO_PASSWORD":password2}),TestClient(app) as client:
        assert client.get("/api/me/wallet",headers=token).status_code==401
        assert login(client,original).status_code==401
        token2=authorization(login(client,password2))
        assert client.get("/api/me/wallet",headers=token2).json()["balance"]==0
    with patch.dict(os.environ,{"TEACHER_DEMO_PASSWORD":""}),TestClient(app) as client:
        assert client.get("/api/me/wallet",headers=token2).status_code==401
        assert login(client,password2).status_code==401
    with psycopg.connect(os.environ["DATABASE_URL"]) as db:
        current = dict(db.execute("SELECT email,user_id FROM users"))
        assert all(current[email]==user_id for email,user_id in old.items())
    print("通過現有 V2 資料庫、老師登入權限及密碼撤銷驗收")
