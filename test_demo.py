from fastapi.testclient import TestClient
from api.index import app
from pathlib import Path

def test_workspace():
    client = TestClient(app)
    assert client.get("/api/health").json()["status"] == "ok"
    result = client.post("/api/analyze",content=Path("public/sample.csv").read_bytes())
    assert result.json()["row_count"] == 2000
    assert "revenue" in result.json()["forecast"]
    assert client.post("/api/analyze?clean=true",content="x,y\n1,a\n1,a\n").json()["row_count"] == 1
    assert client.post("/api/analyze",content="").status_code == 400
    answer = client.post("/api/analyze?question=total%20revenue%20by%20region",content=Path("public/sample.csv").read_bytes()).json()["answer"]
    profile = result.json()
    assert sum(g["count"] for g in profile["segments"]["revenue"]) == 2000
    assert profile["regions"][0]["label"] == "APAC"
    assert client.post("/api/analyze", content=b"x"*600001).status_code == 413
    ranked = client.post("/api/analyze", params={"question":"Which region has the highest revenue?"},
                         content=Path("public/sample.csv").read_bytes())
    assert ranked.json()["answer"] == answer
    assert round(sum(row["value"] for row in answer),2) == 328247.95


def test_google_and_private_save(monkeypatch):
    import httpx
    import sqlite3
    from insightai.backend.app.services import workspace as w
    origin = w.origin
    opts = {"Origin":origin}
    auth_url = "https://login.example.com"
    monkeypatch.setattr(w,"auth",auth_url)
    conn = sqlite3.connect(":memory:",check_same_thread=False)

    class Adapter:
        def __enter__(self):
            return self

        def __exit__(self,*exc):
            conn.commit()

        def execute(self,sql,args=()):
            return conn.execute(sql.replace("%s","?"),args)

    def provider(req,path,payload=None,params=None):
        if path=="sign-in/social":
            assert payload["callbackURL"]==origin+"/api/finish"
            return httpx.Response(200,json={"url":auth_url+"/init"},
                headers={"Set-Cookie":"__Secure-neon-auth.session_challenge=test; Secure; Path=/"},
                request=httpx.Request("POST",auth_url))
        if path=="sign-out":
            return httpx.Response(200,json={})
        if params:
            assert params["neon_auth_session_verifier"]=="test"
            return httpx.Response(200,json={"user":{"id":"first"}},
                headers={"Set-Cookie":"__Secure-neon-auth.session_token=first; Secure; Path=/"},
                request=httpx.Request("GET",auth_url))
        uid=req.cookies["__Secure-neon-auth.session_token"]
        return httpx.Response(200,json={"user":{"id":uid,"email":uid+"@example.com"}},
                              request=httpx.Request("GET",auth_url))

    monkeypatch.setattr(w,"db",Adapter)
    monkeypatch.setattr(w,"upstream",provider)
    c=TestClient(app,base_url=origin)
    assert c.get("/api/saved").status_code==401
    assert c.post("/api/google").status_code==403
    assert c.get("/api/finish?neon_auth_session_verifier=test",follow_redirects=False).headers["location"]=="/?login=failed"
    assert c.post("/api/google",headers=opts).status_code==200
    result=c.get("/api/finish?neon_auth_session_verifier=test",follow_redirects=False)
    assert result.headers["location"]=="/" and "HttpOnly" in result.headers["set-cookie"]
    assert c.get("/api/workspace").json()["user"]=="first@example.com"
    item={"name":"orders.csv","csv":"x,y\n1,2","cleaned":False}
    assert c.post("/api/saved",json=item,headers=opts).json()==item
    item["cleaned"]=True
    assert c.post("/api/saved",json=item,headers=opts).json()==item
    other=TestClient(app,base_url=origin)
    other.cookies.set("__Secure-neon-auth.session_token","second")
    assert other.get("/api/saved").json() is None
    assert other.delete("/api/saved",headers=opts).json() is None
    assert c.get("/api/saved").json()==item
    assert c.delete("/api/saved",headers=opts).json() is None
    assert c.post("/api/logout",headers=opts).status_code==200
    assert c.get("/api/saved").status_code==401
    with Adapter() as sql:
        assert w.gmail_owner(sql,"test@gmail.com","first")=="first"
    challenge=c.get("/api/workspace").json()["nonce"]
    cookie=c.cookies[w.CHALLENGE]
    claims={"nonce":"bad","sub":"123","email":"test@gmail.com","email_verified":True}
    monkeypatch.setattr(w,"verify_google",lambda token:claims)
    def login():
        return c.post("/api/google/credential",json={"credential":"mockcredential"},headers=opts)
    assert login().status_code==401
    claims["nonce"]=challenge
    assert login().status_code==200
    assert c.get("/api/workspace").json()["user"]=="test@gmail.com"
    assert c.post("/api/saved",json=item,headers=opts).json()==item
    assert conn.execute("SELECT uid FROM insight_save").fetchone()[0]=="first"
    c.cookies.set(w.CHALLENGE,cookie)
    assert login().status_code==401
    assert c.post("/api/logout",headers=opts).status_code==200
    assert c.get("/api/saved").status_code==401
    conn.close()
