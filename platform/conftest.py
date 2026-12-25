import os, tempfile
os.environ["QA_USERS_DB"] = os.path.join(tempfile.mkdtemp(), "users.db")
import pytest
import auth

@pytest.fixture(autouse=True, scope="module")
def signed_in(request):
    client = getattr(request.module, "client", None)
    if client:
        auth.create_user("test-admin", "test-password-123", "admin")
        assert client.post("/api/auth/login", json={"name": "test-admin", "password": "test-password-123"}).status_code == 200
