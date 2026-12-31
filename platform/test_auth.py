import pytest
from fastapi.testclient import TestClient
import app as platform_app
import auth


@pytest.fixture(autouse=True)
def _auth_on(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "DB", tmp_path / "users.db")
    monkeypatch.setattr(auth, "AUTH_ENABLED", True)


def test_anonymous_is_refused():
    assert TestClient(platform_app.app).get("/api/runs").status_code == 401


def test_viewer_cannot_start_runs():
    auth.create_user("viewer1", "viewer-password-1", "viewer")
    c = TestClient(platform_app.app)
    assert c.post("/api/auth/login", json={"name": "viewer1", "password": "viewer-password-1"}).status_code == 200
    assert c.get("/api/runs").status_code == 200
    assert c.post("/api/runs", json={}).status_code == 403
