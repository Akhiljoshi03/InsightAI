from fastapi.testclient import TestClient
from uuid import uuid4
from app.main import app


def test_upload_analyze_clean_and_undo(tmp_path, monkeypatch):
    from app.routers import datasets
    from app.services import ai_service
    from app.database import get_db, Base
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    engine = create_engine("sqlite:///" + str(tmp_path / "test.db"))
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine)

    def session():
        with sessions() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, session)
    monkeypatch.setattr(datasets.settings, "upload_dir", str(tmp_path))
    monkeypatch.setattr(ai_service.settings, "openai_api_key", "")
    c = TestClient(app)
    credentials = {"email": f"{uuid4().hex}@example.com", "password": uuid4().hex}
    token = c.post("/api/auth/register", json=credentials)
    assert token.status_code == 201, token.text
    c.headers["Authorization"] = "Bearer " + token.json()["access_token"]
    project = c.post("/api/projects", json={"name":"Test"}).json()
    upload = c.post("/api/datasets/upload", data={"project_id":project["id"]},
                    files={"file":("orders.csv",b"item,price\nPen,5\nPen,5\nBook,8\n","text/csv")})
    assert upload.status_code == 200, upload.text
    data = upload.json()
    assert data["profile"]["duplicate_rows"] == 1
    url = "/api/datasets/" + data["id"]
    assert c.post(url+"/clean", json={"operations":["remove_duplicates"]}).json()["row_count"] == 2
    assert c.post(url+"/undo-clean").json()["row_count"] == 3
    answer = c.post("/api/chat", json={"dataset_id":data["id"], "message":"How many rows?"})
    assert answer.status_code == 200 and "3" in answer.json()["text"]
    query = c.post("/api/chat/nl2sql", json={"dataset_id":data["id"], "question":"total price"})
    assert query.json()["rows"][0]["result"] == 18, query.text
    report = c.post("/api/reports/generate", json={"dataset_id":data["id"], "title":"Orders"})
    assert report.status_code == 200, report.text
    from app import models
    from app.routers import auth
    from urllib.parse import urlsplit, parse_qs
    assert c.get("/api/admin/users").status_code == 403
    with sessions() as db:
        db.query(models.User).first().is_admin = True
        db.commit()
    users = c.get("/api/admin/users").json()
    assert users[0]["is_admin"] and "hashed_password" not in users[0]
    monkeypatch.setattr(datasets.settings, "max_upload_mb", 1)
    for size in (1048577, 1200000):
        before = set(tmp_path.glob("*.csv"))
        res = c.post("/api/datasets/upload", data={"project_id":project["id"]},
                     files={"file":("big.csv", b"x"*size,"text/csv")})
        assert res.status_code == 413, res.text
        assert set(tmp_path.glob("*.csv")) == before
    monkeypatch.setattr(auth.settings, "google_client_id", "test")
    monkeypatch.setattr(auth.settings, "google_client_secret", "test")
    start = c.get("/api/auth/google/login", follow_redirects=False)
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    assert c.get("/api/auth/google/callback?code=test&state=wrong").status_code == 400

    import httpx
    async def mock_google(req):
        if req.method == "POST":
            return httpx.Response(200, json={"access_token":"mock"})
        return httpx.Response(200, json={"sub":"mock","email":"google@example.com","email_verified":True})
    client = httpx.AsyncClient
    monkeypatch.setattr(auth.httpx, "AsyncClient", lambda: client(transport=httpx.MockTransport(mock_google)))
    cb = c.get("/api/auth/google/callback", params={"state":state,"code":"test"}, follow_redirects=False)
    assert cb.headers["location"] == auth.settings.frontend_url + "/oauth/callback"
    assert "HttpOnly" in cb.headers["set-cookie"]
    ticket = c.cookies["login_ticket"]
    url = "/api/auth/google/exchange"
    assert c.post(url).status_code == 403
    headers = {"Origin":auth.settings.frontend_url}
    assert c.post(url, headers=headers).json()["user"]["email"] == "google@example.com"
    c.cookies.set("login_ticket", ticket)
    assert c.post(url, headers=headers).status_code == 401
    engine.dispose()


def test_secret_and_limits():
    import pytest
    from app.config import Settings
    from app.main import limiter
    for value in ("", "dev-secret-key-change-in-prod", "change-me-to-a-random-64-char-string"):
        with pytest.raises(ValueError):
            Settings(environment="production", secret_key=value)
    c = TestClient(app)
    limiter.reset()
    try:
        for _ in range(200):
            assert c.get("/api/health").status_code == 200
        assert c.get("/api/health").status_code == 429
    finally:
        limiter.reset()

