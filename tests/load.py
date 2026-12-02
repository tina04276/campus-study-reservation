"""Five-minute, 200-user query load test for an isolated demo environment."""
import asyncio
import math
import os
import time
from collections import Counter
from datetime import date, timedelta

import httpx

BASE = os.getenv("TEST_BASE_URL","http://127.0.0.1:3000")
USERS = 200
SECONDS = 300
THINK_SECONDS = 3


async def run():
    samples = []
    statuses = Counter()
    day = date.today()+timedelta(days=1)
    async with httpx.AsyncClient(base_url=BASE,timeout=8,
            limits=httpx.Limits(max_connections=USERS,max_keepalive_connections=USERS)) as client:
        auth = await client.post("/api/login",json={
            "email":os.environ["LOAD_STUDENT_EMAIL"],"password":os.environ["LOAD_STUDENT_PASSWORD"]})
        auth.raise_for_status()
        headers = {"Authorization":"Bearer "+auth.json()["access_token"]}
        deadline = time.monotonic()+SECONDS

        async def virtual_user(index):
            await asyncio.sleep(THINK_SECONDS*index/USERS)
            while time.monotonic()<deadline:
                start = time.monotonic()
                try:
                    response = await client.get("/api/spaces",params={
                        "date":day,"start_time":"09:00","end_time":"10:00"},headers=headers)
                    statuses[response.status_code]+=1
                except httpx.HTTPError:
                    statuses["transport_error"]+=1
                elapsed = time.monotonic()-start
                samples.append(elapsed)
                await asyncio.sleep(max(0,THINK_SECONDS-elapsed))

        await asyncio.gather(*(virtual_user(i) for i in range(USERS)))
    samples.sort()
    p95 = samples[math.ceil(.95*len(samples))-1]
    errors = sum(n for code,n in statuses.items() if isinstance(code,int) and code>=500)
    print({"users":USERS,"seconds":SECONDS,"requests":len(samples),
           "p95_ms":round(p95*1000,1),"statuses":dict(statuses)})
    assert p95<=1 and errors/len(samples)<=0.01 and statuses["transport_error"]==0


if __name__=="__main__":
    asyncio.run(run())
