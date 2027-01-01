"""Registration, login, token refresh, and Google OAuth."""
from datetime import datetime, timedelta
from hashlib import sha256
from urllib.parse import urlencode
import secrets
from fastapi import Request, Response

import httpx
from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app import models, schemas
from app.config import get_settings
from app.database import get_db
from app.security import (
    hash_password, verify_password, create_access_token, create_refresh_token, decode_token,
)

router = APIRouter(prefix="/api/auth", tags=["auth"])
settings = get_settings()


def _issue_tokens(user: models.User) -> schemas.Token:
    access = create_access_token(user.id)
    refresh = create_refresh_token(user.id)
    return schemas.Token(access_token=access, refresh_token=refresh, user=schemas.UserOut.model_validate(user))


@router.post("/register", response_model=schemas.Token, status_code=status.HTTP_201_CREATED)
def register(payload: schemas.UserCreate, db: Session = Depends(get_db)):
    if db.query(models.User).filter(models.User.email == payload.email).first():
        raise HTTPException(status_code=400, detail="Email already registered")
    user = models.User(
        email=payload.email,
        hashed_password=hash_password(payload.password),
        full_name=payload.full_name,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return _issue_tokens(user)


@router.post("/login", response_model=schemas.Token)
def login(payload: schemas.UserLogin, db: Session = Depends(get_db)):
    user = db.query(models.User).filter(models.User.email == payload.email).first()
    if not user or not user.is_active or not user.hashed_password or not verify_password(payload.password, user.hashed_password):
        raise HTTPException(status_code=401, detail="Incorrect email or password")
    return _issue_tokens(user)


@router.post("/refresh", response_model=schemas.Token)
def refresh_token(refresh_token: str, db: Session = Depends(get_db)):
    payload = decode_token(refresh_token)
    if not payload or payload.get("type") != "refresh":
        raise HTTPException(status_code=401, detail="Invalid refresh token")
    user = db.query(models.User).filter(models.User.id == payload["sub"]).first()
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="User not found")
    return _issue_tokens(user)


@router.get("/google/login")
def google_login():
    """Redirect the browser to Google's OAuth consent screen."""
    if not settings.google_client_id or not settings.google_client_secret:
        raise HTTPException(503, "Google sign-in is not configured")
    state = secrets.token_urlsafe(32)
    params = urlencode(dict(client_id=settings.google_client_id,
                            redirect_uri=settings.google_redirect_uri,
                            response_type="code", scope="openid email profile", state=state))
    response = RedirectResponse(f"https://accounts.google.com/o/oauth2/v2/auth?{params}")
    response.set_cookie("oauth_state", state, max_age=300, **cookie_options())
    return response


def cookie_options():
    secure = settings.environment.lower() not in {"development", "test", "local"} or settings.google_redirect_uri.startswith("https://")
    return dict(httponly=True, secure=secure, samesite="lax", path="/api/auth/google")


@router.get("/google/callback")
async def google_callback(request: Request, code: str, state: str = "", db: Session = Depends(get_db)):
    expected = request.cookies.get("oauth_state", "")
    if not expected or not secrets.compare_digest(expected.encode(), state.encode()):
        raise HTTPException(400, "Invalid OAuth state")
    async with httpx.AsyncClient() as client:
        token_res = await client.post(
            "https://oauth2.googleapis.com/token",
            data={
                "code": code,
                "client_id": settings.google_client_id,
                "client_secret": settings.google_client_secret,
                "redirect_uri": settings.google_redirect_uri,
                "grant_type": "authorization_code",
            },
        )
        token_res.raise_for_status()
        google_tokens = token_res.json()

        userinfo_res = await client.get(
            "https://www.googleapis.com/oauth2/v3/userinfo",
            headers={"Authorization": f"Bearer {google_tokens['access_token']}"},
        )
        userinfo_res.raise_for_status()
        info = userinfo_res.json()

    if info.get("email_verified") is not True:
        raise HTTPException(403, "Verified email required")
    user = db.query(models.User).filter(models.User.google_sub == info["sub"]).first()
    if not user:
        user = db.query(models.User).filter(models.User.email == info["email"]).first()
    if not user:
        user = models.User(
            email=info["email"],
            full_name=info.get("name"),
            avatar_url=info.get("picture"),
            google_sub=info["sub"],
        )
        db.add(user)
    else:
        if not user.is_active or user.google_sub not in (None, info["sub"]):
            raise HTTPException(403, "Cannot sign in to this account")
        user.google_sub = info["sub"]
    db.commit()
    db.refresh(user)

    ticket = secrets.token_urlsafe(32)
    now = datetime.utcnow()
    db.query(models.LoginTicket).filter(models.LoginTicket.expires <= now).delete()
    db.add(models.LoginTicket(digest=sha256(ticket.encode()).hexdigest(),
                              user_id=user.id, expires=now + timedelta(seconds=60)))
    db.commit()
    response = RedirectResponse(f"{settings.frontend_url}/oauth/callback")
    response.delete_cookie("oauth_state", path="/api/auth/google")
    response.set_cookie("login_ticket", ticket, max_age=60, **cookie_options())
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@router.post("/google/exchange", response_model=schemas.Token)
def exchange(request: Request, response: Response, db: Session = Depends(get_db)):
    if request.headers.get("origin") != settings.frontend_url:
        raise HTTPException(403, "Unexpected origin")
    digest = sha256(request.cookies.get("login_ticket", "").encode()).hexdigest()
    query = db.query(models.LoginTicket).filter(models.LoginTicket.digest == digest,
                                               models.LoginTicket.expires > datetime.utcnow())
    ticket = query.first()
    if not ticket:
        raise HTTPException(401, "Invalid or expired login")
    user_id = ticket.user_id
    if query.delete(synchronize_session=False) != 1:
        raise HTTPException(401, "Login already used")
    db.commit()
    user = db.get(models.User, user_id)
    if not user or not user.is_active:
        raise HTTPException(403, "Account unavailable")
    response.delete_cookie("login_ticket", path="/api/auth/google")
    response.headers["Cache-Control"] = "no-store"
    return _issue_tokens(user)
