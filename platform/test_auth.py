from fastapi.testclient import TestClient
import app as platform_app
import auth

def test_anonymous_is_refused():
    assert TestClient(platform_app.app).get("/api/runs").status_code == 401

def test_viewer_cannot_start_runs():
    auth.create_user("viewer1", "viewer-password-1", "viewer")
    c = TestClient(platform_app.app)
    assert c.post("/api/auth/login", json={"name": "viewer1", "password": "viewer-password-1"}).status_code == 200
    assert c.get("/api/runs").status_code == 200
    assert c.post("/api/runs", json={}).status_code == 403
