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
    engine.dispose()

