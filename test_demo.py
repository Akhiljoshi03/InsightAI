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
    assert round(sum(row["value"] for row in answer),2) == 328247.95
