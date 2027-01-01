"""Production-only Neon workspace and managed authentication."""
import os
import secrets
import hashlib
import json
import time
from urllib.parse import urlsplit
import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api")
origin = "https://insight-ai-topaz.vercel.app"
auth = os.getenv("NEON_AUTH_BASE_URL", "").rstrip("/")
database = os.getenv("DATABASE_URL") or os.getenv("POSTGRES_URL")


def db():
    if not database:
        raise HTTPException(503, "Storage unavailable")
    import psycopg
    return psycopg.connect(database, connect_timeout=8, prepare_threshold=None)


def check(r):
    if r.headers.get("origin") != origin:
        raise HTTPException(403, "Use the production workspace")


def upstream(r, path, payload=None, params=None):
    if not auth:
        raise HTTPException(503, "Sign-in unavailable")
    cookies = {k:v for k,v in r.cookies.items() if k.startswith("__Secure-neon-auth.")}
    try:
        with httpx.Client(headers={"Origin":origin,"x-neon-auth-middleware":"true","User-Agent":r.headers.get("user-agent","InsightAI")},
                          cookies=cookies,timeout=12) as client:
            return client.request("POST" if payload is not None else "GET", auth+"/"+path,
                                  json=payload,params=params)
    except httpx.HTTPError:
        raise HTTPException(503, "Sign-in provider unavailable")


def relay(res, out):
    out.headers["Cache-Control"]="no-store"
    for c in res.cookies.jar:
        if c.name.startswith("__Secure-neon-auth."):
            out.set_cookie(c.name,c.value,secure=True,httponly=True,samesite="lax",
                           max_age=max(0,int(c.expires-time.time())) if c.expires else None)


CLIENT = "464176415832-k2voa8nf6d5coautfvv8jo5tgstuh7pa.apps.googleusercontent.com"
SESSION = "__Host-insight"
CHALLENGE = "__Host-login"
COOKIE = dict(secure=True, httponly=True, samesite="lax", path="/")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def gmail_owner(conn, email, uid):
    # Only merge identities for verified Gmail addresses, never third-party emails.
    conn.execute("CREATE TABLE IF NOT EXISTS insight_gmail (account text primary key, uid text not null)")
    account = digest(email.lower())
    conn.execute("INSERT INTO insight_gmail VALUES (%s,%s) ON CONFLICT(account) DO NOTHING", (account,uid))
    return conn.execute("SELECT uid FROM insight_gmail WHERE account=%s",(account,)).fetchone()[0]


def verify_google(credential):
    from google.auth.transport.requests import Request as Transport
    from google.oauth2.id_token import verify_oauth2_token
    return verify_oauth2_token(credential,Transport(),CLIENT)


class Credential(BaseModel):
    credential: str = Field(min_length=10, max_length=8192)


@router.post("/google/credential")
def direct_google(request:Request,response:Response,item:Credential):
    check(request)
    expected=request.cookies.get(CHALLENGE)
    if not expected:
        raise HTTPException(400,"Reload InsightAI to sign in.")
    try:
        claims=verify_google(item.credential)
    except ValueError:
        raise HTTPException(401,"Invalid Google credential")
    if (not claims.get("sub") or not claims.get("email") or claims.get("email_verified") is not True
            or not secrets.compare_digest(digest(expected),claims.get("nonce",""))):
        raise HTTPException(401,"Google verification failed")
    email=claims["email"].lower()
    token=secrets.token_urlsafe(36)
    now=int(time.time())
    with db() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS insight_sessions (sid text primary key, challenge text unique, uid text, email text, expires bigint)")
        conn.execute("DELETE FROM insight_sessions WHERE expires<=%s",(now,))
        uid="google:"+claims["sub"]
        if email.endswith("@gmail.com"):
            uid=gmail_owner(conn,email,uid)
        result=conn.execute("INSERT INTO insight_sessions VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                            (digest(token),digest(expected),uid,email,now+86400))
        if result.rowcount!=1:
            raise HTTPException(401,"Sign-in already used")
    response.headers["Cache-Control"]="no-store"
    response.delete_cookie(CHALLENGE,**COOKIE)
    response.set_cookie(SESSION,token,max_age=86400,**COOKIE)
    return {"ok":True}


def identity(r, out):
    token=r.cookies.get(SESSION)
    if token:
        with db() as conn:
            row=conn.execute("SELECT uid,email FROM insight_sessions WHERE sid=%s AND expires>%s",
                             (digest(token),int(time.time()))).fetchone()
        if row:
            return {"id":row[0],"email":row[1]}
        out.delete_cookie(SESSION,**COOKIE)
    if "__Secure-neon-auth.session_token" not in r.cookies:
        return None
    res=upstream(r,"get-session")
    if res.status_code==401:
        out.delete_cookie("__Secure-neon-auth.session_token",secure=True,httponly=True)
        return None
    if not res.is_success:
        raise HTTPException(503,"Unable to check your session")
    relay(res,out)
    user=(res.json() or {}).get("user")
    if user and user.get("emailVerified") is True and user["email"].lower().endswith("@gmail.com"):
        with db() as conn:
            user["id"]=gmail_owner(conn,user["email"],user["id"])
    return user


@router.get("/workspace")
def workspace(request:Request,response:Response):
    response.headers["Cache-Control"]="no-store"
    user=identity(request,response)
    challenge=secrets.token_urlsafe(32)
    if not user:
        response.set_cookie(CHALLENGE,challenge,max_age=1800,**COOKIE)
    return {"signin":bool(auth),"storage":bool(database),"client":CLIENT,"nonce":digest(challenge),
            "user":user["email"] if user else None}


@router.post("/google")
def login(request:Request,response:Response):
    check(request)
    res=upstream(request,"sign-in/social",{"provider":"google","callbackURL":origin+"/api/finish"})
    if not res.is_success:
        raise HTTPException(503,"Google sign-in requires domain approval")
    url=res.json().get("url","")
    if urlsplit(url).scheme!="https" or urlsplit(url).hostname not in ("accounts.google.com",urlsplit(auth).hostname):
        raise HTTPException(502,"Invalid provider redirect")
    relay(res,response)
    return {"url":url}


@router.get("/finish")
def finish(request:Request,neon_auth_session_verifier:str=""):
    if not neon_auth_session_verifier or not any(k in request.cookies for k in
          ("__Secure-neon-auth.session_challenge","__Secure-neon-auth.session_challange")):
        return RedirectResponse("/?login=failed")
    res=upstream(request,"get-session",params={"neon_auth_session_verifier":neon_auth_session_verifier})
    out=RedirectResponse("/" if res.is_success and (res.json() or {}).get("user") else "/?login=failed")
    out.headers["Referrer-Policy"]="no-referrer"
    relay(res,out)
    return out


class CodeRequest(BaseModel):
    email: str = Field(min_length=5,max_length=254,pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    code: str | None = Field(default=None,pattern=r"^\d{6}$")


@router.post("/email")
def email_login(request:Request,response:Response,item:CodeRequest):
    check(request)
    response.headers["Cache-Control"]="no-store"
    if not item.code:
        res=upstream(request,"email-otp/send-verification-otp",{"email":item.email,"type":"sign-in"})
        if not res.is_success:
            raise HTTPException(429 if res.status_code==429 else 503,"Unable to send a code. Try again later.")
        return {"sent":True}
    res=upstream(request,"sign-in/email-otp",{"email":item.email,"otp":item.code})
    if not res.is_success or not res.json().get("user"):
        raise HTTPException(401,"Invalid or expired code.")
    relay(res,response)
    return {"ok":True}


@router.post("/logout")
def logout(request:Request,response:Response):
    check(request)
    token=request.cookies.get(SESSION)
    if token:
        with db() as conn:
            conn.execute("DELETE FROM insight_sessions WHERE sid=%s",(digest(token),))
        response.delete_cookie(SESSION,**COOKIE)
        return {"ok":True}
    res=upstream(request,"sign-out",{})
    if not res.is_success:
        raise HTTPException(503,"Sign out failed")
    for k in request.cookies:
        if k.startswith("__Secure-neon-auth."):
            response.delete_cookie(k,secure=True,httponly=True)
    return {"ok":True}


def owner(r,out):
    out.headers["Cache-Control"]="no-store"
    user=identity(r,out)
    if not user:
        raise HTTPException(401,"Sign in to use cloud saves")
    return user["id"]


class Snapshot(BaseModel):
    name:str=Field(min_length=1,max_length=150)
    csv:str=Field(min_length=1,max_length=600000)
    cleaned:bool=False


@router.api_route("/saved",methods=["GET","POST","DELETE"])
def saved(request:Request,response:Response,item:Snapshot|None=None):
    if request.method!="GET":
        check(request)
    uid=owner(request,response)
    with db() as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS insight_save (uid text primary key, snapshot text not null)")
        if request.method=="POST":
            if not item or len(item.csv.encode())>600000:
                raise HTTPException(400,"Invalid snapshot")
            conn.execute("INSERT INTO insight_save VALUES (%s,%s) ON CONFLICT(uid) DO UPDATE SET snapshot=excluded.snapshot",
                         (uid,item.model_dump_json()))
        elif request.method=="DELETE":
            conn.execute("DELETE FROM insight_save WHERE uid=%s",(uid,))
        row=conn.execute("SELECT snapshot FROM insight_save WHERE uid=%s",(uid,)).fetchone()
        return json.loads(row[0]) if row else None


